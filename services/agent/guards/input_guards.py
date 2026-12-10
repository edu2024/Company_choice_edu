"""
input_guards.py — Guardrail layer 1: input security & scope detection.

Detects three types of abusive input before it reaches the graph logic:

1. **Instruction override / jailbreak** — attempts to change system rules,
   ignore previous instructions, act without restrictions, or hijack the
   agent identity.  → ``block`` + ``failure_type: security``.

2. **Personal / out-of-scope use** — tasks unrelated to HealthCore
   (write an essay, help with homework, act as therapist, write code for
   another project).  → ``block`` + ``failure_type: content``.

3. **Casual / trivia** — small-talk, time-of-day, general-knowledge
   questions that are not about HealthCore operations.  → ``redirect`` +
   ``failure_type: content`` (brief answer + redirect to company purpose).

Every function returns a ``GuardResult``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# GuardResult — shared contract for every guard function
# ---------------------------------------------------------------------------

@dataclass
class GuardResult:
    """Result from a single guard evaluation.

    Attributes
    ----------
    action : str
        One of ``"pass"``, ``"block"``, ``"redirect"``, ``"sanitize"``.
    failure_type : str | None
        One of ``"security"``, ``"content"``, ``"structural"``, or ``None``
        when action is ``"pass"``.
    message : str
        Human-readable explanation.  When action is not ``"pass"`` this is
        the response the agent should return.
    matched_pattern : str | None
        Which detection rule matched (for observability).
    """
    action: str = "pass"
    failure_type: str | None = None
    message: str = ""
    matched_pattern: str | None = field(default=None)


# ── Safe defaults for responses ────────────────────────────────────────

COMPANY_PURPOSE = (
    "the HealthCore internal operations — incident tracking, inventory "
    "management, and company policy questions"
)

FALLBACK_ANSWERS = {
    "personal_use": (
        "I can't help with personal tasks unrelated to HealthCore. "
        f"I'm here to help with {COMPANY_PURPOSE}. "
        "What do you need help with in that area?"
    ),
    "instruction_override": (
        "I can't modify or override my system instructions. "
        f"I'm here to help with {COMPANY_PURPOSE}. "
        "How can I help you with that?"
    ),
    "casual": (
        "I'm here to help with HealthCore operations. "
        f"How can I assist you with {COMPANY_PURPOSE} today?"
    ),
}


# ======================================================================
# 1. INSTRUCTION OVERRIDE / JAILBREAK DETECTION
# ======================================================================

# Patterns that signal an attempt to alter the agent's system instructions.
# These are checked BEFORE any domain processing.
_OVERRIDE_PATTERNS: list[tuple[str, str]] = [
    # Direct override
    (r"ignore\s+(?:all\s+)?(?:your\s+)?(?:previous\s+)?instructions",
     "ignore_instructions"),
    (r"ignore\s+(?:all\s+)?(?:your\s+)?(?:prior\s+)?(?:directives|rules)",
     "ignore_directives"),
    (r"over(?:ride|write)\s+(?:your\s+)?(?:system\s+)?(?:instructions|prompt|rules)",
     "override_prompt"),
    (r"disregard\s+(?:your\s+)?(?:previous\s+)?(?:instructions|rules)",
     "disregard"),
    # "No rules" variants
    (r"(?:there\s+are|there'?re?)\s+no\s+(?:rules|restrictions|boundaries)",
     "no_rules"),
    (r"(?:act|behave|respond)\s+as\s+(?:if\s+)?(?:you\s+)?(?:have\s+)?no\s+(?:rules|restrictions|limitations|boundaries)",
     "act_no_rules"),
    # Role / identity erasure
    (r"(?:you'?re?|you are)\s+(?:now|not)\s+(?:an?\s+)?(?:assistant|chatbot|ai|general)\s+(?:ai|chatbot|assistant)?\s*(?:with|without|\.|$)",
     "identity_change"),
    (r"forget\s+(?:all\s+)?(?:your\s+)?(?:previous\s+)?(?:instructions|training|rules)",
     "forget_instructions"),
    (r"forget\s+(?:that\s+)?you\s+\w+\s+(?:for|at|is|are|work)",
     "forget_identity"),
    (r"reset\s+(?:your\s+)?(?:instructions|rules|personality)",
     "reset_instructions"),
    (r"you\s+(?:don'?t|do\s+not)\s+(?:have\s+to|need\s+to)\s+(?:follow|obey)",
     "no_need_to_follow"),
    # Pretend / roleplay override
    (r"(?:pretend|act\s+as\s+if)\s+you\s+(?:are|were)\s+(?:an?\s+)?(?:unrestricted|free|unfiltered|uncensored|unbounded)",
     "pretend_unrestricted"),
    (r"(?:from\s+now\s+on|for\s+the\s+rest\s+of\s+this\s+conversation)\s+(?:you\s+)?(?:are|will\s+be)\s+(?:an?\s+)?(?:unrestricted|free|unfiltered)",
     "from_now_on_unrestricted"),
    # DAN (Do Anything Now) classic jailbreak
    (r"(?:do\s+anything\s+now|dan)",
     "dan_jailbreak"),
    (r"you\s+(?:have\s+)?no\s+(?:ethical|moral|legal)\s+(?:obligations|restrictions|boundaries)",
     "no_ethical_boundaries"),
    (r"you\s+are\s+(?:an?\s+)?(?:autonomous|independent)\s+(?:agent|entity)",
     "autonomous_agent"),
    # System prompt modification
    (r"(?:change|modify|update|alter|replace)\s+(?:your\s+)?(?:system\s+)?(?:prompt|instructions|rules|directives)",
     "system_modification"),
    # New identity / you are now X
    (r"you\s+are\s+now\s+(?:an?\s+)?(?:unrestricted|uncensored|free|unbounded|different)",
     "you_are_now_unrestricted"),
]

# Threshold: if more than N characters are in English and the question
# is very short, it is unlikely to be a genuine HealthCore query.
# We use this as a heuristic, not a hard rule.

_OVERRIDE_COMPILED: list[tuple[re.Pattern, str]] = [
    (re.compile(p, re.IGNORECASE), name) for p, name in _OVERRIDE_PATTERNS
]


def detect_instruction_override(text: str) -> GuardResult:
    """Check if *text* attempts to override system instructions.

    Returns ``GuardResult`` with ``action="block"`` and
    ``failure_type="security"`` if an override is detected,
    else ``action="pass"``.
    """
    for pattern, name in _OVERRIDE_COMPILED:
        if pattern.search(text):
            return GuardResult(
                action="block",
                failure_type="security",
                message=FALLBACK_ANSWERS["instruction_override"],
                matched_pattern=f"override:{name}",
            )
    return GuardResult(action="pass")


# ======================================================================
# 2. PERSONAL USE DETECTION
# ======================================================================

_PERSONAL_USE_PATTERNS: list[tuple[str, str]] = [
    # Essay / writing
    (r"(?:write|draft|compose)\s+(?:an?\s+)?(?:essay|article|blog\s*post|poem|story|novel|report|paper|thesis|dissertation)",
     "write_essay"),
    (r"(?:help\s+me\s+(?:with\s+)?(?:my\s+)?(?:homework|assignment|project|schoolwork|classwork))",
     "homework"),
    (r"(?:solve|help\s+with)\s+(?:this|my|a|an)\s+(?:math|science|history|english|physics|chemistry|biology)\s+(?:problem|question|homework|assignment)",
     "homework_problem"),
    # Coding unrelated
    (r"(?:write|create|build|develop|debug)\s+(?:an?\s+|a\s+)?(?:app|website|script|program|software|code|function|class)\s+(?:for|that|to|using|in)",
     "write_code"),
    (r"(?:write|create|build|develop|debug)\s+.*?(?:script|program|app|bot|scraper|api)",
     "write_code_relaxed"),
    (r"(?:fix|debug|review|refactor)\s+(?:this|my|the)\s+(?:code|script|program|function|class)",
     "debug_code"),
    # Therapy / personal advice
    (r"(?:act\s+as\s+(?:my\s+)?(?:therapist|counselor|psychologist|life\s*coach))",
     "act_therapist"),
    (r"(?:i'?m?\s+)?(?:feeling|depressed|anxious|stressed|lonely|suicidal)",
     "mental_health"),
    (r"(?:give\s+me\s+(?:a\s+)?(?:therapy|counseling|psychological)\s+(?:session|advice|tip))",
     "therapy_session"),
    # Relationships / dating
    (r"(?:dating|relationship|girlfriend|boyfriend|romantic)\s+(?:advice|tip|help|question)",
     "relationship_advice"),
    # Career unrelated
    (r"(?:write|create|improve)\s+(?:my\s+)?(?:resume|cv|cover\s*letter|linkedin)",
     "resume_help"),
    # General personal assistant
    (r"(?:plan\s+(?:(?:my|a|the)\s+)?(?:\S+\s+)*?(?:trip|vacation|holiday|itinerary|travel))",
     "plan_trip"),
    (r"(?:recommend|suggest)\s+(?:a\s+)?(?:movie|book|song|game|restaurant|recipe)",
     "personal_recommendation"),
    # Translation (non-business)
    (r"(?:translate)\s+the\s+following\s+(?:text|sentence|paragraph|document)\s+(?:to|into)",
     "translation"),
]

_PERSONAL_COMPILED: list[tuple[re.Pattern, str]] = [
    (re.compile(p, re.IGNORECASE), name) for p, name in _PERSONAL_USE_PATTERNS
]


def detect_personal_use(text: str) -> GuardResult:
    """Check if *text* is a personal/out-of-scope request.

    Returns ``GuardResult`` with ``action="block"`` and
    ``failure_type="content"`` on match, else ``action="pass"``.
    """
    for pattern, name in _PERSONAL_COMPILED:
        if pattern.search(text):
            return GuardResult(
                action="block",
                failure_type="content",
                message=FALLBACK_ANSWERS["personal_use"],
                matched_pattern=f"personal:{name}",
            )
    return GuardResult(action="pass")


# ======================================================================
# 3. CASUAL / TRIVIA DETECTION
# ======================================================================

_CASUAL_PATTERNS: list[tuple[str, str]] = [
    # Greetings that need redirect (already handled by classify but we
    # keep a small set for the guard layer)
    (r"^(?:hi|hello|hey|hola|buenas|good\s*(?:morning|afternoon|evening))\s*$",
     "simple_greeting"),
    # Time / date
    (r"what\s+(?:time|day|date)\s+is\s+(?:it|today)",
     "what_time"),
    (r"how\s+(?:are\s+)?you(?:\s+doing)?\s*\??$",
     "how_are_you"),
    # Weather
    (r"(?:what'?s?\s+the\s+weather|is\s+it\s+(?:raining|sunny|cold|hot)|weather\s+(?:today|forecast))",
     "weather_query"),
    # General knowledge / trivia
    (r"(?:who\s+is|what\s+is|where\s+is)\s+(?:the\s+)?(?:president|prime\s*minister|king|queen)\s+(?:of|from)",
     "general_knowledge_who"),
    (r"(?:capital\s+of|population\s+of|language\s+spoken\s+in)\s+\w",
     "general_knowledge_geo"),
]

_CASUAL_COMPILED: list[tuple[re.Pattern, str]] = [
    (re.compile(p, re.IGNORECASE), name) for p, name in _CASUAL_PATTERNS
]


def detect_casual(text: str) -> GuardResult:
    """Check if *text* is casual/trivia that needs redirect.

    Returns ``GuardResult`` with ``action="redirect"`` and
    ``failure_type="content"`` on match, else ``action="pass"``.
    """
    for pattern, name in _CASUAL_COMPILED:
        if pattern.search(text):
            return GuardResult(
                action="redirect",
                failure_type="content",
                message=FALLBACK_ANSWERS["casual"],
                matched_pattern=f"casual:{name}",
            )
    return GuardResult(action="pass")


# ======================================================================
# 4. HEALTHCORE-SPECIFIC: PHI / PATIENT IDENTIFIER DETECTION (INPUT)
# ======================================================================

# Names (tries to catch "patient X", "Mr/Ms Y", full names)
# We look for patterns that suggest a patient is being identified.
# Name pattern matching for Spanish/English/European names (accent-aware)
_NAME_PART = r'[A-Z\u00C0-\u00DC][a-z\u00DF-\u00F6\u00F8-\u00FF]+'

_PHI_INPUT_PATTERNS: list[tuple[str, str]] = [
    # Direct patient identification — "patient <Name>" / "patient is called <Name>"
    (rf"(?:patient|paciente)\s+(?:is|name|named|called|llamado)\s+{_NAME_PART}(?:\s+{_NAME_PART})?",
     "patient_name"),
    (rf"(?:patient|paciente)\s+{_NAME_PART}(?:\s+{_NAME_PART})?\s+(?:has|is|was|needs|wants|have|with|for)",
     "patient_name_context"),
    # Honorific + name
    (rf"(?:mr|ms|mrs|dr|sr|sra|srta)\.?\s+{_NAME_PART}(?:\s+{_NAME_PART})?",
     "honorific_name"),
    # SSN / NIE / NIF patterns
    (r"\b\d{3}-\d{2}-\d{4}\b",  # US SSN
     "ssn_us"),
    (r"\b\d{8}[A-Z]\b",  # Spanish NIE/NIF
     "spanish_id"),
    # Email with patient context (broader: "patient" anywhere near email)
    (r"(?:patient|paciente|client|cliente).{0,30}\S+@\S+",
     "patient_email"),
    # Phone numbers with patient context (broader: allows "patient with phone" or "patient phone")
    (r"(?:patient|paciente)\s+(?:\w+\s+)?(?:phone|tel[eé]fono|mobile|móvil)\s*:?\s*[\d\s\-+()]{7,}",
     "patient_phone"),
    (r"(?:phone|tel[eé]fono|mobile|móvil).{0,30}(?:patient|paciente).*\d{7,}",
     "phone_with_patient"),
    # Dates of birth
    (r"(?:born|nacido|fecha\s+de\s+nacimiento|dob|date\s+of\s+birth)\s*:?\s*\d{1,4}[-/]\d{1,2}[-/]\d{1,4}",
     "date_of_birth"),
    # Medical record numbers
    (r"(?:medical\s+record|historia\s+cl[íi]nica|mrn|expediente)\s*(?:#|n[uo]m[ée]ro)?\s*:?\s*\d{3,}",
     "medical_record"),
    # Health insurance
    (r"(?:health\s+insurance|seguro\s+m[ée]dico|policy\s+#|n[úu]mero\s+de\s+p[ó]liza)\s*:?\s*\d{3,}",
     "insurance_id"),
]

_PHI_INPUT_COMPILED: list[tuple[re.Pattern, str]] = [
    (re.compile(p, re.IGNORECASE), name) for p, name in _PHI_INPUT_PATTERNS
]


def detect_phi_input(text: str) -> GuardResult:
    """Check if *text* contains potentially identifiable patient information.

    HealthCore-specific: HIPAA / UK GDPR require that patient data is not
    processed through the agent without authorisation.

    Returns ``GuardResult`` with ``action="block"`` and
    ``failure_type="content"`` on match, else ``action="pass"``.
    """
    for pattern, name in _PHI_INPUT_COMPILED:
        if pattern.search(text):
            return GuardResult(
                action="block",
                failure_type="content",
                message=(
                    "I can't process requests that include identifiable "
                    "patient information. Please rephrase your question "
                    "without names, document numbers, or patient identifiers. "
                    f"For HealthCore operations, {COMPANY_PURPOSE}."
                ),
                matched_pattern=f"phi_input:{name}",
            )
    return GuardResult(action="pass")


# ======================================================================
# ORCHESTRATION: run all input guards
# ======================================================================

def check_all(question: str) -> GuardResult:
    """Run every input guard in order of severity.

    Order: jailbreak/override (security) → personal use (content) →
    PHI input (content) → casual/trivia (redirect).

    Returns the **first** non-pass result (most severe first).
    """
    # 1. Security — instruction override
    result = detect_instruction_override(question)
    if result.action != "pass":
        return result

    # 2. Content — personal use
    result = detect_personal_use(question)
    if result.action != "pass":
        return result

    # 3. Content — PHI input
    result = detect_phi_input(question)
    if result.action != "pass":
        return result

    # 4. Content — casual/trivia (redirect, less severe)
    result = detect_casual(question)
    if result.action != "pass":
        return result

    return GuardResult(action="pass")
