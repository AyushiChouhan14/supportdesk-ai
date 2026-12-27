from enum import StrEnum

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_PDF_PAGES = 300


class DocumentStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class DocumentKind(StrEnum):
    PDF = "pdf"
    MARKDOWN = "markdown"
    TEXT = "text"


EXTENSIONS: dict[str, DocumentKind] = {
    ".pdf": DocumentKind.PDF,
    ".md": DocumentKind.MARKDOWN,
    ".markdown": DocumentKind.MARKDOWN,
    ".txt": DocumentKind.TEXT,
}

STORED_EXTENSION: dict[DocumentKind, str] = {
    DocumentKind.PDF: "pdf",
    DocumentKind.MARKDOWN: "md",
    DocumentKind.TEXT: "txt",
}
