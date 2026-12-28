from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_network
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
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

    upload_dir: Path = Path("uploads")
    embedding_provider: Literal["sentence-transformers", "fake"] = "sentence-transformers"
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embedding_model_revision: str | None = None

    access_token_ttl_seconds: int = 15 * 60
    refresh_token_ttl_seconds: int = 14 * 24 * 60 * 60
    refresh_cookie_name: str = "sd_refresh"
    refresh_cookie_path: str = "/api/auth"
    refresh_cookie_secure: bool = True

    login_max_failures: int = 5
    login_ip_max_attempts: int = 30
    login_window_seconds: int = 15 * 60

    tenant_signup_enabled: bool = True

    llm_provider: Literal["openai", "mock"] = "mock"
    llm_base_url: str | None = None
    llm_api_key: SecretStr | None = None
    llm_model: str | None = None
    llm_fallback_model: str | None = None
    llm_fallback_base_url: str | None = None
    llm_fallback_api_key: SecretStr | None = None
    llm_connect_timeout_seconds: float = 5
    llm_first_token_timeout_seconds: float = 20
    llm_idle_timeout_seconds: float = 20
    llm_total_timeout_seconds: float = 90
    llm_max_retries: int = 2
    llm_max_output_tokens: int = 700
    llm_temperature: float = 0.2
    # Pause between the mock provider's words, so streaming is visible in local runs.
    llm_mock_token_delay_seconds: float = 0.03

    chat_max_messages_per_window: int = 20
    chat_window_seconds: int = 5 * 60

    # Estimated cost on the admin dashboard, in paise per million tokens. Unset: no estimate.
    llm_input_price_paise_per_million: int | None = Field(None, ge=0)
    llm_output_price_paise_per_million: int | None = Field(None, ge=0)

    # Peers whose X-Forwarded-For is believed (comma-separated IPs or CIDRs). Empty: the
    # connecting address is the client, whatever the header says.
    trusted_proxy_ips: str = ""

    # Embeddable widget. Guests (not signed in) get policy answers only.
    widget_session_ttl_seconds: int = Field(2 * 60 * 60, gt=0)
    widget_sessions_per_ip: int = Field(20, gt=0)
    widget_session_window_seconds: int = Field(60 * 60, gt=0)
    widget_guest_messages_per_ip: int = Field(10, gt=0)
    widget_guest_messages_per_tenant: int = Field(200, gt=0)
    widget_guest_window_seconds: int = Field(5 * 60, gt=0)
    # Tokens all guests of one store may use per day (India time); 0 turns guest chat off.
    widget_guest_daily_token_budget: int = Field(200_000, ge=0)

    seed_demo_password: SecretStr | None = None

    @field_validator("secret_key")
    @classmethod
    def secret_key_is_long_enough(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("SECRET_KEY must be at least 32 characters")
        return value

    @field_validator("upload_dir")
    @classmethod
    def upload_dir_is_absolute(cls, value: Path) -> Path:
        # API and worker run from different directories; anchor relative paths at the repo root.
        return value if value.is_absolute() else ROOT_DIR / value

    @field_validator(
        "embedding_model_revision",
        "llm_base_url",
        "llm_api_key",
        "llm_model",
        "llm_fallback_model",
        "llm_fallback_base_url",
        "llm_fallback_api_key",
        "llm_input_price_paise_per_million",
        "llm_output_price_paise_per_million",
        mode="before",
    )
    @classmethod
    def blank_means_unset(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def fake_embeddings_not_in_production(self) -> "Settings":
        if self.app_env == "production" and self.embedding_provider == "fake":
            raise ValueError("EMBEDDING_PROVIDER=fake is for tests and local runs only")
        return self

    @model_validator(mode="after")
    def llm_is_configured(self) -> "Settings":
        if self.llm_provider == "mock":
            if self.app_env == "production":
                raise ValueError("LLM_PROVIDER=mock is for tests and local runs only")
        elif not (self.llm_base_url and self.llm_model):
            raise ValueError("LLM_PROVIDER=openai needs LLM_BASE_URL and LLM_MODEL")
        return self

    @field_validator("trusted_proxy_ips")
    @classmethod
    def trusted_proxies_parse(cls, value: str) -> str:
        for part in value.split(","):
            if part.strip():
                ip_network(part.strip(), strict=False)
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def trusted_proxy_networks(self) -> list[IPv4Network | IPv6Network]:
        return [
            ip_network(part.strip(), strict=False)
            for part in self.trusted_proxy_ips.split(",")
            if part.strip()
        ]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
