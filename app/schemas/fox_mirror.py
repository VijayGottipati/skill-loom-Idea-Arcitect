from pydantic import BaseModel, Field


class FoxMirrorEvolveRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    # If omitted, reads `PROJECT_BLUEPRINT.md` from project root.
    blueprint_markdown: str | None = None


class FoxMirrorEvolveResponse(BaseModel):
    session_id: str
    blueprint_source: str
    updated: bool
    drift_rejected: bool
    lesson: str = ""
    version_before: int
    version_after: int
    ideology_before: str
    ideology_after: str
    cosine_similarity: float | None = None

