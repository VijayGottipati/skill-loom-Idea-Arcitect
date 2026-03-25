from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AgentDNA(Base):
    __tablename__ = "dna_vault"

    agent_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    persona_trait: Mapped[str] = mapped_column(Text, nullable=False)
    ideology: Mapped[str] = mapped_column(Text, nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    xp: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
