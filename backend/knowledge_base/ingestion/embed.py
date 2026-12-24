"""Offline cleaning, contextualization, and vector indexing for published fragments."""

import argparse
import re
from collections.abc import Sequence

from sqlalchemy import select

from backend.core.database import database
from backend.infrastructure import vector_store
from backend.infrastructure.embedding import EmbeddingProvider, get_embedding_provider

from ..model import Fragment, Version
from ..schema import DocumentVersion, Evidence

HEADING_PATTERN = re.compile(r"^第\s*\d+\s*章\s")
CAPTION_PATTERN = re.compile(r"^(?:图|表)\s+\d")


def is_indexable_fragment(original: str) -> bool:
    text = original.strip()
    if len(text) < 4:
        return False
    return not (HEADING_PATTERN.match(text) or CAPTION_PATTERN.match(text))


def build_index_text(doc: DocumentVersion, fragment: Evidence) -> str:
    body = "；".join(line.strip() for line in fragment.original.splitlines() if line.strip())
    return f"{doc.title}（{doc.document_no}，{doc.factory}）{fragment.location.label}：{body}"


def index_versions(
    provider: EmbeddingProvider,
    version_ids: Sequence[str] | None = None,
    *,
    force: bool = False,
    batch_size: int = 128,
) -> tuple[int, int]:
    already = set() if force else vector_store.indexed_versions(provider.model_name)
    with database() as db:
        query = select(Version).where(Version.is_published.is_(True))
        if version_ids is not None:
            query = query.where(Version.version_id.in_(list(version_ids)))
        versions = [DocumentVersion.model_validate(v) for v in db.scalars(query)]

    indexed_v = 0
    indexed_f = 0
    for doc in versions:
        if doc.version_id in already:
            continue
        with database() as db:
            rows = [
                Evidence.model_validate(r)
                for r in db.scalars(select(Fragment).where(Fragment.version_id == doc.version_id))
            ]
        valid = [r for r in rows if is_indexable_fragment(r.original)]
        texts = [build_index_text(doc, r) for r in valid]
        vectors: list[list[float]] = []
        for i in range(0, len(texts), batch_size):
            vectors.extend(provider.embed_documents(texts[i : i + batch_size]))
        pairs = [(r.evidence_id, vec) for r, vec in zip(valid, vectors, strict=True)]
        indexed_f += vector_store.upsert_version(doc.version_id, provider.model_name, pairs)
        indexed_v += 1
        print(f"indexed {doc.document_no} ({doc.title}): {len(pairs)} fragments", flush=True)
    return indexed_v, indexed_f


def main() -> None:
    parser = argparse.ArgumentParser(description="离线清洗并构建本地向量索引。")
    parser.add_argument("--force", action="store_true", help="强制重建所有版本向量索引")
    parser.add_argument("--batch-size", type=int, default=128)
    args = parser.parse_args()
    provider = get_embedding_provider()
    if provider is None:
        raise RuntimeError("Embedding provider is disabled or not configured.")
    versions, fragments = index_versions(provider, force=args.force, batch_size=args.batch_size)
    print(f"done: {versions} versions, {fragments} fragments", flush=True)


if __name__ == "__main__":
    main()
