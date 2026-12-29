import asyncio
from contextlib import contextmanager
from threading import Lock

from anyio import to_thread
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph

from backend.auth.schema import RequestContext
from backend.auth.service import recheck
from backend.chat.schema import ChatRequest
from backend.core.database import database
from backend.core.exceptions import Failure
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.schema import DocumentInfo, EvidenceRef

from . import repository as repo
from .schema import (
    AnswerPart,
    ChatGraphResult,
    Citation,
    CitationPreview,
    Conversation,
    ConversationPageResponse,
    FeedbackItemPageResponse,
    FeedbackItemResponse,
    ResolveFeedbackRequest,
    RetrievalTraceResponse,
    SubmitFeedbackRequest,
    Turn,
    TurnPageResponse,
    TurnReservation,
)

_active_lock = Lock()
_active_turns: set[str] = set()


@contextmanager
def active_turn(item: TurnReservation | Turn):
    """Only live SSE responses renew reservations. Replays have no lease."""
    if not isinstance(item, TurnReservation):
        yield
        return
    with _active_lock:
        _active_turns.add(item.turn_id)
    try:
        yield
    finally:
        with _active_lock:
            _active_turns.discard(item.turn_id)


def active_turn_ids() -> list[str]:
    with _active_lock:
        return list(_active_turns)


def config(thread_id: str, checkpoint_id: str | None = None) -> RunnableConfig:
    fields = {"thread_id": thread_id}
    if checkpoint_id:
        fields["checkpoint_id"] = checkpoint_id
    return {"configurable": fields}


def authorize(context: RequestContext, cid: str) -> repo.Thread:
    thread = repo.owned(context.user.user_id, cid, pending=True)
    refs = repo.history_refs([cid])[cid]
    knowledge.verify_access(context, refs, "read")
    return thread


def preview_citation(context: RequestContext, citation_id: str) -> CitationPreview:
    with database():
        link = repo.link(citation_id)
        row = repo.record(context.user.user_id, link.turn_id)
        authorize(context, row.conversation_id)
        doc, evidence = knowledge.read_evidence(context, EvidenceRef(**link.ref))
        citation = Citation(
            **doc.model_dump(include=set(DocumentInfo.model_fields)),
            citation_id=citation_id,
            location=evidence.location,
        )
        return CitationPreview(citation=citation, original=evidence.original)


def _citations(
    context: RequestContext, turn_ids: list[str]
) -> dict[tuple[str, int], list[Citation]]:
    links = repo.links(turn_ids)
    refs = [EvidenceRef(**link.ref) for link in links]
    metadata = knowledge.citation_metadata(context, refs)
    result: dict[tuple[str, int], list[Citation]] = {}
    for link, ref in zip(links, refs, strict=True):
        doc, location = metadata[ref.evidence_id]
        result.setdefault((link.turn_id, link.part_no), []).append(
            Citation(
                **doc.model_dump(include=set(DocumentInfo.model_fields)),
                citation_id=link.citation_id,
                location=location,
            )
        )
    return result


def assemble(
    citations: dict[tuple[str, int], list[Citation]],
    row: repo.Record,
    question: str,
    result: ChatGraphResult,
) -> Turn:
    parts = [
        AnswerPart(
            **p.model_dump(exclude={"refs"}),
            citations=citations.get((row.turn_id, p.part_no), []),
        )
        for p in result.parts
    ]
    return Turn(
        turn_id=row.turn_id,
        conversation_id=row.conversation_id,
        created_at=row.created_at,
        question=question,
        parts=parts,
    )


def commit_turn(
    context: RequestContext,
    reservation: TurnReservation,
    result: ChatGraphResult,
    checkpoint_id: str,
    refs: list[EvidenceRef],
) -> Turn:
    with database(write=True):
        recheck(context)
        authorize(context, reservation.conversation_id)
        knowledge.verify_access(context, refs, "read")
        row = repo.save_turn(reservation, result, checkpoint_id, refs)
        return assemble(_citations(context, [row.turn_id]), row, reservation.question, result)


def list_conversations(
    context: RequestContext, limit: int, cursor: str | None
) -> ConversationPageResponse:
    items = []
    uid = context.user.user_id
    after = None
    with database():
        if cursor:
            try:
                after = authorize(context, cursor)
                if not after.checkpoint_id:
                    raise Failure(422)
            except Failure as err:
                if err.status == 404:
                    raise Failure(422) from err
                raise
        size = max(limit + 1, 32)
        while batch := repo.threads(uid, after, size):
            refs = repo.history_refs([t.conversation_id for t in batch])
            visible = knowledge.allowed_groups(context, refs, "read")
            for thread in batch:
                if thread.conversation_id not in visible:
                    continue
                if len(items) == limit:
                    return ConversationPageResponse(
                        items=items, next_cursor=items[-1].conversation_id
                    )
                items.append(Conversation.model_validate(thread))
            if len(batch) < size:
                break
            after = batch[-1]
    return ConversationPageResponse(items=items, next_cursor=None)


