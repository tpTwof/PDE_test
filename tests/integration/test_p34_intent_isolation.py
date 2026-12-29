import json
from pathlib import Path

import pytest
from conftest import sign_in
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from backend.chat.nodes import answer, intent
from backend.chat.nodes import router as router_node
from backend.chat.schema import (
    MemorySummaryResult,
    PlannedSubquery,
    QueryConstraints,
    QueryPlanResult,
    RagAnswerResult,
    RouterResult,
)
from backend.conversation import repository as conv_repo
from backend.core.config import settings
from backend.core.database import database
from backend.core.schema import new_id
from backend.knowledge_base.model import Version
from tests.mock_llm import changes, previous_id

API = "/api/v1"
spec = json.loads(Path("docs/api/openapi.json").read_text("utf8"))


def validate(name: str, data: dict) -> None:
    Draft202012Validator(
        {"components": spec["components"], "$ref": "#/components/schemas/" + name}
    ).validate(data)


def ask_parts(client: TestClient, q: str, cid: str | None = None) -> tuple[dict, list[dict], dict]:
    body: dict[str, str] = {"question": q}
    if cid:
        body["conversation_id"] = cid
    r = client.post(API + "/turns", headers={"Idempotency-Key": new_id()}, json=body)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    frames = r.text.strip().split("\n\n")
    events = [(f.splitlines()[0][7:], json.loads(f.splitlines()[1][6:])) for f in frames]
    assert events[0][0] == "start" and events[-1][0] == "done"
    start, done = events[0][1], events[-1][1]
    parts = [data for name, data in events[1:-1] if name == "part"]
    for part in parts:
        validate("AnswerPart", part)
    return start, parts, done


