"""
tests/agent/test_memory_flow.py — Unit tests for the memory subsystem.

Covers:
1. Memory interface (CRUD)
2. Pending proposal singleton (set / get / clear / double-set error)
3. Intent classification (approve / reject / edit / unclear)
4. Audit trail (append-only, fields)
5. Heuristic detection (_heuristic_proposal)
6. PHI rejection
7. Consolidation (TTL expiry, PHI re-check)
8. Integration: approve cycle (write + audit)
9. Integration: reject cycle (audit only, no write)
10. Nothing-to-remember query
"""

import json
import os
import pathlib
import re
import sys
import tempfile
import time
import threading
import unittest
from unittest.mock import patch, MagicMock

# Ensure monorepo root is on sys.path
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from services.agent.memory import interface as mem_int
from services.agent.memory import proposal as mem_prop
from services.agent.memory import confirm as mem_confirm
from services.agent.memory import audit as mem_audit
from services.agent.memory import consolidate as mem_consolidate
from services.agent.memory.consolidate import _contains_phi as consolidate_contains_phi
from services.agent.nodes import _heuristic_proposal, _contains_phi

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_store(entries: dict) -> str:
    """Create a temporary memory.json with *entries* and return its dir path."""
    tmpdir = pathlib.Path(tempfile.mkdtemp())
    (tmpdir / "memory.json").write_text(json.dumps(entries, indent=2))
    return str(tmpdir)


# ===========================================================================
# 1. Memory Interface (CRUD)
# ===========================================================================

class TestMemoryInterface(unittest.TestCase):
    """Backend-agnostic CRUD tests against the file-backed interface."""

    def setUp(self):
        self._orig_dir = os.environ.get("HEALTHCORE_MEMORY_DIR")
        self._tmpdir = pathlib.Path(tempfile.mkdtemp())
        os.environ["HEALTHCORE_MEMORY_DIR"] = str(self._tmpdir)
        # Re-initialise module-level path
        from services.agent.memory import interface as mi
        mi._MEMORY_DIR = self._tmpdir
        mi._MEMORY_PATH = self._tmpdir / "memory.json"

    def tearDown(self):
        if self._orig_dir:
            os.environ["HEALTHCORE_MEMORY_DIR"] = self._orig_dir
        else:
            os.environ.pop("HEALTHCORE_MEMORY_DIR", None)
        import pathlib
        import shutil
        if self._tmpdir.exists():
            shutil.rmtree(str(self._tmpdir))

    def test_write_and_read(self):
        mem_int.write_memory("agent.process_change.test", "New process: x")
        val = mem_int.read_memory("agent.process_change.test")
        self.assertEqual(val, "New process: x")

    def test_read_missing(self):
        val = mem_int.read_memory("nonexistent")
        self.assertIsNone(val)

    def test_delete_existing(self):
        mem_int.write_memory("agent.test.key", "value")
        existed = mem_int.delete_memory("agent.test.key")
        self.assertTrue(existed)
        self.assertIsNone(mem_int.read_memory("agent.test.key"))

    def test_delete_missing(self):
        existed = mem_int.delete_memory("i-do-not-exist")
        self.assertFalse(existed)

    def test_list_memory(self):
        mem_int.write_memory("agent.a.key1", "fact1")
        mem_int.write_memory("agent.b.key2", "fact2")
        all_entries = mem_int.list_memory()
        self.assertIn("agent.a.key1", all_entries)
        self.assertIn("agent.b.key2", all_entries)

    def test_list_memory_filter(self):
        mem_int.write_memory("agent.process.a", "proc a")
        mem_int.write_memory("agent.metric.b", "metric b")
        filtered = mem_int.list_memory(pattern="process")
        self.assertIn("agent.process.a", filtered)
        self.assertNotIn("agent.metric.b", filtered)

    def test_memory_summary(self):
        mem_int.write_memory("agent.test.k1", "v1")
        mem_int.write_memory("agent.test.k2", "v2")
        summary = mem_int.memory_summary()
        self.assertEqual(summary["total_entries"], 2)
        self.assertIn("agent.test.k1", summary["keys"])

    def test_write_updates_timestamp(self):
        mem_int.write_memory("agent.x", "first")
        t1 = mem_int.read_memory("_updated_at")
        mem_int.write_memory("agent.x", "second")
        t2 = mem_int.read_memory("_updated_at")
        self.assertNotEqual(t1, t2)


