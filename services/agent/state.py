"""
services/agent/state.py — Minimal graph state for the HealthCore agent.

Each field is explicitly typed; the state carries only what each node needs,
never the full conversation history.
"""

from typing import Annotated, Any, Sequence, TypedDict
import operator


class AgentState(TypedDict):
    """Minimal state that travels between LangGraph nodes.

    Fields
    ------
    question : str
        The raw question from the user. Normalised by ``receive_question``.
    retrieved_context : list[dict] | None
        Chunks returned by the RAG ``retrieve()`` step.
        Set to ``None`` before retrieval; populated by ``retrieve_node``.
    answer : str | None
        Final answer produced by ``query_node``.
    trace_steps : Annotated[list[dict], operator.add]
        Ordered trace of every node execution for observability.
        Each entry contains ``node``, ``order``, ``output_summary``.
    error : str | None
        If any node encounters a fatal condition, this is set and the
        graph short-circuits to ``END``.
    """

    question: str
    retrieved_context: list[dict] | None
    answer: str | None
    trace_steps: Annotated[list[dict], operator.add]
    error: str | None
