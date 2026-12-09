"""
tests/pipelines/test_agent_evals.py — Agent-level evaluations for LangGraph.

These tests verify the graph structure, routing logic, and trace output
without requiring a live LLM or Qdrant connection.  They mock the RAG
``retrieve()`` call so the graph can be exercised in isolation.
"""

import unittest
from pathlib import Path
from unittest.mock import patch

# Ensure the monorepo root is on sys.path for imports
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from services.agent.graph import build_agent_graph, run_agent
from services.agent.state import AgentState


class TestAgentEvals(unittest.TestCase):
    """Evaluations for the LangGraph agent."""

    # ------------------------------------------------------------------
    # Helper: build graph once for all tests
    # ------------------------------------------------------------------
    @classmethod
    def setUpClass(cls):
        cls.graph = build_agent_graph()

    # ------------------------------------------------------------------
    # Test 1 — Node order
    # ------------------------------------------------------------------
    @patch("services.agent.nodes.retrieve")
    def test_node_order_trace(self, mock_retrieve):
        """The trace shows ``retrieve`` before ``query``."""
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
        }

        final = self.graph.invoke(state)
        steps = final.get("trace_steps", [])

        # Must have at least 3 steps: receive, retrieve, query
        self.assertGreaterEqual(len(steps), 3)

        # Extract node names in order
        node_order = [s["node"] for s in steps]
        expected = ["receive_question", "retrieve_node", "query_node"]
        for i, expected_node in enumerate(expected):
            self.assertEqual(
                node_order[i],
                expected_node,
                msg=f"Step {i}: expected '{expected_node}', got '{node_order[i]}'",
            )

    # ------------------------------------------------------------------
    # Test 2 — Grounded answer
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

        # Trace must NOT contain a query_node step
        # We can inspect the persisted trace
        import json
        trace_path = result.get("trace_path", "")
        if trace_path:
            with open(trace_path) as f:
                snapshot = json.load(f)
            node_names = [s["node"] for s in snapshot.get("trace_steps", [])]
            self.assertNotIn(
                "query_node",
                node_names,
                "query_node must not execute when question is empty",
            )


if __name__ == "__main__":
    unittest.main()
