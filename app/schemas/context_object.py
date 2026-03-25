from pydantic import BaseModel, Field


class ContextObject(BaseModel):
    """Structured context extracted from PDF/image for downstream agents."""

    title: str = Field(..., description="Short title for the document or image")
    summary: str = Field(..., description="Executive summary")
    key_points: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list, description="Named entities, products, people")
    technical_terms: list[str] = Field(default_factory=list)
    suggested_questions: list[str] = Field(
        default_factory=list,
        description="Questions the council should resolve based on this input",
    )
    raw_extraction_notes: str | None = Field(None, description="Model notes, uncertainty, OCR caveats")
    source_mime: str
    page_count: int | None = None
