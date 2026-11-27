"""Application settings, loaded from environment variables and `.env`."""

from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from typing import Literal
from urllib.parse import parse_qsl, unquote, urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REQUIRED_DB_ROLE = "research_app"
_MILLION = Decimal(1_000_000)


@dataclass(frozen=True, slots=True)
class ModelPricing:
    """USD per 1M tokens, with an optional higher tier for long prompts."""

    input_per_mtok: Decimal
    output_per_mtok: Decimal
    long_prompt_threshold: int | None = None
    long_input_per_mtok: Decimal | None = None
    long_output_per_mtok: Decimal | None = None

    def cost_usd(self, tokens_in: int, tokens_out: int) -> Decimal:
        """Cost of one uncached, non-batch request. Prompt caching is not priced here."""
        input_rate, output_rate = self.input_per_mtok, self.output_per_mtok
        if self.long_prompt_threshold is not None and tokens_in > self.long_prompt_threshold:
            input_rate = self.long_input_per_mtok or input_rate
            output_rate = self.long_output_per_mtok or output_rate
        return (tokens_in * input_rate + tokens_out * output_rate) / _MILLION


# Standard API list prices, checked on 2026-11-26. Add an entry before using a new model.
MODEL_PRICING: dict[str, ModelPricing] = {
    "claude-sonnet-5-5": ModelPricing(Decimal("2.00"), Decimal("10.00")),
    "claude-haiku-5-5": ModelPricing(
        Decimal("0.10"),
        Decimal("0.50"),
        long_prompt_threshold=100_000,
        long_input_per_mtok=Decimal("0.50"),
        long_output_per_mtok=Decimal("2.50"),
    ),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", case_sensitive=False, extra="ignore"
    )

    app_name: str = "Multi-Agent Research Team"
    environment: Literal["development", "staging", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    database_url: SecretStr
    db_pool_min_size: int = Field(2, ge=1)
    db_pool_max_size: int = Field(10, ge=1)
    db_command_timeout_seconds: float = Field(30.0, gt=0)

    jwt_secret_key: SecretStr
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_issuer: str = "research-team-api"
    jwt_access_token_expire_minutes: int = Field(60, ge=1)
    bcrypt_rounds: int = Field(12, ge=10, le=15)

    anthropic_api_key: SecretStr
    primary_model: str = "claude-sonnet-5-5"
    fallback_model: str = "claude-haiku-5-5"
    llm_max_tokens: int = Field(8192, ge=256, le=20_000)  # non-streaming calls
    llm_timeout_seconds: float = Field(120.0, gt=0)
    llm_retry_attempts: int = Field(3, ge=1)  # total attempts, including the first
    llm_retry_min_wait_seconds: float = Field(1.0, ge=0)
    llm_retry_max_wait_seconds: float = Field(20.0, ge=0)

    tavily_api_key: SecretStr
    tavily_max_results: int = Field(5, ge=1, le=20)
    http_timeout_seconds: float = Field(20.0, gt=0)
    url_fetch_max_bytes: int = Field(2_000_000, ge=1024)
    url_fetch_max_chars: int = Field(12_000, ge=500)

    default_budget_usd: Decimal = Field(Decimal("1.00"), gt=0)
    max_budget_usd: Decimal = Field(Decimal("10.00"), gt=0)
    default_max_steps: int = Field(60, ge=1)
    max_steps_limit: int = Field(200, ge=1)
    max_active_runs_per_user: int = Field(2, ge=1)  # per server process
    sse_heartbeat_seconds: float = Field(15.0, gt=0)
    researcher_concurrency: int = Field(4, ge=1, le=16)
    critic_pass_score: float = Field(8.0, ge=0, le=10)
    max_report_versions: int = Field(3, ge=1)

    @field_validator("database_url")
    @classmethod
    def _require_restricted_role(cls, value: SecretStr) -> SecretStr:
        parts = urlsplit(value.get_secret_value())
        if parts.scheme not in {"postgresql", "postgres"}:
            raise ValueError("DATABASE_URL must start with postgresql://")
        # Query parameters such as ?user=postgres would override the URL's user.
        if any(key == "user" for key, _ in parse_qsl(parts.query)):
            raise ValueError("DATABASE_URL must not set 'user' in the query string")
        if unquote(parts.username or "") != REQUIRED_DB_ROLE:
            raise ValueError(f"DATABASE_URL must connect as the '{REQUIRED_DB_ROLE}' role")
        return value

    @field_validator("jwt_secret_key")
    @classmethod
    def _require_strong_secret(cls, value: SecretStr) -> SecretStr:
        # RFC 7518: the HMAC key should be at least as long as the hash output.
        if len(value.get_secret_value().encode()) < 64:
            raise ValueError("JWT_SECRET_KEY must be at least 64 bytes")
        return value

    @field_validator("anthropic_api_key", "tavily_api_key")
    @classmethod
    def _require_non_empty(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("API key must not be empty")
        return value

    @model_validator(mode="after")
    def _check_consistency(self) -> "Settings":
        if self.db_pool_min_size > self.db_pool_max_size:
            raise ValueError("DB_POOL_MIN_SIZE cannot exceed DB_POOL_MAX_SIZE")
        if self.default_budget_usd > self.max_budget_usd:
            raise ValueError("DEFAULT_BUDGET_USD cannot exceed MAX_BUDGET_USD")
        if self.default_max_steps > self.max_steps_limit:
            raise ValueError("DEFAULT_MAX_STEPS cannot exceed MAX_STEPS_LIMIT")
        if self.llm_retry_min_wait_seconds > self.llm_retry_max_wait_seconds:
            raise ValueError("LLM_RETRY_MIN_WAIT_SECONDS cannot exceed the max wait")
        for model in (self.primary_model, self.fallback_model):
            if model not in MODEL_PRICING:
                raise ValueError(f"No pricing configured for model '{model}'")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
