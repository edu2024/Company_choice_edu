"""
services/agent/memory/interface.py — Read/write/delete/list against the KV store.

Backend
-------
JSON file-backed dictionary stored at ``data/agent/memory.json``.

Why KV for HealthCore
---------------------
- The agent remembers short factual corrections, process updates, and user
  preferences — all key-value shaped facts (e.g. ``referral-process.manchester``
  → ``"coordinator-before-specialist"``).
- No semantic retrieval needed: at session start or when relevant, the agent
  loads memory by known keys.  A VectorDB would add operational overhead
  without a matching need in the BRIEFING.
- JSON file persistence survives container restarts without an external daemon.
  (Production would swap this for Redis, but the interface stays the same.)
"""

from __future__ import annotations

import json
import os
import pathlib
import threading
from datetime import datetime, timezone
from typing import Any

_MEMORY_DIR = pathlib.Path(
    os.getenv("HEALTHCORE_MEMORY_DIR", "data/agent")
)
_MEMORY_PATH = _MEMORY_DIR / "memory.json"

_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _ensure_file() -> dict[str, Any]:
    """Read the memory file; return empty dict if missing or corrupt."""
    if not _MEMORY_PATH.exists():
        return {}
    try:
        with open(_MEMORY_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return {}
        return raw
    except (json.JSONDecodeError, OSError):
        return {}


def _persist(data: dict[str, Any]) -> None:
    """Atomically write the memory dict to disk."""
    _MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _MEMORY_PATH.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    tmp.replace(_MEMORY_PATH)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def read_memory(key: str) -> str | None:
    """Read a single memory entry by *key*.

    Returns ``None`` when the key does not exist.
    """
    with _lock:
        store = _ensure_file()
        val = store.get(key)
    return val


def write_memory(key: str, fact: str) -> None:
    """Write (or overwrite) a single memory *key* with *fact*.

    Atomic: the full file is rewritten on each call.  For the expected
    low write volume (one per confirmed proposal) this is acceptable.
    """
    with _lock:
        store = _ensure_file()
        store[key] = fact
        store["_updated_at"] = datetime.now(timezone.utc).isoformat()
        _persist(store)


def delete_memory(key: str) -> bool:
    """Delete *key* from memory.  Returns ``True`` if it existed."""
    with _lock:
        store = _ensure_file()
        existed = key in store
        if existed:
            del store[key]
            store["_updated_at"] = datetime.now(timezone.utc).isoformat()
            _persist(store)
    return existed


def list_memory(pattern: str | None = None) -> dict[str, str]:
    """Return all memory entries (key → fact).

    If *pattern* is given, filter keys containing that substring
    (case-insensitive).

    Values are coerced to ``str`` so that entries stored as dicts
    (e.g. with ``_timestamp`` metadata) return the ``"fact"`` key.
    """
    with _lock:
        store = _ensure_file()
        entries: dict[str, str] = {}
        for k, v in store.items():
            if k.startswith("_"):
                continue
            if isinstance(v, dict):
                # Entry with metadata: extract fact string
                fact_val = v.get("fact", "")
                entries[k] = str(fact_val) if fact_val is not None else str(v)
            else:
                entries[k] = str(v) if v is not None else ""
    if pattern:
        pat = pattern.lower()
        entries = {k: v for k, v in entries.items() if pat in k.lower()}
    return entries


def memory_summary() -> dict[str, Any]:
    """Return a summary of the memory store (count, keys, last updated)."""
    with _lock:
        store = _ensure_file()
        entries = {k: v for k, v in store.items() if not k.startswith("_")}
        updated = store.get("_updated_at", "never")
    return {
        "total_entries": len(entries),
        "keys": sorted(entries.keys()),
        "last_updated": updated,
    }


def _clear_all_for_tests() -> None:
    """Reset memory to empty.  **Only used by tests.**"""
    with _lock:
        if _MEMORY_PATH.exists():
            _MEMORY_PATH.unlink()
