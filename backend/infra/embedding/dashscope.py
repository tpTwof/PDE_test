import math

import httpx

from backend.config.settings import DIMENSION, EMBEDDING_MODEL, embedding_key
from backend.domain.redaction import redact


def embed(texts):
    res = httpx.post(
        "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
        headers={"Authorization": "Bearer " + embedding_key()},
        json={
            "model": EMBEDDING_MODEL,
            "dimensions": DIMENSION,
            "input": list(map(redact, texts)),
        },
        timeout=6,
    )
    data = sorted(res.raise_for_status().json()["data"], key=lambda x: x["index"])
    vectors = []
    for item in data:
        v = item["embedding"]
        norm = math.hypot(*v)
        if len(v) != DIMENSION or not norm or not math.isfinite(norm):
            raise ValueError()
        vectors.append([x / norm for x in v])
    if len(vectors) != len(texts):
        raise ValueError()
    return vectors
