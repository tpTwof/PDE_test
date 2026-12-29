from typing import NotRequired, TypedDict

from langchain_core.messages import HumanMessage
from langgraph.graph import MessagesState

from backend.conversation.schema import DraftAnswerPart
from backend.knowledge_base.schema import RetrievalResult

from .schema import (
    AnswerPartTrace,
    ContextRelation,
    EvidenceDecision,
    Selection,
    Subquery,
    TurnRole,
)


class ChatGraphInput(TypedDict):
    selection: NotRequired[Selection | None]
    memory_refs: NotRequired[list[dict]]
    turn_id: str
    messages: list[HumanMessage]
    memory_summary: NotRequired[str]
    summarized_count: NotRequired[int]
    scoped_memory: NotRequired[bool]


class ChatState(MessagesState):
    selection: Selection | None
    memory_refs: list[dict]
    clarification_contexts: list[dict]
    query_contexts: list[dict]
    resolved_contexts: list[dict]
    resolving_id: str | None
    local_only: bool
    turn_id: str
    scoped_memory: bool
    memory_summary: str
    summarized_count: int
    topic_epoch: int
    topic_start_idx: int
    last_visible_kb_ids: list[str]
    turn_roles: dict[str, TurnRole]
    context_relation: ContextRelation
    pending_clarifications: list[Subquery]
    queries: list[Subquery]
    retrievals: dict[int, RetrievalResult]
    decisions: list[EvidenceDecision]
    parts: list[DraftAnswerPart]
    traces: list[AnswerPartTrace]
