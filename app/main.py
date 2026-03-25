from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import FileResponse, RedirectResponse, Response

from app.config import settings
from app.database import AsyncSessionLocal, get_session, init_db
from app.models.dna import AgentDNA
from app.schemas.archive import BlueprintArchiveRequest, ChatArchiveRequest
from app.schemas.dna import AgentDNACreate, AgentDNARead, AgentDNAUpdate
from app.schemas.scope import (
    BlueprintFinalizeRequest,
    ScopeEvolveRequest,
    ScopeEvolveResponse,
)
from app.schemas.skill_loom import SkillLoomRunRequest, SkillLoomRunResponse
from app.schemas.fox_mirror import FoxMirrorEvolveRequest, FoxMirrorEvolveResponse
from app.schemas.tier1 import Tier1RunRequest, Tier1RunResponse
from app.schemas.tier2 import (
    Tier2DirectorRequest,
    Tier2DirectorResponse,
    Tier2RunRequest,
    Tier2RunResponse,
)
from app.services.archive_manager import ArchiveManager
from app.services.dna_seed import seed_tier1_agents, seed_tier2_agents
from app.services.langgraph_council import run_council
from app.services.local_tracer import LocalTracer
from app.services.multimodal_intake import MultimodalIntake, MultimodalIntakeError
from app.services.mirror_service import (
    MirrorServiceError,
    background_run_scope_mirror,
    run_scope_mirror,
)
from app.services.tier1_arena import Tier1ArenaError, run_tier1_arena
from app.services.tier1_arena import _chat_json_retry, _execute_with_retry, _extract_field
from app.services.tier2_scaling import (
    Tier2Error,
    tier2_director_continue,
    tier2_run_pause,
)
from app.services.skill_loom import run_skill_loom
from app.services.mirror_service import run_fox_mirror
from app.services.token_accountant import get_accountant

tracer = LocalTracer()
archive = ArchiveManager()
intake = MultimodalIntake()


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    async with AsyncSessionLocal() as session:
        n1 = await seed_tier1_agents(session)
        n2 = await seed_tier2_agents(session)
        if n1 or n2:
            tracer.council_core(
                "dna.seed", extra={"tier1_inserted": n1, "tier2_inserted": n2}
            )
    tracer.event("server.start", {"app": "architect-council"})
    yield
    tracer.event("server.stop", {"app": "architect-council"})


app = FastAPI(title="The Architect's Council", version="0.1.0", lifespan=lifespan)


@app.get("/", include_in_schema=False)
async def root():
    index = settings.project_root / "static" / "index.html"
    if index.is_file():
        return FileResponse(index)
    return RedirectResponse(url="/docs")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/dna/agents", response_model=list[AgentDNARead])
async def list_agents(session: AsyncSession = Depends(get_session)):
    result = await session.execute(select(AgentDNA).order_by(AgentDNA.agent_id))
    rows = result.scalars().all()
    return [AgentDNARead.model_validate(r) for r in rows]


@app.get("/dna/agents/{agent_id}", response_model=AgentDNARead)
async def get_agent(agent_id: str, session: AsyncSession = Depends(get_session)):
    row = await session.get(AgentDNA, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="agent not found")
    return AgentDNARead.model_validate(row)


