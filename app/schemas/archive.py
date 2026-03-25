from typing import Any

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: str
    content: str
    meta: dict[str, Any] | None = None


class BlueprintArchiveRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    blueprint: dict[str, Any]
    meta: dict[str, Any] | None = None


class ChatArchiveRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    messages: list[ChatMessage]
