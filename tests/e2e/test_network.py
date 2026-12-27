"""Exercise disconnects and checkpoint recovery over real loopback TCP."""

import asyncio
import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.chat import service
from backend.conversation.service import active_turn_ids
from backend.core.schema import new_id
from backend.main import app, serving
from tests.evaluation.network import serve


def wait_for_cleanup(client, turn_id):
    # The model stops before the shielded reservation cleanup commits.
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        status = client.get("/api/v1/turns/" + turn_id).status_code
        assert status in (409, 404)
        if status == 404 and turn_id not in active_turn_ids():
            return
        time.sleep(0.05)
    pytest.fail("Cancelled turn still reserved or renewing")


def test_disconnect(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app.router, "lifespan_context", serving)
    cancelled = threading.Event()
    entered = threading.Event()

    async def hold(*args: object) -> None:
        entered.set()
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.set()

    key = new_id()
    with (
        serve() as url,
        httpx.Client(
            base_url=url,
            cookies={"sid": client.cookies["sid"]},
            headers={"Origin": url, "Idempotency-Key": key},
            trust_env=False,
        ) as network,
    ):
        with monkeypatch.context() as patch:
            patch.setattr(service, "run_graph", hold)
            with network.stream(
                "POST", "/api/v1/turns", json={"question": "报销指引表1申请时限"}
            ) as response:
                lines = response.iter_lines()
                assert next(lines) == "event: start"
                start = json.loads(next(lines)[6:])
                assert entered.wait(2)
                assert start["turn_id"] in active_turn_ids()
            assert cancelled.wait(3)
        wait_for_cleanup(network, start["turn_id"])
        result = network.post("/api/v1/turns", json={"question": "报销指引表1申请时限"})
        assert "event: done" in result.text and "4工作日" in result.text


def test_persistent_saver(
    client: TestClient, enable_mock_llm: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = client.post(
        "/api/v1/turns",
        headers={"Idempotency-Key": new_id()},
        json={"question": "考勤手册表1申请要多久？"},
    )
    assert "event: done" in first.text
    cid = json.loads(first.text.splitlines()[1][6:])["conversation_id"]
    previous = app.state.conversations
    try:
        # The outer fixture already holds the exclusive instance lock.
        monkeypatch.setattr(app.router, "lifespan_context", serving)
        # Reopen both SQLite stores via a new lifespan, without reusing the compiled graph.
        with TestClient(
            app, headers={"origin": "http://testserver"}, cookies={"sid": client.cookies["sid"]}
        ) as restarted:
            assert previous is not app.state.conversations
            r = restarted.post(
                "/api/v1/turns",
                headers={"Idempotency-Key": new_id()},
                json={"conversation_id": cid, "question": "两江工厂"},
            )
            assert "3工作日" in r.text
    finally:
        app.state.conversations = previous


def test_disconnect_verification_then_recover_committed_turn(client, enable_mock_llm, monkeypatch):
    from backend.chat.nodes import answer

    monkeypatch.setattr(app.router, "lifespan_context", serving)
    entered, closed = threading.Event(), threading.Event()
    calls = []

    async def stream(schema, instruction, payload, send):
        calls.append(True)
        await send("申请时限")
        return schema(answerable=True, answer="申请时限", cited_indices=[1])

    async def verify(*args, **kwargs):
        entered.set()
        try:
            await asyncio.sleep(30)
        finally:
            closed.set()

    monkeypatch.setattr(answer, "stream_structured", stream)
    path = "/api/v1/turns"
    body = {"question": "报销指引表1申请时限"}
    with (
        serve() as url,
        httpx.Client(
            base_url=url,
            cookies={"sid": client.cookies["sid"]},
            headers={"Origin": url, "X-Chat-Stream-Version": "2", "Idempotency-Key": new_id()},
            timeout=6,
            trust_env=False,
        ) as net,
    ):
        with monkeypatch.context() as patch:
            patch.setattr(answer, "verify", verify)
            with net.stream("POST", path, json=body) as response:
                lines = response.iter_lines()
                assert next(lines) == "event: start"
                cancelled_id = json.loads(next(lines)[6:])["turn_id"]
                assert entered.wait(4)
            assert closed.wait(3)
            wait_for_cleanup(net, cancelled_id)
        # Cut the new stream at the first formal part rather than reading done.
        with net.stream("POST", path, json=body) as response:
            lines = response.iter_lines()
            assert next(lines) == "event: start"
            turn_id = json.loads(next(lines)[6:])["turn_id"]
            for line in lines:
                if line == "event: part":
                    part = json.loads(next(lines)[6:])
                    break
            else:
                pytest.fail("No committed part")
        assert part["status"] == "answered"
        assert net.get(f"{path}/{turn_id}").json()["parts"] == [part]
        replay = net.post(path, json=body)
        assert "event: done" in replay.text and "event: delta" not in replay.text
        assert json.loads(replay.text.splitlines()[1][6:])["turn_id"] == turn_id
        assert len(calls) == 2
