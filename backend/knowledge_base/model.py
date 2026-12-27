from sqlalchemy import JSON, BigInteger, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base


class KnowledgeBaseRow(Base):
    __tablename__ = "knowledge_bases"
    kb_id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    scope: Mapped[str]
    owner_group_id: Mapped[str]
    reviewer_group_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    updated_at: Mapped[str] = mapped_column(default="")


class Version(Base):
    __tablename__ = "versions"
    version_id: Mapped[str] = mapped_column(primary_key=True)
    document_id: Mapped[str]
    kb_id: Mapped[str]
    document_no: Mapped[str]
    title: Mapped[str]
    topic: Mapped[str]
    kind: Mapped[str]
    factory: Mapped[str]
    version: Mapped[str]
    revision: Mapped[int]
    checksum: Mapped[str]
    is_published: Mapped[bool] = mapped_column(default=True)
    readers: Mapped[list[str]] = mapped_column(JSON)
    can_generate_externally: Mapped[bool] = mapped_column(default=False)
    can_embed_externally: Mapped[bool] = mapped_column(default=False)
    applicability: Mapped[str] = mapped_column(default="")
    state: Mapped[str] = mapped_column(default="published")
    policy: Mapped[dict | None] = mapped_column(JSON, default=None)
    effective_policy: Mapped[dict | None] = mapped_column(JSON, default=None)
    updated_at: Mapped[str] = mapped_column(default="")
    __table_args__ = (
        UniqueConstraint("document_id", "version", name="uq_doc_version"),
        Index(
            "uq_document_published",
            "document_id",
            unique=True,
            postgresql_where=text("state = 'published'"),
            sqlite_where=text("state = 'published'"),
        ),
    )


class Fragment(Base):
    __tablename__ = "fragments"
    evidence_id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str]
    location: Mapped[dict] = mapped_column(JSON)
    original: Mapped[str]
    chapter: Mapped[str | None]
    table_no: Mapped[int | None]
    row_no: Mapped[int | None]
    __table_args__ = (Index("ix_fragment_location", "version_id", "table_no", "row_no"),)


class IndexJobRow(Base):
    __tablename__ = "index_jobs"
    job_id: Mapped[str] = mapped_column(primary_key=True)
    request_id: Mapped[str]
    kb_id: Mapped[str] = mapped_column(index=True)
    version_id: Mapped[str] = mapped_column(index=True)
    kind: Mapped[str]
    state: Mapped[str]
    actor_user_id: Mapped[str]
    owner_instance_id: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[int | None] = mapped_column(BigInteger)
    expected_revision: Mapped[int | None] = mapped_column(default=None)
    previous_version_id: Mapped[str | None] = mapped_column(default=None)
    previous_revision: Mapped[int | None] = mapped_column(default=None)
    file_path: Mapped[str | None] = mapped_column(default=None)
    error: Mapped[dict | None] = mapped_column(JSON, default=None)
    created_at: Mapped[str]
    updated_at: Mapped[str]


class AdminIdempotency(Base):
    __tablename__ = "admin_idempotency"
    user_id: Mapped[str] = mapped_column(primary_key=True)
    operation: Mapped[str] = mapped_column(primary_key=True)
    target_id: Mapped[str] = mapped_column(primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(primary_key=True)
    request_hash: Mapped[str]
    job_id: Mapped[str]
    expires_at: Mapped[str]
