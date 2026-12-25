from time import perf_counter

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from openai import OpenAIError

from backend.auth.schema import RequestContext
from backend.auth.service import recheck
from backend.conversation.schema import DraftAnswerPart
from backend.core.exceptions import Failure
from backend.infrastructure.llm import structured
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.schema import RetrievalResult

from ..prompts.templates import QUOTE
from ..schema import AnswerPartTrace, ConfirmedContext, EvidenceDecision, QuoteResult
from ..state import ChatState
from .table import explicit_column, infer_local_column, select_column

MAX_CONFIRMED_CONTEXTS = 8
MAX_CONTEXT_REFS = 5
MAX_CONTEXT_CHARS = 800


def _select_context_refs(result: RetrievalResult) -> list:
    """Pick up to 5 refs within an 800-char budget; stop at 1 when Top 1 is high-confidence."""
    refs = result.refs
    if len(refs) <= 1:
        return refs[:1]
    ev_by_id = {e.evidence_id: e for e in result.evidence}
    if result.hits:
        top = result.hits[0]
        if top.keyword_rank == 1 and top.vector_rank == 1:
            return refs[:1]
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
    for q in state["queries"]:
        c = q.constraints
        result = state["retrievals"].get(q.part_no, RetrievalResult())
        refs = result.refs
        choices = None
        status = "no_evidence"
        text = "在你可查阅的资料中没有找到足够依据。请核对文件编号或补充查询条件。"
        if q.intent == "unclear":
            status, text = "clarify", "你想查哪份制度或哪个业务环节？可以补充主题或文件编号。"
        elif q.intent in ("personal_status", "action_request", "unsupported"):
            status, text = "unsupported", "我只能查询制度和流程，无法查看个人进度或代办业务。"
        elif refs:
            versions = {r.version_id: r for r in refs}
            docs = [knowledge.read_evidence(runtime.context, r)[0] for r in versions.values()]
            factories = sorted({d.factory for d in docs})
            tables = sorted({e.location.table_no for e in result.evidence if e.location.table_no})
            if len(docs) > 1 and len({d.document_id for d in docs}) < len(docs):
                status = "no_evidence"
            elif len(docs) > 1 and (c.table_no or c.stage or c.row_no or result.mode == "exact"):
                status = "clarify"
                if len(factories) > 1 and len({(d.topic, d.kind) for d in docs}) == 1:
                    choices = factories
                    text = "你要查哪个工厂的版本？"
                else:
                    choices = [d.document_no for d in docs]
                    text = "有多份文件符合条件，请指定文件编号。"
            elif len(tables) > 1 and (c.stage or c.row_no) and not c.table_no:
                status, text, choices = "clarify", "你想查询哪张表？", [f"表 {n}" for n in tables]
            elif c.table_no and not c.stage and not c.row_no and len(refs) > 1:
                status, text, choices = (
                    "clarify",
                    "请指定表中的环节或数据行。",
                    [f"第 {r} 行" for r in sorted({e.location.row_no for e in result.evidence})],
                )
            elif len(refs) == 1 or not (c.table_no or c.stage or c.row_no):
                chosen = (
                    refs[:1]
                    if (c.table_no or c.stage or c.row_no)
                    else _select_context_refs(result)
                )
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


async def generate_answer(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    ctx = runtime.context
    latest_message = state["messages"][-1].text
    is_multi = len(state["queries"]) > 1
    parts_by_no = {p.part_no: p for p in state.get("parts", [])}
    decisions_by_no = {d.part_no: d for d in state["decisions"]}

    for q in state["queries"]:
        decision = decisions_by_no[q.part_no]
        if decision.outcome != "sufficient":
            continue
        result = state["retrievals"][q.part_no]
        cand_refs = decision.refs
        cand_items = [(r, knowledge.read_evidence(ctx, r)[1]) for r in cand_refs]
        ref, evidence = cand_items[0]
        original = evidence.original
        part = DraftAnswerPart(
            part_no=q.part_no,
            status="evidence_only",
            text=original,
            mode=result.mode,
            refs=[ref],
            degraded=list(result.degraded),
        )
        cells = evidence.cells
        if evidence.location.table_no and not cells:
            parts_by_no[q.part_no] = part
            continue
        latest = q.text if is_multi else latest_message
        field = explicit_column(latest, cells)
        if not field:
            try:
                recheck(ctx)
                knowledge.verify_access(ctx, cand_refs, "generate")
            except Failure as exc:
                if exc.status != 404:
                    raise
                if cells:
                    field = infer_local_column(latest, cells)
                    if not field and latest != q.text and not latest.endswith(("?", "？")):
                        field = explicit_column(q.text, cells) or infer_local_column(q.text, cells)
                if not field:
                    part.degraded.append("generation_disabled")
            else:
                try:
                    if cells:
                        field = await select_column(q.text, cells)
                        if not field:
                            part.degraded.append("generation_failed")
                    elif len(cand_items) == 1:
                        reply = await structured(
                            QuoteResult, QUOTE, f"问题：{q.text}\n证据：{original}"
                        )
                        if reply.quote == original:
                            part.status = "answered"
                        else:
                            part.degraded.append("generation_failed")
                    else:
                        snippets = "\n".join(
                            f"[{idx}] {ev.original}" for idx, (_, ev) in enumerate(cand_items, 1)
                        )
                        reply = await structured(
                            QuoteResult, QUOTE, f"问题：{q.text}\n候选证据：\n{snippets}"
                        )
                        matched = next(
                            (
                                (r, ev)
                                for r, ev in cand_items
                                if reply.quote and reply.quote in ev.original
                            ),
                            None,
                        )
                        if matched:
                            part.status = "answered"
                            part.text = reply.quote
                            part.refs = [matched[0]]
                        else:
                            part.degraded.append("generation_failed")
                except (ValueError, OutputParserException, OpenAIError, TimeoutError):
                    part.degraded.append("generation_failed")
        if field and cells.get(field):
            part.status = "answered"
            part.text = f"{field}为{cells[field]}。"
        parts_by_no[q.part_no] = part

    ordered = [parts_by_no[q.part_no] for q in state["queries"]]
    return {"parts": ordered}


def finish(state: ChatState) -> dict:
    queries = state["queries"]
    parts_by_no = {p.part_no: p for p in state["parts"]}
    decisions_by_no = {d.part_no: d for d in state["decisions"]}
    ordered_parts = [parts_by_no[q.part_no] for q in queries]

    updates: dict = {
        "messages": [AIMessage(content="\n\n".join(p.text for p in ordered_parts))],
        "pending_clarifications": [
            q for q in queries if parts_by_no[q.part_no].status == "clarify"
        ],
    }

    # Maintain bounded, recency-ordered confirmed_contexts across multi-part & long turns.
    new_contexts: list[ConfirmedContext] = []
    for q in queries:
        refs = decisions_by_no[q.part_no].refs
        if refs:
            new_contexts.append(
                ConfirmedContext(topic=q.text, constraints=q.constraints, refs=refs)
            )
    if new_contexts:
        prior = list(state.get("confirmed_contexts", []))
        merged: list[ConfirmedContext] = []
        seen_keys: set[tuple] = set()
        for item in new_contexts + prior:
            ref_key = tuple(sorted(r.version_id for r in item.refs))
            key = (
                ref_key,
                item.constraints.table_no,
                item.constraints.row_no,
                item.constraints.stage,
            )
            if key not in seen_keys:
                seen_keys.add(key)
                merged.append(item)
            if len(merged) >= MAX_CONFIRMED_CONTEXTS:
                break
        updates["confirmed_contexts"] = merged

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
