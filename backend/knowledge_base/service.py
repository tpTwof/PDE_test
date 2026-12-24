from backend.auth.schema import RequestContext
from backend.chat.schema import Subquery

from . import repository
from .policy import BASES
from .retrieval.search import KeywordRetriever, matches_title, narrow_documents
from .schema import (
    AccessPurpose,
    DocumentVersion,
    Evidence,
    EvidenceRef,
    KnowledgeBaseEntry,
    RetrievalHit,
    RetrievalResult,
)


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


def retrieve_evidence(context: RequestContext, query: Subquery) -> RetrievalResult:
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
    mode = "exact" if any([c.document_no, c.table_no, c.row_no, c.chapter]) else "keyword"
    if not rows:
        return RetrievalResult(mode=mode)
    retriever = KeywordRetriever(rows=rows, titles={k: d.title for k, d in by_id.items()})
    ranked = [rows[x.metadata["index"]] for x in retriever.invoke(query.text)]
    if not ranked and mode == "exact" and (c.table_no or c.row_no):
        ranked = rows
    selected = ranked[:10]
    # 包含同一精确位置的所有适用版本，避免排名截断掩盖冲突。
    if c.table_no or c.stage or c.row_no:
        selected = rows
    refs = [
        EvidenceRef(
            evidence_id=r.evidence_id,
            version_id=r.version_id,
            revision=by_id[r.version_id].revision,
        )
        for r in selected
    ]
    hits = [
        RetrievalHit(evidence_id=r.evidence_id, version_id=r.version_id, keyword_rank=i)
        for i, r in enumerate(ranked[:10], 1)
    ]
    return RetrievalResult(mode=mode, evidence=selected, refs=refs, hits=hits)
