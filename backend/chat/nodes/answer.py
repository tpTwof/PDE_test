import asyncio
import logging
from dataclasses import dataclass
from time import perf_counter

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from openai import OpenAIError

from backend.auth.schema import RequestContext
from backend.auth.service import recheck
from backend.conversation import repository as conv_repo
from backend.conversation.schema import DraftAnswerPart
from backend.conversation.service import authorize
from backend.core.exceptions import Failure
from backend.infrastructure.llm import structured
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.schema import RetrievalResult

from ..prompts.templates import MEMORY_SUMMARY, RAG_ANSWER
from ..schema import (
    NON_RETRIEVAL_INTENTS,
    RETRIEVAL_INTENTS,
    AnswerPartTrace,
    EvidenceDecision,
    MemorySummaryResult,
    RagAnswerResult,
    Subquery,
    TurnRole,
)
from ..state import ChatState
from .intent import MAX_HISTORY_MESSAGES, _format_history_lines, filter_business_messages
from .router import render_non_retrieval_reply

logger = logging.getLogger(__name__)

MAX_CONTEXT_REFS = 6
MAX_CONTEXT_CHARS = 3000
MEMORY_SUMMARY_BATCH_SIZE = 4

MAX_SUMMARY_TASKS = 8
MAX_ARCHIVE_MESSAGES = 24


def classify_turn_role(queries: list[Subquery]) -> TurnRole:
    if any(q.intent in (*RETRIEVAL_INTENTS, "unclear") for q in queries):
        return "business"
    if any(q.intent == "capability" for q in queries):
        return "capability"
    if any(q.intent in ("greeting", "chitchat") for q in queries):
        return "chitchat"
    return "unsupported"


def _select_context_refs(result: RetrievalResult) -> list:
    """Pick up to MAX_CONTEXT_REFS evidence refs within the character budget for LLM synthesis."""
    refs = result.refs
    if len(refs) <= 1:
        return refs[:1]
    ev_by_id = {e.evidence_id: e for e in result.evidence}
    picked = []
    budget = 0
    for ref in refs[:MAX_CONTEXT_REFS]:
        ev = ev_by_id.get(ref.evidence_id)
        length = len(ev.original) if ev else 0
        if picked and budget + length > MAX_CONTEXT_CHARS:
            break
        picked.append(ref)
        budget += length
    return picked or refs[:1]


