from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "SupportDesk AI"
    app_env: str = "development"
    log_level: str = "INFO"

    database_url: str
    test_database_url: str | None = None
    redis_url: str
    test_redis_url: str | None = None
    celery_broker_url: str
    celery_result_backend: str

    secret_key: SecretStr
    cors_origins: str = "http://localhost:3000"
    embedding_dimension: int = 1536

    access_token_ttl_seconds: int = 15 * 60
    refresh_token_ttl_seconds: int = 14 * 24 * 60 * 60
    refresh_cookie_name: str = "sd_refresh"
    refresh_cookie_path: str = "/api/auth"
    refresh_cookie_secure: bool = True

    login_max_failures: int = 5
    login_ip_max_attempts: int = 30
    login_window_seconds: int = 15 * 60

    tenant_signup_enabled: bool = True

    llm_base_url: str | None = None
    llm_api_key: SecretStr | None = None
    llm_model: str | None = None

    seed_demo_password: SecretStr | None = None

    @field_validator("secret_key")
    @classmethod
    def secret_key_is_long_enough(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("SECRET_KEY must be at least 32 characters")
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
