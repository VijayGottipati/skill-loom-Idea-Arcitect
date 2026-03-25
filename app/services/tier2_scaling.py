"""
Phase 4 — Tier 2 Scaling: Builders (Scout, Guardrail, Visionary, User Zero), Director pause, CEO blueprint.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import settings
from app.services.exa_search import exa_search
from app.services.local_tracer import LocalTracer
from app.services.memory_bank import get_reasoning_bank
from app.services.mirror_service import MirrorServiceError, run_scope_mirror
from app.services.ollama_chat import chat_json_sync, chat_text_sync
from app.services.tavily_research import tavily_search

PAUSE_TTL_SEC = 3600 * 24


def _safe_console_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("ascii", errors="replace").decode("ascii"))


def _clip_text(value: Any, limit: int = 600) -> str:
    s = str(value or "")
    return s[:limit]


def _compact_search_bundle(
    tavily_rows: list[dict[str, Any]], exa_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """Keep only high-signal fields to reduce model latency and JSON failures."""
    tav = [
        {
            "title": _clip_text(r.get("title"), 120),
            "url": _clip_text(r.get("url"), 240),
            "content": _clip_text(r.get("content"), 400),
        }
        for r in (tavily_rows or [])[:5]
    ]
    exa = [
        {
            "title": _clip_text(r.get("title"), 120),
            "url": _clip_text(r.get("url"), 240),
            "text": _clip_text(r.get("text"), 400),
        }
        for r in (exa_rows or [])[:5]
    ]
    return {"tavily": tav, "exa": exa}


def _tier2_fallback_json(label: str) -> dict[str, Any]:
    """Deterministic fallback to keep Tier 2 flow alive on flaky local JSON generations."""
    if label == "tier2.scout":
        return {
            "languages": ["Python"],
            "databases": ["SQLite"],
            "apis": ["REST"],
            "libraries": ["FastAPI"],
            "stack_rationale": "Fallback due to invalid model JSON; use conservative defaults.",
            "performance_notes": ["Prefer simple stack, profile before scaling."],
            "citations": [],
        }
    if label == "tier2.guardrail":
        return {
            "threats": ["Invalid model JSON output risk"],
            "privacy_risks": ["Insufficient data handling policy"],
            "mitigations": ["Use strict schema validation and retries"],
            "blockers": [],
            "severity": "medium",
        }
    if label == "tier2.visionary":
        return {
            "wow_moments": ["Reliable baseline experience"],
            "ux_flow": ["Onboard", "Core value loop", "Review results"],
            "delight_principles": ["Clarity", "Speed", "Trust"],
            "ux_risks": ["Overly generic UX"],
        }
    if label == "tier2.user_zero":
        return {
            "three_reasons_humans_would_hate_or_fail": [
                "Unclear value proposition",
                "Too many moving parts",
                "Slow response times",
            ],
            "confusion_points": ["Setup complexity"],
            "support_nightmares": ["Timeout handling"],
            "voice": "frustrated first-time user",
        }
    return {"note": "fallback"}


@dataclass
class Tier2PauseState:
    session_id: str
    project_name: str
    blueprint_version: int
    gap_card: dict[str, Any]
    user_prompt: str
    scout: dict[str, Any]
    guardrail: dict[str, Any]
    visionary: dict[str, Any]
    user_zero: dict[str, Any]
    current_draft_md: str
    created_at: float


PAUSE_STORE: dict[str, Tier2PauseState] = {}


class Tier2Error(RuntimeError):
    pass


def _extract_field(data: dict[str, Any], key: str) -> Any:
    """Robustly extract a key, checking root and common nested paths (like return_shape)."""
    if not isinstance(data, dict):
        return None
    if key in data:
        return data[key]
    # Handle cases where LLM nests under common keys
    for nest in ["return_shape", "output", "response"]:
        block = data.get(nest)
        if isinstance(block, dict) and key in block:
            return block[key]
    return None


async def _execute_with_retry(
    func: Any,
    *args: Any,
    max_retries: int = 3,
    initial_delay: float = 2.0,
    **kwargs: Any,
) -> Any:
    """Execute an async function with exponential backoff on failure."""
    delay = initial_delay
    last_err = None
    for attempt in range(max_retries):
        try:
            return await func(*args, **kwargs)
        except Exception as e:
            last_err = e
            if "429" in str(e) or "ResourceExhausted" in str(e) or "quota" in str(e).lower():
                # Rate limit hit - back off
                await asyncio.sleep(delay)
                delay *= 2.0
            else:
                # Other error - wait briefly then retry
                await asyncio.sleep(1.0)
    raise last_err


def _cleanup_pause_store() -> None:
    now = time.time()
    dead = [k for k, v in PAUSE_STORE.items() if now - v.created_at > PAUSE_TTL_SEC]
    for k in dead:
        del PAUSE_STORE[k]


def _safe_project_name(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9._-]+", "_", name.strip())
    return (s[:100] or "project").strip("_")


def _gap_dict(gap: Any) -> dict[str, Any]:
    if isinstance(gap, dict):
        return gap
    return gap.model_dump() if hasattr(gap, "model_dump") else {}


def _require_tier2_llm() -> None:
    if settings.llm_provider.strip().lower() == "ollama":
        return
    if not settings.gemini_api_key:
        raise Tier2Error(
            "GEMINI_API_KEY is not set (required when LLM_PROVIDER=gemini). "
            "For Ollama set LLM_PROVIDER=ollama."
        )


def _gemini_json_sync(system: str, user: str) -> dict[str, Any]:
    import google.generativeai as genai

    _require_tier2_llm()
    genai.configure(api_key=settings.gemini_api_key)
    model = genai.GenerativeModel(
        model_name=settings.tier2_model,
        system_instruction=system,
    )
    generation_config = genai.GenerationConfig(
        response_mime_type="application/json",
        temperature=0.28,
    )
    resp = model.generate_content(user, generation_config=generation_config)
    raw = (resp.text or "").strip()
    if not raw:
        raise Tier2Error("Tier 2 model returned empty JSON.")
    return json.loads(raw)


async def _gemini_json(system: str, user: str, tracer: LocalTracer, label: str) -> dict[str, Any]:
    try:
        if settings.llm_provider.strip().lower() == "ollama":
            user_try = user
            data: dict[str, Any] | None = None
            last_error: RuntimeError | None = None
            for attempt in range(2):
                try:
                    data = await asyncio.to_thread(
                        chat_json_sync,
                        settings.ollama_base_url,
                        settings.tier2_model,
                        system,
                        user_try,
                        temperature=0.28,
                        timeout_sec=float(settings.ollama_chat_timeout_sec),
                    )
                    break
                except RuntimeError as e:
                    last_error = e
                    msg = str(e).lower()
                    if attempt == 0 and ("json" in msg or "parse" in msg):
                        tracer.append_tier2_scaling(
                            f"[tier2] ollama_json_retry | label={label} | err={e!s:.240}"
                        )
                        user_try = (
                            user
                            + "\n\n[validator] Previous output was not valid JSON. "
                            "Respond with one compact JSON object only: no markdown, correct string escaping."
                        )
                        continue
                    break
            if data is None:
                tracer.append_tier2_scaling(
                    f"[tier2] ollama_json_fallback | label={label} | err={(last_error or RuntimeError('unknown'))!s:.240}"
                )
                data = _tier2_fallback_json(label)
            tracer.council_core(
                "tier2.llm",
                extra={"label": label, "model": settings.tier2_model, "provider": "ollama"},
            )
            return data
        data = await asyncio.to_thread(_gemini_json_sync, system, user)
        tracer.council_core(
            "tier2.llm",
            extra={"label": label, "model": settings.tier2_model, "provider": "gemini"},
        )
        return data  # Individual builders now call _extract_field on this data
    except Exception as e:
        tracer.council_core("tier2.llm.error", extra={"label": label, "error": str(e)}, level="ERROR")
        raise


async def _gemini_json_retry(
    system: str,
    user: str,
    tracer: LocalTracer,
    label: str,
) -> dict[str, Any]:
    """Wraps _gemini_json with retry logic."""
    return await _execute_with_retry(_gemini_json, system, user, tracer, label=label)


async def _guardrail_visionary_pair(
    gap_card: dict[str, Any],
    scout: dict[str, Any],
    tracer: LocalTracer,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run Guardrail + Visionary in parallel for Gemini; sequential for Ollama to avoid queue timeouts."""
    if settings.llm_provider.strip().lower() == "ollama":
        gr = await _guardrail(gap_card, scout, tracer)
        vi = await _visionary(gap_card, scout, tracer)
        return gr, vi
    gr, vi = await asyncio.gather(
        _guardrail(gap_card, scout, tracer),
        _visionary(gap_card, scout, tracer),
    )
    return gr, vi


