import logging
from typing import Literal

from backend.auth.schema import RequestContext
from backend.chat.schema import Subquery
from backend.infrastructure import vector_store
from backend.infrastructure.embedding import get_embedding_provider

from . import repository
from .ingestion.embed import extract_section_map
from .policy import BASES
from .retrieval.search import KeywordRetriever, fuse_rankings, matches_title, narrow_documents
from .schema import (
    AccessPurpose,
    Degradation,
    DocumentVersion,
    Evidence,
    EvidenceRef,
    KnowledgeBaseEntry,
    RetrievalHit,
    RetrievalResult,
)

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
