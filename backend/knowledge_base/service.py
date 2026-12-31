import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context
from hashlib import sha256
from threading import BoundedSemaphore
from typing import Literal

from backend.auth.schema import RequestContext
from backend.chat.schema import Subquery
from backend.core import timing
from backend.core.config import settings
from backend.core.exceptions import Failure
from backend.core.schema import new_id
from backend.infrastructure import vector_store
from backend.infrastructure.embedding import get_embedding_provider

from . import repository
from .ingestion.embed import extract_section_map
from .ingestion.jobs import enqueue_job, require_accepting_jobs
from .ingestion.parsers import DOCX
from .ingestion.uploads import cleanup_upload
from .policy import BASES
from .retrieval.cache import token_cache
from .retrieval.rerank import reranker
from .retrieval.search import KeywordRetriever, fuse_rankings, matches_title, narrow_documents
from .schema import (
    AccessPurpose,
    Degradation,
    DocumentPolicy,
    DocumentVersion,
    DocumentVersionPageResponse,
    DocumentVersionResponse,
    Evidence,
    EvidencePageResponse,
    EvidenceRef,
    IndexJob,
    KnowledgeBaseEntry,
    KnowledgeBasePageResponse,
    RetrievalHit,
    RetrievalResult,
    VersionState,
)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024

__all__ = [
    "bases_for_document",
    "citation_metadata",
    "fuse_rankings",
    "list_visible_bases",
    "list_visible_documents",
    "read_evidence",
    "retrieve_evidence",
    "select_bases",
    "table_stages",
    "verify_access",
]

logger = logging.getLogger(__name__)


def list_visible_documents(context: RequestContext) -> list[DocumentVersion]:
    return repository.visible_documents(context)


def list_visible_bases(context: RequestContext) -> list[KnowledgeBaseEntry]:
    docs = repository.visible_documents(context)
    return [
        KnowledgeBaseEntry(
            kb_id=k,
            name=v,
            scope="、".join(sorted({d.topic for d in docs if d.kb_id == k})),
            examples=[d.title for d in docs if d.kb_id == k],
        )
        for k, v in BASES.items()
        if any(d.kb_id == k for d in docs)
    ]


def select_bases(catalog: list[KnowledgeBaseEntry], text: str) -> list[str]:
    return [b.kb_id for b in catalog if matches_title(text, b.scope)] or [b.kb_id for b in catalog]


def bases_for_document(context: RequestContext, document_no: str) -> list[str]:
    return sorted(
        {
            doc.kb_id
            for doc in repository.visible_documents(context)
            if doc.document_no == document_no
        }
    )


def verify_access(context: RequestContext, refs: list[EvidenceRef], purpose: AccessPurpose) -> None:
    repository.verify_refs(context, refs, purpose)


table_stages = repository.table_stages
allowed_groups = repository.allowed_groups
citation_metadata = repository.citation_metadata


def read_evidence(context: RequestContext, ref: EvidenceRef) -> tuple[DocumentVersion, Evidence]:
    return repository.load_evidence(context, ref)


def _vector_hits(context, query, version_ids, allowed_ids):
    # Non-exact semantic-eligible retrieval: run authorized vector channel and RRF fusion.
    degraded: list[Degradation] = []
    vector_hits: list[RetrievalHit] = []
    vector_ok = False
    provider = get_embedding_provider()
    if provider is None or (
        provider.is_external
        and (
            query.local_only
            or query.embedding_restricted
            or not context.can_send_query_externally
            or (
                query.source_refs
                and not repository.allowed_groups(context, {"sources": query.source_refs}, "embed")
            )
            or not repository.all_embeddable(
                context, list(set(version_ids) | set(query.pinned_versions))
            )
        )
    ):
        degraded.append("embedding_disabled")
    elif not vector_store.has_all_versions(version_ids, provider.model_name):
        degraded.append("index_unavailable")
    else:
        try:
            with timing.span("embedding"):
                q_vec = provider.embed_query(query.text)
            with timing.span("vector_search"):
                raw = vector_store.search(
                    q_vec,
                    version_ids,
                    provider.model_name,
                    top_k=20,
                    allowed_evidence_ids=allowed_ids,
                )
            vector_hits = [
                RetrievalHit(evidence_id=eid, version_id=vid, vector_rank=rank)
                for rank, (eid, vid, _score) in enumerate(raw, 1)
            ]
            vector_ok = True
        except Exception as exc:  # noqa: BLE001 - graceful fallback to local BM25
            logger.warning("vector retrieval failed: %s", type(exc).__name__)
            degraded.append("embedding_failed")

    return vector_ok, vector_hits, degraded


# At most one extra compute thread per active retrieval. Never queue a waiting subquestion.
_keyword_slots = BoundedSemaphore(settings.retrieval_concurrency)


