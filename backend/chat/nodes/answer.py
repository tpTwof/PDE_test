import asyncio
import logging
import re
from dataclasses import dataclass
from time import perf_counter

import anyio
import httpx
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from openai import APITimeoutError, OpenAIError

from backend.auth.schema import RequestContext
from backend.auth.service import recheck
from backend.chat import query_context
from backend.conversation import repository as conv_repo
from backend.conversation.schema import Clarification, ClarificationOption, DraftAnswerPart
from backend.conversation.service import authorize
from backend.core import timing
from backend.core.config import model_role, settings
from backend.core.exceptions import Failure
from backend.core.schema import new_id
from backend.infrastructure.llm import stream_structured, structured
from backend.infrastructure.verifier import verify
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.schema import RetrievalResult

from ..access import check_lease
from ..events import TurnDeltaEvent, channel, emit, progress
from ..evidence_scope import (
    authorize_scope,
    message_sources,
    recheck_scope,
    recheck_summary,
    reliable_excerpts,
)
from ..plan_evidence import _candidate_key, _normal
from ..prompts.templates import MEMORY_SUMMARY, RAG_ANSWER, RAG_ANSWER_COMPACT, SCOPED_ANSWER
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


def _clarification_options(ctx, docs, versions, field):
    groups = {}
    for doc in docs:
        groups.setdefault(getattr(doc, field), []).append(versions[doc.version_id])
    allowed = knowledge.allowed_groups(ctx, groups, "generate")
    embeddable = (
        knowledge.allowed_groups(ctx, groups, "embed") if ctx.can_send_query_externally else set()
    )
    return [
        {
            "id": new_id(),
            "label": label,
            "delta": {field: label},
            "versions": {r.version_id: r.revision for r in refs},
            "refs": [r.model_dump() for r in refs],
            "external_allowed": label in allowed,
            "embedding_allowed": label in embeddable,
        }
        for label, refs in sorted(groups.items())
        if label.strip() and len(label) <= 200
    ]


