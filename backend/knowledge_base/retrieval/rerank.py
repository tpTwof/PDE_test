"""One local model per process, with no queue of abandoned inference calls."""

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock
from time import monotonic

from backend.core.config import settings

logger = logging.getLogger(__name__)


class Reranker:
    def __init__(self):
        self.model = None
        self.pool = None
        self.lock = Lock()
        self.loaded = Event()
        self.slots = BoundedSemaphore(settings.reranker_max_concurrency)
        self.retry_after = 0

    def _load(self):
        try:
            path = settings.reranker_model_path
            if not path or not Path(path).is_dir():
                raise FileNotFoundError
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            model = TextCrossEncoder(
                model_name=settings.reranker_model,
                specific_model_path=path,
                local_files_only=True,
                threads=settings.reranker_threads,
            )
            list(model.rerank("warmup", ["warmup"]))
            self.model = model
        except Exception as exc:  # noqa: BLE001 - optional ONNX provider
            logger.warning("reranker unavailable: %s", type(exc).__name__)
        finally:
            self.retry_after = monotonic() + 60
            self.loaded.set()

    def start(self):
        if not settings.reranker_enabled:
            return
        with self.lock:
            if self.pool is None:
                self.pool = ThreadPoolExecutor(max_workers=settings.reranker_max_concurrency)
            if self.model is None and monotonic() >= self.retry_after:
                self.loaded.clear()
                self.retry_after = math.inf
                self.pool.submit(self._load)

    def close(self):
        with self.lock:
            if self.pool:
                self.pool.shutdown(cancel_futures=True)
            self.pool = self.model = None
            self.retry_after = 0

    def _scores(self, query, texts):
        return list(self.model.rerank(query, texts, batch_size=settings.reranker_batch_size))

    def rank(self, query, hits, rows, metrics, degraded):
        if not settings.reranker_enabled:
            metrics.rerank_status = "disabled"
            return hits
        self.start()
        start = monotonic()
        candidates = hits[: settings.reranker_top_n]
        metrics.rerank_candidate_count = len(candidates)
        try:
            if self.model is None or not self.slots.acquire(blocking=False):
                metrics.rerank_status = "unavailable"
            else:
                try:
                    job = self.pool.submit(
                        self._scores, query, [rows[h.evidence_id].original for h in candidates]
                    )
                except Exception:
                    self.slots.release()
                    raise
                job.add_done_callback(lambda _: self.slots.release())
                scores = job.result(timeout=settings.reranker_timeout)
                if len(scores) != len(candidates) or not all(map(math.isfinite, scores)):
                    raise ValueError("Invalid reranker scores")
                ordered = sorted(zip(scores, candidates, strict=True), key=lambda pair: -pair[0])
                for i, (_, hit) in enumerate(ordered, 1):
                    hit.rerank_rank = i
                metrics.rerank_status = "ok"
                return [h for _, h in ordered] + hits[len(candidates) :]
        except TimeoutError:
            metrics.rerank_status = "timeout"
        except Exception as exc:  # noqa: BLE001 - optional ONNX provider
            logger.warning("rerank failed: %s", type(exc).__name__)
            metrics.rerank_status = "failed"
        finally:
            metrics.rerank_elapsed_ms = int((monotonic() - start) * 1000)
        degraded.append("reranker_" + metrics.rerank_status)
        return hits


reranker = Reranker()