def paginate[T](
    items: list[T], keys: list[str], limit: int, cursor: str | None
) -> tuple[list[T], str | None]:
    if cursor and cursor not in keys:
        raise Failure(422)
    start = keys.index(cursor) + 1 if cursor else 0
    end = start + limit
    return items[start:end], keys[end - 1] if end < len(items) else None


def rename(context: RequestContext, cid: str, title: str) -> Conversation:
    with database(write=True):
        authorize(context, cid)
        return repo.rename(context.user.user_id, cid, title)


def _authorized_record(context: RequestContext, turn_id: str):
    with database():
        row = repo.record(context.user.user_id, turn_id)
        return row, authorize(context, row.conversation_id)


def _assemble_page(context, cid, entries):
    with database():
        recheck(context)
        authorize(context, cid)
        citations = _citations(context, [entry[0].turn_id for entry in entries])
        return [assemble(citations, *entry) for entry in entries]


def _turn_entry(row, state):
    if state.get("turn_id") != row.turn_id:
        raise Failure(503)
    result = ChatGraphResult(turn_id=row.turn_id, parts=state["parts"], traces=state["traces"])
    question = row.question or (
        state["messages"][-2].text if len(state.get("messages", [])) >= 2 else ""
    )
    return row, question, result


def active_ids(state: dict) -> list[str]:
    if not state.get("scoped_memory"):
        return []
    return [c["id"] for c in state.get("clarification_contexts", [])]


