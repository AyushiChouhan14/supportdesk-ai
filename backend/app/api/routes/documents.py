import uuid

from fastapi import APIRouter, Depends, Request, Response, status
from starlette.datastructures import UploadFile

from app.api.deps import (
    AdminUser,
    AppSettings,
    DbSession,
    DocumentStorage,
    IngestionEnqueuer,
    RedisClient,
)
from app.core.documents import MAX_UPLOAD_BYTES
from app.core.errors import LengthRequiredError, PayloadTooLargeError, UnprocessableError
from app.schemas.documents import DocumentOut, UploadResult
from app.services import documents

# Room for the multipart boundaries and the title field around a maximum-size file.
MAX_BODY_BYTES = MAX_UPLOAD_BYTES + 64 * 1024
TOO_LARGE = "Files can be at most 5 MB."


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/documents", tags=["documents"], dependencies=[Depends(_no_store)])

_UPLOAD_OPENAPI = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {"type": "string", "format": "binary"},
                        "title": {"type": "string", "maxLength": 255},
                    },
                }
            }
        },
    }
}


async def _read_upload(request: Request) -> tuple[str | None, bytes, str | None]:
    # The form is parsed here, after the admin check, rather than through a File()
    # parameter, which FastAPI would read before running any dependency.
    length = request.headers.get("content-length", "")
    if not length.isdigit():
        raise LengthRequiredError()
    if int(length) > MAX_BODY_BYTES:
        raise PayloadTooLargeError(TOO_LARGE)
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise UnprocessableError("Send the file as multipart/form-data.")
    # Starlette answers malformed multipart (or more than one file) with a 400 itself.
    async with request.form(max_files=1, max_fields=1, max_part_size=1024) as form:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise UnprocessableError("Choose a file to upload.")
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        title = form.get("title")
        filename = file.filename
    if len(data) > MAX_UPLOAD_BYTES:
        raise PayloadTooLargeError(TOO_LARGE)
    return filename, data, title if isinstance(title, str) else None


@router.get("", response_model=list[DocumentOut])
async def list_documents(admin: AdminUser, session: DbSession) -> list[DocumentOut]:
    return [DocumentOut.model_validate(d) for d in await documents.list_documents(session, admin)]


@router.post(
    "",
    response_model=UploadResult,
    status_code=status.HTTP_201_CREATED,
    openapi_extra=_UPLOAD_OPENAPI,
    responses={200: {"model": UploadResult, "description": "Same content already uploaded"}},
)
async def upload_document(
    request: Request,
    response: Response,
    admin: AdminUser,
    session: DbSession,
    storage: DocumentStorage,
    enqueue: IngestionEnqueuer,
    redis: RedisClient,
    settings: AppSettings,
) -> UploadResult:
    await documents.check_upload_allowed(session, redis, settings, admin)
    filename, data, title = await _read_upload(request)
    document, duplicate = await documents.upload_document(
        session, storage, enqueue, admin, filename=filename, data=data, title=title
    )
    if duplicate:
        response.status_code = status.HTTP_200_OK
    return UploadResult(document=DocumentOut.model_validate(document), duplicate=duplicate)


@router.post(
    "/{document_id}/reprocess",
    response_model=DocumentOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reprocess_document(
    document_id: uuid.UUID, admin: AdminUser, session: DbSession, enqueue: IngestionEnqueuer
) -> DocumentOut:
    document = await documents.reprocess_document(session, enqueue, admin, document_id)
    return DocumentOut.model_validate(document)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: uuid.UUID, admin: AdminUser, session: DbSession, storage: DocumentStorage
) -> None:
    await documents.delete_document(session, storage, admin, document_id)
