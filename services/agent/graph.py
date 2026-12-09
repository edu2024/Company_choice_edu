"""
services/agent/graph.py — Build, compile and invoke the LangGraph agent.

The graph is compiled **once** at module-load time so that structural errors
are caught at startup, not on the first request.
"""

from langgraph.graph import END, StateGraph

from services.agent.state import AgentState
from services.agent.nodes import (
    _reset_order_counter,
    query_node,
    receive_question,
    retrieve_node,
)
from services.agent.tracing import new_trace_id, persist_trace


# ---------------------------------------------------------------------------
# Routing functions (conditional edges)
# ---------------------------------------------------------------------------

def after_receive(state: AgentState) -> str:
    """After normalising the question, route to ``retrieve`` or ``END``."""
    if state.get("error"):
        return "end"
    if not state.get("question", "").strip():
        return "end"
    return "retrieve"


def after_retrieve(state: AgentState) -> str:
    """After retrieval, route to ``query`` or ``END`` on error."""
    if state.get("error"):
        return "end"
    return "query"


# ---------------------------------------------------------------------------
# Graph builder
# ---------------------------------------------------------------------------

def build_agent_graph() -> StateGraph:
    """Construct, wire and compile the LangGraph agent.

    Returns a compiled ``StateGraph`` whose ``.invoke()`` yields the final
    ``AgentState``.
    """
    builder = StateGraph(AgentState)

    # -- nodes ---------------------------------------------------------------
    builder.add_node("receive_question", receive_question)
    builder.add_node("retrieve", retrieve_node)
    builder.add_node("query", query_node)

    # -- entry point ---------------------------------------------------------
    builder.set_entry_point("receive_question")

    # -- conditional edges ---------------------------------------------------
    builder.add_conditional_edges(
        "receive_question",
        after_receive,
        {"retrieve": "retrieve", "end": END},
    )
    builder.add_conditional_edges(
        "retrieve",
        after_retrieve,
        {"query": "query", "end": END},
    )
    builder.add_edge("query", END)

    # -- compile -------------------------------------------------------------
    # Compilation validates structure — missing nodes, unreachable paths, etc.
    graph = builder.compile()
    return graph


# ---------------------------------------------------------------------------
# Convenience runner
# ---------------------------------------------------------------------------

def run_agent(question: str) -> dict:
    """Entry point for the FastAPI endpoint.

    Parameters
    ----------
    question : str
        The raw user question.

    Returns
    -------
    dict
        Final state with keys ``answer``, ``trace_id``, ``error``, etc.
    """
    _reset_order_counter()
    trace_id = new_trace_id()

    graph = build_agent_graph()

    initial_state: AgentState = {
        "question": question,
        "retrieved_context": None,
        "answer": None,
        "trace_steps": [],
        "error": None,
    }

    final_state = graph.invoke(initial_state)

    # Persist trace for observability
    trace_path = persist_trace(trace_id, final_state)

    return {
        "answer": final_state.get("answer"),
        "trace_id": trace_id,
        "trace_path": trace_path,
        "error": final_state.get("error"),
        "retrieved_count": (
            len(final_state["retrieved_context"])
            if final_state.get("retrieved_context")
            else 0
        ),
    }
