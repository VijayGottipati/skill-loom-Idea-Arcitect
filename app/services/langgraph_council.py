from __future__ import annotations

from typing import Any, Literal

from langgraph.graph import END, StateGraph
from langchain_core.runnables import RunnableConfig
from langgraph.types import RunnableConfig

from app.schemas.scope import ScopeEvolveResponse
from app.services.tier1_arena import run_tier1_arena, Tier1ArenaError
from app.services.tier2_scaling import (
    Tier2Error,
    tier2_director_continue,
    tier2_run_pause,
)
from app.services.token_accountant import (
    archive_accountant,
    get_accountant,
)
from app.services.local_tracer import LocalTracer


class CouncilState(dict):
    session_id: str
    user_prompt: str
    project_name: str
    blueprint_version: int
    context_object: dict | None
    tier1_result: dict | None
    gap_card: dict | None
    pause_id: str | None
    director_input: str
    blueprint: str | None
    scope_result: ScopeEvolveResponse | None
    error: str | None
    phase: Literal[
        "intake", "tier1", "tier2_pause", "tier2_director", "scope", "complete", "error"
    ]


async def _intake_node(state: CouncilState, config: RunnableConfig) -> CouncilState:
    tracer = config.get("configurable", {}).get("tracer", LocalTracer())
    tracer.event("council.intake.start", {"session_id": state["session_id"]})
    return {"phase": "tier1"}


async def _tier1_node(state: CouncilState, config: RunnableConfig) -> CouncilState:
    tracer = config.get("configurable", {}).get("tracer", LocalTracer())
    accountant = config.get("configurable", {}).get("accountant", get_accountant(state["session_id"]))

    tracer.event("council.tier1.start", {"session_id": state["session_id"]})

    try:
        result = await run_tier1_arena(
            state["session_id"], state["user_prompt"], tracer
        )
        total_prompt = result.get("prompt_tokens", 0)
        total_completion = result.get("completion_tokens", 0)
        if total_prompt or total_completion:
            accountant.record_api_call(
                "tier1",
                prompt_tokens=total_prompt,
                completion_tokens=total_completion,
            )

        gap = result.get("gap_card", {})
        if gap:
            accountant.record_innovation(
                novelty=0.7,
                forbidden_deviation=0.8,
                synthesis=0.75,
            )

        tracer.event("council.tier1.complete", {"session_id": state["session_id"]})
        return {
            "phase": "tier2_pause",
            "tier1_result": result,
            "gap_card": gap,
        }
    except Tier1ArenaError as e:
        tracer.event(
            "council.tier1.error",
            {"session_id": state["session_id"], "error": str(e)},
            level="ERROR",
        )
        return {"phase": "error", "error": str(e)}


async def _tier2_pause_node(state: CouncilState, config: RunnableConfig) -> CouncilState:
    tracer = config.get("configurable", {}).get("tracer", LocalTracer())
    accountant = config.get("configurable", {}).get("accountant", get_accountant(state["session_id"]))

    tracer.event("council.tier2.start", {"session_id": state["session_id"]})

    try:
        result = await tier2_run_pause(
            state["session_id"],
            state["project_name"],
            state["blueprint_version"],
            state["gap_card"],
            state.get("user_prompt", ""),
            tracer,
        )
        accountant.record_api_call("tier2")

        tracer.event(
            "council.tier2.pause",
            {"session_id": state["session_id"], "pause_id": result.get("pause_id")},
        )
        return {
            "phase": "tier2_director",
            "pause_id": result.get("pause_id"),
        }
    except Tier2Error as e:
        tracer.event(
            "council.tier2.error",
            {"session_id": state["session_id"], "error": str(e)},
            level="ERROR",
        )
        return {"phase": "error", "error": str(e)}


