import pytest
from tests.documents_helpers import encrypted_pdf, make_pdf

from app.core.documents import MAX_PDF_PAGES, MAX_UPLOAD_BYTES, DocumentKind
from app.services.document_parsing import (
    InvalidDocumentError,
    clean_filename,
    extract_text,
    normalize_text,
    validate_upload,
)


@pytest.mark.parametrize(
    ("filename", "kind"),
    [
        ("policy.md", DocumentKind.MARKDOWN),
        ("Policy.MARKDOWN", DocumentKind.MARKDOWN),
        ("notes.txt", DocumentKind.TEXT),
    ],
)
def test_accepts_markdown_and_text(filename, kind) -> None:
    upload = validate_upload(filename, b"Returns within 14 days.", None)
    assert upload.kind is kind


def test_accepts_a_real_pdf() -> None:
    upload = validate_upload("terms.pdf", make_pdf(["Terms and conditions"]), "Terms")
    assert upload.kind is DocumentKind.PDF
    assert upload.title == "Terms"


@pytest.mark.parametrize("filename", ["policy.docx", "run.exe", "policy", "policy.md.exe", None])
def test_rejects_other_file_types(filename) -> None:
    with pytest.raises(InvalidDocumentError, match="PDF, Markdown"):
        validate_upload(filename, b"hello", None)


def test_rejects_empty_and_oversized_files() -> None:
    with pytest.raises(InvalidDocumentError, match="empty"):
        validate_upload("a.txt", b"", None)
    with pytest.raises(InvalidDocumentError, match="5 MB"):
        validate_upload("a.txt", b"a" * (MAX_UPLOAD_BYTES + 1), None)
    assert validate_upload("a.txt", b"a" * MAX_UPLOAD_BYTES, None).kind is DocumentKind.TEXT


def test_rejects_content_that_does_not_match_the_extension() -> None:
    with pytest.raises(InvalidDocumentError, match="isn't a PDF"):
        validate_upload("fake.pdf", b"just some text", None)
    with pytest.raises(InvalidDocumentError, match="This is a PDF"):
        validate_upload("sneaky.md", make_pdf(["hi"]), None)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ("नमस्ते".encode("utf-16"), "UTF-8"),
        (b"\xff\xfe\xfa not utf8", "UTF-8"),
        (b"MZ\x00\x00binary", "binary"),
        (b"   \n\t  ", "no text"),
    ],
)
def test_rejects_text_that_is_not_utf8_text(data, message) -> None:
    with pytest.raises(InvalidDocumentError, match=message):
        validate_upload("policy.txt", data, None)


def test_rejects_broken_encrypted_and_huge_pdfs() -> None:
    with pytest.raises(InvalidDocumentError, match="damaged"):
        validate_upload("broken.pdf", b"%PDF-1.7\nnot really a pdf", None)
    with pytest.raises(InvalidDocumentError, match="Password-protected"):
        validate_upload("locked.pdf", encrypted_pdf(), None)
    with pytest.raises(InvalidDocumentError, match=str(MAX_PDF_PAGES)):
        validate_upload("huge.pdf", make_pdf(["page"] * (MAX_PDF_PAGES + 1)), None)


def test_accepts_utf8_with_bom_and_hindi() -> None:
    data = "\ufeffरिटर्न 14 दिनों के अंदर।".encode()
    assert validate_upload("hindi.txt", data, None).kind is DocumentKind.TEXT
    assert extract_text(DocumentKind.TEXT, data)[0].text == "रिटर्न 14 दिनों के अंदर।"


def test_filename_is_reduced_to_a_safe_base_name() -> None:
    assert clean_filename("../../etc/passwd.txt") == "passwd.txt"
    assert clean_filename("C:\\Users\\me\\policy.md") == "policy.md"
    assert clean_filename("bad\x00\nname.md") == "badname.md"
    assert len(clean_filename("a" * 400 + ".md")) == 255


def test_title_defaults_to_a_readable_file_stem() -> None:
    assert validate_upload("return_policy-v2.md", b"text", None).title == "Return policy v2"
    assert validate_upload("x.md", b"text", "  Size   guide ").title == "Size guide"
    assert validate_upload("x.md", b"text", "Size\x00 guide\x1b").title == "Size guide"
    assert validate_upload("size.md", b"text", "\x00").title == "Size"


def test_pdf_text_is_extracted_per_page_and_blank_pdfs_fail() -> None:
    pages = extract_text(DocumentKind.PDF, make_pdf(["Page one text", "", "Page three"]))
    assert [(p.page, p.text) for p in pages] == [(1, "Page one text"), (3, "Page three")]
    with pytest.raises(InvalidDocumentError, match="Scanned"):
        extract_text(DocumentKind.PDF, make_pdf([""]))


def test_normalize_text_composes_unicode_and_strips_control_characters() -> None:
    decomposed = "Cafe\u0301"
    assert normalize_text(f"{decomposed}\u200b\r\n\r\n\r\n\x07end  ") == "Café\n\nend"
