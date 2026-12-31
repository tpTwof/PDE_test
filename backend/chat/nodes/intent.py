import asyncio
import json
import logging
import unicodedata

import httpx
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import BaseMessage
from langgraph.runtime import Runtime
from openai import APITimeoutError, OpenAIError
from pydantic import ValidationError

from backend.auth.schema import RequestContext
from backend.chat import query_context
from backend.chat.access import recheck_turn
from backend.chat.plan_evidence import _mentions, _normal, validate_named_factories
from backend.chat.planning import (
    PlanningError,
    complete_row_factories,
    extract_constraints,
    has_multiple_identifiers,
    resolve_plan,
)
from backend.core import timing
from backend.core.config import model_role, settings
from backend.core.schema import new_id
from backend.infrastructure.llm import structured
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.retrieval.search import matches_title, narrow_documents
from backend.knowledge_base.schema import DocumentVersion, EvidenceRef, KnowledgeBaseEntry

from ..events import progress
from ..prompts.templates import QUERY_PLAN_CONTRACT, plan_instruction
from ..schema import (
    NON_RETRIEVAL_INTENTS,
    RETRIEVAL_INTENTS,
    ConstraintChange,
    ConstraintChanges,
    ContextRelation,
    PlannedSubquery,
    QueryPlanResult,
    Selection,
    Subquery,
    TurnRole,
)
from ..state import ChatState
from .router import match_l0_greeting, route_with_l1

logger = logging.getLogger(__name__)

MAX_HISTORY_MESSAGES = 12
MAX_UNARCHIVED_MESSAGES = 24
MAX_HISTORY_MSG_CHARS = 400
_PLAN_FIELDS = (
    QueryPlanResult.model_fields.keys()
    | PlannedSubquery.model_fields.keys()
    | ConstraintChange.model_fields.keys()
    | ConstraintChanges.model_fields.keys()
)


def _plan_error_locations(exc: ValidationError):
    # Unexpected property names may themselves contain arbitrary model output.
    for error in exc.errors(include_input=False)[:8]:
        path = tuple(
            item if isinstance(item, int) or item in _PLAN_FIELDS else "?" for item in error["loc"]
        )
        yield path, error["type"]


def trim_history_messages(
    messages: list[BaseMessage], *, max_messages: int = MAX_HISTORY_MESSAGES
) -> list[BaseMessage]:
    if len(messages) <= max_messages:
        return list(messages)
    return list(messages[-max_messages:])


def filter_business_messages(
    messages: list[BaseMessage],
    *,
    topic_start_idx: int,
    turn_roles: dict[str, TurnRole],
) -> list[BaseMessage]:
    """Return only business-role messages within the current topic epoch."""
    scoped = messages[topic_start_idx:] if topic_start_idx > 0 else list(messages)
    result: list[BaseMessage] = []
    for msg in scoped:
        tid = msg.additional_kwargs.get("turn_id")
        role = turn_roles.get(tid, "business") if tid else "business"
        if role == "business":
            result.append(msg)
    return result


def _format_history_lines(messages: list[BaseMessage], ctx=None, *, source_refs=None) -> list[str]:
    lines: list[str] = []
    for msg in messages:
        meta = msg.additional_kwargs
        if msg.type == "human":
            if meta.get("local_only") or not meta.get("external_allowed", ctx is None):
                continue
            sources = [{"text": msg.text, "external_allowed": True}]
        else:
            sources = meta.get("sources", [])
        for source in sources:
            content = source.get("text", "").strip()
            if not content or not source.get("external_allowed"):
                continue
            refs = [EvidenceRef.model_validate(r) for r in source.get("refs", [])]
            if refs and (
                ctx is None or not knowledge.allowed_groups(ctx, {"src": refs}, "generate")
            ):
                continue
            if source_refs is not None:
                source_refs.extend(r.model_dump() for r in refs)
            if len(content) > MAX_HISTORY_MSG_CHARS:
                content = content[:MAX_HISTORY_MSG_CHARS] + "…"
            role = "用户" if msg.type == "human" else "助手"
            lines.append(f"{role}：{content}")
    return lines


