from fastapi import APIRouter, status

from app.api.deps import AdminUser, DbSession
from app.core.roles import Role
from app.schemas.auth import AgentOut, CreateAgentRequest
from app.services import auth

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/agents", response_model=list[AgentOut])
async def list_agents(admin: AdminUser, session: DbSession) -> list[AgentOut]:
    agents = await auth.list_agents(session, admin)
    return [AgentOut(id=agent.id, email=agent.email, role=Role(agent.role)) for agent in agents]


@router.post("/agents", response_model=AgentOut, status_code=status.HTTP_201_CREATED)
async def create_agent(body: CreateAgentRequest, admin: AdminUser, session: DbSession) -> AgentOut:
    agent = await auth.create_agent(session, admin, body)
    return AgentOut(id=agent.id, email=agent.email, role=Role(agent.role))