class Conversations:
    def __init__(self, graph: CompiledStateGraph) -> None:
        self.graph = graph

    async def get_turn(self, context: RequestContext, turn_id: str) -> Turn:
        row, thread = await asyncio.to_thread(_authorized_record, context, turn_id)
        snapshot = await self.graph.aget_state(config(thread.thread_id, row.checkpoint_id))
        entry = _turn_entry(row, snapshot.values)
        return (await asyncio.to_thread(_assemble_page, context, row.conversation_id, [entry]))[0]

    async def get_retrieval_trace(
        self, context: RequestContext, turn_id: str
    ) -> RetrievalTraceResponse:
        row, thread = await asyncio.to_thread(_authorized_record, context, turn_id)
        snapshot = await self.graph.aget_state(config(thread.thread_id, row.checkpoint_id))
        state = snapshot.values
        if state.get("turn_id") != turn_id:
            raise Failure(503)

        def visibility():
            with database():
                recheck(context)
                authorize(context, row.conversation_id)
                docs = knowledge.list_visible_documents(context)
                return {d.kb_id for d in docs}, {d.version_id for d in docs}

        visible_kb_ids, visible_version_ids = await asyncio.to_thread(visibility)
        filtered_parts = []
        for trace in state.get("traces", []):
            filtered_parts.append(
                trace.model_copy(
                    update={
                        "kb_ids": [kb for kb in trace.kb_ids if kb in visible_kb_ids],
                        "hits": [h for h in trace.hits if h.version_id in visible_version_ids],
                    }
                )
            )
        if not filtered_parts:
            raise Failure(503)
        return RetrievalTraceResponse(turn_id=turn_id, parts=filtered_parts)

    async def list_turns(
        self, context: RequestContext, cid: str, limit: int, cursor: str | None
    ) -> TurnPageResponse:
        def read_page():
            with database():
                thread = authorize(context, cid)
                if not thread.checkpoint_id:
                    raise Failure(404)
                rows = repo.page_records(cid, cursor, limit + 1)
                return (
                    thread.thread_id,
                    thread.checkpoint_id,
                    rows[:limit],
                    rows[limit - 1].turn_id if len(rows) > limit else None,
                )

        thread_id, latest, page, next_cursor = await asyncio.to_thread(read_page)
        entries = []
        active = None
        for row in page:
            snapshot = await self.graph.aget_state(config(thread_id, row.checkpoint_id))
            entries.append(_turn_entry(row, snapshot.values))
            if row.checkpoint_id == latest:
                active = active_ids(snapshot.values)
        if active is None:
            active = active_ids((await self.graph.aget_state(config(thread_id, latest))).values)
        items = await asyncio.to_thread(_assemble_page, context, cid, entries)
        return TurnPageResponse(
            items=items, next_cursor=next_cursor, active_clarification_ids=active
        )

    async def reserve_turn(
        self, context: RequestContext, request: ChatRequest, idempotency_key: str
    ) -> TurnReservation | Turn:
        # Fetch the immutable committed checkpoint outside the write transaction.
        # Recheck the pointer under the thread lock, after the replay fast path.
        if request.selection:
            if not request.conversation_id:
                raise Failure(409)
            current = await asyncio.to_thread(authorize, context, request.conversation_id)
            if not current.checkpoint_id:
                raise Failure(409)
            snapshot = await self.graph.aget_state(config(current.thread_id, current.checkpoint_id))

        def check_selection(thread):
            from backend.chat.nodes.intent import validate_selection

            if current.checkpoint_id != thread.checkpoint_id:
                raise Failure(409)
            try:
                validate_selection(snapshot.values, request.selection, context)
            except ValueError:
                raise Failure(409) from None

        def reserve():
            with database(write=True):
                recheck(context)
                if request.conversation_id:
                    authorize(context, request.conversation_id)
                return repo.reserve_turn(
                    context.user.user_id, request, idempotency_key, check_selection=check_selection
                )

        # A cancellation must not abandon an in-flight reservation.
        item = await to_thread.run_sync(reserve)
        if isinstance(item, TurnReservation):
            return item
        return await self.get_turn(context, item.turn_id)

    async def cancel_turn(self, reservation: TurnReservation) -> None:
        if await to_thread.run_sync(repo.cancel_turn, reservation):
            await self.graph.checkpointer.adelete_thread(reservation.thread_id)

    async def purge(self, thread: repo.Thread) -> None:
        await self.graph.checkpointer.adelete_thread(thread.thread_id)
        await to_thread.run_sync(repo.purge, thread.conversation_id)

    async def recover(self) -> None:
        for thread in await to_thread.run_sync(repo.recover):
            await self.purge(thread)

    async def delete(self, context: RequestContext, cid: str) -> None:
        def mark():
            with database(write=True):
                recheck(context)
                authorize(context, cid)
                return repo.mark_deleted(context.user.user_id, cid)

        await self.purge(await to_thread.run_sync(mark))

    async def submit_feedback(
        self, context: RequestContext, turn_id: str, body: SubmitFeedbackRequest
    ) -> None:
        turn = await self.get_turn(context, turn_id)
        per_part_kbs: list[tuple[int, str, list[str], str]] = []
        distinct_kbs: set[str] = set()
        for part in turn.parts:
            by_kb: dict[str, list[str]] = {}
            for cit in part.citations:
                by_kb.setdefault(cit.kb_id, [])
                if cit.version_id not in by_kb[cit.kb_id]:
                    by_kb[cit.kb_id].append(cit.version_id)
            for kb_id, vids in by_kb.items():
                distinct_kbs.add(kb_id)
                per_part_kbs.append((part.part_no, kb_id, vids, part.text))

        is_single_kb = len(distinct_kbs) == 1
        dispatches: list[tuple[str, int, list[str], str | None, str | None]] = []
        for part_no, kb_id, vids, text in per_part_kbs:
            summary = text.strip()[:200] or None
            item_comment = body.comment if is_single_kb else None
            dispatches.append((kb_id, part_no, vids, summary, item_comment))

        await to_thread.run_sync(
            repo.upsert_turn_feedback,
            context.user.user_id,
            turn_id,
            body.rating,
            body.comment,
            dispatches,
        )


def _to_feedback_response(context: RequestContext, item: repo.FeedbackItem) -> FeedbackItemResponse:
    readable_vids = knowledge.filter_readable_version_ids(
        context, item.kb_id, list(item.version_ids or [])
    )
    return FeedbackItemResponse(
        feedback_id=item.feedback_id,
        revision=item.revision,
        kb_id=item.kb_id,
        part_no=item.part_no,
        version_ids=readable_vids,
        summary=item.summary,
        state=item.state,
        note=item.note,
        rating=item.rating,
        comment=item.comment,
        updated_at=item.updated_at,
    )


def list_feedback(
    context: RequestContext, kb_id: str, limit: int, cursor: str | None
) -> FeedbackItemPageResponse:
    knowledge.require_manage_kb(context, kb_id)
    rows = repo.list_feedback_items(kb_id)
    items = [_to_feedback_response(context, row) for row in rows]
    page, next_cursor = paginate(items, [i.feedback_id for i in items], limit, cursor)
    return FeedbackItemPageResponse(items=page, next_cursor=next_cursor)


def resolve_feedback(
    context: RequestContext, feedback_id: str, revision: int, body: ResolveFeedbackRequest
) -> FeedbackItemResponse:
    existing = repo.get_feedback_item(feedback_id)
    if not existing:
        raise Failure(404)
    knowledge.require_manage_kb(context, existing.kb_id)
    updated = repo.resolve_feedback_item(feedback_id, revision, body.state, body.note)
    return _to_feedback_response(context, updated)