async def _protocol_scout(
    gap_card: dict[str, Any],
    user_prompt: str,
    tracer: LocalTracer,
    director_override: str | None = None,
) -> dict[str, Any]:
    concept = str(gap_card.get("Concept_Name") or gap_card.get("concept_name") or "")
    core = str(gap_card.get("Core_Innovation") or "")
    q = (
        f"{concept} {core} obscure high performance libraries specialized APIs "
        "antigravity stack alternatives to mainstream boring defaults"
    )
    if director_override:
        q = f"{q} director override: {director_override}"
    tracer.append_tier2_scaling(f"[session] scout_query | {q}")
    async def _safe_tavily() -> list[dict]:
        try:
            return await tavily_search(q, max_results=8)
        except Exception as e:
            tracer.append_tier2_scaling(f"[scout] tavily_error | {e}")
            return []

    try:
        tav, exa = await asyncio.gather(_safe_tavily(), exa_search(q, num_results=8))
    except Exception as e:
        tracer.append_tier2_scaling(f"[scout] search_error | {e}")
        tav, exa = [], []

    bundle = _compact_search_bundle(tav, exa)
    bundle["director_override"] = _clip_text(director_override or "", 700)
    bank = get_reasoning_bank()
    vibes = bank.get_agent_vibes("tier2_scout")
    similar = bank.retrieve_similar(user_prompt, agent_id="tier2_scout", top_k=2)
    past_logic = "\n".join([f"- {s['entry']['reasoning']}" for s in similar]) if similar else "No direct precursors."

    sys = (
        "You are Protocol Scout (Tier 2). Using research snippets, propose an 'Antigravity' stack: "
        "efficient, somewhat obscure or under-hyped choices when justified. Output JSON ONLY: "
        '{"languages":["..."],"databases":["..."],"apis":["..."],"libraries":["..."],'
        '"stack_rationale":"...","performance_notes":["..."],"citations":[{"url":"","note":""}]}. '
        "Keep each list short (<= 5 items) and each citation note <= 120 chars."
    )
    usr = json.dumps(
        {
            "gap_card": gap_card,
            "user_prompt": user_prompt,
            "research_bundle": bundle,
            "user_vibes": vibes,
            "past_relevant_reasoning": past_logic
        },
        ensure_ascii=False,
        default=str,
    )[:35_000]
    data = await _gemini_json_retry(sys, usr, tracer, "tier2.scout")
    out = {
        "languages": _extract_field(data, "languages") or [],
        "databases": _extract_field(data, "databases") or [],
        "apis": _extract_field(data, "apis") or [],
        "libraries": _extract_field(data, "libraries") or [],
        "stack_rationale": str(_extract_field(data, "stack_rationale") or ""),
        "performance_notes": _extract_field(data, "performance_notes") or [],
        "citations": _extract_field(data, "citations") or [],
    }
    tracer.append_tier2_scaling(f"[scout] output | {json.dumps(out, ensure_ascii=False, default=str)[:8000]}")
    return out


