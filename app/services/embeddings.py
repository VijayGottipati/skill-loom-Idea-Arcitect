"""Cosine similarity + Gemini text embeddings for SCOPE homeostasis."""

from __future__ import annotations

import math
from typing import Any

from app.config import settings


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def embed_text_sync(text: str) -> list[float]:
    if settings.llm_provider.strip().lower() == "ollama":
        from app.services.ollama_chat import embed_sync

        return embed_sync(
            settings.ollama_base_url,
            settings.ollama_embedding_model,
            text,
        )
    import google.generativeai as genai

    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not set for embeddings (set LLM_PROVIDER=ollama to use local embeddings).")
    genai.configure(api_key=settings.gemini_api_key)
    result: Any = genai.embed_content(
        model=settings.embedding_model,
        content=text,
        task_type="semantic_similarity",
    )
    emb = result.get("embedding") if isinstance(result, dict) else getattr(result, "embedding", None)
    if not emb:
        raise RuntimeError("Embedding API returned no vector.")
    return list(emb)