def retrieve_evidence(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    retrievals: dict[int, RetrievalResult] = {}
    traces: list[AnswerPartTrace] = []
    for q in state["queries"]:
        start = perf_counter()
        if q.intent in ("lookup", "explain", "compare"):
            result = knowledge.retrieve_evidence(runtime.context, q)
            retrievals[q.part_no] = result
            traces.append(
                AnswerPartTrace(
                    part_no=q.part_no,
                    kb_ids=q.kb_ids,
                    intent=q.intent,
                    hits=result.hits,
                    elapsed_ms=int((perf_counter() - start) * 1000),
                )
            )
        else:
            traces.append(
                AnswerPartTrace(
                    part_no=q.part_no,
                    kb_ids=q.kb_ids,
                    intent=q.intent,
                    hits=[],
                    elapsed_ms=0,
                )
            )
    return {"retrievals": retrievals, "traces": traces}


def evaluate_evidence(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    decisions: list[EvidenceDecision] = []
    parts: list[DraftAnswerPart] = []
    raw_text = state["messages"][-1].text.strip()
    catalog = None
    for q in state["queries"]:
        c = q.constraints
        result = state["retrievals"].get(q.part_no, RetrievalResult())
        refs = result.refs
        choices = None
        status = "no_evidence"
        text = "在你当前可查阅的资料中没有找到与该问题直接相关的依据。请核对文件编号或补充更具体的查询条件。"
        if q.intent == "unclear":
            status = "clarify"
            text = q.clarify_prompt or "你想查哪份制度或哪个业务环节？可以补充主题或文件编号。"
        elif q.intent in NON_RETRIEVAL_INTENTS:
            if q.intent == "capability" and catalog is None:
                catalog = knowledge.list_visible_bases(runtime.context)
            status, text = render_non_retrieval_reply(q.intent, raw_text, catalog or [])
        elif refs:
            versions = {r.version_id: r for r in refs}
            docs = [knowledge.read_evidence(runtime.context, r)[0] for r in versions.values()]
            factories = sorted({d.factory for d in docs})
            if len(docs) > 1 and len({d.document_id for d in docs}) < len(docs):
                status = "no_evidence"
            elif (
                len(docs) > 1
                and q.intent != "compare"
                and (c.table_no or c.row_no or result.mode == "exact")
            ):
                status = "clarify"
                if len(factories) > 1 and len({(d.topic, d.kind) for d in docs}) == 1:
                    choices = factories
                    text = "有多份不同工厂的版本符合条件，你要查哪个工厂的版本？"
                else:
                    choices = [d.document_no for d in docs]
                    text = "有多份文件符合条件，请指定需要查询的文件编号。"
            else:
                chosen = _select_context_refs(result)
                decisions.append(
                    EvidenceDecision(part_no=q.part_no, outcome="sufficient", refs=chosen)
                )
                continue
        parts.append(
            DraftAnswerPart(
                part_no=q.part_no,
                status=status,
                text=text,
                mode=result.mode,
                choices=choices,
                degraded=list(result.degraded),
            )
        )
        decisions.append(
            EvidenceDecision(
                part_no=q.part_no,
                outcome=status,
                prompt=text,
                refs=refs if choices else [],
            )
        )
    return {"parts": parts, "decisions": decisions}


def _format_evidence_block(cand_items: list) -> str:
    blocks: list[str] = []
    for idx, (_ref, doc, ev) in enumerate(cand_items, 1):
        header = f"[{idx}] 《{doc.title}》（{doc.document_no} {doc.version}，{ev.location.label}）"
        blocks.append(f"{header}\n{ev.original[:MAX_CONTEXT_CHARS]}")
    return "\n\n".join(blocks)


async def generate_answer(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    ctx = runtime.context
    latest_message = state["messages"][-1].text.strip()
    is_multi = len(state["queries"]) > 1
    parts_by_no = {p.part_no: p for p in state.get("parts", [])}
    decisions_by_no = {d.part_no: d for d in state["decisions"]}

    for q in state["queries"]:
        decision = decisions_by_no[q.part_no]
        if decision.outcome != "sufficient":
            continue
        result = state["retrievals"][q.part_no]
        cand_refs = decision.refs
        cand_items = [(r, *knowledge.read_evidence(ctx, r)) for r in cand_refs]
        top_ref, _top_doc, top_evidence = cand_items[0]

        try:
            recheck(ctx)
            knowledge.verify_access(ctx, cand_refs, "generate")
        except Failure as exc:
            if exc.status != 404:
                raise
            parts_by_no[q.part_no] = DraftAnswerPart(
                part_no=q.part_no,
                status="evidence_only",
                text=top_evidence.original[:MAX_CONTEXT_CHARS],
                mode=result.mode,
                refs=[top_ref],
                degraded=[*result.degraded, "generation_disabled"],
            )
            continue

        question_text = q.text if is_multi or q.text != latest_message else latest_message
        payload = (
            f"用户原问题：{latest_message}\n"
            f"检索子问：{question_text}\n\n"
            f"候选证据：\n{_format_evidence_block(cand_items)}"
        )
        try:
            reply = await structured(RagAnswerResult, RAG_ANSWER, payload)
        except (ValueError, OutputParserException, OpenAIError, TimeoutError) as exc:
            logger.warning("rag answer generation failed: %s", type(exc).__name__)
            parts_by_no[q.part_no] = DraftAnswerPart(
                part_no=q.part_no,
                status="evidence_only",
                text=top_evidence.original[:MAX_CONTEXT_CHARS],
                mode=result.mode,
                refs=[top_ref],
                degraded=[*result.degraded, "generation_failed"],
            )
            continue

        if not reply.answerable:
            parts_by_no[q.part_no] = DraftAnswerPart(
                part_no=q.part_no,
                status="no_evidence",
                text=reply.answer.strip(),
                mode=result.mode,
                refs=[],
                degraded=list(result.degraded),
            )
            continue

        seen_indices: set[int] = set()
        seen_originals: set[tuple[str, str]] = set()
        cited_refs = []
        for idx in reply.cited_indices:
            if 1 <= idx <= len(cand_items) and idx not in seen_indices:
                seen_indices.add(idx)
                ref, _doc, ev = cand_items[idx - 1]
                dedup_key = (ref.version_id, ev.original.strip())
                if dedup_key in seen_originals:
                    continue
                seen_originals.add(dedup_key)
                cited_refs.append(ref)

        if not cited_refs:
            parts_by_no[q.part_no] = DraftAnswerPart(
                part_no=q.part_no,
                status="no_evidence",
                text="在当前检索到的资料中未找到可直接支撑回答的有效依据，请补充更具体的问题或文件编号。",
                mode=result.mode,
                refs=[],
                degraded=list(result.degraded),
            )
            continue

        parts_by_no[q.part_no] = DraftAnswerPart(
            part_no=q.part_no,
            status="answered",
            text=reply.answer.strip(),
            mode=result.mode,
            refs=cited_refs,
            degraded=list(result.degraded),
        )

    ordered = [parts_by_no[q.part_no] for q in state["queries"]]
    return {"parts": ordered}


async def finish(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    queries = state["queries"]
    parts_by_no = {p.part_no: p for p in state["parts"]}
    ordered_parts = [parts_by_no[q.part_no] for q in queries]
    turn_id = state["turn_id"]
    assistant_message = AIMessage(
        content="\n\n".join(p.text for p in ordered_parts),
        additional_kwargs={
            "turn_id": turn_id,
            # Only synthesized answers passed the generation policy check for all candidates.
            # Mixed turns are withheld as a whole; prior versions are checked on reserve.
            "generated_for_external_use": all(p.status == "answered" for p in ordered_parts),
        },
    )

    turn_role = classify_turn_role(queries)
    turn_roles = {**state.get("turn_roles", {}), turn_id: turn_role}

    if state.get("context_relation") == "interlude" and turn_role != "business":
        pending_clarifications = list(state.get("pending_clarifications", []))
    else:
        pending_clarifications = [q for q in queries if parts_by_no[q.part_no].status == "clarify"]

    updates: dict = {
        "messages": [assistant_message],
        "turn_roles": turn_roles,
        "pending_clarifications": pending_clarifications,
    }

    existing_traces = {t.part_no: t for t in state.get("traces", [])}
    final_traces: list[AnswerPartTrace] = []
    for q in queries:
        part = parts_by_no[q.part_no]
        if q.part_no in existing_traces:
            trace = existing_traces[q.part_no].model_copy(deep=True)
            for hit in trace.hits:
                hit.is_cited = any(r.evidence_id == hit.evidence_id for r in part.refs)
            final_traces.append(trace)
        else:
            final_traces.append(
                AnswerPartTrace(
                    part_no=q.part_no, kb_ids=q.kb_ids, intent=q.intent, hits=[], elapsed_ms=0
                )
            )
    updates["traces"] = final_traces
    return updates


@dataclass(frozen=True)
class _SummaryRequest:
    conversation_id: str
    checkpoint_id: str
    context: RequestContext
    payload: str
    archive_end: int


# A worker owns one conversation and keeps at most the latest pending request.
_MEMORY_TASKS: dict[str, asyncio.Task[None]] = {}
_LATEST: dict[str, _SummaryRequest] = {}


def _still_current(request: _SummaryRequest) -> bool:
    recheck(request.context)
    thread = authorize(request.context, request.conversation_id)
    return thread.checkpoint_id == request.checkpoint_id


async def _summarize_memory_bg(thread_id: str) -> None:
    try:
        while request := _LATEST.pop(thread_id, None):
            try:
                if not await asyncio.to_thread(_still_current, request):
                    continue
                res = await structured(MemorySummaryResult, MEMORY_SUMMARY, request.payload)
                if res.summary.strip():
                    await asyncio.to_thread(
                        conv_repo.save_memory_if_idle,
                        request.conversation_id,
                        request.checkpoint_id,
                        res.summary.strip(),
                        request.archive_end,
                    )
            except Exception as exc:  # noqa: BLE001 - optional work must not fail the turn
                logger.warning("memory summary skipped: %s", type(exc).__name__)
    finally:
        _LATEST.pop(thread_id, None)
        _MEMORY_TASKS.pop(thread_id, None)


def schedule_memory_summary(
    conversation_id: str,
    thread_id: str,
    checkpoint_id: str,
    context: RequestContext,
    state: dict,
) -> None:
    if not context.can_send_query_externally:
        return
    roles = state.get("turn_roles", {})
    if roles.get(state.get("turn_id")) != "business":
        return
    if thread_id not in _MEMORY_TASKS and len(_MEMORY_TASKS) >= MAX_SUMMARY_TASKS:
        return  # The next turn can retry from the same unarchived position.
    messages = filter_business_messages(
        state["messages"], topic_start_idx=state.get("topic_start_idx", 0), turn_roles=roles
    )
    start = state.get("summarized_count", 0)
    end = min(len(messages) - MAX_HISTORY_MESSAGES, start + MAX_ARCHIVE_MESSAGES)
    if end - start < MEMORY_SUMMARY_BATCH_SIZE:
        return
    parts = []
    summary = state.get("memory_summary", "").strip()
    if summary:
        parts.append(f"已有记忆摘要：{summary}")
    parts.append("需要归档的较早对话：\n" + "\n".join(_format_history_lines(messages[start:end])))
    _LATEST[thread_id] = _SummaryRequest(
        conversation_id, checkpoint_id, context, "\n\n".join(parts), end
    )
    if thread_id not in _MEMORY_TASKS:
        _MEMORY_TASKS[thread_id] = asyncio.create_task(_summarize_memory_bg(thread_id))


async def drain_memory_tasks() -> None:
    loop = asyncio.get_running_loop()
    while pending := [t for t in _MEMORY_TASKS.values() if t.get_loop() is loop]:
        await asyncio.gather(*pending, return_exceptions=True)