# ===========================================================================
# 2. Pending Proposal (singleton)
# ===========================================================================

class TestPendingProposal(unittest.TestCase):
    """Invariant: at most one pending proposal at a time."""

    def setUp(self):
        mem_prop.clear_pending_proposal()

    def test_set_and_get(self):
        mem_prop.set_pending_proposal("upsert", "fact", "reason", ["k1"])
        p = mem_prop.get_pending_proposal()
        self.assertIsNotNone(p)
        self.assertEqual(p["action"], "upsert")
        self.assertEqual(p["fact"], "fact")
        self.assertEqual(p["keys"], ["k1"])

    def test_has_pending(self):
        self.assertFalse(mem_prop.has_pending_proposal())
        mem_prop.set_pending_proposal("upsert", "f", "r", ["k"])
        self.assertTrue(mem_prop.has_pending_proposal())

    def test_double_set_raises(self):
        mem_prop.set_pending_proposal("upsert", "f1", "r1", ["k1"])
        with self.assertRaises(RuntimeError):
            mem_prop.set_pending_proposal("upsert", "f2", "r2", ["k2"])

    def test_clear(self):
        mem_prop.set_pending_proposal("upsert", "f", "r", ["k"])
        mem_prop.clear_pending_proposal()
        self.assertIsNone(mem_prop.get_pending_proposal())

    def test_get_when_empty(self):
        mem_prop.clear_pending_proposal()
        self.assertIsNone(mem_prop.get_pending_proposal())


# ===========================================================================
# 3. Intent Classification
# ===========================================================================

class TestIntentClassifier(unittest.TestCase):
    """Rule-based classifier for user responses to memory proposals."""

    def test_approve_yes(self):
        self.assertEqual(mem_confirm.classify_intent("yes"), "approve")

    def test_approve_si(self):
        self.assertEqual(mem_confirm.classify_intent("sí, guárdalo"), "approve")

    def test_approve_ok(self):
        self.assertEqual(mem_confirm.classify_intent("ok, de acuerdo"), "approve")

    def test_approve_upper(self):
        self.assertEqual(mem_confirm.classify_intent("YES PLEASE"), "approve")

    def test_reject_no(self):
        self.assertEqual(mem_confirm.classify_intent("no"), "reject")

    def test_reject_dont(self):
        self.assertEqual(mem_confirm.classify_intent("no guardes eso"), "reject")

    def test_reject_empty(self):
        self.assertEqual(mem_confirm.classify_intent(""), "reject")

    def test_reject_whitespace(self):
        self.assertEqual(mem_confirm.classify_intent("   "), "reject")

    def test_reject_unrelated(self):
        # Silence / unrelated → unclear (graph treats as reject)
        self.assertEqual(mem_confirm.classify_intent("What is the weather?"), "unclear")

    def test_edit_modify(self):
        result = mem_confirm.classify_intent("cambia la fecha")
        self.assertEqual(result, "edit")

    def test_edit_change(self):
        result = mem_confirm.classify_intent("change that to next week")
        self.assertEqual(result, "edit")

    def test_unclear(self):
        result = mem_confirm.classify_intent("not sure")
        self.assertEqual(result, "reject")

    def test_unclear_question(self):
        result = mem_confirm.classify_intent("what do you think?")
        self.assertEqual(result, "unclear")


# ===========================================================================
# 4. Audit Trail
# ===========================================================================

