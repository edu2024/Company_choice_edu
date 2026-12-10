"""
services/agent/memory/ — Persistent agent memory for HealthCore LangGraph agent.

Backend
-------
JSON file-backed key-value store (``data/agent/memory.json`` by default).
Chosen because:
- HealthCore agent remembers short factual corrections / preferences / process
  updates — all key-value shaped facts that fit a simple KV model.
- No semantic retrieval needed (the agent loads relevant memory by key at
  session start; a VectorDB would add operational complexity without a matching
  need in the BRIEFING "what IS worth remembering" list).
- File persistence survives container restarts without an external daemon.

Architecture invariants (from reference solution)
--------------------------------------------------
1. **Propose ≠ write** — memorable content is offered to the user first;
   the store is updated only after an explicit classified decision.
2. **One pending proposal** — no second proposal while one is open;
   silence/ambiguity = reject by default.
3. **Explicit memory interface** — no "append everything to system prompt".
4. **BRIEFING fidelity** — never-store rules come from HealthCore BRIEFING.
5. **Auditability** — every proposal outcome is logged with timestamp.
6. **Single agent** — self-evaluation is a structured field in the graph,
   not a multi-agent graph.
"""

from services.agent.memory.interface import (
    read_memory,
    write_memory,
    delete_memory,
    list_memory,
    memory_summary,
)
from services.agent.memory.proposal import (
    get_pending_proposal,
    set_pending_proposal,
    clear_pending_proposal,
    has_pending_proposal,
)
from services.agent.memory.confirm import classify_intent
from services.agent.memory.audit import (
    audit_log_entry,
    get_audit_log,
)
from services.agent.memory.consolidate import run_consolidation

__all__ = [
    "read_memory",
    "write_memory",
    "delete_memory",
    "list_memory",
    "memory_summary",
    "get_pending_proposal",
    "set_pending_proposal",
    "clear_pending_proposal",
    "has_pending_proposal",
    "classify_intent",
    "audit_log_entry",
    "get_audit_log",
    "run_consolidation",
]
