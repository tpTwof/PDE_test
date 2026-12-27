import asyncio
import json
import logging
import time

import pytest

from backend.chat.nodes import answer, intent
from backend.core import timing
from backend.core.config import settings
from backend.core.schema import new_id


@pytest.fixture
def timelines(monkeypatch, caplog):
    monkeypatch.setattr(settings, "turn_timing_enabled", True)
    caplog.set_level(logging.INFO, logger=timing.__name__)

    def read():
        return [
            json.loads(m.removeprefix("turn_timing "))
            for m in caplog.messages
            if m.startswith("turn_timing ")
        ]

    return read


def test_timing_attribution(client, enable_mock_llm, monkeypatch, timelines):
    planner = intent.structured
    retrieve = answer.knowledge.retrieve_evidence

    async def route(*args):
        await asyncio.sleep(0.01)
        return await planner(*args)

    def lookup(*args, **kwargs):
        time.sleep(0.01)
        return retrieve(*args, **kwargs)

    async def stream(schema, instruction, payload, send):
        await asyncio.sleep(0.01)
        await send(" ")
        await send("私密回答")
        return schema(answerable=True, answer=" 私密回答", cited_indices=[1])

    outcomes = iter(["contradicted", "supported"])

    async def verify(*args, **kwargs):
        await asyncio.sleep(0.01)
        return next(outcomes)

    monkeypatch.setattr(intent, "structured", route)
    monkeypatch.setattr(answer.knowledge, "retrieve_evidence", lookup)
    monkeypatch.setattr(answer, "stream_structured", stream)
    monkeypatch.setattr(answer, "verify", verify)
    headers = {"X-Chat-Stream-Version": "2", "Idempotency-Key": new_id()}
    body = {"question": "报销指引表1申请时限"}
    r = client.post("/api/v1/turns", headers=headers, json=body)
    client.post("/api/v1/turns", headers=headers, json=body)
    live, replay = timelines()
    assert live["request_id"] == r.headers["x-request-id"]
    assert live["status"] == replay["status"] == "done"
    assert not live["replay"] and replay["replay"] and replay["turn_id"] == live["turn_id"]
    assert not any(s["name"] == "generate" for s in replay["spans"])
    assert "私密回答" not in str(live) and body["question"] not in str(live)
    stages = {s["name"]: s for s in live["spans"]}
    for name in ("l2_model", "retrieval", "generate", "verify"):
        assert stages[name]["end_ms"] - stages[name]["start_ms"] >= 8
    for stage in ("delta_enqueue", "delta_write"):
        assert [
            (s["part_no"], s["attempt"], s["seq"]) for s in live["spans"] if s["name"] == stage
        ] == [(1, 1, 2), (1, 2, 2)]
    assert (
        stages["snapshot"]["end_ms"]
        <= stages["commit"]["start_ms"]
        <= stages["done_write"]["end_ms"]
    )


def test_timing_parallel_cancel(timelines):
    async def job(n):
        timing.branch(n, 1)
        with timing.span("work"):
            await asyncio.sleep(0)
            await asyncio.to_thread(timing.mark, "worker")
            if n == 1:
                raise asyncio.CancelledError("private")

    async def run():
        with timing.timeline(new_id()):
            await asyncio.gather(job(1), job(2), return_exceptions=True)

    asyncio.run(run())
    (record,) = timelines()
    assert record["status"] == "interrupted" and "private" not in str(record)
    assert {s["part_no"]: s.get("error") for s in record["spans"] if s["name"] == "work"} == {
        1: "CancelledError",
        2: None,
    }
    assert sorted(s["part_no"] for s in record["spans"] if s["name"] == "worker") == [1, 2]


def test_rejected_and_disabled(client, monkeypatch, timelines):
    client.post("/api/v1/turns", json={})
    monkeypatch.setattr(settings, "turn_timing_enabled", False)
    client.post("/api/v1/turns", json={})
    (record,) = timelines()
    assert record["status"] == "rejected" and record["turn_id"] is None
