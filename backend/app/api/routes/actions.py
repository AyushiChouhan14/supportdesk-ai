import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response, status

from app.api.deps import AgentUser, CustomerUser, DbSession
from app.core.actions import IDEMPOTENCY_KEY_HEADER, ActionStatus, ActionType
from app.schemas.actions import (
    DEFAULT_PAGE_SIZE,
    MAX_OFFSET,
    MAX_PAGE_SIZE,
    ActionDetail,
    ActionOut,
    ActionPage,
    ConfirmIn,
    RejectIn,
)
from app.services import actions


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/actions", tags=["actions"], dependencies=[Depends(_no_store)])


@router.post(
    "",
    response_model=ActionOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": ActionOut, "description": "Repeat of an earlier Confirm (same key)"},
        409: {"description": "The item already has an open request"},
        422: {"description": "Missing or reused key, nothing to confirm, or not eligible"},
    },
)
async def confirm_request(
    body: ConfirmIn,
    customer: CustomerUser,
    session: DbSession,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_KEY_HEADER)] = None,
) -> ActionOut:
    """The customer confirms the return or exchange the assistant proposed on a reply.
    Only customers can create requests, and only from their own conversations."""
    key = actions.check_idempotency_key(idempotency_key)
    result, created = await actions.confirm(session, customer, body.message_id, key)
    if not created:
        response.status_code = status.HTTP_200_OK
    return result


@router.get("", response_model=ActionPage)
async def list_requests(
    agent: AgentUser,
    session: DbSession,
    status_: Annotated[ActionStatus, Query(alias="status")] = ActionStatus.PENDING,
    type_: Annotated[ActionType | None, Query(alias="type")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> ActionPage:
    """Pending requests oldest first; decided ones most recent first."""
    return await actions.list_requests(
        session, agent, status=status_, type_=type_, limit=limit, offset=offset
    )


@router.get("/{request_id}", response_model=ActionDetail)
async def get_request(request_id: uuid.UUID, agent: AgentUser, session: DbSession) -> ActionDetail:
    return await actions.get_request(session, agent, request_id)


@router.post(
    "/{request_id}/approve",
    response_model=ActionDetail,
    responses={409: {"description": "Rejected already, no longer eligible, or out of stock"}},
)
async def approve_request(
    request_id: uuid.UUID, agent: AgentUser, session: DbSession
) -> ActionDetail:
    """Approves a pending request. Approving it again changes nothing."""
    return await actions.approve(session, agent, request_id)


@router.post(
    "/{request_id}/reject",
    response_model=ActionDetail,
    responses={409: {"description": "Approved already"}},
)
async def reject_request(
    request_id: uuid.UUID, body: RejectIn, agent: AgentUser, session: DbSession
) -> ActionDetail:
    """Rejects a pending request, with an optional reason shown to the customer."""
    return await actions.reject(session, agent, request_id, body.note)
