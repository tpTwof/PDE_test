import logging
from functools import partial
from pathlib import Path
from queue import SimpleQueue
from threading import Event, Lock, Thread
from time import monotonic

from backend.auth import service as auth_service
from backend.auth.schema import RequestContext
from backend.core.config import settings
from backend.core.database import database
from backend.core.exceptions import Failure
from backend.infrastructure import vector_store
from backend.infrastructure.embedding import get_embedding_provider

from .. import repository
from ..model import KnowledgeBaseRow
from ..policy import can_manage_kb
from ..schema import IndexJob
from .embed import build_version_chunks
from .parsers import DOCX, parse_document
from .uploads import cleanup_upload

_logger = logging.getLogger(__name__)


def _check_actor_permission(
    actor_user_id: str, kb_id: str, request_id: str
) -> RequestContext | None:
    user = auth_service.load_user(actor_user_id)
    if user is None:
        return None
    ctx = RequestContext(
        request_id=request_id,
        user=user,
        sid="job",
        can_send_query_externally=settings.allow_external_query,
    )
    with database() as db:
        kb = db.get(KnowledgeBaseRow, kb_id)
        if not kb or not can_manage_kb(ctx, kb):
            return None
    return ctx


def run_index_job(job_id: str) -> IndexJob:
    try:
        return _run_index_job(job_id)
    except Exception as exc:
        _logger.warning("Index job failed job_id=%s error=%s", job_id, type(exc).__name__)
        job = repository.load_job_raw(job_id)
        if not job:
            raise
        failed = repository.fail_job(
            job_id,
            "unavailable",
            "索引任务异常中断",
            is_retryable=True,
            mark_version_failed=job.kind == "ingest",
        )
        if job.kind == "ingest":
            cleanup_upload(job_id, job.file_path)
        if not failed:
            raise
        return failed


def _run_index_job(job_id: str) -> IndexJob:
    job = repository.mark_job_running(job_id)
    if job is None:
        existing = repository.load_job_raw(job_id)
        if not existing:
            raise Failure(404)
        return repository._to_job(existing)

    ctx = _check_actor_permission(job.actor_user_id, job.kb_id, job.request_id)
    if ctx is None:
        cleanup_upload(job_id, job.file_path)
        failed = repository.fail_job(
            job_id,
            "forbidden",
            "任务发起者已失去该知识库管理权限",
            mark_version_failed=(job.kind == "ingest"),
        )
        assert failed is not None
        return failed

    if job.kind == "ingest":
        return _run_ingest(job.job_id, job.file_path)
    if job.kind == "publish":
        return _run_publish(job.job_id, job.version_id, ctx)

    failed = repository.fail_job(job_id, "unavailable", "未知任务类型", is_retryable=False)
    assert failed is not None
    return failed


def _run_publish(job_id: str, version_id: str, ctx: RequestContext) -> IndexJob:
    loaded = repository.load_version_for_embedding(version_id)
    if loaded is None:
        failed = repository.fail_job(job_id, "not_found", "待发布版本不存在")
        assert failed is not None
        return failed
    doc, policy, rows = loaded
    install_vectors = None
    provider = get_embedding_provider()
    if provider is not None:
        can_embed = (not provider.is_external) or (
            policy.can_embed_externally and ctx.can_send_query_externally
        )
        if can_embed and rows:
            try:
                chunks = build_version_chunks(doc, rows)
                if chunks:
                    texts = [text for _cid, text, _sources in chunks]
                    if not repository.can_build_vectors(job_id, version_id, doc.revision):
                        failed = repository.fail_job(
                            job_id, "conflict", "候选版本在发布期间已发生变更，发布已中止"
                        )
                        assert failed is not None
                        return failed
                    vectors = provider.embed_documents(texts)
                    items = [
                        (cid, vec, sources)
                        for (cid, _text, sources), vec in zip(chunks, vectors, strict=True)
                    ]
                    install_vectors = partial(
                        vector_store.upsert_version, version_id, provider.model_name, items
                    )
            except Exception as exc:  # noqa: BLE001 - keep draft/old version intact on index error
                failed = repository.fail_job(
                    job_id,
                    "unavailable",
                    f"构建候选向量索引失败：{type(exc).__name__}",
                    is_retryable=True,
                )
                assert failed is not None
                return failed

    from ..retrieval.cache import token_cache

    result, retired_old_id = repository.activate_version(job_id, install_vectors)
    if result.state == "succeeded":
        token_cache.invalidate(version_id, retired_old_id)
    if retired_old_id:
        vector_store.delete_version(retired_old_id)
    return result


