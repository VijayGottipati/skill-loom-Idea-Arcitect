from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import AsyncSessionLocal
from app.models.dna import AgentDNA
from app.services.embeddings import cosine_similarity, embed_text_sync
from app.services.exa_search import exa_search
from app.services.local_tracer import LocalTracer
from app.services.mirror_service import MirrorServiceError
from app.services.ollama_chat import chat_json_sync, chat_text_sync, strip_json_fences
from app.services.tavily_research import tavily_search


SkillName = Literal["fox_negation", "apex_ideation", "anchor_stress_test", "user_zero_audit", "protocol_scout"]


SKILL_AGENT_ID: dict[SkillName, str] = {
    "fox_negation": "fox",
    "apex_ideation": "apex",
    "anchor_stress_test": "anchor",
    "user_zero_audit": "tier2_user_zero",
    "protocol_scout": "tier2_scout",
}

SKILL_REQUIRED_FIELDS: dict[SkillName, tuple[str, ...]] = {
    "fox_negation": ("forbidden_features",),
    "apex_ideation": ("core_concept", "differentiator", "architecture_intent", "key_components"),
    "anchor_stress_test": ("fatal_flaw", "assumptions", "repair_plan", "revised_core_concept"),
    "user_zero_audit": (
        "three_reasons_humans_would_hate_or_fail",
        "confusion_points",
        "support_nightmares",
        "fixes",
    ),
    "protocol_scout": (
        "languages",
        "databases",
        "apis",
        "libraries",
        "stack_rationale",
        "performance_notes",
        "citations",
        "roadmap",
        "risk_ledger",
    ),
}


@dataclass
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return int(self.prompt_tokens or 0) + int(self.completion_tokens or 0)


@dataclass
class SkillRunMetrics:
    skill_name: SkillName
    success_score: float
    latency_seconds: float
    cost_proxy_tokens: int
    utility_score: float
    weak: bool


def _safe_project_name(name: str) -> str:
    s = (name or "").strip()
    s = "".join(c if c.isalnum() or c in "._-" else "_" for c in s)
    return (s[:100] or "project").strip("_")


