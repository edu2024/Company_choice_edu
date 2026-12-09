"""
services/agent/graph.py — Build, compile and invoke the LangGraph agent.

The graph is compiled **once** at module-load time so that structural errors
are caught at startup, not on the first request.

Part 2 adds external-tool routing:
  receive → classify → tool/retrieve/synthesize → END
"""

from langgraph.graph import END, StateGraph

from services.agent.state import AgentState
from services.agent.nodes import (
    _reset_order_counter,
    classify_question,
    lookup_ticket_node,
    query_node,
    receive_question,
    retrieve_node,
    synthesize_node,
)
from services.agent.tracing import new_trace_id, persist_trace


# ---------------------------------------------------------------------------
# Routing functions (conditional edges)
# ---------------------------------------------------------------------------

def after_receive(state: AgentState) -> str:
    """After normalising, route to ``classify`` or ``END`` on error."""
    if state.get("error"):
        return "end"
    if not state.get("question", "").strip():
        return "end"
    return "classify"


def after_classify(state: AgentState) -> str:
    """Decide which path to take based on ``route``.

    - ``"rag"`` → retrieve (and then query as before)
    - ``"tool"`` → lookup_ticket (then synthesize → END)
    - ``"both"`` → retrieve → query → lookup_ticket → synthesize → END
    """
    route = state.get("route", "rag")
    if route == "tool":
        tool = state.get("tool_used")
        if tool == "ticket":
            return "lookup_ticket"
        # Inventory tool (stretch) — same pattern
        return "lookup_ticket"
    # "rag" or "both": both start with retrieval
    return "retrieve"


def after_retrieve(state: AgentState) -> str:
    """After retrieval, route to ``query`` or ``END`` on error."""
    if state.get("error"):
        return "end"
    route = state.get("route", "rag")
    if route == "both":
        return "query"  # will continue to lookup_ticket after query
    return "query"


def after_query(state: AgentState) -> str:
    """After query, route to tool lookup or END."""
    route = state.get("route", "rag")
    if route == "both":
        tool = state.get("tool_used")
        if tool == "ticket":
            return "lookup_ticket"
        return "lookup_ticket"
    return "end"


def after_tool(state: AgentState) -> str:
    """After tool lookup, route to ``synthesize`` or ``END`` on error."""
    if state.get("error"):
        return "end"
    return "synthesize"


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
    builder.add_node("classify", classify_question)
    builder.add_node("retrieve", retrieve_node)
    builder.add_node("query", query_node)
    builder.add_node("lookup_ticket", lookup_ticket_node)
    builder.add_node("synthesize", synthesize_node)

    # -- entry point ---------------------------------------------------------
    builder.set_entry_point("receive_question")

    # -- conditional edges ---------------------------------------------------
    # receive → classify (or END on error)
    builder.add_conditional_edges(
        "receive_question",
        after_receive,
        {"classify": "classify", "end": END},
    )

    # classify → retrieve / lookup_ticket (or END)
    builder.add_conditional_edges(
        "classify",
        after_classify,
        {
            "retrieve": "retrieve",
            "lookup_ticket": "lookup_ticket",
            "end": END,
        },
    )

    # retrieve → query (or END on error)
    builder.add_conditional_edges(
        "retrieve",
        after_retrieve,
        {"query": "query", "end": END},
    )

    # query → lookup_ticket (both route) or END (rag-only route)
    builder.add_conditional_edges(
        "query",
        after_query,
        {"lookup_ticket": "lookup_ticket", "end": END},
    )

    # lookup_ticket → synthesize (or END on error)
    builder.add_conditional_edges(
        "lookup_ticket",
        after_tool,
        {"synthesize": "synthesize", "end": END},
    )

    # synthesize → END
    builder.add_edge("synthesize", END)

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
        "tool_used": None,
        "tool_result": None,
        "route": None,
        "ticket_id_from_question": None,
    }

    final_state = graph.invoke(initial_state)

    # Persist trace for observability
    trace_path = persist_trace(trace_id, final_state)

    return {
        "answer": final_state.get("answer"),
        "trace_id": trace_id,
        "trace_path": trace_path,
        "error": final_state.get("error"),
        "route": final_state.get("route"),
        "tool_used": final_state.get("tool_used"),
        "tool_result": final_state.get("tool_result"),
        "retrieved_count": (
            len(final_state["retrieved_context"])
            if final_state.get("retrieved_context")
            else 0
        ),
    }
