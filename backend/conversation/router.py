from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request

from backend.auth.router import require_ask, require_maintain, require_trace
from backend.auth.schema import RequestContext
from backend.core.schema import ID

from . import service
from .schema import (
    CitationPreview,
    Conversation,
    ConversationPageResponse,
    FeedbackItemPageResponse,
    FeedbackItemResponse,
    RenameConversationRequest,
    ResolveFeedbackRequest,
    RetrievalTraceResponse,
    SubmitFeedbackRequest,
    Turn,
    TurnPageResponse,
)

router = APIRouter()
Context = Annotated[RequestContext, Depends(require_ask)]
TraceContext = Annotated[RequestContext, Depends(require_trace)]
MaintainContext = Annotated[RequestContext, Depends(require_maintain)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(min_length=1, max_length=1024)]


@router.get("/turns/{turn_id}", operation_id="getTurn", response_model_exclude_none=True)
async def get_turn(request: Request, context: Context, turn_id: ID) -> Turn:
    return await request.app.state.conversations.get_turn(context, turn_id)


@router.get("/turns/{turn_id}/trace", operation_id="getTrace", response_model_exclude_none=True)
async def get_trace(request: Request, context: TraceContext, turn_id: ID) -> RetrievalTraceResponse:
    return await request.app.state.conversations.get_retrieval_trace(context, turn_id)


@router.get(
    "/citations/{citation_id}", operation_id="getCitation", response_model_exclude_none=True
)
def get_citation(context: Context, citation_id: ID) -> CitationPreview:
    return service.preview_citation(context, citation_id)


@router.get("/conversations", operation_id="listConversations", response_model_exclude_none=True)
def list_conversations(
    context: Context, limit: Limit = 20, cursor: Cursor = None
) -> ConversationPageResponse:
    return service.list_conversations(context, limit, cursor)


@router.get(
    "/conversations/{conversation_id}/turns",
    operation_id="listTurns",
    response_model_exclude_none=True,
)
async def list_turns(
    request: Request,
    context: Context,
    conversation_id: ID,
    limit: Limit = 20,
    cursor: Cursor = None,
) -> TurnPageResponse:
    return await request.app.state.conversations.list_turns(context, conversation_id, limit, cursor)


@router.patch("/conversations/{conversation_id}", operation_id="renameConversation")
def rename_conversation(
    context: Context, conversation_id: ID, body: RenameConversationRequest
) -> Conversation:
    return service.rename(context, conversation_id, body.title)


@router.delete(
    "/conversations/{conversation_id}", operation_id="deleteConversation", status_code=204
)
async def delete_conversation(request: Request, context: Context, conversation_id: ID) -> None:
    await request.app.state.conversations.delete(context, conversation_id)


@router.put("/turns/{turn_id}/feedback", operation_id="submitFeedback", status_code=204)
async def submit_feedback(
    request: Request, context: Context, turn_id: ID, body: SubmitFeedbackRequest
) -> None:
    await request.app.state.conversations.submit_feedback(context, turn_id, body)


@router.get(
    "/admin/feedback",
    operation_id="listFeedback",
    response_model=FeedbackItemPageResponse,
    response_model_exclude_none=True,
)
def list_feedback(
    context: MaintainContext,
    kb_id: Annotated[str, Query(min_length=1, max_length=128)],
    limit: Limit = 20,
    cursor: Cursor = None,
) -> FeedbackItemPageResponse:
    return service.list_feedback(context, kb_id, limit, cursor)


@router.patch(
    "/admin/feedback/{feedback_id}",
    operation_id="resolveFeedback",
    response_model=FeedbackItemResponse,
    response_model_exclude_none=True,
)
def resolve_feedback(
    feedback_id: ID,
    body: ResolveFeedbackRequest,
    context: MaintainContext,
    revision: Annotated[int, Header(alias="X-Revision", ge=1)],
) -> FeedbackItemResponse:
    return service.resolve_feedback(context, feedback_id, revision, body)