def _build_plan_payload(
    raw_text: str,
    catalog: list[KnowledgeBaseEntry],
    memory_summary: str,
    history_lines: list[str],
    contexts: list[dict],
) -> str:
    return json.dumps(
        {
            "question": raw_text,
            "messages": history_lines,
            "summary": memory_summary,
            "kb_catalog": [{"kb_id": b.kb_id, "name": b.name} for b in catalog],
            "contexts": query_context.project(contexts),
        },
        ensure_ascii=False,
    )


def plan_relation(queries: list[Subquery]) -> ContextRelation:
    if all(q.intent in NON_RETRIEVAL_INTENTS for q in queries):
        return "interlude"
    if any(q.base_query_id or q.plan_invalid for q in queries):
        return "follow_up"
    return "topic_shift"


def _fallback_subquery(
    raw_text: str, ctx: RequestContext, catalog: list[KnowledgeBaseEntry]
) -> list[Subquery]:
    if has_multiple_identifiers(raw_text):
        return [_request_confirmation(raw_text, "当前无法安全拆分多个查询条件，请分开提问。")]
    if not catalog:
        return [
            Subquery(
                part_no=1,
                text=raw_text,
                intent="lookup",
                kb_ids=[],
            )
        ]
    constraints = extract_constraints(raw_text.upper())
    if constraints.document_no:
        kb_ids = knowledge.bases_for_document(ctx, constraints.document_no)
    else:
        kb_ids = knowledge.select_bases(catalog, raw_text)
    return [
        Subquery(
            part_no=1,
            text=raw_text,
            intent="lookup",
            kb_ids=kb_ids,
            constraints=constraints,
        )
    ]


def _complete_table_stage(query: Subquery, raw_text: str, docs: list[DocumentVersion]) -> None:
    """Fill an omitted process only when it directly qualifies a known table column."""
    c = query.constraints
    if not c.table_no or c.stage or c.row_no:
        return
    docs = [
        d
        for d in narrow_documents(docs, query.text)
        if (not c.factory or d.factory == c.factory)
        and (not c.document_no or d.document_no == c.document_no)
        and (not c.version or d.version == c.version)
    ]
    stages = knowledge.table_stages({d.version_id for d in docs}, c.table_no)
    text = _normal(raw_text)
    # Only mask document names. The topic may independently name a stage.
    for title in sorted(
        {d.topic + d.kind for d in docs if d.topic and d.kind}, key=len, reverse=True
    ):
        text = text.replace(_normal(title), " ")
    labels = frozenset(v for v in stages if v in raw_text and len(v) <= 200)
    named, negative = _mentions(text, "stage", labels, exact=True)
    if not named or negative:
        return
    if len(named) == 1:
        stage = next(iter(named))
        if not any(
            _normal(stage + gap + column) in text for column in stages[stage] for gap in ("", "的")
        ):
            return
        if stage in query.text:
            c.stage = stage
            return
    raise PlanningError(
        "请确认表中要查询的环节。",
        correction="逐项提取用户指定的流程环节到 stage，改写保留对应动作。",
    )


