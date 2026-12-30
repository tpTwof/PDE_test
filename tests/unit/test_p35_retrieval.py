import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from backend.core.config import settings
from backend.infrastructure import verifier
from backend.knowledge_base.retrieval.cache import TokenCache
from backend.knowledge_base.retrieval.rerank import Reranker
from backend.knowledge_base.retrieval.search import tokens
from backend.knowledge_base.schema import RetrievalHit, RetrievalMetrics


def test_token_cache_scope_and_limits(monkeypatch):
    cache = TokenCache()
    row = SimpleNamespace(version_id="v1", evidence_id="1")
    monkeypatch.setattr(settings, "bm25_cache_entries", 2)

    def get(text, revision=1):
        return cache.get(row, revision, text, cache.epoch, tokens)

    assert not get("标题 正文")[1]
    assert get("标题 正文") == (tuple(tokens("标题 正文")), True)
    assert not get("正文")[1]
    assert not get("正文", 2)[1]
    assert len(cache.entries) == 2 and cache.evictions == 1
    assert not get("标题 正文")[1]
    cache.invalidate("v1")
    assert cache.size == 0 and not cache.entries
    monkeypatch.setattr(settings, "bm25_cache_bytes", 1)
    assert not get("正文")[1] and not cache.entries


def test_invalidation_during_fill():
    cache = TokenCache()
    row = SimpleNamespace(version_id="v1", evidence_id="1")
    entered = threading.Event()
    release = threading.Event()

    def delayed(text):
        entered.set()
        assert release.wait(2)
        return tokens(text)

    with ThreadPoolExecutor() as pool:
        future = pool.submit(cache.get, row, 1, "旧版本", cache.epoch, delayed)
        assert entered.wait(1)
        cache.invalidate("v1")
        release.set()
        assert not future.result()[1] and not cache.entries


def test_rerank_fallback_and_real_capacity(monkeypatch):
    hits = [RetrievalHit(evidence_id=str(i), version_id="v", fused_rank=i + 1) for i in range(3)]
    rows = {h.evidence_id: SimpleNamespace(original=h.evidence_id) for h in hits}
    ranker = Reranker()

    def run():
        metrics = RetrievalMetrics()
        flags = []
        ordered = ranker.rank("query", hits, rows, metrics, flags)
        return [h.fused_rank for h in ordered], flags

    assert run() == ([1, 2, 3], [])
    monkeypatch.setattr(settings, "reranker_enabled", True)
    gate = threading.Event()
    try:
        ranker.model = SimpleNamespace(rerank=lambda *a, **kw: [0, 1, 1])
        assert run() == ([2, 3, 1], [])
        ranker.model.rerank = lambda *a, **kw: [0, 1, float("nan")]
        assert run() == ([1, 2, 3], ["reranker_failed"])
        monkeypatch.setattr(settings, "reranker_timeout", 0.02)
        ranker.model.rerank = lambda *a, **kw: gate.wait(2) and [1, 2, 3]
        assert run() == ([1, 2, 3], ["reranker_timeout"])
        assert run() == ([1, 2, 3], ["reranker_unavailable"])
    finally:
        gate.set()
        ranker.close()


@pytest.mark.parametrize(
    ("review", "expected"),
    [
        (
            '{"complete":true,"findings":[{"claim":"期限","verdict":"supported","evidence":[1]}]}',
            "supported",
        ),
        (
            '{"complete":true,"findings":[{"claim":"期限","verdict":"supported","evidence":[2]}]}',
            "invalid",
        ),
        (
            '{"complete":true,"findings":[{"claim":"期限","verdict":"contradicted","evidence":[]}]}',
            "contradicted",
        ),
        ("{}", "invalid"),
    ],
)
def test_local_review(monkeypatch, review, expected):
    async def post(self, url, **kwargs):
        assert url.startswith("http://127.0.0.1:")
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"finish_reason": "stop", "message": {"content": review}}]},
        )

    monkeypatch.setattr(settings, "verifier_model", "local")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert asyncio.run(verifier.verify("期限", "七天", ["七天"])) == expected


def test_external_verification(monkeypatch):
    calls = []

    async def create(**kwargs):
        calls.append(kwargs)
        if len(calls) > 1:
            raise TimeoutError
        review = {
            "complete": True,
            "findings": [{"claim": "期限七天", "verdict": "supported", "evidence": [1]}],
        }
        choice = {"finish_reason": "stop", "message": {"content": json.dumps(review)}}
        return SimpleNamespace(choices=[SimpleNamespace(model_dump=lambda: choice)])

    client = SimpleNamespace(async_client=SimpleNamespace(create=create))
    monkeypatch.setattr(verifier, "_get_client", lambda **kwargs: client)
    monkeypatch.setattr(settings, "verifier_provider", "deepseek")
    monkeypatch.setattr(settings, "verifier_model", "")
    monkeypatch.setattr(settings, "deepseek_api_key", SecretStr("fake"))
    args = ("a@example.com 期限", "七天 13512345678", ["七天 b@example.com"])
    monkeypatch.setattr(settings, "allow_external_query", False)
    assert asyncio.run(verifier.verify(*args, external_authorized=True)) == "unavailable"
    monkeypatch.setattr(settings, "allow_external_query", True)
    assert asyncio.run(verifier.verify(*args)) == "unavailable"
    assert asyncio.run(verifier.verify(*args, external_authorized=True)) == "unavailable"
    assert not calls
    args = (args[0], "七天", ["七天 b@example.com 13512345678"])
    assert asyncio.run(verifier.verify(*args, external_authorized=True)) == "supported"
    assert calls[0]["model"] == settings.deepseek_model
    content = calls[0]["messages"][1]["content"]
    assert "example.com" not in content and "13512345678" not in content
    assert list(json.loads(content)["evidence"]) == ["1"]
    assert asyncio.run(verifier.verify(*args, external_authorized=True)) == "unavailable"


def test_fact_quality_denominators(monkeypatch):
    from tests.evaluation import verification

    outcomes = iter(["contradicted", "supported", "unavailable"])

    async def verify(*args, external_authorized, scoped=False):
        assert not external_authorized
        return next(outcomes)

    monkeypatch.setattr(verification, "verify", verify)
    cases = [
        verification.Case(question="期限", answer="七天", evidence=["七天"], expected=label)
        for label in ("supported", "insufficient", "contradicted")
    ]
    report = asyncio.run(verification.evaluate(cases))
    assert report["false_accept_rate"] == report["false_reject_rate"] == 1
    assert report["unavailable_rate"] == 1 / 3
