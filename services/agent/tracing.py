"""
services/agent/tracing.py — Trace utilities for the HealthCore LangGraph agent.

Every graph execution appends a ``trace_id`` and structured log entries that
can be inspected later for debugging or compliance.
"""

import datetime
import json
import os
import pathlib
import uuid

_TRACE_DIR = pathlib.Path(os.getenv("HEALTHCORE_TRACE_DIR", "/tmp/agent-traces"))


def new_trace_id() -> str:
    """Return a unique human-readable trace identifier."""
    ts = datetime.datetime.now(tz=datetime.timezone.utc).strftime("%Y%m%dT%H%M%S")
    short = uuid.uuid4().hex[:8]
    return f"run-{ts}-{short}"


def persist_trace(trace_id: str, state: dict) -> str:
    """Write the final state (including ``trace_steps``) to a JSON file.

    Returns the path to the saved trace file.
    """
    _TRACE_DIR.mkdir(parents=True, exist_ok=True)
    path = _TRACE_DIR / f"{trace_id}.json"

    snapshot = {
        "trace_id": trace_id,
        "question": state.get("question"),
        "answer": state.get("answer"),
        "retrieved_context_count": (
            len(state["retrieved_context"]) if state.get("retrieved_context") else 0
        ),
        "error": state.get("error"),
        "trace_steps": state.get("trace_steps", []),
    }

    with open(path, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, indent=2, default=str, ensure_ascii=False)

    return str(path)
