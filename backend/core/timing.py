"""Internal turn timelines. Only record server-controlled metadata, never input or SDK errors."""

import hashlib
import json
import logging
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from itertools import count
from time import perf_counter

from backend.core.config import settings

logger = logging.getLogger(__name__)
_current: ContextVar[dict | None] = ContextVar("turn_timing", default=None)
_branch: ContextVar[tuple] = ContextVar("turn_branch", default=(None, None))
_requests = count()


def _config_version():
    # Allowlist only non-secret options. Exclude credentials, paths and endpoints.
    keys = (
        "deepseek_model",
        "router_llm_enabled",
        "query_plan_mode",
        "router_llm_model",
        "router_llm_is_external",
        "compact_answer_prompt",
        "compact_verifier_prompt",
        "deduplicate_evidence",
        "verifier_provider",
        "verifier_model",
        "verifier_concurrency",
        "embedding_provider",
        "embedding_model",
        "bm25_cache_bytes",
        "bm25_cache_entries",
        "reranker_enabled",
        "reranker_model",
        "reranker_top_n",
        "reranker_threads",
        "reranker_batch_size",
        "parallel_retrieval",
        "retrieval_concurrency",
        "generation_concurrency",
        "generation_per_turn",
    )
    values = {k: getattr(settings, k) for k in keys}
    for prefix in ("planner_llm", "generation_llm", "summary_llm", "router_llm", "verifier"):
        for suffix in ("provider", "model", "is_external", "timeout"):
            key = f"{prefix}_{suffix}"
            values[key] = getattr(settings, key)
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:16]


def _log(kind, record):
    line = json.dumps(record, separators=(",", ":"))
    target = logger if logger.isEnabledFor(logging.INFO) else logging.getLogger("uvicorn.error")
    target.info("%s %s", kind, line)


@contextmanager
def timeline(request_id):
    cold = next(_requests) == 0
    if not settings.turn_timing_enabled:
        yield
        return
    start = perf_counter()
    record = {
        "request_id": request_id,
        "turn_id": None,
        "replay": False,
        "cold": cold,
        "status": "interrupted",
        "config_version": _config_version(),
        "spans": [],
    }
    token = _current.set({"record": record, "start": start, "seen": set()})
    try:
        yield
    except BaseException as exc:
        record["error"] = type(exc).__name__
        raise
    finally:
        _current.reset(token)
        record["elapsed_ms"] = round((perf_counter() - start) * 1000, 3)
        _log("turn_timing", record)


def update(**fields):
    if ctx := _current.get():
        ctx["record"].update(fields)


def branch(part_no, attempt=None):
    """Called only inside a dedicated child task per subquestion."""
    if _current.get():
        _branch.set((part_no, attempt))


def mark(name, *, start=None, once=False, **fields):
    ctx = _current.get()
    if not ctx:
        return
    end = perf_counter()
    part, attempt = _branch.get()
    if part is not None:
        fields.setdefault("part_no", part)
    if attempt is not None:
        fields.setdefault("attempt", attempt)
    if once:
        key = (name, fields.get("part_no"), fields.get("attempt"))
        if key in ctx["seen"]:
            return
        ctx["seen"].add(key)
    fields.update(
        name=name,
        start_ms=round(((start if start is not None else end) - ctx["start"]) * 1000, 3),
        end_ms=round((end - ctx["start"]) * 1000, 3),
    )
    ctx["record"]["spans"].append(fields)


@contextmanager
def span(name, **fields):
    if not _current.get():
        yield
        return
    start = perf_counter()
    try:
        yield
    except BaseException as exc:
        fields["error"] = type(exc).__name__
        raise
    finally:
        mark(name, start=start, **fields)


@asynccontextmanager
async def slot(limiter, name):
    start = perf_counter()
    acquired = False
    try:
        async with limiter:
            acquired = True
            mark(name, start=start)
            yield
    finally:
        if not acquired:
            mark(name, start=start, interrupted=True)


@contextmanager
def summary(request_id, turn_id):
    token = _current.set(None)
    start = perf_counter()
    record = {"request_id": request_id, "turn_id": turn_id}
    try:
        yield
    except BaseException as exc:
        record["error"] = type(exc).__name__
        raise
    finally:
        _current.reset(token)
        if settings.turn_timing_enabled:
            record["elapsed_ms"] = round((perf_counter() - start) * 1000, 3)
            _log("summary_timing", record)


def timed_worker(fn):
    """Only propagate timing state to a fresh worker, never an ambient DB transaction."""
    ctx, branch_id, start = _current.get(), _branch.get(), perf_counter()

    def work():
        a = _current.set(ctx)
        b = _branch.set(branch_id)
        try:
            mark("keyword_worker_wait", start=start)
            return fn()
        finally:
            _branch.reset(b)
            _current.reset(a)

    return work
