from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from backend.auth.model import Department
from backend.core.database import (
    build_engine,
    ensure_schema,
    is_sqlite_url,
    lock_for_update,
    resolve_database_url,
)
from backend.infrastructure.checkpointer import (
    is_postgres_checkpointer,
    resolve_checkpointer_url,
)
from scripts.migrate_sqlite_to_pg import migrate


def test_database_url_resolution_and_dialect_helpers() -> None:
    default_url = resolve_database_url("")
    assert default_url.startswith("sqlite:///")
    assert is_sqlite_url(default_url)

    pg_short = resolve_database_url("postgres://u:p@localhost:5432/app")
    assert pg_short == "postgresql+psycopg://u:p@localhost:5432/app"
    assert not is_sqlite_url(pg_short)

    pg_std = resolve_database_url("postgresql://u:p@localhost:5432/app")
    assert pg_std == "postgresql+psycopg://u:p@localhost:5432/app"


def test_lock_for_update_compiles_for_postgres_and_skips_sqlite() -> None:
    sqlite_engine = build_engine("sqlite:///:memory:")
    pg_engine = build_engine("postgresql+psycopg://user:pass@localhost:5432/testdb")
    try:
        base_stmt = select(Department)
        sql_sqlite = str(
            lock_for_update(base_stmt, sqlite_engine).compile(dialect=sqlite.dialect())
        )
        sql_pg = str(lock_for_update(base_stmt, pg_engine).compile(dialect=postgresql.dialect()))
        assert "FOR UPDATE" not in sql_sqlite
        assert "FOR UPDATE" in sql_pg
    finally:
        sqlite_engine.dispose()
        pg_engine.dispose()


def test_checkpointer_url_resolution() -> None:
    assert resolve_checkpointer_url("") == ""
    assert not is_postgres_checkpointer("")
    assert (
        resolve_checkpointer_url("postgresql+psycopg://u:p@db:5432/app")
        == "postgresql://u:p@db:5432/app"
    )
    assert is_postgres_checkpointer("postgres://u:p@db:5432/app")


def test_migrate_script_copies_rows_and_guards_non_empty_target(tmp_path: Path) -> None:
    src_url = f"sqlite:///{tmp_path / 'src.sqlite'}"
    dst_url = f"sqlite:///{tmp_path / 'dst.sqlite'}"

    src_engine = build_engine(src_url)
    try:
        ensure_schema(src_engine)
        with Session(src_engine) as session, session.begin():
            session.add(
                Department(
                    department_id="hr",
                    name="人力资源部",
                    is_open_for_registration=True,
                    display_order=1,
                )
            )
    finally:
        src_engine.dispose()

    counts = migrate(src_url, dst_url)
    assert counts["departments"] == 1

    with pytest.raises(RuntimeError, match="already contains"):
        migrate(src_url, dst_url, truncate=False)

    counts_after = migrate(src_url, dst_url, truncate=True)
    assert counts_after["departments"] == 1
