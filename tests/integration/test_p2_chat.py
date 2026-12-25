import json
from pathlib import Path

import pytest
from conftest import sign_in

pytestmark = pytest.mark.usefixtures("enable_mock_llm")
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from backend.core.database import database
from backend.core.schema import new_id
from backend.knowledge_base.model import Version

API = "/api/v1"
spec = json.loads(Path("docs/api/openapi.json").read_text("utf8"))


def validate(name: str, data: dict) -> None:
    Draft202012Validator(
        {"components": spec["components"], "$ref": "#/components/schemas/" + name}
    ).validate(data)


def ask_parts(
    client: TestClient, q: str, cid: str | None = None, key: str | None = None
) -> tuple[dict, list[dict], dict]:
    body: dict[str, str] = {"question": q}
    if cid:
        body["conversation_id"] = cid
    r = client.post(API + "/turns", headers={"Idempotency-Key": key or new_id()}, json=body)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    frames = r.text.strip().split("\n\n")
    events = [(f.splitlines()[0][7:], json.loads(f.splitlines()[1][6:])) for f in frames]
    assert events[0][0] == "start" and events[-1][0] == "done"
    start = events[0][1]
    done = events[-1][1]
    parts = [data for name, data in events[1:-1] if name == "part"]
    assert len(parts) == done["part_count"]
    validate("TurnStartedEvent", start)
    validate("TurnCompletedEvent", done)
    for idx, part in enumerate(parts, 1):
        validate("AnswerPart", part)
        assert part["part_no"] == idx
    return start, parts, done


def test_cross_kb_compound_question(client: TestClient) -> None:
    start, parts, _ = ask_parts(client, "两江考勤手册和报销指引的表 1，申请各要多久？")
    assert len(parts) == 2
    assert parts[0]["status"] == "answered" and "3工作日" in parts[0]["text"]
    assert parts[0]["citations"][0]["kb_id"] == "hr"
    assert parts[1]["status"] == "answered" and "4工作日" in parts[1]["text"]
    assert parts[1]["citations"][0]["kb_id"] == "finance"

    # Verify committed turn preserves both parts in order
    turn = client.get(API + "/turns/" + start["turn_id"]).json()
    validate("Turn", turn)
    assert [p["part_no"] for p in turn["parts"]] == [1, 2]


def test_multipart_partial_no_evidence_and_no_borrowing(client: TestClient) -> None:
    # Employee can read RLZY-2026-0034 (HR public) but NOT CWB-2026-0035 (Finance-only)
    _, parts, _ = ask_parts(
        client, "按 RLZY-2026-0034 表 7 申请交给谁？另外 CWB-2026-0035 表 1 申请岗位是什么？"
    )
    assert len(parts) == 2
    assert parts[0]["status"] == "answered" and "绩效专员" in parts[0]["text"]
    assert parts[1]["status"] == "no_evidence" and parts[1]["citations"] == []

    # Finance specialist sees CWB-2026-0035 and RLZY-2026-0034 (public)
    sign_in(client, "finance")
    _, fin_parts, _ = ask_parts(
        client, "按 RLZY-2026-0034 表 7 申请交给谁？另外 CWB-2026-0035 表 1 申请岗位是什么？"
    )
    assert len(fin_parts) == 2
    assert fin_parts[0]["status"] == "answered" and "绩效专员" in fin_parts[0]["text"]
    assert fin_parts[1]["status"] == "answered" and "出纳" in fin_parts[1]["text"]


def test_cross_kb_coreference_and_ambiguity(client: TestClient) -> None:
    start, parts, _ = ask_parts(client, "两江考勤手册和报销指引的表 1，申请各要多久？")
    assert len(parts) == 2
    cid = start["conversation_id"]

    # Ambiguous reference across two active KBs -> clarify
    _, amb_parts, _ = ask_parts(client, "那份的责任岗位是谁？", cid)
    assert len(amb_parts) == 1 and amb_parts[0]["status"] == "clarify"

    # Explicit KB cue -> resolves to finance context
    _, fin_follow, _ = ask_parts(client, "财务那份的责任岗位是谁？", cid)
    assert len(fin_follow) == 1 and fin_follow[0]["status"] == "answered"
    assert fin_follow[0]["citations"][0]["kb_id"] == "finance"

    # Ordinal cue -> resolves to first context
    _, ord_follow, _ = ask_parts(client, "第一个的时限呢？", cid)
    assert len(ord_follow) == 1 and ord_follow[0]["status"] == "answered"


def test_long_conversation_and_revocation_safety(client: TestClient) -> None:
    sign_in(client, "finance")
    start, parts, _ = ask_parts(client, "CWB-2026-0035 表 1 申请岗位")
    assert parts[0]["status"] == "answered" and "出纳" in parts[0]["text"]
    cid = start["conversation_id"]
    vid = parts[0]["citations"][0]["version_id"]

    # Multiple follow-up turns in the same conversation
    for q in ["那时限呢？", "那责任岗位呢？", "那时限呢？", "那责任岗位呢？"]:
        _, p, _ = ask_parts(client, q, cid)
        assert p[0]["status"] == "answered"

    # Revoke access to CWB-2026-0035 -> conversation becomes inaccessible (404)
    try:
        with database(write=True) as db:
            db.get(Version, vid).readers = []
        r = client.post(
            API + "/turns",
            headers={"Idempotency-Key": new_id()},
            json={"conversation_id": cid, "question": "那时限呢？"},
        )
        assert r.status_code == 404
    finally:
        with database(write=True) as db:
            db.get(Version, vid).readers = ["finance"]