async def _guardrail(
    gap_card: dict[str, Any],
    scout: dict[str, Any],
    tracer: LocalTracer,
) -> dict[str, Any]:
    bank = get_reasoning_bank()
    vibes = bank.get_agent_vibes("tier2_guardrail")
    similar = bank.retrieve_similar(str(gap_card.get("Concept_Name", "")), agent_id="tier2_guardrail", top_k=2)
    past_logic = "\n".join([f"- {s['entry']['reasoning']}" for s in similar]) if similar else "No direct precursors."

    sys = (
        "You are The Guardrail. Perform a red-team security & privacy review for the proposed stack and concept. "
        "Output JSON ONLY: "
        '{"threats":["..."],"privacy_risks":["..."],"mitigations":["..."],"blockers":["..."],'
        '"severity":"low|medium|high"}'
    )
    usr = json.dumps(
        {
            "gap_card": gap_card,
            "scout": scout,
            "user_vibes": vibes,
            "past_relevant_reasoning": past_logic
        },
        ensure_ascii=False, default=str
    )[:35_000]
    data = await _gemini_json_retry(sys, usr, tracer, "tier2.guardrail")
    out = {
        "threats": _extract_field(data, "threats") or [],
        "privacy_risks": _extract_field(data, "privacy_risks") or [],
        "mitigations": _extract_field(data, "mitigations") or [],
        "blockers": _extract_field(data, "blockers") or [],
        "severity": str(_extract_field(data, "severity") or "low"),
    }
    tracer.append_tier2_scaling(f"[guardrail] output | {json.dumps(out, ensure_ascii=False, default=str)[:8000]}")
    return out