def _skill_logger() -> logging.Logger:
    logger = logging.getLogger("architect.skill_loom.performance")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(settings.logs_dir / "skill_performance.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(fh)
    return logger


async def _load_dna(session: AsyncSession, agent_id: str) -> AgentDNA:
    row = await session.get(AgentDNA, agent_id)
    if not row:
        raise MirrorServiceError(f"Missing DNA for agent '{agent_id}'. Seed DNA on startup first.")
    return row


def _required_fields_present(obj: Any, required: tuple[str, ...]) -> float:
    if not isinstance(obj, dict):
        return 0.0
    if not required:
        return 0.0
    present = 0
    for k in required:
        if k not in obj:
            continue
        v = obj.get(k)
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            continue
        if isinstance(v, list) and len(v) == 0:
            continue
        if isinstance(v, dict) and len(v) == 0:
            continue
        present += 1
    return present / len(required)


async def _gemini_generate_json_sync(system: str, user: str, model_name: str) -> tuple[dict[str, Any], LLMUsage]:
    import google.generativeai as genai

    genai.configure(api_key=settings.gemini_api_key)
    model = genai.GenerativeModel(model_name=model_name, system_instruction=system)
    generation_config = genai.GenerationConfig(
        response_mime_type="application/json",
        temperature=0.35,
    )
    resp = model.generate_content(user, generation_config=generation_config)
    raw = strip_json_fences((resp.text or "").strip())
    if not raw:
        raise MirrorServiceError("Gemini returned empty JSON response.")
    um = getattr(resp, "usage_metadata", None)
    usage = LLMUsage(
        prompt_tokens=int(getattr(um, "prompt_token_count", 0) or 0),
        completion_tokens=int(getattr(um, "candidates_token_count", 0) or 0),
    )
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise MirrorServiceError(f"Gemini returned invalid JSON ({e}). First 200 chars: {raw[:200]!r}") from e
    return parsed, usage


async def _gemini_generate_text_sync(system: str, user: str, model_name: str) -> tuple[str, LLMUsage]:
    import google.generativeai as genai

    genai.configure(api_key=settings.gemini_api_key)
    model = genai.GenerativeModel(model_name=model_name, system_instruction=system)
    generation_config = genai.GenerationConfig(temperature=0.25)
    resp = model.generate_content(user, generation_config=generation_config)
    raw = (resp.text or "").strip()
    um = getattr(resp, "usage_metadata", None)
    usage = LLMUsage(
        prompt_tokens=int(getattr(um, "prompt_token_count", 0) or 0),
        completion_tokens=int(getattr(um, "candidates_token_count", 0) or 0),
    )
    return raw, usage


async def _chat_json_with_usage(
    system: str,
    user: str,
    tracer: LocalTracer,
    *,
    label: str,
    model: str,
    temperature: float = 0.35,
) -> tuple[dict[str, Any], LLMUsage]:
    if settings.llm_provider.strip().lower() == "ollama":
        data = await asyncio.to_thread(
            chat_json_sync,
            settings.ollama_base_url,
            model,
            system,
            user,
            temperature=temperature,
            timeout_sec=float(settings.ollama_chat_timeout_sec),
        )
        tracer.council_core("llm.completion", extra={"label": label, "model": model, "provider": "ollama"})
        return data, LLMUsage(0, 0)

    if not settings.gemini_api_key:
        raise MirrorServiceError("GEMINI_API_KEY is not set for Skill-Loom Gemini calls.")

    data, usage = await _gemini_generate_json_sync(system, user, model)
    tracer.council_core(
        "llm.completion",
        extra={
            "label": label,
            "model": model,
            "provider": "gemini",
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
        },
    )
    return data, usage


async def _chat_text_with_usage(
    system: str,
    user: str,
    tracer: LocalTracer,
    *,
    label: str,
    model: str,
    temperature: float = 0.25,
) -> tuple[str, LLMUsage]:
    if settings.llm_provider.strip().lower() == "ollama":
        text = await asyncio.to_thread(
            chat_text_sync,
            settings.ollama_base_url,
            model,
            system,
            user,
            temperature=temperature,
            timeout_sec=float(settings.ollama_chat_timeout_sec),
        )
        tracer.council_core("llm.completion", extra={"label": label, "model": model, "provider": "ollama"})
        return text, LLMUsage(0, 0)

    if not settings.gemini_api_key:
        raise MirrorServiceError("GEMINI_API_KEY is not set for Skill-Loom Gemini calls.")

    # Current gemini wrapper uses fixed temperature; keep it simple.
    text, usage = await _gemini_generate_text_sync(system, user, model)
    tracer.council_core(
        "llm.completion",
        extra={
            "label": label,
            "model": model,
            "provider": "gemini",
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
        },
    )
    return text, usage


async def _optimize_skill(
    *,
    session: AsyncSession,
    tracer: LocalTracer,
    skill_name: SkillName,
    user_prompt: str,
    run_context: dict[str, Any],
    previous: AgentDNA,
    metrics: SkillRunMetrics,
) -> tuple[bool, bool, int, int, str]:
    """
    Refactor the mutable skill ideology/system instructions when the utility score is weak.
    Returns: updated, drift_rejected, previous_version, new_version, reason.
    """
    previous_version = int(previous.version or 0)
    seed_persona = (previous.persona_trait or "").strip()
    current_system_prompt = (previous.ideology or "").strip()

    opt_logger = _skill_logger()
    opt_logger.info(
        f"[optimize_skill] skill={skill_name} weak={metrics.weak} "
        f"U={metrics.utility_score:.6f} success={metrics.success_score:.3f} "
        f"latency_s={metrics.latency_seconds:.2f} tokens={metrics.cost_proxy_tokens}"
    )

    sys = (
        "You are Skill Optimizer in The Skill-Loom. "
        "Rewrite the mutable instruction set for ONE specific skill. "
        "You MUST keep the role consistent with persona/trait and make the skill more rigorous. "
        "Output ONLY the updated mutable system_prompt text (no JSON, no markdown fences)."
    )
    usr = json.dumps(
        {
            "skill_name": skill_name,
            "role_trait": seed_persona,
            "current_system_prompt": current_system_prompt,
            "user_prompt": user_prompt,
            "run_context": run_context,
            "optimization_goal": "Improve validity + constraint adherence + less generic outputs.",
            "max_revision_length_chars": 3000,
            "important": {
                "utility_score_below_threshold": True,
                "do_not_change_skill_role": True,
                "keep_json_output_strict": True,
            },
        },
        ensure_ascii=False,
        default=str,
    )

    model = settings.mirror_model
    evo_text, _usage = await _chat_text_with_usage(
        sys,
        usr,
        tracer,
        label=f"skill.optimize.{skill_name}",
        model=model,
        temperature=0.25,
    )
    proposed = (evo_text or "").strip()
    if not proposed:
        return False, False, previous_version, previous_version, "empty optimizer output"

    # Drift guard: reject prompt refactors that move too far in embedding space.
    try:
        v1 = await asyncio.to_thread(embed_text_sync, seed_persona)
        v2 = await asyncio.to_thread(embed_text_sync, proposed)
        sim = cosine_similarity(v1, v2)
    except Exception as e:
        return False, False, previous_version, previous_version, f"drift_sim_failed: {e}"

    if sim < settings.scope_drift_threshold:
        tracer.evolution_error(
            "Skill-Loom drift rejected",
            {
                "skill_name": skill_name,
                "cosine_similarity": round(sim, 4),
                "threshold": settings.scope_drift_threshold,
            },
        )
        return False, True, previous_version, previous_version, f"drift_sim={sim:.4f} below threshold"

    sep = f"\n\n--- Skill-Loom Optimize v{previous_version + 1} — {datetime.now(UTC).date().isoformat()} ---\n\n"
    previous.ideology = (current_system_prompt.rstrip() + sep + proposed.strip()).strip()
    previous.version = previous_version + 1
    previous.xp = int(previous.xp or 0) + 10
    await session.commit()
    await session.refresh(previous)
    return True, False, previous_version, int(previous.version), "updated"


def _compile_blueprint_markdown(
    *,
    project_name: str,
    user_prompt: str,
    forbidden_features: list[str],
    fox_negation: dict[str, Any],
    apex: dict[str, Any],
    anchor: dict[str, Any],
    user_zero: dict[str, Any],
    protocol_scout: dict[str, Any],
) -> str:
    north_star = str(protocol_scout.get("north_star") or apex.get("core_concept") or "").strip()

    stack_rows: list[str] = []
    stack = protocol_scout.get("stack") or {}
    # Back-compat with our required fields layout.
    languages = protocol_scout.get("languages") or stack.get("languages") or []
    databases = protocol_scout.get("databases") or stack.get("databases") or []
    apis = protocol_scout.get("apis") or stack.get("apis") or []
    libraries = protocol_scout.get("libraries") or stack.get("libraries") or []

    rationale = str(protocol_scout.get("stack_rationale") or stack.get("stack_rationale") or "").strip()
    perf_notes = protocol_scout.get("performance_notes") or []

    def _mk_choices(layer: str, choices: list[Any]) -> None:
        if not isinstance(choices, list):
            return
        for c in choices[:6]:
            choice = str(c)
            if not choice.strip():
                continue
            why = f"{rationale} (plus: {choice} supports performance)" if rationale else f"Choice: {choice}"
            stack_rows.append(f"| {layer} | {choice} | {why} |")

    stack_rows.append("| Layer | Choice | Why it's antigravity |")
    stack_rows.append("|---|---|---|")
    _mk_choices("Language", languages)
    _mk_choices("Database", databases)
    _mk_choices("API", apis)
    _mk_choices("Library", libraries)

    roadmap = protocol_scout.get("roadmap") or {}
    mvp = roadmap.get("MVP") or roadmap.get("mvp") or []
    scale = roadmap.get("Scale") or roadmap.get("scale") or []
    future = roadmap.get("Future") or roadmap.get("future") or []

    risks = protocol_scout.get("risk_ledger") or []

    # Risk ledger: accept either list-mappings or dict-of-mappings.
    risk_lines: list[str] = []
    if isinstance(risks, list):
        for r in risks[:15]:
            if not isinstance(r, dict):
                continue
            comp = r.get("user_complaint") or r.get("complaint") or ""
            mit = r.get("mitigation") or r.get("fix") or ""
            if comp or mit:
                risk_lines.append(f"- **{comp}**: {mit}".strip(": "))
    elif isinstance(risks, dict):
        for k, v in risks.items():
            risk_lines.append(f"- **{k}**: {v}")
    if not risk_lines:
        # Deterministic fallback from User Zero.
        risk_lines = [
            f"- **{c}**: Mitigation via onboarding, defaults, and clear failure messages."
            for c in (user_zero.get("three_reasons_humans_would_hate_or_fail") or [])[:3]
        ]

    fixes = user_zero.get("fixes") or []

    phase1_lines = (
        [f"- {str(x)}" for x in mvp[:10]] if isinstance(mvp, list) and len(mvp) > 0 else ["- Implement core concept + minimal, deterministic onboarding."]
    )
    phase2_lines = (
        [f"- {str(x)}" for x in scale[:10]] if isinstance(scale, list) and len(scale) > 0 else ["- Add observability, caching, and resilience hardening."]
    )
    phase3_lines = (
        [f"- {str(x)}" for x in future[:10]] if isinstance(future, list) and len(future) > 0 else ["- Expand features after KPI-driven validation; avoid scope creep."]
    )

    fixes_lines = (
        [f"- {str(x)}" for x in fixes[:12]] if isinstance(fixes, list) and len(fixes) > 0 else ["- Reduce setup complexity and time-to-first-success."]
    )
    fox_lines = (
        [f"- {str(x)}" for x in forbidden_features[:20]] if forbidden_features else ["- Keep product distinct; do not copy mainstream feature patterns."]
    )

    sections: list[str] = []
    sections.append(f"# Skill-Loom Blueprint ({project_name})")
    sections.append("")
    sections.append("## The North Star")
    sections.append(north_star or "Turning the user's mission into an antigravity experience.")
    sections.append("")
    sections.append("## The Antigravity Stack")
    sections.append("")
    sections.append("```text")
    sections.append("NOTE: Stack row rationale is condensed; expand it in implementation docs.")
    sections.append("")
    sections.append("\n".join(stack_rows))
    sections.append("```")
    sections.append("")
    sections.append(
        f"**Why this stack**: {rationale}"
        if rationale
        else "**Why this stack**: Designed for speed, low operational overhead, and reliable iteration."
    )
    sections.append("")
    sections.append(
        f"**Performance notes**: {', '.join(map(str, perf_notes[:6]))}"
        if perf_notes
        else "**Performance notes**: Profile first; keep hot paths simple."
    )
    sections.append("")
    sections.append("## The 3-Phase Roadmap")
    sections.append("### Phase 1 — MVP")
    sections.extend(phase1_lines)
    sections.append("")
    sections.append("### Phase 2 — Scale")
    sections.extend(phase2_lines)
    sections.append("")
    sections.append("### Phase 3 — Future")
    sections.extend(phase3_lines)
    sections.append("")
    sections.append("## The Risk Ledger")
    sections.append("User-zero complaints mapped to mitigations:")
    sections.extend(risk_lines[:15])
    sections.append("")
    sections.append("## User Friction Fixes (from User Zero)")
    sections.extend(fixes_lines)
    sections.append("")
    sections.append("## Fox Negation Constraints (what we avoid)")
    sections.extend(fox_lines)
    sections.append("")
    sections.append("## Source Mission")
    sections.append(user_prompt)
    return "\n".join(str(s) for s in sections)


async def _fox_negation_skill(
    *,
    session: AsyncSession,
    tracer: LocalTracer,
    user_prompt: str,
    context_object: dict[str, Any] | None,
    log: Any,
) -> tuple[dict[str, Any], LLMUsage, float]:
    skill_name: SkillName = "fox_negation"
    agent_id = SKILL_AGENT_ID[skill_name]
    start = time.perf_counter()

    dna = await _load_dna(session, agent_id)
    persona_trait = (dna.persona_trait or "").strip()
    ideology_snapshot = (dna.ideology or "").strip()

    q = f"{user_prompt} existing commercial products platforms solutions competitors market leaders"
    bundle_items: list[dict[str, Any]] = []
    try:
        raw = await tavily_search(q, max_results=6)
        bundle_items = list(raw)[:5]
    except Exception as e:
        tracer.event("skill_loom.search.error", {"skill": skill_name, "error": str(e)}, level="ERROR")

    evidence = "\n\n".join(
        f"### {str(i.get('title') or 'Untitled')}\nURL: {str(i.get('url') or '')}\n{str(i.get('content') or i.get('snippet') or '')[:2000]}"
        for i in bundle_items
    ) or "(no evidence)"

    sys = (
        f"You are Fox_Negation in The Skill-Loom. Role: {persona_trait}\n\n"
        f"Mutable system instructions:\n{ideology_snapshot}\n\n"
        "Mission: extract the most common, overused, or market-overlapping product features from competitor evidence. "
        "We will avoid these to maximize originality. "
        "Return JSON only with keys: forbidden_features (list of 10-20 distinct strings), negation_rationale (optional list of strings). "
        "Be concrete (verbs/noun phrases)."
    )
    usr = json.dumps(
        {
            "user_prompt": user_prompt,
            "context_object": context_object or {},
            "competitor_evidence": evidence[:20_000],
        },
        ensure_ascii=False,
    )

    data, usage = await _chat_json_with_usage(
        sys,
        usr,
        tracer,
        label=f"skill_loom.{skill_name}",
        model=settings.tier1_model,
        temperature=0.32,
    )

    latency = time.perf_counter() - start
    log(f"[Skill-Loom] {skill_name} output: {json.dumps(data, ensure_ascii=False)[:1500]}")
    return data, usage, latency


async def _apex_ideation_skill(
    *,
    session: AsyncSession,
    tracer: LocalTracer,
    user_prompt: str,
    forbidden_features: list[str],
    fox_output: dict[str, Any],
    context_object: dict[str, Any] | None,
    log: Any,
) -> tuple[dict[str, Any], LLMUsage, float]:
    skill_name: SkillName = "apex_ideation"
    agent_id = SKILL_AGENT_ID[skill_name]
    start = time.perf_counter()

    dna = await _load_dna(session, agent_id)
    persona_trait = (dna.persona_trait or "").strip()
    ideology_snapshot = (dna.ideology or "").strip()

    sys = (
        f"You are Apex_Ideation in The Skill-Loom. Role: {persona_trait}\n\n"
        f"Mutable system instructions:\n{ideology_snapshot}\n\n"
        "Mission: propose ONE crisp, shippable core concept that explicitly avoids forbidden_features. "
        "You MUST NOT repeat or mirror forbidden feature wording. "
        "Return JSON only with keys: core_concept (string), differentiator (string), architecture_intent (string), "
        "key_components (list[str] with 4-8 items)."
    )
    usr = json.dumps(
        {
            "user_prompt": user_prompt,
            "context_object": context_object or {},
            "forbidden_features": forbidden_features[:30],
            "fox_negation_notes": fox_output,
        },
        ensure_ascii=False,
    )

    data, usage = await _chat_json_with_usage(
        sys,
        usr,
        tracer,
        label=f"skill_loom.{skill_name}",
        model=settings.tier1_model,
        temperature=0.33,
    )
    latency = time.perf_counter() - start
    log(f"[Skill-Loom] {skill_name} output: {json.dumps(data, ensure_ascii=False)[:1500]}")
    return data, usage, latency


async def _anchor_stress_test_skill(
    *,
    session: AsyncSession,
    tracer: LocalTracer,
    user_prompt: str,
    forbidden_features: list[str],
    apex_output: dict[str, Any],
    context_object: dict[str, Any] | None,
    log: Any,
) -> tuple[dict[str, Any], LLMUsage, float]:
    skill_name: SkillName = "anchor_stress_test"
    agent_id = SKILL_AGENT_ID[skill_name]
    start = time.perf_counter()

    dna = await _load_dna(session, agent_id)
    persona_trait = (dna.persona_trait or "").strip()
    ideology_snapshot = (dna.ideology or "").strip()

    sys = (
        f"You are Anchor_Stress_Test in The Skill-Loom. Role: {persona_trait}\n\n"
        f"Mutable system instructions:\n{ideology_snapshot}\n\n"
        "Mission: stress-test the proposed core concept for fatal logical flaws, hidden assumptions, and feasibility gaps. "
        "Also ensure the revised concept stays away from forbidden_features. "
        "Return JSON only with keys: fatal_flaw (string), assumptions (list[str]), repair_plan (list[str]), "
        "revised_core_concept (string). "
        "Keep output specific and testable."
    )
    usr = json.dumps(
        {
            "user_prompt": user_prompt,
            "context_object": context_object or {},
            "forbidden_features": forbidden_features[:30],
            "proposed_core_concept": apex_output,
        },
        ensure_ascii=False,
    )

    data, usage = await _chat_json_with_usage(
        sys,
        usr,
        tracer,
        label=f"skill_loom.{skill_name}",
        model=settings.tier1_model,
        temperature=0.28,
    )
    latency = time.perf_counter() - start
    log(f"[Skill-Loom] {skill_name} output: {json.dumps(data, ensure_ascii=False)[:1500]}")
    return data, usage, latency


async def _user_zero_audit_skill(
    *,
    session: AsyncSession,
    tracer: LocalTracer,
    user_prompt: str,
    anchor_output: dict[str, Any],
    context_object: dict[str, Any] | None,
    log: Any,
) -> tuple[dict[str, Any], LLMUsage, float]:
    skill_name: SkillName = "user_zero_audit"
    agent_id = SKILL_AGENT_ID[skill_name]
    start = time.perf_counter()

    dna = await _load_dna(session, agent_id)
    persona_trait = (dna.persona_trait or "").strip()
    ideology_snapshot = (dna.ideology or "").strip()

    sys = (
        f"You are User_Zero_Audit in The Skill-Loom. Role: {persona_trait}\n\n"
        f"Mutable system instructions:\n{ideology_snapshot}\n\n"
        "Mission: act as a frustrated non-technical customer for this concept. "
        "Identify 3 distinct adoption killers or points where humans would fail. "
        "Return JSON only with keys: three_reasons_humans_would_hate_or_fail (list[str] length 3), "
        "confusion_points (list[str]), support_nightmares (list[str]), fixes (list[str] with concrete UX fixes)."
    )
    usr = json.dumps(
        {
            "user_prompt": user_prompt,
            "context_object": context_object or {},
            "revised_core_concept": anchor_output,
        },
        ensure_ascii=False,
    )

    data, usage = await _chat_json_with_usage(
        sys,
        usr,
        tracer,
        label=f"skill_loom.{skill_name}",
        model=settings.tier2_model,
        temperature=0.3,
    )
    latency = time.perf_counter() - start
    log(f"[Skill-Loom] {skill_name} output: {json.dumps(data, ensure_ascii=False)[:1500]}")
    return data, usage, latency


async def _protocol_scout_skill(
    *,
    session: AsyncSession,
    tracer: LocalTracer,
    user_prompt: str,
    anchor_output: dict[str, Any],
    user_zero_output: dict[str, Any],
    context_object: dict[str, Any] | None,
    log: Any,
) -> tuple[dict[str, Any], LLMUsage, float]:
    skill_name: SkillName = "protocol_scout"
    agent_id = SKILL_AGENT_ID[skill_name]
    start = time.perf_counter()

    dna = await _load_dna(session, agent_id)
    persona_trait = (dna.persona_trait or "").strip()
    ideology_snapshot = (dna.ideology or "").strip()

    concept = str(anchor_output.get("revised_core_concept") or anchor_output.get("revised_core") or "").strip()
    q = f"{concept} obscure high performance libraries specialized APIs antigravity stack alternatives to mainstream boring defaults"
    if context_object and isinstance(context_object, dict):
        title = context_object.get("title")
        if title:
            q = f"{q} context_title={title}"

    # Research: Exa preferred, but fall back to Tavily.
    exa_rows: list[dict[str, Any]] = []
    tav_rows: list[dict[str, Any]] = []
    try:
        exa_rows = await exa_search(q, num_results=8)
    except Exception as e:
        tracer.event("skill_loom.exa.error", {"error": str(e)}, level="ERROR")
    try:
        tav_rows = await tavily_search(q, max_results=8)
    except Exception:
        tav_rows = []

    def _bundle(rows: list[dict[str, Any]]) -> str:
        chunks = []
        for r in rows[:5]:
            title = str(r.get("title") or "Untitled")
            url = str(r.get("url") or "")
            text = str(r.get("text") or r.get("content") or r.get("snippet") or "")[:2000]
            chunks.append(f"### {title}\nURL: {url}\n{text}")
        return "\n\n".join(chunks)

    evidence = _bundle(exa_rows) if exa_rows else _bundle(tav_rows)
    evidence = evidence or "(no evidence)"

    sys = (
        f"You are Protocol_Scout in The Skill-Loom. Role: {persona_trait}\n\n"
        f"Mutable system instructions:\n{ideology_snapshot}\n\n"
        "Mission: from research evidence, propose an antigravity tech stack and a concrete blueprint outline. "
        "Return JSON only with keys: "
        "north_star (string), languages (list[str]), databases (list[str]), apis (list[str]), libraries (list[str]), "
        "stack_rationale (string), performance_notes (list[str]), citations (list of objects {url,title,note}), "
        "roadmap (object with keys MVP/Scale/Future each list[str]), "
        "risk_ledger (list of objects {user_complaint, mitigation})."
    )
    usr = json.dumps(
        {
            "user_prompt": user_prompt,
            "context_object": context_object or {},
            "revised_core_concept": anchor_output,
            "user_zero": user_zero_output,
            "research_evidence": evidence[:20_000],
        },
        ensure_ascii=False,
    )

    data, usage = await _chat_json_with_usage(
        sys,
        usr,
        tracer,
        label=f"skill_loom.{skill_name}",
        model=settings.tier2_model,
        temperature=0.25,
    )
    latency = time.perf_counter() - start
    log(f"[Skill-Loom] {skill_name} output: {json.dumps(data, ensure_ascii=False)[:1500]}")
    return data, usage, latency


def _score_skill_output(skill_name: SkillName, output: dict[str, Any], *, extra: dict[str, Any] | None = None) -> float:
    required = SKILL_REQUIRED_FIELDS[skill_name]
    field_score = _required_fields_present(output, required)
    extra = extra or {}

    penalty = 0.0
    if skill_name == "apex_ideation":
        forbidden = extra.get("forbidden_features") or []
        concept = str(output.get("core_concept") or "") + " " + str(output.get("architecture_intent") or "")
        hits = 0
        for f in forbidden:
            if not f:
                continue
            if str(f).lower() in concept.lower():
                hits += 1
        penalty = min(0.35, hits * 0.08)
    if skill_name == "anchor_stress_test":
        fatal_flaw = str(output.get("fatal_flaw") or "").strip()
        if fatal_flaw:
            penalty = 0.0
        else:
            penalty = 0.25

    if skill_name == "user_zero_audit":
        reasons = output.get("three_reasons_humans_would_hate_or_fail") or []
        if isinstance(reasons, list) and len(reasons) >= 3:
            penalty = 0.0
        else:
            penalty = 0.25

    if skill_name == "protocol_scout":
        citations = output.get("citations") or []
        if isinstance(citations, list) and len(citations) >= 1:
            penalty = 0.0
        else:
            penalty = 0.25

    return max(0.0, min(1.0, field_score - penalty))


def _compute_utility(success_score: float, cost_proxy_tokens: int, latency_seconds: float) -> float:
    # Cost proxy is normalized to "token-thousands"; we are optimizing for latency/cost+quality.
    token_cost = (int(cost_proxy_tokens or 0) / 1000.0) if cost_proxy_tokens else 0.0
    denom = token_cost + float(latency_seconds or 0.0) + 1e-6
    return float(success_score) / denom


def _weak_decision(utility_score: float, threshold: float) -> bool:
    return utility_score < threshold


def _write_root_blueprint(md: str, *, project_root: Path) -> Path:
    project_root.mkdir(parents=True, exist_ok=True)
    path = project_root / "PROJECT_BLUEPRINT.md"
    path.write_text(md, encoding="utf-8")
    return path


def _archive_blueprint(version: int, project_name: str, md: str, snapshot: dict[str, Any], *, build_history_dir: Path) -> Path:
    safe = _safe_project_name(project_name)
    root = build_history_dir / f"v{version}_{safe}"
    root.mkdir(parents=True, exist_ok=True)
    bp = root / "PROJECT_BLUEPRINT.md"
    bp.write_text(md, encoding="utf-8")
    (root / "skill_loom_snapshot.json").write_text(
        json.dumps(snapshot, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    return root


async def run_skill_loom(
    session_id: str,
    user_prompt: str,
    project_name: str,
    blueprint_version: int,
    tracer: LocalTracer,
    *,
    context_object: dict[str, Any] | None = None,
    mode: str = "full",
    run_skill_optimization: bool = True,
    run_scope_mirror: bool = False,
) -> dict[str, Any]:
    """
    Skill-Loom orchestrator:
      1) Fox_Negation
      2) Apex_Ideation
      3) Anchor_Stress_Test
      4) User_Zero_Audit
      5) Protocol_Scout
    Then: compute utility per skill and optionally refactor weak skills in SQLite.
    """
    mode = (mode or "full").strip().lower()
    if mode not in ("full", "preview"):
        mode = "full"
    safe_sid = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:120]
    log_path = settings.logs_dir / f"skill_loom_{safe_sid}.log"
    settings.logs_dir.mkdir(parents=True, exist_ok=True)

    def log(line: str) -> None:
        tracer.append_tier1_transcript(session_id, line)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    log("=== SKILL-LOOM START ===")
    log(f"user_prompt: {user_prompt[:5000]}")
    log(f"project_name: {project_name} blueprint_version={blueprint_version}")

    # Preview mode: avoid external calls + long LLM generations.
    if mode == "preview":
        # Ensure directories exist and still write a usable blueprint artifact.
        preview_md = _compile_blueprint_markdown(
            project_name=project_name,
            user_prompt=user_prompt,
            forbidden_features=["(preview-mode) avoid external research-driven negations"],
            fox_negation={},
            apex={
                "core_concept": "Skill-Loom Preview Concept",
                "architecture_intent": "placeholder",
            },
            anchor={"revised_core_concept": "Skill-Loom preview core concept", "fatal_flaw": "none"},
            user_zero={"three_reasons_humans_would_hate_or_fail": [], "fixes": ["(preview) no UX fixes generated"], "confusion_points": [], "support_nightmares": []},
            protocol_scout={
                "north_star": "Preview the pipeline quickly; run full mode to generate the real blueprint.",
                "languages": ["Python"],
                "databases": ["SQLite"],
                "apis": ["REST"],
                "libraries": ["FastAPI"],
                "stack_rationale": "Preview-mode placeholder stack; replace in full run.",
                "performance_notes": ["(preview) placeholder"],
                "citations": [],
                "roadmap": {"MVP": ["Generate docs + endpoints"], "Scale": ["Add caching + observability"], "Future": ["Iterate features"]},
                "risk_ledger": [
                    {"user_complaint": "Setup complexity", "mitigation": "Keep onboarding simple; provide defaults."}
                ],
            },
        )

        # Archive to match the normal output contract.
        # We still store a snapshot for later replay/debugging.
        snapshot = {
            "session_id": session_id,
            "user_prompt": user_prompt,
            "project_name": project_name,
            "mode": mode,
        }
        root_path = _write_root_blueprint(preview_md, project_root=settings.project_root)
        arch_dir = _archive_blueprint(
            blueprint_version,
            project_name,
            preview_md,
            snapshot,
            build_history_dir=settings.build_history_dir,
        )
        return {
            "session_id": session_id,
            "project_blueprint_path": str(root_path.resolve()),
            "archive_dir": str(arch_dir.resolve()),
            "blueprint_markdown": preview_md,
            "optimization": [],
            "scope_result": None,
        }

    # One DB session for the full run; we update the weak skills at the end.
    async with AsyncSessionLocal() as session:
        # Step A: Fox_Negation
        fox_output, fox_usage, fox_latency = await _fox_negation_skill(
            session=session,
            tracer=tracer,
            user_prompt=user_prompt,
            context_object=context_object,
            log=log,
        )
        forbidden_features = fox_output.get("forbidden_features") or []
        forbidden_features = [str(x).strip() for x in forbidden_features if str(x).strip()]
        if len(forbidden_features) > 30:
            forbidden_features = forbidden_features[:30]

        # Step B: Apex_Ideation
        apex_output, apex_usage, apex_latency = await _apex_ideation_skill(
            session=session,
            tracer=tracer,
            user_prompt=user_prompt,
            forbidden_features=forbidden_features,
            fox_output=fox_output,
            context_object=context_object,
            log=log,
        )

        # Step C: Anchor_Stress_Test
        anchor_output, anchor_usage, anchor_latency = await _anchor_stress_test_skill(
            session=session,
            tracer=tracer,
            user_prompt=user_prompt,
            forbidden_features=forbidden_features,
            apex_output=apex_output,
            context_object=context_object,
            log=log,
        )

        # Step D: User Zero Audit
        user_zero_output, user_zero_usage, user_zero_latency = await _user_zero_audit_skill(
            session=session,
            tracer=tracer,
            user_prompt=user_prompt,
            anchor_output=anchor_output,
            context_object=context_object,
            log=log,
        )

        # Step E: Protocol Scout
        protocol_scout_output, protocol_usage, protocol_latency = await _protocol_scout_skill(
            session=session,
            tracer=tracer,
            user_prompt=user_prompt,
            anchor_output=anchor_output,
            user_zero_output=user_zero_output,
            context_object=context_object,
            log=log,
        )

        # Blueprint synthesis
        blueprint_md = _compile_blueprint_markdown(
            project_name=project_name,
            user_prompt=user_prompt,
            forbidden_features=forbidden_features,
            fox_negation=fox_output,
            apex=apex_output,
            anchor=anchor_output,
            user_zero=user_zero_output,
            protocol_scout=protocol_scout_output,
        )

        root_path = _write_root_blueprint(blueprint_md, project_root=settings.project_root)
        snapshot = {
            "session_id": session_id,
            "user_prompt": user_prompt,
            "project_name": project_name,
            "forbidden_features": forbidden_features,
            "fox_negation": fox_output,
            "apex_ideation": apex_output,
            "anchor_stress_test": anchor_output,
            "user_zero_audit": user_zero_output,
            "protocol_scout": protocol_scout_output,
        }
        arch_dir = _archive_blueprint(
            blueprint_version,
            project_name,
            blueprint_md,
            snapshot,
            build_history_dir=settings.build_history_dir,
        )

        # Utility computation per skill.
        # Success score measures output completeness + some constraint adherence (naive substring check).
        fox_success = _score_skill_output("fox_negation", fox_output)
        apex_success = _score_skill_output(
            "apex_ideation",
            apex_output,
            extra={"forbidden_features": forbidden_features},
        )
        anchor_success = _score_skill_output("anchor_stress_test", anchor_output)
        user_zero_success = _score_skill_output("user_zero_audit", user_zero_output)
        protocol_success = _score_skill_output("protocol_scout", protocol_scout_output)

        fox_cost = fox_usage.total_tokens
        apex_cost = apex_usage.total_tokens
        anchor_cost = anchor_usage.total_tokens
        user_zero_cost = user_zero_usage.total_tokens
        protocol_cost = protocol_usage.total_tokens

        fox_utility = _compute_utility(fox_success, fox_cost, fox_latency)
        apex_utility = _compute_utility(apex_success, apex_cost, apex_latency)
        anchor_utility = _compute_utility(anchor_success, anchor_cost, anchor_latency)
        user_zero_utility = _compute_utility(user_zero_success, user_zero_cost, user_zero_latency)
        protocol_utility = _compute_utility(protocol_success, protocol_cost, protocol_latency)

        threshold = float(settings.skill_loom_utility_threshold)
        metrics_by_skill: dict[SkillName, SkillRunMetrics] = {}
        metrics_by_skill["fox_negation"] = SkillRunMetrics(
            skill_name="fox_negation",
            success_score=fox_success,
            latency_seconds=fox_latency,
            cost_proxy_tokens=fox_cost,
            utility_score=fox_utility,
            weak=_weak_decision(fox_utility, threshold),
        )
        metrics_by_skill["apex_ideation"] = SkillRunMetrics(
            skill_name="apex_ideation",
            success_score=apex_success,
            latency_seconds=apex_latency,
            cost_proxy_tokens=apex_cost,
            utility_score=apex_utility,
            weak=_weak_decision(apex_utility, threshold),
        )
        metrics_by_skill["anchor_stress_test"] = SkillRunMetrics(
            skill_name="anchor_stress_test",
            success_score=anchor_success,
            latency_seconds=anchor_latency,
            cost_proxy_tokens=anchor_cost,
            utility_score=anchor_utility,
            weak=_weak_decision(anchor_utility, threshold),
        )
        metrics_by_skill["user_zero_audit"] = SkillRunMetrics(
            skill_name="user_zero_audit",
            success_score=user_zero_success,
            latency_seconds=user_zero_latency,
            cost_proxy_tokens=user_zero_cost,
            utility_score=user_zero_utility,
            weak=_weak_decision(user_zero_utility, threshold),
        )
        metrics_by_skill["protocol_scout"] = SkillRunMetrics(
            skill_name="protocol_scout",
            success_score=protocol_success,
            latency_seconds=protocol_latency,
            cost_proxy_tokens=protocol_cost,
            utility_score=protocol_utility,
            weak=_weak_decision(protocol_utility, threshold),
        )

        # Log utility scores.
        perf_logger = _skill_logger()
        for m in metrics_by_skill.values():
            perf_logger.info(
                f"[utility] skill={m.skill_name} success={m.success_score:.3f} "
                f"tokens={m.cost_proxy_tokens} latency_s={m.latency_seconds:.2f} "
                f"U={m.utility_score:.6f} weak={m.weak}"
            )

        optimization_reports: list[dict[str, Any]] = []
        if run_skill_optimization:
            for skill_name, metrics in metrics_by_skill.items():
                if not metrics.weak:
                    optimization_reports.append(
                        {
                            "skill_name": skill_name,
                            "utility_score": metrics.utility_score,
                            "success_score": metrics.success_score,
                            "latency_seconds": metrics.latency_seconds,
                            "cost_proxy_tokens": metrics.cost_proxy_tokens,
                            "weak": metrics.weak,
                            "updated": False,
                            "drift_rejected": False,
                            "previous_version": None,
                            "new_version": None,
                            "reason": "not weak (above threshold)",
                        }
                    )
                    continue

                agent_id = SKILL_AGENT_ID[skill_name]
                dna_row = await _load_dna(session, agent_id)

                # Provide focused context for the optimizer.
                run_context = {
                    "user_prompt": user_prompt,
                    "forbidden_features": forbidden_features,
                    "outputs": {
                        "fox_negation": fox_output,
                        "apex_ideation": apex_output,
                        "anchor_stress_test": anchor_output,
                        "user_zero_audit": user_zero_output,
                        "protocol_scout": protocol_scout_output,
                    },
                    "computed_failure_hints": {
                        "skill_name": skill_name,
                        "success_score": metrics.success_score,
                        "utility_score": metrics.utility_score,
                        "naive_constraint_hits": (
                            None
                            if skill_name != "apex_ideation"
                            else [
                                f
                                for f in forbidden_features
                                if f and f.lower() in (str(apex_output.get("core_concept", "")) + str(apex_output.get("architecture_intent", ""))).lower()
                            ]
                        ),
                    },
                }

                updated, drift_rejected, prev_v, new_v, reason = await _optimize_skill(
                    session=session,
                    tracer=tracer,
                    skill_name=skill_name,
                    user_prompt=user_prompt,
                    run_context=run_context,
                    previous=dna_row,
                    metrics=metrics,
                )

                optimization_reports.append(
                    {
                        "skill_name": skill_name,
                        "utility_score": metrics.utility_score,
                        "success_score": metrics.success_score,
                        "latency_seconds": metrics.latency_seconds,
                        "cost_proxy_tokens": metrics.cost_proxy_tokens,
                        "weak": metrics.weak,
                        "updated": updated,
                        "drift_rejected": drift_rejected,
                        "previous_version": prev_v,
                        "new_version": new_v,
                        "reason": reason,
                    }
                )

        # Optional: run existing SCOPE mirror evolution (kept separate from Skill-Loom optimization).
        scope_result: dict[str, Any] | None = None
        if run_scope_mirror:
            try:
                from app.services.mirror_service import run_scope_mirror

                scope_result = await run_scope_mirror(session_id, blueprint_md, tracer)
                scope_result = scope_result.model_dump()
            except Exception as e:
                scope_result = {"error": str(e)}

        log("=== SKILL-LOOM COMPLETE ===")
        return {
            "session_id": session_id,
            "project_blueprint_path": str(root_path.resolve()),
            "archive_dir": str(arch_dir.resolve()),
            "blueprint_markdown": blueprint_md,
            "optimization": optimization_reports,
            "scope_result": scope_result,
        }

