"""Application settings, loaded from environment variables and .env."""

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- required secrets ---
    supabase_url: str
    supabase_service_key: str
    openrouter_api_key: str
    admin_key: str

    # --- models ---
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    llm_model: str = "openrouter/free"
    llm_fallbacks: str = ""  # comma-separated model IDs tried in order after llm_model
    llm_timeout_s: float = 45.0  # per LLM request
    llm_total_timeout_s: float = 90.0  # across all fallbacks for one call

    # --- optional loaders ---
    github_token: str | None = None
    notion_token: str | None = None

    # --- service behaviour ---
    environment: str = "development"  # set to "production" to hide /docs
    allowed_origins: str = "http://localhost:3000"  # comma-separated CORS origins
    client_ip_header: str = ""  # trusted proxy header, e.g. "fly-client-ip"; empty = socket IP
    rate_limit_per_min: int = 20
    daily_llm_budget: int = 40  # real LLM API calls per UTC day
    max_concurrent_queries: int = 4
    queue_wait_s: float = 5.0  # how long a request waits for a free slot before a 503
    public_agent_enabled: bool = False  # agent mode costs 3-7 LLM calls per question

    @field_validator("admin_key")
    @classmethod
    def admin_key_long_enough(cls, v: str) -> str:
        if len(v) < 24:
            raise ValueError("ADMIN_KEY must be at least 24 characters")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
