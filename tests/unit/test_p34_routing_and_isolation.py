import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import SecretStr, ValidationError

from backend.auth.schema import RequestContext, UserResponse
from backend.chat.nodes import router as router_node
from backend.chat.nodes.intent import filter_business_messages
from backend.chat.nodes.router import (
    match_l0_greeting,
    render_non_retrieval_reply,
    route_with_l1,
)
from backend.chat.planning import PlanningError, resolve_plan
from backend.chat.schema import QueryPlanResult, RouterResult
from backend.conversation.schema import AnswerPart
from backend.core.config import settings
from backend.infrastructure import llm
from backend.knowledge_base.schema import KnowledgeBaseEntry


def _make_ctx(*, allow_external: bool = True) -> RequestContext:
    return RequestContext(
        request_id="req-test",
        sid="sid-test",
        user=UserResponse(
            user_id="employee",
            username="employee",
            display_name="测试员工",
            group_ids=["all"],
            permissions=["ask"],
            roles=[],
            status="active",
        ),
        can_send_query_externally=allow_external,
    )


def test_l0_exact_match_only_and_pending_bypass() -> None:
    for phrase in ("你好", "您好！", "hi", "Hello~", "谢谢！", "再见", "辛苦了", "thanks"):
        assert match_l0_greeting(phrase, has_pending_clarification=False) == "greeting"

    # Mixed sentences and business queries must NEVER match L0
    for mixed in (
        "你好，查下差旅住宿标准",
        "谢谢，另外问下年假能折现吗",
        "考勤手册表 1",
        "你能做什么",
        "你好不好",
    ):
        assert match_l0_greeting(mixed, has_pending_clarification=False) is None

    # Pending clarification bypasses L0 completely
    assert match_l0_greeting("你好", has_pending_clarification=True) is None


def test_l1_router_fail_open_and_external_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_payloads: list[str] = []

    async def fake_router(schema: type, instruction: str, payload: str) -> RouterResult:
        seen_payloads.append(payload)
        return RouterResult(intent="chitchat", confidence=0.95)

    monkeypatch.setattr(router_node, "structured_router", fake_router)

    # 1. Disabled -> None
    monkeypatch.setattr(settings, "router_llm_enabled", False)
    assert asyncio.run(route_with_l1("陪我聊天", _make_ctx(), has_pending_clarification=False)) is None

    # 2. Enabled + external=True + can_send_query_externally=False -> None
    monkeypatch.setattr(settings, "router_llm_enabled", True)
    monkeypatch.setattr(settings, "router_llm_is_external", True)
    assert (
        asyncio.run(
            route_with_l1("陪我聊天", _make_ctx(allow_external=False), has_pending_clarification=False)
        )
        is None
    )

    # 3. Enabled + external=False (intranet small model) works even when external query is off
    monkeypatch.setattr(settings, "router_llm_is_external", False)
    res = asyncio.run(
        route_with_l1(
            "陪我聊天",
            _make_ctx(allow_external=False),
            has_pending_clarification=False,
            last_turn_brief="x" * 300,
        )
    )
    assert res is not None and res.intent == "chitchat"
    assert len(seen_payloads[-1]) < 300  # brief truncated to <= 150 chars, no catalog

    # 4. Pending clarification bypasses L1
    assert (
        asyncio.run(route_with_l1("陪我聊天", _make_ctx(), has_pending_clarification=True)) is None
    )

    # 5. Low confidence (<0.90) -> Fail-Open
    async def low_conf(schema: type, instruction: str, payload: str) -> RouterResult:
        return RouterResult(intent="chitchat", confidence=0.89)

    monkeypatch.setattr(router_node, "structured_router", low_conf)
    assert asyncio.run(route_with_l1("陪我聊天", _make_ctx(), has_pending_clarification=False)) is None

    # 6. Business intent -> Fail-Open
    async def biz_intent(schema: type, instruction: str, payload: str) -> RouterResult:
        return RouterResult(intent="business", confidence=0.99)

    monkeypatch.setattr(router_node, "structured_router", biz_intent)
    assert asyncio.run(route_with_l1("年假能折现吗", _make_ctx(), has_pending_clarification=False)) is None

    # 7. Timeout -> Fail-Open
    async def timeout_router(schema: type, instruction: str, payload: str) -> RouterResult:
        raise TimeoutError("router timeout")

    monkeypatch.setattr(router_node, "structured_router", timeout_router)
    assert asyncio.run(route_with_l1("陪我聊天", _make_ctx(), has_pending_clarification=False)) is None


