"""Upload validation and text extraction for PDF, Markdown and plain text.

Everything here treats file content as untrusted input.
"""

import io
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePath

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.core.documents import EXTENSIONS, MAX_PDF_PAGES, MAX_UPLOAD_BYTES, DocumentKind
from app.core.text import strip_control_chars

logger = logging.getLogger(__name__)

# pypdf logs warnings for every malformed object; keep them out of the app logs.
logging.getLogger("pypdf").setLevel(logging.ERROR)


class InvalidDocumentError(ValueError):
    """The file is not something we can ingest. The message is safe to show users."""


@dataclass(frozen=True)
class ValidatedUpload:
    kind: DocumentKind
    filename: str
    title: str


@dataclass(frozen=True)
class PageText:
    page: int | None
    text: str


def clean_filename(raw: str | None) -> str:
    name = PurePath((raw or "").replace("\\", "/")).name
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C").strip()
    return name[:255]


def _title_from(filename: str) -> str:
    stem = PurePath(filename).stem
    title = re.sub(r"[_-]+", " ", stem).strip()
    return (title[:1].upper() + title[1:])[:255] if title else "Untitled document"


def _decode_text(data: bytes) -> str:
    if b"\x00" in data:
        raise InvalidDocumentError("This file looks binary, not text.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidDocumentError("Text and Markdown files must be UTF-8 encoded.") from exc


def _open_pdf(data: bytes) -> PdfReader:
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise InvalidDocumentError("Password-protected PDFs aren't supported.")
        pages = len(reader.pages)
    except InvalidDocumentError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise InvalidDocumentError("This PDF is damaged or can't be read.") from exc
    if pages == 0:
        raise InvalidDocumentError("This PDF has no pages.")
    if pages > MAX_PDF_PAGES:
        raise InvalidDocumentError(f"PDFs can have at most {MAX_PDF_PAGES} pages.")
    return reader


def validate_upload(raw_filename: str | None, data: bytes, title: str | None) -> ValidatedUpload:
    """Checks size, extension and that the content really is that type."""
    filename = clean_filename(raw_filename)
    extension = PurePath(filename).suffix.lower()
    kind = EXTENSIONS.get(extension)
    if kind is None:
        raise InvalidDocumentError("Upload a PDF, Markdown (.md) or text (.txt) file.")
    if not data:
        raise InvalidDocumentError("The file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise InvalidDocumentError("Files can be at most 5 MB.")

    is_pdf = data.lstrip()[:5] == b"%PDF-"
    if kind is DocumentKind.PDF:
        if not is_pdf:
            raise InvalidDocumentError("This file has a .pdf name but isn't a PDF.")
        _open_pdf(data)
    else:
        if is_pdf:
            raise InvalidDocumentError("This is a PDF. Rename it to .pdf and upload again.")
        if not normalize_text(_decode_text(data)):
            raise InvalidDocumentError("The file has no text.")

    clean_title = " ".join(strip_control_chars(title or "").split())[:255] or _title_from(filename)
    return ValidatedUpload(kind=kind, filename=filename, title=clean_title)


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(
        ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs")
    )
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract_text(kind: DocumentKind, data: bytes) -> list[PageText]:
    """Returns text per page for PDFs, or a single block for Markdown and text."""
    if kind is DocumentKind.PDF:
        reader = _open_pdf(data)
        pages = []
        for number, page in enumerate(reader.pages, start=1):
            try:
                text = normalize_text(page.extract_text() or "")
            except Exception as exc:  # pypdf raises many types for malformed content
                logger.warning(
                    "pdf page could not be parsed",
                    extra={"page": number, "error_type": type(exc).__name__},
                )
                continue
            if text:
                pages.append(PageText(page=number, text=text))
        if not pages:
            raise InvalidDocumentError(
                "No text found in this PDF. Scanned PDFs (images of text) aren't supported."
            )
        return pages

    text = normalize_text(_decode_text(data))
    if not text:
        raise InvalidDocumentError("The file has no text.")
    return [PageText(page=None, text=text)]
