from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, PositiveInt, StringConstraints, model_validator

from backend.chat.schema import AnswerPartTrace
from backend.core.schema import ID, Schema
from backend.knowledge_base.schema import (
    Degradation,
    DocumentInfo,
    EvidenceLocation,
    EvidenceRef,
    Mode,
)


class TurnReservation(Schema):
    user_id: ID
    conversation_id: ID
    turn_id: ID
    question: str
    idempotency_key: ID
    thread_id: ID
    checkpoint_id: ID | None


class Citation(DocumentInfo):
    citation_id: ID
    location: EvidenceLocation


class CitationPreview(Schema):
    citation: Citation
    original: str = Field(min_length=1, max_length=50000)


class Part(Schema):
    part_no: PositiveInt = 1
    status: Literal["answered", "clarify", "no_evidence", "unsupported", "evidence_only"]
    text: str = Field(min_length=1, max_length=10000)
    choices: list[Annotated[str, StringConstraints(min_length=1, max_length=200)]] | None = Field(
        default=None, min_length=1
    )
    mode: Mode = "none"
    degraded: list[Degradation] = Field(default_factory=list)


class DraftAnswerPart(Part):
    refs: list[EvidenceRef] = Field(default_factory=list)


class AnswerPart(Part):
    citations: list[Citation]

    @model_validator(mode="after")
    def check_references(self) -> "AnswerPart":
        if bool(self.citations) != (self.status in ("answered", "evidence_only")):
            raise ValueError("答案与引用不一致")
        if self.choices and self.status != "clarify":
            raise ValueError("只有澄清可提供选项")
        return self


class ChatGraphResult(Schema):
    turn_id: ID
    parts: list[DraftAnswerPart] = Field(min_length=1)
    traces: list[AnswerPartTrace]


class Turn(Schema):
    turn_id: ID
    conversation_id: ID
    question: str
    parts: list[AnswerPart] = Field(min_length=1)
    created_at: datetime


class RenameConversationRequest(Schema):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class Conversation(Schema):
    conversation_id: ID
    title: str
    updated_at: datetime


class ConversationPageResponse(Schema):
    items: list[Conversation]
    next_cursor: str | None = None


class TurnPageResponse(Schema):
    items: list[Turn]
    next_cursor: str | None = None


class TurnStartedEvent(Schema):
    request_id: ID
    conversation_id: ID
    turn_id: ID


class TurnCompletedEvent(Schema):
    turn_id: ID
    part_count: PositiveInt


class RetrievalTraceResponse(Schema):
    turn_id: ID
    parts: list[AnswerPartTrace] = Field(min_length=1)
