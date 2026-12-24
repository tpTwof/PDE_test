from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from backend.auth.schema import RequestContext
from backend.conversation.schema import ChatGraphResult

from .nodes.answer import evaluate_evidence, finish, generate_answer, retrieve_evidence
from .nodes.intent import analyze_intent
from .state import ChatState


def build_graph(saver: BaseCheckpointSaver) -> CompiledStateGraph:
    graph = StateGraph(ChatState, context_schema=RequestContext, output_schema=ChatGraphResult)
    for node in (analyze_intent, retrieve_evidence, evaluate_evidence, generate_answer, finish):
        graph.add_node(node)
    graph.add_edge(START, "analyze_intent")
    graph.add_conditional_edges(
        "analyze_intent",
        lambda s: (
            "retrieve_evidence"
            if any(q.intent in ("lookup", "explain", "compare") for q in s["queries"])
            else "evaluate_evidence"
        ),
    )
    graph.add_edge("retrieve_evidence", "evaluate_evidence")
    graph.add_conditional_edges(
        "evaluate_evidence",
        lambda s: (
            "generate_answer"
            if any(d.outcome == "sufficient" for d in s["decisions"])
            else "finish"
        ),
    )
    graph.add_edge("generate_answer", "finish")
    graph.add_edge("finish", END)
    return graph.compile(checkpointer=saver)
