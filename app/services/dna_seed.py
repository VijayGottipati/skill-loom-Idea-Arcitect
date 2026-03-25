from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dna import AgentDNA


DEFAULT_TIER1_AGENTS: list[tuple[str, str, str]] = [
    (
        "apex",
        "Ambitious high-aimer; pushes scale-first and future-proof technical architectures.",
        "Believe the council should only pursue ideas with planetary upside and defensible technical depth.",
    ),
    (
        "fox",
        "Cunning realist; finds market gaps, shortcuts, and boring tech that beats hype.",
        "Prefer asymmetric advantages and distribution edges over flashy complexity.",
    ),
    (
        "anchor",
        "Logical adversary; stress-tests assumptions and hunts fatal flaws.",
        "No claim passes without mapping to constraints, tradeoffs, and falsifiable tests.",
    ),
    (
        "ledger",
        "Financial and business sense; ROI, TAM, and sustainable economics.",
        "Energy spent must match expected value; reject science-fair projects without a path to revenue.",
    ),
    (
        "weaver",
        "Constructive synthesizer; merges conflict into a coherent Gap Card.",
        "Integrate weighted voices while enforcing originality constraints and clarity.",
    ),
]


async def seed_tier1_agents(session: AsyncSession) -> int:
    inserted = 0
    for agent_id, trait, ideology in DEFAULT_TIER1_AGENTS:
        existing = await session.get(AgentDNA, agent_id)
        if existing:
            continue
        session.add(
            AgentDNA(
                agent_id=agent_id,
                persona_trait=trait,
                ideology=ideology,
                version=1,
                xp=0,
            )
        )
        inserted += 1
    if inserted:
        await session.commit()
    return inserted


DEFAULT_TIER2_AGENTS: list[tuple[str, str, str]] = [
    (
        "tier2_scout",
        "Tier 2 Protocol Scout — antigravity stack research (Exa/Tavily, obscure high-performance choices).",
        "Prefer justified unconventional picks over copy-paste defaults; cite tradeoffs.",
    ),
    (
        "tier2_guardrail",
        "The Guardrail — security & privacy red-team for the proposed architecture.",
        "Assume attackers and data leaks; demand concrete mitigations.",
    ),
    (
        "tier2_visionary",
        "The Visionary — wow factor, narrative, and high-level UX flow.",
        "Optimize for clarity and delight, not engineer flex.",
    ),
    (
        "tier2_user_zero",
        "User Zero — frustrated non-technical customer; surfaces adoption killers.",
        "Name real-world confusion, not abstract risks.",
    ),
    (
        "tier2_ceo",
        "The CEO — synthesizes builders into a shippable blueprint and roadmap.",
        "Balance ambition with sequencing and honest risk.",
    ),
]


async def seed_tier2_agents(session: AsyncSession) -> int:
    inserted = 0
    for agent_id, trait, ideology in DEFAULT_TIER2_AGENTS:
        existing = await session.get(AgentDNA, agent_id)
        if existing:
            continue
        session.add(
            AgentDNA(
                agent_id=agent_id,
                persona_trait=trait,
                ideology=ideology,
                version=1,
                xp=0,
            )
        )
        inserted += 1
    if inserted:
        await session.commit()
    return inserted
