from threading import BoundedSemaphore, Event, get_ident
from types import SimpleNamespace

import pytest

from backend.core.config import settings
from backend.core.database import _current
from backend.knowledge_base import service
from backend.knowledge_base.retrieval.cache import TokenCache


def test_parallel_worker_is_bounded_and_isolated(monkeypatch):
    monkeypatch.setattr(settings, "parallel_retrieval", True)
    limit = BoundedSemaphore(1)
    monkeypatch.setattr(service, "_keyword_slots", limit)
    main = get_ident()
    ready = Event()
    release = Event()

    def keyword():
        assert get_ident() != main
        assert _current.get() is None
        ready.set()
        assert release.wait(2)
        return 1

    def vector():
        assert get_ident() == main
        assert ready.wait(2)
        assert service._hybrid_channels(get_ident, get_ident) == (main, main)
        release.set()
        return 2

    ctx = _current.set(object())
    try:
        assert service._hybrid_channels(keyword, vector) == (1, 2)
    finally:
        _current.reset(ctx)

    def fail():
        raise ValueError

    with pytest.raises(ValueError):
        service._hybrid_channels(fail, get_ident)
    assert limit.acquire(blocking=False)


def test_disable_cache_bypasses_populated_entries(monkeypatch):
    cache = TokenCache()
    args = (SimpleNamespace(version_id="v", evidence_id="1"), 1, "text", 0, tuple)
    assert not cache.get(*args)[1]
    assert cache.get(*args)[1]
    monkeypatch.setattr(settings, "bm25_cache_entries", 0)
    assert not cache.get(*args)[1]


def test_vector_raw_rank_separate_from_selected(monkeypatch):
    from tests.evaluation.runner import build_cases, compare_retrieval_channels

    case = next(c for c in build_cases() if c.expected[0].evidence_ids)

    def retrieve(context, q, *, channel):
        return SimpleNamespace(
            mode="hybrid" if channel == "vector" else "exact",
            degraded=[],
            refs=[],
            metrics=SimpleNamespace(rerank_status="skipped"),
            hits=[
                SimpleNamespace(
                    evidence_id=case.expected[0].evidence_ids[0],
                    vector_rank=5,
                    rerank_rank=None,
                    fused_rank=None,
                    selected_rank=None,
                )
            ],
        )

    monkeypatch.setattr(service, "retrieve_evidence", retrieve)
    report = compare_retrieval_channels([case])
    assert report["vector"]["raw_vector_hit_at_6"] == 1
    assert report["vector"]["raw_vector_hit_at_3"] == report["vector"]["hit_at_6"] == 0
    assert report["rrf"]["raw_vector_n"] == 0 and report["rrf"]["exact_bypass"] == 1