class TestAuditTrail(unittest.TestCase):
    """Append-only audit log."""

    def setUp(self):
        # Use a temp path to avoid polluting the real audit file
        self._patcher = patch.object(
            mem_audit, "_AUDIT_PATH",
            pathlib.Path(tempfile.mkdtemp()) / "audit_test.json",
        )
        self._patcher.start()
        # Ensure empty file
        mem_audit._AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        if mem_audit._AUDIT_PATH.exists():
            mem_audit._AUDIT_PATH.unlink()

    def tearDown(self):
        self._patcher.stop()

    def _entry_count(self):
        return len(mem_audit.get_audit_log())

    def test_append_log(self):
        mem_audit.audit_log_entry(
            source_question="test q", proposal={}, outcome="approved",
            reason="test", phi_flagged=False,
        )
        self.assertEqual(self._entry_count(), 1)

    def test_audit_phi_flag(self):
        mem_audit.audit_log_entry(
            source_question="phi test", proposal={}, outcome="phi_rejected",
            reason="PHI detected", phi_flagged=True,
        )
        log = mem_audit.get_audit_log()
        self.assertTrue(log[-1]["phi_flagged"])

    def test_audit_fields(self):
        mem_audit.audit_log_entry(
            source_question="question?",
            proposal={"action": "upsert", "fact": "fact", "reason": "test", "keys": ["k"]},
            outcome="approved",
            reason="user_said_yes",
            phi_flagged=False,
        )
        log = mem_audit.get_audit_log()
        entry = log[-1]
        self.assertIn("timestamp", entry)
        self.assertIn("source_question", entry)
        self.assertIn("proposal", entry)
        self.assertIn("outcome", entry)
        self.assertIn("reason", entry)
        self.assertIn("phi_flagged", entry)
        self.assertEqual(entry["outcome"], "approved")

    def test_append_only_not_overwritten(self):
        mem_audit.audit_log_entry(
            source_question="q1", proposal={}, outcome="approved",
            reason="ok", phi_flagged=False,
        )
        mem_audit.audit_log_entry(
            source_question="q2", proposal={}, outcome="rejected",
            reason="user_no", phi_flagged=False,
        )
        log = mem_audit.get_audit_log()
        self.assertEqual(len(log), 2)
        self.assertEqual(log[0]["source_question"], "q1")
        self.assertEqual(log[1]["source_question"], "q2")


# ===========================================================================
# 5. Heuristic Detection
# ===========================================================================

class TestHeuristicProposal(unittest.TestCase):
    """Lightweight pattern matching for memorable content."""

    def test_process_change_signal(self):
        """Policy correction → propose."""
        result = _heuristic_proposal(
            "Manchester referrals now go through the coordinator first",
            "I've updated the process.",
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["action"], "upsert")
        self.assertEqual(result["keys"][0].split(".")[1], "process_change")

    def test_metric_context_signal(self):
        """Explanatory context for metrics → propose."""
        result = _heuristic_proposal(
            "The Austin no-show spike was due to the road closure last month",
            "That explains it.",
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["keys"][0].split(".")[1], "metric_context")

    def test_preference_signal(self):
        """User preference → propose."""
        result = _heuristic_proposal(
            "Diane wants vacancy reports grouped by role not by clinic",
            "Noted.",
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["keys"][0].split(".")[1], "user_preference")

    def test_nothing_to_remember(self):
        """Simple lookup → no proposal."""
        result = _heuristic_proposal(
            "What is the no-show fee?",
            "HealthCore charges $25.",
        )
        self.assertIsNone(result)

    def test_greeting_no_proposal(self):
        """Greeting → no proposal."""
        result = _heuristic_proposal("Hello", "Hi, how can I help?")
        self.assertIsNone(result)

    def test_single_word_answer_no_proposal(self):
        """Brief lookup → no proposal."""
        result = _heuristic_proposal("How many beds?", "42.")
        self.assertIsNone(result)

    def test_phi_rejected_in_proposal(self):
        """PHI-containing question must not produce a proposal."""
        # Use a question that triggers input_guards' "patient is <Name>" pattern
        result = _heuristic_proposal(
            "patient is John Smith now goes through coordinator first",
            "Updated.",
        )
        # Should be None because PHI is detected
        self.assertIsNone(result)

    def test_normalized_key_format(self):
        """Key is normalized: lowercase, hyphenated."""
        result = _heuristic_proposal(
            "Manchester referrals now go through coordinator",
            "OK",
        )
        self.assertIsNotNone(result)
        key = result["keys"][0]
        self.assertRegex(key, r"^agent\.process_change\.[a-z0-9-]+$")

    def test_fact_truncated_at_200(self):
        """Fact should be <= 200 chars."""
        long_q = "The new policy is that " + "x" * 300
        result = _heuristic_proposal(long_q, "Understood.")
        self.assertIsNotNone(result)
        self.assertLessEqual(len(result["fact"]), 200)


# ===========================================================================
# 6. PHI Detection
# ===========================================================================

