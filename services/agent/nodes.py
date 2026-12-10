"""
services/agent/nodes.py — Single-responsibility nodes for the LangGraph agent.

Each node is a plain function that accepts an ``AgentState`` dict and returns
a dict of updates to merge into the state.  This keeps every node testable
in isolation without a running graph.

New nodes added for Part 2 (external tools)
-------------------------------------------
- ``classify_question`` — decides whether the question needs RAG, a tool
  (ticket lookup / inventory), or both, and extracts any ticket ID.
- ``lookup_ticket_node`` — calls ``tools.lookup_ticket()`` with the
  extracted ticket ID and stores the structured result.
- ``synthesize_node`` — produces the final answer from a tool result
  (or combines tool result + RAG context for the "both" route).

New nodes added for Part 2 (guardrails)
----------------------------------------
- ``guard_input_node`` — runs input guards (jailbreak, personal use, PHI,
  casual) and short-circuits if any triggers.
- ``sanitise_external_node`` — wraps RAG chunks and tool results in safe
  ``<untrusted_source>`` tags before prompt assembly.
- ``guard_output_node`` — validates the final answer (system-prompt leakage,
  PHI leakage, structure) before returning.
"""

from services.agent.state import AgentState
from data.pipelines.rag import retrieve, generate_answer

from services.agent.tools import (
    TicketLookupInput,
    extract_ticket_id,
    lookup_ticket,
)

from services.agent.guards.input_guards import check_all as check_input_guards
from services.agent.guards.external_content import build_system_context
from services.agent.guards.output_guards import check_all as check_output_guards
from services.agent.guards.observability import record_event


# ---------------------------------------------------------------------------
# Keywords that signal the question is about tickets / inventory
# ---------------------------------------------------------------------------
_TICKET_KEYWORDS = (
    "ticket", "incident", "incidencia", "issue", "caso",
    "reporte", "report",
)
_INVENTORY_KEYWORDS = (
    "inventario", "inventory", "stock", "suministro", "supply",
    "material", "insumo",
)


def _mentions_ticket(question: str) -> bool:
    q = question.lower()
    return any(kw in q for kw in _TICKET_KEYWORDS)


def _mentions_inventory(question: str) -> bool:
    q = question.lower()
    return any(kw in q for kw in _INVENTORY_KEYWORDS)


# ---------------------------------------------------------------------------
# Counter for trace ordering (module-level, incremented per call)
# ---------------------------------------------------------------------------
_order_counter = 0


def _next_order() -> int:
    global _order_counter
    _order_counter += 1
    return _order_counter


def _reset_order_counter() -> None:
    """Reset the counter — useful for tests between graphs."""
    global _order_counter
    _order_counter = 0


# ---------------------------------------------------------------------------
# Nodes — original (Part 1)
# ---------------------------------------------------------------------------

def receive_question(state: AgentState) -> dict:
    """Normalise/validate the input question and seed the trace.

    - Strips whitespace.
    - Sets ``error`` if the question is empty.
    """
    question = state.get("question", "").strip()

    if not question:
        return {
            "error": "No question provided.",
            "trace_steps": [
                {
                    "node": "receive_question",
                    "order": _next_order(),
                    "output_summary": "empty question → error",
                }
            ],
        }

    return {
        "question": question,
        "trace_steps": [
            {
                "node": "receive_question",
                "order": _next_order(),
                "output_summary": f"question normalised ({len(question)} chars)",
            }
        ],
    }


def retrieve_node(state: AgentState) -> dict:
    """Call ``data.pipelines.retrieve(question)`` and store results.

    If the call fails for any reason, sets ``error`` so the graph can
    short-circuit to ``END``.
    """
    question = state["question"]

    try:
        chunks = retrieve(question)
    except Exception as exc:
        return {
            "error": f"Retrieval failed: {exc}",
            "trace_steps": [
                {
                    "node": "retrieve_node",
                    "order": _next_order(),
                    "output_summary": f"error during retrieval: {exc}",
                }
            ],
        }

    n = len(chunks)
    return {
        "retrieved_context": chunks,
        "trace_steps": [
            {
                "node": "retrieve_node",
                "order": _next_order(),
                "output_summary": f"{n} chunks retrieved" if n else "no chunks retrieved",
            }
        ],
    }


