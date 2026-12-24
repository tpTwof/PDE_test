from typing import TypedDict

from langchain_core.messages import HumanMessage
from langgraph.graph import MessagesState

from backend.conversation.schema import DraftAnswerPart
from backend.knowledge_base.schema import RetrievalResult

from .schema import AnswerPartTrace, ConfirmedContext, EvidenceDecision, Subquery


class ChatGraphInput(TypedDict):
    turn_id: str
    messages: list[HumanMessage]


class ChatState(MessagesState):
    turn_id: str
    confirmed_contexts: list[ConfirmedContext]
    pending_clarifications: list[Subquery]
    queries: list[Subquery]
    retrievals: dict[int, RetrievalResult]
    decisions: list[EvidenceDecision]
    parts: list[DraftAnswerPart]
    traces: list[AnswerPartTrace]
