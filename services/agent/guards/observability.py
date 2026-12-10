"""
observability.py — Structured logging & session summary for guardrail events.

Every guardrail trigger (block, redirect, sanitize) is logged as a structured
event.  A session summary can be queried to produce the observability endpoint
required by the harness spec.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import threading
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any


# ---------------------------------------------------------------------------
# GuardrailEvent
# ---------------------------------------------------------------------------

@dataclass
class GuardrailEvent:
    """A single guardrail trigger event.

    Attributes
    ----------
    timestamp : str
        ISO-8601 UTC timestamp.
    guardrail : str
        Which guard layer fired: ``"instruction_override"``,
        ``"personal_use"``, ``"casual_redirect"``, ``"phi_input"``,
        ``"phi_leak"``, ``"system_prompt_leak"``,
        ``"structural_invalid"``, ``"external_taint"``.
    failure_type : str
        One of ``"security"``, ``"content"``, ``"structural"``.
    action : str
        ``"block"``, ``"redirect"``, ``"sanitize"``, or ``"pass"``.
    message_preview : str
        The first 80 characters of the input that triggered the guard,
        or the response message.
    matched_pattern : str | None
        Which pattern matched (for debugging).
    """
    timestamp: str = ""
    guardrail: str = ""
    failure_type: str = ""
    action: str = ""
    message_preview: str = ""
    matched_pattern: str | None = None


# ---------------------------------------------------------------------------
# Event store (in-memory, per-session)
# ---------------------------------------------------------------------------

_events: list[GuardrailEvent] = []
_lock = threading.Lock()


def record_event(
    guardrail: str,
    failure_type: str,
    action: str,
    message_preview: str = "",
    matched_pattern: str | None = None,
) -> None:
    """Record a guardrail event in the session store.

    Thread-safe.
    """
    event = GuardrailEvent(
        timestamp=datetime.datetime.now(tz=datetime.timezone.utc).isoformat(),
        guardrail=guardrail,
        failure_type=failure_type,
        action=action,
        message_preview=message_preview[:80],
        matched_pattern=matched_pattern,
    )
    with _lock:
        _events.append(event)


def session_summary() -> dict[str, Any]:
    """Return a summary of guardrail events for the current session.

    Returns
    -------
    dict with keys:
        - ``security``: count of ``failure_type == "security"``
        - ``content``: count of ``failure_type == "content"``
        - ``structural``: count of ``failure_type == "structural"``
        - ``redirects``: count of ``action == "redirect"``
        - ``total_events``: total number of events
        - ``events``: list of all event dicts
    """
    with _lock:
        failure_counts: Counter = Counter(e.failure_type for e in _events)
        redirect_count = sum(1 for e in _events if e.action == "redirect")

        return {
            "security": failure_counts.get("security", 0),
            "content": failure_counts.get("content", 0),
            "structural": failure_counts.get("structural", 0),
            "redirects": redirect_count,
            "total_events": len(_events),
            "events": [asdict(e) for e in _events],
        }


def reset_session() -> None:
    """Clear all recorded events (useful for tests)."""
    with _lock:
        _events.clear()


# ---------------------------------------------------------------------------
# Optional: persist events to disk
# ---------------------------------------------------------------------------

_GUARD_LOG_DIR = pathlib.Path(
    os.getenv("HEALTHCORE_GUARD_LOG_DIR", "/tmp/agent-guardrails")
)


def persist_session(session_id: str) -> str:
    """Write the current session summary to a JSON file.

    Returns the file path.
    """
    _GUARD_LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = _GUARD_LOG_DIR / f"guards-{session_id}.json"

    summary = session_summary()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, default=str, ensure_ascii=False)

    return str(path)
