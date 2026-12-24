from backend.config.business import EVIDENCE_LIMIT
from backend.rag.model import Hit


def fuse(ensemble, results) -> list[Hit]:
    channels = ("bm25_rank", "vector_rank")
    lists = [results[name] for name in channels]
    ordered = ensemble.weighted_reciprocal_rank(lists)
    hits = {}
    for i, doc in enumerate(ordered, 1):
        key = doc.metadata["chunk_id"]
        hit: Hit = {"chunk_id": key, "rrf": 0.0, "cited": False}
        if i <= EVIDENCE_LIMIT:
            hit["fused_rank"] = i
        hits[key] = hit
    # EnsembleRetriever returns ordered documents without scores. Expose the
    # contributions for the existing trace API without sorting a second time.
    for name, weight, docs in zip(channels, ensemble.weights, lists, strict=True):
        for rank, doc in enumerate(docs, 1):
            hit = hits[doc.metadata["chunk_id"]]
            hit[name] = rank
            hit["rrf"] += weight / (ensemble.c + rank)
    return list(hits.values())