def _hybrid_channels(keyword, vector):
    if not settings.parallel_retrieval or not _keyword_slots.acquire(blocking=False):
        timing.mark("channels_serial")
        return keyword(), vector()
    try:
        # Keep all storage and provider access on this thread. The worker sees only
        # detached evidence, and exits before we release its slot even on failure.
        with ThreadPoolExecutor(max_workers=1) as pool:
            timing.mark("channels_parallel")
            job = pool.submit(Context().run, timing.timed_worker(keyword))
            result = vector()
            return job.result(), result
    finally:
        _keyword_slots.release()


def retrieve_evidence(
    context: RequestContext,
    query: Subquery,
    *,
    channel: Literal["auto", "keyword", "vector", "hybrid", "rrf"] = "auto",
    on_rerank=None,
) -> RetrievalResult:
    epoch, _, _ = token_cache.snapshot()
    c = query.constraints
    with timing.span("authorization"):
        visible = repository.visible_documents(context)
        if query.pinned_versions:
            visible = [d for d in visible if query.pinned_versions.get(d.version_id) == d.revision]
            if len(visible) != len(query.pinned_versions):
                raise Failure(409)
        else:
            visible = narrow_documents(visible, query.text)
        docs = [
            d
            for d in visible
            if d.kb_id in query.kb_ids
            and all(
                v is None or getattr(d, k) == v
                for k, v in [
                    ("document_no", c.document_no),
                    ("factory", c.factory),
                    ("version", c.version),
                ]
            )
        ]
        by_id = {d.version_id: d for d in docs}
    with timing.span("fragment_load"):
        rows = repository.find_fragments(list(by_id), c.chapter, c.table_no, c.row_no, c.stage)
    timing.mark("fragments", count=len(rows))
    is_exact = any([c.document_no, c.table_no, c.row_no, c.chapter])
    if not rows:
        return RetrievalResult(mode="exact" if is_exact else "keyword")

    row_map = {r.evidence_id: r for r in rows}
    sections = extract_section_map(rows)
    retriever = KeywordRetriever(
        rows=rows,
        titles={k: d.title for k, d in by_id.items()},
        sections=sections,
        epoch=epoch,
        revisions={k: d.revision for k, d in by_id.items()},
    )

    def keyword():
        with timing.span("bm25"):
            return [rows[x.metadata["index"]] for x in retriever.invoke(query.text)]

    def vector():
        return _vector_hits(context, query, list(by_id), set(row_map))

    if is_exact or channel == "keyword":
        kw_ranked = keyword()
    elif channel == "vector":
        kw_ranked = []
        vector_ok, vector_hits, degraded = vector()
    else:
        kw_ranked, (vector_ok, vector_hits, degraded) = _hybrid_channels(keyword, vector)

    def result(**fields):
        positions = {row.evidence_id: i for i, row in enumerate(fields.get("evidence", []), 1)}
        for hit in fields.get("hits", []):
            hit.selected_rank = positions.get(hit.evidence_id)
        return RetrievalResult(metrics=retriever.metrics, **fields)

    if not kw_ranked and is_exact and (c.table_no or c.row_no):
        kw_ranked = rows
    keyword_hits = [
        RetrievalHit(evidence_id=r.evidence_id, version_id=r.version_id, keyword_rank=i)
        for i, r in enumerate(kw_ranked[:20], 1)
    ]

    if is_exact or channel == "keyword":
        selected = rows if (c.table_no or c.stage or c.row_no) else kw_ranked[:10]
        refs = [
            EvidenceRef(
                evidence_id=r.evidence_id,
                version_id=r.version_id,
                revision=by_id[r.version_id].revision,
            )
            for r in selected
        ]
        return result(
            mode="exact" if is_exact else "keyword",
            evidence=selected,
            refs=refs,
            hits=keyword_hits,
        )

    if channel == "vector":
        if vector_ok:
            selected = [row_map[h.evidence_id] for h in vector_hits[:3]]
            refs = [
                EvidenceRef(
                    evidence_id=r.evidence_id,
                    version_id=r.version_id,
                    revision=by_id[r.version_id].revision,
                )
                for r in selected
            ]
            return result(
                mode="hybrid", evidence=selected, refs=refs, hits=vector_hits, degraded=degraded
            )
        return result(mode="none", degraded=degraded)

    if vector_ok:
        with timing.span("fusion"):
            fused = fuse_rankings(keyword_hits, vector_hits)
        ranked = fused
        if not c.stage and channel != "rrf" and fused:
            if settings.reranker_enabled and on_rerank:
                on_rerank()
            with timing.span("rerank"):
                ranked = reranker.rank(query.text, fused, row_map, retriever.metrics, degraded)
        selected = rows if c.stage else [row_map[h.evidence_id] for h in ranked[:6]]
        refs = [
            EvidenceRef(
                evidence_id=r.evidence_id,
                version_id=r.version_id,
                revision=by_id[r.version_id].revision,
            )
            for r in selected
        ]
        return result(mode="hybrid", evidence=selected, refs=refs, hits=fused, degraded=degraded)

    # Fallback to local keyword retrieval when vector channel is disabled/unavailable/failed.
    selected = rows if c.stage else kw_ranked[:10]
    refs = [
        EvidenceRef(
            evidence_id=r.evidence_id,
            version_id=r.version_id,
            revision=by_id[r.version_id].revision,
        )
        for r in selected
    ]
    return result(
        mode="keyword", evidence=selected, refs=refs, hits=keyword_hits, degraded=degraded
    )


