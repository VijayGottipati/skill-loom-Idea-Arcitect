"""Local LLM via Ollama native HTTP API (/api/chat, /api/embeddings)."""

from __future__ import annotations

import base64
import json
import re
from typing import Any

import httpx

_JSON_FENCE = re.compile(r"^```(?:json)?\s*", re.IGNORECASE)
_JSON_FENCE_END = re.compile(r"\s*```$")


def strip_json_fences(raw: str) -> str:
    s = (raw or "").strip()
    s = _JSON_FENCE.sub("", s)
    s = _JSON_FENCE_END.sub("", s)
    return s.strip()


def _native_chat_message_content(data: dict[str, Any]) -> str:
    msg = data.get("message") or {}
    return (msg.get("content") or "").strip()


def chat_json_sync(
    base_url: str,
    model: str,
    system: str,
    user: str,
    *,
    temperature: float = 0.35,
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """POST /api/chat with format=json — works on all Ollama builds (avoids /v1 404)."""
    url = f"{base_url.rstrip('/')}/api/chat"
    sys_full = (
        system
        + "\n\nYou must respond with a single valid JSON object only. "
        "No markdown code fences, no text before or after the JSON."
    )
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_full},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "format": "json",
        "options": {"temperature": temperature},
    }
    t = httpx.Timeout(timeout_sec, connect=min(120.0, float(timeout_sec)))
    with httpx.Client(timeout=t) as client:
        r = client.post(url, json=payload)
        r.raise_for_status()
        out = r.json()
    content = _native_chat_message_content(out)
    content = strip_json_fences(content)
    if not content:
        raise RuntimeError(f"Ollama returned empty assistant content: {out!r}")
    try:
        return json.loads(content)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"Ollama JSON parse failed ({e}). First 240 chars: {content[:240]!r}"
        ) from e


def chat_text_sync(
    base_url: str,
    model: str,
    system: str,
    user: str,
    *,
    temperature: float = 0.25,
    timeout_sec: float = 300.0,
) -> str:
    """POST /api/chat — plain text (e.g. Markdown CEO blueprint)."""
    url = f"{base_url.rstrip('/')}/api/chat"
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "options": {"temperature": temperature},
    }
    t = httpx.Timeout(timeout_sec, connect=min(120.0, float(timeout_sec)))
    with httpx.Client(timeout=t) as client:
        r = client.post(url, json=payload)
        r.raise_for_status()
        out = r.json()
    text = _native_chat_message_content(out)
    if not text:
        raise RuntimeError(f"Ollama returned empty assistant content: {out!r}")
    return text


def ollama_vision_json_sync(
    base_url: str,
    model: str,
    prompt: str,
    images_b64: list[str],
    *,
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """
    POST /api/chat with base64-encoded images (no data: prefix).
    Uses Ollama's native API (e.g. llava, moondream). Request JSON via format.
    """
    url = f"{base_url.rstrip('/')}/api/chat"
    sys_prompt = (
        prompt
        + "\n\nRespond with a single valid JSON object only. No markdown fences, no extra text."
    )
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": sys_prompt,
                "images": images_b64,
            }
        ],
        "stream": False,
        "format": "json",
    }
    with httpx.Client(timeout=timeout_sec) as client:
        r = client.post(url, json=payload)
        r.raise_for_status()
        data = r.json()
    msg = data.get("message") or {}
    content = (msg.get("content") or "").strip()
    content = strip_json_fences(content)
    if not content:
        raise RuntimeError(f"Ollama vision returned empty content: {data!r}")
    try:
        return json.loads(content)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"Ollama vision JSON parse failed ({e}). First 240 chars: {content[:240]!r}"
        ) from e


def bytes_images_to_b64(parts: list[tuple[str, bytes]]) -> list[str]:
    """Encode (mime, raw bytes) as standard base64 strings for Ollama."""
    return [base64.standard_b64encode(raw).decode("ascii") for _, raw in parts]


def embed_sync(base_url: str, model: str, text: str, *, timeout_sec: float = 120.0) -> list[float]:
    """POST /api/embeddings — used for SCOPE cosine similarity when LLM_PROVIDER=ollama."""
    url = f"{base_url.rstrip('/')}/api/embeddings"
    with httpx.Client(timeout=timeout_sec) as client:
        r = client.post(url, json={"model": model, "prompt": text})
        r.raise_for_status()
        data = r.json()
    emb = data.get("embedding")
    if not isinstance(emb, list) or not emb:
        raise RuntimeError(f"Ollama embeddings returned no vector: {data!r}")
    return [float(x) for x in emb]
