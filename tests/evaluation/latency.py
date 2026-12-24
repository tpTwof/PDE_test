"""Measure ASGI time to first delta. No network or browser overhead."""

import asyncio
import os
import statistics
import time

from httpx import ASGITransport, AsyncClient

from backend import main
from tests.evaluation.evaluate import cases


async def measure(n):
    samples = []

    async def timed(scope, receive, send):
        start = time.perf_counter()
        first = True

        async def watch(message):
            nonlocal first
            if first and b"event: delta" in message.get("body", b""):
                samples.append(1000 * (time.perf_counter() - start))
                first = False
            await send(message)

        await main.app(scope, receive, watch)

    async def worker():
        async with AsyncClient(
            transport=ASGITransport(app=timed), base_url="http://127.0.0.1"
        ) as c:
            r = await c.post(
                "/api/v1/auth/login",
                json={
                    "username": "demo_test",
                    "password": os.getenv("KB_PASSWORD_TEST", "Yuxing2026!"),
                },
            )
            r.raise_for_status()
            for _, q, *_ in cases[:6] + cases[20:30]:
                res = await c.post("/api/v1/chat/stream", json={"question": q})
                assert "event: done" in res.text

    await asyncio.gather(*(worker() for _ in range(n)))
    assert len(samples) == 16 * n
    print(
        n,
        len(samples),
        round(statistics.median(samples), 1),
        round(statistics.quantiles(samples, n=100, method="inclusive")[94], 1),
        sum(x > 2000 for x in samples),
    )


async def run():
    async with main.startup(main.app):
        for n in (1, 5):
            await measure(n)


if __name__ == "__main__":
    asyncio.run(run())
