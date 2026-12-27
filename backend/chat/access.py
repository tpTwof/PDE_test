"""Turn-local authorization, excluded from graph state and checkpoints."""

from contextvars import ContextVar

from backend.auth.schema import RequestContext
from backend.auth.service import recheck
from backend.conversation.repository import require_live
from backend.conversation.schema import TurnReservation
from backend.conversation.service import authorize

reservation: ContextVar[TurnReservation | None] = ContextVar("reservation", default=None)


def check_lease():
    if item := reservation.get():
        require_live(item)


def recheck_turn(context: RequestContext) -> None:
    recheck(context)
    if item := reservation.get():
        require_live(item)
        authorize(context, item.conversation_id)
