"""Offline cleaning, structured+recursive+overlap chunking, and vector indexing."""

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
RECURSIVE_SEPARATORS = ["\n\n", "\n", "。", "；", "，", " "]
DEFAULT_CHUNK_SIZE = 128
DEFAULT_CHUNK_OVERLAP = 24


def is_indexable_fragment(original: str) -> bool:
    text = original.strip()
    if len(text) < 4:
        return False
    return not (HEADING_PATTERN.match(text) or CAPTION_PATTERN.match(text))


def build_index_text(doc: DocumentVersion, fragment: Evidence, section: str = "") -> str:
    body = "；".join(line.strip() for line in fragment.original.splitlines() if line.strip())
    sec_prefix = f"{section}｜" if section else ""
    return f"{doc.title}（{doc.document_no}，{doc.factory}）{sec_prefix}{fragment.location.label}：{body}"


def recursive_split(
    text: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
    separators: Sequence[str] = RECURSIVE_SEPARATORS,
) -> list[str]:
    """Split text recursively by semantic delimiters with sliding-window overlap."""
    text = text.strip()
    if len(text) <= chunk_size:
        return [text] if text else []

    sep = ""
    for candidate in separators:
        if candidate in text:
            sep = candidate
            break

    if not sep:
        step = max(1, chunk_size - overlap)
        return [
            text[i : i + chunk_size]
            for i in range(0, len(text), step)
            if text[i : i + chunk_size].strip()
        ]

    raw_parts = text.split(sep)
    sep_idx = list(separators).index(sep)
    pieces: list[str] = []
    for idx, part in enumerate(raw_parts):
        if not part:
            continue
        piece = part + (sep if sep in ("。", "；", "，") and idx < len(raw_parts) - 1 else "")
        if len(piece) > chunk_size and sep_idx + 1 < len(separators):
            pieces.extend(recursive_split(piece, chunk_size, overlap, separators[sep_idx + 1 :]))
        else:
            pieces.append(piece)

    chunks: list[str] = []
    cur = ""
    for piece in pieces:
        joiner = "" if (not cur or cur.endswith(("。", "；", "，", "\n"))) else "\n"
        if cur and len(cur) + len(joiner) + len(piece) > chunk_size:
            chunks.append(cur.strip())
            tail = cur[-overlap:] if overlap > 0 else ""
            cur = (tail + ("\n" if tail and not tail.endswith("\n") else "") + piece).strip()
        else:
            cur = (cur + joiner + piece).strip()
    if cur:
        chunks.append(cur.strip())
    return chunks


def extract_section_map(rows: Sequence[Evidence]) -> dict[str, str]:
    """Map each fragment's evidence_id to its enclosing section heading."""
    by_ver: dict[str, list[Evidence]] = {}
    for row in rows:
        by_ver.setdefault(row.version_id, []).append(row)
    section_map: dict[str, str] = {}
    for ver_rows in by_ver.values():
        ver_rows.sort(
            key=lambda r: (
                int(r.evidence_id.rsplit("-", 1)[1])
                if "-" in r.evidence_id and r.evidence_id.rsplit("-", 1)[1].isdigit()
                else 0
            )
        )
        current_sec = ""
        for row in ver_rows:
            text = row.original.strip()
            if HEADING_PATTERN.match(text):
                current_sec = text
                continue
            if current_sec:
                section_map[row.evidence_id] = current_sec
    return section_map


def build_version_chunks(
    doc: DocumentVersion,
    rows: Sequence[Evidence],
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[tuple[str, str, list[str]]]:
    """Build (chunk_id, index_text, source_evidence_ids) for a document version.

    Paragraphs within each section are grouped and recursively split with overlap;
    table rows remain 1:1 with their original evidence_id.
    """
    ordered = sorted(
        rows,
        key=lambda r: (
            int(r.evidence_id.rsplit("-", 1)[1])
            if "-" in r.evidence_id and r.evidence_id.rsplit("-", 1)[1].isdigit()
            else 0
        ),
    )
    chunks: list[tuple[str, str, list[str]]] = []
    current_sec = ""
    para_buf: list[tuple[str, str]] = []
    sec_idx = 0

    def flush_paras() -> None:
        nonlocal sec_idx
        if not para_buf:
            return
        sec_idx += 1
        full_text = "\n".join(text for _, text in para_buf)
        split_texts = recursive_split(full_text, chunk_size, overlap)
        sec_prefix = f"{current_sec}｜" if current_sec else ""
        for ci, ctext in enumerate(split_texts, 1):
            chunk_id = f"{doc.version_id}-s{sec_idx}-c{ci}"
            src_eids = [
                eid for eid, t in para_buf if (t[:18] in ctext or ctext[:18] in t or t in ctext)
            ]
            if not src_eids:
                src_eids = [eid for eid, _ in para_buf]
            idx_text = f"{doc.title}（{doc.document_no}，{doc.factory}）{sec_prefix}{ctext}"
            chunks.append((chunk_id, idx_text, src_eids))
        para_buf.clear()

    for row in ordered:
        text = row.original.strip()
        if HEADING_PATTERN.match(text):
            flush_paras()
            current_sec = text
            continue
        if not is_indexable_fragment(row.original):
            continue
        if row.location.table_no is None:
            para_buf.append((row.evidence_id, text))
        else:
            flush_paras()
            chunks.append(
                (row.evidence_id, build_index_text(doc, row, current_sec), [row.evidence_id])
            )
    flush_paras()
    return chunks


def index_versions(
    provider: EmbeddingProvider,
    version_ids: Sequence[str] | None = None,
    *,
    force: bool = False,
    batch_size: int = 128,
) -> tuple[int, int]:
    if provider.is_external:
        raise ValueError("离线建索引仅支持本地模型。外部模型请使用受策略控制的发布任务。")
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
        chunks = build_version_chunks(doc, rows)
        texts = [text for _, text, _ in chunks]
        vectors: list[list[float]] = []
        for i in range(0, len(texts), batch_size):
            vectors.extend(provider.embed_documents(texts[i : i + batch_size]))
        items = [
            (chunk_id, vec, src_eids)
            for (chunk_id, _, src_eids), vec in zip(chunks, vectors, strict=True)
        ]
        indexed_f += vector_store.upsert_version(doc.version_id, provider.model_name, items)
        indexed_v += 1
        print(f"indexed {doc.document_no} ({doc.title}): {len(items)} chunks", flush=True)
    return indexed_v, indexed_f


def main() -> None:
    parser = argparse.ArgumentParser(
        description="离线清洗并构建本地向量索引（结构化+递归128/24）。"
    )
    parser.add_argument("--force", action="store_true", help="强制重建所有版本向量索引")
    parser.add_argument("--batch-size", type=int, default=128)
    args = parser.parse_args()
    provider = get_embedding_provider()
    if provider is None:
        raise RuntimeError("Embedding provider is disabled or not configured.")
    versions, chunks = index_versions(provider, force=args.force, batch_size=args.batch_size)
    print(f"done: {versions} versions, {chunks} chunks", flush=True)


if __name__ == "__main__":
    main()
