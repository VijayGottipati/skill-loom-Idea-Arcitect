"""
SCOPE Mirror — post-blueprint evolution: MirrorJudge cognitive autopsy + DNA updates.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import AsyncSessionLocal
from app.models.dna import AgentDNA
from app.schemas.scope import EvolutionReportLine, ScopeEvolveResponse
from app.services.embeddings import cosine_similarity, embed_text_sync
from app.services.local_tracer import LocalTracer
from app.services.memory_bank import get_reasoning_bank
from app.services.ollama_chat import chat_json_sync

MIRROR_AGENTS = ("apex", "fox", "anchor", "ledger", "weaver")
MIRROR_TIER2_AGENTS = (
    "tier2_scout",
    "tier2_guardrail",
    "tier2_visionary",
    "tier2_user_zero",
    "tier2_ceo",
)


def _mirror_fallback_payload() -> dict[str, Any]:
    return {
        "agents": {aid: {} for aid in MIRROR_AGENTS},
        "tier2_agents": {aid: {} for aid in MIRROR_TIER2_AGENTS},
    }


class MirrorServiceError(RuntimeError):
    pass


def _safe_session_id(session_id: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:120]


def _tier1_log_path(session_id: str) -> Path:
    return settings.logs_dir / f"tier1_debate_{_safe_session_id(session_id)}.log"


def _blueprint_path() -> Path:
    return settings.project_root / "PROJECT_BLUEPRINT.md"


def _read_text(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def read_tier2_scaling_log_tail(max_chars: int = 120_000) -> str:
    p = settings.logs_dir / "tier2_scaling.log"
    if not p.is_file():
        return ""
    t = _read_text(p)
    return t[-max_chars:] if len(t) > max_chars else t


def _mirror_judge_prompts(
    tier1_transcript: str,
    blueprint_md: str,
    tier2_excerpt: str = "",
) -> tuple[str, str]:
    system = (
        "You are the MirrorJudge for The Architect's Council (SCOPE evolution). "
        "Perform a cognitive autopsy on each agent's Tier 1 performance given the debate transcript "
        "and the final project blueprint. "
        "For EACH agent (apex, fox, anchor, ledger, weaver), evaluate: "
        "(1) whether their confidence would have matched the actual value of their argument; "
        "(2) whether they missed a key technical detail another agent caught; "
        "(3) whether reasoning was too generic or overly 'safe'. "
        "If tier2_scaling_telemetry is non-empty, use it as additional signal about Tier 2 builder performance "
        "(scout stack, guardrails, UX, user-friction) when judging how well Tier 1 agents set up the project. "
        "Then produce evolution guidance: tactical_fixes (short bullets), ideological_shift (one sentence), "
        "and strategic_update: a single new paragraph to APPEND to that agent's mutable ideology "
        "(must be concrete, actionable, and consistent with their role). "
        "Also perform a cognitive autopsy for EACH Tier 2 builder role given the blueprint and tier2 telemetry: "
        "(tier2_scout, tier2_guardrail, tier2_visionary, tier2_user_zero, tier2_ceo). "
        "Same fields as Tier 1 agents. "
        "Output JSON ONLY with shape: "
        '{"agents": {"apex": {...same fields...}, ...}, '
        '"tier2_agents": {"tier2_scout": {...same fields...}, "tier2_guardrail": {...}, ...}} '
        "Include ALL Tier 1 keys: apex, fox, anchor, ledger, weaver. "
        "Include ALL Tier 2 keys: tier2_scout, tier2_guardrail, tier2_visionary, tier2_user_zero, tier2_ceo."
    )
    user = json.dumps(
        {
            "tier1_transcript_excerpt": tier1_transcript[:120_000],
            "project_blueprint_md": blueprint_md[:120_000],
            "tier2_scaling_telemetry": (tier2_excerpt or "")[:80_000],
        },
        ensure_ascii=False,
    )
    return system, user


def _mirror_judge_gemini_sync(
    tier1_transcript: str,
    blueprint_md: str,
    tier2_excerpt: str = "",
) -> dict[str, Any]:
    import google.generativeai as genai

    if not settings.gemini_api_key:
        raise MirrorServiceError("GEMINI_API_KEY is not set (required for MirrorJudge when LLM_PROVIDER=gemini).")

    system, user = _mirror_judge_prompts(tier1_transcript, blueprint_md, tier2_excerpt)
    genai.configure(api_key=settings.gemini_api_key)
    model = genai.GenerativeModel(
        model_name=settings.mirror_model,
        system_instruction=system,
    )
    generation_config = genai.GenerationConfig(
        response_mime_type="application/json",
        temperature=0.25,
    )
    resp = model.generate_content(user, generation_config=generation_config)
    raw = (resp.text or "").strip()
    if not raw:
        raise MirrorServiceError("MirrorJudge returned empty JSON.")
    return json.loads(raw)


def _mirror_judge_ollama_sync(
    tier1_transcript: str,
    blueprint_md: str,
    tier2_excerpt: str = "",
) -> dict[str, Any]:
    system, user = _mirror_judge_prompts(tier1_transcript, blueprint_md, tier2_excerpt)
    user_try = user
    for attempt in range(2):
        try:
            return chat_json_sync(
                settings.ollama_base_url,
                settings.mirror_model,
                system,
                user_try,
                temperature=0.2,
                timeout_sec=600.0,
            )
        except RuntimeError:
            if attempt == 0:
                user_try = (
                    user
                    + "\n\n[validator] Prior output was invalid JSON. "
                    "Return one JSON object only with keys exactly: agents, tier2_agents."
                )
                continue
            raise
    raise MirrorServiceError("MirrorJudge Ollama JSON call failed after retries.")


async def _mirror_judge(
    tier1_transcript: str,
    blueprint_md: str,
    tracer: LocalTracer,
    tier2_excerpt: str = "",
) -> dict[str, Any]:
    try:
        if settings.llm_provider.strip().lower() == "ollama":
            data = await asyncio.to_thread(
                _mirror_judge_ollama_sync,
                tier1_transcript,
                blueprint_md,
                tier2_excerpt,
            )
            prov = "ollama"
        else:
            data = await asyncio.to_thread(
                _mirror_judge_gemini_sync,
                tier1_transcript,
                blueprint_md,
                tier2_excerpt,
            )
            prov = "gemini"
        tracer.council_core(
            "scope.mirror_judge",
            extra={"model": settings.mirror_model, "provider": prov},
        )
        return data
    except Exception as e:
        tracer.council_core("scope.mirror_judge.error", extra={"error": str(e)}, level="ERROR")
        tracer.council_core("scope.mirror_judge.fallback", extra={"reason": str(e)}, level="WARNING")
        return _mirror_fallback_payload()


def _merge_ideology(existing: str, strategic_update: str, new_version: int) -> str:
    sep = f"\n\n--- SCOPE Mirror v{new_version} — {datetime.now(UTC).date().isoformat()} ---\n\n"
    return (existing.rstrip() + sep + strategic_update.strip()).strip()


def _print_evolution_report(lines: list[EvolutionReportLine]) -> None:
    for ln in lines:
        status = "UPDATED" if ln.updated else ("DRIFT_REJECTED" if ln.drift_rejected else "SKIPPED")
        print(
            f"Agent: {ln.agent_id} | Version: {ln.version_before} -> {ln.version_after} | "
            f"Major Lesson: {ln.major_lesson} | {status}"
        )


async def _embed_pair(seed_text: str, evolved_text: str) -> float:
    v1 = await asyncio.to_thread(embed_text_sync, seed_text)
    v2 = await asyncio.to_thread(embed_text_sync, evolved_text)
    return cosine_similarity(v1, v2)


def _record_mirror_reasoning(
    *,
    session_id: str,
    agent_id: str,
    lesson: str,
    tier_label: str,
    version: int,
    updated: bool,
    drift_rejected: bool,
    tracer: LocalTracer,
) -> None:
    """Persist mirror lessons even when DNA update is skipped."""
    text = (lesson or "").strip() or "No strategic update generated by MirrorJudge."
    try:
        bank = get_reasoning_bank()
        bank.add_reasoning(
            session_id=session_id,
            agent_id=agent_id,
            reasoning=text,
            phase="evolution_mirror",
            metadata={
                "tier": tier_label,
                "version": version,
                "updated": updated,
                "drift_rejected": drift_rejected,
            },
        )
    except Exception as e:
        tracer.council_core(
            "mirror.bank_error",
            extra={"error": str(e), "agent_id": agent_id},
            level="ERROR",
        )


async def _evolve_one_agent(
    session: AsyncSession,
    aid: str,
    block: Any,
    session_id: str,
    tracer: LocalTracer,
    *,
    tier_label: str,
) -> EvolutionReportLine:
    if not isinstance(block, dict):
        _record_mirror_reasoning(
            session_id=session_id,
            agent_id=aid,
            lesson=f"MirrorJudge omitted this {tier_label} agent block.",
            tier_label=tier_label,
            version=0,
            updated=False,
            drift_rejected=False,
            tracer=tracer,
        )
        return EvolutionReportLine(
            agent_id=aid,
            version_before=0,
            version_after=0,
            major_lesson=f"MirrorJudge omitted this {tier_label} agent block.",
            updated=False,
        )

    row = await session.get(AgentDNA, aid)
    if not row:
        _record_mirror_reasoning(
            session_id=session_id,
            agent_id=aid,
            lesson="No DNA row for agent; run app startup seed or POST /dna/agents.",
            tier_label=tier_label,
            version=0,
            updated=False,
            drift_rejected=False,
            tracer=tracer,
        )
        return EvolutionReportLine(
            agent_id=aid,
            version_before=0,
            version_after=0,
            major_lesson="No DNA row for agent; run app startup seed or POST /dna/agents.",
            updated=False,
        )

    strategic = str(block.get("strategic_update") or "").strip()
    lesson = str(block.get("cognitive_autopsy") or block.get("ideological_shift") or "").strip()
    if not strategic:
        _record_mirror_reasoning(
            session_id=session_id,
            agent_id=aid,
            lesson=lesson or "No strategic_update from judge.",
            tier_label=tier_label,
            version=row.version,
            updated=False,
            drift_rejected=False,
            tracer=tracer,
        )
        return EvolutionReportLine(
            agent_id=aid,
            version_before=row.version,
            version_after=row.version,
            major_lesson=lesson or "No strategic_update from judge.",
            updated=False,
            ideology_before=row.ideology,
            ideology_after=row.ideology,
        )

    seed_persona = row.persona_trait.strip()
    new_ver = row.version + 1
    merged = _merge_ideology(row.ideology, strategic, new_ver)

    sim = await _embed_pair(seed_persona, merged)
    if sim < settings.scope_drift_threshold:
        tracer.evolution_error(
            "Character drift — ideology update rejected",
            {
                "agent_id": aid,
                "session_id": session_id,
                "cosine_similarity": round(sim, 4),
                "threshold": settings.scope_drift_threshold,
                "tier": tier_label,
            },
        )
        _record_mirror_reasoning(
            session_id=session_id,
            agent_id=aid,
            lesson=lesson,
            tier_label=tier_label,
            version=row.version,
            updated=False,
            drift_rejected=True,
            tracer=tracer,
        )
        return EvolutionReportLine(
            agent_id=aid,
            version_before=row.version,
            version_after=row.version,
            major_lesson=lesson,
            updated=False,
            drift_rejected=True,
            ideology_before=row.ideology,
            ideology_after=merged, # Show the rejected one for comparison
        )

    row.ideology = merged
    row.version = new_ver
    row.xp = row.xp + 10
    await session.commit()
    await session.refresh(row)

    _record_mirror_reasoning(
        session_id=session_id,
        agent_id=aid,
        lesson=lesson,
        tier_label=tier_label,
        version=new_ver,
        updated=True,
        drift_rejected=False,
        tracer=tracer,
    )

    return EvolutionReportLine(
        agent_id=aid,
        version_before=new_ver - 1,
        version_after=new_ver,
        major_lesson=lesson or "SCOPE strategic update applied.",
        updated=True,
        ideology_before=merged[: -len(strategic)].strip(), # Reconstruct pre-merge
        ideology_after=merged,
    )


async def run_scope_mirror(
    session_id: str,
    blueprint_markdown: str | None,
    tracer: LocalTracer,
    *,
    tier2_scaling_excerpt: str | None = None,
) -> ScopeEvolveResponse:
    """
    Read tier1 log + blueprint, run MirrorJudge, update DNA with embedding guardrail.
    """
    settings.logs_dir.mkdir(parents=True, exist_ok=True)

    log_path = _tier1_log_path(session_id)
    tier1_text = _read_text(log_path)
    tier1_found = bool(tier1_text.strip())

    if blueprint_markdown is not None:
        bp_text = blueprint_markdown
        bp_source = "inline"
    else:
        bp_path = _blueprint_path()
        bp_text = _read_text(bp_path)
        bp_source = str(bp_path.resolve())
        if not bp_text.strip():
            raise MirrorServiceError(
                f"No blueprint text provided and {bp_path.name} is missing or empty."
            )

    t2 = tier2_scaling_excerpt if tier2_scaling_excerpt is not None else read_tier2_scaling_log_tail()
    judge = await _mirror_judge(tier1_text, bp_text, tracer, t2)
    agents_block = judge.get("agents") or {}
    if not isinstance(agents_block, dict):
        raise MirrorServiceError("MirrorJudge JSON missing 'agents' object.")

    tier2_block = judge.get("tier2_agents") or {}
    if not isinstance(tier2_block, dict):
        tier2_block = {}

    reports: list[EvolutionReportLine] = []

    async with AsyncSessionLocal() as session:
        for aid in MIRROR_AGENTS:
            reports.append(
                await _evolve_one_agent(
                    session,
                    aid,
                    agents_block.get(aid),
                    session_id,
                    tracer,
                    tier_label="tier1",
                )
            )
        for aid in MIRROR_TIER2_AGENTS:
            reports.append(
                await _evolve_one_agent(
                    session,
                    aid,
                    tier2_block.get(aid),
                    session_id,
                    tracer,
                    tier_label="tier2",
                )
            )

    _print_evolution_report(reports)
    tracer.event(
        "scope.complete",
        {"session_id": session_id, "updated": sum(1 for r in reports if r.updated)},
    )

    return ScopeEvolveResponse(
        session_id=session_id,
        blueprint_source=bp_source,
        tier1_log_found=tier1_found,
        reports=reports,
        message="SCOPE Mirror evolution finished.",
    )


async def background_run_scope_mirror(
    session_id: str,
    blueprint_markdown: str,
    tracer: LocalTracer,
) -> None:
    try:
        await run_scope_mirror(session_id, blueprint_markdown, tracer)
    except Exception as e:
        tracer.evolution_error(
            "background scope mirror failed",
            {"session_id": session_id, "error": str(e)},
        )
        tracer.council_core("scope.background.error", extra={"session_id": session_id, "error": str(e)}, level="ERROR")


async def run_fox_mirror(
    session_id: str,
    blueprint_markdown: str | None,
    tracer: LocalTracer,
) -> dict[str, Any]:
    """
    Targeted SCOPE evolution for ONLY the `fox` agent.
    This is intentionally faster than full MirrorJudge to validate the DNA update loop.
    """
    # Read inputs.
    tier1_text = _read_text(_tier1_log_path(session_id))
    tier1_found = bool(tier1_text.strip())
    if blueprint_markdown is not None:
        bp_text = blueprint_markdown
        bp_source = "inline"
    else:
        bp_path = _blueprint_path()
        bp_text = _read_text(bp_path)
        bp_source = str(bp_path.resolve())
        if not bp_text.strip():
            raise MirrorServiceError(
                f"No blueprint text provided and {bp_path.name} is missing or empty."
            )

    async with AsyncSessionLocal() as session:
        row = await session.get(AgentDNA, "fox")
        if not row:
            raise MirrorServiceError("Missing DNA row for agent 'fox'.")

        seed_persona = (row.persona_trait or "").strip()
        previous_ideology = (row.ideology or "").strip()
        previous_version = int(row.version or 0)

        # Quick judge: only fox strategic update + cognitive autopsy.
        system = (
            "You are a targeted MirrorJudge for The Architect's Council.\n"
            "Evolve ONLY the 'fox' skill ideology. You must produce a JSON object only with keys:\n"
            '  {"cognitive_autopsy": "...", "strategic_update": "..." }\n'
            "Constraints:\n"
            "- cognitive_autopsy: <= 80 chars.\n"
            "- strategic_update: <= 240 chars, concrete and directly appendable.\n"
            "- strategic_update MUST reuse at least one exact phrase from existing_ideology.\n"
            "- strategic_update should be phrased as an addendum that tightens Fox's negation heuristics.\n"
            "- strategic_update must stay consistent with fox role: market-gap realism and negation/orthogonality.\n"
            "Output JSON only."
        )
        user = json.dumps(
            {
                # Keep judge inputs small to avoid very long single-shot calls.
                "fox_persona_trait": seed_persona,
                "existing_ideology": previous_ideology,
                "tier1_transcript_excerpt": tier1_text[:5_000],
                "project_blueprint_md": bp_text[:5_000],
                "blueprint_source": bp_source,
                "scope": "fox_only",
            },
            ensure_ascii=False,
        )

        # Single judge call: only evolve fox (fast-path).
        fox_block: dict[str, Any]
        if settings.llm_provider.strip().lower() == "ollama":
            # Use a short timeout: if the model can't answer quickly, fail fast.
            fox_block = await asyncio.to_thread(
                chat_json_sync,
                settings.ollama_base_url,
                settings.mirror_model,
                system,
                user,
                temperature=0.15,
                timeout_sec=45.0,
            )
        else:
            if not settings.gemini_api_key:
                raise MirrorServiceError(
                    "GEMINI_API_KEY is not set (required when LLM_PROVIDER=gemini)."
                )
            import google.generativeai as genai

            genai.configure(api_key=settings.gemini_api_key)
            model = genai.GenerativeModel(
                model_name=settings.mirror_model,
                system_instruction=system,
            )
            generation_config = genai.GenerationConfig(
                response_mime_type="application/json",
                temperature=0.2,
            )
            resp = model.generate_content(user, generation_config=generation_config)
            raw = (resp.text or "").strip()
            if not raw:
                raise MirrorServiceError("FoxMirrorJudge returned empty JSON.")
            try:
                fox_block = json.loads(raw)
            except json.JSONDecodeError as e:
                raise MirrorServiceError(
                    f"FoxMirrorJudge returned invalid JSON ({e}). First 200 chars: {raw[:200]!r}"
                ) from e

        strategic = str(fox_block.get("strategic_update") or "").strip()
        lesson = str(fox_block.get("cognitive_autopsy") or "").strip()
        # Hard clamp in case the model ignores brevity constraints.
        if len(strategic) > 260:
            strategic = strategic[:260].rstrip()
        if len(lesson) > 120:
            lesson = lesson[:120].rstrip()
        if not strategic:
            return {
                "session_id": session_id,
                "blueprint_source": bp_source,
                "updated": False,
                "drift_rejected": False,
                "lesson": lesson or "No strategic_update generated.",
                "version_before": previous_version,
                "version_after": previous_version,
                "ideology_before": previous_ideology,
                "ideology_after": previous_ideology,
                "cosine_similarity": None,
                "tier1_found": tier1_found,
            }

        new_ver = previous_version + 1
        merged = _merge_ideology(previous_ideology, strategic, new_ver)

        # Drift guard anchor: persona + existing ideology (stronger, more stable).
        anchor = "\n".join([seed_persona, previous_ideology]).strip()
        if not anchor:
            anchor = "Fox_Negation: market gap realism, negation constraints, avoid hype, prefer asymmetric advantages."
        sim = await _embed_pair(anchor, merged)
        # If the judge explicitly grounded itself in the existing ideology, allow a lower similarity
        # than the global threshold (this is still drift-guarded, just less brittle).
        grounded = previous_ideology and (previous_ideology[:60] in strategic or previous_ideology[:40] in strategic)
        effective_threshold = settings.scope_drift_threshold
        if grounded:
            effective_threshold = min(effective_threshold, 0.5)

        if sim < effective_threshold:
            # Reject drift update.
            return {
                "session_id": session_id,
                "blueprint_source": bp_source,
                "updated": False,
                "drift_rejected": True,
                "lesson": lesson or "Drift rejected by embedding guardrail.",
                "version_before": previous_version,
                "version_after": previous_version,
                "ideology_before": previous_ideology,
                "ideology_after": previous_ideology,
                "cosine_similarity": sim,
                "tier1_found": tier1_found,
            }

        row.ideology = merged
        row.version = new_ver
        row.xp = int(row.xp or 0) + 10
        await session.commit()
        await session.refresh(row)

        tracer.evolution_error(
            "Fox mirror updated (targeted)",
            {
                "session_id": session_id,
                "agent_id": "fox",
                "version_before": previous_version,
                "version_after": new_ver,
                "cosine_similarity": sim,
                "tier1_found": tier1_found,
            },
        )

        return {
            "session_id": session_id,
            "blueprint_source": bp_source,
            "updated": True,
            "drift_rejected": False,
            "lesson": lesson,
            "version_before": previous_version,
            "version_after": new_ver,
            "ideology_before": previous_ideology,
            "ideology_after": merged,
            "cosine_similarity": sim,
            "tier1_found": tier1_found,
        }