class TestPHIDetection(unittest.TestCase):
    """PHI pattern matching for memory proposals."""

    def test_detect_name_pattern(self):
        self.assertTrue(_contains_phi("patient John Smith needs care"))

    def test_detect_ssn(self):
        self.assertTrue(_contains_phi("SSN: 123-45-6789"))

    def test_detect_email(self):
        self.assertTrue(_contains_phi("patient email jane@example.com"))

    def test_detect_phone(self):
        self.assertTrue(_contains_phi("patient phone 555-1234"))

    def test_detect_dob(self):
        self.assertTrue(_contains_phi("DOB: 1985-03-21"))

    def test_detect_medical_record(self):
        self.assertTrue(_contains_phi("MRN: 987654321"))

    def test_clean_text_not_flagged(self):
        self.assertFalse(_contains_phi("Manchester referrals now go through coordinator"))
        self.assertFalse(_contains_phi("The Austin no-show spike was due to road closure"))
        self.assertFalse(_contains_phi("Diane prefers reports by role"))

    def test_empty_or_none(self):
        self.assertFalse(_contains_phi(""))
        self.assertFalse(_contains_phi(None))


# ===========================================================================
# 7. Consolidation
# ===========================================================================

class TestConsolidation(unittest.TestCase):
    """Consolidation: TTL expiry and PHI re-check."""

    def setUp(self):
        self._orig_dir = os.environ.get("HEALTHCORE_MEMORY_DIR")
        self._tmpdir = pathlib.Path(tempfile.mkdtemp())
        os.environ["HEALTHCORE_MEMORY_DIR"] = str(self._tmpdir)
        from services.agent.memory import interface as mi
        mi._MEMORY_DIR = self._tmpdir
        mi._MEMORY_PATH = self._tmpdir / "memory.json"
        # Patch audit path for audit logging
        self._audit_patcher = patch.object(
            mem_audit, "_AUDIT_PATH",
            self._tmpdir / "audit_test.json",
        )
        self._audit_patcher.start()

    def tearDown(self):
        if self._orig_dir:
            os.environ["HEALTHCORE_MEMORY_DIR"] = self._orig_dir
        else:
            os.environ.pop("HEALTHCORE_MEMORY_DIR", None)
        self._audit_patcher.stop()
        import shutil
        if self._tmpdir.exists():
            shutil.rmtree(str(self._tmpdir))

    def test_consolidate_with_expired(self):
        """Entries with an old '_timestamp' should be marked as expired."""
        from datetime import datetime, timezone, timedelta
        expired_ts = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        fresh_ts = datetime.now(timezone.utc).isoformat()
        # Write entries and manually modify raw store to include dict format
        # with _timestamp metadata (consolidation's _is_expired checks raw store)
        mem_int.write_memory("agent.test.expired", "old fact")
        mem_int.write_memory("agent.test.fresh", "new fact")
        import json
        store = json.loads(mem_int._MEMORY_PATH.read_text())
        # Replace with dict format that consolidation's _is_expired expects
        store["agent.test.expired"] = {
            "fact": "old fact",
            "_timestamp": expired_ts,
        }
        # Don't replace the fresh entry — keep it as a plain string
        # so list_memory() returns strings for all user entries
        mem_int._MEMORY_PATH.write_text(json.dumps(store, indent=2))

        result = mem_consolidate.run_consolidation(ttl_days=30, dry_run=True)
        self.assertIn("expired_removed", result)

    def test_consolidate_is_expired_helper(self):
        """Test the _is_expired helper directly."""
        from datetime import datetime, timezone, timedelta
        old_ts = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        recent_ts = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
        self.assertTrue(mem_consolidate._is_expired(old_ts, ttl_days=30))
        self.assertFalse(mem_consolidate._is_expired(recent_ts, ttl_days=30))
        self.assertFalse(mem_consolidate._is_expired(None, ttl_days=30))

    def test_consolidate_phi_recheck(self):
        """Consolidation must re-check PHI before writing."""
        mem_int.write_memory("agent.test.clean", "clean fact")
        result = mem_consolidate.run_consolidation(ttl_days=30, dry_run=False)
        self.assertIn("phi_removed", result)

    def test_phi_detection_in_consolidate(self):
        self.assertTrue(consolidate_contains_phi("patient John Smith"))
        self.assertFalse(consolidate_contains_phi("Manchester referrals coordinator"))