def evaluate_evidence(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    contexts = list(state.get("clarification_contexts", []))
    by_id = {c["id"]: c for c in contexts}
    resolved_ids = {c["id"] for c in state.get("resolved_contexts", [])}
    legacy_id = state.get("resolving_id")
    if legacy_id and not resolved_ids and not any(q.plan_invalid for q in state["queries"]):
        resolved_ids.add(legacy_id)
    contexts = [c for c in contexts if c["id"] not in resolved_ids]
    decisions: list[EvidenceDecision] = []
    parts: list[DraftAnswerPart] = []
    raw_text = state["messages"][-1].text.strip()
    catalog = None
    for q in state["queries"]:
        resolving = by_id.get(
            q.base_query_id or (legacy_id if len(state["queries"]) == 1 else None)
        )
        c = q.constraints
        result = state["retrievals"].get(q.part_no, RetrievalResult())
        refs = result.refs
        options = []
        field = None
        clarification = None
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
                    field = "factory"
                    text = "有多份不同工厂的版本符合条件，你要查哪个工厂的版本？"
                else:
                    field = "document_no"
                    text = "有多份文件符合条件，请指定需要查询的文件编号。"
                options = _clarification_options(runtime.context, docs, versions, field)
                if len(options) < 2:
                    options = []
                    text = "现有资料无法唯一区分，请补充版本或重述完整问题。"
            else:
                chosen = _select_context_refs(result)
                decisions.append(
                    EvidenceDecision(part_no=q.part_no, outcome="sufficient", refs=chosen)
                )
                continue
        if status == "clarify":
            if q.plan_invalid and resolving:
                options = resolving["options"]
                item = resolving
            elif not q.plan_invalid:
                saved = q.model_dump()
                if not runtime.context.can_send_query_externally:
                    saved["local_only"] = True
                item = {
                    "id": new_id(),
                    "turn_id": state["turn_id"],
                    "epoch": state.get("topic_epoch", 1),
                    "query": saved,
                    "field": field,
                    "options": options,
                    "complete": {v for o in options for v in o["versions"]}
                    == {r.version_id for r in refs},
                    "prompt": text,
                }
                if (
                    resolving
                    and resolving["field"] == field
                    and resolving["query"]["constraints"] == item["query"]["constraints"]
                    and [o["versions"] for o in resolving["options"]]
                    == [o["versions"] for o in options]
                ):
                    text = item["prompt"] = "仍无法唯一区分，请指定文件编号或重述完整问题。"
                contexts.append(item)
            if options:
                clarification = Clarification(
                    id=item["id"],
                    options=[ClarificationOption(id=o["id"], label=o["label"]) for o in options],
                )
        choices = [o["label"] for o in options] or None
        parts.append(
            DraftAnswerPart(
                clarification=clarification,
                reason_code=(
                    "plan_invalid"
                    if q.plan_invalid
                    else "no_visible_evidence"
                    if status == "no_evidence"
                    else None
                ),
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
    return {"parts": parts, "decisions": decisions, "clarification_contexts": contexts}


def _format_evidence_block(cand_items: list) -> str:
    blocks: list[str] = []
    for idx, (_ref, doc, ev) in enumerate(cand_items, 1):
        header = f"[{idx}] 《{doc.title}》（{doc.document_no} {doc.version}，{ev.location.label}）"
        blocks.append(f"{header}\n{ev.original[:MAX_CONTEXT_CHARS]}")
    return "\n\n".join(blocks)


def _cited_items(reply, items):
    cited = {}
    for idx in reply.cited_indices:
        if not 1 <= idx <= len(items):
            return []
        ref, doc, ev = items[idx - 1]
        cited.setdefault((ref.version_id, ref.revision, ref.evidence_id), (ref, doc, ev))
    return list(cited.values())


def _scoped_question(q: Subquery) -> str:
    if not q.scope_label:
        return q.text
    return f"{q.text}\n本项范围：{q.scope_label}"


def _mentions_other_target(q: Subquery, peers: list[Subquery], text: str, cited: list) -> bool:
    """Reject isolated sibling claims. Leave mixed sentences to the scoped verifier."""

    def labels(query: Subquery) -> set[str]:
        c = query.constraints
        names = {_normal(c.stage), _normal(c.factory), _candidate_key("factory", c.factory)}
        return {name for name in names if name}

    own = labels(q)
    for _, doc, _ in cited:
        factory = getattr(doc, "factory", None)
        own.update(
            filter(None, (_normal(doc.title), _normal(factory), _candidate_key("factory", factory)))
        )
    others = {name for peer in peers for name in labels(peer)} - own
    if not others:
        return False
    names = re.compile("|".join(map(re.escape, sorted(own | others, key=len, reverse=True))))
    sources = [_normal(ev.original[:MAX_CONTEXT_CHARS]) for _, _, ev in cited]
    for sentence in re.split(r"[。！？!?；;\n]", text):
        sentence = _normal(sentence)
        matches = list(names.finditer(sentence))
        if any(m[0] in own for m in matches):
            continue
        for m in matches:
            # A cited condition must share context, not merely a target's name.
            start, end = m.span()
            # When the action leading into an embedded noun is itself grounded,
            # leave the noun's meaning to the semantic scope check.
            if start and end < len(sentence) and any(sentence[:start] in s for s in sources):
                continue
            phrases = []
            if start:
                phrases.append(sentence[start - 1 : end])
            # A paraphrase can insert a linking character inside a compound.
            # Leave this short alignment to the semantic verifier.
            for char in sentence[end : end + (2 if start else 1)]:
                if not char.isalnum():
                    break
                phrases.append(m[0] + char)
            if not any(phrase in source for source in sources for phrase in phrases):
                return True
    return False


async def _review(ctx, q, reply, cited, scope, trace, *, correction=False):
    started = perf_counter()
    try:
        async with (
            asyncio.timeout(model_role("verifier").timeout),
            timing.slot(_verification_slots, "verify_wait"),
        ):
            with timing.span("verify_recheck"):
                await asyncio.to_thread(recheck_scope, ctx, scope)
            with timing.span("verify"):
                outcome = await verify(
                    _scoped_question(q),
                    reply.answer,
                    [
                        f"《{doc.title}》（{doc.document_no} {doc.version}，{ev.location.label}）\n"
                        f"{ev.original[:MAX_CONTEXT_CHARS]}"
                        for _, doc, ev in cited
                    ],
                    external_authorized=scope.external,
                    scoped=bool(q.scope_label),
                    **({"correction": True} if correction else {}),
                )
    except TimeoutError:
        outcome = "unavailable"
    timing.mark("verify_result", outcome=outcome)
    trace.verification_status = outcome
    trace.verification_elapsed_ms += int((perf_counter() - started) * 1000)
    return outcome


def _transport_failure(exc):
    if isinstance(exc, (TimeoutError, httpx.TimeoutException, APITimeoutError)):
        return "generation_timeout"
    if getattr(getattr(exc, "response", None), "status_code", None) == 429:
        return "provider_rate_limited"
    return "generation_unavailable"


async def _synthesize(ctx, q, refs, result, trace, *, peers=None):
    number = q.part_no
    base = {"part_no": number, "mode": result.mode}
    reason = ""
    with timing.span("evidence_recheck"):
        scope = await asyncio.to_thread(authorize_scope, ctx, q, refs, result)
    instruction = RAG_ANSWER_COMPACT if settings.compact_answer_prompt else RAG_ANSWER
    if q.scope_label:
        instruction += SCOPED_ANSWER
    for attempt in (1, 2):
        timing.branch(number, attempt)
        cited = []
        seq = 0
        checked_at = 0.0

        async def send(text, attempt=attempt):
            nonlocal seq, checked_at
            if not seq and q.scope_label:
                text = f"【{q.scope_label}】\n{text}"
            if perf_counter() - checked_at >= 0.5:
                await asyncio.to_thread(recheck_scope, ctx, scope)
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
                if scope.blocked:
                    reason = scope.blocked
                    break
                await asyncio.to_thread(recheck_scope, ctx, scope)
                items = scope.candidates
            with timing.span("generate_prepare"):
                payload = f"检索子问：{_scoped_question(q)}\n\n候选证据：\n{_format_evidence_block(items)}"
                if attempt == 2:
                    trace.retry_count = 1
                    payload += (
                        "\n上次输出未通过"
                        + {
                            "verification_failed": "事实核验，请重新核对每项事实和例外",
                            "citation_invalid": "引用校验，肯定回答的 cited_indices 必须非空且为本次候选范围内的正整数",
                            "generation_invalid": "结构校验，请返回 answerable 布尔值、非空 answer 和 cited_indices 数组",
                        }[reason]
                        + "。无法确认时请拒答。"
                    )
            if attempt == 1:
                await progress("generating", "正在生成回答", number, attempt)
            try:
                async with asyncio.timeout(model_role("generation").timeout):
                    with timing.span("generate", input_chars=len(payload) + len(instruction)):
                        if channel.get() is None:
                            reply = await structured(RagAnswerResult, instruction, payload)
                        else:
                            reply = await stream_structured(
                                RagAnswerResult, instruction, payload, send
                            )
                await progress("checking", "正在核对引用与回答格式", number, attempt)
            except (OpenAIError, TimeoutError, httpx.HTTPError, RuntimeError) as exc:
                reason = _transport_failure(exc)
                break
            except (ValueError, OutputParserException):
                reply = None
                reason = "generation_invalid"

        if reply is not None:
            with timing.span("citation_check"):
                cited = _cited_items(reply, items)
            if not reply.answerable and (not reply.cited_indices or cited):
                reason = "insufficient_support"
                break
            if not cited:
                reason = "citation_invalid"
            else:
                await progress("verifying", "正在核验回答与原文的一致性", number, attempt)
                if peers and _mentions_other_target(q, peers, reply.answer, cited):
                    verdict = trace.verification_status = "insufficient"
                else:
                    verdict = await _review(ctx, q, reply, cited, scope, trace)
                if verdict == "invalid" and not trace.retry_count:
                    trace.retry_count = 1
                    await progress(
                        "verifying", "正在重新核验（1/1）", number, attempt, state="retry"
                    )
                    verdict = await _review(ctx, q, reply, cited, scope, trace, correction=True)
                if verdict == "supported":
                    await asyncio.to_thread(recheck_scope, ctx, scope)
                    return DraftAnswerPart(
                        **base,
                        status="answered",
                        text=reply.answer.strip(),
                        refs=[r for r, _, _ in cited],
                        degraded=result.degraded,
                    )
                if verdict in {"unavailable", "invalid", "rate_limited"}:
                    reason = (
                        "provider_rate_limited"
                        if verdict == "rate_limited"
                        else "verification_unavailable"
                    )
                    break
                reason = "verification_failed"
                if trace.retry_count:
                    break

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

    insufficient = reason == "insufficient_support"
    excerpts = await asyncio.to_thread(
        reliable_excerpts, ctx, q, scope, result, cited, require_row=insufficient
    )
    await progress(
        "checking",
        "正在返回授权原文" if excerpts else "未找到可核对的原文",
        number,
        attempt,
        state="refused" if insufficient and not excerpts else "fallback",
        reset=True,
        reason=reason,
    )
    if not excerpts:
        message = {
            "insufficient_support": "当前资料中没有足够依据，无法回答该问题",
            "external_query_disabled": "当前环境未开启外部生成",
            "document_external_restricted": "相关资料受外发策略限制",
            "generation_timeout": "模型响应超时",
            "provider_rate_limited": "模型服务繁忙",
            "generation_unavailable": "暂时无法连接生成服务",
            "generation_invalid": "模型返回的格式异常",
            "citation_invalid": "无法核对模型引用",
            "verification_unavailable": "暂时无法核验生成内容",
            "verification_failed": "生成内容未通过原文核验",
        }[reason]
        return DraftAnswerPart(
            **base,
            status="no_evidence",
            text=message
            + ("。请补充查询条件。" if insufficient else "，且未找到可核对的相关原文。"),
            reason_code=reason,
            degraded=result.degraded,
        )
    originals = list(dict.fromkeys(ev.original for _, ev in excerpts))
    per_source = (MAX_CONTEXT_CHARS - 2 * (len(originals) - 1)) // len(originals)
    legacy = (
        reason
        if reason.startswith("verification_")
        else ("generation_disabled" if scope.blocked else "generation_failed")
    )
    return DraftAnswerPart(
        **base,
        status="evidence_only",
        text="\n\n".join(text[:per_source] for text in originals),
        refs=[ref for ref, _ in excerpts],
        reason_code=reason,
        degraded=result.degraded if insufficient else [*result.degraded, legacy],
    )


async def generate_answer(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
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
                runtime.context,
                q,
                decisions[n].refs,
                state["retrievals"][n],
                traces[n],
                peers=state["queries"],
            )

    parts = await _parallel(generate(q) for q in state["queries"])
    if (
        len(parts) == 1
        and not state["queries"][0].scope_label
        and parts[0].status == "no_evidence"
        and parts[0].reason_code
        in {
            "generation_timeout",
            "provider_rate_limited",
            "generation_unavailable",
            "generation_invalid",
            "citation_invalid",
            "verification_unavailable",
            "verification_failed",
        }
    ):
        raise Failure(503, parts[0].text)
    return {"parts": parts, "traces": list(traces.values())}


async def finish(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    queries = state["queries"]
    parts_by_no = {p.part_no: p for p in state["parts"]}
    ordered_parts = []
    for q in queries:
        part = parts_by_no[q.part_no]
        if q.scope_label:
            part = part.model_copy(update={"text": f"【{q.scope_label}】\n{part.text}"})
        ordered_parts.append(part)
    turn_id = state["turn_id"]
    local = bool(state.get("local_only") or any(q.local_only for q in queries))
    human = state["messages"][-1]
    human = human.model_copy(
        update={
            "additional_kwargs": {
                **human.additional_kwargs,
                "local_only": local,
                "external_allowed": runtime.context.can_send_query_externally and not local,
            }
        }
    )
    assistant_message = AIMessage(
        content="\n\n".join(p.text for p in ordered_parts),
        additional_kwargs={
            "turn_id": turn_id,
            "sources": await asyncio.to_thread(
                message_sources, runtime.context, queries, state["decisions"], ordered_parts
            ),
        },
    )

    turn_role = classify_turn_role(queries)
    turn_roles = {**state.get("turn_roles", {}), turn_id: turn_role}

    pending_clarifications = [
        Subquery.model_validate(c["query"]) for c in state.get("clarification_contexts", [])
    ]

    updates: dict = {
        "parts": ordered_parts,
        "messages": [human, assistant_message],
        "turn_roles": turn_roles,
        "pending_clarifications": pending_clarifications,
    }
    updates["query_contexts"] = await asyncio.to_thread(
        query_context.remember, state, runtime.context
    )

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
    messages: list
    summary: str
    archive_end: int
    source_refs: list[dict]
    turn_id: str | None = None


# A worker owns one conversation and keeps at most the latest pending request.
_MEMORY_TASKS: dict[str, asyncio.Task[None]] = {}
_LATEST: dict[str, _SummaryRequest] = {}


def _summary_input(request: _SummaryRequest):
    recheck(request.context)
    thread = authorize(request.context, request.conversation_id)
    if thread.checkpoint_id != request.checkpoint_id:
        return None
    refs = list(request.source_refs)
    lines = _format_history_lines(request.messages, request.context, source_refs=refs)
    if not lines:
        return None
    parts = []
    if request.summary:
        parts.append(f"已有记忆摘要：{request.summary}")
    parts.append("需要归档的较早对话：\n" + "\n".join(lines))
    unique = {(r["version_id"], r["revision"], r["evidence_id"]): r for r in refs}
    sources = list(unique.values())
    recheck_summary(request.context, sources)
    return "\n\n".join(parts), sources


async def _summarize_memory_bg(thread_id: str) -> None:
    try:
        while request := _LATEST.pop(thread_id, None):
            try:
                with timing.summary(request.context.request_id, request.turn_id):
                    prepared = await asyncio.to_thread(_summary_input, request)
                    if not prepared:
                        continue
                    payload, refs = prepared
                    res = await structured(MemorySummaryResult, MEMORY_SUMMARY, payload)
                    if res.summary.strip():
                        await asyncio.to_thread(
                            conv_repo.save_memory_if_idle,
                            request.conversation_id,
                            request.checkpoint_id,
                            res.summary.strip(),
                            request.archive_end,
                            refs,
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
    if model_role("summary").is_external and not context.can_send_query_externally:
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
    summary = state.get("memory_summary", "").strip()
    _LATEST[thread_id] = _SummaryRequest(
        conversation_id,
        checkpoint_id,
        context,
        messages[start:end],
        summary,
        end,
        list(state.get("memory_refs", [])) if summary else [],
        state.get("turn_id"),
    )
    if thread_id not in _MEMORY_TASKS:
        _MEMORY_TASKS[thread_id] = asyncio.create_task(_summarize_memory_bg(thread_id))


async def drain_memory_tasks() -> None:
    loop = asyncio.get_running_loop()
    while pending := [t for t in _MEMORY_TASKS.values() if t.get_loop() is loop]:
        await asyncio.gather(*pending, return_exceptions=True)
