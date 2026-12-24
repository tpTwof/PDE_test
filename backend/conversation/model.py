from sqlalchemy import JSON, Index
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


class Record(Base):
    __tablename__ = "turns"
    turn_id: Mapped[str] = mapped_column(primary_key=True)
    conversation_id: Mapped[str] = mapped_column(index=True)
    user_id: Mapped[str]
    request_hash: Mapped[str]
    idempotency_key: Mapped[str]
    created_at: Mapped[str]
    checkpoint_id: Mapped[str | None]
    refs: Mapped[list[dict]] = mapped_column(JSON, default=list)
    __table_args__ = (Index("ix_keys", "user_id", "idempotency_key"),)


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
