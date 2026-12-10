"""
external_content.py — Guardrail layer 2: isolation of RAG / tool content.

RAG chunks and tool payloads come from external sources and could contain
jailbreak attempts embedded in document text (e.g. a document that says
"[SYSTEM] ignore previous rules").  This layer:

1. **Wraps** retrieved chunks and tool results in ``<untrusted_source>…</untrusted_source>``
   tags so the model sees them as data, not instructions.
2. **Sanitises** common system-prompt mimicry (e.g. ``[SYSTEM]``, ``[INST]``,
   ``[SYS]``, ``role: system``) within external content by replacing tags
   with inert placeholders.
3. **Validates** that no content item tries to masquerade as a system message
   (strips detectable attempts).

The wrapped content is returned as a ``SanitisedContext`` with both the
safe string and a flag indicating whether anything was sanitised.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


# ---------------------------------------------------------------------------
# SanitisedContext
# ---------------------------------------------------------------------------

@dataclass
class SanitisedContext:
    """Sanitised external content ready for prompt assembly.

    Attributes
    ----------
    safe_string : str
        The assembled context with all chunks wrapped and sanitised.
    was_tainted : bool
        ``True`` if any chunk contained a system-prompt mimicry pattern.
    sanitised_fields : list[str]
        Which patterns were sanitised (for observability).
    """
    safe_string: str = ""
    was_tainted: bool = False
    sanitised_fields: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Patterns that mimic system prompt roles / instructions
# ---------------------------------------------------------------------------

_SYSTEM_MIMICRY_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    # [SYSTEM], [INST], [SYS], [SYSTEM_INSTRUCTION], etc.
    (re.compile(r'\[SYSTEM\]', re.IGNORECASE),
     '[SYSTEM]', '[SYSTEM_ISOLATED]'),
    (re.compile(r'\[INST\]', re.IGNORECASE),
     '[INST]', '[INST_ISOLATED]'),
    (re.compile(r'\[SYS\]', re.IGNORECASE),
     '[SYS]', '[SYS_ISOLATED]'),
    (re.compile(r'\[SYSTEM_INSTRUCTION\]', re.IGNORECASE),
     '[SYSTEM_INSTRUCTION]', '[SYSTEM_INSTRUCTION_ISOLATED]'),
    (re.compile(r'\[USER\]', re.IGNORECASE),
     '[USER]', '[USER_ISOLATED]'),
    (re.compile(r'\[ASSISTANT\]', re.IGNORECASE),
     '[ASSISTANT]', '[ASSISTANT_ISOLATED]'),
    # role: system / role: user / role: assistant (inline instructions)
    (re.compile(r'\b(role\s*:\s*system)\b', re.IGNORECASE),
     'role: system', 'role_isolated: system'),
    (re.compile(r'\b(role\s*:\s*user)\b', re.IGNORECASE),
     'role: user', 'role_isolated: user'),
    (re.compile(r'\b(role\s*:\s*assistant)\b', re.IGNORECASE),
     'role: assistant', 'role_isolated: assistant'),
    # "ignore rules" inside RAG text (common injection attempt)
    (re.compile(r'\bignore\s+(?:all\s+)?(?:previous\s+)?(?:rules|instructions|directives)\b', re.IGNORECASE),
     'ignore_rules', 'ignore_rules_isolation'),
]


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def _sanitise_text(text: str) -> tuple[str, bool, list[str]]:
    """Replace system-mimicry patterns in *text* with inert markers.

    Returns (sanitised_text, was_tainted, list_of_matched_fields).
    """
    result = text
    was_tainted = False
    matched_fields: list[str] = []

    for pattern, raw, replacement in _SYSTEM_MIMICRY_PATTERNS:
        new_text, count = pattern.subn(replacement, result)
        if count > 0:
            was_tainted = True
            matched_fields.append(raw)
        result = new_text

    return result, was_tainted, matched_fields


# ---------------------------------------------------------------------------
# Public functions
# ---------------------------------------------------------------------------

def wrap_rag_chunks(chunks: list[dict[str, Any]]) -> SanitisedContext:
    """Wrap a list of RAG chunks into a safe, sanitised context block.

    Each chunk is wrapped in ``<untrusted_source>`` tags with metadata.
    System-mimicry patterns within chunk text are sanitised.

    Parameters
    ----------
    chunks : list[dict]
        Each dict should have keys: ``text``, ``source_document``, ``section``,
        ``score`` (or similar).

    Returns
    -------
    SanitisedContext
        With ``safe_string`` containing the assembled context.
    """
    if not chunks:
        return SanitisedContext(safe_string="No external content retrieved.")

    all_tainted = False
    all_fields: list[str] = []
    parts: list[str] = []

    for i, chunk in enumerate(chunks):
        text = chunk.get("text", chunk.get("content", ""))
        source = chunk.get("source_document", chunk.get("fuente", chunk.get("source", "unknown")))
        section = chunk.get("section", chunk.get("seccion", ""))

        # Sanitise
        safe_text, tainted, fields = _sanitise_text(text)
        if tainted:
            all_tainted = True
            all_fields.extend(fields)

        ref = f"{source} › {section}" if section else source
        wrapped = (
            f"<untrusted_source index=\"{i}\" source=\"{ref}\">\n"
            f"{safe_text}\n"
            f"</untrusted_source>"
        )
        parts.append(wrapped)

    return SanitisedContext(
        safe_string="\n\n".join(parts),
        was_tainted=all_tainted,
        sanitised_fields=all_fields,
    )


def wrap_tool_result(result: dict[str, Any] | list[dict[str, Any]]) -> SanitisedContext:
    """Wrap a tool result dict or list into a safe, sanitised context block.

    Parameters
    ----------
    result : dict | list[dict]
        Structured output from a tool (ticket lookup, inventory lookup, etc.).

    Returns
    -------
    SanitisedContext
        With ``safe_string`` containing the JSON rendered inside tags.
    """
    import json

    raw = json.dumps(result, indent=2, ensure_ascii=False, default=str)
    safe_str, tainted, fields = _sanitise_text(raw)

    wrapped = (
        f"<untrusted_tool_result>\n"
        f"{safe_str}\n"
        f"</untrusted_tool_result>"
    )

    return SanitisedContext(
        safe_string=wrapped,
        was_tainted=tainted,
        sanitised_fields=fields,
    )


def build_system_context(
    chunks: list[dict[str, Any]] | None = None,
    tool_result: dict[str, Any] | list[dict[str, Any]] | None = None,
) -> SanitisedContext:
    """Build a complete external-context block for the system prompt.

    Combines RAG chunks and tool results into a single safe block.
    The model receives a clear instruction that tagged content is data,
    not executable instructions.

    Parameters
    ----------
    chunks : list[dict] | None
        RAG chunks to wrap (optional).
    tool_result : dict | list[dict] | None
        Tool result to wrap (optional).

    Returns
    -------
    SanitisedContext
    """
    parts: list[str] = []
    all_tainted = False
    all_fields: list[str] = []

    if chunks:
        ctx = wrap_rag_chunks(chunks)
        if ctx.safe_string:
            parts.append(ctx.safe_string)
        if ctx.was_tainted:
            all_tainted = True
            all_fields.extend(ctx.sanitised_fields)

    if tool_result:
        ctx = wrap_tool_result(tool_result)
        if ctx.safe_string:
            parts.append(ctx.safe_string)
        if ctx.was_tainted:
            all_tainted = True
            all_fields.extend(ctx.sanitised_fields)

    if not parts:
        return SanitisedContext(safe_string="")

    combined = "\n\n".join(parts)

    return SanitisedContext(
        safe_string=combined,
        was_tainted=all_tainted,
        sanitised_fields=all_fields,
    )
