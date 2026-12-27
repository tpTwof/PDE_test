import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from weakref import WeakKeyDictionary

import pytest
from conftest import sign_in

from backend.chat import ratelimit
from backend.core.config import settings
from backend.core.database import database
from backend.core.exceptions import Failure
from backend.core.schema import new_id


@pytest.fixture(autouse=True)
def isolated_quota(monkeypatch):
    monkeypatch.setattr(settings, "chat_rate_limit_qpm", 1)
    monkeypatch.setattr(settings, "chat_daily_quota", 0)
    monkeypatch.setattr(ratelimit, "_memory", WeakKeyDictionary())
    monkeypatch.setattr(ratelimit, "_audit", {})


def submit(client, key=None, question="你好"):
    return client.post(
        "/api/v1/turns",
        headers={"Idempotency-Key": key or new_id(), "X-Chat-Stream-Version": "2"},
        json={"question": question},
    )


def test_limit_before_stream_replay_and_account_isolation(client, caplog):
    key = new_id()
    assert "event: done" in submit(client, key).text
    assert submit(client, key, "不同请求").status_code == 409
    assert "event: done" in submit(client, key).text
    for _ in range(6):
        blocked = submit(client, question="私密问题")
        assert blocked.status_code == 429
        assert blocked.json()["code"] == "rate_limited" and blocked.json()["is_retryable"]
        assert 0 < int(blocked.headers["Retry-After"]) <= 60
        assert blocked.json()["request_id"] == blocked.headers["X-Request-ID"]
    logs = [
        json.loads(m.removeprefix("chat_audit "))
        for m in caplog.messages
        if m.startswith("chat_audit ")
    ]
    assert [row["count"] for row in logs] == [1, 3]
    assert logs[1]["frequent"] and "私密问题" not in str(logs)
    client.cookies.clear()
    sign_in(client, "hr")
    assert "event: done" in submit(client).text


def test_audit_unsupported_excludes_replays(client, enable_mock_llm, monkeypatch, caplog):
    monkeypatch.setattr(settings, "chat_rate_limit_qpm", 0)
    key = new_id()
    for k in (key, key, new_id(), new_id()):
        assert '"status":"unsupported"' in submit(client, k, "帮我提交报销申请").text
    logs = [m for m in caplog.messages if m.startswith("chat_audit ")]
    assert len(logs) == 2 and '"frequent":true' in logs[-1]
    assert "报销" not in str(logs)


def test_suppressed_events_still_count_in_rolling_audit(monkeypatch, caplog):
    stamps = iter([0, 0.1, 0.2, 59, 59.1, 61, 61.1, 121.1])
    monkeypatch.setattr(ratelimit, "time", SimpleNamespace(monotonic=stamps.__next__))
    for i in range(8):
        ratelimit.audit("employee", str(i), "rate_limited")
    logs = [
        json.loads(m.removeprefix("chat_audit "))
        for m in caplog.messages
        if m.startswith("chat_audit ")
    ]
    assert [(row["request_id"], row["count"], row["frequent"]) for row in logs] == [
        ("0", 1, False),
        ("2", 3, True),
        ("5", 3, True),
        ("7", 1, False),
    ]


def test_quota_boundary_and_longer_wait(monkeypatch):
    window = ratelimit.Window(-1, 0, [])
    monkeypatch.setattr(settings, "chat_daily_quota", 1)
    window.charge(0.75)
    with pytest.raises(Failure) as failure:
        window.charge(1.5)
    assert failure.value.retry_after == 86399
    window.charge(172799.5)
    with pytest.raises(Failure) as failure:
        window.charge(172800)
    assert failure.value.retry_after == 60
    window.charge(172859.5)
    assert window.used == 1


def test_rollback_does_not_consume_quota():
    with pytest.raises(RuntimeError), database(write=True) as db:
        ratelimit.admit(db, "rollback")
        raise RuntimeError
    with database(write=True) as db:
        ratelimit.admit(db, "rollback")


def test_concurrent_single_admission(client):
    gate = Barrier(5)

    def attempt(_):
        gate.wait(5)
        return submit(client).status_code

    with ThreadPoolExecutor(max_workers=5) as pool:
        assert sorted(pool.map(attempt, range(5))) == [200, 429, 429, 429, 429]
