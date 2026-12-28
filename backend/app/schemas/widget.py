from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.widget import MAX_ALLOWED_ORIGINS, MAX_ORIGIN_CHARS, normalize_origins

# Widget keys are secrets.token_urlsafe(24): 32 URL-safe characters. Anything longer or
# with other characters can't be a key, so it's refused before a database lookup.
WIDGET_KEY_PATTERN = r"^[A-Za-z0-9_-]{16,64}$"


class WidgetConfigOut(BaseModel):
    """Public: what the widget page and the frame-ancestors header need."""

    store_name: str
    tenant_slug: str
    allowed_origins: list[str]


class GuestSessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    widget_key: str = Field(pattern=WIDGET_KEY_PATTERN)


class GuestSessionOut(BaseModel):
    token: str
    expires_in: int
    store_name: str
    tenant_slug: str


class WidgetSettingsOut(BaseModel):
    widget_key: str
    allowed_origins: list[str]
    max_origins: int = MAX_ALLOWED_ORIGINS


class WidgetSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_origins: list[str] = Field(max_length=MAX_ALLOWED_ORIGINS * 2)

    @field_validator("allowed_origins")
    @classmethod
    def valid_origins(cls, value: list[str]) -> list[str]:
        if any(len(item) > MAX_ORIGIN_CHARS * 2 for item in value):
            raise ValueError(f"Origins can be at most {MAX_ORIGIN_CHARS} characters")
        return normalize_origins(value)
