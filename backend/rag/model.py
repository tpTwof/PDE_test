from typing import NotRequired, TypedDict


class Chunk(TypedDict):
    chapter: str
    location: str
    original: str
    search: str


class Hit(TypedDict):
    chunk_id: str
    rrf: float
    cited: bool
    fused_rank: NotRequired[int]
    bm25_rank: NotRequired[int]
    vector_rank: NotRequired[int]


def cid(d, i):
    return f"{d['document_id']}_{d['batch']}_{i}"
