import asyncio
import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import AsyncSessionLocal
from app.models.dna import AgentDNA
from app.schemas.tier1 import (
    AnchorConfmadRound,
    BlindPitch,
    Citation,
    GapCard,
    ProtocolScoutResult,
    Rebuttal,
    SolutionRef,
)
from app.services.local_tracer import LocalTracer
from app.services.memory_bank import get_reasoning_bank
from app.services.ollama_chat import chat_json_sync
from app.services.tavily_research import tavily_search

BLIND_IDS = ("apex", "fox", "anchor", "ledger")

TAVILY_FOCUS: dict[str, str] = {
    "apex": "technical moonshot breakthrough architecture frontier systems research",
    "fox": "market gap underserved whitespace business opportunity competitor blind spots",
    "anchor": "feasibility constraints assumptions risks logical structure falsifiability",
    "ledger": "economics TAM unit economics funding business model ROI Crunchbase Exploding Topics",
}

PITCH_EMPHASIS: dict[str, str] = {
    "apex": "Prioritize technical moonshots, frontier architectures, and scalable systems.",
    "fox": "Prioritize market gaps, asymmetric advantages, and whitespace opportunities.",
    "anchor": "Prioritize logical coherence, hidden assumptions, and falsifiable claims.",
    "ledger": "Prioritize economics, TAM, unit economics, and sustainable revenue paths. Ground all numbers in real-world market data or trends. ALWAYS cite URLs for financial claims.",
}


class Tier1ArenaError(RuntimeError):
    pass


def _extract_field(data: Any, key: str, visited: set | None = None) -> Any:
    """Recursively search for a key in any nested dictionary structure."""
    if visited is None:
        visited = set()
    
    if not isinstance(data, dict):
        return None
    
    # Avoid infinite loops for some reason
    data_id = id(data)
    if data_id in visited:
        return None
    visited.add(data_id)

    # 1. Broad check at current level
    if key in data:
        return data[key]
    
    # 2. Check prioritized common nests first
    for nest in ["return_shape", "output", "response", "data"]:
        val = data.get(nest)
        if isinstance(val, dict):
            res = _extract_field(val, key, visited)
            if res is not None:
                return res

    # 3. Deep recursive search through all dictionary values
    for k, v in data.items():
        if isinstance(v, dict):
            res = _extract_field(v, key, visited)
            if res is not None:
                return res
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, dict):
                    res = _extract_field(item, key, visited)
                    if res is not None:
                        return res
    return None


def _require_tier1_llm() -> None:
    if settings.llm_provider.strip().lower() == "ollama":
        return
    if not settings.gemini_api_key:
        raise Tier1ArenaError(
            "GEMINI_API_KEY is not set (required when LLM_PROVIDER=gemini). "
            "For local Ollama, set LLM_PROVIDER=ollama and TIER1_MODEL to your Ollama tag."
        )


