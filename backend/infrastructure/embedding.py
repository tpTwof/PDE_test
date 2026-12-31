import os
from collections.abc import Sequence
from threading import Lock
from typing import Protocol

import httpx
from openai import OpenAI

from backend.core.config import settings, valid_destination
from backend.infrastructure.llm import model_ssl_context, redact

BGE_ZH_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


class EmbeddingProvider(Protocol):
    model_name: str
    is_external: bool

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


_local_cache: dict[str, object] = {}
_local_lock = Lock()
_override_provider: EmbeddingProvider | None = None
_has_override: bool = False


def set_embedding_provider(provider: EmbeddingProvider | None, *, clear: bool = False) -> None:
    """Override the active embedding provider (primarily for deterministic tests)."""
    global _override_provider, _has_override
    if clear:
        _override_provider = None
        _has_override = False
    else:
        _override_provider = provider
        _has_override = True


class LocalFastEmbedProvider:
    is_external = False

    def __init__(self, model_name: str | None = None) -> None:
        self.model_name = model_name or settings.embedding_model

    def _model(self):
        with _local_lock:
            model = _local_cache.get(self.model_name)
            if model is None:
                if settings.hf_endpoint and not os.environ.get("HF_ENDPOINT"):
                    os.environ["HF_ENDPOINT"] = settings.hf_endpoint
                from fastembed import TextEmbedding

                model = TextEmbedding(model_name=self.model_name)
                _local_cache[self.model_name] = model
            return model

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return [vec.tolist() for vec in self._model().embed(list(texts))]

    def embed_query(self, text: str) -> list[float]:
        query = text
        lower = self.model_name.lower()
        if "bge-" in lower and "-zh" in lower:
            query = BGE_ZH_QUERY_PREFIX + text
        return next(iter(self._model().embed([query]))).tolist()


class OpenAIEmbeddingProvider:
    is_external = True

    def __init__(
        self,
        model_name: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self.model_name = model_name or settings.embedding_model
        self._api_key = api_key or settings.embedding_api_key.get_secret_value()
        self._base_url = base_url or settings.embedding_base_url or None
        self._timeout = timeout or settings.embedding_timeout

    def _client(self) -> OpenAI:
        if not settings.allow_external_query or not valid_destination(
            self._base_url or "https://api.openai.com/v1", True
        ):
            raise RuntimeError("External embedding disabled")
        return OpenAI(
            http_client=httpx.Client(
                trust_env=True,
                verify=model_ssl_context(external=True),
                follow_redirects=False,
                timeout=self._timeout,
            ),
            api_key=self._api_key,
            base_url=self._base_url or "https://api.openai.com/v1",
            timeout=self._timeout,
            max_retries=0,
        )

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        cleaned = [redact(t) for t in texts]
        with self._client() as client:
            resp = client.embeddings.create(model=self.model_name, input=cleaned)
        return [list(item.embedding) for item in sorted(resp.data, key=lambda x: x.index)]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


def get_embedding_provider() -> EmbeddingProvider | None:
    if _has_override:
        return _override_provider
    kind = settings.embedding_provider
    if kind == "disabled":
        return None
    if kind == "local":
        return LocalFastEmbedProvider(settings.embedding_model)
    if kind == "openai":
        if not settings.embedding_api_key.get_secret_value():
            return None
        return OpenAIEmbeddingProvider()
    return None
