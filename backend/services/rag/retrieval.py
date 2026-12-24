import logging
import re
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import jieba
from rank_bm25 import BM25Okapi

from backend.config import settings
from backend.config.business import TOP_K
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


def keyword(keys, words):
    corpus = [row for key in keys for row in terms(key)]
    scores = BM25Okapi(corpus).get_scores(words)
    return [i for i in scores.argsort(kind="stable")[::-1][:TOP_K] if scores[i] > 0]


def rank(q, selected, words):
    keys = [d["document_id"] for d in selected]
    entries = {
        cid(d, i): (d, r)
        for d in selected
        for i, r in enumerate(chunks[d["document_id"]])
    }
    job = pool.submit(keyword, keys, words)
    vec = []
    reasons = []
    if not settings.embedding_enabled() or not all(
        d["published"]["allow_embedding"] for d in selected
    ):
        reasons.append("embedding_disabled")
    elif not all(d["vector"] for d in selected):
        reasons.append("index_unavailable")
    else:
        try:
            vec = pool.submit(chroma.vector, q, selected).result(timeout=8)
            if not vec or not set(vec) <= entries.keys():
                raise ValueError()
        except Exception as e:  # noqa: BLE001 - isolate provider/job failures without logging sensitive payloads
            logging.getLogger(__name__).warning("vector failed (%s)", type(e).__name__)
            vec = []
            reasons.append(
                "embedding_timeout"
                if "Timeout" in type(e).__name__
                else "index_unavailable"
            )
    ids = list(entries)
    ordered = fuse([ids[i] for i in job.result()], vec)
    return entries, ordered, reasons


def initialize():
    jieba.initialize()