async def _visionary(
    gap_card: dict[str, Any],
    scout: dict[str, Any],
    tracer: LocalTracer,
) -> dict[str, Any]:
    bank = get_reasoning_bank()
    vibes = bank.get_agent_vibes("tier2_visionary")
    similar = bank.retrieve_similar(str(gap_card.get("Concept_Name", "")), agent_id="tier2_visionary", top_k=2)
    past_logic = "\n".join([f"- {s['entry']['reasoning']}" for s in similar]) if similar else "No direct precursors."

    sys = (
        "You are The Visionary. Focus on wow-factor and crisp UX flow (high-level). Output JSON ONLY: "
        '{"wow_moments":["..."],"ux_flow":["step1","step2"],"delight_principles":["..."],'
        '"ux_risks":["..."]}'
    )
    usr = json.dumps(
        {
            "gap_card": gap_card,
            "scout": scout,
            "user_vibes": vibes,
            "past_relevant_reasoning": past_logic
        },
        ensure_ascii=False, default=str
    )[:35_000]
    data = await _gemini_json_retry(sys, usr, tracer, "tier2.visionary")
    out = {
        "wow_moments": _extract_field(data, "wow_moments") or [],
        "ux_flow": _extract_field(data, "ux_flow") or [],
        "delight_principles": _extract_field(data, "delight_principles") or [],
        "ux_risks": _extract_field(data, "ux_risks") or [],
    }
    tracer.append_tier2_scaling(f"[visionary] output | {json.dumps(out, ensure_ascii=False, default=str)[:8000]}")
    return out


async def _user_zero(
    gap_card: dict[str, Any],
    scout: dict[str, Any],
    guardrail: dict[str, Any],
    visionary: dict[str, Any],
    tracer: LocalTracer,
) -> dict[str, Any]:
    bank = get_reasoning_bank()
    vibes = bank.get_agent_vibes("tier2_user_zero")
    similar = bank.retrieve_similar(str(gap_card.get("Concept_Name", "")), agent_id="tier2_user_zero", top_k=2)
    past_logic = "\n".join([f"- {s['entry']['reasoning']}" for s in similar]) if similar else "No direct precursors."

    sys = (
        "You are User Zero: a frustrated non-technical customer. Read the specs and output JSON ONLY: "
        '{"three_reasons_humans_would_hate_or_fail":["reason1","reason2","reason3"],'
        '"confusion_points":["..."],"support_nightmares":["..."],"voice":"short persona line"} '
        "The three reasons MUST be distinct and concrete."
    )
    usr = json.dumps(
        {
            "gap_card": gap_card,
            "scout": scout,
            "guardrail": guardrail,
            "visionary": visionary,
            "user_vibes": vibes,
            "past_relevant_reasoning": past_logic
        },
        ensure_ascii=False,
        default=str,
    )[:45_000]
    data = await _gemini_json_retry(sys, usr, tracer, "tier2.user_zero")
    out = {
        "three_reasons_humans_would_hate_or_fail": _extract_field(data, "three_reasons_humans_would_hate_or_fail") or [],
        "confusion_points": _extract_field(data, "confusion_points") or [],
        "support_nightmares": _extract_field(data, "support_nightmares") or [],
        "voice": str(_extract_field(data, "voice") or ""),
    }
    tracer.append_tier2_scaling(f"[user_zero] output | {json.dumps(out, ensure_ascii=False, default=str)[:8000]}")
    return out