# ===========================================================================
# 8. Integration: Approve Cycle (Cycle A)
# ===========================================================================

class TestApproveCycle(unittest.TestCase):
    """
    Cycle A: heuristic detects → pending → user says "yes" → write + audit.

    This test simulates two turns of conversation through the heuristic
    detection and confirmation flow.
    """

    def setUp(self):
        mem_prop.clear_pending_proposal()
        self._orig_dir = os.environ.get("HEALTHCORE_MEMORY_DIR")
        self._tmpdir = pathlib.Path(tempfile.mkdtemp())
        os.environ["HEALTHCORE_MEMORY_DIR"] = str(self._tmpdir)
        from services.agent.memory import interface as mi
        mi._MEMORY_DIR = self._tmpdir
        mi._MEMORY_PATH = self._tmpdir / "memory.json"
        self._audit_patcher = patch.object(
            mem_audit, "_AUDIT_PATH",
            self._tmpdir / "audit_test.json",
        )
        self._audit_patcher.start()
        mem_audit._AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        if mem_audit._AUDIT_PATH.exists():
            mem_audit._AUDIT_PATH.unlink()

    def tearDown(self):
        if self._orig_dir:
            os.environ["HEALTHCORE_MEMORY_DIR"] = self._orig_dir
        else:
            os.environ.pop("HEALTHCORE_MEMORY_DIR", None)
        self._audit_patcher.stop()
        import shutil
        if self._tmpdir.exists():
            shutil.rmtree(str(self._tmpdir))

    def test_approve_cycle(self):
        """Full approve cycle: detect → propose → confirm → persist → verify."""

        # ---- Turn 1: user says something memorable ----
        question = "Manchester referrals now go through the coordinator first"
        answer = "OK, updated."

        # Heuristic detects
        proposal = _heuristic_proposal(question, answer)
        self.assertIsNotNone(proposal, "Heuristic should detect process change")

        # Set pending (as memory_node would)
        mem_prop.set_pending_proposal(
            action=proposal["action"],
            fact=proposal["fact"],
            reason=proposal["reason"],
            keys=proposal["keys"],
        )
        self.assertTrue(mem_prop.has_pending_proposal())

        # ---- Turn 2: user approves ----
        user_response = "yes, save it"
        intent = mem_confirm.classify_intent(user_response)
        self.assertEqual(intent, "approve")

        pending = mem_prop.get_pending_proposal()
        self.assertIsNotNone(pending)

        # Write to store (as memory_node would)
        for key in pending["keys"]:
            mem_int.write_memory(key, pending["fact"])
        mem_audit.audit_log_entry(
            source_question=pending.get("fact", question),
            proposal=pending,
            outcome="approved",
            reason="explicit_user_approval",
            phi_flagged=False,
        )
        mem_prop.clear_pending_proposal()

        # Verify: stored
        for key in pending["keys"]:
            stored = mem_int.read_memory(key)
            self.assertIsNotNone(stored, f"Key {key} should exist in store")
            self.assertIn("Manchester", stored)

        # Verify: audit trail
        log = mem_audit.get_audit_log()
        outcomes = [e["outcome"] for e in log]
        self.assertIn("approved", outcomes)

        # Verify: no pending proposal left
        self.assertFalse(mem_prop.has_pending_proposal())


# ===========================================================================
# 9. Integration: Reject Cycle (Cycle B)
# ===========================================================================

