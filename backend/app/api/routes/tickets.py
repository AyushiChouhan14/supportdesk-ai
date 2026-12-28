import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.deps import AgentUser, DbSession, SuggestionEnqueuer
from app.core.tickets import TicketCategory, TicketPriority, TicketStatus
from app.schemas.tickets import (
    DEFAULT_PAGE_SIZE,
    MAX_OFFSET,
    MAX_PAGE_SIZE,
    AssigneeFilter,
    StaffOut,
    TicketDetail,
    TicketPage,
    TicketReplyIn,
    TicketUpdateIn,
)
from app.services import tickets


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/tickets", tags=["tickets"], dependencies=[Depends(_no_store)])

_CONFLICT = {409: {"description": "Changed by someone else since `version`, or resolved"}}


@router.get("", response_model=TicketPage)
async def list_tickets(
    agent: AgentUser,
    session: DbSession,
    status_: Annotated[TicketStatus, Query(alias="status")] = TicketStatus.OPEN,
    priority: TicketPriority | None = None,
    category: TicketCategory | None = None,
    assignee: AssigneeFilter = "any",
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> TicketPage:
    """Open tickets come most pressing first, then oldest first; resolved ones newest first."""
    return await tickets.list_tickets(
        session,
        agent,
        status=status_,
        priority=priority,
        category=category,
        assignee=assignee,
        limit=limit,
        offset=offset,
    )


@router.get("/assignees", response_model=list[StaffOut])
async def list_assignees(agent: AgentUser, session: DbSession) -> list[StaffOut]:
    return await tickets.assignees(session, agent)


@router.get("/{ticket_id}", response_model=TicketDetail)
async def get_ticket(ticket_id: uuid.UUID, agent: AgentUser, session: DbSession) -> TicketDetail:
    return await tickets.get_ticket(session, agent, ticket_id)


@router.patch("/{ticket_id}", response_model=TicketDetail, responses=_CONFLICT)
async def update_ticket(
    ticket_id: uuid.UUID, body: TicketUpdateIn, agent: AgentUser, session: DbSession
) -> TicketDetail:
    """Assign, unassign, re-triage or resolve, at the version the agent last saw."""
    return await tickets.update_ticket(session, agent, ticket_id, body)


@router.post("/{ticket_id}/reply", response_model=TicketDetail, responses=_CONFLICT)
async def reply(
    ticket_id: uuid.UUID, body: TicketReplyIn, agent: AgentUser, session: DbSession
) -> TicketDetail:
    """Sends the agent's reply to the customer. The suggestion is never sent by itself."""
    return await tickets.reply(session, agent, ticket_id, body)


@router.post(
    "/{ticket_id}/suggestion",
    response_model=TicketDetail,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_CONFLICT,
)
async def ask_for_suggestion(
    ticket_id: uuid.UUID, agent: AgentUser, session: DbSession, enqueue: SuggestionEnqueuer
) -> TicketDetail:
    """Queues a new suggested reply (for example after the first draft failed)."""
    return await tickets.ask_for_suggestion(session, enqueue, agent, ticket_id)
