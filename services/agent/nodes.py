"""
services/agent/nodes.py — Single-responsibility nodes for the LangGraph agent.

Each node is a plain function that accepts an ``AgentState`` dict and returns
a dict of updates to merge into the state.  This keeps every node testable
in isolation without a running graph.
"""

from services.agent.state import AgentState
from data.pipelines.rag import retrieve, generate_answer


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
# Nodes
# ---------------------------------------------------------------------------

def receive_question(state: AgentState) -> dict:
    """Normalise/validate the input question and seed the trace.

    - Strips whitespace.
    - Sets ``error`` if the question is empty.

    Always transitions to ``retrieve`` (or ``END`` if empty).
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
