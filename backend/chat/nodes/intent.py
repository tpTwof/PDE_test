import asyncio
import logging
import re

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import BaseMessage
from langgraph.runtime import Runtime
from openai import OpenAIError
from pydantic import ValidationError

from backend.auth.schema import RequestContext
from backend.chat.access import recheck_turn
from backend.core import timing
from backend.core.config import settings
from backend.infrastructure.llm import structured
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.schema import KnowledgeBaseEntry

from ..prompts.templates import plan_instruction
from ..schema import (
    NON_RETRIEVAL_INTENTS,
    RETRIEVAL_INTENTS,
    ContextRelation,
    PlannedSubquery,
    QueryConstraints,
    QueryPlanResult,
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
    | QueryConstraints.model_fields.keys()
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


def extract_constraints(text: str) -> QueryConstraints:
    """Extract only explicit structural identifiers (doc no / version / chapter / table / row)."""

    def extract(pattern: str) -> str | None:
        match = re.search(pattern, text, re.IGNORECASE)
        return match[1] if match else None

    chapter = extract(r"第\s*(\d+)\s*章")
    return QueryConstraints(
        document_no=extract(r"([A-Z]+-\d{4}-\d+)"),
        version=extract(r"(V\d+(?:\.\d+)*)"),
        table_no=extract(r"表\s*(\d+)"),
        row_no=extract(r"第\s*(\d+)\s*[行条]"),
        chapter=f"第 {chapter} 章" if chapter else None,
    )


def _value_mentioned_in_text(field: str, value: object, raw_text: str) -> bool:
    if value is None:
        return False
    raw_lower = raw_text.lower()
    if field in ("table_no", "row_no"):
        pattern = r"表\s*(\d+)" if field == "table_no" else r"第\s*(\d+)\s*[行条]"
        return any(int(n) == value for n in re.findall(pattern, raw_text))
    if field == "chapter":
        text_val = str(value).strip()
        if text_val.lower() in raw_lower:
            return True
        m = re.search(r"(\d+)", text_val)
        return bool(m and re.search(rf"第\s*{re.escape(m[1])}\s*章", raw_text))
    text_val = str(value).strip().lower()
    if field in {"document_no", "version"}:
        return bool(
            text_val
            and re.search(rf"(?<![a-z0-9]){re.escape(text_val)}(?![a-z0-9]|\.\d)", raw_lower)
        )
    return bool(text_val and text_val in raw_lower)


def scrub_stale_constraints(
    constraints: QueryConstraints,
    previous: QueryConstraints | None,
    raw_text: str,
) -> QueryConstraints:
    """Guardrail on topic_shift: strip inherited constraints not present in raw_text."""
    if previous is None:
        return constraints
    updates: dict[str, None] = {}
    for field in QueryConstraints.model_fields:
        curr_val = getattr(constraints, field)
        prev_val = getattr(previous, field)
        if curr_val is None or prev_val is None:
            continue
        same = (
            str(curr_val).strip().lower() == str(prev_val).strip().lower()
            if isinstance(curr_val, str) and isinstance(prev_val, str)
            else curr_val == prev_val
        )
        if same and not _value_mentioned_in_text(field, curr_val, raw_text):
            updates[field] = None
    return constraints.model_copy(update=updates) if updates else constraints


def _format_history_lines(messages: list[BaseMessage]) -> list[str]:
    lines: list[str] = []
    for msg in messages:
        # Unknown legacy answers and local excerpts are never model input.
        if msg.type != "human" and not msg.additional_kwargs.get("generated_for_external_use"):
            continue
        content = (msg.text or "").strip()
        if not content:
            continue
        if len(content) > MAX_HISTORY_MSG_CHARS:
            content = content[:MAX_HISTORY_MSG_CHARS] + "…"
        role = "用户" if msg.type == "human" else "助手"
        lines.append(f"{role}：{content}")
    return lines


def _build_plan_payload(
    raw_text: str,
    catalog: list[KnowledgeBaseEntry],
    memory_summary: str,
    recent_history: list[BaseMessage],
    pending_clarifications: list[Subquery],
) -> str:
    directory = [{"kb_id": base.kb_id, "name": base.name, "scope": base.scope} for base in catalog]
    parts = [f"授权知识库目录：{directory}"]
    if memory_summary.strip():
        parts.append(f"会话记忆摘要：{memory_summary.strip()}")
    history_lines = _format_history_lines(recent_history)
    if history_lines:
        parts.append("近期对话：\n" + "\n".join(history_lines))
    if pending_clarifications:
        pending_desc = "; ".join(q.text for q in pending_clarifications)
        parts.append(f"上一轮待澄清问题：{pending_desc}")
    parts.append(f"当前用户提问：{raw_text}")
    return "\n\n".join(parts)


def _fallback_subquery(
    raw_text: str, ctx: RequestContext, catalog: list[KnowledgeBaseEntry]
) -> list[Subquery]:
    if not catalog:
        return [
            Subquery(
                part_no=1,
                text=raw_text,
                intent="lookup",
                kb_ids=[],
                constraints=QueryConstraints(),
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


async def _plan_queries_with_llm(
    raw_text: str,
    ctx: RequestContext,
    catalog: list[KnowledgeBaseEntry],
    memory_summary: str,
    recent_history: list[BaseMessage],
    pending_clarifications: list[Subquery],
    previous_constraints: list[QueryConstraints],
    *,
    force_topic_shift: bool = False,
) -> tuple[list[Subquery], ContextRelation]:
    valid_kb_ids = {base.kb_id for base in catalog}
    all_kb_ids = [base.kb_id for base in catalog]
    with timing.span("l2_prepare"):
        mode = settings.query_plan_mode
        instruction = plan_instruction(mode)
        payload = _build_plan_payload(
            raw_text, catalog, memory_summary, recent_history, pending_clarifications
        )
    try:
        with timing.span("l2_model", mode=mode, input_chars=len(payload) + len(instruction)):
            plan = await structured(QueryPlanResult, instruction, payload)
    except (ValueError, OutputParserException, OpenAIError, TimeoutError) as exc:
        if isinstance(exc, ValidationError) and any(
            error["loc"] == ("subqueries",) and error["type"] == "too_long"
            for error in exc.errors()
        ):
            return [
                Subquery(
                    text=raw_text,
                    intent="unclear",
                    kb_ids=[],
                    clarify_prompt="请将问题拆分为每次最多三个子问，以便逐项回答。",
                )
            ], "topic_shift" if force_topic_shift else "follow_up"
        timing.mark("planning_fallback")
        logger.warning(
            "query planning failed, falling back to direct retrieval: %s %s",
            type(exc).__name__,
            list(_plan_error_locations(exc)) if isinstance(exc, ValidationError) else [],
        )
        return await asyncio.to_thread(_fallback_subquery, raw_text, ctx, catalog), (
            "topic_shift" if force_topic_shift else "follow_up"
        )

    with timing.span("l2_parse"):
        relation: ContextRelation = plan.context_relation
        if force_topic_shift and relation == "follow_up":
            relation = "topic_shift"

        source = raw_text
        if mode != "baseline" and relation == "follow_up":
            source = "\n".join(
                [
                    raw_text,
                    memory_summary,
                    *_format_history_lines(recent_history),
                    *(q.text for q in pending_clarifications),
                ]
            )
        subqueries: list[Subquery] = []
        for idx, item in enumerate(plan.subqueries, 1):
            if item.intent in NON_RETRIEVAL_INTENTS:
                subqueries.append(
                    Subquery(
                        part_no=idx,
                        text=item.text.strip() or raw_text,
                        intent=item.intent,
                        kb_ids=[],
                        constraints=QueryConstraints(),
                    )
                )
                continue

            if not set(item.kb_ids) <= valid_kb_ids:
                subqueries.append(
                    Subquery(
                        part_no=idx,
                        text=item.text,
                        intent="unclear",
                        kb_ids=[],
                        constraints=QueryConstraints(),
                        clarify_prompt="请确认你想查询的制度主题或文件编号。",
                    )
                )
                continue

            constraints = item.constraints
            if mode != "baseline":
                # Never turn invented filters into database predicates. Carry-over
                # is allowed only from authorized history on a follow-up.
                constraints = constraints.model_copy(
                    update={
                        field: None
                        for field, value in constraints.model_dump(exclude_none=True).items()
                        if not _value_mentioned_in_text(field, value, source)
                    }
                )
            elif relation == "topic_shift":
                for prior in previous_constraints:
                    constraints = scrub_stale_constraints(constraints, prior, raw_text)

            if constraints.document_no:
                constraints = constraints.model_copy(
                    update={"document_no": constraints.document_no.upper()}
                )
                kb_ids = await asyncio.to_thread(
                    knowledge.bases_for_document, ctx, constraints.document_no
                )
            elif item.kb_ids:
                kb_ids = list(dict.fromkeys(item.kb_ids))
            elif item.intent in RETRIEVAL_INTENTS:
                kb_ids = all_kb_ids
            else:
                kb_ids = []

            subqueries.append(
                Subquery(
                    part_no=idx,
                    text=item.text.strip() or raw_text,
                    intent=item.intent,
                    kb_ids=kb_ids,
                    constraints=constraints,
                    clarify_prompt=item.clarify_prompt,
                )
            )

        if not subqueries:
            return await asyncio.to_thread(_fallback_subquery, raw_text, ctx, catalog), relation

        if all(q.intent in NON_RETRIEVAL_INTENTS for q in subqueries):
            relation = "interlude"
        return subqueries, relation


def _extract_last_turn_brief(messages: list[BaseMessage]) -> str:
    if not messages:
        return ""
    lines = _format_history_lines(messages[-2:])
    return " | ".join(lines)


def _merge_active_constraints(
    queries: list[Subquery],
    previous: list[QueryConstraints],
    relation: ContextRelation,
) -> list[QueryConstraints]:
    if relation == "interlude":
        return previous
    current = [q.constraints for q in queries if q.intent in RETRIEVAL_INTENTS]
    if relation == "topic_shift":
        return current
    merged = previous.copy()
    for i, constraint in enumerate(current):
        if i < len(merged):
            merged[i] = merged[i].model_copy(update=constraint.model_dump(exclude_none=True))
        else:
            merged.append(constraint)
    return merged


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
    pending_clarifications = list(state.get("pending_clarifications", [])) if scoped else []
    turn_roles: dict[str, TurnRole] = dict(state.get("turn_roles", {}))
    active_constraints = state.get("active_constraints", []) if scoped else []

    if permission_downgraded:
        logger.info("permission downgrade detected (%s), forcing topic_shift", sorted(revoked_kbs))
        topic_epoch += 1
        topic_start_idx = current_human_idx
        memory_summary = ""
        summarized_count = 0
        pending_clarifications = []
        active_constraints = []

    # L0: <1ms exact match for zero-ambiguity greetings/thanks/farewells
    with timing.span("l0"):
        l0_intent = match_l0_greeting(
            raw_text, has_pending_clarification=bool(pending_clarifications)
        )
    if l0_intent is not None:
        return {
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
            "active_constraints": active_constraints,
        }

    prior_messages = all_messages[:-1]
    scoped_business_prior = filter_business_messages(
        prior_messages, topic_start_idx=topic_start_idx, turn_roles=turn_roles
    )

    # L1: Lightweight pre-router (only when enabled & no pending clarifications; strictly Fail-Open)
    with timing.span("l1"):
        l1_result = await route_with_l1(
            raw_text,
            ctx,
            has_pending_clarification=bool(pending_clarifications),
            last_turn_brief=_extract_last_turn_brief(scoped_business_prior),
        )
    if l1_result is not None:
        return {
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
            "active_constraints": active_constraints,
        }

    # L2: Main model QUERY_PLAN (or offline fallback)
    if ctx.can_send_query_externally:
        recent_history = trim_history_messages(
            scoped_business_prior[summarized_count:], max_messages=MAX_UNARCHIVED_MESSAGES
        )
        # L1 may have waited on a model since the initial authorization.
        await asyncio.to_thread(recheck_turn, ctx)
        queries, relation = await _plan_queries_with_llm(
            raw_text,
            ctx,
            catalog,
            memory_summary,
            recent_history,
            pending_clarifications,
            active_constraints,
            force_topic_shift=permission_downgraded,
        )
    else:
        queries = await asyncio.to_thread(_fallback_subquery, raw_text, ctx, catalog)
        relation = "topic_shift" if permission_downgraded else "follow_up"

    if relation == "topic_shift":
        if not permission_downgraded:
            topic_epoch += 1
            topic_start_idx = current_human_idx
            memory_summary = ""
            summarized_count = 0
        next_pending: list[Subquery] = []
    elif relation == "interlude":
        next_pending = pending_clarifications
    else:
        next_pending = []

    next_constraints = _merge_active_constraints(queries, active_constraints, relation)

    return {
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
        "active_constraints": next_constraints,
    }