def initialize_knowledge_bases() -> None:
    repository.seed_knowledge_bases()


def recover_jobs() -> int:
    return repository.recover_interrupted_jobs()


def list_knowledge_bases(
    context: RequestContext, limit: int, cursor: str | None
) -> KnowledgeBasePageResponse:
    return repository.list_managed_kbs(context, limit, cursor)


def list_kb_versions(
    context: RequestContext,
    kb_id: str,
    limit: int,
    cursor: str | None,
    document_no: str | None,
    state: VersionState | None,
) -> DocumentVersionPageResponse:
    return repository.list_kb_versions(context, kb_id, limit, cursor, document_no, state)


def get_version(context: RequestContext, version_id: str) -> DocumentVersionResponse:
    return repository.get_version_for_admin(context, version_id)


def list_version_evidence(
    context: RequestContext, version_id: str, limit: int, cursor: str | None
) -> EvidencePageResponse:
    return repository.list_version_evidence(context, version_id, limit, cursor)


def get_job(context: RequestContext, job_id: str) -> IndexJob:
    return repository.get_job_for_admin(context, job_id)


def ingest_document(
    context: RequestContext,
    kb_id: str,
    *,
    filename: str,
    content_type: str,
    content: bytes,
    document_no: str,
    version: str,
    title: str,
    applicability: str,
    idempotency_key: str,
) -> IndexJob:
    require_accepting_jobs()
    doc_no = document_no.strip()
    ver = version.strip()
    doc_title = title.strip()
    app_text = applicability.strip()
    if (
        not (1 <= len(doc_no) <= 128)
        or not (1 <= len(ver) <= 128)
        or not (1 <= len(doc_title) <= 300)
        or not (1 <= len(app_text) <= 500)
    ):
        raise Failure(422, "文档元数据字段不能为空或超出长度限制")
    if len(content) > MAX_UPLOAD_BYTES:
        raise Failure(413, "上传文件超过 10 MiB 限制")
    is_docx_name = filename.lower().endswith(".docx")
    is_docx_mime = content_type.split(";")[0].strip().lower() == DOCX
    if not content or not content.startswith(b"PK") or not (is_docx_name or is_docx_mime):
        raise Failure(415, "仅支持上传 DOCX 文档")

    uploads_dir = settings.data_dir / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    job_id = new_id()
    staged = uploads_dir / f"{job_id}.docx"
    checksum = sha256(content).hexdigest()
    stream = staged.open("xb")
    try:
        with stream:
            stream.write(content)
        job, is_new = repository.create_ingest_version_and_job(
            context,
            kb_id,
            job_id=job_id,
            document_no=doc_no,
            version=ver,
            title=doc_title,
            applicability=app_text,
            checksum=checksum,
            file_path=str(staged),
            idempotency_key=idempotency_key,
        )
    except Exception:
        cleanup_upload(job_id, str(staged))
        raise

    if is_new:
        enqueue_job(job.job_id)
    else:
        cleanup_upload(job_id, str(staged))
    return job


def replace_policy(
    context: RequestContext, version_id: str, revision: int, policy: DocumentPolicy
) -> DocumentVersionResponse:
    updated = repository.replace_policy(context, version_id, revision, policy)
    token_cache.invalidate(version_id)
    return updated


def publish_version(
    context: RequestContext, version_id: str, revision: int, idempotency_key: str
) -> IndexJob:
    require_accepting_jobs()
    job, is_new = repository.create_publish_job(context, version_id, revision, idempotency_key)
    if is_new:
        enqueue_job(job.job_id)
    return job


def retire_version(context: RequestContext, version_id: str, revision: int) -> None:
    repository.retire_version(context, version_id, revision)
    token_cache.invalidate(version_id)
    vector_store.delete_version(version_id)


def require_manage_kb(context: RequestContext, kb_id: str) -> None:
    repository.require_manage_kb(context, kb_id)


def filter_readable_version_ids(
    context: RequestContext, kb_id: str, version_ids: list[str]
) -> list[str]:
    return repository.filter_readable_version_ids(context, kb_id, version_ids)
