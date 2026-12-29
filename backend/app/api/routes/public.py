from fastapi import APIRouter, Response

from app.api.deps import AppSettings
from app.schemas.public import PublicConfigOut
from app.services import demo

router = APIRouter(tags=["public"])


@router.get("/public-config", response_model=PublicConfigOut)
async def public_config(settings: AppSettings, response: Response) -> PublicConfigOut:
    """What the sign-in pages and the demo banner need. Outside demo mode it carries no
    accounts and no password."""
    response.headers["Cache-Control"] = "public, max-age=60"
    return demo.public_config(settings)
