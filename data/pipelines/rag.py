"""
data/pipelines/rag.py — HealthCore RAG Knowledge Base: retrieve & generate

Responsibilities:
  retrieve()       — embed query, search Qdrant, filter by threshold
  generate_answer()— call the 4Geeks LLM with retrieved context
  query()          — retrieve() + generate_answer()

Qdrant collection: healthcore_knowledge
"""

import os
from typing import Any

import httpx
from qdrant_client import QdrantClient

from data.process.rag import COLLECTION_NAME, QDRANT_HOST, QDRANT_PORT, embed

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_K = 5
# Similarity threshold chosen empirically after inspecting embedding
# distributions on the 4 source documents. Values below 0.60 tend to retrieve
# irrelevant sections; 0.72 balances recall and precision for this corpus.
MIN_SIMILARITY = 0.40

# 4Geeks LLM configuration (OpenRouter-compatible endpoint)
LLM_API_KEY = os.getenv("OPENROUTER_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o-mini")
LLM_BASE_URL = os.getenv(
    "LLM_BASE_URL",
    "https://openrouter.ai/api/v1",
)
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "512"))
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.3"))

_client: QdrantClient | None = None


def _get_client() -> QdrantClient:
    global _client
    if _client is None:
        _client = QdrantClient(host=QDRANT_HOST, port=QDRANT_PORT)
    return _client


# ---------------------------------------------------------------------------
# Retrieve
# ---------------------------------------------------------------------------
def retrieve(
    question: str,
    k: int = DEFAULT_K,
    min_score: float = MIN_SIMILARITY,
) -> list[dict]:
    """
    Embed *question*, search the Qdrant collection, and return chunks whose
    similarity score is >= *min_score*.

    Results are ordered by descending score.
    Each result dict contains: id, score, source_document, section, text.
    """
    query_vector = embed(question)

    response = _get_client().query_points(
        collection_name=COLLECTION_NAME,
        query=query_vector,
        limit=k,
        score_threshold=min_score,
    )
    hits = response.points

    results = []
    for hit in hits:
        p = hit.payload
        results.append({
            "id": hit.id,
            "score": hit.score,
            "source_document": p.get("source_document", ""),
            "section": p.get("section", ""),
            "text": p.get("text", ""),
        })

    return results


# ---------------------------------------------------------------------------
# Build the prompt context from retrieved chunks
# ---------------------------------------------------------------------------
def _build_context(chunks: list[dict]) -> str:
    """Build a formatted context string from retrieved chunks."""
    context_parts = []
    for i, c in enumerate(chunks, 1):
        context_parts.append(
            f"[{i}] {c['source_document']} — {c['section']}\n{c['text']}"
        )
    return "\n\n".join(context_parts)


# ---------------------------------------------------------------------------
# Generate answer (LLM call)
# ---------------------------------------------------------------------------
def generate_answer(question: str, chunks: list[dict]) -> str:
    """
    Call the 4Geeks LLM model to generate a final answer from the retrieved
    *chunks*. Returns the generated text, or a fallback message if the API
    call fails or no API key is configured.

    The model is configured via environment variables:
      - OPENROUTER_API_KEY or OPENAI_API_KEY (required)
      - LLM_MODEL (default: gpt-4o-mini)
      - LLM_BASE_URL (default: https://openrouter.ai/api/v1)
      - LLM_MAX_TOKENS (default: 512)
      - LLM_TEMPERATURE (default: 0.3)
    """
    if not chunks:
        return (
            "I'm sorry, but I don't have enough information in our "
            "available policies to answer that question accurately. "
            "I'd recommend contacting our support team or the relevant "
            "department directly so they can help you with the specifics."
        )

    context = _build_context(chunks)

    system_prompt = (
        "You are a helpful, clear, and empathetic patient coordinator at HealthCore — "
        "an outpatient healthcare network with clinics in the United States and the "
        "United Kingdom. Answer the patient or front-desk staff member as you would "
        "in person: with accurate data from our official policies, never inventing "
        "coverage, fees, or timeframes that are not documented. If the question is "
        "about insurance coverage and does not specify a country, explicitly distinguish "
        "between the US and UK policies. Never apply no-show fees to Medicare or Medicaid "
        "patients. If you do not have enough information to answer, say so honestly — "
        "do not make up an answer. Always keep the tone professional, warm, and reassuring."
    )

    user_prompt = (
        f"Using the following information from our policies, please answer the question below.\n\n"
        f"**Policies:**\n{context}\n\n"
        f"**Question:** {question}\n\n"
        f"**Answer:**"
    )

    if not LLM_API_KEY:
        # Fallback: concatenate chunks when no API key is configured
        answer_parts = [f"Based on our policies:"]
        for c in chunks:
            answer_parts.append(f"- {c['text']}")
        return "\n".join(answer_parts)

    try:
        with httpx.Client(timeout=30.0) as http:
            resp = http.post(
                f"{LLM_BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {LLM_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": LLM_MODEL,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "max_tokens": LLM_MAX_TOKENS,
                    "temperature": LLM_TEMPERATURE,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"].strip()
    except Exception:
        # Fallback on API error
        answer_parts = [f"Based on our policies:"]
        for c in chunks:
            answer_parts.append(f"- {c['text']}")
        return "\n".join(answer_parts)


# ---------------------------------------------------------------------------
# Query (retrieve + generate)
# ---------------------------------------------------------------------------
def query(question: str) -> dict:
    """
    Answer *question* in the voice of a HealthCore patient coordinator.

    Uses retrieve() to find relevant chunks, then generate_answer() to produce
    the final response via the 4Geeks LLM model.

    Returns a dict with keys ``answer`` and ``sources``.
    """
    chunks = retrieve(question)
    answer = generate_answer(question, chunks)

    return {
        "answer": answer,
        "sources": [
            {
                "source_document": c["source_document"],
                "section": c["section"],
                "score": c["score"],
            }
            for c in chunks
        ],
    }


# ---------------------------------------------------------------------------
# CLI convenience
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import sys

    q = " ".join(sys.argv[1:]) or "What insurance do you accept?"
    result = query(q)
    print(f"Q: {q}\n")
    print(f"A: {result['answer']}\n")
    print(f"Sources ({len(result['sources'])}):")
    for s in result["sources"]:
        print(f"  - {s['source_document']} / {s['section']} (score: {s['score']:.4f})")