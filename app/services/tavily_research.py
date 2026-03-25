import httpx

from app.config import settings


def _clip_tavily_query(q: str, max_len: int) -> str:
    """Tavily rejects queries over ~400 characters; keep full string semantics at the start."""
    s = (q or "").strip()
    if max_len < 8:
        max_len = 8
    if len(s) <= max_len:
        return s
    return s[: max_len - 1].rstrip() + "…"


async def tavily_search(query: str, max_results: int = 8) -> list[dict]:
    key = settings.tavily_api_key
    if not key:
        raise RuntimeError("TAVILY_API_KEY is not set")

    max_q = int(getattr(settings, "tavily_max_query_chars", 400) or 400)
    max_q = max(8, min(max_q, 400))
    query = _clip_tavily_query(query, max_q)

    depth = (settings.tavily_search_depth or "basic").strip().lower()
    if depth not in ("basic", "advanced"):
        depth = "basic"

    payload = {
        "api_key": key,
        "query": query,
        "search_depth": depth,
        "include_answer": True,
        "max_results": max_results,
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        try:
            r = await client.post("https://api.tavily.com/search", json=payload)
            r.raise_for_status()
        except httpx.HTTPStatusError as e:
            body = (e.response.text or "")[:2000]
            raise RuntimeError(
                f"Tavily HTTP {e.response.status_code}: {body or str(e)}"
            ) from e
        data = r.json()
    return list(data.get("results") or [])
