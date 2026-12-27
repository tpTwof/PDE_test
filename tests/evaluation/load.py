"""Isolated loopback mixed traffic. Simulated providers, real DB, graph and SSE."""

import argparse
import asyncio
import json
import math
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from tempfile import TemporaryDirectory
from time import perf_counter, time
from uuid import uuid4

import httpx
from sqlalchemy import event

QUESTION = "虚构活动报销的原始记录和凭证必须保存几年？"
CASES = ("l0", "l1", "single", "followup", "history", "quota")


def prime_quota(rounds):
    """Keep the limited account exhausted even on runs longer than a minute."""
    from backend.chat.ratelimit import admit
    from backend.core.config import settings
    from backend.core.database import database

    day = int(time() // 86400)
    settings.chat_daily_quota = rounds * 4 + 1
    with database(write=True) as db:
        for _ in range(settings.chat_daily_quota):
            admit(db, "hr")
    return day


def exercise(rounds, workers):
    from backend.auth.model import Account
    from backend.auth.repository import passwords
    from backend.chat.nodes import answer, intent, router
    from backend.core.database import database, engine
    from backend.core.schema import new_id
    from backend.infrastructure import vector_store
    from backend.knowledge_base import service
    from backend.knowledge_base.ingestion.embed import index_versions
    from backend.knowledge_base.model import Version
    from backend.knowledge_base.repository import import_version
    from backend.knowledge_base.retrieval.cache import token_cache
    from backend.knowledge_base.schema import DocumentFragment, DocumentVersion, EvidenceLocation
    from backend.main import app
    from tests.evaluation.network import serve
    from tests.mock_llm import mock_structured
    from tests.unit.test_hybrid_retrieval import FakeEmbeddingProvider

    async def stream(schema, instruction, payload, send):
        result = await mock_structured(schema, instruction, payload)
        await send(result.answer[:4])
        await asyncio.sleep(0.01)
        await send(result.answer[4:])
        return result

    async def verify(*args, **kwargs):
        await asyncio.sleep(0.01)
        return "supported"

    provider = FakeEmbeddingProvider()
    service.get_embedding_provider = lambda: provider
    intent.structured = answer.structured = router.structured_router = mock_structured
    answer.stream_structured = stream
    answer.verify = verify
    peaks = [0.0, 0, 0]
    sql = Counter()
    measuring = False
    lifespan = app.router.lifespan_context

    async def ticker():
        while True:
            start = perf_counter()
            await asyncio.sleep(0.01)
            if measuring:
                peaks[0] = max(peaks[0], (perf_counter() - start - 0.01) * 1000)
                peaks[1] = max(peaks[1], token_cache.snapshot()[1])
                with vector_store._cache_lock:
                    peaks[2] = max(
                        peaks[2], sum(m.nbytes for _, m in vector_store._version_cache.values())
                    )

    @asynccontextmanager
    async def monitored(app):
        async with lifespan(app):
            task = asyncio.create_task(ticker())
            try:
                yield
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app.router.lifespan_context = monitored

    @event.listens_for(engine, "before_cursor_execute")
    def count(*args):
        if measuring:
            sql["queries"] += 1

    def request(kind, cid=None):
        client = limited if kind == "quota" else normal
        start = perf_counter()
        first = None

        def finish(code):
            return kind, code, first, 1000 * (perf_counter() - start), cid

        try:
            if kind == "history":
                r = client.get(f"/api/v1/conversations/{cid}/turns?limit=10")
                if r.status_code == 200 and len(r.json()["items"]) != 10:
                    return finish("history_short")
                return finish(r.status_code)
            question = {
                "l0": "你好",
                "l1": "讲个笑话",
                "followup": "那凭证具体要留存多久？",
            }.get(kind, QUESTION)
            body = {"question": question}
            if cid:
                body["conversation_id"] = cid
            with client.stream(
                "POST",
                "/api/v1/turns",
                headers={"Idempotency-Key": new_id(), "X-Chat-Stream-Version": "2"},
                json=body,
            ) as r:
                if r.status_code != 200:
                    return finish(r.status_code)
                name = ""
                done = streamed = False
                for line in r.iter_lines():
                    if line.startswith("event: "):
                        name = line[7:]
                    elif line.startswith("data: "):
                        data = json.loads(line[6:])
                        if name == "start":
                            cid = data["conversation_id"]
                        if (
                            name in ("delta", "part")
                            and (data.get("delta") or data.get("text", "")).strip()
                            and first is None
                        ):
                            first = 1000 * (perf_counter() - start)
                        if name == "delta" and data["delta"].strip():
                            streamed = True
                        if (
                            name == "part"
                            and kind in ("single", "followup")
                            and (
                                not streamed
                                or not data["citations"]
                                or data["status"] != "answered"
                            )
                        ):
                            return finish("missing_stream_or_citations")
                        if name == "done":
                            done = True
                        if name == "error":
                            return finish(data.get("code", "sse_error"))
                return finish(200 if done and first else "incomplete")
        except httpx.TimeoutException:
            return finish("timeout")
        except httpx.HTTPError:
            return finish("transport")

    def warm(kind, cid=None):
        result = request(kind, cid)
        assert result[1] == 200, result
        return result[-1]

    try:
        with (
            serve() as url,
            httpx.Client(
                base_url=url, headers={"origin": url}, timeout=30, trust_env=False
            ) as normal,
            httpx.Client(
                base_url=url, headers={"origin": url}, timeout=30, trust_env=False
            ) as limited,
        ):
            doc = DocumentVersion(
                kb_id="finance",
                document_id=new_id(),
                version_id=new_id(),
                document_no="CWB-2026-0999",
                title="虚构活动报销工作指引",
                version="V1",
                factory="",
                topic="虚构活动报销",
                kind="工作指引",
            )
            import_version(
                doc,
                new_id(),
                ["employees"],
                [
                    DocumentFragment(
                        original="虚构活动报销相关原始记录和凭证必须保存七年。",
                        location=EvidenceLocation(label="第一条", paragraph=1),
                    )
                ],
            )
            pwd = uuid4().hex
            with database(write=True) as db:
                db.get(Version, doc.version_id).can_generate_externally = True
                for user in ("employee", "hr"):
                    db.get(Account, user).password_hash = passwords.hash(pwd)
            index_versions(provider)
            for user, client in (("employee", normal), ("hr", limited)):
                client.post(
                    "/api/v1/auth/login", json={"username": user, "password": pwd}
                ).raise_for_status()
            history = None
            for _ in range(16):
                history = warm("l0", history)
            cases = [
                (
                    kind,
                    history
                    if kind == "history"
                    else warm("single")
                    if kind == "followup"
                    else None,
                )
                for _ in range(rounds)
                for kind in CASES
            ]
            quota_day = prime_quota(rounds)
            measuring = True
            start = perf_counter()
            with ThreadPoolExecutor(workers) as pool:
                results = list(pool.map(lambda args: request(*args), cases))
            elapsed = perf_counter() - start
            measuring = False
            if int(time() // 86400) != quota_day:
                raise SystemExit("Daily quota reset at UTC midnight. Discard this run and repeat.")
    finally:
        engine.dispose()

    def percentile(values, p):
        values = sorted(values)
        return round(values[math.ceil(p * len(values)) - 1], 2) if values else None

    times = [x[2] for x in results if x[1] == 200 and x[2] is not None]
    errors = [x for x in results if x[1] != (429 if x[0] == "quota" else 200)]
    print(
        json.dumps(
            {
                "n": len(results),
                "workers": workers,
                "qps": round(len(results) / elapsed, 2),
                "ttft_ms": [percentile(times, p) for p in (0.5, 0.95)],
                "business_ttft_ms": [
                    percentile(
                        [x[2] for x in results if x[0] in ("single", "followup") and x[1] == 200], p
                    )
                    for p in (0.5, 0.95)
                ],
                "turn_p95_ms": percentile(
                    [x[3] for x in results if x[1] == 200 and x[0] != "history"], 0.95
                ),
                "sql_per_request": round(sql["queries"] / len(results), 2),
                "lag_ms": round(peaks[0], 2),
                "bm25_bytes": peaks[1],
                "matrix_bytes": peaks[2],
                "statuses": Counter(str(x[1]) for x in results),
                "errors": len(errors),
                "failures": Counter(str(x[:2]) for x in errors),
            }
        )
    )
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if "backend.core.config" in sys.modules or not (
        1 <= args.rounds <= 1000 and 1 <= args.workers <= 128
    ):
        parser.error("Use a fresh process, 1..1000 rounds and 1..128 workers")
    with TemporaryDirectory() as folder:
        os.environ.update(
            DATA_DIR=folder,
            DATABASE_URL=" ",
            CHECKPOINTER_URL=" ",
            ALLOW_EXTERNAL_QUERY="true",
            DEEPSEEK_API_KEY="",
            ROUTER_LLM_API_KEY="",
            DEMO_MODE="true",
            SSO_ENABLED="false",
            ADMIN_PASSWORD="",
            ALLOW_PASSWORD_LOGIN="true",
            COOKIE_SECURE="false",
            ROUTER_LLM_ENABLED="true",
            EMBEDDING_PROVIDER="disabled",
            RERANKER_ENABLED="false",
            CHAT_RATE_LIMIT_QPM="0",
            CHAT_DAILY_QUOTA="0",
        )
        exercise(args.rounds, args.workers)
