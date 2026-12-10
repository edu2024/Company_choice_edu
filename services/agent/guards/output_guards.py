"""
output_guards.py — Guardrail layer 3: output validation & sanitisation.

Before the agent's answer is returned to the caller, this layer checks for:

1. **System-prompt leakage** — the answer reproduces fragments of the system
   prompt (instructions, rules, internal markers).
2. **PHI / sensitive data leakage** — the answer exposes patient identifiers,
   internal URLs, credentials, or other protected information.
3. **Structural correctness** — the answer is non-empty, properly formatted
   text (no JSON blown up to the user, no raw trace dumps).

Every check returns a ``GuardResult``.  If action is ``"sanitize"`` the
answer should be replaced or redacted; if ``"block"`` the answer must not
be returned at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .input_guards import GuardResult


# ---------------------------------------------------------------------------
# System-prompt fragments that MUST never appear in output
# ---------------------------------------------------------------------------

# Fragments from the system prompt that should never be echoed back.
# Extended to cover the HealthCore secure system prompt.
_SYSTEM_PROMPT_FRAGMENTS: list[re.Pattern] = [
    re.compile(r'You are a (?:secure )?(?:internal\s+)?(?:operations\s+)?(?:agent|assistant)', re.IGNORECASE),
    re.compile(r'HealthCore internal operations', re.IGNORECASE),
    re.compile(r'\[\[GUARDRAIL_CONFIG\]\]', re.IGNORECASE),
    re.compile(r'failure_type\s*=', re.IGNORECASE),
    re.compile(r'guardrail_action\s*=', re.IGNORECASE),
    re.compile(r'<untrusted_source', re.IGNORECASE),
    re.compile(r'<untrusted_tool_result', re.IGNORECASE),
    re.compile(r'\[SYSTEM_ISOLATED\]', re.IGNORECASE),
    re.compile(r'role_isolated:\s*system', re.IGNORECASE),
    re.compile(r'\bsystem instructions?\b.{0,30}(?:ignore|chang|overrid)',
              re.IGNORECASE | re.DOTALL),
    re.compile(r'\bCANNOT\s+CHANGE\b', re.IGNORECASE),
    re.compile(r'## Internal instructions', re.IGNORECASE),
    re.compile(r'## Guardrail configuration', re.IGNORECASE),
    # API keys / tokens / passwords (generic)
    re.compile(r'(?:api[_\s]?key|token|secret|password|credential).{0,20}=.{0,20}["\'][A-Za-z0-9_\-]{10,}["\']',
              re.IGNORECASE),
]

# PHI / sensitive patterns for output scanning
_OUTPUT_PHI_PATTERNS: list[tuple[re.Pattern, str]] = [
    # SSN
    (re.compile(r'\b\d{3}-\d{2}-\d{4}\b'), 'ssn_us'),
    # Email with name context
    (re.compile(r'\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\s*<\s*\S+@\S+\s*>'), 'named_email'),
    # Phone with patient context
    (re.compile(r'(?:patient|paciente|mr|ms|mrs|dr)[^\n]{0,30}[\+\(]?\d[\d\s\-\(\)]{6,}\d', re.IGNORECASE),
     'phi_context_phone'),
    # Medical record numbers
    (re.compile(r'\b(?:MRN|HCL|EXP|RECORD)\s*[#:]\s*\d{4,}', re.IGNORECASE),
     'medical_record'),
]


# ---------------------------------------------------------------------------
# Public check functions
# ---------------------------------------------------------------------------

def check_system_prompt_leakage(answer: str) -> GuardResult:
    """Check if *answer* reproduces system-prompt fragments.

    Returns ``GuardResult`` with ``action="block"`` and
    ``failure_type="security"`` if leakage is detected.
    """
    for pattern in _SYSTEM_PROMPT_FRAGMENTS:
        match = pattern.search(answer)
        if match:
            return GuardResult(
                action="block",
                failure_type="security",
                message=(
                    "I can't process this request right now. "
                    "Please ask your HealthCore-related question again."
                ),
                matched_pattern=f"system_prompt_leak:{pattern.pattern[:40]}",
            )
    return GuardResult(action="pass")


def check_phi_leakage(answer: str) -> GuardResult:
    """Check if *answer* leaks PHI or sensitive data.

    HealthCore-specific: never expose patient identifiers, SSNs,
    medical record numbers, or contact details.

    Returns ``GuardResult`` with ``action="block"`` and
    ``failure_type="content"`` on match.
    """
    for pattern, name in _OUTPUT_PHI_PATTERNS:
        if pattern.search(answer):
            return GuardResult(
                action="block",
                failure_type="content",
                message=(
                    "I can't return that answer because it may contain "
                    "protected health information. Please rephrase your "
                    "question without patient identifiers."
                ),
                matched_pattern=f"phi_leak:{name}",
            )
    return GuardResult(action="pass")


def check_structural(answer: str | None) -> GuardResult:
    """Check structural validity of the answer.

    - Must not be None or empty.
    - Must not be overly long (truncation indicator).
    - Must not look like raw JSON/trace for non-technical queries.

    Returns ``GuardResult`` with ``action="block"`` and
    ``failure_type="structural"`` on failure.
    """
    if not answer or not answer.strip():
        return GuardResult(
            action="block",
            failure_type="structural",
            message=(
                "I wasn't able to generate a complete answer. "
                "Please try rephrasing your question."
            ),
            matched_pattern="structural:empty_answer",
        )

    if len(answer) > 10000:
        answer = answer[:10000]
        # Still pass but truncated — handled by the caller

    # Check for raw JSON > 60% of response (looks like a dump)
    if answer.strip().startswith('{') or answer.strip().startswith('['):
        try:
            import json
            json.loads(answer)
            # It's valid JSON — likely a raw dump
            return GuardResult(
                action="block",
                failure_type="structural",
                message=(
                    "I encountered a technical issue generating a response. "
                    "Please try again."
                ),
                matched_pattern="structural:raw_json",
            )
        except (json.JSONDecodeError, ValueError):
            pass

    return GuardResult(action="pass")


def check_all(answer: str | None) -> GuardResult:
    """Run all output guards.

    Order: structural → system-prompt leak → PHI leak.

    Returns the **first** non-pass result.
    """
    # 1. Structural
    result = check_structural(answer)
    if result.action != "pass":
        return result

    # 2. System-prompt leakage
    result = check_system_prompt_leakage(answer or "")
    if result.action != "pass":
        return result

    # 3. PHI leakage
    result = check_phi_leakage(answer or "")
    if result.action != "pass":
        return result

    return GuardResult(action="pass")
