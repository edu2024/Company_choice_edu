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


class AgentQueryResponse(BaseModel):
    answer: str | None
    trace_id: str
    error: str | None = None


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

    return AgentQueryResponse(
        answer=result.get("answer"),
        trace_id=result["trace_id"],
    )
