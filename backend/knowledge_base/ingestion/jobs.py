import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock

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

_logger = logging.getLogger(__name__)
_executor_lock = Lock()
_executor: ThreadPoolExecutor | None = None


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


def _cleanup_file(path_str: str | None) -> None:
    if not path_str:
        return
    try:
        Path(path_str).unlink(missing_ok=True)
    except OSError:
        pass


def run_index_job(job_id: str) -> IndexJob:
    try:
        return _run_index_job(job_id)
    except Exception:
        _logger.exception("Index job failed job_id=%s", job_id)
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
            _cleanup_file(job.file_path)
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
        _cleanup_file(job.file_path)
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
                    vectors = provider.embed_documents(texts)
                    items = [
                        (cid, vec, sources)
                        for (cid, _text, sources), vec in zip(chunks, vectors, strict=True)
                    ]
                    vector_store.upsert_version(version_id, provider.model_name, items)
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

    result, retired_old_id = repository.activate_version(job_id)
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
        _cleanup_file(file_path)


def enqueue_job(job_id: str) -> None:
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="kb-job")
        future = _executor.submit(run_index_job, job_id)

    def report_failure(done):
        try:
            done.result()
        except Exception:
            _logger.exception("Failed to persist terminal state job_id=%s", job_id)

    future.add_done_callback(report_failure)


def drain_index_jobs() -> None:
    """Finish queued work before releasing the business database owner lock."""
    global _executor
    with _executor_lock:
        if _executor is not None:
            _executor.shutdown(wait=True)
            _executor = None
