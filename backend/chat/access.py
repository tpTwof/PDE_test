"""Turn-local authorization, excluded from graph state and checkpoints."""

from contextvars import ContextVar

from backend.auth.schema import RequestContext
from backend.auth.service import recheck
from backend.conversation.service import authorize

conversation_id: ContextVar[str | None] = ContextVar("active_conversation_id", default=None)


def recheck_turn(context: RequestContext) -> None:
    recheck(context)
    cid = conversation_id.get()
    if cid is not None:
        authorize(context, cid)