def test_deterministic_templates_and_dynamic_capability() -> None:
    catalog = [
        KnowledgeBaseEntry(
            kb_id="hr_secret_id",
            name="人力资源制度库",
            scope="考勤、休假与绩效管理",
            examples=["考勤管理"],
        ),
        KnowledgeBaseEntry(
            kb_id="fin_secret_id",
            name="财务报销制度库",
            scope="差旅与日常费用报销",
            examples=["费用报销"],
        ),
    ]

    st_hi, txt_hi = render_non_retrieval_reply("greeting", "你好", catalog)
    st_thx, txt_thx = render_non_retrieval_reply("greeting", "谢谢", catalog)
    st_chat, txt_chat = render_non_retrieval_reply("chitchat", "陪我聊天", catalog)
    st_cap, txt_cap = render_non_retrieval_reply("capability", "你能做什么", catalog)
    st_ps, txt_ps = render_non_retrieval_reply("personal_status", "我的报销到账了吗", catalog)
    st_act, txt_act = render_non_retrieval_reply("action_request", "帮我提交请假", catalog)
    st_unsup, txt_unsup = render_non_retrieval_reply("unsupported", "帮我写段代码", catalog)

    assert (st_hi, st_thx, st_chat, st_cap) == (
        "direct_reply",
        "direct_reply",
        "direct_reply",
        "direct_reply",
    )
    assert (st_ps, st_act, st_unsup) == ("unsupported", "unsupported", "unsupported")
    # Distinct tailored templates
    assert len({txt_hi, txt_thx, txt_chat, txt_cap, txt_ps, txt_act, txt_unsup}) == 7
    # Capability shows name & scope, NEVER internal kb_id
    assert "人力资源制度库" in txt_cap and "考勤、休假与绩效管理" in txt_cap
    assert "财务报销制度库" in txt_cap and "差旅与日常费用报销" in txt_cap
    assert "hr_secret_id" not in txt_cap and "fin_secret_id" not in txt_cap

    # Empty catalog guides user to contact admin
    st_empty, txt_empty = render_non_retrieval_reply("capability", "你能做什么", [])
    assert st_empty == "direct_reply" and "管理员" in txt_empty


def test_direct_reply_answer_part_invariant() -> None:
    part = AnswerPart(part_no=1, status="direct_reply", text="你好！", citations=[])
    assert part.status == "direct_reply" and part.citations == []

    with pytest.raises(ValidationError):
        AnswerPart(
            part_no=1,
            status="direct_reply",
            text="你好！",
            choices=["选项A"],
            citations=[],
        )


def test_reject_stale_constraints_on_topic_shift() -> None:
    def plan(text, **values):
        return resolve_plan(
            QueryPlanResult.model_validate(
                {
                    "subqueries": [
                        {
                            "base_query_id": None,
                            "text": text,
                            "intent": "lookup",
                            "constraints": {
                                k: {"op": "include", "values": [v]} for k, v in values.items()
                            },
                        }
                    ]
                }
            ),
            text,
            [],
            {"finance"},
        )[0]

    question = "费用报销工作指引的申请流程是什么？"
    for leaked in ({"document_no": "RLZY-2026-0034"}, {"factory": "两江工厂"}, {"table_no": 1}):
        with pytest.raises(PlanningError):
            plan(question, stage="申请", **leaked)
    assert plan(question, stage="申请").constraints.stage == "申请"
    kept = plan(
        "两江工厂费用报销表 1 的申请流程是什么？", factory="两江工厂", table_no=1
    ).constraints
    assert kept.factory == "两江工厂" and kept.table_no == 1 and kept.document_no is None


def test_filter_business_messages_isolates_epoch_and_interludes() -> None:
    msgs = [
        HumanMessage(content="old topic", additional_kwargs={"turn_id": "t1"}),
        AIMessage(content="old ans", additional_kwargs={"turn_id": "t1"}),
        HumanMessage(content="new topic", additional_kwargs={"turn_id": "t2"}),
        AIMessage(content="new ans", additional_kwargs={"turn_id": "t2"}),
        HumanMessage(content="谢谢", additional_kwargs={"turn_id": "t3"}),
        AIMessage(content="不客气", additional_kwargs={"turn_id": "t3"}),
        HumanMessage(content="追问", additional_kwargs={"turn_id": "t4"}),
        AIMessage(content="追问回答", additional_kwargs={"turn_id": "t4"}),
    ]
    roles = {"t1": "business", "t2": "business", "t3": "chitchat", "t4": "business"}
    filtered = filter_business_messages(msgs, topic_start_idx=2, turn_roles=roles)
    assert [m.text for m in filtered] == ["new topic", "new ans", "追问", "追问回答"]


def test_llm_client_pool_reuses_instances() -> None:
    llm.reset_client_pool()
    c1 = llm._get_client(
        api_key=SecretStr("k1"), model="m1", base_url="https://example.com", timeout=10
    )
    c2 = llm._get_client(
        api_key=SecretStr("k1"), model="m1", base_url="https://example.com", timeout=10
    )
    c3 = llm._get_client(
        api_key=SecretStr("k2"), model="m2", base_url="https://example.com", timeout=10
    )
    assert c1 is c2
    assert c1 is not c3
    llm.reset_client_pool()
