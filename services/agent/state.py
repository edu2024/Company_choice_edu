"""
services/agent/state.py — Graph state for the HealthCore LangGraph agent.

Each field is explicitly typed; the state carries only what each node needs,
never the full conversation history.

Part 2 (guardrails) adds:
  - ``guard_action`` / ``guard_failure_type`` — result of input-guard check.
  - ``guard_matched_pattern`` — which guard pattern matched (observability).
  - ``external_was_tainted`` — whether RAG/tool content contained system
    mimicry (surfaced for observability/logging).
  - ``sanitised_context`` — the safe, wrapped context string ready for the
    system prompt.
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

    --- Guardrail fields (Part 2) ---
    guard_action : str | None
        One of ``"pass"``, ``"block"``, ``"redirect"``, ``"sanitize"``.
        Set by ``guard_input_node``.  If ``"block"`` or ``"redirect"``
        the graph short-circuits to ``END`` with a guard response.
    guard_failure_type : str | None
        One of ``"security"``, ``"content"``, ``"structural"``.
    guard_matched_pattern : str | None
        Which pattern triggered the guard (for observability).
    guard_events : Annotated[list[dict], operator.add]
        Ordered list of guardrail events recorded during execution.
        Each entry has ``guardrail``, ``failure_type``, ``action``,
        ``message_preview``, ``matched_pattern``.
    sanitised_context : str | None
        RAG + tool content wrapped in ``<untrusted_source>`` tags,
        sanitised by ``external_content.build_system_context()``.
        Used instead of raw ``retrieved_context`` for prompt assembly.
    external_was_tainted : bool | None
        ``True`` if any external content contained system-mimicry patterns
        (logged for observability).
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
    # Guardrail fields
    guard_action: str | None
    guard_failure_type: str | None
    guard_matched_pattern: str | None
    guard_events: Annotated[list[dict], operator.add]
    sanitised_context: str | None
    external_was_tainted: bool | None

    # --- Memory fields (Hito 8 Part 1) ---
    memory_proposal: dict | None         # Raw proposal from LLM (before PHI check)
    pending_proposal: dict | None        # Ephemeral proposal awaiting user confirmation
    memory_intent: str | None            # Classified intent: "approve"|"reject"|"edit"|"unclear"
    memory_synthesis: str | None         # The user's reply that prompted the proposal
    memory_audit_log: Annotated[list[dict], operator.add]  # Append-only audit trail
    memory_store_snapshot: dict | None   # Loaded memory for prompt injection
