import uuid
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from app.core.roles import Role
from app.core.text import reject_control_chars

SLUG_PATTERN = r"^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$"

LowerTrimmed = StringConstraints(strip_whitespace=True, to_lower=True)
NoControl = AfterValidator(reject_control_chars)
Slug = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=SLUG_PATTERN)]
Password = Annotated[str, Field(min_length=12, max_length=128)]
Email = Annotated[EmailStr, AfterValidator(lambda value: value.lower())]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RegisterTenantRequest(StrictModel):
    tenant_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=255), NoControl
    ]
    tenant_slug: Slug
    email: Email
    password: Password


class RegisterRequest(StrictModel):
    tenant_slug: Slug
    email: Email
    password: Password


class LoginRequest(StrictModel):
    tenant_slug: Annotated[str, LowerTrimmed, StringConstraints(max_length=50), NoControl]
    email: Annotated[str, LowerTrimmed, StringConstraints(max_length=255), NoControl]
    password: Annotated[str, Field(min_length=1, max_length=128)]


class CreateAgentRequest(StrictModel):
    email: Email
    password: Password


class TenantOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    role: Role
    tenant: TenantOut


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


class AgentOut(BaseModel):
    id: uuid.UUID
    email: str
    role: Role
