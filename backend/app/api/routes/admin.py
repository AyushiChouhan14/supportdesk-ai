from datetime import date

from fastapi import APIRouter, Depends, Response, status

from app.api.deps import AdminUser, AppSettings, DbSession
from app.core.roles import Role
from app.schemas.auth import AgentOut, CreateAgentRequest
from app.schemas.metrics import MetricsOut
from app.schemas.widget import WidgetSettingsIn, WidgetSettingsOut
from app.services import auth, metrics, widget


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(_no_store)])


@router.get("/agents", response_model=list[AgentOut])
async def list_agents(admin: AdminUser, session: DbSession) -> list[AgentOut]:
    agents = await auth.list_agents(session, admin)
    return [AgentOut(id=agent.id, email=agent.email, role=Role(agent.role)) for agent in agents]


@router.post("/agents", response_model=AgentOut, status_code=status.HTTP_201_CREATED)
async def create_agent(
    body: CreateAgentRequest, admin: AdminUser, session: DbSession, settings: AppSettings
) -> AgentOut:
    agent = await auth.create_agent(session, settings, admin, body)
    return AgentOut(id=agent.id, email=agent.email, role=Role(agent.role))


@router.get("/metrics", response_model=MetricsOut)
async def get_metrics(
    admin: AdminUser,
    session: DbSession,
    settings: AppSettings,
    start: date | None = None,
    end: date | None = None,
) -> MetricsOut:
    """Store days in India time, both ends included. Defaults to the last 30 days."""
    return await metrics.get_metrics(session, settings, admin, start, end)


@router.get("/widget", response_model=WidgetSettingsOut)
async def get_widget(admin: AdminUser, session: DbSession) -> WidgetSettingsOut:
    return await widget.get_settings(session, admin)


@router.put("/widget", response_model=WidgetSettingsOut)
async def update_widget(
    body: WidgetSettingsIn, admin: AdminUser, session: DbSession
) -> WidgetSettingsOut:
    return await widget.update_origins(session, admin, body.allowed_origins)
