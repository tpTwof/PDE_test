import math
from functools import lru_cache

from langchain_core.embeddings import Embeddings

from backend.common.redaction import redact
from backend.config.settings import DIMENSION, EMBEDDING_MODEL, embedding_key


class OrderedBatchClient:
    """Restore input order before LangChain strips provider indices."""

    def __init__(self, client):
        self.client = client

    def create(self, *, input, **options):
        response = self.client.create(input=input, **options)
        rows = sorted(response.data, key=lambda row: row.index)
        if [row.index for row in rows] != list(range(len(input))):
            raise ValueError("Invalid embedding indices")
        return {"data": [{"embedding": row.embedding} for row in rows]}


@lru_cache(maxsize=1)
def provider():
    # Keep the existing DashScope compatible endpoint, including its batch limit.
    from langchain_openai import OpenAIEmbeddings

    model = OpenAIEmbeddings(
        api_key=embedding_key(),
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        model=EMBEDDING_MODEL,
        dimensions=DIMENSION,
        check_embedding_ctx_length=False,
        model_kwargs={"encoding_format": "float"},
        chunk_size=10,
        timeout=6,
        max_retries=0,
    )
    model.client = OrderedBatchClient(model.client)
    return model


def normalize(vector):
    norm = math.hypot(*vector)
    if len(vector) != DIMENSION or not norm or not math.isfinite(norm):
        raise ValueError("Invalid embedding")
    return [x / norm for x in vector]


class DashScopeEmbeddings(Embeddings):
    """Apply the same redaction and normalization for indexing and queries."""

    def embed_documents(self, texts):
        vectors = provider().embed_documents([redact(text) for text in texts])
        if len(vectors) != len(texts):
            raise ValueError("Incomplete embedding batch")
        return [normalize(v) for v in vectors]

    def embed_query(self, text):
        return normalize(provider().embed_query(redact(text)))


embeddings = DashScopeEmbeddings()
