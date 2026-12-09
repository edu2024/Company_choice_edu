"""
data/pipelines/rag.py — HealthCore RAG Knowledge Base: retrieve & query

Responsibilities:
  retrieve()  — embed query, search Qdrant, filter by threshold
  query()     — build a salesperson-voice prompt from retrieved chunks

Qdrant collection: healthcore_knowledge
"""

import os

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
# ---------------------------------------------------------------------------
# Generate answer (standalone, for LangGraph node)
# ---------------------------------------------------------------------------
def generate_answer(question: str, chunks: list[dict]) -> str:
    """
    Build an answer string from *question* and a list of retrieved *chunks*.

    This is the isolated generation step that the LangGraph ``query_node``
    calls. It does **not** call ``retrieve()`` internally — the caller
    is responsible for providing the context.
    """
    if not chunks:
        return (
            "I'm sorry, but I don't have enough information in our "
            "available policies to answer that question accurately. "
            "I'd recommend contacting our support team or the relevant "
            "department directly so they can help you with the specifics."
        )

    answer_parts = [f"Based on our policies:"]
    for c in chunks:
        answer_parts.append(f"- {c['text']}")
    return "\n".join(answer_parts)


# ---------------------------------------------------------------------------
# Query (generation)
# ---------------------------------------------------------------------------
def query(question: str) -> dict:
    """
    Answer *question* in the voice of a HealthCore patient coordinator.

    Delegates to ``retrieve()`` and ``generate_answer()`` so both steps
    are independently testable.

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