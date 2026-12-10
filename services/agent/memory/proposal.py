"""
services/agent/memory/proposal.py — Pending proposal singleton.

Invariant: at most **one** pending proposal exists at any time.
If the user sends a second message while a proposal is open, the
``classify_intent`` function (``confirm.py``) handles silence/ambiguity
by defaulting to ``"reject"`` — which clears the pending proposal through
the normal flow rather than allowing a second proposal to stack.

This module provides no-op safe accessors so that the graph can call them
even when no proposal is pending.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

# Thread-local singleton (in-memory, not persisted — survives only the
# current session).  Persistence of *confirmed* facts is handled by the
# interface module; the pending proposal itself is ephemeral.
_pending: dict | None = None


def get_pending_proposal() -> dict | None:
    """Return the current pending proposal, or ``None``.

    The proposal is a dict with keys:
        - ``action`` (str): ``"upsert"`` | ``"delete"``
        - ``fact`` (str): the fact the agent wants to remember
        - ``reason`` (str): why it was proposed
        - ``keys`` (list[str]): the key(s) to write
        - ``timestamp`` (str): ISO-8601 when proposed
    """
    return _pending


def set_pending_proposal(
    action: str,
    fact: str,
    reason: str,
    keys: list[str],
) -> None:
    """Set the pending proposal.

    Raises ``RuntimeError`` if a proposal is already pending (call
    :func:`clear_pending_proposal` first, or let the confirm flow
    handle it).
    """
    global _pending
    if _pending is not None:
        raise RuntimeError(
            "A proposal is already pending. "
            "Clear it before setting a new one."
        )
    _pending = {
        "action": action,
        "fact": fact,
        "reason": reason,
        "keys": keys,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def clear_pending_proposal() -> None:
    """Clear the pending proposal (e.g. after confirm/reject)."""
    global _pending
    _pending = None


def has_pending_proposal() -> bool:
    """Return ``True`` if a proposal is waiting for user confirmation."""
    return _pending is not None
