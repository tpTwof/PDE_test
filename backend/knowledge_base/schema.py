from typing import Literal

from pydantic import Field, PositiveInt

from backend.core.schema import ID, ErrorResponse, Schema

AccessPurpose = Literal["read", "embed", "generate"]
Mode = Literal["none", "exact", "keyword", "hybrid"]
VersionState = Literal["processing", "draft", "published", "retired", "failed"]
JobKind = Literal["ingest", "publish"]
JobState = Literal["queued", "running", "succeeded", "failed"]
Degradation = Literal[
    "verification_failed",
    "verification_unavailable",
    "reranker_failed",
    "reranker_timeout",
    "reranker_unavailable",
    "generation_disabled",
    "generation_failed",
    "embedding_disabled",
    "embedding_failed",
    "index_unavailable",
]


class KnowledgeBase(Schema):
    kb_id: ID
    name: ID
    scope: str = Field(min_length=1, max_length=500)
    owner_group_id: ID
    reviewer_group_ids: list[ID] = Field(default_factory=list)


class KnowledgeBasePageResponse(Schema):
    items: list[KnowledgeBase]
    next_cursor: str | None = Field(default=None, min_length=1, max_length=1024)


class DocumentPolicy(Schema):
    reader_group_ids: list[ID] = Field(default_factory=list)
    can_embed_externally: bool = False
    can_generate_externally: bool = False


class DocumentVersionResponse(Schema):
    kb_id: ID
    document_id: ID
    version_id: ID
    document_no: ID
    version: ID
    title: str = Field(min_length=1, max_length=300)
    applicability: str = Field(max_length=500)
    state: VersionState
    revision: PositiveInt
    policy: DocumentPolicy
    effective_policy: DocumentPolicy


class DocumentVersionPageResponse(Schema):
    items: list[DocumentVersionResponse]
    next_cursor: str | None = Field(default=None, min_length=1, max_length=1024)


class IndexJob(Schema):
    job_id: ID
    request_id: ID
    version_id: ID
    kind: JobKind
    state: JobState
    error: ErrorResponse | None = None


class KnowledgeBaseEntry(Schema):
    kb_id: ID
    name: str
    scope: str
    examples: list[str]


class EvidenceLocation(Schema):
    label: str = Field(min_length=1, max_length=300)
    chapter: str | None = None
    paragraph: PositiveInt | None = None
    table_no: PositiveInt | None = None
    row_no: PositiveInt | None = None


class DocumentFragment(Schema):
    location: EvidenceLocation
    original: str = Field(min_length=1, max_length=50000)

    @property
    def cells(self) -> dict[str, str]:
        """Only unambiguous rows can be projected onto a single column."""
        if not self.location.table_no:
            return {}
        cells = {}
        for line in self.original.splitlines():
            key, sep, value = line.partition("：")
            if not sep or not key or key in cells:
                return {}
            cells[key] = value
        return cells


class EvidenceRef(Schema):
    evidence_id: ID
    version_id: ID
    revision: PositiveInt


class DocumentInfo(Schema):
    kb_id: ID
    document_id: ID
    version_id: ID
    document_no: ID
    title: str = Field(min_length=1, max_length=300)
    version: ID


class DocumentVersion(DocumentInfo):
    factory: str
    topic: str
    kind: str
    revision: PositiveInt = 1


class Evidence(DocumentFragment):
    evidence_id: ID
    version_id: ID


class EvidencePageResponse(Schema):
    items: list[Evidence]
    next_cursor: str | None = Field(default=None, min_length=1, max_length=1024)


class RetrievalHit(Schema):
    evidence_id: ID
    version_id: ID
    keyword_rank: PositiveInt | None = None
    vector_rank: PositiveInt | None = None
    fused_rank: PositiveInt | None = None
    rerank_rank: PositiveInt | None = None
    selected_rank: PositiveInt | None = None
    is_cited: bool = False


class RetrievalMetrics(Schema):
    bm25_cache_hits: int = 0
    bm25_cache_misses: int = 0
    rerank_status: str = "skipped"
    rerank_elapsed_ms: int = 0
    rerank_candidate_count: int = 0


class RetrievalResult(Schema):
    metrics: RetrievalMetrics = Field(default_factory=RetrievalMetrics)
    evidence: list[Evidence] = Field(default_factory=list)
    refs: list[EvidenceRef] = Field(default_factory=list)
    hits: list[RetrievalHit] = Field(default_factory=list)
    mode: Mode = "none"
    degraded: list[Degradation] = Field(default_factory=list)
