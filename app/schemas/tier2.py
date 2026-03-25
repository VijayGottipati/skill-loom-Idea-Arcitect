from typing import Any

from pydantic import BaseModel, Field


class GapCardInput(BaseModel):
    Concept_Name: str = ""
    Core_Innovation: str = ""
    Technical_Moat: str = ""
    Primary_Risk: str = ""


class Tier2RunRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    project_name: str = Field(..., min_length=1)
    user_prompt: str = Field("", description="Original mission prompt for context.")
    gap_card: dict[str, Any]
    blueprint_version: int = Field(1, ge=1)


class Tier2RunResponse(BaseModel):
    pause_id: str
    session_id: str
    current_draft: str
    message: str = "Submit Director input to POST /tier2/director"


class Tier2DirectorRequest(BaseModel):
    pause_id: str = Field(..., min_length=1)
    director_input: str = Field(
        "",
        description="Empty or ENTER equivalent: proceed. 'OVERRIDE: ...' to pivot before CEO.",
    )
    run_scope_mirror: bool = True


class Tier2DirectorResponse(BaseModel):
    ok: bool
    project_blueprint_path: str
    archive_dir: str
    scope_mirror: dict[str, Any] | None = None
    message: str = ""
