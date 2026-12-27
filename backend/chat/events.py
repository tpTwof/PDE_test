"""Request-local, non-checkpointed progress for the SSE consumer."""

import asyncio
from contextvars import ContextVar
from typing import Literal

from pydantic import Field, PositiveInt

from backend.core import timing
from backend.core.config import settings
from backend.core.exceptions import Failure
from backend.core.schema import Schema


class TurnStatusEvent(Schema):
    stage: Literal[
        "routing", "retrieving", "reranking", "generating", "checking", "verifying", "committing"
    ]
    state: Literal["running", "retry", "fallback", "refused"] = "running"
    label: str
    part_count: int | None = None
    part_no: PositiveInt | None = None
    attempt: PositiveInt = 1
    reset: bool = False
    reason: str | None = None


class TurnDeltaEvent(Schema):
    part_no: PositiveInt
    attempt: PositiveInt
    seq: PositiveInt
    delta: str = Field(min_length=1, max_length=512)


type Update = TurnStatusEvent | TurnDeltaEvent
channel: ContextVar[asyncio.Queue[Update] | None] = ContextVar("turn_events", default=None)


async def emit(data: Update):
    queue = channel.get()
    if queue is not None:
        try:
            async with asyncio.timeout(settings.stream_timeout):
                await queue.put(data)
                if isinstance(data, TurnDeltaEvent) and data.delta.strip():
                    timing.mark("delta_enqueue", once=True, seq=data.seq)
        except TimeoutError:
            raise Failure(503) from None


async def progress(stage, label, part_no=None, attempt=1, **fields):
    await emit(
        TurnStatusEvent(stage=stage, label=label, part_no=part_no, attempt=attempt, **fields)
    )