def _build_current_draft(
    project_name: str,
    gap_card: dict[str, Any],
    scout: dict[str, Any],
    guardrail: dict[str, Any],
    visionary: dict[str, Any],
    user_zero: dict[str, Any],
) -> str:
    lines = [
        f"# Tier 2 — Current Draft ({project_name})",
        "",
        "## Gap Card (Tier 1)",
        "",
        "```json",
        json.dumps(gap_card, indent=2, ensure_ascii=False, default=str),
        "```",
        "",
        "## Protocol Scout — Antigravity stack (draft)",
        "",
        "```json",
        json.dumps(scout, indent=2, ensure_ascii=False, default=str)[:12_000],
        "```",
        "",
        "## Guardrail — Red team (draft)",
        "",
        "```json",
        json.dumps(guardrail, indent=2, ensure_ascii=False, default=str)[:12_000],
        "```",
        "",
        "## Visionary — UX / wow (draft)",
        "",
        "```json",
        json.dumps(visionary, indent=2, ensure_ascii=False, default=str)[:12_000],
        "```",
        "",
        "## User Zero — Friction (draft)",
        "",
        "```json",
        json.dumps(user_zero, indent=2, ensure_ascii=False, default=str)[:12_000],
        "```",
        "",
        "_Pause for Director: submit empty input to finalize, or `OVERRIDE: ...` to pivot._",
    ]
    return "\n".join(lines)


def _parse_director(line: str) -> str | None:
    s = (line or "").strip()
    if not s:
        return None
    m = re.match(r"(?is)^OVERRIDE:\s*(.+)$", s)
    if m:
        return m.group(1).strip()
    return None


def _ceo_md_sync(system: str, user: str) -> str:
    _require_tier2_llm()
    if settings.llm_provider.strip().lower() == "ollama":
        return chat_text_sync(
            settings.ollama_base_url,
            settings.tier2_model,
            system,
            user,
            temperature=0.25,
            timeout_sec=float(settings.ollama_ceo_blueprint_timeout_sec),
        )
    import google.generativeai as genai

    genai.configure(api_key=settings.gemini_api_key)
    model = genai.GenerativeModel(model_name=settings.tier2_model, system_instruction=system)
    generation_config = genai.GenerationConfig(temperature=0.25)
    resp = model.generate_content(user, generation_config=generation_config)
    return (resp.text or "").strip()


async def _ceo_blueprint_markdown(
    gap_card: dict[str, Any],
    scout: dict[str, Any],
    guardrail: dict[str, Any],
    visionary: dict[str, Any],
    user_zero: dict[str, Any],
    session_id: str,
    project_name: str,
    director_override: str | None,
    tracer: LocalTracer,
) -> str:
    sys = (
        "You are The CEO. Synthesize PROJECT_BLUEPRINT.md in GitHub-flavored Markdown. "
        "Required sections and headings EXACTLY: "
        "## The North Star\n(one paragraph)\n\n"
        "## The Antigravity Stack\n"
        "(markdown table with columns: Layer | Choice | Why it's antigravity)\n\n"
        "## The 3-Phase Roadmap\n"
        "### Phase 1 — MVP\n### Phase 2 — Scale\n### Phase 3 — Future\n"
        "(bullets under each)\n\n"
        "## The Risk Ledger\n"
        "(table or bullets mapping each User Zero complaint to a concrete fix/mitigation)\n\n"
        "Be specific but concise: target 550-900 words total. "
        "CRITICAL: This blueprint must SELF-EVOLVE based on the 'blueprint_qa_feedback' provided in the context. "
        "Incorporate past Q&A corrections, user preferences, and historical 'Council Wisdom' to refine the architecture. "
        "Output Markdown only (no JSON)."
    )

    # Pull prior blueprint Q&A learnings to enable "Cognitive Evolution".
    qa_feedback = "No blueprint Q&A memory found."
    try:
        from app.services.memory_bank import get_reasoning_bank
        bank = get_reasoning_bank()
        
        # 1. Get current session hits (Priority: explicit instructions from this run)
        session_hits = [
            e for e in bank.entries 
            if e.get("session_id") == session_id and e.get("phase") == "blueprint_qa"
        ][-5:] # Focus on the most recent 5 Q&A pairs
        
        # 2. Get globally similar hits (Council Wisdom: patterns from other projects)
        bp_path = settings.project_root / "PROJECT_BLUEPRINT.md"
        global_hits = []
        if bp_path.is_file():
            content = bp_path.read_text(encoding="utf-8")[:3000]
            similar = bank.retrieve_similar(content, agent_id="blueprint_qa", top_k=5)
            # Filter out current session so we don't duplicate
            global_hits = [r.get("entry") for r in similar if r.get("entry", {}).get("session_id") != session_id]

        feedback_chunks = []
        if session_hits:
            feedback_chunks.append("### CURRENT SESSION FEEDBACK (Direct User Steering):")
            for h in session_hits:
                reason = h.get("reasoning", "")
                feedback_chunks.append(f"- {reason[:1000]}")
        
        if global_hits:
            feedback_chunks.append("### HISTORICAL COUNCIL WISDOM (Cross-Project Themes):")
            for h in global_hits:
                reason = h.get("reasoning", "")
                feedback_chunks.append(f"- {reason[:1000]}")
        
        if feedback_chunks:
            qa_feedback = "\n".join(feedback_chunks)
    except Exception:
        # If memory retrieval fails, keep a neutral default so blueprint generation still works.
        qa_feedback = "Blueprint Q&A feedback unavailable (memory retrieval failed)."
    usr = json.dumps(
        {
            "project_name": project_name,
            "gap_card": gap_card,
            "scout": scout,
            "guardrail": guardrail,
            "visionary": visionary,
            "user_zero": user_zero,
            "director_override": director_override or "",
            "blueprint_qa_feedback": qa_feedback,
        },
        ensure_ascii=False,
        default=str,
    )[:55_000]
    md = await asyncio.to_thread(_ceo_md_sync, sys, usr)
    if not md:
        raise Tier2Error("CEO returned empty blueprint markdown.")
    tracer.council_core("tier2.ceo", extra={"model": settings.tier2_model})
    tracer.append_tier2_scaling("[ceo] blueprint_markdown generated")
    return md