def query_node(state: AgentState) -> dict:
    """Call ``data.pipelines.generate_answer(question, chunks)``.

    Expects ``retrieved_context`` to already be populated by ``retrieve_node``.
    """
    question = state["question"]
    chunks = state.get("retrieved_context") or []

    try:
        answer = generate_answer(question, chunks)
    except Exception as exc:
        return {
            "error": f"Answer generation failed: {exc}",
            "trace_steps": [
                {
                    "node": "query_node",
                    "order": _next_order(),
                    "output_summary": f"error during generation: {exc}",
                }
            ],
        }

    return {
        "answer": answer,
        "trace_steps": [
            {
                "node": "query_node",
                "order": _next_order(),
                "output_summary": f"answer generated ({len(answer)} chars)",
            }
        ],
    }


# ---------------------------------------------------------------------------
# Nodes — new (Part 2, external tools)
# ---------------------------------------------------------------------------

def classify_question(state: AgentState) -> dict:
    """Analyse the question and decide which route to take.

    - If the question mentions tickets/incidents, extract a ticket ID and
      decide the route (tool, or both if the question also needs RAG).
    - If the question mentions inventory, route to the inventory tool.
    - Otherwise, route to RAG only.

    Sets ``route`` to ``"rag"``, ``"tool"``, or ``"both"``.
    """
    question = state.get("question", "")

    wants_ticket = _mentions_ticket(question)
    wants_inventory = _mentions_inventory(question)
    ticket_id = extract_ticket_id(question) if wants_ticket else None

    # Decide route
    if ticket_id or wants_ticket or wants_inventory:
        if ticket_id or wants_ticket:
            tool_name = "ticket"
        else:
            tool_name = "inventory"

        # Does the question also need general knowledge (RAG)?
        # When there is an explicit ticket ID, treat it as a tool-only lookup
        # *unless* the question also contains explicit policy/RAG indicators
        # that go beyond asking about the ticket status.
        # When there is only a keyword mention (no ID), be more conservative
        # and also check for RAG indicators.
        has_explicit_id = ticket_id is not None
        wants_rag = _wants_rag(question)

        if has_explicit_id and not wants_rag:
            route = "tool"
        elif has_explicit_id and wants_rag:
            route = "both"
        elif not has_explicit_id and wants_rag:
            route = "rag"  # keyword only + RAG needs → pure RAG
            tool_name = None
            ticket_id = None
        else:
            route = "tool"  # keyword only, no RAG need → tool
    else:
        route = "rag"
        ticket_id = None
        tool_name = None

    return {
        "route": route,
        "ticket_id_from_question": ticket_id,
        "tool_used": tool_name,
        "trace_steps": [
            {
                "node": "classify_question",
                "order": _next_order(),
                "output_summary": (
                    f"route={route}, tool={tool_name}, ticket_id={ticket_id}"
                ),
            }
        ],
    }


def _wants_rag(question: str) -> bool:
    """Heuristic: does the question need general knowledge beyond a tool lookup?

    Returns ``True`` when the question contains policy/inquiry keywords that
    suggest the user wants an explanation, policy detail, or multi-step answer
    — not just a ticket status.
    """
    q = question.lower()
    strong_rag = (
        "política", "policy", "procedimiento", "procedure",
        "cómo", "como", "how to", "pasos", "steps",
        "requisito", "requirement", "norma", "rule",
    )
    return any(kw in q for kw in strong_rag)


