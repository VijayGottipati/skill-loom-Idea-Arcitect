from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SkillLoomRunRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_prompt: str = Field(..., min_length=1)
    project_name: str = Field("skill_loom_project", min_length=1)
    blueprint_version: int = Field(1, ge=1)
    # "full" runs all skills with LLM + search (may take time).
    # "preview" skips external calls and returns a fast placeholder blueprint
    # so the frontend/backend wiring can be validated.
    # Default to preview so the UI can validate wiring quickly even if
    # older frontend code doesn't send `mode`.
    mode: str = Field("preview", description="full | preview")
    # If true, run the post-blueprint utility + prompt-refactor loop.
    run_skill_optimization: bool = Field(True)
    # If true, also run the existing SCOPE evolution in the background.
    # (Your idea's optimization loop is implemented regardless.)
    run_scope_mirror: bool = Field(False)
    context_object: dict[str, Any] | None = None


class SkillLoomOptimizationReport(BaseModel):
    skill_name: str
    utility_score: float
    success_score: float
    latency_seconds: float
    cost_proxy_tokens: int
    weak: bool
    updated: bool
    drift_rejected: bool
    previous_version: int | None = None
    new_version: int | None = None
    reason: str = ""


class SkillLoomRunResponse(BaseModel):
    session_id: str
    phase: str = "complete"
    project_blueprint_path: str
    archive_dir: str
    blueprint_markdown: str
    optimization: list[SkillLoomOptimizationReport] = Field(default_factory=list)
    # Background SCOPE evolution result (only if run_scope_mirror was true and completed inline).
    scope_result: dict[str, Any] | None = None

