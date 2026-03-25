"""Smoke: POST /tier1/run with MemoraAI prompt. Run from project root."""
import json
import sys
import uuid

import httpx

BASE = "http://127.0.0.1:8767"
PROMPT = """MemoraAI – Hybrid Memory-Powered Autonomous Research & Personal Knowledge Agent
(One unified project that combines short-term + long-term + graph-based memory into a single agent, plus custom "skills" (tools) that dramatically boost its capabilities. Fully deployable as a live public demo for interviews.)"""


def main() -> int:
    sid = str(uuid.uuid4())
    # Tier 1 + Ollama: many sequential LLM calls (can exceed 30+ minutes on CPU).
    with httpx.Client(timeout=httpx.Timeout(3600.0, connect=30.0)) as client:
        r = client.get(f"{BASE}/health")
        print("health", r.status_code, r.json())
        r.raise_for_status()

        body = {"session_id": sid, "user_prompt": PROMPT}
        print("POST /tier1/run session_id=", sid, flush=True)
        r2 = client.post(f"{BASE}/tier1/run", json=body)
        print("tier1 status", r2.status_code, flush=True)
        try:
            data = r2.json()
        except Exception:
            print(r2.text[:5000])
            return 1
        if r2.status_code != 200:
            print(json.dumps(data, indent=2)[:8000])
            return 1
        print("OK keys:", sorted(data.keys()))
        gc = data.get("gap_card") or {}
        print("gap_card Concept_Name:", (gc.get("Concept_Name") or "")[:120])
        print("transcript_log", data.get("transcript_log"))
        return 0


if __name__ == "__main__":
    sys.exit(main())