def lookup_ticket_node(state: AgentState) -> dict:
    """Call ``tools.lookup_ticket()`` with the ticket ID from state.

    If ``ticket_id_from_question`` is set, looks up that specific ticket.
    Otherwise attempts to list incidents by status extracted from the question.

    Stores the structured result in ``tool_result`` and sets
    ``tool_used="ticket"``.
    """
    question = state.get("question", "")
    ticket_id = state.get("ticket_id_from_question")

    # If no explicit ticket ID, try to extract a status filter from the question
    status_filter = None
    if not ticket_id:
        # Check for common status keywords
        status_keywords = {
            "new": "new",
            "open": "new",
            "triaged": "triaged",
            "assigned": "assigned",
            "in progress": "in-progress",
            "blocked": "blocked",
            "resolved": "resolved",
            "closed": "closed",
        }
        q_lower = question.lower()
        for keyword, status_val in status_keywords.items():
            if keyword in q_lower:
                status_filter = status_val
                break

    try:
        lookup_input = TicketLookupInput(
            ticket_id=ticket_id,
            status_filter=status_filter,
        )
        result = lookup_ticket(lookup_input)
    except Exception as exc:
        return {
            "tool_used": "ticket",
            "tool_result": {"found": False, "error": str(exc)},
            "trace_steps": [
                {
                    "node": "lookup_ticket_node",
                    "order": _next_order(),
                    "output_summary": f"error during ticket lookup: {exc}",
                }
            ],
        }

    return {
        "tool_used": "ticket",
        "tool_result": result.model_dump(),
        "trace_steps": [
            {
                "node": "lookup_ticket_node",
                "order": _next_order(),
                "output_summary": (
                    f"ticket lookup {'found' if result.found else 'not found'}"
                    f" (id={ticket_id})"
                ),
            }
        ],
    }


def synthesize_node(state: AgentState) -> dict:
    """Generate the final answer when a tool was used.

    Combines ``tool_result`` (and optionally ``retrieved_context`` for the
    "both" route) into a natural-language answer string stored in ``answer``.
    """
    tool_result = state.get("tool_result") or {}
    route = state.get("route", "tool")
    question = state.get("question", "")

    found = tool_result.get("found", False)
    error = tool_result.get("error")

    if error:
        answer = (
            f"Lo siento, no he podido consultar la información solicitada. "
            f"El servicio devolvió el siguiente error: {error}. "
            f"Por favor, inténtalo de nuevo más tarde o contacta con el "
            f"equipo de soporte."
        )
    elif not found:
        answer = (
            f"No se ha encontrado ningún resultado para tu consulta. "
            f"Es posible que el identificador sea incorrecto o que no existan "
            f"coincidencias en el sistema."
        )
    else:
        # Build a human-friendly summary from the tool result
        ticket_id = tool_result.get("ticket_id")
        title = tool_result.get("title")
        status = tool_result.get("status")
        severity = tool_result.get("severity")
        area = tool_result.get("responsible_area")
        created_at = tool_result.get("created_at")

        parts = [f"**Ticket: {title or ticket_id or 'N/A'}**"]
        if status:
            parts.append(f"- **Estado**: {status}")
        if severity:
            parts.append(f"- **Severidad**: {severity}")
        if area:
            parts.append(f"- **Área responsable**: {area}")
        if created_at:
            # Show only the date portion
            parts.append(f"- **Creado**: {created_at[:10]}")
        answer = "\n".join(parts)

    # If both RAG + tool, append tool summary after RAG answer
    if route == "both" and state.get("answer"):
        existing = state["answer"]
        answer = f"{existing}\n\n---\n\n**Información del ticket:**\n{answer}"

    return {
        "answer": answer,
        "trace_steps": [
            {
                "node": "synthesize_node",
                "order": _next_order(),
                "output_summary": (
                    f"synthesised answer ({len(answer)} chars, route={route})"
                ),
            }
        ],
    }


# ---------------------------------------------------------------------------
# Nodes — Guardrails (Part 2)
# ---------------------------------------------------------------------------

