from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    data_dir: Path = Path("data")
    sqlite_path: Path = Path("agents/dna_vault.sqlite")
    build_history_dir: Path = Path(".build_history")
    logs_dir: Path = Path("logs")

    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    tavily_api_key: str | None = None
    # Tavily: "basic" works on free tier; "advanced" may return 400 without a paid plan
    tavily_search_depth: str = "basic"
    # API hard limit (chars); longer queries get clipped to avoid HTTP 400
    tavily_max_query_chars: int = 400
    # Text LLM: "ollama" (default, local) or "gemini" (cloud; requires GEMINI_API_KEY)
    llm_provider: str = "ollama"
    ollama_base_url: str = "http://127.0.0.1:11434"
    # Per-request HTTP timeout for Ollama (local models can be slow; parallel calls queue and need headroom)
    ollama_chat_timeout_sec: float = 720.0
    # Tier 2 CEO markdown is one large generation; allow extra headroom (CPU models often exceed JSON-call time)
    ollama_ceo_blueprint_timeout_sec: float = 2400.0
    # Used for SCOPE drift when llm_provider=ollama (`ollama pull nomic-embed-text`)
    ollama_embedding_model: str = "nomic-embed-text"
    # Vision PDF/image intake when llm_provider=ollama (`ollama pull llava` or similar)
    ollama_vision_model: str = "llava"
    vision_model_gemini: str = "gemini-2.0-flash"
    vision_model_openai: str = "gpt-4o"
    tier1_model: str = "phi3.5"
    mirror_model: str = "phi3.5"
    embedding_model: str = "models/text-embedding-004"
    scope_drift_threshold: float = 0.7
    project_root: Path = Path(".")
    exa_api_key: str | None = None
    tier2_model: str = "phi3.5"

    # Skill-Loom (single-thread functional pipeline) utility threshold.
    # Lower = more aggressive prompt refactors; higher = more conservative.
    skill_loom_utility_threshold: float = 0.05


settings = Settings()
