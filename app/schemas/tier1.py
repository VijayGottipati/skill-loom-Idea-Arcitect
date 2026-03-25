from pydantic import BaseModel, Field


class SolutionRef(BaseModel):
    title: str
    url: str
    snippet: str = ""


class ProtocolScoutResult(BaseModel):
    top_solutions: list[SolutionRef] = Field(
        ..., description="Top 3 existing solutions from search"
    )
    forbidden_features: list[str] = Field(
        ..., description="Features to avoid (negation constraint)"
    )


class Citation(BaseModel):
    url: str
    title: str = ""
    snippet: str = ""


class BlindPitch(BaseModel):
    agent_id: str
    persona_trait: str
    ideology_snapshot: str
    pitch: str
    confidence_score: int = Field(..., ge=0, le=100)
    citations: list[Citation] = Field(..., min_length=2)


class AnchorConfmadRound(BaseModel):
    steel_man_summary: str
    leading_agent_id: str
    fatal_flaw: str
    reasoning: str


class Rebuttal(BaseModel):
    agent_id: str
    rebuttal: str


class GapCard(BaseModel):
    Concept_Name: str
    Core_Innovation: str
    Technical_Moat: str
    Primary_Risk: str


class Tier1RunRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_prompt: str = Field(..., min_length=1)


class Tier1RunResponse(BaseModel):
    session_id: str
    protocol_scout: ProtocolScoutResult
    blind_pitches: list[BlindPitch]
    confmad: AnchorConfmadRound
    rebuttals: list[Rebuttal]
    gap_card: GapCard
    transcript_log: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
