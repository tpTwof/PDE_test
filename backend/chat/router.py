from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse

from backend.auth.router import require_ask
from backend.auth.schema import RequestContext
from backend.core.schema import ID

from .schema import ChatRequest
from .service import create_turn

router = APIRouter()


@router.post("/turns", operation_id="createTurn")
async def submit(
    request: Request,
    body: ChatRequest,
    idempotency_key: Annotated[ID, Header()],
    context: Annotated[RequestContext, Depends(require_ask)],
) -> StreamingResponse:
    service = request.app.state.conversations
    item = await service.reserve_turn(context, body, idempotency_key)

    async def stream() -> AsyncIterator[str]:
        async with aclosing(create_turn(service, context, item)) as events:
            async for event in events:
                yield f"event: {event.event}\ndata: {event.data.model_dump_json(exclude_none=True)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
