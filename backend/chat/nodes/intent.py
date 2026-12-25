import logging
import re

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import BaseMessage
from langgraph.runtime import Runtime
from openai import OpenAIError

from backend.auth.schema import RequestContext
from backend.auth.service import recheck
from backend.infrastructure.llm import structured
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.schema import KnowledgeBaseEntry

from ..prompts.templates import QUERY_PLAN
from ..schema import QueryConstraints, QueryPlanResult, Subquery
from ..state import ChatState

logger = logging.getLogger(__name__)

MAX_HISTORY_MESSAGES = 12
MAX_HISTORY_MSG_CHARS = 400


def trim_history_messages(
    messages: list[BaseMessage], *, max_messages: int = MAX_HISTORY_MESSAGES
) -> list[BaseMessage]:
    if len(messages) <= max_messages:
        return list(messages)
    return list(messages[-max_messages:])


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


def _format_history_lines(messages: list[BaseMessage]) -> list[str]:
    lines: list[str] = []
    for msg in messages:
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
    directory = [
        {"kb_id": base.kb_id, "name": base.name, "scope": base.scope} for base in catalog
    ]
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
) -> list[Subquery]:
    valid_kb_ids = {base.kb_id for base in catalog}
    all_kb_ids = [base.kb_id for base in catalog]
    payload = _build_plan_payload(
        raw_text, catalog, memory_summary, recent_history, pending_clarifications
    )
    try:
        plan = await structured(QueryPlanResult, QUERY_PLAN, payload)
    except (ValueError, OutputParserException, OpenAIError, TimeoutError) as exc:
        logger.warning("query planning failed, falling back to direct retrieval: %s", type(exc).__name__)
        return _fallback_subquery(raw_text, ctx, catalog)

    subqueries: list[Subquery] = []
    for idx, item in enumerate(plan.subqueries[:3], 1):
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
        if constraints.document_no:
            constraints = constraints.model_copy(
                update={"document_no": constraints.document_no.upper()}
            )
            kb_ids = knowledge.bases_for_document(ctx, constraints.document_no)
        elif item.kb_ids:
            kb_ids = list(dict.fromkeys(item.kb_ids))
        elif item.intent in ("lookup", "explain", "compare"):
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
    return subqueries or _fallback_subquery(raw_text, ctx, catalog)


async def analyze_intent(state: ChatState, runtime: Runtime[RequestContext]) -> dict:
    ctx = runtime.context
    recheck(ctx)
    catalog = knowledge.list_visible_bases(ctx)
    raw_text = state["messages"][-1].text.strip()

    if not catalog:
        queries = [
            Subquery(
                part_no=1,
                text=raw_text,
                intent="lookup",
                kb_ids=[],
                constraints=QueryConstraints(),
            )
        ]
    elif ctx.can_send_query_externally:
        prior_messages = list(state.get("messages", []))[:-1]
        recent_history = trim_history_messages(prior_messages, max_messages=MAX_HISTORY_MESSAGES)
        queries = await _plan_queries_with_llm(
            raw_text,
            ctx,
            catalog,
            state.get("memory_summary", ""),
            recent_history,
            list(state.get("pending_clarifications", [])),
        )
    else:
        queries = _fallback_subquery(raw_text, ctx, catalog)

    return {
        "queries": queries,
        "retrievals": {},
        "decisions": [],
        "parts": [],
        "traces": [],
        "pending_clarifications": [],
    }
