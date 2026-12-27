"""Migrate business tables from local SQLite to a target PostgreSQL database.

Usage:
    python -m scripts.migrate_sqlite_to_pg --target postgresql://user:pass@host:5432/db
"""

from __future__ import annotations

import argparse
from pathlib import Path

from sqlalchemy import case, func, inspect, literal, select, text
from sqlalchemy.orm import Session

# Import all ORM models so Base.metadata knows every table.
import backend.auth.model
import backend.chat.ratelimit
import backend.conversation.model
import backend.knowledge_base.model  # noqa: F401
from backend.core.config import settings
from backend.core.database import Base, build_engine, ensure_schema, resolve_database_url


def migrate(source_url: str, target_url: str, *, truncate: bool = False) -> dict[str, int]:
    src_engine = build_engine(source_url)
    dst_engine = build_engine(target_url)
    try:
        ensure_schema(dst_engine)
        counts: dict[str, int] = {}
        with Session(src_engine) as src, Session(dst_engine) as dst, dst.begin():
            source = inspect(src_engine)
            if not source.has_table("turns"):
                raise RuntimeError("Missing source business tables")
            if truncate:
                for table in reversed(Base.metadata.sorted_tables):
                    dst.execute(table.delete())
            for table in Base.metadata.sorted_tables:
                existing = dst.execute(select(func.count()).select_from(table)).scalar_one()
                if existing > 0 and not truncate:
                    raise RuntimeError(
                        f"Target table '{table.name}' already contains {existing} rows. "
                        "Use --truncate to overwrite."
                    )
                if table.name in {"memory_summaries", "chat_quotas"} and not source.has_table(
                    table.name
                ):
                    counts[table.name] = 0
                    continue
                columns = {c["name"] for c in source.get_columns(table.name)}
                defaults = {}
                if table.name == "versions":
                    defaults = {
                        "state": case((table.c.is_published, "published"), else_="retired"),
                        "applicability": literal(""),
                        "updated_at": literal(""),
                        "policy": literal(None),
                        "effective_policy": literal(None),
                    }
                elif table.name == "turns":
                    defaults = {"question": literal("")}
                if table.name in {"turns", "index_jobs"}:
                    defaults.update(owner_instance_id=literal(None), lease_expires_at=literal(None))
                selection = [
                    defaults[col.name].label(col.name)
                    if col.name in defaults and col.name not in columns
                    else col
                    for col in table.c
                ]
                rows = [dict(row._mapping) for row in src.execute(select(*selection)).all()]
                if rows:
                    dst.execute(table.insert(), rows)
                migrated = dst.execute(select(func.count()).select_from(table)).scalar_one()
                if migrated != len(rows):
                    raise RuntimeError(
                        f"Row count mismatch on '{table.name}': expected {len(rows)}, got {migrated}"
                    )
                counts[table.name] = migrated
            if dst_engine.dialect.name == "postgresql":
                dst.execute(text("SELECT 1"))
        return counts
    finally:
        src_engine.dispose()
        dst_engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate SQLite business DB to PostgreSQL.")
    parser.add_argument(
        "--source",
        default=str(settings.data_dir / "business.sqlite"),
        help="Path to source SQLite file or SQLAlchemy URL",
    )
    parser.add_argument("--target", required=True, help="Target PostgreSQL URL")
    parser.add_argument(
        "--truncate",
        action="store_true",
        help="Clear target tables before migrating",
    )
    args = parser.parse_args()
    source_url = args.source if "://" in args.source else f"sqlite:///{Path(args.source)}"
    counts = migrate(source_url, resolve_database_url(args.target), truncate=args.truncate)
    for table_name, count in counts.items():
        print(f"{table_name}: {count} rows migrated", flush=True)


if __name__ == "__main__":
    main()
