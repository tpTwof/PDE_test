import asyncio
import logging
from dataclasses import dataclass
from time import perf_counter

import anyio
import httpx
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from openai import OpenAIError

from backend.auth.schema import RequestContext
from backend.auth.service import recheck
from backend.conversation import repository as conv_repo
from backend.conversation.schema import DraftAnswerPart
from backend.conversation.service import authorize
from backend.core import timing
from backend.core.config import settings
from backend.core.exceptions import Failure
from backend.infrastructure.llm import stream_structured, structured
from backend.infrastructure.verifier import verify
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.schema import RetrievalResult

from ..access import check_lease, recheck_turn
from ..events import TurnDeltaEvent, channel, emit, progress
from ..prompts.templates import MEMORY_SUMMARY, RAG_ANSWER, RAG_ANSWER_COMPACT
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
    seen = set()
    for ref in refs:
        if len(picked) >= MAX_CONTEXT_REFS:
            break
        if settings.deduplicate_evidence:
            key = (ref.version_id, ref.revision, ref.evidence_id)
            if key in seen:
                continue
            seen.add(key)
        ev = ev_by_id.get(ref.evidence_id)
        length = len(ev.original) if ev else 0
        if picked and budget + length > MAX_CONTEXT_CHARS:
            break
        picked.append(ref)
        budget += length
    return picked or refs[:1]


_retrieval_slots = anyio.CapacityLimiter(settings.retrieval_concurrency)
_generation_slots = anyio.CapacityLimiter(settings.generation_concurrency)
_verification_slots = anyio.CapacityLimiter(settings.verifier_concurrency)


