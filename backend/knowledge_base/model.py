from sqlalchemy import JSON, Index
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base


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


class Fragment(Base):
    __tablename__ = "fragments"
    evidence_id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str]
    location: Mapped[dict] = mapped_column(JSON)
    original: Mapped[str]
    chapter: Mapped[str | None]
    table_no: Mapped[int | None]
    row_no: Mapped[int | None]
    stage: Mapped[str | None]
    __table_args__ = (Index("ix_fragment_location", "version_id", "table_no", "row_no"),)