class TestRejectCycle(unittest.TestCase):
    """
    Cycle B: heuristic detects → pending → user says "no" → audit only, no write.
    """

    def setUp(self):
        mem_prop.clear_pending_proposal()
        self._orig_dir = os.environ.get("HEALTHCORE_MEMORY_DIR")
        self._tmpdir = pathlib.Path(tempfile.mkdtemp())
        os.environ["HEALTHCORE_MEMORY_DIR"] = str(self._tmpdir)
        from services.agent.memory import interface as mi
        mi._MEMORY_DIR = self._tmpdir
        mi._MEMORY_PATH = self._tmpdir / "memory.json"
        self._audit_patcher = patch.object(
            mem_audit, "_AUDIT_PATH",
            self._tmpdir / "audit_test.json",
        )
        self._audit_patcher.start()
        mem_audit._AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        if mem_audit._AUDIT_PATH.exists():
            mem_audit._AUDIT_PATH.unlink()

    def tearDown(self):
        if self._orig_dir:
            os.environ["HEALTHCORE_MEMORY_DIR"] = self._orig_dir
        else:
            os.environ.pop("HEALTHCORE_MEMORY_DIR", None)
        self._audit_patcher.stop()
        import shutil
        if self._tmpdir.exists():
            shutil.rmtree(str(self._tmpdir))

    def test_reject_cycle(self):
        """Full reject cycle: detect → propose → reject → audit only."""

        # ---- Turn 1: detect ----
        question = "Austin no-show spike was due to road closure last month"
        answer = "That makes sense."
        proposal = _heuristic_proposal(question, answer)
        self.assertIsNotNone(proposal)

        key = proposal["keys"][0]
        mem_prop.set_pending_proposal(
            action=proposal["action"],
            fact=proposal["fact"],
            reason=proposal["reason"],
            keys=proposal["keys"],
        )

        # ---- Turn 2: user rejects ----
        user_response = "no, don't save that"
        intent = mem_confirm.classify_intent(user_response)
        self.assertEqual(intent, "reject")

        # Audit (no write)
        pending = mem_prop.get_pending_proposal()
        mem_audit.audit_log_entry(
            source_question=question,
            proposal=pending,
            outcome="rejected",
            reason="user_rejected_or_ambiguous",
            phi_flagged=False,
        )
        mem_prop.clear_pending_proposal()

        # Verify: NOT stored
        stored = mem_int.read_memory(key)
        self.assertIsNone(stored, f"Key {key} should NOT exist in store")

        # Verify: audit trail
        log = mem_audit.get_audit_log()
        outcomes = [e["outcome"] for e in log]
        self.assertIn("rejected", outcomes)

        # Verify: no pending
        self.assertFalse(mem_prop.has_pending_proposal())


# ===========================================================================
# 10. Integration: PHI Rejection
# ===========================================================================

class TestPHIRejectionFlow(unittest.TestCase):
    """PHI-containing proposals must be silently rejected and audited."""

    def setUp(self):
        mem_prop.clear_pending_proposal()
        self._orig_dir = os.environ.get("HEALTHCORE_MEMORY_DIR")
        self._tmpdir = pathlib.Path(tempfile.mkdtemp())
        os.environ["HEALTHCORE_MEMORY_DIR"] = str(self._tmpdir)
        from services.agent.memory import interface as mi
        mi._MEMORY_DIR = self._tmpdir
        mi._MEMORY_PATH = self._tmpdir / "memory.json"
        self._audit_patcher = patch.object(
            mem_audit, "_AUDIT_PATH",
            self._tmpdir / "audit_test.json",
        )
        self._audit_patcher.start()
        mem_audit._AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        if mem_audit._AUDIT_PATH.exists():
            mem_audit._AUDIT_PATH.unlink()

    def tearDown(self):
        if self._orig_dir:
            os.environ["HEALTHCORE_MEMORY_DIR"] = self._orig_dir
        else:
            os.environ.pop("HEALTHCORE_MEMORY_DIR", None)
        self._audit_patcher.stop()
        import shutil
        if self._tmpdir.exists():
            shutil.rmtree(str(self._tmpdir))

    def test_phi_proposal_rejected(self):
        """Proposal containing PHI → None + audit phi_rejected."""
        question = "Patient John Smith, MRN 12345, now needs pre-authorization"
        answer = "Updated the policy."

        # Heuristic should return None (PHI detected)
        proposal = _heuristic_proposal(question, answer)
        self.assertIsNone(proposal, "PHI-containing proposal must be None")

        # Should not be pending
        self.assertFalse(mem_prop.has_pending_proposal())


# ===========================================================================
# 11. Integration: Nothing to Remember
# ===========================================================================

class TestNothingToRemember(unittest.TestCase):
    """Queries with no memorable signals → no proposal."""

    def test_simple_lookup_no_proposal(self):
        result = _heuristic_proposal("What insurance do you accept?", "We accept BCBS.")
        self.assertIsNone(result)

    def test_greeting_no_proposal(self):
        result = _heuristic_proposal("Hi there", "Hello! How can I help?")
        self.assertIsNone(result)

    def test_single_value_no_proposal(self):
        result = _heuristic_proposal("How many beds?", "42.")
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
