import json
from pathlib import Path

import pytest
from conftest import sign_in
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy import select

from backend.auth.schema import RequestContext
from backend.auth.service import authenticate_session
from backend.chat import service
from backend.chat.schema import ChatRequest
from backend.core.database import database
from backend.core.schema import new_id
from backend.knowledge_base.model import Version
from backend.main import app

API = "/api/v1"
spec = json.loads(Path("docs/api/openapi.json").read_text("utf8"))


def validate(name: str, data: dict) -> None:
    Draft202012Validator(
        {"components": spec["components"], "$ref": "#/components/schemas/" + name}
    ).validate(data)


def post(client: TestClient, q: str, cid: str | None = None, key: str | None = None):
    body = {"question": q}
    if cid:
        body["conversation_id"] = cid
    return client.post(API + "/turns", headers={"Idempotency-Key": key or new_id()}, json=body)


def ask(
    client: TestClient, q: str, cid: str | None = None, key: str | None = None
) -> tuple[dict, dict]:
    r = post(client, q, cid, key)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    frames = r.text.strip().split("\n\n")
    assert [f.splitlines()[0] for f in frames] == ["event: start", "event: part", "event: done"], (
        r.text
    )
    start, part, done = [json.loads(f.splitlines()[1][6:]) for f in frames]
    assert start["request_id"] == r.headers["x-request-id"] and start["turn_id"] == done["turn_id"]
    if cid:
        assert cid == start["conversation_id"]
    for name, obj in zip(
        ["TurnStartedEvent", "AnswerPart", "TurnCompletedEvent"], [start, part, done], strict=True
    ):
        validate(name, obj)
    return start, part


@pytest.mark.usefixtures("enable_mock_llm")
@pytest.mark.parametrize("chapter", ["", "第 2 章"])
def test_exact(client: TestClient, chapter: str) -> None:
    start, part = ask(client, f"按 RLZY-2026-0034 {chapter} 表 7，申请交给谁？")
    assert "绩效专员" in part["text"] and part["status"] == "answered"
    cite = part["citations"][0]
    assert cite["location"]["label"] == "第 2 章表 7 第 1 条"
    preview = client.get(API + "/citations/" + cite["citation_id"]).json()
    validate("CitationPreview", preview)
    assert "责任岗位：绩效专员" in preview["original"]
    _, follow = ask(client, "那时限呢？", start["conversation_id"])
    assert "3工作日" in follow["text"] and follow["citations"][0]["location"] == cite["location"]


@pytest.mark.usefixtures("enable_mock_llm")
def test_history(client: TestClient) -> None:
    start, part = ask(client, "考勤手册表 1 申请要多久？")
    assert part["status"] == "clarify" and len(part["choices"]) == 2
    cid = start["conversation_id"]
    for q, n in [("两江工厂", 3), ("换成未标工厂的呢？", 2)]:
        _, p = ask(client, q, cid)
        assert f"{n}工作日" in p["text"]
    assert ask(client, "那份呢？")[1]["status"] == "clarify"
    path = API + "/conversations/" + cid
    first = client.get(path + "/turns?limit=1").json()
    validate("TurnPageResponse", first)
    second = client.get(path + "/turns", params={"cursor": first["next_cursor"]}).json()
    assert [x["question"] for x in second["items"]] == ["两江工厂", "换成未标工厂的呢？"]
    assert client.patch(path, json={"title": "  工厂  "}).json()["title"] == "工厂"
    assert client.delete(path).status_code == 204
    assert client.get(path + "/turns").status_code == 404
    assert client.get(API + "/turns/" + start["turn_id"]).status_code == 404


@pytest.mark.usefixtures("enable_mock_llm")
@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("我的钱到账了吗", "unsupported"),
        ("帮我提交", "unsupported"),
        ("按 RLZY-2026-0034 第 1 章表7申请交给谁", "no_evidence"),
        ("按 RLZY-2026-0034 表7第2行申请交给谁", "no_evidence"),
        ("RLZY-2026-0034 V2.0 表7申请岗位", "no_evidence"),
        ("XYZ-2000-9999 表1申请岗位", "no_evidence"),
        ("报销申请时限", "clarify"),
        ("考勤手册表1", "clarify"),
    ],
)
def test_intent(client: TestClient, q: str, expected: str) -> None:
    _, part = ask(client, q)
    assert part["status"] == expected


