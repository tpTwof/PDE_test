from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.core import database as storage
from backend.core.config import settings
from backend.core.exceptions import Failure
from backend.infrastructure import vector_store
from backend.knowledge_base import repository
from backend.knowledge_base.ingestion import jobs
from backend.knowledge_base.ingestion.embed import index_versions
from backend.knowledge_base.model import Version


def test_offline_embedding_never_calls_external_provider():
    provider = Mock(is_external=True)
    with pytest.raises(ValueError):
        index_versions(provider, force=True)
    provider.embed_documents.assert_not_called()


def test_index_cache_lru_and_generation(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(vector_store, "_MAX_MATRIX_BYTES", 8)
    vector_store.clear_cache()
    for vid in ["a", "b"]:
        vector_store.upsert_version(vid, "model", [(vid, [1, 0])])
        assert vector_store.search([1, 0], [vid], "model")[0][2] == 1
    assert len(vector_store._version_cache) == 1
    stale = vector_store._version_cache.copy()
    vector_store.upsert_version("b", "model", [("b", [0, 1])])
    vector_store._version_cache.update(stale)
    assert vector_store.search([1, 0], ["b"], "model")[0][2] == 0
    vector_store.clear_cache()


def test_interrupted_ingest_can_retry_with_identical_content(monkeypatch, tmp_path):
    engine = storage.build_engine("sqlite://")
    monkeypatch.setattr(storage, "engine", engine)
    monkeypatch.setattr(repository, "_require_managed_kb", lambda *_: None)
    ctx = SimpleNamespace(user=SimpleNamespace(user_id="user"), request_id="req")

    def submit(key, checksum="sum"):
        return repository.create_ingest_version_and_job(
            ctx,
            "kb",
            document_no="doc",
            version="v1",
            title="title",
            applicability="",
            checksum=checksum,
            file_path=str(tmp_path / "input"),
            idempotency_key=key,
        )

    try:
        storage.ensure_schema(engine)
        first, _ = submit("first")
        assert repository.recover_interrupted_jobs() == 1
        assert submit("first")[1] is False
        with pytest.raises(Failure):
            submit("second", "changed")
        retry, created = submit("second")
        assert created and retry.version_id == first.version_id
        assert retry.job_id != first.job_id

        def fail(*_):
            raise RuntimeError("interrupted")

        monkeypatch.setattr(jobs, "_check_actor_permission", fail)
        result = jobs.run_index_job(retry.job_id)
        assert result.state == "failed" and result.error.is_retryable
        with storage.database() as db:
            assert db.get(Version, retry.version_id).state == "failed"
    finally:
        engine.dispose()