@app.post("/dna/agents", response_model=AgentDNARead)
async def create_agent(
    body: AgentDNACreate, session: AsyncSession = Depends(get_session)
):
    existing = await session.get(AgentDNA, body.agent_id)
    if existing:
        raise HTTPException(status_code=409, detail="agent_id already exists")
    row = AgentDNA(
        agent_id=body.agent_id,
        persona_trait=body.persona_trait,
        ideology=body.ideology,
        version=body.version,
        xp=body.xp,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    tracer.event("dna.create", {"agent_id": body.agent_id})
    return AgentDNARead.model_validate(row)


@app.patch("/dna/agents/{agent_id}", response_model=AgentDNARead)
async def update_agent(
    agent_id: str,
    body: AgentDNAUpdate,
    session: AsyncSession = Depends(get_session),
):
    row = await session.get(AgentDNA, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="agent not found")
    if body.ideology is not None:
        row.ideology = body.ideology
    if body.version is not None:
        row.version = body.version
    if body.xp is not None:
        row.xp = body.xp
    await session.commit()
    await session.refresh(row)
    tracer.event(
        "dna.patch",
        {"agent_id": agent_id, "fields": body.model_dump(exclude_unset=True)},
    )
    return AgentDNARead.model_validate(row)


@app.post("/archive/blueprint")
async def save_blueprint(body: BlueprintArchiveRequest):
    paths = archive.save_blueprint(body.session_id, body.blueprint, body.meta)
    tracer.event("archive.blueprint", {"session_id": body.session_id, **paths})
    return {"ok": True, "paths": paths}


@app.post("/archive/chat")
async def save_chat(body: ChatArchiveRequest):
    messages = [m.model_dump() for m in body.messages]
    paths = archive.save_chat_history(body.session_id, messages)
    tracer.event("archive.chat", {"session_id": body.session_id, **paths})
    return {"ok": True, "paths": paths}


@app.post("/tier1/run", response_model=Tier1RunResponse, include_in_schema=False)
async def run_tier1(body: Tier1RunRequest):
    tracer.event("tier1.start", {"session_id": body.session_id})
    try:
        out = await run_tier1_arena(body.session_id, body.user_prompt, tracer)
    except Tier1ArenaError as e:
        tracer.council_core(
            "tier1.error",
            extra={"session_id": body.session_id, "error": str(e)},
            level="ERROR",
        )
        tracer.event(
            "tier1.error",
            {"session_id": body.session_id, "error": str(e)},
            level="ERROR",
        )
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        tracer.council_core(
            "tier1.unhandled",
            extra={"session_id": body.session_id, "error": str(e)},
            level="ERROR",
        )
        tracer.event(
            "tier1.unhandled",
            {"session_id": body.session_id, "error": str(e)},
            level="ERROR",
        )
        raise HTTPException(status_code=500, detail="Tier 1 run failed") from e

    tracer.event("tier1.complete", {"session_id": body.session_id})
    return Tier1RunResponse(
        session_id=body.session_id,
        protocol_scout=out["protocol_scout"],
        blind_pitches=out["blind_pitches"],
        confmad=out["confmad"],
        rebuttals=out["rebuttals"],
        gap_card=out["gap_card"],
        transcript_log=out["transcript_log"],
    )


@app.post("/scope/evolve", response_model=ScopeEvolveResponse, include_in_schema=False)
async def scope_evolve(body: ScopeEvolveRequest):
    """Run SCOPE Mirror synchronously (reads tier1 log + blueprint, updates DNA)."""
    tracer.event("scope.evolve.start", {"session_id": body.session_id})
    try:
        out = await run_scope_mirror(body.session_id, body.blueprint_markdown, tracer)
    except MirrorServiceError as e:
        tracer.evolution_error(
            "scope.evolve.failed", {"session_id": body.session_id, "error": str(e)}
        )
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        tracer.council_core(
            "scope.evolve.unhandled", extra={"error": str(e)}, level="ERROR"
        )
        raise HTTPException(status_code=500, detail="SCOPE evolution failed") from e
    tracer.event("scope.evolve.complete", {"session_id": body.session_id})
    return out


@app.post("/tier2/run", response_model=Tier2RunResponse, include_in_schema=False)
async def tier2_run(body: Tier2RunRequest):
    """Run Tier 2 builders; returns pause_id + current_draft for Director review."""
    tracer.event("tier2.run", {"session_id": body.session_id})
    try:
        out = await tier2_run_pause(
            body.session_id,
            body.project_name,
            body.blueprint_version,
            body.gap_card,
            body.user_prompt,
            tracer,
        )
    except Tier2Error as e:
        tracer.append_tier2_scaling(f"[tier2] error | {e}")
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        tracer.council_core("tier2.unhandled", extra={"error": str(e)}, level="ERROR")
        raise HTTPException(status_code=500, detail="Tier 2 run failed") from e
    return Tier2RunResponse(
        pause_id=out["pause_id"],
        session_id=out["session_id"],
        current_draft=out["current_draft"],
        message=out["message"],
    )


@app.post("/tier2/director", response_model=Tier2DirectorResponse, include_in_schema=False)
async def tier2_director(body: Tier2DirectorRequest):
    """Director pause: empty input proceeds; OVERRIDE: ... pivots scout + CEO synthesis."""
    tracer.event("tier2.director", {"pause_id": body.pause_id})
    try:
        out = await tier2_director_continue(
            body.pause_id,
            body.director_input,
            tracer,
            run_scope_mirror_flag=body.run_scope_mirror,
        )
    except Tier2Error as e:
        tracer.append_tier2_scaling(f"[tier2] director_error | {e}")
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        tracer.council_core(
            "tier2.director.unhandled", extra={"error": str(e)}, level="ERROR"
        )
        raise HTTPException(
            status_code=500, detail="Tier 2 director step failed"
        ) from e
    return Tier2DirectorResponse(
        ok=out["ok"],
        project_blueprint_path=out["project_blueprint_path"],
        archive_dir=out["archive_dir"],
        scope_mirror=out.get("scope_mirror"),
        message=out["message"],
    )


@app.post("/blueprint/finalize")
async def blueprint_finalize(
    body: BlueprintFinalizeRequest, background_tasks: BackgroundTasks
):
    """
    Write PROJECT_BLUEPRINT.md under project_root, then optionally run SCOPE Mirror in the background.
    """
    settings.project_root.mkdir(parents=True, exist_ok=True)
    path = settings.project_root / "PROJECT_BLUEPRINT.md"
    path.write_text(body.blueprint_markdown, encoding="utf-8")
    tracer.event(
        "blueprint.finalize",
        {"session_id": body.session_id, "path": str(path.resolve())},
    )
    if body.run_scope_mirror:
        background_tasks.add_task(
            background_run_scope_mirror,
            body.session_id,
            body.blueprint_markdown,
            tracer,
        )
    return {
        "ok": True,
        "path": str(path.resolve()),
        "scope_mirror_scheduled": body.run_scope_mirror,
    }


class BlueprintChatRequest(BaseModel):
    session_id: str
    question: str
    project_name: str | None = None
    blueprint_content: str | None = None


@app.post("/blueprint/chat")
async def blueprint_chat(body: BlueprintChatRequest):
    """Answer questions about the project blueprint using the LLM."""
    content = body.blueprint_content
    if not content:
        path = settings.project_root / "PROJECT_BLUEPRINT.md"
        if path.is_file():
            content = path.read_text(encoding="utf-8")
    
    if not content:
        raise HTTPException(status_code=404, detail="Blueprint not found.")

    sys = (
        "You are the Digital Architect. Answer the user's follow-up questions about the "
        "Project Blueprint provided in the context. Be concise, technical, and helpful. "
        "Your response MUST be a JSON object with exactly one key: 'answer'. "
        "The value of 'answer' should be a Markdown-formatted string containing your full response."
    )
    usr = f"CONTEXT (Blueprint):\n{content}\n\nUSER QUESTION: {body.question}"
    
    # Use Tier 1 retry helper for stability
    from app.services.tier1_arena import _chat_json_retry
    from app.services.memory_bank import get_reasoning_bank
    try:
        data = await _chat_json_retry(sys, usr, tracer, label="blueprint.chat")
        # Handle cases where LLM doesn't return exactly what we want
        from app.services.tier1_arena import _extract_field
        answer = _extract_field(data, "answer") or _extract_field(data, "response") or str(data)

        # Store blueprint Q&A so future blueprint generations can "learn" from what
        # the user asked and what was answered.
        try:
            bank = get_reasoning_bank()
            q = str(body.question or "")[:2000]
            a = str(answer or "")[:5000]
            bank.add_reasoning(
                session_id=body.session_id,
                agent_id="blueprint_qa",
                reasoning=f"Q: {q}\nA: {a}",
                phase="blueprint_qa",
                metadata={
                    "question": q,
                    "answer_excerpt": a[:500],
                    "project_name": body.project_name or "unknown",
                },
            )
        except Exception as e:
            tracer.council_core(
                "blueprint.chat.memory_store_error",
                extra={"error": str(e)},
                level="ERROR",
            )

        return {"answer": answer}
    except Exception as e:
        # Fallback to a simple text response if JSON fails or other error
        return {"answer": f"I encountered an error while analyzing the blueprint: {e}"}


@app.get("/logs/{log_type}/{session_id}")
async def get_log_content(log_type: str, session_id: str):
    """Serve the content of Tier 1 or Tier 2 logs."""
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:120]
    if log_type == "tier1":
        path = settings.logs_dir / f"tier1_debate_{safe_id}.log"
    elif log_type == "tier2":
        path = settings.logs_dir / "tier2_scaling.log"
    else:
        raise HTTPException(status_code=400, detail="Invalid log type.")

    if not path.is_file():
        raise HTTPException(status_code=404, detail="Log file not found.")
    
    return Response(content=path.read_text(encoding="utf-8", errors="replace"), media_type="text/plain")