def test_l0_greeting_zero_llm_and_persisted_question(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm_calls = 0

    async def fail_if_called(*args, **kwargs):
        nonlocal llm_calls
        llm_calls += 1
        raise AssertionError("L0 greeting should not invoke LLM")

    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(intent, "structured", fail_if_called)
    monkeypatch.setattr(router_node, "structured_router", fail_if_called)

    start, parts, _ = ask_parts(client, "你好！")
    assert llm_calls == 0
    assert len(parts) == 1
    assert parts[0]["status"] == "direct_reply"
    assert parts[0]["citations"] == []
    assert "企业知识问答助手" in parts[0]["text"]

    # Record persists question directly in DB and get_turn returns it
    row = conv_repo.record("employee", start["turn_id"])
    assert row.question == "你好！"
    turn = client.get(f"{API}/turns/{start['turn_id']}").json()
    validate("Turn", turn)
    assert turn["question"] == "你好！"


def test_l1_short_circuit_and_dynamic_capability_catalog(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    l2_calls = 0

    async def fake_l1(schema: type, instruction: str, payload: str) -> RouterResult:
        if "你能做什么" in payload:
            return RouterResult(intent="capability", confidence=0.96)
        if "陪我聊天" in payload:
            return RouterResult(intent="chitchat", confidence=0.95)
        if "审批到哪" in payload:
            return RouterResult(intent="personal_status", confidence=0.93)
        if "帮我提交" in payload:
            return RouterResult(intent="action_request", confidence=0.94)
        return RouterResult(intent="unsupported", confidence=0.92)

    async def fake_l2(*args, **kwargs):
        nonlocal l2_calls
        l2_calls += 1
        raise AssertionError("L1 high-confidence non-retrieval should not reach L2")

    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(settings, "router_llm_enabled", True)
    monkeypatch.setattr(router_node, "structured_router", fake_l1)
    monkeypatch.setattr(intent, "structured", fake_l2)

    # Employee capability lists authorized KB names/scopes, never internal kb_id
    _, cap_parts, _ = ask_parts(client, "你能做什么？")
    assert cap_parts[0]["status"] == "direct_reply" and cap_parts[0]["citations"] == []
    assert "人力资源部" in cap_parts[0]["text"]
    assert "kb_id" not in cap_parts[0]["text"] and "hr" not in cap_parts[0]["text"]

    _, chat_parts, _ = ask_parts(client, "你能陪我聊天吗")
    assert chat_parts[0]["status"] == "direct_reply" and "陪聊" in chat_parts[0]["text"]

    _, ps_parts, _ = ask_parts(client, "我的报销审批到哪了")
    assert ps_parts[0]["status"] == "unsupported" and "个人" in ps_parts[0]["text"]

    _, act_parts, _ = ask_parts(client, "帮我提交请假单")
    assert act_parts[0]["status"] == "unsupported" and "代为提交" in act_parts[0]["text"]

    _, unsup_parts, _ = ask_parts(client, "帮我写个冒泡排序")
    assert unsup_parts[0]["status"] == "unsupported"
    assert len({ps_parts[0]["text"], act_parts[0]["text"], unsup_parts[0]["text"]}) == 3
    assert l2_calls == 0


def test_clarification_interlude_freeze_and_recovery(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_payloads: list[str] = []

    async def fake_l2(schema: type, instruction: str, payload: str):
        if schema is QueryPlanResult:
            seen_payloads.append(payload)
            current_q = json.loads(payload)["question"]
            if "那份怎么查" in current_q:
                return QueryPlanResult(
                    subqueries=[
                        PlannedSubquery(
                            base_query_id=previous_id(payload),
                            text="那份怎么查",
                            intent="unclear",
                            kb_ids=[],
                            clarify_prompt="请问您想查询哪份制度？",
                        )
                    ],
                )
            if "你能做什么" in current_q:
                return QueryPlanResult(
                    subqueries=[
                        PlannedSubquery(
                            base_query_id=None, text="你能做什么", intent="capability", kb_ids=[]
                        )
                    ],
                )
            return QueryPlanResult(
                subqueries=[
                    PlannedSubquery(
                        base_query_id=previous_id(payload),
                        text="两江工厂考勤管理作业手册 表 1 申请",
                        intent="lookup",
                        kb_ids=["hr"],
                        constraints=changes(
                            QueryConstraints(factory="两江工厂", table_no=1, stage="申请")
                        ),
                    )
                ],
            )
        return RagAnswerResult(answerable=True, answer="申请时限为 3 工作日。", cited_indices=[1])

    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(settings, "router_llm_enabled", False)
    monkeypatch.setattr(intent, "structured", fake_l2)
    monkeypatch.setattr(answer, "structured", fake_l2)

    # Turn 1: Triggers clarify
    s1, p1, _ = ask_parts(client, "那份怎么查？")
    assert p1[0]["status"] == "clarify"
    cid = s1["conversation_id"]

    # Turn 2: Interlude (capability) -> must preserve pending_clarifications
    _, p2, _ = ask_parts(client, "你能做什么？", cid)
    assert p2[0]["status"] == "direct_reply"

    # Turn 3: User replies to clarification -> still receives pending clarification & no interlude noise
    _, p3, _ = ask_parts(client, "两江工厂考勤手册表 1 申请", cid)
    assert p3[0]["status"] in ("answered", "evidence_only")
    assert json.loads(seen_payloads[-1])["contexts"][0]["text"] == "那份怎么查"
    assert "你能做什么" not in seen_payloads[-1]


def test_topic_shift_isolation_and_constraint_scrubbing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_payloads: list[str] = []

    async def fake_l2(schema: type, instruction: str, payload: str):
        if schema is QueryPlanResult:
            seen_payloads.append(payload)
            if (
                "考勤" in json.loads(payload)["question"]
                and "报销" not in json.loads(payload)["question"]
            ):
                return QueryPlanResult(
                    subqueries=[
                        PlannedSubquery(
                            base_query_id=previous_id(payload),
                            text="两江工厂 考勤管理作业手册 表 1 申请",
                            intent="lookup",
                            kb_ids=["hr"],
                            constraints=changes(
                                QueryConstraints(
                                    document_no="RLZY-2026-0034", factory="两江工厂", table_no=1
                                )
                            ),
                        )
                    ],
                )
            if (
                "费用报销工作指引" in json.loads(payload)["question"]
                and seen_payloads.count(payload) == 1
            ):
                # A leaked factory and document number must trigger one corrective call.
                return QueryPlanResult(
                    subqueries=[
                        PlannedSubquery(
                            base_query_id=None,
                            text="费用报销工作指引 适用范围",
                            intent="explain",
                            kb_ids=["finance"],
                            constraints=changes(
                                QueryConstraints(document_no="RLZY-2026-0034", factory="两江工厂")
                            ),
                        )
                    ],
                )
            return QueryPlanResult(
                subqueries=[
                    PlannedSubquery(
                        base_query_id=None
                        if "换个话题" in json.loads(payload)["question"]
                        else previous_id(payload),
                        text="费用报销工作指引 适用范围 细节",
                        intent="explain",
                        kb_ids=["finance"],
                    )
                ],
            )
        return RagAnswerResult(answerable=True, answer="根据制度规定回答。", cited_indices=[1])

    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(settings, "router_llm_enabled", False)
    monkeypatch.setattr(intent, "structured", fake_l2)
    monkeypatch.setattr(answer, "structured", fake_l2)

    # Turn 1: HR topic with document_no & factory
    s1, p1, _ = ask_parts(client, "两江工厂 RLZY-2026-0034 表 1 考勤申请")
    assert p1[0]["status"] in ("answered", "evidence_only")
    cid = s1["conversation_id"]

    # Turn 2: Topic shift to Finance -> the model must correct stale filters before retrieval.
    _, p2, _ = ask_parts(client, "换个话题，费用报销工作指引的适用范围是什么？", cid)
    assert p2[0]["status"] in ("answered", "evidence_only")
    assert p2[0]["citations"][0]["kb_id"] == "finance"
    assert seen_payloads[-1] == seen_payloads[-2]

    # Turn 3: Follow-up on new topic -> old HR topic must NOT appear in recent history
    _, p3, _ = ask_parts(client, "它的具体要求呢？", cid)
    assert p3[0]["status"] in ("answered", "evidence_only")
    assert "RLZY-2026-0034" not in seen_payloads[-1]


def test_permission_downgrade_forces_topic_shift(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(client, "finance")
    seen_payloads: list[str] = []

    async def fake_l2(schema: type, instruction: str, payload: str):
        if schema is QueryPlanResult:
            seen_payloads.append(payload)
            return QueryPlanResult(
                subqueries=[
                    PlannedSubquery(
                        base_query_id=previous_id(payload),
                        text="考勤管理作业手册申请流程",
                        intent="lookup",
                        kb_ids=["hr"],
                    )
                ],
            )
        return RagAnswerResult(
            answerable=True, answer="考勤申请时限为 3 工作日。", cited_indices=[1]
        )

    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(settings, "router_llm_enabled", False)
    monkeypatch.setattr(intent, "structured", fake_l2)
    monkeypatch.setattr(answer, "structured", fake_l2)

    # Turn 1: finance user has access to both ["finance", "hr"], asks an HR question
    s1, p1, _ = ask_parts(client, "考勤管理作业手册申请流程")
    assert p1[0]["status"] in ("answered", "evidence_only")
    cid = s1["conversation_id"]

    # Revoke finance KB visibility for this user (simulate transfer/downgrade)
    with database(write=True) as db:
        fin_versions = db.query(Version).filter(Version.kb_id == "finance").all()
        saved_readers = {v.version_id: list(v.readers) for v in fin_versions}
        for v in fin_versions:
            v.readers = []

    try:
        # Turn 2: Same conversation -> analyze_intent detects lost "finance" KB -> forces topic_shift!
        _, p2, _ = ask_parts(client, "那具体时限呢？", cid)
        assert p2[0]["status"] in ("answered", "evidence_only")
        # Old conversation history must have been isolated (NOT passed to L2)
        assert not json.loads(seen_payloads[-1])["messages"]
        assert not json.loads(seen_payloads[-1])["contexts"]
        assert "考勤管理作业手册申请流程" not in seen_payloads[-1]
    finally:
        with database(write=True) as db:
            for vid, readers in saved_readers.items():
                db.get(Version, vid).readers = readers


def test_async_batch_memory_excludes_non_business_turns(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary_calls: list[str] = []
    seen_payloads: list[str] = []

    async def fake_structured(schema: type, instruction: str, payload: str):
        if schema is QueryPlanResult:
            seen_payloads.append(payload)
            return QueryPlanResult(
                subqueries=[
                    PlannedSubquery(
                        base_query_id=previous_id(payload),
                        text="费用报销工作指引适用范围",
                        intent="explain",
                        kb_ids=["finance"],
                    )
                ],
            )
        if schema is MemorySummaryResult:
            summary_calls.append(payload)
            return MemorySummaryResult(summary="批量归档后的业务记忆摘要。")
        return RagAnswerResult(answerable=True, answer="适用各部门。", cited_indices=[1])

    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(settings, "router_llm_enabled", False)
    monkeypatch.setattr(intent, "structured", fake_structured)
    monkeypatch.setattr(answer, "structured", fake_structured)

    # 7 business turns (14 msgs, archive_end=2 < batch 4) + 4 L0 greetings -> must NOT trigger summary yet
    s1, _, _ = ask_parts(client, "费用报销工作指引适用范围")
    cid = s1["conversation_id"]
    for i in range(6):
        ask_parts(client, f"业务追问 {i + 1}", cid)
    for _ in range(4):
        _, gp, _ = ask_parts(client, "谢谢", cid)
        assert gp[0]["status"] == "direct_reply"
    assert len(summary_calls) == 0

    # 8th business turn (16 business msgs, archive_end=4 >= batch 4) -> triggers async batch summary
    ask_parts(client, "业务追问 7", cid)
    assert client.portal is not None
    client.portal.call(answer.drain_memory_tasks)
    assert len(summary_calls) == 1
    assert "谢谢" not in summary_calls[0]

    # 9th business turn receives the asynchronously persisted memory_summary
    ask_parts(client, "业务追问 8", cid)
    assert json.loads(seen_payloads[-1])["summary"] == "批量归档后的业务记忆摘要。"
