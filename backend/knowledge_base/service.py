import logging
from hashlib import sha256
from typing import Literal

from backend.auth.schema import RequestContext
from backend.chat.schema import Subquery
from backend.core.config import settings
from backend.core.exceptions import Failure
from backend.core.schema import new_id
from backend.infrastructure import vector_store
from backend.infrastructure.embedding import get_embedding_provider

from . import repository
from .ingestion.embed import extract_section_map
from .ingestion.jobs import enqueue_job
from .ingestion.parsers import DOCX
from .policy import BASES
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
    "fuse_rankings",
    "list_visible_bases",
    "list_visible_documents",
    "match_row_label",
    "read_evidence",
    "retrieve_evidence",
    "select_bases",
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


def match_row_label(
    context: RequestContext, question: str, table_no: int | None, document_no: str | None
) -> str | None:
    docs = narrow_documents(repository.visible_documents(context), question)
    ids = [d.version_id for d in docs if not document_no or d.document_no == document_no]
    matches = repository.matching_labels(ids, table_no, question)
    labels = [v for v in matches if not any(v != other and v in other for other in matches)]
    if len(labels) > 1:
        raise ValueError("多个行条件需要澄清")
    return labels[0] if labels else None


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


def read_evidence(context: RequestContext, ref: EvidenceRef) -> tuple[DocumentVersion, Evidence]:
    return repository.load_evidence(context, ref)


def retrieve_evidence(
    context: RequestContext,
    query: Subquery,
    *,
    channel: Literal["auto", "keyword", "vector", "hybrid"] = "auto",
) -> RetrievalResult:
    c = query.constraints
    visible = repository.visible_documents(context)
    docs = [
        d
        for d in narrow_documents(visible, query.text)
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
    rows = repository.find_fragments(list(by_id), c.chapter, c.table_no, c.row_no, c.stage)
    is_exact = any([c.document_no, c.table_no, c.row_no, c.chapter])
    if not rows:
        return RetrievalResult(mode="exact" if is_exact else "keyword")

    row_map = {r.evidence_id: r for r in rows}
    sections = extract_section_map(rows)
    retriever = KeywordRetriever(
        rows=rows, titles={k: d.title for k, d in by_id.items()}, sections=sections
    )
    kw_ranked = [rows[x.metadata["index"]] for x in retriever.invoke(query.text)]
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
        return RetrievalResult(
            mode="exact" if is_exact else "keyword",
            evidence=selected,
            refs=refs,
            hits=keyword_hits,
        )

    # Non-exact semantic-eligible retrieval: run authorized vector channel and RRF fusion.
    degraded: list[Degradation] = []
    vector_hits: list[RetrievalHit] = []
    vector_ok = False
    provider = get_embedding_provider()
    version_ids = list(by_id)
    if provider is None or (
        provider.is_external
        and (
            not context.can_send_query_externally
            or not repository.all_embeddable(context, version_ids)
        )
    ):
        degraded.append("embedding_disabled")
    elif not vector_store.has_all_versions(version_ids, provider.model_name):
        degraded.append("index_unavailable")
    else:
        try:
            q_vec = provider.embed_query(query.text)
            raw = vector_store.search(
                q_vec,
                version_ids,
                provider.model_name,
                top_k=20,
                allowed_evidence_ids=set(row_map),
            )
            vector_hits = [
                RetrievalHit(evidence_id=eid, version_id=vid, vector_rank=rank)
                for rank, (eid, vid, _score) in enumerate(raw, 1)
            ]
            vector_ok = True
        except Exception as exc:  # noqa: BLE001 - graceful fallback to local BM25
            logger.warning("vector retrieval failed: %s", type(exc).__name__)
            degraded.append("embedding_failed")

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
            return RetrievalResult(
                mode="hybrid", evidence=selected, refs=refs, hits=vector_hits, degraded=degraded
            )
        return RetrievalResult(mode="none", degraded=degraded)

    if vector_ok:
        fused = fuse_rankings(keyword_hits, vector_hits)
        selected = rows if c.stage else [row_map[h.evidence_id] for h in fused[:5]]
        refs = [
            EvidenceRef(
                evidence_id=r.evidence_id,
                version_id=r.version_id,
                revision=by_id[r.version_id].revision,
            )
            for r in selected
        ]
        return RetrievalResult(
            mode="hybrid", evidence=selected, refs=refs, hits=fused, degraded=degraded
        )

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
    return RetrievalResult(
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
    staged = uploads_dir / f"{new_id()}.docx"
    staged.write_bytes(content)
    checksum = sha256(content).hexdigest()
    try:
        job, is_new = repository.create_ingest_version_and_job(
            context,
            kb_id,
            document_no=doc_no,
            version=ver,
            title=doc_title,
            applicability=app_text,
            checksum=checksum,
            file_path=str(staged),
            idempotency_key=idempotency_key,
        )
    except Exception:
        staged.unlink(missing_ok=True)
        raise

    if is_new:
        enqueue_job(job.job_id)
    else:
        staged.unlink(missing_ok=True)
    return job


def replace_policy(
    context: RequestContext, version_id: str, revision: int, policy: DocumentPolicy
) -> DocumentVersionResponse:
    return repository.replace_policy(context, version_id, revision, policy)


def publish_version(
    context: RequestContext, version_id: str, revision: int, idempotency_key: str
) -> IndexJob:
    job, is_new = repository.create_publish_job(context, version_id, revision, idempotency_key)
    if is_new:
        enqueue_job(job.job_id)
    return job


def retire_version(context: RequestContext, version_id: str, revision: int) -> None:
    repository.retire_version(context, version_id, revision)
    vector_store.delete_version(version_id)


def require_manage_kb(context: RequestContext, kb_id: str) -> None:
    repository.require_manage_kb(context, kb_id)


def filter_readable_version_ids(
    context: RequestContext, kb_id: str, version_ids: list[str]
) -> list[str]:
    return repository.filter_readable_version_ids(context, kb_id, version_ids)