def _bind_document_bases(
    queries: list[Subquery], ctx: RequestContext, catalog_ids: list[str], raw_text: str = ""
) -> None:
    """Check names and document numbers against one reader-scoped snapshot."""
    docs = knowledge.list_visible_documents(ctx)
    business = [q for q in queries if q.intent in RETRIEVAL_INTENTS]
    if raw_text and business and not any(q.base_query_id for q in business):
        bases = {k for q in business for k in (q.kb_ids or catalog_ids)}
        factories = {d.factory for d in docs if d.kb_id in bases}
        complete_row_factories(raw_text, business, factories)
        validate_named_factories(raw_text, business, factories)
        if len(business) == 1:
            _complete_table_stage(business[0], raw_text, [d for d in docs if d.kb_id in bases])
    if not any(q.constraints.document_no for q in business):
        return
    numbers: dict[str, set[str]] = {}
    titles = set()
    for doc in docs:
        numbers.setdefault(doc.document_no, set()).add(doc.kb_id)
        titles.update((doc.title, doc.topic, doc.topic + doc.kind))
    for query in queries:
        number = query.constraints.document_no
        if not number or query.intent not in RETRIEVAL_INTENTS:
            continue
        if number not in numbers and number in titles:
            raise PlanningError(
                "无法区分文件名称和编号，请确认查询对象。",
                correction="document_no 只能填用户提供的文件编号。文件标题或主题请保留在 text 中。",
            )
        bases = numbers.get(number, set())
        query.kb_ids = [k for k in (query.kb_ids or catalog_ids) if k in bases]


async def _plan_queries_with_llm(
    raw_text: str,
    ctx: RequestContext,
    catalog: list[KnowledgeBaseEntry],
    memory_summary: str,
    recent_history: list[BaseMessage],
    contexts: list[dict],
    *,
    has_history: bool = False,
    internal_only: bool = False,
    source_refs: list[dict] | None = None,
) -> tuple[list[Subquery], ContextRelation]:
    valid_kb_ids = {base.kb_id for base in catalog}
    all_kb_ids = [base.kb_id for base in catalog]
    refs = list(source_refs or [])
    history_lines = await asyncio.to_thread(
        _format_history_lines, recent_history, ctx, source_refs=refs
    )
    for item in contexts:
        refs.extend(item["query"].get("source_refs", []))
        for option in item["options"]:
            refs.extend(option["refs"])
    sources = list(
        {
            (r["version_id"], r["revision"], r["evidence_id"]): EvidenceRef.model_validate(r)
            for r in refs
        }.values()
    )
    # Expose short request-local handles, never checkpoint or client button IDs.
    base_ids = {f"Q{i}": c["id"] for i, c in enumerate(contexts, 1)}
    contexts = [
        {
            **c,
            "id": key,
            "options": [{**o, "id": f"{key}C{n}"} for n, o in enumerate(c["options"], 1)],
        }
        for key, c in zip(base_ids, contexts, strict=True)
    ]
    with timing.span("l2_prepare"):
        mode = settings.query_plan_mode
        instruction = plan_instruction(mode, has_context=bool(contexts))
        payload = _build_plan_payload(raw_text, catalog, memory_summary, history_lines, contexts)
    unsafe_fallback = False
    for attempt in (1, 2):
        if ctx is not None:
            await asyncio.to_thread(recheck_turn, ctx)
            if refs:
                await asyncio.to_thread(
                    knowledge.verify_access,
                    ctx,
                    sources,
                    "read" if internal_only else "generate",
                )
        try:
            with timing.span(
                "l2_model", mode=mode, attempt=attempt, input_chars=len(payload) + len(instruction)
            ):
                plan = await structured(QueryPlanResult, instruction, payload)
            with timing.span("l2_parse"):
                queries = resolve_plan(plan, raw_text, contexts, valid_kb_ids)
                if any(
                    q.constraints.document_no
                    or (ctx is not None and q.intent in RETRIEVAL_INTENTS and not q.base_query_id)
                    for q in queries
                ):
                    await asyncio.to_thread(
                        _bind_document_bases, queries, ctx, all_kb_ids, raw_text
                    )
            break
        except (
            ValueError,
            OutputParserException,
            OpenAIError,
            TimeoutError,
            httpx.HTTPError,
            RuntimeError,
        ) as exc:
            if isinstance(exc, (TimeoutError, httpx.TimeoutException, APITimeoutError)):
                failure_message = "查询规划超时，请稍后重试或补充完整问题。"
            elif getattr(exc, "status_code", None) == 429:
                failure_message = "查询规划服务繁忙，请稍后重试。"
            elif isinstance(exc, PlanningError):
                unsafe_fallback = True
                failure_message = str(exc)
            elif isinstance(exc, ValueError):
                failure_message = "未能解析查询条件，请重新选择或补充完整问题。"
            else:
                failure_message = "暂时无法连接查询规划服务，请稍后重试。"
            errors = list(_plan_error_locations(exc)) if isinstance(exc, ValidationError) else []
            logger.warning("query planning failed: %s %s", type(exc).__name__, errors)
            if (("subqueries",), "too_long") in errors:
                return [
                    _request_confirmation(
                        raw_text, "请将问题拆分为每次最多三个子问，以便逐项回答。"
                    )
                ], "follow_up"
            if attempt == 1 and isinstance(exc, ValueError):
                await progress("routing", "正在重新解析查询条件", state="retry", attempt=2)
                # Use only schema-owned paths. Unknown keys and values never re-enter a prompt.
                paths = [".".join(map(str, path)) for path, _ in errors if "?" not in path]
                fields = "请检查字段 " + "、".join(paths) if paths else "请检查结构和字段层级"
                if isinstance(exc, PlanningError):
                    fields = exc.correction
                if mode == "baseline":
                    instruction += "\n" + QUERY_PLAN_CONTRACT
                instruction += f"\n输出结构错误，{fields}，保持问题含义并重新输出。"
                continue
        timing.mark("planning_fallback")
        if contexts or has_history or unsafe_fallback or internal_only:
            return [_request_confirmation(raw_text, failure_message)], "follow_up"
        fallback = await asyncio.to_thread(_fallback_subquery, raw_text, ctx, catalog)
        query = fallback[0]
        if len(query.kb_ids) != 1 or (
            not query.constraints.model_dump(exclude_none=True)
            and not any(matches_title(raw_text, base.scope) for base in catalog)
        ):
            return [_request_confirmation(raw_text, failure_message)], "follow_up"
        return fallback, "topic_shift"

    for query in queries:
        if internal_only:
            query.local_only = True
            query.embedding_restricted = True
        if query.base_query_id:
            query.base_query_id = base_ids[query.base_query_id]
        if query.intent == "unclear" and (
            query.base_query_id or any(c.get("status") != "answered" for c in contexts)
        ):
            query.plan_invalid = True
        if query.intent not in RETRIEVAL_INTENTS:
            continue
        if not query.constraints.document_no and not query.kb_ids:
            query.kb_ids = all_kb_ids
        if sources and (query.base_query_id or internal_only):
            # A rewrite may use any authorized history fragment from this call.
            query.source_refs = sources
            query.embedding_restricted = True
    return queries, plan_relation(queries)


