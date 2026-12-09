"""
services/agent/state.py — Graph state for the HealthCore LangGraph agent.

Each field is explicitly typed; the state carries only what each node needs,
never the full conversation history.
"""

from typing import Annotated, Any, Sequence, TypedDict
import operator


class AgentState(TypedDict):
    """State that travels between LangGraph nodes.

    Fields
    ------
    question : str
        The raw question from the user. Normalised by ``receive_question``.
    retrieved_context : list[dict] | None
        Chunks returned by the RAG ``retrieve()`` step.
        Set to ``None`` before retrieval; populated by ``retrieve_node``.
    answer : str | None
        Final answer produced by ``query_node`` or ``synthesize_node``.
    trace_steps : Annotated[list[dict], operator.add]
        Ordered trace of every node execution for observability.
        Each entry contains ``node``, ``order``, ``output_summary``.
    error : str | None
        If any node encounters a fatal condition, this is set and the
        graph short-circuits to ``END``.
    tool_used : str | None
        Name of the external tool that was invoked — ``"ticket"``,
        ``"inventory"``, or ``None``.
    tool_result : dict | None
        The structured output returned by the tool (e.g.
        ``TicketLookupOutput`` or ``InventoryLookupOutput`` as a dict).
    route : str | None
        Decision produced by ``classify_question`` — ``"rag"``,
        ``"tool"``, or ``"both"``.
    ticket_id_from_question : str | None
        Ticket identifier extracted from the question text, if any.
        Used by ``classify_question`` to decide routing.
    """

    question: str
    retrieved_context: list[dict] | None
    answer: str | None
    trace_steps: Annotated[list[dict], operator.add]
    error: str | None
    tool_used: str | None
    tool_result: dict | None
    route: str | None
    ticket_id_from_question: str | None
