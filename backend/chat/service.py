import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import aclosing
from time import perf_counter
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
from backend.core import timing
from backend.core.config import settings
from backend.core.database import is_sqlite
from backend.core.exceptions import Failure
from backend.core.schema import ErrorResponse, Schema
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.retrieval.cache import token_cache
from backend.knowledge_base.schema import EvidenceRef

from .access import reservation
from .events import TurnDeltaEvent, TurnStatusEvent, channel, progress
from .nodes.answer import schedule_memory_summary
from .ratelimit import audit
from .state import ChatGraphInput


class StreamEvent(Schema):
    event: Literal["start", "status", "delta", "part", "done", "error"]
    data: (
        TurnStatusEvent
        | TurnDeltaEvent
        | TurnStartedEvent
        | AnswerPart
        | TurnCompletedEvent
        | ErrorResponse
    )


def _restore_memory(context, item, state):
    if not state.get("scoped_memory") or not context.can_send_query_externally:
        return None
    cached = conv_repo.load_memory(item.conversation_id, item.checkpoint_id)
    if cached is None and state.get("memory_refs") is not None:
        cached = (
            state.get("memory_summary", ""),
            state.get("summarized_count", 0),
            state["memory_refs"],
        )
    if cached:
        try:
            refs = [EvidenceRef.model_validate(ref) for ref in cached[2]]
            if refs:
                knowledge.verify_access(context, refs, "generate")
        except (ValueError, Failure):
            return None
    return cached


async def run_graph(
    service: conversation.Conversations, context: RequestContext, item: TurnReservation
) -> ChatGraphResult:
    await progress("routing", "正在分析问题")
    payload = ChatGraphInput(
        turn_id=item.turn_id,
        selection=item.selection,
        memory_summary="",
        summarized_count=0,
        memory_refs=[],
        messages=[HumanMessage(content=item.question, additional_kwargs={"turn_id": item.turn_id})],
    )
    if item.checkpoint_id:
        snapshot = await service.graph.aget_state(
            conversation.config(item.thread_id, item.checkpoint_id)
        )
        memory = await asyncio.to_thread(_restore_memory, context, item, snapshot.values)
        if memory is not None:
            payload["memory_summary"], payload["summarized_count"], payload["memory_refs"] = memory
    config = conversation.config(item.thread_id, item.checkpoint_id)
    token = reservation.set(item)
    try:
        async with asyncio.timeout(settings.chat_turn_timeout):
            result = ChatGraphResult.model_validate(
                await service.graph.ainvoke(payload, config, context=context)
            )
    except TimeoutError:
        raise Failure(503, "本轮处理超时，请稍后重试。") from None
    finally:
        reservation.reset(token)
    await progress("committing", "正在确认最终结果")
    return result


async def commit_graph(service, context, item, result) -> tuple[Turn, list[str]]:
    if not is_sqlite:
        await asyncio.to_thread(conv_repo.require_live, item)
    with timing.span("snapshot"):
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
    with anyio.CancelScope(shield=True):
        with timing.span("commit"):
            turn = await anyio.to_thread.run_sync(
                conversation.commit_turn, context, item, result, checkpoint_id, refs
            )
    if any(part.status == "unsupported" for part in turn.parts):
        audit(context.user.user_id, context.request_id, "unsupported")
    schedule_memory_summary(item.conversation_id, item.thread_id, checkpoint_id, context, state)
    return turn, conversation.active_ids(state)


async def _updates(task, queue):
    # Task completion is independent of the queue, even when the last send blocks.
    while not task.done() or not queue.empty():
        if task.done():
            task.result()
        if not queue.empty():
            yield queue.get_nowait()
            continue
        read = asyncio.create_task(queue.get())
        try:
            await asyncio.wait((task, read), return_when=asyncio.FIRST_COMPLETED)
            if read.done():
                yield read.result()
        finally:
            read.cancel()
            with anyio.CancelScope(shield=True):
                await asyncio.gather(read, return_exceptions=True)


async def create_turn(
    service: conversation.Conversations,
    context: RequestContext,
    item: TurnReservation | Turn,
    *,
    extended: bool = False,
) -> AsyncIterator[StreamEvent]:
    started = perf_counter()
    termination = "interrupted"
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
        if isinstance(item, TurnReservation):
            if extended:
                queue = asyncio.Queue(maxsize=32)
                token = channel.set(queue)
                try:
                    task = asyncio.create_task(run_graph(service, context, item))
                finally:
                    channel.reset(token)
                try:
                    last_check = 0.0
                    async with aclosing(_updates(task, queue)) as updates:
                        async for update in updates:
                            name = "delta" if isinstance(update, TurnDeltaEvent) else "status"
                            if (
                                not is_sqlite
                                and name == "delta"
                                and perf_counter() - last_check >= 0.5
                            ):
                                await asyncio.to_thread(conv_repo.require_live, item)
                                last_check = perf_counter()
                            yield StreamEvent(event=name, data=update)
                    result = task.result()
                finally:
                    with anyio.CancelScope(shield=True):
                        if not task.done():
                            task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
            else:
                result = await run_graph(service, context, item)
            turn, active = await commit_graph(service, context, item, result)
        else:
            turn = item
            thread = await asyncio.to_thread(conversation.authorize, context, turn.conversation_id)
            latest = await service.graph.aget_state(
                conversation.config(thread.thread_id, thread.checkpoint_id)
            )
            active = conversation.active_ids(latest.values)
        pending = False
        for part in turn.parts:
            yield StreamEvent(event="part", data=part)
        termination = "done"
        yield StreamEvent(
            event="done",
            data=TurnCompletedEvent(
                turn_id=turn.turn_id, part_count=len(turn.parts), active_clarification_ids=active
            ),
        )
    except Exception as exc:  # noqa: BLE001 - SSE has already started, never expose internals.
        logging.getLogger(__name__).warning(
            "turn failed request_id=%s exception=%s", context.request_id, type(exc).__name__
        )
        timing.update(error=type(exc).__name__)
        termination = "error"
        error = exc if isinstance(exc, Failure) else Failure(503)
        yield StreamEvent(event="error", data=error.response(context.request_id))
    finally:
        if pending:
            with anyio.CancelScope(shield=True):
                await service.cancel_turn(item)
        _, cache_bytes, evictions = token_cache.snapshot()
        logging.getLogger(__name__).info(
            "turn request_id=%s turn_id=%s termination=%s elapsed_ms=%d cache_bytes=%d evictions=%d",
            context.request_id,
            item.turn_id,
            termination,
            (perf_counter() - started) * 1000,
            cache_bytes,
            evictions,
        )
