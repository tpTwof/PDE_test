import json

import pytest
from fastapi.testclient import TestClient

from backend.chat.nodes import answer, intent, table
from backend.chat.schema import ColumnResult, IntentResult, QuoteResult
from backend.core.database import database
from backend.core.schema import new_id
from backend.knowledge_base.model import Version


def submit(client: TestClient, question: str) -> dict:
    r = client.post(
        "/api/v1/turns", headers={"Idempotency-Key": new_id()}, json={"question": question}
    )
    assert "event: done" in r.text, r.text
    return json.loads(r.text.splitlines()[4][6:])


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


def test_model_boundaries(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core.config import settings

    q = "费用报销相关原始记录与凭证须至少保存几年？"
    calls = []

    async def simulate(schema: type, instruction: str, payload: str) -> IntentResult | QuoteResult:
        calls.append(schema)
        if schema is IntentResult:
            return IntentResult(intent="lookup", kb_ids=["finance"])
        return QuoteResult(quote="未经核实的答案")

    monkeypatch.setattr(intent, "structured", simulate)
    monkeypatch.setattr(answer, "structured", simulate)
    part = submit(client, q)
    assert not calls and part["status"] == "evidence_only"
    monkeypatch.setattr(settings, "allow_external_query", True)
    result = submit(client, q)
    assert "generation_disabled" in result["degraded"] and calls == [IntentResult]
    vid = part["citations"][0]["version_id"]
    try:
        with database(write=True) as db:
            db.get(Version, vid).can_generate_externally = True
        result = submit(client, q)
        assert calls[-1] is QuoteResult and "generation_failed" in result["degraded"]
        assert result["text"] == part["text"]
    finally:
        with database(write=True) as db:
            db.get(Version, vid).can_generate_externally = False


def test_table_model_column_selection(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core.config import settings

    q = "RLZY-2026-0034 表 7 第 1 行的对接人"
    chosen = "责任岗位"

    async def fake_intent(schema: type, instruction: str, payload: str) -> IntentResult:
        return IntentResult(intent="lookup", kb_ids=["hr"])

    async def fake_column(schema: type, instruction: str, payload: str) -> ColumnResult:
        assert schema is ColumnResult
        return ColumnResult(column=chosen)

    monkeypatch.setattr(intent, "structured", fake_intent)
    monkeypatch.setattr(table, "structured", fake_column)
    monkeypatch.setattr(settings, "allow_external_query", True)

    offline = submit(client, q)
    vid = offline["citations"][0]["version_id"]
    try:
        with database(write=True) as db:
            db.get(Version, vid).can_generate_externally = True
        answered = submit(client, q)
        assert answered["status"] == "answered" and "绩效专员" in answered["text"]
        chosen = "不存在的表头"
        fallback = submit(client, q)
        assert fallback["status"] == "evidence_only" and fallback["degraded"] == [
            "generation_failed"
        ]
    finally:
        with database(write=True) as db:
            db.get(Version, vid).can_generate_externally = False


def test_external_intent_refinement_and_guardrails(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.core.config import settings

    seen_payloads: list[str] = []
    mode = "valid"

    async def fake_refine(schema: type, instruction: str, payload: str) -> IntentResult:
        assert schema is IntentResult
        seen_payloads.append(payload)
        if mode == "unauthorized_kb":
            return IntentResult(intent="lookup", kb_ids=["secret_kb"])
        return IntentResult(intent="explain", kb_ids=["finance"])

    monkeypatch.setattr(intent, "structured", fake_refine)
    monkeypatch.setattr(settings, "allow_external_query", True)

    # Valid refinement with authorized KB
    part = submit(client, "费用报销工作指引适用范围")
    assert part["status"] == "evidence_only" and len(seen_payloads) == 1
    assert "授权知识库" in seen_payloads[0]

    # Unauthorized KB returned by external model -> safely downgraded to clarify (unclear)
    mode = "unauthorized_kb"
    blocked = submit(client, "费用报销工作指引适用范围")
    assert blocked["status"] == "clarify" and blocked["citations"] == []
