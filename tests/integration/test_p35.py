import asyncio
import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from backend.chat.nodes import answer
from backend.chat.schema import RagAnswerResult
from backend.core.config import settings
from backend.core.schema import new_id
from backend.main import app, serving
from tests.evaluation.network import serve
from tests.evaluation.runner import _parse_sse

PATH = "/api/v1/turns"
BODY = {"question": "报销指引表1申请时限"}


def headers():
    return {"X-Chat-Stream-Version": "2", "Idempotency-Key": new_id()}


def test_disconnect_before_first_frame(client):
    from backend.auth.schema import RequestContext
    from backend.auth.service import authenticate_session
    from backend.chat.router import submit
    from backend.chat.schema import ChatRequest

    sid = client.cookies["sid"]
    context = RequestContext(
        user=authenticate_session(sid),
        sid=sid,
        request_id=new_id(),
        can_send_query_externally=False,
    )
    key = headers()

    async def disconnect():
        response = await submit(
            SimpleNamespace(app=app), ChatRequest(**BODY), key["Idempotency-Key"], context, "2"
        )

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            assert message["type"] == "http.response.start"
            await asyncio.sleep(10)

        await asyncio.wait_for(response({}, receive, send), 2)

    client.portal.call(disconnect)
    assert "event: done" in client.post(PATH, headers=key, json=BODY).text


def test_bounded_channel_refuses_stalled_consumer(monkeypatch):
    from backend.chat.events import channel, progress
    from backend.core.exceptions import Failure

    async def stalled():
        queue = asyncio.Queue(maxsize=1)
        token = channel.set(queue)
        try:
            await progress("routing", "正在分析")
            with pytest.raises(Failure) as failure:
                await progress("retrieving", "正在检索")
            assert failure.value.status == 503 and queue.qsize() == 1
        finally:
            channel.reset(token)

    monkeypatch.setattr(settings, "stream_timeout", 0.01)
    asyncio.run(stalled())


@pytest.mark.usefixtures("enable_mock_llm")
@pytest.mark.parametrize(
    ("results", "expected", "calls"),
    [
        (["contradicted", "supported"], "answered", 2),
        (["insufficient", "contradicted"], "evidence_only", 2),
        (["unavailable"], "evidence_only", 1),
        ([], "evidence_only", 2),
    ],
)
def test_verify_reset_replay(client, monkeypatch, results, expected, calls):
    generated = []
    verdicts = iter(results)

    async def stream(schema, instruction, payload, send):
        text = "错误草稿" if not generated else "修正结论"
        generated.append(text)
        await send(text)
        return schema(answerable=True, answer=text, cited_indices=[1 if results else 999])

    async def verify(question, text, evidence, *, external_authorized, scoped=False):
        assert external_authorized
        assert len(evidence) == 1 and "错误草稿" not in evidence[0]
        return next(verdicts)

    monkeypatch.setattr(answer, "stream_structured", stream)
    monkeypatch.setattr(answer, "verify", verify)
    key = headers()
    r = client.post(PATH, headers=key, json=BODY)
    start, parts, _ = _parse_sse(r.text)
    assert parts[0]["status"] == expected and "错误草稿" not in parts[0]["text"]
    assert parts[0]["citations"]
    if not results:
        assert parts[0]["reason_code"] == "citation_invalid"
    assert r.text.count("event: delta") == calls
    assert '"reset":true' in r.text
    if calls == 2:
        assert r.text.index('"state":"retry"') < r.text.index("修正结论")
    saved = client.get(PATH + "/" + start["turn_id"]).json()
    assert saved["parts"] == parts
    replay = client.post(PATH, headers=key, json=BODY)
    assert "event: delta" not in replay.text and len(generated) == calls
    assert _parse_sse(replay.text)[1] == parts


