from typing import Literal

from pydantic import Field, PositiveInt

from backend.core.schema import ID, Schema

AccessPurpose = Literal["read", "embed", "generate"]
Mode = Literal["none", "exact", "keyword", "hybrid"]
Degradation = Literal[
    "generation_disabled",
    "generation_failed",
    "embedding_disabled",
    "embedding_failed",
    "index_unavailable",
]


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


class RetrievalHit(Schema):
    evidence_id: ID
    version_id: ID
    keyword_rank: PositiveInt
    is_cited: bool = False


class RetrievalResult(Schema):
    evidence: list[Evidence] = Field(default_factory=list)
    refs: list[EvidenceRef] = Field(default_factory=list)
    hits: list[RetrievalHit] = Field(default_factory=list)
    mode: Mode = "none"
    degraded: list[Degradation] = Field(default_factory=list)
