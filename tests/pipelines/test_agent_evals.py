"""
tests/pipelines/test_agent_evals.py — Agent-level evaluations for LangGraph.

These tests verify the graph structure, routing logic, and trace output
without requiring a live LLM or Qdrant connection.  They mock the RAG
``retrieve()`` call so the graph can be exercised in isolation.

Part 2 adds routing/fallback evals for external tools (ticket lookup).
Part 2 (guardrails) adds guard node checks to all test traces.
"""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

# Ensure the monorepo root is on sys.path for imports
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from services.agent.graph import build_agent_graph, run_agent
from services.agent.state import AgentState
from services.agent.tools import TicketLookupOutput


def _read_trace(result: dict) -> list[dict]:
    """Read the trace JSON from *result* and return ``trace_steps``."""
    trace_path = result.get("trace_path", "")
    if trace_path:
        with open(trace_path) as f:
            snapshot = json.load(f)
        return snapshot.get("trace_steps", [])
    return result.get("trace_steps", [])


class TestAgentEvals(unittest.TestCase):
    """Evaluations for the LangGraph agent (Part 1 + Part 2)."""

    # ------------------------------------------------------------------
    # Helper: build graph once for all tests
    # ------------------------------------------------------------------
    @classmethod
    def setUpClass(cls):
        cls.graph = build_agent_graph()

    # ------------------------------------------------------------------
    # Test 1 — Node order (RAG route)
    # ------------------------------------------------------------------
    @patch("services.agent.nodes.retrieve")
    def test_node_order_trace(self, mock_retrieve):
        """RAG question: trace shows guard_input → classify → retrieve → query → guard_output."""
        mock_retrieve.return_value = [
            {
                "id": "1",
                "score": 0.85,
                "source_document": "insurance-coverage",
                "section": "United States",
                "text": "Accepted commercial insurance: Blue Cross Blue Shield.",
            },
        ]

        state: AgentState = {
            "question": "What insurance do you accept?",
            "retrieved_context": None,
            "answer": None,
            "trace_steps": [],
            "error": None,
            "tool_used": None,
            "tool_result": None,
            "route": None,
            "ticket_id_from_question": None,
            "guard_action": None,
            "guard_failure_type": None,
            "guard_matched_pattern": None,
            "guard_events": [],
            "sanitised_context": None,
            "external_was_tainted": None,
            # Memory fields
            "memory_proposal": None,
            "pending_proposal": None,
            "memory_intent": None,
            "memory_synthesis": None,
            "memory_audit_log": [],
            "memory_store_snapshot": None,
        }

        final = self.graph.invoke(state)
        steps = final.get("trace_steps", [])

        # Must have at least 8 steps (load_memory and memory nodes added)
        self.assertGreaterEqual(len(steps), 8)

        # Extract node names in order
        node_order = [s["node"] for s in steps]
        expected_sequence = [
            "receive_question",
            "guard_input_node",
            "load_memory_node",
            "classify_question",
            "retrieve_node",
            "query_node",
            "guard_output_node",
            "memory_node",
        ]
        for i, expected_node in enumerate(expected_sequence):
            self.assertEqual(
                node_order[i],
                expected_node,
                msg=f"Step {i}: expected '{expected_node}', got '{node_order[i]}'",
            )

        # Route must be "rag"
        self.assertEqual(final.get("route"), "rag")

    # ------------------------------------------------------------------
    # Test 2 — Grounded answer (RAG route)
    # ------------------------------------------------------------------
    @patch("services.agent.nodes.retrieve")
    def test_grounded_answer(self, mock_retrieve):
        """Answer mentions ``HealthCore`` (the expected entity) and is not empty."""
        mock_retrieve.return_value = [
            {
                "id": "2",
                "score": 0.92,
                "source_document": "appointment-policy",
                "section": "No-Show Policy",
                "text": (
                    "HealthCore charges a $25 no-show fee for missed appointments "
                    "unless the patient is on Medicare or Medicaid."
                ),
            },
        ]

        result = run_agent("What is the no-show fee?")
        answer = result.get("answer") or ""

        self.assertTrue(len(answer) > 0, "Answer must not be empty")
        self.assertIn("HealthCore", answer, "Answer must mention the entity")

    # ------------------------------------------------------------------
    # Test 3 — Error path (empty question)
    # ------------------------------------------------------------------
    def test_error_path_empty_question(self):
        """An empty question must short-circuit without a query step."""
        result = run_agent("")

        # Should have an error
        self.assertIsNotNone(
            result.get("error"),
            "Empty question must produce an error",
        )

        # Trace must NOT contain query_node or lookup_ticket_node
        steps = _read_trace(result)
        node_names = [s["node"] for s in steps]
        self.assertNotIn(
            "query_node",
            node_names,
            "query_node must not execute when question is empty",
        )
        self.assertNotIn(
            "lookup_ticket_node",
            node_names,
            "lookup_ticket_node must not execute when question is empty",
        )

    # ------------------------------------------------------------------
    # Test 4 — Routing: ticket question → tool path
    # ------------------------------------------------------------------
    @patch("services.agent.nodes.lookup_ticket")
    @patch("services.agent.nodes.retrieve")
    def test_ticket_routes_to_tool(self, mock_retrieve, mock_lookup):
        """A question about a ticket must route to the tool, not RAG."""
        mock_retrieve.return_value = []
        mock_lookup.return_value = TicketLookupOutput(
            found=True,
            ticket_id="abc-123",
            title="Test incident",
            status="open",
            severity="high",
        )

        result = run_agent("¿en qué estado está el ticket 482?")

        # Route must be "tool" (ticket question with no policy aspect)
        self.assertEqual(
            result.get("route"),
            "tool",
            "Ticket question must route to 'tool'",
        )

        # tool_used must be "ticket"
        self.assertEqual(result.get("tool_used"), "ticket")

        # Trace must NOT contain retrieve_node (tool-only path)
        steps = _read_trace(result)
        node_names = [s["node"] for s in steps]
        self.assertNotIn(
            "retrieve_node",
            node_names,
            "retrieve_node must not execute in tool-only path",
        )

        # Trace must contain guard_input → load_memory → classify → lookup_ticket → sanitise_external → synthesize → guard_output → memory
        self.assertIn("guard_input_node", node_names)
        self.assertIn("load_memory_node", node_names)
        self.assertIn("classify_question", node_names)
        self.assertIn("lookup_ticket_node", node_names)
        self.assertIn("sanitise_external_node", node_names)
        self.assertIn("synthesize_node", node_names)
        self.assertIn("guard_output_node", node_names)
        self.assertIn("memory_node", node_names)

    # ------------------------------------------------------------------
    # Test 5 — Routing: policy question → RAG path
    # ------------------------------------------------------------------
    @patch("services.agent.nodes.retrieve")
    def test_policy_routes_to_rag(self, mock_retrieve):
        """A policy question must route to RAG, not the tool."""
        mock_retrieve.return_value = [
            {
                "id": "3",
                "score": 0.88,
                "source_document": "appointment-policy",
                "section": "Cancellation",
                "text": (
                    "Appointments can be cancelled up to 24 hours in advance "
                    "without penalty."
                ),
            },
        ]

        result = run_agent("¿Cuál es la política de cancelación?")

        # Route must be "rag"
        self.assertEqual(
            result.get("route"),
            "rag",
            "Policy question must route to 'rag'",
        )

        # Trace must contain guard_input → load_memory → retrieve → query → guard_output → memory
        steps = _read_trace(result)
        node_names = [s["node"] for s in steps]
        self.assertIn("guard_input_node", node_names)
        self.assertIn("load_memory_node", node_names)
        self.assertIn("retrieve_node", node_names)
        self.assertIn("query_node", node_names)
        self.assertIn("guard_output_node", node_names)
        self.assertIn("memory_node", node_names)
        self.assertNotIn("lookup_ticket_node", node_names)

    # ------------------------------------------------------------------
    # Test 6 — Tool fallback: when tool fails, produces honest response
    # ------------------------------------------------------------------
    @patch("services.agent.nodes.lookup_ticket")
    def test_tool_failure_fallback(self, mock_lookup):
        """When the ticket tool fails, the agent must produce an honest
        'can't confirm' response instead of inventing data."""
        mock_lookup.return_value = TicketLookupOutput(
            found=False,
            ticket_id=None,
            error="Incident service error: connection refused",
        )

        result = run_agent("¿en qué estado está el ticket 999?")

        # Route must be "tool"
        self.assertEqual(result.get("route"), "tool")

        # tool_used must be "ticket"
        self.assertEqual(result.get("tool_used"), "ticket")

        # Answer must be an honest fallback, not invented data
        answer = result.get("answer") or ""

        # Must mention inability to confirm and not fabricate a status
        self.assertTrue(
            any(phrase in answer.lower() for phrase in [
                "no he podido", "lo siento", "error", "inténtalo",
            ]),
            f"Fallback answer must be honest; got: {answer[:120]}",
        )

    # ------------------------------------------------------------------
    # Test 7 — Trace shows source used (RAG vs tool)
    # ------------------------------------------------------------------
    @patch("services.agent.nodes.lookup_ticket")
    @patch("services.agent.nodes.retrieve")
    def test_trace_shows_source(self, mock_retrieve, mock_lookup):
        """The trace must show which source was used: 'rag' or 'tool'."""
        mock_retrieve.return_value = []
        mock_lookup.return_value = TicketLookupOutput(
            found=True,
            ticket_id="ticket-001",
            title="Login issue",
            status="in-progress",
        )

        result = run_agent("¿qué pasó con el incidente #42?")

        # Route must be "tool"
        self.assertEqual(result.get("route"), "tool")

        # tool_used must be "ticket"
        self.assertEqual(result.get("tool_used"), "ticket")

        # Trace must contain classify step that logs the route decision
        steps = _read_trace(result)
        classify_traces = [
            s for s in steps if s["node"] == "classify_question"
        ]
        self.assertTrue(
            len(classify_traces) > 0,
            "Trace must contain classify_question step",
        )
        self.assertIn("tool", classify_traces[0].get("output_summary", ""))


if __name__ == "__main__":
    unittest.main()
