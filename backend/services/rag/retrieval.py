import logging
import re
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import jieba
from langchain_classic.retrievers.ensemble import EnsembleRetriever
from langchain_community.retrievers.bm25 import BM25Retriever
from langchain_core.documents import Document
from langchain_core.runnables import RunnableLambda, RunnableParallel
from langsmith import tracing_context
from rank_bm25 import BM25Okapi

from backend.config import settings
from backend.config.business import RRF_K, TOP_K
from backend.domain.documents import cid
from backend.infra.database.documents import chunks
from backend.infra.vectorstore import chroma
from backend.services.rag.ranking import fuse

jieba.setLogLevel(logging.ERROR)
pool = ThreadPoolExecutor(4)


def tokens(s):
    return [w for w in jieba.lcut(s, HMM=False) if re.search(r"\w", w)]


@lru_cache(maxsize=256)
def terms(key):
    result = []
    for r in chunks[key]:
        words = tokens(r["search"])
        if r["original"].startswith("节点 | 环节"):
            phase = r["original"].split("\n")[1].split(" | ")[1]
            words.extend(["节点" + phase, r["location"].split("第")[0] + phase])
        words.append(r["chapter"].split()[0])
        result.append(words)
    return result


class PositiveBM25(BM25Okapi):
    """Keep the original tie order and omit zero-score matches."""

    def get_top_n(self, query, documents, n=5):
        scores = self.get_scores(query)
        return [
            documents[i]
            for i in scores.argsort(kind="stable")[::-1][:n]
            if scores[i] > 0
        ]


def keyword_retriever(selected, entries, words):
    corpus = [row for d in selected for row in terms(d["document_id"])]
    return BM25Retriever(
        vectorizer=PositiveBM25(corpus),
        docs=list(entries.values()),
        preprocess_func=lambda _: words,
        k=TOP_K,
    )


def vector_hits(q, selected, entries, reasons):
    if not settings.embedding_enabled() or not all(
        d["published"]["allow_embedding"] for d in selected
    ):
        reasons.append("embedding_disabled")
    elif not all(d["vector"] for d in selected):
        reasons.append("index_unavailable")
    else:
        try:
            ids = pool.submit(chroma.vector, q, selected).result(timeout=8)
            if not ids or len(set(ids)) != len(ids):
                raise ValueError()
            # Resolve only IDs in this request's authorized document snapshot.
            return [entries[key] for key in ids]
        except Exception as e:  # noqa: BLE001 - provider errors fall back to local search
            logging.getLogger(__name__).warning("vector failed (%s)", type(e).__name__)
            reasons.append(
                "embedding_timeout"
                if "Timeout" in type(e).__name__
                else "index_unavailable"
            )
    return []


def rank(q, selected, words):
    entries = {
        cid(d, i): (d, r)
        for d in selected
        for i, r in enumerate(chunks[d["document_id"]])
    }
    docs = {
        key: Document(page_content=row["original"], metadata={"chunk_id": key})
        for key, (_, row) in entries.items()
    }
    reasons = []
    keyword = RunnableLambda(
        lambda query: keyword_retriever(selected, docs, words).invoke(query)
    )
    vector = RunnableLambda(lambda query: vector_hits(query, selected, docs, reasons))
    ensemble = EnsembleRetriever(
        retrievers=[keyword, vector], weights=[1.0, 1.0], c=RRF_K, id_key="chunk_id"
    )
    # Keep both channel lists for the authorized trace endpoint.
    branches = RunnableParallel(bm25_rank=keyword, vector_rank=vector)
    chain = branches | RunnableLambda(lambda results: fuse(ensemble, results))
    with tracing_context(enabled=False):
        hits = chain.invoke(q)
    return entries, hits, reasons


def initialize():
    jieba.initialize()
