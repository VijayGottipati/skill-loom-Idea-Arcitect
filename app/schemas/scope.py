from pydantic import BaseModel, Field


class EvolutionReportLine(BaseModel):
    agent_id: str
    version_before: int
    version_after: int
    major_lesson: str
    updated: bool
    drift_rejected: bool = False
    ideology_before: str | None = None
    ideology_after: str | None = None


class ScopeEvolveRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    blueprint_markdown: str | None = Field(
        None,
        description="If omitted, reads PROJECT_BLUEPRINT.md from project root.",
    )


class BlueprintFinalizeRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    blueprint_markdown: str = Field(..., min_length=1)
    run_scope_mirror: bool = Field(
        True,
        description="Run SCOPE Mirror evolution in the background after saving PROJECT_BLUEPRINT.md.",
    )


class ScopeEvolveResponse(BaseModel):
    session_id: str
    blueprint_source: str
    tier1_log_found: bool
    reports: list[EvolutionReportLine]
    message: str = ""
