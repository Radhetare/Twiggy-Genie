"""Application settings loaded from environment variables / .env."""

from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
_PLACEHOLDER_JWT_SECRETS = frozenset({"change-me-to-a-long-random-secret"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(REPO_ROOT / ".env"), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "sqlite:///./dev.db"
    test_database_url: str | None = None

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440
    eval_jwt_expire_minutes: int = 120
    session_idle_seconds: int = 120
    eval_api_key: str | None = None
    allow_eval_chat: bool = False
    rate_limit_enabled: bool = True
    enable_order_simulator: bool = True
    cookie_secure: bool = False
    mcp_enable_dns_rebinding_protection: bool = False
    mcp_allowed_hosts: str = "localhost,127.0.0.1,localhost:8000,127.0.0.1:8000"

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]

    @field_validator("jwt_secret")
    @classmethod
    def _validate_jwt_secret(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or cleaned in _PLACEHOLDER_JWT_SECRETS:
            raise ValueError("JWT_SECRET must be set to a non-placeholder secret value")
        return cleaned

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str | None = None
    groq_model: str = "openai/gpt-oss-120b"

    high_value_threshold: int = 2000
    confirmation_ttl_seconds: int = 600

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    dataset_dir: Path = REPO_ROOT / "Dataset"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
