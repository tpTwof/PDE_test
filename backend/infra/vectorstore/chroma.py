import os
from functools import lru_cache

from backend.config.business import TOP_K
from backend.config.paths import CHROMA
from backend.config.settings import embedding_enabled
from backend.domain.documents import cid
from backend.infra.database.documents import LOCK, chunks
from backend.infra.embedding.dashscope import embeddings


@lru_cache
def collection(dep):
    os.environ["ANONYMIZED_TELEMETRY"] = "False"
    from chromadb import PersistentClient

    client = PersistentClient(path=str(CHROMA))
    # Chroma requires at least three characters.
    return client.get_or_create_collection(
        "dep_" + dep, metadata={"hnsw:space": "cosine"}, embedding_function=None
    )


def build(d, valid, previous=None):
    if not (embedding_enabled() and d["policy"]["allow_embedding"]):
        return False
    col = collection(d["department"])
    rows = chunks[d["document_id"]]
    # A document version is immutable. Reuse its embeddings across batches.
    if previous and previous["vector"] and previous["published"]["allow_embedding"]:
        old_ids = [cid(previous, i) for i in range(len(rows))]
        saved = col.get(ids=old_ids, include=["embeddings"])
        if len(saved["ids"]) == len(rows):
            cached = dict(zip(saved["ids"], saved["embeddings"]))
            col.upsert(
                ids=[cid(d, i) for i in range(len(rows))],
                embeddings=[cached[k].tolist() for k in old_ids],
                metadatas=[
                    {"doc": d["document_id"], "batch": d["batch"]} for _ in rows
                ],
            )
            return True
    for start in range(0, len(rows), 10):
        group = rows[start : start + 10]
        with LOCK:
            if not valid():
                raise ValueError()
        vs = embeddings.embed_documents([r["search"] for r in group])
        col.upsert(
            ids=[cid(d, start + j) for j in range(len(group))],
            embeddings=vs,
            metadatas=[{"doc": d["document_id"], "batch": d["batch"]} for _ in group],
        )
    return True


def vector(q, pool):
    v = embeddings.embed_query(q)
    scores = []
    for dep in {d["department"] for d in pool}:
        group = [d for d in pool if d["department"] == dep]
        result = collection(dep).query(
            query_embeddings=[v],
            n_results=TOP_K,
            include=["distances"],
            where={
                "$and": [
                    {"doc": {"$in": [d["document_id"] for d in group]}},
                    {"batch": group[0]["batch"]},
                ]
            },
        )
        scores.extend(zip(result["distances"][0], result["ids"][0]))
    return [k for _, k in sorted(scores)[:TOP_K]]
