import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Literal

import anyio
from langchain_core.messages import HumanMessage

from backend.auth.schema import RequestContext
from backend.conversation import repository as conv_repo
from backend.conversation import service as conversation
from backend.conversation.schema import (
    AnswerPart,
    ChatGraphResult,
    Turn,
    TurnCompletedEvent,
    TurnReservation,
    TurnStartedEvent,
)
from backend.core.exceptions import Failure
from backend.core.schema import ErrorResponse, Schema

from .nodes.answer import schedule_memory_summary
from .state import ChatGraphInput


class StreamEvent(Schema):
    event: Literal["start", "part", "done", "error"]
    data: TurnStartedEvent | AnswerPart | TurnCompletedEvent | ErrorResponse


async def run_graph(
    service: conversation.Conversations, context: RequestContext, item: TurnReservation
) -> Turn:
    payload = ChatGraphInput(
        turn_id=item.turn_id,
        messages=[HumanMessage(content=item.question, additional_kwargs={"turn_id": item.turn_id})],
    )
    if item.checkpoint_id:
        memory = await asyncio.to_thread(
            conv_repo.load_memory, item.conversation_id, item.checkpoint_id
        )
        if memory is not None:
            payload["memory_summary"], payload["summarized_count"] = memory
            payload["scoped_memory"] = True
    config = conversation.config(item.thread_id, item.checkpoint_id)
    result = ChatGraphResult.model_validate(
        await service.graph.ainvoke(payload, config, context=context)
    )
    snapshot = await service.graph.aget_state(conversation.config(item.thread_id))
    state = snapshot.values
    if snapshot.next or state.get("turn_id") != item.turn_id:
        raise Failure(503)
    if result.turn_id != item.turn_id or result.parts != state["parts"]:
        raise Failure(503)
    decision_refs = {d.part_no: d.refs for d in state["decisions"]}
    for part in result.parts:
        allowed = decision_refs.get(part.part_no, [])
        if any(ref not in allowed for ref in part.refs):
            raise Failure(503)
    refs = []
    seen = set()
    for decision in state["decisions"]:
        for ref in decision.refs:
            key = (ref.evidence_id, ref.version_id, ref.revision)
            if key not in seen:
                seen.add(key)
                refs.append(ref)
    checkpoint_id = snapshot.config["configurable"]["checkpoint_id"]
    turn = await anyio.to_thread.run_sync(
        conversation.commit_turn, context, item, result, checkpoint_id, refs
    )
    schedule_memory_summary(item.conversation_id, item.thread_id, checkpoint_id, context, state)
    return turn


async def create_turn(
    service: conversation.Conversations, context: RequestContext, item: TurnReservation | Turn
) -> AsyncIterator[StreamEvent]:
    pending = isinstance(item, TurnReservation)
    try:
        yield StreamEvent(
            event="start",
            data=TurnStartedEvent(
                request_id=context.request_id,
                conversation_id=item.conversation_id,
                turn_id=item.turn_id,
            ),
        )
        turn = (
            await run_graph(service, context, item) if isinstance(item, TurnReservation) else item
        )
        pending = False
        for part in turn.parts:
            yield StreamEvent(event="part", data=part)
        yield StreamEvent(
            event="done", data=TurnCompletedEvent(turn_id=turn.turn_id, part_count=len(turn.parts))
        )
    except Exception as exc:  # noqa: BLE001 - SSE has already started, never expose internals.
        logging.getLogger(__name__).warning(
            "turn failed request_id=%s exception=%s", context.request_id, type(exc).__name__
        )
        error = exc if isinstance(exc, Failure) else Failure(503)
        yield StreamEvent(event="error", data=error.response(context.request_id))
    finally:
        if pending:
            with anyio.CancelScope(shield=True):
                await service.cancel_turn(item)