def test_tcp_cancel_during_delta(client, enable_mock_llm, monkeypatch):
    monkeypatch.setattr(app.router, "lifespan_context", serving)
    closed = threading.Event()

    async def stream(schema, instruction, payload, send):
        try:
            await send("半截回答")
            await asyncio.sleep(30)
        finally:
            closed.set()

    monkeypatch.setattr(answer, "stream_structured", stream)
    key = headers()
    with (
        serve() as url,
        httpx.Client(
            base_url=url,
            cookies={"sid": client.cookies["sid"]},
            headers={"origin": url},
            timeout=5,
            trust_env=False,
        ) as net,
    ):
        with net.stream("POST", PATH, headers=key, json=BODY) as response:
            for line in response.iter_lines():
                if line.startswith("data: "):
                    data = json.loads(line[6:])
                    if "request_id" in data:
                        turn_id = data["turn_id"]
                    if "delta" in data:
                        break
        assert closed.wait(3)
        for _ in range(30):
            if net.get(PATH + "/" + turn_id).status_code == 404:
                break
            time.sleep(0.05)
        else:
            pytest.fail("reservation leaked")

        async def retry(schema, instruction, payload, send):
            await send("最终回答")
            return RagAnswerResult(answerable=True, answer="最终回答", cited_indices=[1])

        monkeypatch.setattr(answer, "stream_structured", retry)
        assert _parse_sse(net.post(PATH, headers=key, json=BODY).text)[1][0]["text"] == "最终回答"


def test_tool_stream_fragments(monkeypatch):
    from backend.infrastructure import llm

    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(settings, "deepseek_api_key", llm.SecretStr("mock"))
    raw = json.dumps({"cited_indices": [1], "answerable": True, "answer": '甲"\\\n乙😀'})

    class Stream:
        closed = False

        async def __aiter__(self):
            for i, char in enumerate(raw):
                fn = SimpleNamespace(name="RagAnswerResult" if i == 0 else None, arguments=char)
                delta = SimpleNamespace(
                    reasoning_content="secret",
                    tool_calls=[SimpleNamespace(index=0, id=None, function=fn)],
                )
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            index=0,
                            delta=delta,
                            finish_reason="tool_calls" if i == len(raw) - 1 else None,
                        )
                    ]
                )

        async def close(self):
            self.closed = True

    stream = Stream()

    async def create(**kwargs):
        assert "test@example.com" not in str(kwargs)
        return stream

    monkeypatch.setattr(
        llm,
        "_get_client",
        lambda **kwargs: SimpleNamespace(async_client=SimpleNamespace(create=create)),
    )
    out = []

    async def send(value):
        out.append(value)

    reply = asyncio.run(llm.stream_structured(RagAnswerResult, "system", "test@example.com", send))
    assert "".join(out) == reply.answer and len(out) > 1 and stream.closed


def test_two_questions_out_of_order(client, enable_mock_llm, monkeypatch):
    monkeypatch.setattr(settings, "generation_per_turn", 2)

    async def stream(schema, instruction, payload, send):
        text = payload.split("检索子问：")[1].splitlines()[0]
        if "考勤" in text:
            await asyncio.sleep(0.2)
        await send(text)
        return schema(answerable=True, answer=text, cited_indices=[1])

    monkeypatch.setattr(answer, "stream_structured", stream)
    r = client.post(
        PATH, headers=headers(), json={"question": "两江考勤手册和报销指引的表 1，申请各要多久？"}
    )
    parts = _parse_sse(r.text)[1]
    assert [p["part_no"] for p in parts] == [1, 2]
    assert [
        json.loads(f.splitlines()[1][6:])["part_no"]
        for f in r.text.split("\n\n")
        if f.startswith("event: delta")
    ] == [2, 1]