def _extract_last_turn_brief(messages: list[BaseMessage], ctx=None) -> str:
    if not messages:
        return ""
    lines = _format_history_lines(messages[-2:], ctx)
    return " | ".join(lines)


def _request_confirmation(text, prompt="未能确认你的选择，请重新选择或补充完整问题。"):
    return Subquery(
        text=text, intent="unclear", kb_ids=[], plan_invalid=True, clarify_prompt=prompt
    )


def _normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _current_contexts(state, ctx):
    if not state.get("scoped_memory"):
        return []
    epoch = state.get("topic_epoch", 1)
    if "clarification_contexts" not in state:
        # Legacy checkpoints do not prove the provenance of candidate labels.
        return [
            {
                "id": new_id(),
                "turn_id": state.get("turn_id"),
                "epoch": epoch,
                "field": None,
                "query": q.model_copy(update={"local_only": True}).model_dump(),
                "options": [],
                "prompt": "",
                "legacy": True,
            }
            for q in state.get("pending_clarifications", [])
        ]
    contexts = state["clarification_contexts"]
    if not contexts:
        return []
    versions = {d.version_id: d.revision for d in knowledge.list_visible_documents(ctx)}
    sources = {
        c["id"]: [EvidenceRef.model_validate(r) for r in c["query"].get("source_refs", [])]
        for c in contexts
        if c["query"].get("source_refs")
    }
    readable = knowledge.allowed_groups(ctx, sources, "read") if sources else set()
    allowed = knowledge.allowed_groups(ctx, sources, "generate") if sources else set()
    return [
        c
        if c["id"] not in sources or c["id"] in allowed
        else {**c, "query": {**c["query"], "local_only": True}}
        for c in contexts
        if c["epoch"] == epoch
        and (c["id"] not in sources or c["id"] in readable)
        and all(
            versions.get(vid) == rev for opt in c["options"] for vid, rev in opt["versions"].items()
        )
        and all(versions.get(vid) == rev for vid, rev in c["query"]["pinned_versions"].items())
    ]


