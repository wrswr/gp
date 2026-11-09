"""Optional PDF text extraction for isolated knowledge-graph research.

PDF evidence is cited by page text coordinates. Raw PDF object/stream byte
offsets are deliberately never inferred. This module does not perform OCR.
"""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from typing import Any


PDF_EXTRACTION_VERSION = "knowledge_graph_pdf_text_v1"
PDF_PARSER_ID = "pypdf"
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 500
MAX_EXTRACTED_CHARS = 2_000_000
_PAGE_SEPARATOR = "\n\f\n"
PDF_PAGE_CITATION_FIELDS = (
    "pdf_page_number", "pdf_page_text_sha256", "pdf_page_start_char",
    "pdf_page_end_char", "pdf_parser_id", "pdf_parser_version",
    "pdf_extraction_version",
)


def parse_pdf_document(content: bytes) -> dict[str, Any]:
    """Extract page text and a stable page map, preserving unavailable states.

    The pypdf dependency is optional at import time. Admission and extracted
    output are capped; callers must still process untrusted PDFs in a resource-
    limited isolated worker because decompression can use more memory than the
    compressed file size. Encrypted PDFs are not decrypted, and image-only
    pages remain explicitly unextractable.
    """
    base: dict[str, Any] = {
        "status": "unavailable", "reason": None, "text": None,
        "page_map": [], "parser_id": PDF_PARSER_ID,
        "parser_version": None, "extraction_version": PDF_EXTRACTION_VERSION,
        "requested_pages": 0, "text_pages": 0, "no_text_pages": 0,
        "failed_pages": 0,
    }
    if not isinstance(content, bytes):
        base["reason"] = "pdf_content_not_bytes"
        return base
    if len(content) > MAX_PDF_BYTES:
        base["reason"] = "pdf_size_limit_exceeded"
        return base
    if b"%PDF-" not in content[:1024]:
        base["reason"] = "pdf_signature_missing"
        return base
    try:
        import pypdf
        from pypdf import PdfReader
    except ImportError:
        base["reason"] = "pdf_parser_dependency_unavailable"
        return base

    base["parser_version"] = str(getattr(pypdf, "__version__", "unknown"))
    try:
        reader = PdfReader(BytesIO(content), strict=True)
        if bool(getattr(reader, "is_encrypted", False)):
            base["reason"] = "pdf_encrypted_not_supported"
            return base
        page_count = len(reader.pages)
    except Exception:
        base["reason"] = "pdf_parse_failed"
        return base
    base["requested_pages"] = page_count
    if page_count < 1:
        base["reason"] = "pdf_has_no_pages"
        return base
    if page_count > MAX_PDF_PAGES:
        base["reason"] = "pdf_page_limit_exceeded"
        return base

    page_texts: list[str] = []
    page_statuses: list[str] = []
    page_hashes: list[str] = []
    extracted_chars = 0
    for page_index in range(page_count):
        try:
            page = reader.pages[page_index]
            extracted = page.extract_text(extraction_mode="plain")
            page_text = extracted if isinstance(extracted, str) else ""
            status = "text" if page_text.strip() else "no_text"
        except Exception:
            page_text = ""
            status = "extraction_failed"
        page_texts.append(page_text)
        page_statuses.append(status)
        page_hashes.append(sha256(page_text.encode("utf-8")).hexdigest())
        extracted_chars += len(page_text)
        if extracted_chars > MAX_EXTRACTED_CHARS:
            base["reason"] = "pdf_extracted_text_limit_exceeded"
            return base

    chunks: list[str] = []
    page_map: list[dict[str, Any]] = []
    cursor = 0
    for index, (page_text, status, digest) in enumerate(zip(page_texts, page_statuses, page_hashes), start=1):
        if index > 1:
            chunks.append(_PAGE_SEPARATOR)
            cursor += len(_PAGE_SEPARATOR)
        start = cursor
        chunks.append(page_text)
        cursor += len(page_text)
        page_map.append({
            "page_number": index, "status": status,
            "text_sha256": digest, "char_start": start, "char_end": cursor,
            "char_count": len(page_text),
        })

    combined_text = "".join(chunks)
    text_pages = sum(status == "text" for status in page_statuses)
    no_text_pages = sum(status == "no_text" for status in page_statuses)
    failed_pages = sum(status == "extraction_failed" for status in page_statuses)
    base.update({
        "page_map": page_map, "requested_pages": page_count,
        "text_pages": text_pages, "no_text_pages": no_text_pages,
        "failed_pages": failed_pages,
    })
    if text_pages == 0:
        base["reason"] = "pdf_has_no_extractable_text_ocr_not_available"
        return base
    base["status"] = "complete" if text_pages == page_count else "partial"
    base["reason"] = None if base["status"] == "complete" else "pdf_some_pages_have_no_extractable_text"
    base["text"] = combined_text
    return base