async def _tier2_director_node(state: CouncilState, config: RunnableConfig) -> CouncilState:
    tracer = config.get("configurable", {}).get("tracer", LocalTracer())
    accountant = config.get("configurable", {}).get("accountant", get_accountant(state["session_id"]))

    if not state.get("pause_id"):
        return {"phase": "tier2_pause"}

    tracer.event(
        "council.tier2.director",
        {"session_id": state["session_id"], "pause_id": state["pause_id"]},
    )

    try:
        result = await tier2_director_continue(
            state["pause_id"],
            state.get("director_input", ""),
            tracer,
        )

        accountant.record_innovation(
            novelty=0.8,
            forbidden_deviation=0.85,
            synthesis=0.9,
        )

        tracer.event("council.tier2.complete", {"session_id": state["session_id"]})
        return {
            "phase": "scope",
            "blueprint": result.get("blueprint_markdown"),
        }
    except Tier2Error as e:
        tracer.event(
            "council.tier2.director.error",
            {"session_id": state["session_id"], "error": str(e)},
            level="ERROR",
        )
        return {"phase": "error", "error": str(e)}


async def _scope_node(state: CouncilState, config: RunnableConfig) -> CouncilState:
    tracer = config.get("configurable", {}).get("tracer", LocalTracer())
    accountant = config.get("configurable", {}).get("accountant", get_accountant(state["session_id"]))

    if not state.get("blueprint"):
        return {"phase": "complete"}

    tracer.event("council.scope.start", {"session_id": state["session_id"]})

    try:
        from app.services.mirror_service import run_scope_mirror

        result = await run_scope_mirror(state["session_id"], state["blueprint"], tracer)

        if result and hasattr(result, "reports"):
            updated = sum(1 for r in result.reports if r.updated)
            accountant.record_innovation(
                novelty=0.9,
                forbidden_deviation=0.9,
                synthesis=updated / max(len(result.reports), 1),
            )

        tracer.event("council.scope.complete", {"session_id": state["session_id"]})
        return {
            "phase": "complete",
            "scope_result": result,
        }
    except Exception as e:
        tracer.event(
            "council.scope.error",
            {"session_id": state["session_id"], "error": str(e)},
            level="ERROR",
        )
        return {"phase": "complete", "scope_result": None}


def _build_council_graph():
    workflow = StateGraph(CouncilState)

    workflow.add_node("intake", _intake_node)
    workflow.add_node("tier1", _tier1_node)
    workflow.add_node("tier2_pause", _tier2_pause_node)
    workflow.add_node("tier2_director", _tier2_director_node)
    workflow.add_node("scope", _scope_node)

    workflow.set_entry_point("intake")
    workflow.add_edge("intake", "tier1")
    workflow.add_edge("tier1", "tier2_pause")
    workflow.add_edge("tier2_pause", "tier2_director")
    workflow.add_edge("tier2_director", "scope")
    workflow.add_edge("scope", END)

    return workflow.compile()


_council_graph = _build_council_graph()


async def run_council(
    session_id: str,
    user_prompt: str,
    project_name: str = "council_project",
    blueprint_version: int = 1,
    context_object: dict | None = None,
    director_input: str = "",
    tracer: LocalTracer | None = None,
) -> CouncilState:
    if tracer is None:
        tracer = LocalTracer()

    accountant = get_accountant(session_id)

    initial_state = {
        "session_id": session_id,
        "user_prompt": user_prompt,
        "project_name": project_name,
        "blueprint_version": blueprint_version,
        "context_object": context_object,
        "director_input": director_input,
        "phase": "intake",
    }

    try:
        final_state = await _council_graph.ainvoke(
            initial_state,
            config={"configurable": {"tracer": tracer, "accountant": accountant}},
        )
    except Exception as e:
        tracer.event(
            "council.run.error",
            {"session_id": session_id, "error": str(e)},
            level="ERROR",
        )
        return {"phase": "error", "error": str(e), "session_id": session_id}

    archive_path = archive_accountant(session_id)
    if archive_path:
        tracer.event(
            "council.token_archive",
            {"session_id": session_id, "path": str(archive_path)},
        )

    return final_state
