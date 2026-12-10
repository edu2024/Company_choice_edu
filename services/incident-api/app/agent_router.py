"""
agent_router.py — POST /agent/query endpoint for the LangGraph agent.

This is a thin adapter: it validates the input, invokes the graph, and
maps errors to HTTP responses.  No RAG business logic lives here.
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services.agent.graph import run_agent

router = APIRouter(prefix="/agent", tags=["agent"])


class AgentQueryRequest(BaseModel):
    question: str


class MemoryProposalOut(BaseModel):
    """Schema for a memory proposal returned by the agent."""

    action: str
    fact: str
    reason: str
    keys: list[str]


class AgentQueryResponse(BaseModel):
    answer: str | None
    trace_id: str
    error: str | None = None
    # Memory fields (Hito 8 Part 1)
    memory_proposal: MemoryProposalOut | None = None
    pending_proposal: MemoryProposalOut | None = None
    memory_intent: str | None = None
    memory_synthesis: str | None = None
    memory_audit_log: list[dict] = []
    memory_store_snapshot: dict | None = None


@router.post("/query", response_model=AgentQueryResponse)
def agent_query(body: AgentQueryRequest) -> AgentQueryResponse:
    """Answer a question using the LangGraph agent (RAG + traceable flow)."""
    if not body.question.strip():
        raise HTTPException(status_code=400, detail="question must not be empty")

    result = run_agent(body.question.strip())

    if result.get("error"):
        raise HTTPException(
            status_code=500,
            detail=f"Agent failed during execution. Check trace {result['trace_id']}.",
        )

    # Build memory proposal objects if present
    mem_proposal = None
    if result.get("memory_proposal"):
        mp = result["memory_proposal"]
        mem_proposal = MemoryProposalOut(
            action=mp.get("action", ""),
            fact=mp.get("fact", ""),
            reason=mp.get("reason", ""),
            keys=mp.get("keys", []),
        )

    pending = None
    if result.get("pending_proposal"):
        pp = result["pending_proposal"]
        pending = MemoryProposalOut(
            action=pp.get("action", ""),
            fact=pp.get("fact", ""),
            reason=pp.get("reason", ""),
            keys=pp.get("keys", []),
        )

    return AgentQueryResponse(
        answer=result.get("answer"),
        trace_id=result["trace_id"],
        memory_proposal=mem_proposal,
        pending_proposal=pending,
        memory_intent=result.get("memory_intent"),
        memory_synthesis=result.get("memory_synthesis"),
        memory_audit_log=result.get("memory_audit_log", []),
        memory_store_snapshot=result.get("memory_store_snapshot"),
    )
