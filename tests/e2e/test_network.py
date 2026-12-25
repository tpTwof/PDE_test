"""Exercise disconnects and checkpoint recovery over real loopback TCP."""

import asyncio
import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from backend.chat import service
from backend.core.schema import new_id
from backend.main import app, serving


@contextmanager
def serve() -> Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        previous = app.state.conversations
        server = uvicorn.Server(uvicorn.Config(app, lifespan="on", log_level="error", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(250):
                if server.started:
                    break
                time.sleep(0.02)
            assert server.started
            yield url
        finally:
            server.should_exit = True
            thread.join(5)
            app.state.conversations = previous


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
            assert cancelled.wait(3)
        assert network.get("/api/v1/turns/" + start["turn_id"]).status_code == 404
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
