"""PostgreSQL task ownership. Database time is authoritative across workers."""

import asyncio
import logging
import time
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from .config import settings
from .database import database

OWNER_ID = uuid4().hex
logger = logging.getLogger(__name__)


def now_seconds(db: Session) -> int:
    if db.get_bind().dialect.name == "postgresql":
        return db.scalar(text("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint"))
    return int(time.time())


def lease_deadline(db: Session) -> int:
    return now_seconds(db) + settings.lease_seconds


def renew():
    """Never revive expired leases, even before another worker collects them."""
    from backend.conversation.service import active_turn_ids
    from backend.knowledge_base.ingestion.jobs import active_job_ids

    for table, key, active, ids in (
        ("turns", "turn_id", "checkpoint_id IS NULL", active_turn_ids()),
        ("index_jobs", "job_id", "state IN ('queued','running')", active_job_ids()),
    ):
        if not ids:
            continue
        with database(write=True) as db:
            db.execute(text("SET LOCAL lock_timeout='2s'"))
            db.execute(
                text(f"""WITH live AS (
                    SELECT {key} FROM {table}
                    WHERE {key} = ANY(:ids) AND owner_instance_id=:owner AND {active}
                    AND lease_expires_at > extract(epoch FROM clock_timestamp())
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE {table}
                SET lease_expires_at = floor(extract(epoch FROM clock_timestamp()))::bigint + :ttl
                WHERE {key} IN (SELECT {key} FROM live)"""),
                {"ids": ids, "owner": OWNER_ID, "ttl": settings.lease_seconds},
            )


async def maintain(stop, action):
    while True:
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.lease_seconds / 3)
            return
        except TimeoutError:
            pass
        try:
            await action()
        except Exception as exc:  # noqa: BLE001 - retry transient outages, never log DSNs
            logger.error("Lease maintenance failed: %s", type(exc).__name__)
