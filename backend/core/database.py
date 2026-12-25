import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from typing import Any

from sqlalchemy import Engine, Select, create_engine, inspect, text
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
    return url.startswith(("sqlite:", "sqlite+"))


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
    with target.begin() as conn:
        inspector = inspect(conn)
        for table, additions in {
            "versions": {
                "applicability": "TEXT NOT NULL DEFAULT ''",
                "state": "TEXT NOT NULL DEFAULT 'published'",
                "policy": "JSON",
                "effective_policy": "JSON",
                "updated_at": "TEXT NOT NULL DEFAULT ''",
            },
            "turns": {"question": "TEXT NOT NULL DEFAULT ''"},
        }.items():
            if not inspector.has_table(table):
                continue
            columns = {col["name"] for col in inspector.get_columns(table)}
            for name, ddl in additions.items():
                if name not in columns:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                    if name == "state" and "is_published" in columns:
                        conn.execute(
                            text("UPDATE versions SET state='retired' WHERE NOT is_published")
                        )
        if "versions" in Base.metadata.tables:
            for index in Base.metadata.tables["versions"].indexes:
                index.create(conn, checkfirst=True)


@contextmanager
def exclusive_instance(target: Engine) -> Iterator[None]:
    """Recovery is global. Hold a separate lock for the entire serving lifetime."""
    if target.dialect.name == "postgresql":
        with target.connect() as conn:
            if not conn.scalar(text("SELECT pg_try_advisory_lock(73542)")):
                raise RuntimeError("Business database already in use")
            conn.commit()
            try:
                yield
            finally:
                # Close physical session so no advisory lock returns to the pool.
                conn.invalidate()
    elif target.url.database in (None, "", ":memory:"):
        yield
    else:
        with closing(sqlite3.connect(target.url.database + ".instance", timeout=0)) as guard:
            try:
                guard.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as exc:
                raise RuntimeError("Business database already in use") from exc
            yield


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
