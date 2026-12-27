"""Compare authorized local retrieval paths on fixed inputs. Run only as a CLI."""

import json
import logging
import os
import sys
import tempfile
from time import perf_counter, process_time


def measure():
    if __name__ != "__main__":
        raise RuntimeError("Run as a standalone CLI")
    from backend.chat.nodes.intent import extract_constraints
    from backend.chat.schema import Subquery
    from backend.core import timing
    from backend.core.config import settings
    from backend.infrastructure.embedding import get_embedding_provider
    from backend.knowledge_base import repository, service
    from backend.knowledge_base.ingestion.__main__ import main as ingest
    from backend.knowledge_base.ingestion.embed import index_versions
    from backend.knowledge_base.retrieval.cache import token_cache
    from backend.knowledge_base.retrieval.rerank import reranker
    from backend.knowledge_base.retrieval.search import narrow_documents
    from backend.knowledge_base.schema import RetrievalMetrics
    from tests.evaluation.dataset import build_cases
    from tests.evaluation.runner import _user_context

    timing.logger.setLevel(logging.INFO)
    timing.logger.addHandler(logging.StreamHandler(sys.stdout))
    timing.logger.propagate = False
    print(json.dumps({"pid": os.getpid()}), flush=True)
    ingest()
    samples = []
    ids = set()
    for case in build_cases():
        exp = case.expected[0]
        if len(case.questions) != 1 or len(case.expected) != 1 or not exp.evidence_ids:
            continue
        ctx = _user_context(case.user_id)
        text = case.questions[0]
        q = Subquery(
            text=text, intent=exp.intent, kb_ids=exp.kb_ids, constraints=extract_constraints(text)
        )
        samples.append((case.id, ctx, q, set(exp.evidence_ids)))
        if not q.constraints.model_dump(exclude_none=True):
            ids.update(
                d.version_id
                for d in narrow_documents(repository.visible_documents(ctx), text)
                if d.kb_id in q.kb_ids
            )
            stage = q.model_copy(
                update={"constraints": q.constraints.model_copy(update={"stage": "申请"})}
            )
            samples.append((case.id + "-stage", ctx, stage, set()))
    index_versions(get_embedding_provider(), sorted(ids))
    settings.reranker_enabled = False
    cap = settings.bm25_cache_entries
    snapshots = []
    for cid, ctx, q, targets in samples:
        token_cache.invalidate()
        expected = {}
        for index, label in enumerate(
            ("off", "cold", "hot", "serial", "parallel", "parallel", "serial")
        ):
            settings.bm25_cache_entries = 0 if label == "off" else cap
            settings.parallel_retrieval = label == "parallel"
            channel = "keyword" if label in ("off", "cold", "hot") else "rrf"
            with timing.timeline(f"{cid}-{label}-{index}"):
                start = perf_counter()
                cpu = process_time()
                result = service.retrieve_evidence(ctx, q, channel=channel)
                ms = round((perf_counter() - start) * 1000, 2)
                cpu_ms = round((process_time() - cpu) * 1000, 2)
                timing.update(status="done")

            observed = (result.refs, result.hits)
            assert expected.setdefault(channel, observed) == observed
            print(
                json.dumps(
                    {
                        "id": cid,
                        "label": label,
                        "ms": ms,
                        "cpu_ms": cpu_ms,
                        "mode": result.mode,
                        "cached": result.metrics.bm25_cache_hits,
                        "refs": len(result.refs),
                        "degraded": result.degraded,
                        "vector": sum(bool(h.vector_rank) for h in result.hits),
                    }
                ),
                flush=True,
            )
        if targets and result.mode == "hybrid" and result.hits:
            rows = repository.find_fragments(
                list({h.version_id for h in result.hits}), None, None, None, None
            )
            snapshots.append((cid, q, result.hits, {r.evidence_id: r for r in rows}, targets))
    if not snapshots:
        raise RuntimeError("No RRF samples")
    settings.reranker_enabled = True
    start = perf_counter()
    reranker.start()
    if not reranker.loaded.wait(60) or reranker.model is None:
        raise RuntimeError("Supply the local model and path")
    print(json.dumps({"warmup_ms": round((perf_counter() - start) * 1000)}))
    for cid, q, hits, rows, targets in snapshots:
        for top in (20, 12, 8):
            settings.reranker_top_n = top
            metrics = RetrievalMetrics()
            ranked = reranker.rank(q.text, [h.model_copy() for h in hits], rows, metrics, [])
            print(
                json.dumps(
                    {
                        "id": cid,
                        "top": top,
                        "status": metrics.rerank_status,
                        "n": metrics.rerank_candidate_count,
                        "ms": metrics.rerank_elapsed_ms,
                        "positions": [
                            (h.fused_rank, h.rerank_rank, i)
                            for i, h in enumerate(ranked, 1)
                            if h.evidence_id in targets
                        ],
                    }
                ),
                flush=True,
            )


if __name__ == "__main__":
    if "backend.core.config" in sys.modules:
        raise RuntimeError("Use a fresh CLI process")
    with tempfile.TemporaryDirectory() as folder:
        os.environ.update(
            DATA_DIR=folder,
            TURN_TIMING_ENABLED="true",
            DATABASE_URL=" ",
            CHECKPOINTER_URL=" ",
            ALLOW_EXTERNAL_QUERY="false",
            HF_HUB_OFFLINE="1",
            EMBEDDING_PROVIDER="local",
        )
        from backend.core.database import engine
        from backend.knowledge_base.retrieval.rerank import reranker

        try:
            measure()
        finally:
            reranker.close()
            engine.dispose()