def guard_input_node(state: AgentState) -> dict:
    """Run input guards on the question.

    Checks (in order of severity):
      1. Instruction override / jailbreak → ``action="block"``
      2. Personal use → ``action="block"``
      3. PHI input → ``action="block"``
      4. Casual / trivia → ``action="redirect"``

    If any guard triggers, sets ``guard_action``, ``guard_failure_type``,
    ``guard_matched_pattern`` and pre-fills ``answer`` with the appropriate
    fallback message so the graph can route directly to ``END``.
    """
    question = state.get("question", "")
    result = check_input_guards(question)

    guard_action = result.action
    guard_failure_type = result.failure_type
    guard_matched_pattern = result.matched_pattern

    # Record event for observability
    if guard_action in ("block", "redirect"):
        record_event(
            guardrail=guard_matched_pattern or guard_failure_type or guard_action,
            failure_type=guard_failure_type or "content",
            action=guard_action,
            message_preview=question,
            matched_pattern=guard_matched_pattern,
        )

    updates: dict = {
        "guard_action": guard_action,
        "guard_failure_type": guard_failure_type,
        "guard_matched_pattern": guard_matched_pattern,
    }

    # If the guard triggered, pre-fill the answer so the graph can short-circuit
    if guard_action in ("block", "redirect"):
        updates["answer"] = result.message

    # Add trace step
    updates["trace_steps"] = [
        {
            "node": "guard_input_node",
            "order": _next_order(),
            "output_summary": (
                f"guard_action={guard_action}, "
                f"failure_type={guard_failure_type}, "
                f"pattern={guard_matched_pattern}"
            ),
        }
    ]

    return updates


def sanitise_external_node(state: AgentState) -> dict:
    """Wrap RAG chunks and tool results in safe ``<untrusted_source>`` tags.

    Produces a single string ``sanitised_context`` that the synthesise step
    inserts into the system prompt.  Also records an event if any content
    was tainted (contained system-mimicry patterns).
    """
    chunks = state.get("retrieved_context") or []
    tool_result = state.get("tool_result")

    try:
        safe = build_system_context(chunks, tool_result)
    except Exception as exc:
        return {
            "sanitised_context": f"<untrusted_source error=\"{exc}\" />",
            "external_was_tainted": None,
            "trace_steps": [
                {
                    "node": "sanitise_external_node",
                    "order": _next_order(),
                    "output_summary": f"sanitisation error: {exc}",
                }
            ],
        }

    if safe.was_tainted:
        record_event(
            guardrail="external_taint",
            failure_type="content",
            action="sanitize",
            message_preview=f"fields: {safe.sanitised_fields}",
            matched_pattern="system-mimicry-in-content",
        )

    return {
        "sanitised_context": safe.safe_string,
        "external_was_tainted": safe.was_tainted,
        "trace_steps": [
            {
                "node": "sanitise_external_node",
                "order": _next_order(),
                "output_summary": (
                    f"tainted={safe.was_tainted}, "
                    f"fields={safe.sanitised_fields}"
                ),
            }
        ],
    }


def guard_output_node(state: AgentState) -> dict:
    """Run output guards on the generated answer.

    Checks (in order):
      1. Structural validity (empty check, length, raw JSON).
      2. System-prompt leakage.
      3. PHI leakage.

    If any guard triggers, the answer is replaced with a safe fallback
    and the event is recorded for observability.
    """
    answer = state.get("answer") or ""
    result = check_output_guards(answer)

    guard_action = result.action
    guard_failure_type = result.failure_type
    guard_matched_pattern = result.matched_pattern

    updates: dict = {}

    if guard_action in ("block", "sanitize"):
        record_event(
            guardrail=guard_matched_pattern or guard_failure_type or "output_guard",
            failure_type=guard_failure_type or "structural",
            action=guard_action,
            message_preview=answer,
            matched_pattern=guard_matched_pattern,
        )

    if guard_action == "block":
        updates["answer"] = result.message
    elif guard_action == "sanitize":
        # For structural issues like length, keep the answer as-is but truncate
        if "truncated" in (guard_matched_pattern or ""):
            updates["answer"] = answer[:10000]
        else:
            updates["answer"] = result.message

    # If the guard passes, leave answer unchanged
    updates["trace_steps"] = [
        {
            "node": "guard_output_node",
            "order": _next_order(),
            "output_summary": (
                f"guard_action={guard_action}, "
                f"failure_type={guard_failure_type}, "
                f"pattern={guard_matched_pattern}"
            ),
        }
    ]

    return updates
