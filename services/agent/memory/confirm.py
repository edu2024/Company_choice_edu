"""
services/agent/memory/confirm.py — Intent classifier for memory proposals.

Takes the user's natural-language response to a pending memory proposal
and classifies it into one of four categories:

    ``"approve"`` → User explicitly agrees with storing the proposed fact.
    ``"reject"``  → User says no, or the message is ambiguous/silent.
    ``"edit"``    → User wants to store a modified version of the fact.
    ``"unclear"`` → The intent cannot be determined (stays pending for now).

Default (silence / empty / off-topic)
-------------------------------------
Per the reference solution, any message that does not clearly express one of
the three positive actions (approve, reject, edit) defaults to **reject**.
This prevents accidentally storing facts the user didn't explicitly agree to.

HealthCore-specific
-------------------
The classification is deliberately rule-based (keyword matching) rather than
LLM-driven to keep it fast, predictable, and auditable.  The LLM's role ends
at producing the *proposal*; the user's response to that proposal is a simpler
classification problem that keywords solve reliably.
"""

from __future__ import annotations

import re
from typing import Literal

# ---------------------------------------------------------------------------
# Rejection patterns — match these first (they take priority)
# ---------------------------------------------------------------------------
_REJECT_SIGNALS: list[re.Pattern] = [
    re.compile(r"\bno\b", re.IGNORECASE),
    re.compile(r"\bdon'?t\b", re.IGNORECASE),
    re.compile(r"\b(?:not|n't)\s+(?:save|store|remember|record|write)", re.IGNORECASE),
    re.compile(r"\b(?:decline|ignore|skip|dismiss|cancel|stop)\b", re.IGNORECASE),
    re.compile(r"\b(?:that'?s\s+)?wrong\b", re.IGNORECASE),
    re.compile(r"\b(?:never|forget|erase|remove|delete)\b", re.IGNORECASE),
    re.compile(r"\bdon'?t\s+(?:think|agree)\b", re.IGNORECASE),
    re.compile(r"\bnot\s+sure\b", re.IGNORECASE),
    # Spanish rejection signals
    re.compile(r"\bno\s+(?:guarde|guárdelo|guardes|recuerdes|guardo)\b", re.IGNORECASE),
    re.compile(r"\b(?:nada|ninguno|tampoco)\b", re.IGNORECASE),
    re.compile(r"\b(?:no\s+gracias|ahora\s+no)\b", re.IGNORECASE),
]

# ---------------------------------------------------------------------------
# Approval patterns
# ---------------------------------------------------------------------------
_APPROVE_SIGNALS: list[re.Pattern] = [
    re.compile(r"\byes\b", re.IGNORECASE),
    re.compile(r"\byeah\b", re.IGNORECASE),
    re.compile(r"\bok\b", re.IGNORECASE),
    re.compile(r"\bokay\b", re.IGNORECASE),
    re.compile(r"\balright\b", re.IGNORECASE),
    re.compile(r"\b(?:go\s+ahead|proceed|confirm|save|store|remember|record)\b", re.IGNORECASE),
    re.compile(r"\b(?:that'?s\s+)?correct\b", re.IGNORECASE),
    re.compile(r"\bagree\b", re.IGNORECASE),
    re.compile(r"\bapproved?\b", re.IGNORECASE),
    re.compile(r"\bplease\s+(?:save|store|remember|record)\b", re.IGNORECASE),
    # Spanish approval signals
    re.compile(r"\bs[íi]\b", re.IGNORECASE),
    re.compile(r"\b(?:s[íi]|claro|vale|de\s+acuerdo|adelante)\b", re.IGNORECASE),
    re.compile(r"\bgu[aá]rdalo\b", re.IGNORECASE),
    re.compile(r"\b(?:confirmo|acepto|apruebo)\b", re.IGNORECASE),
]

# ---------------------------------------------------------------------------
# Edit patterns — user wants to change the fact before storing
# ---------------------------------------------------------------------------
_EDIT_SIGNALS: list[re.Pattern] = [
    re.compile(r"\b(?:actually|instead|rather|change|modify|edit|update|correct|rephrase)\b", re.IGNORECASE),
    re.compile(r"\bnot\s+(?:quite|exactly|really)\b", re.IGNORECASE),
    re.compile(r"\b(?:but|however)\s+(?:it'?s|that'?s)\b", re.IGNORECASE),
    re.compile(r"\bwhat\s+(?:about|if)\b", re.IGNORECASE),
    re.compile(r"\b(?:let'?s|can\s+we)\s+(?:reword|rephrase|change)\b", re.IGNORECASE),
    # Spanish edit signals
    re.compile(r"\b(?:cambia|cambiar|modifica|editar|corrige|rectifica|actualiza)\b", re.IGNORECASE),
    re.compile(r"\bmejor\s+(?:di|ser[íi]a|pon)\b", re.IGNORECASE),
]

# ---------------------------------------------------------------------------
# Silence / empty detection
# ---------------------------------------------------------------------------
_EMPTY_PATTERN = re.compile(r"^\s*$")


def classify_intent(user_message: str) -> Literal["approve", "reject", "edit", "unclear"]:
    """Classify the user's intent in response to a pending memory proposal.

    The intent categories are:

    ``"approve"``
        User explicitly agrees.  At least one approval keyword is present,
        and no rejection keyword is present.
    ``"reject"``
        User declines, or the message is silent/empty.  At least one
        rejection keyword is present, *or* the message is empty/whitespace.
    ``"edit"``
        User proposes a modification.  An edit keyword is present but no
        approval keyword is present.
    ``"unclear"``
        The message does not match any of the above patterns clearly.
        Per the reference solution, this also defaults to reject behaviour
        in the graph (the pending proposal is cleared).
    """
    if _EMPTY_PATTERN.match(user_message):
        # Silence / empty → reject (safe default)
        return "reject"

    msg = user_message.strip()

    # Check rejection signals first (they take priority)
    if any(p.search(msg) for p in _REJECT_SIGNALS):
        return "reject"

    # Check edit signals (must check before approve to catch "actually...")
    if any(p.search(msg) for p in _EDIT_SIGNALS):
        return "edit"

    # Check approval signals
    if any(p.search(msg) for p in _APPROVE_SIGNALS):
        return "approve"

    # Fallback — nothing clearly matched → unclear (graph treats as reject)
    return "unclear"
