import httpx

from app.config import settings


async def exa_search(query: str, num_results: int = 8) -> list[dict]:
    key = settings.exa_api_key
    if not key:
        return []

    payload = {
        "query": query,
        "numResults": num_results,
        "useAutoprompt": True,
        "type": "neural",
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await client.post(
            "https://api.exa.ai/search",
            headers={"x-api-key": key, "Content-Type": "application/json"},
            json=payload,
        )
        r.raise_for_status()
        data = r.json()
    out = []
    for item in data.get("results") or []:
        out.append(
            {
                "title": item.get("title") or "",
                "url": item.get("url") or "",
                "text": (item.get("text") or item.get("content") or "")[:2000],
            }
        )
    return out
