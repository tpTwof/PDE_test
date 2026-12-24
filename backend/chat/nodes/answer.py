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


def retrieve_evidence(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    start = perf_counter()
    q = state["queries"][0]
    result = knowledge.retrieve_evidence(runtime.context, q)
    trace = AnswerPartTrace(
        kb_ids=q.kb_ids,
        intent=q.intent,
        hits=result.hits,
        elapsed_ms=int((perf_counter() - start) * 1000),
    )
    return {"retrievals": {1: result}, "traces": [trace]}


def evaluate_evidence(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    q = state["queries"][0]
    c = q.constraints
    result = state["retrievals"].get(1, RetrievalResult())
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
        elif len(docs) > 1:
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
            return {"decisions": [EvidenceDecision(outcome="sufficient", refs=refs[:1])]}
    part = DraftAnswerPart(status=status, text=text, mode=result.mode, choices=choices)
    return {
        "parts": [part],
        "decisions": [EvidenceDecision(outcome=status, prompt=text, refs=refs if choices else [])],
    }


async def generate_answer(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    ctx = runtime.context
    result = state["retrievals"][1]
    ref = state["decisions"][0].refs[0]
    _, evidence = knowledge.read_evidence(ctx, ref)
    q = state["queries"][0]
    original = evidence.original
    part = DraftAnswerPart(status="evidence_only", text=original, mode=result.mode, refs=[ref])
    cells = evidence.cells
    if evidence.location.table_no and not cells:
        return {"parts": [part]}
    latest = state["messages"][-1].text
    field = explicit_column(latest, cells)
    if not field:
        try:
            recheck(ctx)
            knowledge.verify_access(ctx, [ref], "generate")
        except Failure as exc:
            if exc.status != 404:
                raise
            if cells:
                field = infer_local_column(latest, cells)
                if not field and latest != q.text and not latest.endswith(("?", "？")):
                    field = explicit_column(q.text, cells) or infer_local_column(q.text, cells)
            if not field:
                part.degraded = ["generation_disabled"]
        else:
            try:
                if cells:
                    field = await select_column(q.text, cells)
                    if not field:
                        part.degraded = ["generation_failed"]
                else:
                    reply = await structured(
                        QuoteResult, QUOTE, f"问题：{q.text}\n证据：{original}"
                    )
                    if reply.quote == original:
                        part.status = "answered"
                    else:
                        part.degraded = ["generation_failed"]
            except (ValueError, OutputParserException, OpenAIError, TimeoutError):
                part.degraded = ["generation_failed"]
    if field and cells.get(field):
        part.status = "answered"
        part.text = f"{field}为{cells[field]}。"
    return {"parts": [part]}


def finish(state: ChatState) -> dict:
    q = state["queries"][0]
    part = state["parts"][0]
    refs = state["decisions"][0].refs
    updates = {
        "messages": [AIMessage(content=part.text)],
        "pending_clarifications": [q] if part.status == "clarify" else [],
    }
    if refs:
        updates["confirmed_contexts"] = [
            ConfirmedContext(topic=q.text, constraints=q.constraints, refs=refs)
        ]
    if not state["traces"]:
        updates["traces"] = [
            AnswerPartTrace(kb_ids=q.kb_ids, intent=q.intent, hits=[], elapsed_ms=0)
        ]
    else:
        trace = state["traces"][0].model_copy(deep=True)
        for hit in trace.hits:
            hit.is_cited = any(r.evidence_id == hit.evidence_id for r in part.refs)
        updates["traces"] = [trace]
    return updates