@app.post("/intake/upload")
async def intake_upload(file: UploadFile = File(...)):
    mime = file.content_type or "application/octet-stream"
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty file")
    tracer.event(
        "intake.upload", {"filename": file.filename, "mime": mime, "bytes": len(data)}
    )
    try:
        ctx = await intake.parse_bytes(data, mime)
    except MultimodalIntakeError as e:
        tracer.event("intake.error", {"error": str(e)}, level="ERROR")
        raise HTTPException(status_code=400, detail=str(e)) from e
    tracer.event("intake.success", {"title": ctx.title})
    return ctx.model_dump()


class CouncilRunRequest(BaseModel):
    session_id: str
    user_prompt: str
    project_name: str = "council_project"
    blueprint_version: int = 1
    context_object: dict | None = None
    director_input: str = ""


class CouncilRunResponse(BaseModel):
    session_id: str
    phase: str
    gap_card: dict | None = None
    blueprint_markdown: str | None = None
    scope_result: dict | None = None
    token_summary: dict | None = None
    error: str | None = None


@app.post("/council/run", response_model=CouncilRunResponse, include_in_schema=False)
async def run_full_council(body: CouncilRunRequest):
    """Run the full Council workflow with LangGraph orchestration and token accounting."""
    tracer.event("council.run.start", {"session_id": body.session_id})

    try:
        result = await run_council(
            session_id=body.session_id,
            user_prompt=body.user_prompt,
            project_name=body.project_name,
            blueprint_version=body.blueprint_version,
            context_object=body.context_object,
            director_input=body.director_input,
            tracer=tracer,
        )
        acct = get_accountant(body.session_id)
        token_summary = acct.summary()

        tracer.event(
            "council.run.complete",
            {"session_id": body.session_id, "phase": result.get("phase")},
        )

        return CouncilRunResponse(
            session_id=body.session_id,
            phase=result.get("phase", "unknown"),
            gap_card=result.get("gap_card"),
            blueprint_markdown=result.get("blueprint"),
            scope_result=result.get("scope_result").model_dump()
            if result.get("scope_result")
            else None,
            token_summary=token_summary,
            error=result.get("error"),
        )
    except Exception as e:
        tracer.event(
            "council.run.error",
            {"session_id": body.session_id, "error": str(e)},
            level="ERROR",
        )
        return CouncilRunResponse(
            session_id=body.session_id,
            phase="error",
            error=str(e),
        )


