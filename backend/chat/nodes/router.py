import logging
from typing import Literal

import httpx
from langchain_core.exceptions import OutputParserException
from openai import OpenAIError

from backend.auth.schema import RequestContext
from backend.core import timing
from backend.core.config import settings
from backend.infrastructure.llm import structured_router
from backend.knowledge_base.schema import KnowledgeBaseEntry

from ..prompts.templates import ROUTER_CLASSIFY
from ..schema import NON_RETRIEVAL_INTENTS, Intent, RouterResult

logger = logging.getLogger(__name__)

L1_CONFIDENCE_THRESHOLD = 0.90
MAX_L1_BRIEF_CHARS = 150

_STRIP_PUNCTUATION = " \t\r\n~～!！.。,，?？、·…;；:："

_L0_GREETINGS = frozenset(
    {
        "你好",
        "您好",
        "嗨",
        "哈喽",
        "hi",
        "hello",
        "hey",
        "在吗",
        "在不在",
        "早上好",
        "上午好",
        "下午好",
        "晚上好",
    }
)
_L0_THANKS = frozenset(
    {"谢谢", "感谢", "多谢", "辛苦了", "谢谢你", "非常感谢", "thanks", "thank you"}
)
_L0_FAREWELLS = frozenset({"再见", "拜拜", "bye", "bye bye", "回头见"})
_L0_EXACT_PHRASES = _L0_GREETINGS | _L0_THANKS | _L0_FAREWELLS


def _normalize_l0(text: str) -> str:
    return text.strip().strip(_STRIP_PUNCTUATION).lower()


def match_l0_greeting(raw_text: str, *, has_pending_clarification: bool) -> Intent | None:
    """Exact full-sentence match for unambiguous social phrases (<1ms, zero LLM cost)."""
    if has_pending_clarification:
        return None
    normalized = _normalize_l0(raw_text)
    if normalized in _L0_EXACT_PHRASES:
        return "greeting"
    return None


def _build_l1_payload(raw_text: str, has_pending_clarification: bool, last_turn_brief: str) -> str:
    brief = last_turn_brief.strip()
    if len(brief) > MAX_L1_BRIEF_CHARS:
        brief = brief[:MAX_L1_BRIEF_CHARS] + "…"
    parts = [
        f"has_pending_clarification: {str(has_pending_clarification).lower()}",
        f"last_turn_brief: {brief or '无'}",
        f"current_query: {raw_text}",
    ]
    return "\n".join(parts)


async def route_with_l1(
    raw_text: str,
    ctx: RequestContext,
    *,
    has_pending_clarification: bool,
    last_turn_brief: str = "",
) -> RouterResult | None:
    """Lightweight pre-router. Strictly Fail-Open: only short-circuits high-confidence non-retrieval."""
    if not settings.router_llm_enabled or has_pending_clarification:
        return None
    if settings.router_llm_is_external and not ctx.can_send_query_externally:
        return None

    payload = _build_l1_payload(raw_text, has_pending_clarification, last_turn_brief)
    try:
        with timing.span("l1_model", input_chars=len(payload) + len(ROUTER_CLASSIFY)):
            result = await structured_router(RouterResult, ROUTER_CLASSIFY, payload)
    except (httpx.HTTPError, ValueError, OutputParserException, OpenAIError, TimeoutError, RuntimeError) as exc:
        logger.warning("L1 router failed open to L2: %s", type(exc).__name__)
        return None

    if result.intent in NON_RETRIEVAL_INTENTS and result.confidence >= L1_CONFIDENCE_THRESHOLD:
        return result
    return None


def _render_capability(catalog: list[KnowledgeBaseEntry]) -> str:
    if not catalog:
        return (
            "我是企业知识问答助手，可以协助查询公司已授权的制度与流程资料。\n\n"
            "你当前尚未开通任何知识库的查阅权限，如需开通，请联系部门管理员或系统管理员为你配置权限。"
        )
    lines = [
        "我是企业知识问答助手，可以根据已授权的企业制度资料为你解答条款、流程、标准与对比类问题。",
        "",
        "你当前可查询的知识库范围包括：",
    ]
    for base in catalog:
        lines.append(f"- {base.name}：{base.scope}")
    lines.append("")
    lines.append("你可以直接提问具体制度、条款或流程，也可以提供文件编号、表号以获得更精准的定位。")
    return "\n".join(lines)


def render_non_retrieval_reply(
    intent: Intent, raw_text: str, catalog: list[KnowledgeBaseEntry]
) -> tuple[Literal["direct_reply", "unsupported"], str]:
    """Deterministic zero-free-text rendering for all non-retrieval intents."""
    if intent == "greeting":
        normalized = _normalize_l0(raw_text)
        if normalized in _L0_THANKS:
            return (
                "direct_reply",
                "不客气！如果后续还有企业制度、流程或规范方面的问题，随时可以继续问我。",
            )
        if normalized in _L0_FAREWELLS:
            return (
                "direct_reply",
                "再见！后续有企业制度或流程问题欢迎随时来问。",
            )
        return (
            "direct_reply",
            "你好！我是企业知识问答助手，可以帮你查询公司已授权的制度、流程与操作规范，请问有什么可以帮到你？",
        )
    if intent == "chitchat":
        return (
            "direct_reply",
            (
                "谢谢你的好意，不过我目前专注于解答企业内部制度与业务流程问题，暂时不提供陪聊或闲聊服务。"
                "如果你想了解公司相关制度或流程要求，随时告诉我。"
            ),
        )
    if intent == "capability":
        return ("direct_reply", _render_capability(catalog))
    if intent == "personal_status":
        return (
            "unsupported",
            (
                "我目前仅支持查询企业已授权的制度与流程规定，无法查询个人审批进度、假期余额或报销到账状态。"
                "请前往企业 OA / HR / 财务自助系统查看个人数据；如果你想了解相关审批流程或制度标准，可以直接问我。"
            ),
        )
    if intent == "action_request":
        return (
            "unsupported",
            (
                "我目前仅提供企业制度与流程的查询解答，无法代为提交、发起、修改或撤销业务申请。"
                "请前往企业 OA / HR / 财务自助系统自行办理；如需确认办理条件、所需材料或时限要求，可以随时向我查询。"
            ),
        )
    return (
        "unsupported",
        (
            "抱歉，这个问题超出了企业制度与业务流程问答的服务范围，我无法提供相关处理。"
            "如果你有关于公司制度、操作规范或业务流程的疑问，欢迎随时提问。"
        ),
    )