def _write_root_blueprint(md: str) -> Path:
    settings.project_root.mkdir(parents=True, exist_ok=True)
    path = settings.project_root / "PROJECT_BLUEPRINT.md"
    path.write_text(md, encoding="utf-8")
    return path


def _archive_blueprint(version: int, project_name: str, md: str, snapshot: dict[str, Any]) -> Path:
    safe = _safe_project_name(project_name)
    root = settings.build_history_dir / f"v{version}_{safe}"
    root.mkdir(parents=True, exist_ok=True)
    bp = root / "PROJECT_BLUEPRINT.md"
    bp.write_text(md, encoding="utf-8")
    snap = root / "tier2_snapshot.json"
    snap.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return root


async def tier2_run_pause(
    session_id: str,
    project_name: str,
    blueprint_version: int,
    gap_card_in: Any,
    user_prompt: str,
    tracer: LocalTracer,
) -> dict[str, Any]:
    _cleanup_pause_store()
    _require_tier2_llm()
    gap_card = _gap_dict(gap_card_in)

    tracer.append_tier2_scaling(f"[tier2] run_pause start | session_id={session_id} project={project_name}")

    scout = await _protocol_scout(gap_card, user_prompt, tracer, None)
    guardrail, visionary = await _guardrail_visionary_pair(gap_card, scout, tracer)
    user_zero = await _user_zero(gap_card, scout, guardrail, visionary, tracer)

    draft = _build_current_draft(project_name, gap_card, scout, guardrail, visionary, user_zero)

    pause_id = uuid.uuid4().hex
    PAUSE_STORE[pause_id] = Tier2PauseState(
        session_id=session_id,
        project_name=project_name,
        blueprint_version=blueprint_version,
        gap_card=gap_card,
        user_prompt=user_prompt,
        scout=scout,
        guardrail=guardrail,
        visionary=visionary,
        user_zero=user_zero,
        current_draft_md=draft,
        created_at=time.time(),
    )

    _safe_console_print("\n======== TIER 2 - CURRENT DRAFT (Director Review) ========\n")
    _safe_console_print(draft)
    _safe_console_print("\n==========================================================\n")
    _safe_console_print("Director: press ENTER in API to finalize, or send OVERRIDE: <instructions> to POST /tier2/director\n")

    tracer.append_tier2_scaling(f"[tier2] pause_created | pause_id={pause_id}")
    return {
        "pause_id": pause_id,
        "session_id": session_id,
        "current_draft": draft,
        "message": "POST /tier2/director with pause_id and director_input (empty or OVERRIDE: ...).",
    }