def _verified_pdf_page_slice(
    parsed: dict[str, Any], page: dict[str, Any], expected_page_number: int,
) -> tuple[int, int, str] | None:
    """Validate page-map coordinates and digest against the combined text."""
    text = parsed.get("text")
    page_number = page.get("page_number")
    page_start, page_end = page.get("char_start"), page.get("char_end")
    char_count = page.get("char_count")
    if (not isinstance(text, str)
            or type(page_number) is not int or page_number != expected_page_number
            or type(page_start) is not int or type(page_end) is not int
            or type(char_count) is not int
            or page_start < 0 or page_end <= page_start or page_end > len(text)
            or char_count != page_end - page_start):
        return None
    page_text = text[page_start:page_end]
    if not page_text.strip():
        return None
    digest = sha256(page_text.encode("utf-8")).hexdigest()
    if page.get("text_sha256") != digest:
        return None
    return page_start, page_end, digest


def locate_pdf_span(parsed: dict[str, Any], start_char: int, end_char: int) -> dict[str, Any] | None:
    """Return a page-local citation only when a span lies wholly on one page."""
    if (not isinstance(parsed, dict) or parsed.get("status") not in {"complete", "partial"}
            or not isinstance(parsed.get("text"), str)
            or isinstance(start_char, bool) or not isinstance(start_char, int)
            or isinstance(end_char, bool) or not isinstance(end_char, int)
            or start_char < 0 or end_char <= start_char or end_char > len(parsed["text"])):
        return None
    page_map = parsed.get("page_map")
    if not isinstance(page_map, list):
        return None
    for expected_page_number, page in enumerate(page_map, start=1):
        if not isinstance(page, dict) or page.get("status") != "text":
            continue
        page_start, page_end = page.get("char_start"), page.get("char_end")
        if (type(page_start) is int and type(page_end) is int
                and page_start <= start_char < end_char <= page_end):
            verified = _verified_pdf_page_slice(parsed, page, expected_page_number)
            if verified is None:
                return None
            page_start, _page_end, page_digest = verified
            return {
                "pdf_page_number": expected_page_number,
                "pdf_page_text_sha256": page_digest,
                "pdf_page_start_char": start_char - page_start,
                "pdf_page_end_char": end_char - page_start,
                "pdf_parser_id": parsed.get("parser_id"),
                "pdf_parser_version": parsed.get("parser_version"),
                "pdf_extraction_version": parsed.get("extraction_version"),
            }
    return None


def verify_pdf_page_span(parsed: dict[str, Any], evidence: dict[str, Any]) -> tuple[bool, str]:
    """Recompute and compare the complete page citation from parsed source bytes."""
    fields = PDF_PAGE_CITATION_FIELDS
    if not isinstance(evidence, dict) or not any(field in evidence for field in fields):
        return False, "pdf_page_citation_missing"
    expected = locate_pdf_span(parsed, evidence.get("start_char"), evidence.get("end_char"))
    if expected is None:
        return False, "pdf_page_span_not_within_one_extractable_page"
    for field in fields:
        actual = evidence.get(field)
        if field not in evidence or type(actual) is not type(expected[field]) or actual != expected[field]:
            return False, "pdf_page_citation_mismatch"
    return True, "verified"
