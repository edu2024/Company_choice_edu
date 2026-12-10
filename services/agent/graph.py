"""
services/agent/graph.py — Build, compile and invoke the LangGraph agent.

The graph is compiled **once** at module-load time so that structural errors
are caught at startup, not on the first request.

Part 2 adds external-tool routing:
  receive → classify → tool/retrieve/synthesize → END

Part 2 (guardrails) adds three guard nodes:
  receive → guard_input → classify → (sanitise_external) → synthesize → guard_output → END

Part 1 (memory) adds two memory nodes:
  guard_input → load_memory → classify  (load persisted memory early)
  guard_output → memory → END            (proposal lifecycle after response)
"""

from langgraph.graph import END, StateGraph

from services.agent.state import AgentState
from services.agent.nodes import (
    _reset_order_counter,
    classify_question,
    guard_input_node,
    guard_output_node,
    load_memory_node,
    lookup_ticket_node,
    memory_node,
    query_node,
    receive_question,
    retrieve_node,
    sanitise_external_node,
    synthesize_node,
)
from services.agent.guards.observability import reset_session, session_summary
from services.agent.tracing import new_trace_id, persist_trace


# ---------------------------------------------------------------------------
# Routing functions (conditional edges)
# ---------------------------------------------------------------------------

def after_receive(state: AgentState) -> str:
    """After normalising, route to ``guard_input`` or ``END`` on error."""
    if state.get("error"):
        return "end"
    if not state.get("question", "").strip():
        return "end"
    return "guard_input"


def after_guard_input(state: AgentState) -> str:
    """After input guard, route to ``load_memory`` or ``END`` on block/redirect.

    If the guard triggered a ``"block"`` or ``"redirect"`` action, the answer
    is already pre-filled with the appropriate fallback, so we short-circuit
    to ``END``.
    """
    guard_action = state.get("guard_action")
    if guard_action in ("block", "redirect"):
        return "end"
    return "load_memory"


def after_load_memory(state: AgentState) -> str:
    """After loading memory, route to ``classify`` or ``END`` on error."""
    if state.get("error"):
        return "end"
    return "classify"


def after_classify(state: AgentState) -> str:
    """Decide which path to take based on ``route``.

    - ``"rag"`` → retrieve (and then query)
    - ``"tool"`` → lookup_ticket (then sanitise_external → synthesize)
    - ``"both"`` → retrieve → query → lookup_ticket → sanitise_external → synthesize
    """
    route = state.get("route", "rag")
    if route == "tool":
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
    """After query, route to tool lookup or guard_output.

    - ``"both"`` → lookup_ticket (then sanitise_external → synthesize → guard_output)
    - ``"rag"`` → guard_output directly
    """
    route = state.get("route", "rag")
    if route == "both":
        return "lookup_ticket"
    return "guard_output"


def after_tool(state: AgentState) -> str:
    """After tool lookup, route to ``sanitise_external`` or ``END`` on error."""
    if state.get("error"):
        return "end"
    return "sanitise_external"


def after_sanitise_external(state: AgentState) -> str:
    """After sanitising external content, route to ``synthesize``."""
    return "synthesize"


def after_synthesize(state: AgentState) -> str:
    """After synthesis, route to ``guard_output``.

    (May be extended in the future with additional post-processing.)
    """
    return "guard_output"


def after_guard_output(state: AgentState) -> str:
    """After output guard, route to ``memory`` node for proposal lifecycle."""
    return "memory"


def after_memory(state: AgentState) -> str:
    """After memory node, always route to ``END``."""
    return "end"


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
    builder.add_node("guard_input", guard_input_node)
    builder.add_node("classify", classify_question)
    builder.add_node("retrieve", retrieve_node)
    builder.add_node("query", query_node)
    builder.add_node("lookup_ticket", lookup_ticket_node)
    builder.add_node("sanitise_external", sanitise_external_node)
    builder.add_node("synthesize", synthesize_node)
    builder.add_node("guard_output", guard_output_node)
    builder.add_node("load_memory", load_memory_node)
    builder.add_node("memory", memory_node)

    # -- entry point ---------------------------------------------------------
    builder.set_entry_point("receive_question")

    # -- conditional edges ---------------------------------------------------
    # receive → guard_input (or END on error)
    builder.add_conditional_edges(
        "receive_question",
        after_receive,
        {"guard_input": "guard_input", "end": END},
    )

    # guard_input → load_memory (or END on block/redirect)
    builder.add_conditional_edges(
        "guard_input",
        after_guard_input,
        {"load_memory": "load_memory", "end": END},
    )

    # load_memory → classify (or END on error)
    builder.add_conditional_edges(
        "load_memory",
        after_load_memory,
        {"classify": "classify", "end": END},
    )

    # classify → retrieve / lookup_ticket
    builder.add_conditional_edges(
        "classify",
        after_classify,
        {
            "retrieve": "retrieve",
            "lookup_ticket": "lookup_ticket",
        },
    )

    # retrieve → query (or END on error)
    builder.add_conditional_edges(
        "retrieve",
        after_retrieve,
        {"query": "query", "end": END},
    )

    # query → lookup_ticket (both route) or guard_output (rag-only route)
    builder.add_conditional_edges(
        "query",
        after_query,
        {"lookup_ticket": "lookup_ticket", "guard_output": "guard_output"},
    )

    # lookup_ticket → sanitise_external (or END on error)
    builder.add_conditional_edges(
        "lookup_ticket",
        after_tool,
        {"sanitise_external": "sanitise_external", "end": END},
    )

    # sanitise_external → synthesize
    builder.add_conditional_edges(
        "sanitise_external",
        after_sanitise_external,
        {"synthesize": "synthesize"},
    )

    # synthesize → guard_output
    builder.add_conditional_edges(
        "synthesize",
        after_synthesize,
        {"guard_output": "guard_output"},
    )

    # guard_output → memory
    builder.add_conditional_edges(
        "guard_output",
        after_guard_output,
        {"memory": "memory"},
    )

    # memory → END
    builder.add_conditional_edges(
        "memory",
        after_memory,
        {"end": END},
    )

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

    # Reset guardrail session events for each invocation
    reset_session()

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
        # Guardrail fields
        "guard_action": None,
        "guard_failure_type": None,
        "guard_matched_pattern": None,
        "guard_events": [],
        "sanitised_context": None,
        "external_was_tainted": None,
        # Memory fields (Hito 8 Part 1)
        "memory_proposal": None,
        "pending_proposal": None,
        "memory_intent": None,
        "memory_synthesis": None,
        "memory_audit_log": [],
        "memory_store_snapshot": None,
    }

    final_state = graph.invoke(initial_state)

    # Persist trace for observability
    trace_path = persist_trace(trace_id, final_state)

    # Gather guardrail summary for observability
    guard_summary = session_summary()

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
        "guard_action": final_state.get("guard_action"),
        "guard_failure_type": final_state.get("guard_failure_type"),
        "guard_matched_pattern": final_state.get("guard_matched_pattern"),
        "guard_summary": guard_summary,
        # Memory fields
        "memory_proposal": final_state.get("memory_proposal"),
        "pending_proposal": final_state.get("pending_proposal"),
        "memory_intent": final_state.get("memory_intent"),
        "memory_synthesis": final_state.get("memory_synthesis"),
        "memory_audit_log": final_state.get("memory_audit_log", []),
        "memory_store_snapshot": final_state.get("memory_store_snapshot"),
    }
