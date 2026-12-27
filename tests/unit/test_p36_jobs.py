"""Deterministic worker shutdown and lease fencing. PG integration is tested separately."""

from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.core import database as storage
from backend.core.exceptions import Failure
from backend.core.schema import new_id
from backend.knowledge_base import repository
from backend.knowledge_base.ingestion import jobs
from backend.knowledge_base.model import IndexJobRow, Version


def test_recovery_unlinks_only_owned_upload_after_commit(monkeypatch, tmp_path):
    engine = storage.build_engine("sqlite://")
    monkeypatch.setattr(storage, "engine", engine)
    monkeypatch.setattr(jobs.settings, "data_dir", tmp_path)
    monkeypatch.setattr(repository, "_require_managed_kb", lambda *_: None)
    context = SimpleNamespace(user=SimpleNamespace(user_id="user"), request_id="req")
    directory = tmp_path / "uploads"
    directory.mkdir()

    def submit(job_id, path):
        repository.create_ingest_version_and_job(
            context,
            "kb",
            job_id=job_id,
            document_no=job_id,
            version="v",
            title="title",
            applicability="",
            checksum="same",
            file_path=str(path),
            idempotency_key=job_id,
        )

    try:
        storage.ensure_schema(engine)
        owned, foreign, retry = new_id(), new_id(), new_id()
        staged = directory / f"{owned}.docx"
        outside = tmp_path / f"{foreign}.docx"
        other = directory / f"{retry}.docx"
        for path in (staged, outside, other):
            path.write_bytes(b"same")
        submit(owned, staged)
        submit(foreign, outside)
        submit(new_id(), other)
        with pytest.raises(RuntimeError, match="rollback"), storage.database(write=True):
            assert repository.recover_interrupted_jobs() == 3
            assert staged.exists()
            raise RuntimeError("rollback")
        assert staged.exists()
        assert repository.recover_interrupted_jobs() == 3
        assert not staged.exists()
        assert outside.exists() and other.exists()
    finally:
        engine.dispose()


def test_stopping_blocks_admission_and_fences_late_worker(monkeypatch):
    entered, release, denied = Event(), Event(), Event()

    def blocked(job_id):
        entered.set()
        release.wait(3)
        try:
            repository._require_job_owner(None, None)
        except Failure:
            denied.set()

    monkeypatch.setattr(jobs, "run_index_job", blocked)
    monkeypatch.setattr(jobs, "_lifespans", 0)
    monkeypatch.setattr(jobs, "_workers", None)
    monkeypatch.setattr(jobs, "_active", {})
    monkeypatch.setattr(jobs.settings, "job_shutdown_timeout", 0.02)
    jobs.start_index_jobs()
    jobs.enqueue_job("busy")
    workers = jobs._workers
    try:
        assert entered.wait(1)
        jobs.stop_index_jobs()
        assert jobs.active_job_ids() == ["busy"]
        with pytest.raises(Failure) as failure:
            jobs.require_accepting_jobs()
        assert failure.value.status == 503
        start = monotonic()
        jobs.drain_index_jobs()
        assert monotonic() - start < 1
        assert workers.abandoned.is_set() and all(t.daemon for t in workers.threads)
        assert not jobs.active_job_ids()
        jobs.start_index_jobs()
        jobs.require_accepting_jobs()
    finally:
        release.set()
        for thread in workers.threads:
            thread.join(1)
    assert denied.is_set()


def test_heartbeat_tracks_queue_and_drops_worker_exceptions(monkeypatch):
    entered = {key: Event() for key in ("first", "second", "queued")}
    release, fail = Event(), Event()

    def run(job_id):
        entered[job_id].set()
        if job_id == "first":
            fail.wait(3)
            raise RuntimeError("database unavailable")
        release.wait(3)

    monkeypatch.setattr(jobs, "run_index_job", run)
    monkeypatch.setattr(jobs, "_lifespans", 0)
    monkeypatch.setattr(jobs, "_workers", None)
    monkeypatch.setattr(jobs, "_active", {})
    jobs.start_index_jobs()
    try:
        for key in entered:
            jobs.enqueue_job(key)
        assert entered["first"].wait(1) and entered["second"].wait(1)
        assert not entered["queued"].is_set()
        assert set(jobs.active_job_ids()) == set(entered)
        fail.set()
        assert entered["queued"].wait(1)
        assert set(jobs.active_job_ids()) == {"second", "queued"}
    finally:
        fail.set()
        release.set()
        jobs.stop_index_jobs()
        jobs.drain_index_jobs()
    assert not jobs.active_job_ids()