def test_offline_generation_disabled(client: TestClient) -> None:
    _, part = ask(client, "费用报销相关原始记录与凭证须至少保存几年？")
    assert part["status"] == "evidence_only"
    assert "3年" in part["text"] and "generation_disabled" in part["degraded"]


def test_finance_and_revocation(client: TestClient) -> None:
    assert "4工作日" in ask(client, "报销指引表1申请多久？")[1]["text"]
    q = "CWB-2026-0035 表 1 申请岗位"
    assert ask(client, q)[1]["status"] == "no_evidence"
    sign_in(client, "finance")
    key = new_id()
    start, part = ask(client, q, key=key)
    assert "出纳" in part["text"]
    cid = start["conversation_id"]
    paths = [
        "/citations/" + part["citations"][0]["citation_id"],
        "/turns/" + start["turn_id"],
        "/conversations/" + cid + "/turns",
    ]
    for path in paths:
        assert client.get(API + path).status_code == 200
    sign_in(client, "employee")
    for path in paths:
        assert client.get(API + path).status_code == 404
    assert post(client, "继续", cid).status_code == 404
    sign_in(client, "finance")
    vid = part["citations"][0]["version_id"]
    try:
        with database(write=True) as db:
            db.get(Version, vid).readers = []
        for path in paths:
            assert client.get(API + path).status_code == 404
        assert cid not in client.get(API + "/conversations").text
        assert post(client, q, key=key).status_code == 404
    finally:
        with database(write=True) as db:
            db.get(Version, vid).readers = ["finance"]


def test_replay_and_conflict(client: TestClient) -> None:
    key = new_id()
    q = "报销指引表1申请时限"
    start, part = ask(client, q, key=key)
    again, replayed = ask(client, q, key=key)
    assert again["turn_id"] == start["turn_id"] and replayed == part
    assert post(client, "不同内容", key=key).status_code == 409
    turn = client.get(API + "/turns/" + start["turn_id"]).json()
    validate("Turn", turn)
    assert turn["parts"] == [part]


@pytest.mark.usefixtures("enable_mock_llm")
def test_cancel_and_parallel(client: TestClient) -> None:
    cid = ask(client, "考勤手册表1申请要多久")[0]["conversation_id"]
    sid = client.cookies["sid"]
    context = RequestContext(
        user=authenticate_session(sid),
        sid=sid,
        request_id=new_id(),
        can_send_query_externally=True,
    )
    svc = app.state.conversations
    key = new_id()
    pending = client.portal.call(
        svc.reserve_turn, context, ChatRequest(question="两江工厂", conversation_id=cid), key
    )
    assert post(client, "下一条", cid).status_code == 409
    assert client.delete(API + "/conversations/" + cid).status_code == 409
    assert client.get(API + "/turns/" + pending.turn_id).status_code == 409
    stream = service.create_turn(svc, context, pending)
    assert client.portal.call(anext, stream).event == "start"
    client.portal.call(stream.aclose)
    assert client.get(API + "/turns/" + pending.turn_id).status_code == 404
    assert "3工作日" in ask(client, "两江工厂", cid, key)[1]["text"]


@pytest.mark.usefixtures("enable_mock_llm")
def test_failed_commit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    cid = ask(client, "RLZY-2026-0034 表7申请交给谁？")[0]["conversation_id"]

    def reject(*args: object) -> None:
        raise RuntimeError("private")

    with monkeypatch.context() as patch:
        patch.setattr(service.conversation, "commit_turn", reject)
        response = post(client, "改为表1审核", cid)
        assert (
            "event: error" in response.text
            and "private" not in response.text
            and "event: done" not in response.text
        )
    p = ask(client, "时限呢？", cid)[1]
    assert p["citations"][0]["location"]["table_no"] == 7
    assert len(client.get(API + "/conversations/" + cid + "/turns").json()["items"]) == 2


def test_policy(client: TestClient) -> None:
    with database() as db:
        docs = list(db.scalars(select(Version)))
        assert len(docs) == 45 and sum("employees" in d.readers for d in docs) == 3
        assert not any(d.can_generate_externally or d.can_embed_externally for d in docs)
