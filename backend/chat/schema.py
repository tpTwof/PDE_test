from typing import Annotated, Literal

from pydantic import Field, PositiveInt, StringConstraints, field_validator

from backend.core.schema import ID, Schema
from backend.knowledge_base.schema import EvidenceRef, RetrievalHit, RetrievalMetrics

Intent = Literal[
    "lookup",
    "explain",
    "compare",
    "greeting",
    "chitchat",
    "capability",
    "personal_status",
    "action_request",
    "unsupported",
    "unclear",
]

ContextRelation = Literal["follow_up", "topic_shift", "interlude"]
TurnRole = Literal["business", "chitchat", "capability", "unsupported"]
RouterIntent = Literal[
    "business",
    "greeting",
    "chitchat",
    "capability",
    "personal_status",
    "action_request",
    "unsupported",
]

RETRIEVAL_INTENTS: tuple[Intent, ...] = ("lookup", "explain", "compare")
NON_RETRIEVAL_INTENTS: tuple[Intent, ...] = (
    "greeting",
    "chitchat",
    "capability",
    "personal_status",
    "action_request",
    "unsupported",
)


class ChatRequest(Schema):
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]
    conversation_id: ID | None = None

    @field_validator("conversation_id")
    @classmethod
    def reject_null(cls, value: str | None) -> str:
        if value is None:
            raise ValueError()
        return value


class QueryConstraints(Schema):
    document_no: str | None = None
    version: str | None = None
    factory: str | None = None
    chapter: str | None = None
    stage: str | None = None
    table_no: PositiveInt | None = None
    row_no: PositiveInt | None = None


class Subquery(Schema):
    part_no: PositiveInt = 1
    text: str
    intent: Intent
    kb_ids: list[ID]
    constraints: QueryConstraints = Field(default_factory=QueryConstraints)
    clarify_prompt: str | None = None


class EvidenceDecision(Schema):
    part_no: PositiveInt = 1
    outcome: Literal["sufficient", "clarify", "no_evidence", "unsupported", "direct_reply"]
    refs: list[EvidenceRef] = Field(default_factory=list)
    prompt: str | None = None


class AnswerPartTrace(RetrievalMetrics):
    verification_status: str = "skipped"
    verification_elapsed_ms: int = 0
    retry_count: int = 0
    part_no: PositiveInt = 1
    kb_ids: list[ID]
    intent: Intent
    hits: list[RetrievalHit]
    elapsed_ms: int = Field(ge=0)


class PlannedSubquery(Schema):
    text: str = Field(min_length=1, max_length=500)
    intent: Intent
    kb_ids: list[ID] = Field(default_factory=list)
    constraints: QueryConstraints = Field(default_factory=QueryConstraints)
    clarify_prompt: str | None = Field(default=None, max_length=300)


class RouterResult(Schema):
    intent: RouterIntent
    confidence: float = Field(ge=0.0, le=1.0)


class QueryPlanResult(Schema):
    context_relation: ContextRelation = "follow_up"
    subqueries: list[PlannedSubquery] = Field(min_length=1, max_length=3)


class RagAnswerResult(Schema):
    answerable: bool = Field(strict=True)
    answer: str = Field(min_length=1, max_length=4000)
    cited_indices: list[Annotated[int, Field(gt=0, strict=True)]]


class MemorySummaryResult(Schema):
    summary: str = Field(max_length=1000)
