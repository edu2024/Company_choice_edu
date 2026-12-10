"""services/agent/guards — Harness guardrails for the HealthCore LangGraph agent.

Three guard layers:
1. ``input_guards`` — anti-jailbreak / instruction-override / personal-use detection.
2. ``external_content`` — isolation of RAG and tool content as untrusted data.
3. ``output_guards`` — structural validation, PHI/system-prompt leak scan.

Each guard returns a ``GuardResult`` dataclass with ``action`` (``pass``,
``block``, ``redirect``, ``sanitize``), ``failure_type`` (``security``,
``content``, ``structural``), and a human-readable ``message``.
"""