def _gemini_generate_json_sync(
    system: str, user: str, model_name: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    import google.generativeai as genai

    genai.configure(api_key=settings.gemini_api_key)
    model = genai.GenerativeModel(
        model_name=model_name,
        system_instruction=system,
    )
    generation_config = genai.GenerationConfig(
        response_mime_type="application/json",
        temperature=0.35,
    )
    resp = model.generate_content(user, generation_config=generation_config)
    raw = (resp.text or "").strip()
    if not raw:
        raise Tier1ArenaError("Gemini returned empty JSON response.")
    usage_meta: dict[str, Any] = {}
    um = getattr(resp, "usage_metadata", None)
    if um is not None:
        usage_meta = {
            "prompt_tokens": getattr(um, "prompt_token_count", None),
            "completion_tokens": getattr(um, "candidates_token_count", None),
        }
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise Tier1ArenaError(
            f"Gemini returned invalid JSON ({e}). First 200 chars: {raw[:200]!r}"
        ) from e
    return parsed, usage_meta


async def _chat_json(
    system: str,
    user: str,
    tracer: LocalTracer,
    *,
    label: str,
) -> dict[str, Any]:
    _require_tier1_llm()
    model = settings.tier1_model
    try:
        if settings.llm_provider.strip().lower() == "ollama":
            data = await asyncio.to_thread(
                chat_json_sync,
                settings.ollama_base_url,
                model,
                system,
                user,
                temperature=0.35,
                timeout_sec=float(settings.ollama_chat_timeout_sec),
            )
            tracer.council_core(
                "llm.completion",
                extra={
                    "label": label,
                    "model": model,
                    "provider": "ollama",
                },
            )
            return data
        data, usage_meta = await asyncio.to_thread(
            _gemini_generate_json_sync,
            system,
            user,
            model,
        )
        tracer.council_core(
            "llm.completion",
            extra={
                "label": label,
                "model": model,
                "provider": "gemini",
                **usage_meta,
            },
        )
        return data
    except Tier1ArenaError:
        raise
    except Exception as e:
        tracer.council_core(
            f"llm.error.{label}", extra={"error": str(e)}, level="ERROR"
        )
        raise Tier1ArenaError(str(e)) from e


async def _chat_json_retry(
    system: str,
    user: str,
    tracer: LocalTracer,
    *,
    label: str,
) -> dict[str, Any]:
    """Wraps _chat_json with retry logic."""
    return await _execute_with_retry(_chat_json, system, user, tracer, label=label)


async def _load_dna(session: AsyncSession, agent_id: str) -> AgentDNA:
    row = await session.get(AgentDNA, agent_id)
    if not row:
        raise Tier1ArenaError(
            f"Missing DNA for agent '{agent_id}'. Seed tier1 agents first."
        )
    return row


async def protocol_scout_phase(
    user_prompt: str,
    tracer: LocalTracer,
    log: Any,
) -> ProtocolScoutResult:
    q = (
        f"{user_prompt} existing commercial products platforms solutions "
        "competitors market leaders"
    )
    try:
        raw = await tavily_search(q, max_results=10)
    except Exception as e:
        raise Tier1ArenaError(
            f"Tavily web search failed: {e}. "
            "Check TAVILY_API_KEY, plan limits, and try TAVILY_SEARCH_DEPTH=basic in .env."
        ) from e
    top = raw[:3]
    top_solutions = [
        SolutionRef(
            title=item.get("title") or "Untitled",
            url=item.get("url") or "",
            snippet=(item.get("content") or item.get("snippet") or "")[:2500],
        )
        for item in top
    ]
    bundle = "\n\n".join(f"### {s.title}\n{s.url}\n{s.snippet}" for s in top_solutions)
    log(f"PROTOCOL_SCOUT raw_top3:\n{bundle}\n")

    sys = (
        "You extract a Forbidden List for an originality constraint. "
        "Given summaries of existing solutions, list DISTINCT product features or capabilities "
        "those solutions are known for (verbs/noun phrases). 8–20 items. JSON only."
    )
    usr = json.dumps(
        {
            "user_prompt": user_prompt,
            "competitor_summaries": bundle,
            "schema": {"forbidden_features": ["string"]},
        },
        ensure_ascii=False,
    )
    data = await _chat_json_retry(
        sys,
        usr,
        tracer,
        label="protocol_scout.forbidden",
    )
    forbidden = data.get("forbidden_features") or []
    if not isinstance(forbidden, list):
        forbidden = []
    forbidden = [str(x).strip() for x in forbidden if str(x).strip()]
    log(f"FORBIDDEN_LIST: {json.dumps(forbidden, ensure_ascii=False)}\n")

    return ProtocolScoutResult(
        top_solutions=top_solutions, forbidden_features=forbidden
    )


async def _blind_pitch_one(
    agent_id: str,
    user_prompt: str,
    forbidden: list[str],
    tracer: LocalTracer,
    log: Any,
) -> BlindPitch:
    async with AsyncSessionLocal() as session:
        dna = await _load_dna(session, agent_id)
        persona_trait = dna.persona_trait
        ideology_snapshot = dna.ideology

    bank = get_reasoning_bank()
    vibes = bank.get_agent_vibes(agent_id)
    similar = bank.retrieve_similar(user_prompt, agent_id=agent_id, top_k=2)
    past_logic = "\n".join([f"- {s['entry']['reasoning']}" for s in similar]) if similar else "No direct precursors."

    focus = TAVILY_FOCUS.get(agent_id, "general landscape")
    tq = f"{user_prompt} {focus}"
    try:
        results = await tavily_search(tq, max_results=6)
    except Exception as e:
        raise Tier1ArenaError(
            f"Tavily web search failed: {e}. "
            "Check TAVILY_API_KEY, plan limits, and try TAVILY_SEARCH_DEPTH=basic in .env."
        ) from e
    ev_lines = []
    for i, item in enumerate(results, 1):
        u = item.get("url") or ""
        t = item.get("title") or ""
        c = (item.get("content") or "")[:1200]
        ev_lines.append(f"[{i}] {t}\nURL: {u}\n{c}")
    evidence = "\n\n".join(ev_lines) or "(no results)"

    emphasis = PITCH_EMPHASIS.get(agent_id, "Be specific and non-generic.")
    sys = (
        f"You are agent '{agent_id}' in Tier 1 blind pitch. {emphasis} "
        "You cannot see other agents. Output JSON only. "
        "CRITICAL: You MUST include 'pitch', 'confidence_score' (0-100), and 'citations' (at least 2) at the ROOT level of your JSON.\n\n"
        "Example structure:\n"
        "{\n"
        '  "pitch": "A concise summary of your idea...",\n'
        '  "confidence_score": 95,\n'
        '  "citations": [{"url": "...", "title": "..."}]\n'
        "}\n"
        "DO NOT use 'return_shape' or other nested structures for these keys. citations must use URLs from the evidence provided."
    )
    usr = json.dumps(
        {
            "persona_trait": persona_trait,
            "ideology": ideology_snapshot,
            "user_vibes": vibes,
            "past_relevant_reasoning": past_logic,
            "user_prompt": user_prompt,
            "forbidden_features": forbidden,
            "evidence": evidence,
        },
        ensure_ascii=False,
    )
    data = await _chat_json_retry(sys, usr, tracer, label=f"blind_pitch.{agent_id}")
    log(f"BLIND_PITCH_RAW {agent_id}: {json.dumps(data, ensure_ascii=False)}\n")

    pitch_val = _extract_field(data, "pitch")
    if not pitch_val:
        # Fallback to logical synonyms if "pitch" is missing
        pitch_val = _extract_field(data, "summary") or _extract_field(data, "concept_name") or _extract_field(data, "idea")
    
    pitch_str = str(pitch_val or "").strip()

    cites_raw = _extract_field(data, "citations") or []
    citations: list[Citation] = []
    for c in cites_raw[:8]:
        if not isinstance(c, dict):
            continue
        u = str(c.get("url") or "").strip()
        if not u:
            continue
        citations.append(
            Citation(
                url=u,
                title=str(c.get("title") or ""),
                snippet=str(c.get("snippet") or ""),
            )
        )
    # Small local models often omit citations; pad from the same Tavily evidence packet.
    if len(citations) < 2 and results:
        seen = {c.url for c in citations}
        for item in results:
            u = str(item.get("url") or "").strip()
            if not u or u in seen:
                continue
            citations.append(
                Citation(
                    url=u,
                    title=(str(item.get("title") or "Source"))[:500],
                    snippet=(str(item.get("content") or item.get("snippet") or ""))[:500],
                )
            )
            seen.add(u)
            if len(citations) >= 2:
                break
    if len(citations) < 2:
        log(
            f"WARNING: Agent {agent_id} produced fewer than 2 citations (found {len(citations)}) and padding was limited. Proceeding with available evidence."
        )

    cs_raw = _extract_field(data, "confidence_score")
    if cs_raw is None:
        cs_raw = 0
    
    if isinstance(cs_raw, (int, float)):
        conf = int(cs_raw)
    elif isinstance(cs_raw, str):
        try:
            # Handle cases like "95%" or "Score: 90"
            digits = "".join(c for c in cs_raw if c.isdigit())
            conf = int(digits) if digits else 0
        except (ValueError, TypeError):
            conf = 0
    elif isinstance(cs_raw, dict):
        conf = int(_extract_field(cs_raw, "value") or cs_raw.get("confidence", 0))
    else:
        conf = 0
    
    conf = max(0, min(100, conf))
    return BlindPitch(
        agent_id=agent_id,
        persona_trait=persona_trait,
        ideology_snapshot=ideology_snapshot,
        pitch=pitch_str,
        confidence_score=conf,
        citations=citations,
    )


async def confmad_anchor_round(
    pitches: list[BlindPitch],
    tracer: LocalTracer,
    log: Any,
) -> AnchorConfmadRound:
    payload = [
        {
            "agent_id": p.agent_id,
            "confidence_score": p.confidence_score,
            "pitch": p.pitch,
        }
        for p in pitches
    ]
    log(f"CONFMAD_INPUT: {json.dumps(payload, ensure_ascii=False)}\n")

    sys = (
        "You are The Anchor in ConfMAD. Steel-man: for EACH of the four pitches, summarize its strongest valid parts "
        "(charitable, precise). Then identify the single LEADING pitch by highest confidence_score "
        "(break ties by order apex, fox, anchor, ledger). Find exactly ONE fatal logical flaw in that leading pitch only. "
        "JSON keys: steel_man_summary, leading_agent_id, fatal_flaw, reasoning."
    )
    usr = json.dumps({"pitches": payload}, ensure_ascii=False)
    data = await _chat_json_retry(sys, usr, tracer, label="confmad.anchor")
    log(f"CONFMAD_ANCHOR: {json.dumps(data, ensure_ascii=False)}\n")

    return AnchorConfmadRound(
        steel_man_summary=str(_extract_field(data, "steel_man_summary") or ""),
        leading_agent_id=str(_extract_field(data, "leading_agent_id") or ""),
        fatal_flaw=str(_extract_field(data, "fatal_flaw") or ""),
        reasoning=str(_extract_field(data, "reasoning") or ""),
    )


async def _one_rebuttal(
    agent_id: str,
    pitch: str,
    conf: int,
    steel: str,
    flaw: str,
    leader: str,
    tracer: LocalTracer,
) -> Rebuttal | None:
    if conf <= 80:
        return None
    sys = 'One sentence rebuttal only. JSON: {"rebuttal": "..."}'
    usr = json.dumps(
        {
            "agent_id": agent_id,
            "your_pitch": pitch,
            "your_confidence": conf,
            "steel_man": steel,
            "fatal_flaw_on_leader": flaw,
            "leading_agent_id": leader,
        },
        ensure_ascii=False,
    )
    data = await _chat_json_retry(sys, usr, tracer, label=f"rebuttal.{agent_id}")
    reb_val = _extract_field(data, "rebuttal")
    return Rebuttal(agent_id=agent_id, rebuttal=str(reb_val or "").strip())


async def weaver_gap_card(
    forbidden: list[str],
    pitches: list[BlindPitch],
    confmad: AnchorConfmadRound,
    rebuttals: list[Rebuttal],
    tracer: LocalTracer,
    log: Any,
) -> GapCard:
    weighted = [
        {
            "agent_id": p.agent_id,
            "weight": p.confidence_score,
            "pitch": p.pitch,
        }
        for p in pitches
    ]
    sys = (
        "You are The Weaver. Synthesize a Unique Gap Card. "
        "Weight arguments by confidence_score. "
        "You MUST explicitly reject and avoid any feature on forbidden_features — do not restate them as our innovation. "
        "If a pitch duplicates forbidden features, discard that aspect. JSON keys exactly: "
        "Concept_Name, Core_Innovation, Technical_Moat, Primary_Risk."
    )
    usr = json.dumps(
        {
            "forbidden_features": forbidden,
            "weighted_pitches": weighted,
            "confmad": confmad.model_dump(),
            "rebuttals": [r.model_dump() for r in rebuttals],
        },
        ensure_ascii=False,
    )
    data = await _chat_json_retry(sys, usr, tracer, label="weaver.gap_card")
    log(f"WEAVER_RAW: {json.dumps(data, ensure_ascii=False)}\n")
    return GapCard(
        Concept_Name=str(_extract_field(data, "Concept_Name") or ""),
        Core_Innovation=str(_extract_field(data, "Core_Innovation") or ""),
        Technical_Moat=str(_extract_field(data, "Technical_Moat") or ""),
        Primary_Risk=str(_extract_field(data, "Primary_Risk") or ""),
    )


async def run_tier1_arena(
    session_id: str,
    user_prompt: str,
    tracer: LocalTracer,
) -> dict[str, Any]:
    def log(line: str) -> None:
        tracer.append_tier1_transcript(session_id, line)

    log("=== TIER1 ARENA START ===")
    log(f"USER_PROMPT: {user_prompt}")

    _require_tier1_llm()

    scout = await protocol_scout_phase(user_prompt, tracer, log)

    # Smart Parallelization: Run 2 agents at a time to balance speed and rate limits.
    sem = asyncio.Semaphore(2)

    async def _throttled_blind(aid: str) -> BlindPitch:
        async with sem:
            return await _blind_pitch_one(
                aid,
                user_prompt,
                scout.forbidden_features,
                tracer,
                log,
            )

    tasks = [_throttled_blind(aid) for aid in BLIND_IDS]
    blind_pitches = await asyncio.gather(*tasks)
    for bp in blind_pitches:
        log(
            f"PITCH {bp.agent_id} conf={bp.confidence_score}: {bp.pitch[:500]}"
            + ("..." if len(bp.pitch) > 500 else "")
        )

    confmad = await confmad_anchor_round(list(blind_pitches), tracer, log)

    # Smart Parallelization for rebuttals as well.
    async def _throttled_rebuttal(bp: BlindPitch) -> Rebuttal | None:
        async with sem:
            return await _one_rebuttal(
                bp.agent_id,
                bp.pitch,
                bp.confidence_score,
                confmad.steel_man_summary,
                confmad.fatal_flaw,
                confmad.leading_agent_id,
                tracer,
            )

    reb_tasks = [_throttled_rebuttal(bp) for bp in blind_pitches]
    rebuttal_results = await asyncio.gather(*reb_tasks)
    rebuttals = [r for r in rebuttal_results if r is not None]
    for r in rebuttals:
        log(f"REBUTTAL {r.agent_id}: {r.rebuttal}")

    async with AsyncSessionLocal() as session:
        await _load_dna(session, "weaver")
    gap = await weaver_gap_card(
        scout.forbidden_features,
        list(blind_pitches),
        confmad,
        rebuttals,
        tracer,
        log,
    )
    log(f"GAP_CARD: {gap.model_dump_json()}")
    log("=== TIER1 ARENA END ===")

    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:120]
    transcript_path = str(tracer.log_dir / f"tier1_debate_{safe}.log")

    total_prompt = sum(
        t.get("prompt_tokens", 0) for t in tracer._tier1_usage if t.get("prompt_tokens")
    )
    total_completion = sum(
        t.get("completion_tokens", 0)
        for t in tracer._tier1_usage
        if t.get("completion_tokens")
    )

    total_prompt = sum(
        t.get("prompt_tokens", 0) for t in tracer._tier1_usage if t.get("prompt_tokens")
    )
    total_completion = sum(
        t.get("completion_tokens", 0)
        for t in tracer._tier1_usage
        if t.get("completion_tokens")
    )

    return {
        "protocol_scout": scout,
        "blind_pitches": list(blind_pitches),
        "confmad": confmad,
        "rebuttals": rebuttals,
        "gap_card": gap,
        "transcript_log": transcript_path,
        "prompt_tokens": total_prompt,
        "completion_tokens": total_completion,
    }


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
