from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager

import aiosqlite
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from backend.core.config import settings


@asynccontextmanager
async def open_checkpointer(types: Iterable[type]) -> AsyncIterator[AsyncSqliteSaver]:
    serde = JsonPlusSerializer(allowed_msgpack_modules=[(t.__module__, t.__name__) for t in types])
    async with aiosqlite.connect(settings.data_dir / "context.sqlite") as conn:
        saver = AsyncSqliteSaver(conn, serde=serde)
        await saver.setup()
        yield saver