def test_stop_while_committing(client, enable_mock_llm, monkeypatch):
    from backend.conversation import service

    entered = threading.Event()
    release = threading.Event()
    original = service.commit_turn

    def commit(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)

    async def stream(schema, instruction, payload, send):
        await send("完整回答")
        return schema(answerable=True, answer="完整回答", cited_indices=[1])

    monkeypatch.setattr(app.router, "lifespan_context", serving)
    monkeypatch.setattr(service, "commit_turn", commit)
    monkeypatch.setattr(answer, "stream_structured", stream)
    key = headers()
    with (
        serve() as url,
        httpx.Client(
            base_url=url,
            cookies={"sid": client.cookies["sid"]},
            headers={"origin": url},
            timeout=8,
            trust_env=False,
        ) as net,
    ):
        with net.stream("POST", PATH, headers=key, json=BODY) as response:
            lines = response.iter_lines()
            assert next(lines) == "event: start"
            tid = json.loads(next(lines)[6:])["turn_id"]
            assert entered.wait(4)
        try:
            assert net.get(PATH + "/" + tid).status_code == 409
        finally:
            release.set()
        for _ in range(50):
            fetched = net.get(PATH + "/" + tid)
            if fetched.status_code == 200:
                break
            time.sleep(0.05)
        assert fetched.json()["parts"][0]["text"] == "完整回答"
        assert _parse_sse(net.post(PATH, headers=key, json=BODY).text)[0]["turn_id"] == tid


def test_revoke_during_stream(client, enable_mock_llm, monkeypatch):
    from backend.core.exceptions import Failure

    original = answer.knowledge.verify_access
    denied = False

    def guard(ctx, refs, purpose):
        if purpose == "generate" and denied:
            raise Failure(404)
        return original(ctx, refs, purpose)

    async def stream(schema, instruction, payload, send):
        nonlocal denied
        denied = True
        await send("已撤权")
        pytest.fail("revocation must stop stream")

    monkeypatch.setattr(answer.knowledge, "verify_access", guard)
    monkeypatch.setattr(answer, "stream_structured", stream)
    r = client.post(PATH, headers=headers(), json=BODY)
    assert "event: error" in r.text and "已撤权" not in r.text and "event: part" not in r.text
    tid = json.loads(r.text.splitlines()[1][6:])["turn_id"]
    assert client.get(PATH + "/" + tid).status_code == 404


@pytest.mark.parametrize("stage", ["generation", "verification", "retry"])
def test_history_revoked_after_planning(client, enable_mock_llm, monkeypatch, stage):
    from backend.chat import access
    from backend.core.exceptions import Failure

    cid = _parse_sse(client.post(PATH, headers={"Idempotency-Key": new_id()}, json=BODY).text)[0][
        "conversation_id"
    ]
    original = access.authorize
    lookup = answer.knowledge.retrieve_evidence
    denied = False
    calls = []

    def guard(ctx, conversation_id):
        assert conversation_id == cid
        if denied:
            raise Failure(404)
        return original(ctx, conversation_id)

    def retrieve(*args, **kwargs):
        nonlocal denied
        result = lookup(*args, **kwargs)
        denied = stage == "generation"
        return result

    async def stream(schema, instruction, payload, send):
        nonlocal denied
        calls.append("generation")
        await send("草稿")
        denied = stage == "verification"
        return schema(answerable=True, answer="草稿", cited_indices=[1])

    async def verify(*args, **kwargs):
        nonlocal denied
        calls.append("verification")
        denied = True
        return "insufficient"

    monkeypatch.setattr(access, "authorize", guard)
    monkeypatch.setattr(answer.knowledge, "retrieve_evidence", retrieve)
    monkeypatch.setattr(answer, "stream_structured", stream)
    monkeypatch.setattr(answer, "verify", verify)
    response = client.post(PATH, headers=headers(), json={**BODY, "conversation_id": cid})
    assert "event: error" in response.text and "event: part" not in response.text
    assert (
        calls
        == {
            "generation": [],
            "verification": ["generation"],
            "retry": ["generation", "verification"],
        }[stage]
    )


def test_fallback_prefers_authorized_cited_passage(client, enable_mock_llm, monkeypatch):
    async def stream(schema, instruction, payload, send):
        return schema(answerable=True, answer="草稿", cited_indices=[2])

    async def unavailable(*args, **kwargs):
        return "unavailable"

    monkeypatch.setattr(answer, "stream_structured", stream)
    monkeypatch.setattr(answer, "verify", unavailable)
    r = client.post(PATH, headers=headers(), json={"question": "CWB-2026-0033 表1 有哪些环节？"})
    part = _parse_sse(r.text)[1][0]
    assert part["status"] == "evidence_only"
    assert part["citations"][0]["location"]["row_no"] == 2