def validate_selection(state: dict, selection: Selection, ctx: RequestContext) -> None:
    if not any(
        c["id"] == selection.clarification_id and o["id"] == selection.option_id
        for c in _current_contexts(state, ctx)
        for o in c["options"]
    ):
        raise ValueError("invalid or expired selection")


def _allowed_options(contexts, ctx):
    groups = {
        o["id"]: [EvidenceRef.model_validate(r) for r in o["refs"]]
        for c in contexts
        for o in c["options"]
        if o["external_allowed"] and o["refs"]
    }
    return knowledge.allowed_groups(ctx, groups, "generate") if groups else set()


def _resolve_choice(raw_text, selection, contexts, allowed, *, internal=False):
    """Return a local decision, or pass unambiguous free text to the planner."""
    normalized = _normalized(raw_text)
    pairs = [(c, o) for c in contexts for o in c["options"]]
    matches = [
        (c, o)
        for c, o in pairs
        if (
            (selection.clarification_id == c["id"] and selection.option_id == o["id"])
            if selection
            else normalized == _normalized(o["label"])
        )
    ]
    if len(matches) == 1:
        c, o = matches[0]
        if normalized != _normalized(o["label"]):
            return _request_confirmation(raw_text), c
        q = Subquery.model_validate(c["query"])
        return q.model_copy(
            update={
                "part_no": 1,
                "base_query_id": c["id"],
                "constraints": q.constraints.model_copy(update=o["delta"]),
                "pinned_versions": o["versions"],
                "source_refs": [
                    *q.source_refs,
                    *(EvidenceRef.model_validate(r) for r in o["refs"]),
                ],
                "local_only": q.local_only or o["id"] not in allowed,
                "embedding_restricted": q.embedding_restricted
                or not o.get("embedding_allowed", False),
            }
        ), c
    if selection or matches:
        return _request_confirmation(raw_text, "请点击对应问题下的选项，或补充文件编号。"), None
    restricted = [
        (c, o) for c, o in pairs if o["id"] not in allowed and _normalized(o["label"]) in normalized
    ]
    target = contexts[0] if len(contexts) == 1 else None
    if restricted and not internal:
        return _request_confirmation(raw_text), target
    if any(c.get("legacy") or (not internal and c["query"]["local_only"]) for c in contexts):
        return _request_confirmation(
            raw_text, "上次问题的来源无法安全复用，请重新输入完整问题。"
        ), None
    mentioned = [c for c, o in pairs if _normalized(o["label"]) in normalized]
    if len(mentioned) == 1:
        target = mentioned[0]
    return None, target