@app.post("/skill-loom/run", response_model=SkillLoomRunResponse)
async def skill_loom_run(body: SkillLoomRunRequest):
    """
    Skill-Loom: single-thread functional pipeline (Fox -> Apex -> Anchor -> UserZero -> Protocol Scout)
    plus post-blueprint utility-based prompt refactor for weak skills.
    """
    tracer.event("skill_loom.run.start", {"session_id": body.session_id})
    try:
        out = await run_skill_loom(
            session_id=body.session_id,
            user_prompt=body.user_prompt,
            project_name=body.project_name,
            blueprint_version=body.blueprint_version,
            tracer=tracer,
            context_object=body.context_object,
            mode=body.mode,
            run_skill_optimization=body.run_skill_optimization,
            run_scope_mirror=body.run_scope_mirror,
        )
    except Exception as e:
        tracer.council_core(
            "skill_loom.run.error",
            extra={"session_id": body.session_id, "error": str(e)},
            level="ERROR",
        )
        raise HTTPException(status_code=500, detail=str(e)) from e

    tracer.event("skill_loom.run.complete", {"session_id": body.session_id})
    return SkillLoomRunResponse.model_validate(out)


@app.post("/mirror/fox/evolve", response_model=FoxMirrorEvolveResponse, include_in_schema=False)
async def mirror_fox_evolve(body: FoxMirrorEvolveRequest):
    tracer.event("fox_mirror.evolve.start", {"session_id": body.session_id})
    try:
        out = await run_fox_mirror(
            session_id=body.session_id,
            blueprint_markdown=body.blueprint_markdown,
            tracer=tracer,
        )
    except Exception as e:
        tracer.council_core(
            "fox_mirror.evolve.error",
            extra={"session_id": body.session_id, "error": str(e)},
            level="ERROR",
        )
        raise HTTPException(status_code=500, detail=str(e)) from e

    tracer.event("fox_mirror.evolve.complete", {"session_id": body.session_id, "updated": out.get("updated")})
    return FoxMirrorEvolveResponse.model_validate(out)