async def _parallel(jobs):
    tasks = [asyncio.create_task(job) for job in jobs]
    try:
        return await asyncio.gather(*tasks)
    finally:
        with anyio.CancelScope(shield=True):
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def retrieve_evidence(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    retrievals: dict[int, RetrievalResult] = {}
    queries = state["queries"]
    await progress("retrieving", "正在检索制度", part_count=len(queries))

    async def retrieve(q):
        timing.branch(q.part_no)
        result = RetrievalResult()
        start = perf_counter()
        if q.intent in RETRIEVAL_INTENTS:

            def lookup():
                timing.mark("retrieval_wait", start=start)
                check_lease()

                def reranking():
                    anyio.from_thread.run(progress, "reranking", "正在精排证据", q.part_no)

                with timing.span("retrieval"):
                    return knowledge.retrieve_evidence(runtime.context, q, on_rerank=reranking)

            result = await anyio.to_thread.run_sync(lookup, limiter=_retrieval_slots)
            timing.mark(
                "retrieval_result",
                mode=result.mode,
                degraded=result.degraded,
                candidates=len(result.hits),
                **result.metrics.model_dump(),
            )
            retrievals[q.part_no] = result
        return AnswerPartTrace(
            part_no=q.part_no,
            kb_ids=q.kb_ids,
            intent=q.intent,
            hits=result.hits,
            elapsed_ms=int((perf_counter() - start) * 1000),
            **result.metrics.model_dump(),
        )

    traces = await _parallel(retrieve(q) for q in queries)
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


def _authorized_candidates(ctx, refs):
    recheck_turn(ctx)
    items = [(ref, *knowledge.read_evidence(ctx, ref)) for ref in refs]
    try:
        knowledge.verify_access(ctx, refs, "generate")
    except Failure as exc:
        if exc.status != 404:
            raise
        knowledge.verify_access(ctx, refs, "read")
        return items, False
    return items, True


def _cited_items(reply, items):
    cited = {}
    for idx in reply.cited_indices:
        if not 1 <= idx <= len(items):
            return []
        ref, doc, ev = items[idx - 1]
        cited.setdefault((ref.version_id, ref.revision, ref.evidence_id), (ref, doc, ev))
    return list(cited.values())


def _recheck_generation(ctx, refs):
    recheck_turn(ctx)
    knowledge.verify_access(ctx, refs, "generate")


async def _synthesize(ctx, question, q, refs, result, trace):
    number = q.part_no
    base = {"part_no": number, "mode": result.mode}
    reason = ""
    cited = []
    instruction = RAG_ANSWER_COMPACT if settings.compact_answer_prompt else RAG_ANSWER
    for attempt in (1, 2):
        timing.branch(number, attempt)
        seq = 0
        checked_at = 0.0

        async def send(text, attempt=attempt):
            nonlocal seq, checked_at
            if perf_counter() - checked_at >= 0.5:
                await asyncio.to_thread(_recheck_generation, ctx, refs)
                checked_at = perf_counter()
            for offset in range(0, len(text), 512):
                seq += 1
                await emit(
                    TurnDeltaEvent(
                        part_no=number, attempt=attempt, seq=seq, delta=text[offset : offset + 512]
                    )
                )

        async with timing.slot(_generation_slots, "generate_wait"):
            with timing.span("evidence_recheck"):
                items, allowed = await asyncio.to_thread(_authorized_candidates, ctx, refs)
            if not allowed:
                if attempt > 1:
                    raise Failure(404)
                reason = "generation_disabled"
                break
            with timing.span("generate_prepare"):
                payload = (
                    f"用户原问题：{question}\n检索子问：{q.text}\n\n"
                    f"候选证据：\n{_format_evidence_block(items)}"
                )
                if attempt == 2:
                    trace.retry_count = 1
                    payload += (
                        "\n上次输出未通过"
                        + ("事实核验" if reason == "verification_failed" else "结构校验")
                        + "，请重新对照原文作答，无法确认时拒答。"
                    )
            if attempt == 1:
                await progress("generating", "正在生成回答", number, attempt)
            try:
                async with asyncio.timeout(settings.deepseek_timeout):
                    with timing.span("generate", input_chars=len(payload) + len(instruction)):
                        if channel.get() is None:
                            reply = await structured(RagAnswerResult, instruction, payload)
                        else:
                            reply = await stream_structured(
                                RagAnswerResult, instruction, payload, send
                            )
                await progress("checking", "正在核对引用与回答格式", number, attempt)
                if not reply.answer.strip():
                    raise ValueError("Blank answer")
            except (OpenAIError, TimeoutError, httpx.HTTPError):
                reason = "generation_failed"
                break
            except (ValueError, OutputParserException):
                reply = None
                reason = "generation_failed"

        if reply is not None:
            with timing.span("citation_check"):
                cited = _cited_items(reply, items)
            if not reply.answerable or not cited:
                await progress(
                    "checking",
                    "缺少有效依据，无法回答",
                    number,
                    attempt,
                    state="refused",
                    reset=True,
                    reason="no_evidence",
                )
                return DraftAnswerPart(
                    **base,
                    status="no_evidence",
                    text="当前资料中没有足够依据，无法回答该问题。请补充更具体的问题或文件编号。",
                    degraded=result.degraded,
                )
            await progress("verifying", "正在核验回答与原文的一致性", number, attempt)
            start = perf_counter()
            try:
                async with (
                    asyncio.timeout(settings.verifier_timeout),
                    timing.slot(_verification_slots, "verify_wait"),
                ):
                    # The policy may have changed while waiting for a verification slot.
                    with timing.span("verify_recheck"):
                        await asyncio.to_thread(_recheck_generation, ctx, refs)
                    with timing.span("verify"):
                        trace.verification_status = await verify(
                            q.text,
                            reply.answer,
                            [
                                f"《{doc.title}》（{doc.document_no} {doc.version}，{ev.location.label}）\n"
                                f"{ev.original[:MAX_CONTEXT_CHARS]}"
                                for _, doc, ev in cited
                            ],
                            external_authorized=ctx.can_send_query_externally,
                        )
            except TimeoutError:
                trace.verification_status = "unavailable"
            timing.mark("verify_result", outcome=trace.verification_status)
            trace.verification_elapsed_ms += int((perf_counter() - start) * 1000)
            if trace.verification_status == "supported":
                return DraftAnswerPart(
                    **base,
                    status="answered",
                    text=reply.answer.strip(),
                    refs=[r for r, _, _ in cited],
                    degraded=result.degraded,
                )
            if trace.verification_status == "unavailable":
                reason = "verification_unavailable"
                break
            reason = "verification_failed"

        if attempt == 1:
            label = "语义核验" if reason == "verification_failed" else "格式校验"
            await progress(
                "generating",
                label + "未通过，正在重新生成（1/1）",
                number,
                2,
                state="retry",
                reset=True,
                reason=reason,
            )

    await progress(
        "checking",
        {
            "verification_unavailable": "核验暂不可用，正在返回原文",
            "verification_failed": "核验未通过，正在返回原文",
            "generation_disabled": "正在返回授权原文",
            "generation_failed": "生成失败，正在返回原文",
        }[reason],
        number,
        attempt,
        state="fallback",
        reset=True,
        reason=reason,
    )
    # A model citation identifies a relevant passage, never a verified answer.
    # Only use the current authorized candidate list, including after a retry.
    preferred = {ref.evidence_id: i for i, (ref, _, _) in enumerate(cited)}
    ref, _, evidence = min(
        items, key=lambda item: preferred.get(item[0].evidence_id, len(preferred))
    )
    return DraftAnswerPart(
        **base,
        status="evidence_only",
        text=evidence.original[:MAX_CONTEXT_CHARS],
        refs=[ref],
        degraded=[*result.degraded, reason],
    )


async def generate_answer(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    question = state["messages"][-1].text.strip()
    ready = {p.part_no: p for p in state.get("parts", [])}
    traces = {t.part_no: t.model_copy(deep=True) for t in state["traces"]}
    decisions = {d.part_no: d for d in state["decisions"]}
    slots = asyncio.Semaphore(settings.generation_per_turn)

    async def generate(q):
        n = q.part_no
        if n in ready:
            return ready[n]
        timing.branch(n)
        async with timing.slot(slots, "turn_generate_wait"):
            return await _synthesize(
                runtime.context, question, q, decisions[n].refs, state["retrievals"][n], traces[n]
            )

    parts = await _parallel(generate(q) for q in state["queries"])
    return {"parts": parts, "traces": list(traces.values())}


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
    turn_id: str | None = None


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
                with timing.summary(request.context.request_id, request.turn_id):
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
        conversation_id, checkpoint_id, context, "\n\n".join(parts), end, state.get("turn_id")
    )
    if thread_id not in _MEMORY_TASKS:
        _MEMORY_TASKS[thread_id] = asyncio.create_task(_summarize_memory_bg(thread_id))


async def drain_memory_tasks() -> None:
    loop = asyncio.get_running_loop()
    while pending := [t for t in _MEMORY_TASKS.values() if t.get_loop() is loop]:
        await asyncio.gather(*pending, return_exceptions=True)
