"""Single source of configuration. Every value can be overridden through `.env`."""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", env_ignore_empty=True)

    # --- LLM (LiteLLM names). Main: planner, analyst, writer. Fast: note extraction, critic. ---
    main_model: str = "gemini/gemma-4-31b-it"
    fast_model: str = "gemini/gemma-4-26b-a4b-it"
    # After repeated 5xx errors on one model, use the other one. Counted and shown in the report.
    model_fallback: bool = True
    llm_temperature: float = 0.0
    llm_timeout_s: float = 120.0
    # Includes the hidden reasoning tokens. Gemma rejects `reasoning_effort`, so it is never sent.
    llm_max_output_tokens: int = 8000
    # Free-tier limits, per model. Tokens are input tokens; kept under the real 16K for safety.
    llm_rpm: int = 28
    llm_tpm: int = 15_000
    llm_rpd: int = 14_000
    max_prompt_tokens: int = 12_000
    gemini_api_key: SecretStr | None = None

    # --- Tools ---
    tavily_api_key: SecretStr | None = None
    search_results: int = 6
    pages_per_question: int = 3
    page_chars: int = 7000  # the relevant passages of a page that reach a prompt
    fetch_timeout_s: float = 20.0
    fetch_max_bytes: int = 8_000_000
    domain_delay_s: float = 1.0
    user_agent: str = "MarketResearchAgents/0.1 (research bot; respects robots.txt)"
    sandbox_timeout_s: float = 10.0
    sandbox_memory_mb: int = 512
    # Optional: the Agentic RAG API, to also search documents uploaded there.
    rag_api_url: str = ""
    rag_api_key: SecretStr | None = None

    # --- Run limits ---
    max_questions: int = 7
    research_concurrency: int = 3
    max_critic_rounds: int = 2
    max_steps: int = 40
    max_searches: int = 40
    token_budget: int = 300_000
    node_timeout_s: float = 600.0  # without the time spent waiting for the free-tier quota
    total_timeout_s: float = 3600.0  # without the time spent waiting for the approval
    stale_after_years: int = 4

    # --- Storage ---
    cache_dir: Path = ROOT / ".cache"
    data_dir: Path = ROOT / "data"

    # --- Observability (optional) ---
    langfuse_host: str = "http://127.0.0.1:3001"
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None

    @field_validator("*", mode="before")
    @classmethod
    def strip_whitespace(cls, value: object) -> object:
        """A stray space in an API key makes HTTP libraries raise errors that quote the key."""
        return value.strip() if isinstance(value, str) else value


@lru_cache
def get_settings() -> Settings:
    return Settings()
