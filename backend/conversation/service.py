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
    RetrievalTraceResponse,
    Turn,
    TurnPageResponse,
    TurnReservation,
)


def config(thread_id: str, checkpoint_id: str | None = None) -> RunnableConfig:
    fields = {"thread_id": thread_id}
    if checkpoint_id:
        fields["checkpoint_id"] = checkpoint_id
    return {"configurable": fields}


def authorize(context: RequestContext, cid: str) -> repo.Thread:
    thread = repo.owned(context.user.user_id, cid, pending=True)
    refs = [EvidenceRef(**ref) for record in repo.records(cid) for ref in record.refs]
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


def assemble(
    context: RequestContext, row: repo.Record, question: str, result: ChatGraphResult
) -> Turn:
    links = repo.links(row.turn_id)
    parts = [
        AnswerPart(
            **p.model_dump(exclude={"refs"}),
            citations=[
                preview_citation(context, link.citation_id).citation
                for link in links
                if link.part_no == p.part_no
            ],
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
        return assemble(context, row, reservation.question, result)


def list_conversations(
    context: RequestContext, limit: int, cursor: str | None
) -> ConversationPageResponse:
    items = []
    with database():
        for thread in repo.threads(context.user.user_id):
            try:
                authorize(context, thread.conversation_id)
            except Failure as err:
                if err.status == 404:
                    continue
                raise
            items.append(Conversation.model_validate(thread))
    page, next_cursor = paginate(items, [c.conversation_id for c in items], limit, cursor)
    return ConversationPageResponse(items=page, next_cursor=next_cursor)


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


class Conversations:
    def __init__(self, graph: CompiledStateGraph) -> None:
        self.graph = graph

    async def get_turn(self, context: RequestContext, turn_id: str) -> Turn:
        row = repo.record(context.user.user_id, turn_id)
        thread = authorize(context, row.conversation_id)
        snapshot = await self.graph.aget_state(config(thread.thread_id, row.checkpoint_id))
        state = snapshot.values
        if state.get("turn_id") != turn_id:
            raise Failure(503)
        result = ChatGraphResult(turn_id=turn_id, parts=state["parts"], traces=state["traces"])
        with database():
            recheck(context)
            authorize(context, row.conversation_id)
            return assemble(context, row, state["messages"][-2].text, result)

    async def get_retrieval_trace(
        self, context: RequestContext, turn_id: str
    ) -> RetrievalTraceResponse:
        row = repo.record(context.user.user_id, turn_id)
        thread = authorize(context, row.conversation_id)
        snapshot = await self.graph.aget_state(config(thread.thread_id, row.checkpoint_id))
        state = snapshot.values
        if state.get("turn_id") != turn_id:
            raise Failure(503)
        with database():
            recheck(context)
            authorize(context, row.conversation_id)
            visible_docs = knowledge.list_visible_documents(context)
            visible_kb_ids = {d.kb_id for d in visible_docs}
            visible_version_ids = {d.version_id for d in visible_docs}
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
        repo.owned(context.user.user_id, cid)
        authorize(context, cid)
        ids = [r.turn_id for r in repo.records(cid) if r.checkpoint_id]
        page, next_cursor = paginate(ids, ids, limit, cursor)
        return TurnPageResponse(
            items=[await self.get_turn(context, i) for i in page], next_cursor=next_cursor
        )

    async def reserve_turn(
        self, context: RequestContext, request: ChatRequest, idempotency_key: str
    ) -> TurnReservation | Turn:
        with database(write=True):
            if request.conversation_id:
                authorize(context, request.conversation_id)
            item = repo.reserve_turn(context.user.user_id, request, idempotency_key)
        if isinstance(item, TurnReservation):
            return item
        return await self.get_turn(context, item.turn_id)

    async def cancel_turn(self, reservation: TurnReservation) -> None:
        if repo.cancel_turn(reservation):
            await self.graph.checkpointer.adelete_thread(reservation.thread_id)

    async def purge(self, thread: repo.Thread) -> None:
        await self.graph.checkpointer.adelete_thread(thread.thread_id)
        repo.purge(thread.conversation_id)

    async def recover(self) -> None:
        for thread in repo.recover():
            await self.purge(thread)

    async def delete(self, context: RequestContext, cid: str) -> None:
        with database(write=True):
            authorize(context, cid)
            thread = repo.mark_deleted(context.user.user_id, cid)
        await self.purge(thread)
