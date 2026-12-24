from backend.config.business import EVIDENCE_LIMIT, RRF_K


def fuse(keyword_hits, vector_hits):
    hits = {}
    for channel, results in [
        ("bm25_rank", keyword_hits),
        ("vector_rank", vector_hits),
    ]:
        for i, k in enumerate(results, 1):
            h = hits.setdefault(k, {"chunk_id": k, "rrf": 0.0, "cited": False})
            h[channel] = i
            h["rrf"] += 1 / (RRF_K + i)
    ordered = sorted(hits.values(), key=lambda h: -h["rrf"])
    for i, h in enumerate(ordered[:EVIDENCE_LIMIT], 1):
        h["fused_rank"] = i
    return ordered
