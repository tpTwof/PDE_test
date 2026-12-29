import json

import pytest
from fastapi.testclient import TestClient

from backend.chat.nodes import answer, intent
from backend.chat.schema import (
    MemorySummaryResult,
    PlannedSubquery,
    QueryPlanResult,
    RagAnswerResult,
)
from backend.core.database import database
from backend.core.schema import new_id
from backend.knowledge_base.model import Version
from tests.mock_llm import previous_id


def submit(client: TestClient, question: str, cid: str | None = None) -> dict:
    body: dict[str, str] = {"question": question}
    if cid:
        body["conversation_id"] = cid
    r = client.post("/api/v1/turns", headers={"Idempotency-Key": new_id()}, json=body)
    assert "event: done" in r.text, r.text
    return json.loads(r.text.splitlines()[4][6:])


def submit_with_cid(client: TestClient, question: str, cid: str | None = None) -> tuple[str, dict]:
    body: dict[str, str] = {"question": question}
    if cid:
        body["conversation_id"] = cid
    r = client.post("/api/v1/turns", headers={"Idempotency-Key": new_id()}, json=body)
    assert "event: done" in r.text, r.text
    lines = r.text.splitlines()
    start = json.loads(lines[1][6:])
    part = json.loads(lines[4][6:])
    return start["conversation_id"], part


def test_no_wrong_document(client: TestClient) -> None:
    for q in [
        "报销台账表1申请负责岗位",
        "考勤手册表1申请时限 CWB-2026-0033",
        "报销指引的游泳池尺寸是多少？",
    ]:
        assert submit(client, q)["status"] == "no_evidence"


def test_delete_blocks_retry(client: TestClient) -> None:
    headers = {"Idempotency-Key": new_id()}
    body = {"question": "报销指引表1申请岗位"}
    r = client.post("/api/v1/turns", headers=headers, json=body)
    cid = json.loads(r.text.splitlines()[1][6:])["conversation_id"]
    assert client.delete("/api/v1/conversations/" + cid).status_code == 204
    assert client.post("/api/v1/turns", headers=headers, json=body).status_code == 404


@pytest.mark.usefixtures("supported_facts")
def test_model_boundaries_and_honest_refusal(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.core.config import settings

    q = "费用报销相关原始记录与凭证须至少保存几年？"
    calls: list[type] = []
    mode = "answered"

    async def simulate(
        schema: type, instruction: str, payload: str
    ) -> QueryPlanResult | RagAnswerResult:
        calls.append(schema)
        if schema is QueryPlanResult:
            return QueryPlanResult(
                subqueries=[
                    PlannedSubquery(
                        base_query_id=previous_id(payload),
                        text=q,
                        intent="lookup",
                        kb_ids=["finance"],
                    )
                ]
            )
        if mode == "answered":
            return RagAnswerResult(
                answerable=True,
                answer="根据费用报销工作指引，相关原始记录与凭证须至少保存 3 年。",
                cited_indices=[1],
            )
        if mode == "no_evidence":
            return RagAnswerResult(
                answerable=False,
                answer="当前可查阅的费用报销制度中未提及该问题的具体规定，因此无法回答。",
                cited_indices=[],
            )
        raise TimeoutError("upstream llm timeout")

    monkeypatch.setattr(intent, "structured", simulate)
    monkeypatch.setattr(answer, "structured", simulate)

    # 1. Global external query disabled -> offline fallback, no LLM calls, evidence_only
    part = submit(client, q)
    assert not calls and part["status"] == "evidence_only"
    assert "generation_disabled" in part["degraded"]

    # 2. Global enabled but document policy forbids external generation -> generation_disabled
    monkeypatch.setattr(settings, "allow_external_query", True)
    result = submit(client, q)
    assert "generation_disabled" in result["degraded"] and calls == [QueryPlanResult]

    vid = part["citations"][0]["version_id"]
    try:
        with database(write=True) as db:
            db.get(Version, vid).can_generate_externally = True

        # 3. Normal RAG synthesis -> answered with citation
        mode = "answered"
        answered = submit(client, q)
        assert answered["status"] == "answered"
        assert "3 年" in answered["text"]
        assert len(answered["citations"]) == 1
        assert "generation_failed" not in answered["degraded"]
        assert "generation_disabled" not in answered["degraded"]

        # 4. Honest refusal when evidence does not match -> no_evidence, NO generation_failed
        mode = "no_evidence"
        refused = submit(client, q)
        assert refused["status"] == "no_evidence"
        assert refused["citations"] == []
        assert "generation_failed" not in refused["degraded"]
        assert "无法回答" in refused["text"]

        # 5. Real LLM timeout -> evidence_only + generation_failed
        mode = "timeout"
        failed = submit(client, q)
        assert failed["status"] == "evidence_only"
        assert "generation_failed" in failed["degraded"]
        assert failed["citations"]
    finally:
        with database(write=True) as db:
            db.get(Version, vid).can_generate_externally = False


def test_external_intent_guardrails_and_memory_summary(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.core.config import settings

    seen_plan_payloads: list[str] = []
    summary_calls: list[str] = []
    mode = "valid"

    async def fake_structured(
        schema: type, instruction: str, payload: str
    ) -> QueryPlanResult | RagAnswerResult | MemorySummaryResult:
        if schema is QueryPlanResult:
            seen_plan_payloads.append(payload)
            if mode == "unauthorized_kb":
                return QueryPlanResult(
                    subqueries=[
                        PlannedSubquery(
                            base_query_id=previous_id(payload),
                            text="费用报销工作指引适用范围",
                            intent="lookup",
                            kb_ids=["secret_kb"],
                        )
                    ]
                )
            return QueryPlanResult(
                subqueries=[
                    PlannedSubquery(
                        base_query_id=previous_id(payload),
                        text="费用报销工作指引适用范围",
                        intent="explain",
                        kb_ids=["finance"],
                    )
                ]
            )
        if schema is MemorySummaryResult:
            summary_calls.append(payload)
            return MemorySummaryResult(summary="用户此前多次咨询费用报销工作指引的适用范围。")
        return RagAnswerResult(
            answerable=True,
            answer="费用报销工作指引适用于公司各部门的日常费用报销。",
            cited_indices=[1],
        )

    monkeypatch.setattr(intent, "structured", fake_structured)
    monkeypatch.setattr(answer, "structured", fake_structured)
    monkeypatch.setattr(settings, "allow_external_query", True)

    # Valid planning with authorized KB
    cid, part = submit_with_cid(client, "费用报销工作指引适用范围")
    assert part["status"] == "evidence_only" and len(seen_plan_payloads) == 1
    assert json.loads(seen_plan_payloads[0])["kb_catalog"]

    # Multi-turn history exceeds 6 turns + batch size 4 (8 business turns = 16 messages) -> async batch memory summary
    for i in range(7):
        _, _ = submit_with_cid(client, f"那它的第 {i + 1} 个细节呢？", cid)
    assert client.portal is not None
    client.portal.call(answer.drain_memory_tasks)
    assert len(summary_calls) >= 1

    # Next turn receives memory_summary in planning payload
    _, _ = submit_with_cid(client, "再确认一下这个规定？", cid)
    assert json.loads(seen_plan_payloads[-1])["summary"]

    # Unauthorized KB returned by external model -> safely downgraded to clarify (unclear)
    mode = "unauthorized_kb"
    blocked = submit(client, "费用报销工作指引适用范围")
    assert blocked["status"] == "clarify" and blocked["citations"] == []
