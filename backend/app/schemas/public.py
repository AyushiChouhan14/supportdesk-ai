from pydantic import BaseModel

from app.core.roles import Role


class DemoAccountOut(BaseModel):
    store_name: str
    store_slug: str
    email: str
    role: Role


class PublicConfigOut(BaseModel):
    demo_mode: bool
    store_signup: bool
    customer_signup: bool
    # Demo mode only: the seeded logins everyone shares, shown on the sign-in page.
    demo_accounts: list[DemoAccountOut] = []
    demo_password: str | None = None
