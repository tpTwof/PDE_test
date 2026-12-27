from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse

from backend.auth.router import require_ask
from backend.auth.schema import RequestContext
from backend.conversation.schema import TurnReservation
from backend.conversation.service import active_turn
from backend.core import timing
from backend.core.config import settings
from backend.core.exceptions import Failure
from backend.core.schema import ID

from .ratelimit import audit
from .schema import ChatRequest
from .service import create_turn

router = APIRouter()


@router.post("/turns", operation_id="createTurn")
async def submit(
    request: Request,
    body: ChatRequest,
    idempotency_key: Annotated[ID, Header()],
    context: Annotated[RequestContext, Depends(require_ask)],
    x_chat_stream_version: Annotated[Literal["1", "2"], Header()] = "1",
) -> StreamingResponse:
    timing.mark("auth_end")
    service = request.app.state.conversations
    with timing.span("reserve"):
        try:
            item = await service.reserve_turn(context, body, idempotency_key)
        except Failure as exc:
            if exc.status == 429:
                audit(context.user.user_id, context.request_id, "rate_limited")
            raise

    timing.update(
        turn_id=item.turn_id,
        replay=not isinstance(item, TurnReservation),
        version=x_chat_stream_version,
    )
    started = False

    async def stream() -> AsyncIterator[str]:
        nonlocal started
        started = True
        async with aclosing(
            create_turn(service, context, item, extended=x_chat_stream_version == "2")
        ) as events:
            async for event in events:
                yield f"event: {event.event}\ndata: {event.data.model_dump_json(exclude_none=True)}\n\n"

                # StreamingResponse resumes iteration only after ASGI send returns.
                if event.event == "delta" and event.data.delta.strip():
                    timing.mark(
                        "delta_write",
                        once=True,
                        part_no=event.data.part_no,
                        attempt=event.data.attempt,
                        seq=event.data.seq,
                    )
                elif event.event != "delta":
                    if event.event == "part":
                        timing.mark(
                            "part_result",
                            part_no=event.data.part_no,
                            outcome=event.data.status,
                            degraded=event.data.degraded,
                        )
                    if event.event == "status" and event.data.reset:
                        timing.mark("reset", part_no=event.data.part_no, attempt=event.data.attempt)
                    timing.mark(
                        event.event + "_write",
                        once=True,
                        part_no=getattr(event.data, "part_no", None),
                    )
                    if event.event in ("done", "error"):
                        timing.update(status=event.event)

    class TurnResponse(StreamingResponse):
        async def __call__(self, scope, receive, send):
            # Include response headers and cancellation before the first SSE event.
            with active_turn(item):
                await self._stream_turn(receive, send)

        async def _stream_turn(self, receive, send):
            async def timed_send(message):
                with anyio.fail_after(settings.stream_timeout):
                    await send(message)

            try:
                # Listen even when no token is produced, including ASGI 2.4.
                async with anyio.create_task_group() as group:

                    async def watch():
                        await self.listen_for_disconnect(receive)
                        group.cancel_scope.cancel()

                    group.start_soon(watch)
                    await self.stream_response(timed_send)
                    group.cancel_scope.cancel()
            finally:
                with anyio.CancelScope(shield=True):
                    await self.body_iterator.aclose()
                    if not started and isinstance(item, TurnReservation):
                        await service.cancel_turn(item)

    return TurnResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
