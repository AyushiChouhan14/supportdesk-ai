import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.core.documents import DocumentKind, DocumentStatus


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    filename: str
    kind: DocumentKind
    size_bytes: int
    status: DocumentStatus
    error: str | None
    attempts: int
    chunk_count: int
    created_at: datetime
    updated_at: datetime
    processed_at: datetime | None


class UploadResult(BaseModel):
    document: DocumentOut
    duplicate: bool