async def analyze_intent(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    ctx = runtime.context
    await asyncio.to_thread(recheck_turn, ctx)
    with timing.span("catalog"):
        catalog = await asyncio.to_thread(knowledge.list_visible_bases, ctx)
    raw_text = state["messages"][-1].text.strip()
    all_messages = list(state.get("messages", []))
    current_human_idx = max(len(all_messages) - 1, 0)

    curr_visible_kb_ids = sorted(base.kb_id for base in catalog)
    last_visible_kb_ids = list(state.get("last_visible_kb_ids", []))
    revoked_kbs = set(last_visible_kb_ids) - set(curr_visible_kb_ids)
    permission_downgraded = bool(last_visible_kb_ids and revoked_kbs)

    topic_epoch = state.get("topic_epoch", 1)
    topic_start_idx = state.get("topic_start_idx", 0)
    scoped = state.get("scoped_memory", False)
    memory_summary = state.get("memory_summary", "") if scoped else ""
    summarized_count = state.get("summarized_count", 0) if scoped else 0
    # Older derived state may itself contain passages from a local-only answer.
    contexts = await asyncio.to_thread(_current_contexts, state, ctx)
    stale = len(contexts) < len(state.get("clarification_contexts", [])) or (
        not scoped and bool(state.get("pending_clarifications"))
    )
    permission_downgraded |= stale
    turn_roles: dict[str, TurnRole] = dict(state.get("turn_roles", {}))
    answered = await asyncio.to_thread(query_context.available, state, ctx) if scoped else []

    if len(answered) < len(state.get("query_contexts", [])):
        permission_downgraded = True
        stale = True
    if permission_downgraded:
        stale = stale or bool(contexts)
        logger.info("permission downgrade detected, forcing topic_shift")
        topic_epoch += 1
        topic_start_idx = current_human_idx
        memory_summary = ""
        summarized_count = 0
        contexts = []
        answered = []

    allowed = await asyncio.to_thread(_allowed_options, [*contexts, *answered], ctx)
    planner = model_role("planner")
    internal = planner.enabled and not planner.is_external
    local, target = _resolve_choice(
        raw_text, state.get("selection"), contexts, allowed, internal=internal
    )
    if stale:
        local = _request_confirmation(raw_text)
    restricted_reply = any(
        _normalized(o["label"]) in _normalized(raw_text)
        for c in answered
        for o in c["options"]
        if o["id"] not in allowed
    )
    if restricted_reply and not local and not internal:
        local = _request_confirmation(raw_text)
    pending_clarifications = [Subquery.model_validate(c["query"]) for c in contexts]
    common = {
        "clarification_contexts": contexts,
        "resolving_id": None,
        "resolved_contexts": [],
        "query_contexts": answered,
        "local_only": bool(contexts or local),
        "memory_refs": state.get("memory_refs", []) if scoped and not permission_downgraded else [],
    }

    # L0: <1ms exact match for zero-ambiguity greetings/thanks/farewells
    with timing.span("l0"):
        l0_intent = match_l0_greeting(
            raw_text,
            has_pending_clarification=bool(pending_clarifications or local or restricted_reply),
        )
    if l0_intent is not None:
        return {
            **common,
            "queries": [Subquery(part_no=1, text=raw_text, intent=l0_intent, kb_ids=[])],
            "retrievals": {},
            "decisions": [],
            "parts": [],
            "traces": [],
            "topic_epoch": topic_epoch,
            "topic_start_idx": topic_start_idx,
            "scoped_memory": True,
            "memory_summary": memory_summary,
            "summarized_count": summarized_count,
            "last_visible_kb_ids": curr_visible_kb_ids,
            "pending_clarifications": pending_clarifications,
            "context_relation": "interlude",
        }

    prior_messages = all_messages[:-1] if scoped else []
    scoped_business_prior = filter_business_messages(
        prior_messages, topic_start_idx=topic_start_idx, turn_roles=turn_roles
    )

    # L1: Lightweight pre-router (only when enabled & no pending clarifications; strictly Fail-Open)
    with timing.span("l1"):
        l1_result = await route_with_l1(
            raw_text,
            ctx,
            has_pending_clarification=bool(pending_clarifications or local or restricted_reply),
            last_turn_brief=await asyncio.to_thread(
                _extract_last_turn_brief, scoped_business_prior, ctx
            ),
        )
    if l1_result is not None:
        return {
            **common,
            "queries": [Subquery(part_no=1, text=raw_text, intent=l1_result.intent, kb_ids=[])],
            "retrievals": {},
            "decisions": [],
            "parts": [],
            "traces": [],
            "topic_epoch": topic_epoch,
            "topic_start_idx": topic_start_idx,
            "scoped_memory": True,
            "memory_summary": memory_summary,
            "summarized_count": summarized_count,
            "last_visible_kb_ids": curr_visible_kb_ids,
            "pending_clarifications": pending_clarifications,
            "context_relation": "interlude",
        }

    # L2: Main model QUERY_PLAN (or offline fallback)
    if local:
        queries, relation = [local], "follow_up"
        if (
            target is None
            and not state.get("selection")
            and any(c.get("legacy") or c["query"]["local_only"] for c in contexts)
            and not any(
                _normalized(o["label"]) in _normalized(raw_text)
                for c in contexts
                for o in c["options"]
            )
        ):
            # Unknown provenance cannot be passed to a planner. Reset locally once
            # instead of trapping all subsequent questions in this old context.
            relation = "topic_shift"
    elif planner.enabled and (not planner.is_external or ctx.can_send_query_externally):
        recent_history = trim_history_messages(
            scoped_business_prior[summarized_count:], max_messages=MAX_UNARCHIVED_MESSAGES
        )
        # L1 may have waited on a model since the initial authorization.
        await asyncio.to_thread(recheck_turn, ctx)
        planning_contexts = await asyncio.to_thread(
            query_context.for_planner, [*contexts, *answered], ctx
        )
        # An internal planner may see readable, non-exportable contexts. Mark
        # every derivative as local when the input exceeds the exportable set.
        internal_only = internal and (
            not ctx.can_send_query_externally
            or len(planning_contexts) != len(contexts) + len(answered)
            or any(not c["complete"] for c in planning_contexts)
        )
        if internal_only:
            planning_contexts = [
                {**c, "complete": c.get("complete", not c["options"])}
                for c in [*contexts, *answered]
                if not c.get("legacy")
            ]
        queries, relation = await _plan_queries_with_llm(
            raw_text,
            ctx,
            catalog,
            memory_summary,
            recent_history,
            planning_contexts,
            has_history=bool(contexts or answered or recent_history or memory_summary),
            internal_only=internal_only,
            source_refs=common["memory_refs"],
        )
        if internal_only:
            common["local_only"] = True
        elif relation == "topic_shift":
            common["local_only"] = False
    elif contexts:
        queries, relation = [_request_confirmation(raw_text)], "follow_up"
    else:
        queries = await asyncio.to_thread(_fallback_subquery, raw_text, ctx, catalog)
        relation = "topic_shift"

    if relation == "topic_shift":
        if not permission_downgraded:
            topic_epoch += 1
            topic_start_idx = current_human_idx
            memory_summary = ""
            summarized_count = 0
        next_pending: list[Subquery] = []
        common.update(clarification_contexts=[], query_contexts=[], memory_refs=[])
    else:
        next_pending = pending_clarifications
        resolved = [
            c
            for c in contexts
            if any(q.base_query_id == c["id"] and not q.plan_invalid for q in queries)
        ]
        common["resolved_contexts"] = resolved
        if len(resolved) == 1:
            common["resolving_id"] = resolved[0]["id"]
        elif target and any(q.plan_invalid for q in queries):
            common["resolving_id"] = target["id"]

    return {
        **common,
        "queries": queries,
        "retrievals": {},
        "decisions": [],
        "parts": [],
        "traces": [],
        "topic_epoch": topic_epoch,
        "topic_start_idx": topic_start_idx,
        "scoped_memory": True,
        "memory_summary": memory_summary,
        "summarized_count": summarized_count,
        "last_visible_kb_ids": curr_visible_kb_ids,
        "pending_clarifications": next_pending,
        "context_relation": relation,
    }