@pytest.mark.parametrize("lost_lease", [False, True])
def test_ingest_conflict_respects_job_ownership(monkeypatch, tmp_path, lost_lease):
    engine = storage.build_engine("sqlite://")
    monkeypatch.setattr(storage, "engine", engine)
    monkeypatch.setattr(repository, "is_sqlite", False)
    monkeypatch.setattr(repository, "_require_managed_kb", lambda *_: None)
    monkeypatch.setattr(jobs.settings, "data_dir", tmp_path)
    context = SimpleNamespace(user=SimpleNamespace(user_id="user"), request_id="req")
    monkeypatch.setattr(jobs, "_check_actor_permission", lambda *_: context)
    key = new_id()
    path = tmp_path / "uploads" / f"{key}.docx"
    path.parent.mkdir()
    path.write_bytes(b"doc")

    def parse(*_):
        with storage.database(write=True) as db:
            if lost_lease:
                db.get(IndexJobRow, key).lease_expires_at = 0
            else:
                db.get(Version, job.version_id).revision += 1
        return [object()]

    monkeypatch.setattr(jobs, "parse_document", parse)
    try:
        storage.ensure_schema(engine)
        job, _ = repository.create_ingest_version_and_job(
            context,
            "kb",
            job_id=key,
            document_no="d",
            version="v",
            title="title",
            applicability="",
            checksum="s",
            file_path=str(path),
            idempotency_key=key,
        )
        if lost_lease:
            with pytest.raises(Failure) as failure:
                jobs.run_index_job(key)
            assert failure.value.status == 409
            assert repository.load_job_raw(key).state == "running"
            assert path.exists()
            assert repository.recover_interrupted_jobs() == 1
        else:
            result = jobs.run_index_job(key)
            assert result.state == "failed"
            assert result.error == Failure(409).response(context.request_id)
            with storage.database() as db:
                assert db.get(Version, job.version_id).state == "processing"
        assert not path.exists()
    finally:
        engine.dispose()


def test_expired_job_cannot_finish_or_overwrite_retried_ingest(monkeypatch, tmp_path):
    engine = storage.build_engine("sqlite://")
    monkeypatch.setattr(storage, "engine", engine)
    monkeypatch.setattr(repository, "is_sqlite", False)
    monkeypatch.setattr(repository, "now_seconds", lambda db: 10)
    monkeypatch.setattr(repository, "lease_deadline", lambda db: 20)
    monkeypatch.setattr(repository, "_require_managed_kb", lambda *a: None)
    context = SimpleNamespace(user=SimpleNamespace(user_id="user"), request_id="req")

    def submit(key):
        return repository.create_ingest_version_and_job(
            context,
            "kb",
            document_no="d",
            version="v",
            title="title",
            applicability="",
            checksum="s",
            file_path=str(tmp_path / "file"),
            idempotency_key=key,
        )[0]

    try:
        storage.ensure_schema(engine)
        job = submit("one")
        repository.mark_job_running(job.job_id)
        with storage.database(write=True) as db:
            row = db.get(IndexJobRow, job.job_id)
            assert row.owner_instance_id == repository.OWNER_ID
            row.owner_instance_id = "other-owner"
        assert repository.recover_interrupted_jobs() == 0
        install = Mock()
        with pytest.raises(Failure):
            repository.activate_version(job.job_id, install)
        install.assert_not_called()
        with pytest.raises(Failure):
            repository.fail_job(job.job_id, "conflict", "stale")
        with storage.database(write=True) as db:
            row = db.get(IndexJobRow, job.job_id)
            row.owner_instance_id = repository.OWNER_ID
            row.lease_expires_at = 10
        with pytest.raises(Failure):
            repository.complete_ingest_job(job.job_id, [])
        assert repository.recover_interrupted_jobs() == 1
        new = submit("two")
        assert new.job_id != job.job_id
        assert repository.complete_ingest_job(job.job_id, []).state == "failed"
        repository.mark_job_running(new.job_id)
        ticks = iter([10, 20])
        monkeypatch.setattr(repository, "now_seconds", lambda db: next(ticks))
        with pytest.raises(Failure):
            repository.complete_ingest_job(new.job_id, [])
        with storage.database() as db:
            version = db.get(Version, new.version_id)
            assert version.state == "processing"
            assert db.get(IndexJobRow, new.job_id).state == "running"
        monkeypatch.setattr(repository, "now_seconds", lambda db: 10)
        repository.complete_ingest_job(new.job_id, [])
        revision = version.revision + 1
        publish, _ = repository.create_publish_job(context, new.version_id, revision, "publish")
        repository.mark_job_running(publish.job_id)
        assert repository.can_build_vectors(publish.job_id, new.version_id, revision)
        with storage.database(write=True) as db:
            db.get(Version, new.version_id).revision += 1
        assert not repository.can_build_vectors(publish.job_id, new.version_id, revision)
        assert repository.activate_version(publish.job_id, install)[0].state == "failed"
        install.assert_not_called()
    finally:
        engine.dispose()