def _run_ingest(job_id: str, file_path: str | None) -> IndexJob:
    try:
        if not file_path or not Path(file_path).is_file():
            failed = repository.fail_job(
                job_id,
                "invalid_request",
                "上传文件不存在或已失效",
                mark_version_failed=True,
            )
            assert failed is not None
            return failed
        with Path(file_path).open("rb") as handle:
            fragments = list(parse_document(handle, DOCX))
        if not fragments:
            failed = repository.fail_job(
                job_id,
                "invalid_request",
                "文档未解析出任何有效切片内容",
                mark_version_failed=True,
            )
            assert failed is not None
            return failed
        return repository.complete_ingest_job(job_id, fragments)
    except Failure as exc:
        failed = repository.fail_job(
            job_id,
            exc.code,
            exc.message,
            is_retryable=exc.retryable,
            mark_version_failed=True,
        )
        assert failed is not None
        return failed
    except Exception as exc:  # noqa: BLE001 - capture parser errors into failed job state
        failed = repository.fail_job(
            job_id,
            "invalid_request",
            f"文档解析失败：{type(exc).__name__}",
            mark_version_failed=True,
        )
        assert failed is not None
        return failed
    finally:
        cleanup_upload(job_id, file_path)


class _Workers:
    """Daemon workers can be abandoned even if a provider never returns."""

    def __init__(self):
        self.queue: SimpleQueue[str | None] = SimpleQueue()
        self.abandoned = Event()
        self.threads = [Thread(target=self.work, daemon=True, name=f"kb-job-{i}") for i in range(2)]
        for thread in self.threads:
            thread.start()

    def work(self):
        repository.abandoned_jobs.set(self.abandoned)
        while (job_id := self.queue.get()) is not None:
            if self.abandoned.is_set():
                return
            try:
                run_index_job(job_id)
            except Exception as exc:  # noqa: BLE001 - a worker must survive a failed transaction
                _logger.warning("Index job stopped job_id=%s error=%s", job_id, type(exc).__name__)
            finally:
                with _lock:
                    if _active.get(job_id) is self:
                        del _active[job_id]

    def drain(self, timeout: float) -> bool:
        deadline = monotonic() + timeout
        for _thread in self.threads:
            self.queue.put(None)
        for thread in self.threads:
            thread.join(max(0, deadline - monotonic()))
        if any(t.is_alive() for t in self.threads):
            self.abandoned.set()
            # Do not wait on database locks here. Nonterminal rows are durable and
            # recovered by SQLite startup or the PG expired-lease sweep.
            _logger.warning("Index job drain timed out; unfinished jobs pending recovery")
            return False
        return True


_lock = Lock()
_workers: _Workers | None = None
_active: dict[str, _Workers] = {}
_lifespans = 0


def active_job_ids() -> list[str]:
    """Include queued and draining work, never abandoned or failed workers."""
    with _lock:
        return list(_active)


def start_index_jobs() -> None:
    global _lifespans
    with _lock:
        _lifespans += 1


def stop_index_jobs() -> None:
    global _lifespans
    with _lock:
        _lifespans = max(0, _lifespans - 1)


def require_accepting_jobs() -> None:
    with _lock:
        if not _lifespans:
            raise Failure(503, "索引任务正在停止，请稍后重试")


def enqueue_job(job_id: str) -> None:
    global _workers
    with _lock:
        if _lifespans:
            if _workers is None:
                _workers = _Workers()
            if job_id not in _active:
                _active[job_id] = _workers
                try:
                    _workers.queue.put(job_id)
                except BaseException:
                    del _active[job_id]
                    raise
            return
    # Shutdown raced with the creation transaction.
    job = repository.load_job_raw(job_id)
    if job:
        repository.fail_job(
            job_id,
            "unavailable",
            "索引服务已停止，请重试",
            is_retryable=True,
            mark_version_failed=job.kind == "ingest",
        )
        cleanup_upload(job_id, job.file_path)
    raise Failure(503)


def drain_index_jobs() -> None:
    global _workers
    with _lock:
        if _lifespans:
            return
        workers, _workers = _workers, None
    if workers:
        try:
            workers.drain(settings.job_shutdown_timeout)
        finally:
            with _lock:
                for job_id in [key for key, owner in _active.items() if owner is workers]:
                    del _active[job_id]
