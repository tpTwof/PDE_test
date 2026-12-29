from sqlalchemy import JSON, BigInteger, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base


class Thread(Base):
    __tablename__ = "conversations"
    conversation_id: Mapped[str] = mapped_column(primary_key=True)
    thread_id: Mapped[str]
    user_id: Mapped[str] = mapped_column(index=True)
    title: Mapped[str]
    updated_at: Mapped[str]
    checkpoint_id: Mapped[str | None]
    is_deleted: Mapped[bool] = mapped_column(default=False)
    __table_args__ = (Index("ix_conversation_page", "user_id", "updated_at", "conversation_id"),)


class MemorySummary(Base):
    __tablename__ = "memory_summaries"
    conversation_id: Mapped[str] = mapped_column(primary_key=True)
    checkpoint_id: Mapped[str]
    summary: Mapped[str]
    summarized_count: Mapped[int]
    source_refs: Mapped[list[dict] | None] = mapped_column(JSON)


class Record(Base):
    __tablename__ = "turns"
    turn_id: Mapped[str] = mapped_column(primary_key=True)
    conversation_id: Mapped[str] = mapped_column(index=True)
    user_id: Mapped[str]
    question: Mapped[str] = mapped_column(default="")
    request_hash: Mapped[str]
    idempotency_key: Mapped[str]
    created_at: Mapped[str]
    checkpoint_id: Mapped[str | None]
    refs: Mapped[list[dict]] = mapped_column(JSON, default=list)
    owner_instance_id: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[int | None] = mapped_column(BigInteger)
    __table_args__ = (
        Index("ix_keys", "user_id", "idempotency_key"),
        Index("ix_turn_page", "conversation_id", "created_at", "turn_id"),
        Index("ix_turn_lease", "checkpoint_id", "lease_expires_at"),
    )


class Link(Base):
    __tablename__ = "citations"
    citation_id: Mapped[str] = mapped_column(primary_key=True)
    turn_id: Mapped[str] = mapped_column(index=True)
    part_no: Mapped[int]
    ref: Mapped[dict] = mapped_column(JSON)


class DeletedKey(Base):
    """Block late retries after a deletion, without retaining any conversation content."""

    __tablename__ = "deleted_keys"
    user_id: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    expires: Mapped[str]


class TurnFeedback(Base):
    __tablename__ = "turn_feedbacks"
    turn_id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(index=True)
    rating: Mapped[str]
    comment: Mapped[str | None] = mapped_column(default=None)
    updated_at: Mapped[str]


class FeedbackItem(Base):
    __tablename__ = "feedback_items"
    feedback_id: Mapped[str] = mapped_column(primary_key=True)
    turn_id: Mapped[str] = mapped_column(index=True)
    kb_id: Mapped[str] = mapped_column(index=True)
    part_no: Mapped[int]
    version_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    summary: Mapped[str | None] = mapped_column(default=None)
    state: Mapped[str] = mapped_column(default="open")
    note: Mapped[str | None] = mapped_column(default=None)
    rating: Mapped[str]
    comment: Mapped[str | None] = mapped_column(default=None)
    revision: Mapped[int] = mapped_column(default=1)
    updated_at: Mapped[str]
    __table_args__ = (UniqueConstraint("turn_id", "kb_id", "part_no", name="uq_feedback_dispatch"),)