async def tier2_director_continue(
    pause_id: str,
    director_input: str,
    tracer: LocalTracer,
    *,
    run_scope_mirror_flag: bool = True,
) -> dict[str, Any]:
    _cleanup_pause_store()
    state = PAUSE_STORE.pop(pause_id, None)
    if not state:
        raise Tier2Error("Invalid or expired pause_id.")

    override = _parse_director(director_input)
    tracer.append_tier2_scaling(
        f"[director] input | raw={json.dumps(director_input)[:2000]} | override={override is not None}"
    )

    scout = state.scout
    guardrail = state.guardrail
    visionary = state.visionary
    user_zero = state.user_zero

    if override:
        tracer.append_tier2_scaling(f"[director] OVERRIDE — rebuilding Scout, Guardrail, Visionary, User Zero | {override[:2000]}")
        scout = await _protocol_scout(state.gap_card, state.user_prompt, tracer, override)
        guardrail, visionary = await _guardrail_visionary_pair(
            state.gap_card, scout, tracer
        )
        user_zero = await _user_zero(state.gap_card, scout, guardrail, visionary, tracer)

    md = await _ceo_blueprint_markdown(
        state.gap_card,
        scout,
        guardrail,
        visionary,
        user_zero,
        state.session_id,
        state.project_name,
        override,
        tracer,
    )

    root_path = _write_root_blueprint(md)
    snapshot = {
        "session_id": state.session_id,
        "project_name": state.project_name,
        "gap_card": state.gap_card,
        "scout": scout,
        "guardrail": guardrail,
        "visionary": visionary,
        "user_zero": user_zero,
        "director_override": override,
    }
    arch = _archive_blueprint(state.blueprint_version, state.project_name, md, snapshot)

    scope_out: dict[str, Any] | None = None
    if run_scope_mirror_flag:
        try:
            t2_path = settings.logs_dir / "tier2_scaling.log"
            tail = ""
            if t2_path.is_file():
                tail = t2_path.read_text(encoding="utf-8", errors="replace")[-80_000:]
            excerpt = f"SESSION {state.session_id}\n" + tail
            scope = await run_scope_mirror(
                state.session_id,
                md,
                tracer,
                tier2_scaling_excerpt=excerpt,
            )
            scope_out = scope.model_dump()
        except MirrorServiceError as e:
            tracer.append_tier2_scaling(f"[scope] mirror_failed | {e}")
            scope_out = {"error": str(e)}
        except Exception as e:
            tracer.council_core("tier2.scope.unhandled", extra={"error": str(e)}, level="ERROR")
            scope_out = {"error": str(e)}

    tracer.append_tier2_scaling(f"[tier2] complete | blueprint={root_path} archive={arch}")

    if scope_out and isinstance(scope_out, dict):
        reps = scope_out.get("reports") or []
        if reps:
            _safe_console_print("\n======== SCOPE EVOLUTION REPORT ========")
            for r in reps:
                aid = r.get("agent_id", "?")
                vb = r.get("version_before", "?")
                va = r.get("version_after", "?")
                lesson = (r.get("major_lesson") or "")[:200]
                st = "UPDATED" if r.get("updated") else ("DRIFT_REJECTED" if r.get("drift_rejected") else "SKIPPED")
                _safe_console_print(f"Agent: {aid} | Version: {vb} -> {va} | Major Lesson: {lesson} | {st}")
            _safe_console_print("========================================\n")

    return {
        "ok": True,
        "project_blueprint_path": str(root_path.resolve()),
        "archive_dir": str(arch.resolve()),
        "scope_mirror": scope_out,
        "message": "Tier 2 complete; PROJECT_BLUEPRINT.md written; SCOPE Mirror run attempted.",
    }


async def tier2_console_director_flow(
    session_id: str,
    project_name: str,
    blueprint_version: int,
    gap_card_in: Any,
    user_prompt: str,
    tracer: LocalTracer,
    *,
    run_scope_mirror_flag: bool = True,
) -> dict[str, Any]:
    first = await tier2_run_pause(
        session_id,
        project_name,
        blueprint_version,
        gap_card_in,
        user_prompt,
        tracer,
    )
    print("Enter Director input (empty = proceed, or OVERRIDE: ...):")
    line = input()
    return await tier2_director_continue(
        first["pause_id"],
        line,
        tracer,
        run_scope_mirror_flag=run_scope_mirror_flag,
    )
