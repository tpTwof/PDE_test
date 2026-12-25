from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from sqlalchemy import Engine, Select, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session

from .config import settings


class Base(DeclarativeBase):
    pass


def resolve_database_url(url: str | None = None) -> str:
    raw = (url if url is not None else settings.database_url).strip()
    if not raw:
        return f"sqlite:///{settings.data_dir / 'business.sqlite'}"
    if raw.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://") :]
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://") :]
    return raw


def is_sqlite_url(url: str) -> bool:
    return url.startswith("sqlite:")


def build_engine(url: str | None = None) -> Engine:
    resolved = resolve_database_url(url)
    if is_sqlite_url(resolved):
        return create_engine(resolved, connect_args={"check_same_thread": False})
    return create_engine(resolved, pool_pre_ping=True)


database_url = resolve_database_url()
is_sqlite = is_sqlite_url(database_url)
engine = build_engine(database_url)
_current: ContextVar[Session | None] = ContextVar("transaction", default=None)


def lock_for_update(stmt: Select[Any], bind: Engine | None = None) -> Select[Any]:
    target = bind or engine
    if target.dialect.name == "sqlite":
        return stmt
    return stmt.with_for_update()


def ensure_schema(bind: Engine | None = None) -> None:
    target = bind or engine
    Base.metadata.create_all(target)
    if target.dialect.name == "sqlite":
        with target.begin() as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table'")
                ).fetchall()
            }
            if "versions" in tables:
                cols = {
                    row[1] for row in conn.execute(text("PRAGMA table_info(versions)")).fetchall()
                }
                additions = [
                    ("applicability", "TEXT NOT NULL DEFAULT ''"),
                    ("state", "TEXT NOT NULL DEFAULT 'published'"),
                    ("policy", "JSON"),
                    ("effective_policy", "JSON"),
                    ("updated_at", "TEXT NOT NULL DEFAULT ''"),
                ]
                for col, ddl in additions:
                    if col not in cols:
                        conn.execute(text(f"ALTER TABLE versions ADD COLUMN {col} {ddl}"))


@contextmanager
def database(*, write: bool = False) -> Iterator[Session]:
    active = _current.get()
    if active is not None:
        yield active
        return
    with Session(engine, expire_on_commit=False) as session, session.begin():
        token = _current.set(session)
        try:
            if is_sqlite:
                session.execute(text("BEGIN IMMEDIATE" if write else "BEGIN"))
            yield session
        finally:
            _current.reset(token)
