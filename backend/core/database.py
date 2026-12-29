import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from threading import Lock
from typing import Any

from sqlalchemy import Engine, Select, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session

from .config import settings
from .exceptions import Failure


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
# SQLite has a single writer. Queue locally before taking pool connections so
# competing BEGIN IMMEDIATE calls cannot starve the readers or time each other out.
_sqlite_writer = Lock()
_current: ContextVar[Session | None] = ContextVar("transaction", default=None)


def lock_for_update(stmt: Select[Any], bind: Engine | None = None) -> Select[Any]:
    target = bind or engine
    if target.dialect.name == "sqlite":
        return stmt
    return stmt.with_for_update()


def ensure_schema(bind: Engine | None = None) -> None:
    target = bind or engine
    with target.begin() as conn:
        if target.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(73544)"))
        Base.metadata.create_all(conn)
        leases = {"owner_instance_id": "VARCHAR(64)", "lease_expires_at": "BIGINT"}
        inspector = inspect(conn)
        for table, additions in {
            "versions": {
                "applicability": "TEXT NOT NULL DEFAULT ''",
                "state": "TEXT NOT NULL DEFAULT 'published'",
                "policy": "JSON",
                "effective_policy": "JSON",
                "updated_at": "TEXT NOT NULL DEFAULT ''",
            },
            "turns": {"question": "TEXT NOT NULL DEFAULT ''", **leases},
            "index_jobs": leases,
            "memory_summaries": {"source_refs": "JSON"},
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
        for table in ("versions", "turns", "conversations", "index_jobs"):
            if table in Base.metadata.tables:
                for index in Base.metadata.tables[table].indexes:
                    index.create(conn, checkfirst=True)


_guard_pid: int | None = None
_guard_started = None


def check_owner(session: Session):
    if _guard_pid is None:
        return
    valid = session.scalar(
        text("""SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory'
        AND pid=:pid AND EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid=:pid AND backend_start=:started)
        AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
        AND classid=0 AND objid=73542 AND objsubid=1 AND granted)"""),
        {"pid": _guard_pid, "started": _guard_started},
    )
    if not valid:
        raise Failure(503)


@contextmanager
def exclusive_instance(target: Engine, *, shared: bool = False) -> Iterator[None]:
    """Legacy deployments stay exclusive. Leased PG workers share the same lock key."""
    global _guard_pid, _guard_started
    if target.dialect.name == "postgresql":
        with target.connect() as conn:
            lock = "pg_try_advisory_lock_shared" if shared else "pg_try_advisory_lock"
            if not conn.scalar(text(f"SELECT {lock}(73542)")):
                raise RuntimeError("Business database already in use")
            try:
                pid, started = conn.execute(
                    text(
                        "SELECT pid, backend_start FROM pg_stat_activity WHERE pid=pg_backend_pid()"
                    )
                ).one()
                conn.commit()
                if target is engine:
                    _guard_pid, _guard_started = pid, started
                yield
            finally:
                if target is engine:
                    _guard_pid = -1
                conn.invalidate()
    elif target.url.database in (None, "", ":memory:"):
        yield
    else:
        # Lifespan opens and closes this idle lock on separate worker threads.
        with closing(
            sqlite3.connect(target.url.database + ".instance", timeout=0, check_same_thread=False)
        ) as guard:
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
    with (
        _sqlite_writer if write and is_sqlite else nullcontext(),
        Session(engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        token = _current.set(session)
        try:
            if is_sqlite:
                session.execute(text("BEGIN IMMEDIATE" if write else "BEGIN"))
            elif write:
                check_owner(session)
            yield session
            if write and not is_sqlite:
                session.flush()
                check_owner(session)
        finally:
            _current.reset(token)