@app.get("/council/accountant/{session_id}")
async def get_token_accountant(session_id: str):
    """Get token accounting summary for a session."""
    acct = get_accountant(session_id)
    return acct.summary()


class ReasoningEntryRequest(BaseModel):
    session_id: str
    agent_id: str
    reasoning: str
    phase: str
    metadata: dict | None = None


class ReasoningQueryRequest(BaseModel):
    query: str
    agent_id: str | None = None
    phase: str | None = None
    top_k: int = 5


@app.post("/memory/reasoning")
async def add_reasoning(body: ReasoningEntryRequest):
    """Add a reasoning entry to the ReasoningBank."""
    from app.services.memory_bank import get_reasoning_bank

    bank = get_reasoning_bank()
    bank.add_reasoning(
        session_id=body.session_id,
        agent_id=body.agent_id,
        reasoning=body.reasoning,
        phase=body.phase,
        metadata=body.metadata,
    )
    return {"ok": True}


@app.get("/memory/build-history")
async def get_build_history(limit: int = 10):
    """Get recent build sessions from the ReasoningBank."""
    from app.services.memory_bank import get_reasoning_bank

    bank = get_reasoning_bank()
    return bank.get_build_history(limit=limit)


@app.post("/memory/retrieve")
async def retrieve_similar(body: ReasoningQueryRequest):
    """Retrieve similar reasoning entries using vector similarity."""
    from app.services.memory_bank import get_reasoning_bank

    bank = get_reasoning_bank()
    results = bank.retrieve_similar(
        query=body.query,
        agent_id=body.agent_id,
        phase=body.phase,
        top_k=body.top_k,
    )
    return {"results": results}


@app.get("/memory/vibes/{agent_id}")
async def get_agent_vibes(agent_id: str):
    """Get stored vibes for an agent."""
    from app.services.memory_bank import get_reasoning_bank

    bank = get_reasoning_bank()
    return bank.get_agent_vibes(agent_id)


class SetVibesRequest(BaseModel):
    agent_id: str
    vibes: dict


@app.post("/memory/vibes")
async def set_agent_vibes(body: SetVibesRequest):
    """Set vibes for an agent."""
    from app.services.memory_bank import get_reasoning_bank

    bank = get_reasoning_bank()
    bank.set_agent_vibes(body.agent_id, body.vibes)
    return {"ok": True}


_static_dir = settings.project_root / "static"
if _static_dir.is_dir():
    app.mount(
        "/static",
        StaticFiles(directory=str(_static_dir.resolve())),
        name="council_static",
    )
