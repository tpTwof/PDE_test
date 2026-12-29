from typing import Annotated, Literal, Self

from pydantic import Field, PositiveInt, StringConstraints, field_validator, model_validator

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


class Selection(Schema):
    clarification_id: ID
    option_id: ID


class ChatRequest(Schema):
    selection: Selection | None = None
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]
    conversation_id: ID | None = None

    @field_validator("conversation_id", "selection")
    @classmethod
    def reject_null(cls, value: str | Selection | None) -> str | Selection:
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
    base_query_id: ID | None = None
    scope_label: str | None = None
    source_refs: list[EvidenceRef] = Field(default_factory=list)
    pinned_versions: dict[str, int] = Field(default_factory=dict)
    local_only: bool = False
    embedding_restricted: bool = False
    plan_invalid: bool = False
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


class ConstraintChange(Schema):
    op: Literal["include", "exclude", "all", "clear"]
    values: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
        | Annotated[int, Field(strict=True, gt=0)]
    ] = Field(default_factory=list)
    candidate_ids: list[ID] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_operation(self) -> Self:
        if self.op in ("all", "clear"):
            if self.values or self.candidate_ids:
                raise ValueError("全部或清空操作不接受值和候选编号")
        elif bool(self.values) == bool(self.candidate_ids):
            raise ValueError("指定或排除时请只提供值或候选编号其中一种")
        return self


class ConstraintChanges(Schema):
    document_no: ConstraintChange | None = None
    version: ConstraintChange | None = None
    factory: ConstraintChange | None = None
    chapter: ConstraintChange | None = None
    stage: ConstraintChange | None = None
    table_no: ConstraintChange | None = None
    row_no: ConstraintChange | None = None


class PlannedSubquery(Schema):
    base_query_id: ID | None
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    intent: Intent
    kb_ids: list[ID] = Field(default_factory=list)
    constraints: ConstraintChanges = Field(default_factory=ConstraintChanges)
    clarify_prompt: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def check_clarification(self) -> Self:
        if self.clarify_prompt is not None and (
            self.intent != "unclear" or not self.clarify_prompt.strip()
        ):
            raise ValueError("仅不明确的子问可提供非空澄清提示")
        return self


class RouterResult(Schema):
    intent: RouterIntent
    confidence: float = Field(ge=0.0, le=1.0)


class QueryPlanResult(Schema):
    subqueries: list[PlannedSubquery] = Field(min_length=1, max_length=3)


class RagAnswerResult(Schema):
    answerable: bool = Field(strict=True)
    answer: str = Field(min_length=1, max_length=4000)

    @field_validator("answer")
    @classmethod
    def non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Blank answer")
        return value

    cited_indices: list[Annotated[int, Field(gt=0, strict=True)]]


class MemorySummaryResult(Schema):
    summary: str = Field(max_length=1000)
