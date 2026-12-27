import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager

import aiosqlite
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from backend.core.config import settings


def resolve_checkpointer_url(url: str | None = None) -> str:
    raw = (url if url is not None else settings.checkpointer_url).strip()
    if not raw:
        return ""
    if raw.startswith("postgresql+psycopg://"):
        return "postgresql://" + raw[len("postgresql+psycopg://") :]
    if raw.startswith("postgres://"):
        return "postgresql://" + raw[len("postgres://") :]
    return raw


def is_postgres_checkpointer(url: str | None = None) -> bool:
    resolved = resolve_checkpointer_url(url)
    return resolved.startswith("postgresql://")


@asynccontextmanager
async def open_checkpointer(
    types: Iterable[type], *, url: str | None = None
) -> AsyncIterator[BaseCheckpointSaver]:
    serde = JsonPlusSerializer(allowed_msgpack_modules=[(t.__module__, t.__name__) for t in types])
    resolved = resolve_checkpointer_url(url)
    if is_postgres_checkpointer(resolved):
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        from backend.chat.access import check_lease

        class LeasedSaver(AsyncPostgresSaver):
            async def aput(self, *args, **kwargs):
                await asyncio.to_thread(check_lease)
                return await super().aput(*args, **kwargs)

            async def aput_writes(self, *args, **kwargs):
                await asyncio.to_thread(check_lease)
                return await super().aput_writes(*args, **kwargs)

        async with LeasedSaver.from_conn_string(resolved, serde=serde) as saver:
            # setup includes non-transactional migrations. Serialize them on the saver connection.
            await saver.conn.execute("SELECT pg_advisory_lock(73545)")
            try:
                await saver.setup()
            finally:
                await saver.conn.execute("SELECT pg_advisory_unlock(73545)")
            await saver.conn.execute("SET lock_timeout='3s'")
            yield saver
        return
    async with aiosqlite.connect(settings.data_dir / "context.sqlite") as conn:
        saver = AsyncSqliteSaver(conn, serde=serde)
        await saver.setup()
        yield saver
