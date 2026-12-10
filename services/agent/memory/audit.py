"""
services/agent/memory/audit.py — Append-only audit trail for memory proposals.

Every proposal outcome is logged with:
    - ``timestamp``          — When the event happened (ISO-8601 UTC)
    - ``source_question``    — The user's original question (truncated at 500 chars)
    - ``proposal``           — The proposed memory fact / action
    - ``outcome``            — ``"approved"`` | ``"rejected"`` | ``"phi_rejected"``
                              | ``"consolidated"``
    - ``reason``             — Classification reason (e.g. ``"explicit_approval"``,
                              ``"phi_detected"``, ``"silence_reject"``)
    - ``phi_flagged``        — Whether PHI was detected during validation (bool)

HealthCore-specific
-------------------
Because Claire Whitfield (Chief Compliance Officer) requires auditability,
the audit log is **append-only** — entries are never modified or deleted.
The log is stored as a JSON file at ``data/agent/audit.json`` alongside the
memory store, using the same atomic-write pattern.
"""

from __future__ import annotations

import json
import os
import pathlib
import threading
from datetime import datetime, timezone
from typing import Any, Literal

_AUDIT_DIR = pathlib.Path(
    os.getenv("HEALTHCORE_MEMORY_DIR", "data/agent")
)
_AUDIT_PATH = _AUDIT_DIR / "audit.json"

_lock = threading.Lock()

Outcome = Literal["approved", "rejected", "phi_rejected", "consolidated"]


def _ensure_log() -> list[dict[str, Any]]:
    """Read the audit log; return empty list if missing or corrupt."""
    if not _AUDIT_PATH.exists():
        return []
    try:
        with open(_AUDIT_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, list):
            return []
        return raw
    except (json.JSONDecodeError, OSError):
        return []


def _persist(entries: list[dict[str, Any]]) -> None:
    """Atomically write the audit log to disk."""
    _AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _AUDIT_PATH.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)
    tmp.replace(_AUDIT_PATH)


def audit_log_entry(
    source_question: str,
    proposal: dict[str, Any] | None,
    outcome: Outcome,
    reason: str,
    *,
    phi_flagged: bool = False,
) -> None:
    """Append one entry to the audit log.

    Parameters
    ----------
    source_question:
        The user's original question (truncated at 500 characters).
    proposal:
        The memory proposal dict (from ``proposal.get_pending_proposal()``),
        or ``None`` if no proposal was involved.
    outcome:
        ``"approved"`` | ``"rejected"`` | ``"phi_rejected"`` | ``"consolidated"``
    reason:
        Human-readable reason for the outcome.
    phi_flagged:
        Whether PHI was detected during validation.
    """
    entry: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source_question": source_question[:500],
        "proposal": proposal,
        "outcome": outcome,
        "reason": reason,
        "phi_flagged": phi_flagged,
    }
    with _lock:
        log = _ensure_log()
        log.append(entry)
        _persist(log)


def get_audit_log() -> list[dict[str, Any]]:
    """Return the full audit log (newest entries last)."""
    with _lock:
        return _ensure_log()


def _clear_all_for_tests() -> None:
    """Reset audit log to empty.  **Only used by tests.**"""
    with _lock:
        if _AUDIT_PATH.exists():
            _AUDIT_PATH.unlink()
