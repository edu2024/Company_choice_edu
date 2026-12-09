"""Invocation logging for the Company-Tools MCP server.

Every tool call is recorded as a structured JSON log line containing
timestamp, client_id (if available), tool name, input summary, result
status, and duration.  Logs are written to a file specified by the
``MCP_INVOCATION_LOG`` environment variable (default:
``company_tools_invocations.jsonl``).
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

logger = logging.getLogger(__name__)

_LOG_FILE = os.getenv(
    "MCP_INVOCATION_LOG",
    "company_tools_invocations.jsonl",
)

# Simple in-memory ring-buffer for the last N invocations (for health checks)
_RING_BUFFER: list[dict[str, Any]] = []
_MAX_RING = 100


def log_invocation(
    tool: str,
    action: str | None = None,
    ticket_id: str | None = None,
    item_id: str | None = None,
    success: bool = True,
    duration_ms: int = 0,
    client_id: str | None = None,
    error_code: str | None = None,
    **extra: Any,
) -> None:
    """Record one structured invocation log entry.

    Parameters
    ----------
    tool : str
        Tool name (e.g. ``manage_incident_ticket``).
    action : str or None
        Sub-action (e.g. ``create``, ``list_items``).
    ticket_id : str or None
        Incident ticket identifier (incidents tool).
    item_id : str or None
        Inventory item identifier (inventory tool).
    success : bool
        Whether the call completed without an application-level error.
    duration_ms : int
        Server-side processing time in milliseconds.
    client_id : str or None
        OAuth client identifier, if available from the request context.
    error_code : str or None
        Machine-readable error code on failure.
    **extra
        Any additional key-value pairs to include.
    """
    entry: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "tool": tool,
        "action": action,
        "success": success,
        "duration_ms": duration_ms,
    }
    if ticket_id:
        entry["ticket_id"] = ticket_id
    if item_id:
        entry["item_id"] = item_id
    if client_id:
        entry["client_id"] = client_id
    if error_code:
        entry["error_code"] = error_code
    if extra:
        entry.update(extra)

    # Write to JSONL file (append)
    try:
        with open(_LOG_FILE, "a") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")
    except OSError as exc:
        logger.warning("Failed to write invocation log: %s", exc)

    # Keep ring buffer
    _RING_BUFFER.append(entry)
    if len(_RING_BUFFER) > _MAX_RING:
        _RING_BUFFER.pop(0)


def recent_invocations(n: int = 10) -> list[dict[str, Any]]:
    """Return the most recent *n* invocation log entries."""
    return list(_RING_BUFFER[-n:])
