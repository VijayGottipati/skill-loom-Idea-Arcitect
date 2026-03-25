"""
Console Director flow for Tier 2 (blocking input()).

Usage (from project root):
  python -m app.tier2_cli --session-id RUN1 --project-name MyApp --gap-card gap.json

gap.json: JSON object with Concept_Name, Core_Innovation, Technical_Moat, Primary_Risk
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path


def main() -> None:
    from app.services.local_tracer import LocalTracer
    from app.services.tier2_scaling import Tier2Error, tier2_console_director_flow

    p = argparse.ArgumentParser(description="Tier 2 + Director console (blocking)")
    p.add_argument("--session-id", required=True)
    p.add_argument("--project-name", required=True)
    p.add_argument("--blueprint-version", type=int, default=1)
    p.add_argument(
        "--gap-card",
        required=True,
        help="Path to gap_card JSON file",
    )
    p.add_argument("--user-prompt", default="")
    p.add_argument("--no-scope", action="store_true", help="Skip SCOPE Mirror at end")
    args = p.parse_args()

    path = Path(args.gap_card)
    if not path.is_file():
        print(f"Gap card file not found: {path}", file=sys.stderr)
        sys.exit(1)
    gap = json.loads(path.read_text(encoding="utf-8"))

    tracer = LocalTracer()

    async def _run() -> None:
        try:
            out = await tier2_console_director_flow(
                args.session_id,
                args.project_name,
                args.blueprint_version,
                gap,
                args.user_prompt,
                tracer,
                run_scope_mirror_flag=not args.no_scope,
            )
            print(json.dumps(out, indent=2, ensure_ascii=False))
        except Tier2Error as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)

    asyncio.run(_run())


if __name__ == "__main__":
    main()
