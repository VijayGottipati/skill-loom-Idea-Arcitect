"""
Smoke / integration checks for:
- ReasoningBank: POST /memory/reasoning, GET build-history, POST retrieve, vibes
- Chat history archive: POST /archive/chat (writes under .build_history/chats/)
- Continuous Tier 2: POST /tier2/run → /tier2/director twice with blueprint_version bump

There is no HTTP "prompt optimize" route. Prompt enrichment is:
- Tier 1/2: Tavily/Exa research + past_relevant_reasoning from memory
- Exa: useAutoprompt=True in app/services/exa_search.py

Usage:
  python scripts/e2e_aux_features.py                    # memory + archive only
  python scripts/e2e_aux_features.py --tier2-continuous # full Tier 2 x2 (needs Ollama/Gemini + APIs)

Env:
  COUNCIL_BASE_URL default http://127.0.0.1:8767
"""
from __future__ import annotations

import argparse
import os
import sys
import uuid
from pathlib import Path

import httpx

# Repo root on sys.path for local runs
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _ok(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")


def run_memory_and_archive(base: str, client: httpx.Client) -> str:
    sid = str(uuid.uuid4())
    r = client.get(f"{base}/health")
    _ok(r.status_code == 200, f"health {r.status_code}")

    # Memory: add reasoning → appears in build-history
    pr = client.post(
        f"{base}/memory/reasoning",
        json={
            "session_id": sid,
            "agent_id": "tier2_scout",
            "reasoning": "e2e probe: stack bias toward sqlite + litestar for tiny services",
            "phase": "e2e_test",
            "metadata": {"source": "e2e_aux_features"},
        },
    )
    _ok(pr.status_code == 200, f"memory/reasoning {pr.status_code} {pr.text}")
    bh = client.get(f"{base}/memory/build-history", params={"limit": 50})
    _ok(bh.status_code == 200, f"memory/build-history {bh.status_code}")
    rows = bh.json()
    _ok(isinstance(rows, list), "build-history not a list")
    _ok(any(x.get("session_id") == sid for x in rows), "new session missing from build-history")

    # Retrieve (needs working embeddings: Ollama nomic or Gemini)
    rr = client.post(
        f"{base}/memory/retrieve",
        json={"query": "sqlite litestar microservice", "agent_id": "tier2_scout", "top_k": 3},
    )
    _ok(rr.status_code == 200, f"memory/retrieve {rr.status_code}")
    res = rr.json().get("results") or []
    # If embeddings unavailable, results may be empty — still a working endpoint
    print(f"memory retrieve: {len(res)} hit(s) (0 ok if embed service down)")

    sv = client.post(
        f"{base}/memory/vibes",
        json={"agent_id": "e2e_agent", "vibes": {"style": "terse", "risk": "low"}},
    )
    _ok(sv.status_code == 200, f"memory/vibes POST {sv.status_code}")
    gv = client.get(f"{base}/memory/vibes/e2e_agent")
    _ok(gv.status_code == 200 and gv.json().get("style") == "terse", "memory/vibes GET mismatch")

    # Chat archive → files on disk
    ar = client.post(
        f"{base}/archive/chat",
        json={
            "session_id": sid,
            "messages": [
                {"role": "user", "content": "Planning a council run"},
                {"role": "assistant", "content": "Acknowledged."},
            ],
        },
    )
    _ok(ar.status_code == 200, f"archive/chat {ar.status_code}")
    paths = ar.json().get("paths") or {}
    jp = paths.get("json")
    _ok(jp and Path(jp).is_file(), f"archive json missing: {jp}")
    print("archive chat written:", jp)
    return sid


def run_continuous_tier2(
    base: str,
    client: httpx.Client,
    session_id: str,
    project: str,
    *,
    cycles: int = 2,
    run_scope_mirror: bool = False,
) -> None:
    gap = {
        "Concept_Name": "E2E Continuous Tier2",
        "Core_Innovation": "Smoke test two blueprint cycles",
        "Technical_Moat": "Automation",
        "Primary_Risk": "Timeout",
    }
    user_prompt = "Minimal prompt for Tier 2 e2e."

    for version in range(1, cycles + 1):
        run = client.post(
            f"{base}/tier2/run",
            json={
                "session_id": session_id,
                "project_name": project,
                "user_prompt": user_prompt,
                "gap_card": gap,
                "blueprint_version": version,
            },
        )
        if run.status_code != 200:
            raise SystemExit(f"tier2/run v{version} {run.status_code}: {run.text}")
        data = run.json()
        pause_id = data.get("pause_id")
        _ok(bool(pause_id), f"no pause_id v{version}")
        print(f"tier2/run v{version} pause_id={pause_id}")

        dr = client.post(
            f"{base}/tier2/director",
            json={
                "pause_id": pause_id,
                "director_input": "",
                "run_scope_mirror": run_scope_mirror,
            },
        )
        if dr.status_code != 200:
            raise SystemExit(f"tier2/director v{version} {dr.status_code}: {dr.text}")
        out = dr.json()
        bp = out.get("project_blueprint_path")
        arch = out.get("archive_dir")
        _ok(bp and Path(bp).is_file(), f"PROJECT_BLUEPRINT missing v{version}: {bp}")
        _ok(arch and Path(arch).is_dir(), f"archive_dir missing v{version}: {arch}")
        scope_obj = out.get("scope_mirror")
        print(
            f"tier2/director v{version} ok blueprint={bp} archive={arch} "
            f"scope={'yes' if isinstance(scope_obj, dict) else 'no'}"
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("COUNCIL_BASE_URL", "http://127.0.0.1:8767"))
    ap.add_argument(
        "--tier2-continuous",
        action="store_true",
        help="Run two Tier 2 cycles (slow; requires LLM + search keys as configured)",
    )
    ap.add_argument(
        "--tier2-scope",
        action="store_true",
        help="Run one Tier 2 cycle with run_scope_mirror=true to validate mirror + memory update path",
    )
    ap.add_argument("--tier2-cycles", type=int, default=2)
    ap.add_argument("--project-name", default="e2e_continuous_tier2")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    timeout = httpx.Timeout(3600.0, connect=30.0)
    with httpx.Client(timeout=timeout) as client:
        sid = run_memory_and_archive(base, client)
        print("OK memory + archive + vibes + (optional) retrieve")

        if args.tier2_continuous:
            run_continuous_tier2(
                base,
                client,
                sid,
                args.project_name,
                cycles=max(1, args.tier2_cycles),
                run_scope_mirror=False,
            )
            print("OK continuous Tier 2 (two run/director cycles, scope mirror off)")
        if args.tier2_scope:
            run_continuous_tier2(
                base,
                client,
                sid,
                f"{args.project_name}_scope",
                cycles=1,
                run_scope_mirror=True,
            )
            print("OK Tier 2 with run_scope_mirror=true (mirror + memory path exercised)")

    print("\nNote: Automatic ReasoningBank writes from SCOPE Mirror occur when POST /tier2/director")
    print("uses run_scope_mirror=true (DNA evolve + add_reasoning). Use --tier2-scope to verify.")


if __name__ == "__main__":
    main()
