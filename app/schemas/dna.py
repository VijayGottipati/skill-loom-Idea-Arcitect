from pydantic import BaseModel, ConfigDict, Field


class AgentDNARead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    agent_id: str
    persona_trait: str
    ideology: str
    version: int
    xp: int


class AgentDNAUpdate(BaseModel):
    ideology: str | None = None
    version: int | None = None
    xp: int | None = None


class AgentDNACreate(BaseModel):
    agent_id: str = Field(..., max_length=128)
    persona_trait: str
    ideology: str = ""
    version: int = 1
    xp: int = 0
