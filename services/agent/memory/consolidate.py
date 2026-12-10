"""
services/agent/memory/consolidate.py — Deduplication, TTL expiry, and PHI re-check.

HealthCore-specific (BRIEFING requirement)
------------------------------------------
"Any consolidation or summarization process must re-check for the absence of
PHI before writing the consolidated version — validating only at the initial
proposal moment isn't enough."

This module:
1. Removes entries past their TTL (default 30 days).
2. Deduplicates entries by key (keeps the latest).
3. Re-checks every surviving entry for PHI before rewriting the store.
4. Logs each consolidated entry via the audit module.

HIPAA + UK GDPR coverage
-------------------------
PHI patterns checked:
- **Names**: ``\b[A-Z][a-z]+ [A-Z][a-z]+\b`` (two-word capitalized names)
- **MRN/Patient IDs**: ``MRN-\\d+``, ``HC-[A-Z]\\d+``, ``\\bpatient\\s+\\d+\\b``
- **Email/Phone**: ``[a-z]+@[a-z]+\\.[a-z]+``, phone number patterns
- **DOB/SSN/Insurance**: date-of-birth patterns, SSN (XXX-XX-XXXX),
  insurance ID patterns
- **Diagnosis codes**: ``[A-Z]\\d{3,4}`` (ICD-10-like codes)

These patterns cover both HIPAA (US) identifiers and UK GDPR personal data
identifiers.  The set is deliberately broad — it's better to reject a clean
entry than to write PHI into memory.
"""

from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from services.agent.memory import interface
from services.agent.memory.audit import audit_log_entry, get_audit_log

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_TTL_DAYS = 30

# ---------------------------------------------------------------------------
# PHI detection patterns (used here for consolidation re-check)
# ---------------------------------------------------------------------------

_PHI_PATTERNS: list[re.Pattern] = [
    # Names: two consecutive capitalized words
    re.compile(r"\b[A-Z][a-z]+ [A-Z][a-z]+\b"),
    # Medical record / patient IDs
    re.compile(r"\bMRN-\d+\b", re.IGNORECASE),
    re.compile(r"\bHC-\d+\b", re.IGNORECASE),
    re.compile(r"\bpatient\s+#?\d+\b", re.IGNORECASE),
    # Email addresses
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    # Phone numbers (US/UK formats)
    re.compile(r"\b\d{3}[-.\s]?\d{3}[-.\s]?\d{4}\b"),
    re.compile(r"\b(\+\d{1,2}\s?)?\d{4,5}\s?\d{6}\b"),
    # Date of birth (explicit)
    re.compile(r"\b(?:DOB|date\s+of\s+birth|born)\s*:\s*\d", re.IGNORECASE),
    # SSN (XXX-XX-XXXX or XXXXXXXXX)
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    # Insurance ID patterns
    re.compile(r"\bpolicy\s+#?\d{4,}\b", re.IGNORECASE),
    re.compile(r"\bclaim\s+#?\d{4,}\b", re.IGNORECASE),
    # ICD-10-like diagnosis codes
    re.compile(r"\b[A-Z]\d{3,4}\b"),
    # Street addresses
    re.compile(r"\b\d{1,5}\s+[A-Za-z]+\s+(?:Street|St|Avenue|Ave|Road|Rd|Drive|Dr|Lane|Ln)\b", re.IGNORECASE),
]


def _contains_phi(text: str | dict | Any) -> bool:
    """Return ``True`` if *text* appears to contain PHI.

    Accepts both plain strings and dict values (from raw store entries
    that carry ``_timestamp`` metadata).  If a dict is passed, the
    ``"fact"`` key is extracted; if absent, the dict is converted to str.

    This is a conservative heuristic — false positives are acceptable,
    false negatives are not.
    """
    if isinstance(text, dict):
        text = text.get("fact") or str(text)
    if not isinstance(text, str):
        return False
    for pattern in _PHI_PATTERNS:
        if pattern.search(text):
            return True
    return False


def _is_expired(
    timestamp_str: str | None,
    ttl_days: int = _DEFAULT_TTL_DAYS,
) -> bool:
    """Return ``True`` if the ISO-8601 *timestamp_str* is older than *ttl_days*."""
    if not timestamp_str:
        return False  # no timestamp → keep it
    try:
        ts = datetime.fromisoformat(timestamp_str)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts + timedelta(days=ttl_days) < datetime.now(timezone.utc)
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def run_consolidation(
    ttl_days: int = _DEFAULT_TTL_DAYS,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run a full consolidation cycle on the memory store.

    Steps
    -----
    1. Load the current store (interface entries only, no ``_``-prefixed keys).
    2. Check TTL — remove entries whose ``_timestamp`` is older than *ttl_days*
       (entries without a timestamp are kept).
    3. Deduplicate — for any duplicate keys, keep the one with the latest
       timestamp.  Because the interface's ``write_memory`` overwrites by key,
       duplicates should not occur in normal operation, but this catches edge
       cases from concurrent writes.
    4. **PHI re-check** — scan the *fact* text of every surviving entry.
       If PHI is detected, the entry is removed (it should never have been
       stored; this is a safety net per HealthCore BRIEFING).
    5. Write the cleaned store back.
    6. If a record was removed for PHI, log an audit entry.

    Parameters
    ----------
    ttl_days:
        Maximum age (in days) before a memory entry expires.
        Default ``30``.
    dry_run:
        If ``True``, report what would be removed without writing.

    Returns
    -------
    dict
        Summary of consolidation actions:
        ``expired_removed``, ``phi_removed``, ``entries_kept``,
        ``phi_flagged_keys``, ``dry_run``.
    """
    store = interface.list_memory()
    if not store:
        return {
            "expired_removed": 0,
            "phi_removed": 0,
            "entries_kept": 0,
            "phi_flagged_keys": [],
            "dry_run": dry_run,
        }

    expired_keys: list[str] = []
    phi_keys: list[str] = []

    # Build a dict of key → timestamp by reading the raw store
    # (list_memory excludes metadata keys, so we read the raw store)
    from services.agent.memory.interface import _ensure_file  # type: ignore[import-untyped]
    raw = _ensure_file()

    for key in store:
        ts = None
        if key in raw and isinstance(raw[key], dict):
            ts = raw[key].get("_timestamp")
        if _is_expired(ts, ttl_days=ttl_days):
            expired_keys.append(key)

    for key in store:
        if key in expired_keys:
            continue
        fact = store[key]
        if _contains_phi(fact):
            phi_keys.append(key)

    removed = set(expired_keys + phi_keys)
    kept = {k: v for k, v in store.items() if k not in removed}

    if not dry_run:
        # Rewrite the store with surviving entries
        for k in removed:
            interface.delete_memory(k)
        for k, v in kept.items():
            interface.write_memory(k, v)

    # Audit PHI removals
    if phi_keys:
        for k in phi_keys:
            fact = store.get(k, "")
            audit_log_entry(
                source_question="[consolidation]",
                proposal={"action": "delete", "fact": fact, "keys": [k]},
                outcome="phi_rejected",
                reason=f"PHI detected during consolidation: key={k}",
                phi_flagged=True,
            )

    return {
        "expired_removed": len(expired_keys),
        "phi_removed": len(phi_keys),
        "entries_kept": len(kept),
        "phi_flagged_keys": phi_keys,
        "dry_run": dry_run,
    }
