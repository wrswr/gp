"""Unrun T2 PDF parsing and page-citation cases for unified acceptance."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from research.knowledge_graph import extraction
from research.knowledge_graph.contracts import ContractError, sha256_json
from research.knowledge_graph.extraction import extract_batch, extract_event_candidates
from research.knowledge_graph.pdf_extraction import (
    locate_pdf_span, parse_pdf_document, verify_pdf_page_span,
)
from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.store import KnowledgeGraphStore, StorageBoundaryError
from research.knowledge_graph.vector_index import PersistentVectorIndex


ANCHOR = "2026-11-08T16:00:00+08:00"
PUBLISHED = "2026-11-07T10:00:00+08:00"
SOURCE_ID = "synthetic-pdf-disclosure"


@pytest.fixture
def research_store():
    root = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph"
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root, prefix="t2-pdf-") as run_root:
        yield KnowledgeGraphStore(run_root)


def test_research_store_rejects_pdf_temp_root_outside_allowed_root():
    root = Path(__file__).resolve().parents[1] / "lab_tmp" / "kgpdf"
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root, prefix="t2-pdf-rejected-") as run_root:
        with pytest.raises(
            StorageBoundaryError,
            match="research_root_must_be_within_isolated_working_lab_tmp_knowledge_graph",
        ):
            KnowledgeGraphStore(run_root)

def _current_anchor() -> str:
    anchor = max(datetime.now(timezone.utc), datetime.fromisoformat(ANCHOR))
    return (anchor + timedelta(seconds=2)).isoformat(timespec="microseconds")


class _LocalEmbedder:
    model_version = "synthetic-pdf-fixture-v1"
    model_sha256 = "a" * 64
    dimension = 2

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]


def _pdf_with_text_pages(texts: list[str]) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_ref = writer._add_object(font)
    for text in texts:
        page = writer.add_blank_page(width=300, height=200)
        resources = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
        })
        page[NameObject("/Resources")] = resources
        stream = DecodedStreamObject()
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream.set_data(f"BT\n/F1 12 Tf\n36 150 Td\n({escaped}) Tj\nET\n".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _source_document(content: bytes, doc_id: str = "pdf-doc") -> dict:
    return {
        "schema_version": 1, "revision": 1, "doc_id": doc_id,
        "source_id": SOURCE_ID, "content_sha256": hashlib.sha256(content).hexdigest(),
        "published_at": PUBLISHED, "first_seen_at": "2026-11-07T10:01:00+08:00",
        "time_precision": "instant", "capture_status": "captured",
        "license_scope": "internal_research", "metadata": {"encoding": "utf-8"},
    }


def _instrument() -> dict:
    return {
        "schema_version": 1, "revision": 1, "instrument_id": "SSE:600000",
        "code": "600000", "exchange": "SSE", "name": "示例公司",
        "valid_from": "2020-01-02T09:00:00+08:00",
        "knowledge_at": "2020-01-02T09:00:00+08:00",
        "knowledge_precision": "instant", "state": "active", "source_id": "security-master",
    }


def _mock_pdf_parse(text: str, *, status: str = "complete") -> dict:
    return {
        "status": status, "reason": None if status == "complete" else "pdf_some_pages_have_no_extractable_text",
        "text": text, "parser_id": "pypdf", "parser_version": "7.0.0",
        "extraction_version": "knowledge_graph_pdf_text_v1",
        "requested_pages": 2 if status == "partial" else 1,
        "text_pages": 1, "no_text_pages": int(status == "partial"), "failed_pages": 0,
        "page_map": [
            {"page_number": 1, "status": "text", "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
             "char_start": 0, "char_end": len(text), "char_count": len(text)},
            *([{"page_number": 2, "status": "no_text", "text_sha256": hashlib.sha256(b"").hexdigest(),
                "char_start": len(text) + 3, "char_end": len(text) + 3, "char_count": 0}] if status == "partial" else []),
        ],
    }


def _registered_event(service: KnowledgeGraphResearchService, content: bytes, evidence: dict, label: str) -> dict:
    document = _source_document(content, f"pdf-doc-{label}")
    document["raw_ref"] = service._persist_raw(SOURCE_ID, content, "pdf")
    service.store.append("source_document", document, pit_anchor_at=ANCHOR)
    permission = service.review_source_permission(
        document["doc_id"], dataset="company_documents", approved_for_research=True,
        reviewer_ref="synthetic-reviewer", reason="synthetic PDF citation fixture",
        evidence_sha256=document["content_sha256"],
    )
    assert permission["status"] == "appended"
    event = {
        "schema_version": 1, "revision": 1,
        "event_id": hashlib.sha256(label.encode("utf-8")).hexdigest(),
        "event_type": "price_change", "state": "announced", "subject_id": "SSE:600000",
        "occurred_at": None, "published_at": PUBLISHED,
        "first_seen_at": "2026-11-07T10:01:00+08:00", "time_precision": "instant",
        "value": None, "unit": None, "value_type": "categorical",
        "value_missing_reason": "not_stated_in_source",
        "evidence_refs": [{**evidence, "doc_id": document["doc_id"], "source_id": SOURCE_ID,
                            "content_sha256": document["content_sha256"]}],
        "extractor_version": "pdf-test-v1", "review_status": "candidate",
    }
    stored = service.store.append("event", event, pit_anchor_at=ANCHOR)
    return {
        "record_type": "event", "record_id": event["event_id"],
        "revision": 1, "payload_sha256": stored["payload_sha256"],
    }


def test_pdf_parser_preserves_page_ranges_hashes_and_rejects_cross_page_spans():
    content = _pdf_with_text_pages(["PDF PAGE ONE", "PDF PAGE TWO"])
    parsed = parse_pdf_document(content)

    assert parsed["status"] == "complete"
    assert parsed["requested_pages"] == parsed["text_pages"] == 2
    assert [row["page_number"] for row in parsed["page_map"]] == [1, 2]
    first_page, second_page = parsed["page_map"]
    first_text = parsed["text"][first_page["char_start"]:first_page["char_end"]]
    second_text = parsed["text"][second_page["char_start"]:second_page["char_end"]]
    assert first_text.strip() == "PDF PAGE ONE"
    assert second_text.strip() == "PDF PAGE TWO"
    first_start = first_page["char_start"] + first_text.index("PDF PAGE ONE")
    first_end = first_start + len("PDF PAGE ONE")
    first = locate_pdf_span(parsed, first_start, first_end)
    assert first["pdf_page_number"] == 1
    assert first["pdf_page_start_char"] == 0
    assert first["pdf_page_end_char"] == len("PDF PAGE ONE")
    cross_page_end = second_page["char_start"] + second_text.index("PDF PAGE TWO") + 1
    assert locate_pdf_span(parsed, first_page["char_end"] - 1, cross_page_end) is None
    cross_page_proof = {"start_char": first_page["char_end"] - 1, "end_char": cross_page_end, **first}
    assert verify_pdf_page_span(parsed, cross_page_proof) == (
        False, "pdf_page_span_not_within_one_extractable_page",
    )
    assert locate_pdf_span(parsed, 0, len(parsed["text"])) is None
    proof = {"start_char": first_start, "end_char": first_end, **first}
    assert verify_pdf_page_span(parsed, proof) == (True, "verified")
    assert verify_pdf_page_span(parsed, {**proof, "pdf_page_number": 2})[0] is False


def test_pdf_parser_retains_failed_page_in_denominator_and_verifies_other_pages(monkeypatch):
    import pypdf

    content = _pdf_with_text_pages(["EXTRACTED FIRST PAGE", "FAIL THIS PAGE", "EXTRACTED THIRD PAGE"])
    original_reader = pypdf.PdfReader

    class _FailingPage:
        def extract_text(self, *_args, **_kwargs):
            raise RuntimeError("synthetic page extraction failure")

    class _ReaderWithOneFailedPage:
        def __init__(self, *args, **kwargs):
            reader = original_reader(*args, **kwargs)
            self.is_encrypted = reader.is_encrypted
            self.pages = list(reader.pages)
            self.pages[1] = _FailingPage()

    monkeypatch.setattr(pypdf, "PdfReader", _ReaderWithOneFailedPage)
    parsed = parse_pdf_document(content)

    assert parsed["status"] == "partial"
    assert parsed["requested_pages"] == 3
    assert parsed["text_pages"] == 2
    assert parsed["no_text_pages"] == 0
    assert parsed["failed_pages"] == 1
    assert [page["status"] for page in parsed["page_map"]] == ["text", "extraction_failed", "text"]

    for page_number, marker in ((1, "EXTRACTED FIRST PAGE"), (3, "EXTRACTED THIRD PAGE")):
        page = parsed["page_map"][page_number - 1]
        page_text = parsed["text"][page["char_start"]:page["char_end"]]
        start = page["char_start"] + page_text.index(marker)
        end = start + len(marker)
        locator = locate_pdf_span(parsed, start, end)
        assert locator is not None
        proof = {"start_char": start, "end_char": end, **locator}
        assert proof["pdf_page_number"] == page_number
        assert verify_pdf_page_span(parsed, proof) == (True, "verified")


def test_pdf_page_text_hash_recomputes_from_slice_and_rejects_tampering():
    import pypdf

    content = _pdf_with_text_pages(["HASH FIRST PAGE", "HASH SECOND PAGE"])
    parsed = parse_pdf_document(content)
    page = parsed["page_map"][0]
    page_text = parsed["text"][page["char_start"]:page["char_end"]]
    independently_extracted_text = pypdf.PdfReader(BytesIO(content)).pages[0].extract_text(extraction_mode="plain")
    assert page_text == independently_extracted_text
    independently_computed_hash = hashlib.sha256(independently_extracted_text.encode("utf-8")).hexdigest()
    assert independently_computed_hash == page["text_sha256"]

    marker = "HASH FIRST PAGE"
    start = page["char_start"] + page_text.index(marker)
    end = start + len(marker)
    locator = locate_pdf_span(parsed, start, end)
    assert locator is not None
    evidence = {"start_char": start, "end_char": end, **locator}
    assert evidence["pdf_page_text_sha256"] == independently_computed_hash
    assert verify_pdf_page_span(parsed, evidence) == (True, "verified")

    tampered = {**evidence, "pdf_page_text_sha256": "0" * 64}
    assert verify_pdf_page_span(parsed, tampered) == (False, "pdf_page_citation_mismatch")

    forged_page_map = {**parsed, "page_map": [dict(row) for row in parsed["page_map"]]}
    forged_digest = hashlib.sha256(b"forged page text").hexdigest()
    forged_page_map["page_map"][0]["text_sha256"] = forged_digest
    assert locate_pdf_span(forged_page_map, start, end) is None
    forged_evidence = {**evidence, "pdf_page_text_sha256": forged_digest}
    assert verify_pdf_page_span(forged_page_map, forged_evidence) == (
        False, "pdf_page_span_not_within_one_extractable_page",
    )


def test_pdf_without_text_layer_is_unavailable_not_misreported_as_empty_source():
    parsed = parse_pdf_document(_pdf_with_text_pages([""]))

    assert parsed["status"] == "unavailable"
    assert parsed["reason"] == "pdf_has_no_extractable_text_ocr_not_available"
    assert parsed["text_pages"] == 0


def test_pdf_parser_missing_dependency_and_encryption_fail_closed(monkeypatch):
    import sys

    content = b"%PDF-1.7\nsynthetic"
    monkeypatch.setitem(sys.modules, "pypdf", None)
    missing = parse_pdf_document(content)
    assert missing["reason"] == "pdf_parser_dependency_unavailable"

    class EncryptedReader:
        is_encrypted = True
        def __init__(self, *_args, **_kwargs):
            pass
        @property
        def pages(self):
            raise AssertionError("encrypted PDF pages must not be read")

    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(__version__="7.0.0", PdfReader=EncryptedReader))
    encrypted = parse_pdf_document(content)
    assert encrypted["reason"] == "pdf_encrypted_not_supported"


def test_pdf_event_extraction_carries_page_proof_and_never_guesses_container_byte_offsets(monkeypatch):
    content = b"%PDF-1.7\nsynthetic-pdf-bytes"
    text = "示例公司产品涨价10%"
    parsed = _mock_pdf_parse(text)
    monkeypatch.setattr(extraction, "parse_pdf_document", lambda _content: parsed)
    result = extract_event_candidates(
        _source_document(content), content, anchor_at=ANCHOR,
        extractor_version="pdf-extract-test-v1", instruments=[_instrument()],
    )

    assert result["status"] == "complete"
    assert result["pdf_page_map"] == parsed["page_map"]
    event = next(row for row in result["event_candidates"] if row["event_type"] == "price_change")
    for evidence in event["evidence_refs"]:
        assert evidence["pdf_page_number"] == 1
        assert evidence["source_byte_location_status"] == "unknown"
        assert evidence["source_byte_location_reason"] == "pdf_container_object_offsets_not_supported"
        assert "source_byte_start" not in evidence


def test_partial_pdf_extraction_remains_partial_in_the_batch_denominator(monkeypatch):
    content = b"%PDF-1.7\nsynthetic-pdf-bytes"
    text = "示例公司产品涨价"
    parsed = _mock_pdf_parse(text, status="partial")
    monkeypatch.setattr(extraction, "parse_pdf_document", lambda _content: parsed)
    result = extract_batch(
        [{"source_document": _source_document(content), "content": content}],
        anchor_at=ANCHOR, extractor_version="pdf-extract-test-v1", instruments=[_instrument()],
    )

    assert result["requested"] == 1
    assert result["eligible"] == 1
    assert result["failed_or_held"] == 1
    assert result["documents"][0]["status"] == "partial"


def test_conflict_review_reparses_pdf_citation_and_rejects_tampered_page_locator(research_store):
    service = KnowledgeGraphResearchService(research_store)
    content = _pdf_with_text_pages(["PDF CHANGE 10%"])
    parsed = parse_pdf_document(content)
    start, end = parsed["text"].index("CHANGE"), parsed["text"].index("CHANGE") + len("CHANGE")
    citation = {
        "start_char": start, "end_char": end, "matched_text": "CHANGE",
        "matched_text_sha256": hashlib.sha256(b"CHANGE").hexdigest(),
        **locate_pdf_span(parsed, start, end),
        "source_byte_location_status": "unknown",
        "source_byte_location_reason": "pdf_container_object_offsets_not_supported",
    }

    valid_member = _registered_event(service, content, citation, "pdf-valid")
    verified, reason = service._validate_conflict_member("event", valid_member, reviewed_at=_current_anchor())
    assert verified is not None and reason is None

    tampered = {**citation, "pdf_page_start_char": citation["pdf_page_start_char"] + 1}
    forged_member = _registered_event(service, content, tampered, "pdf-tampered")
    rejected, reason = service._validate_conflict_member("event", forged_member, reviewed_at=_current_anchor())
    assert rejected is None
    assert reason == "conflict_member_pdf_page_citation_mismatch"

    byte_claim = {**citation, "source_byte_start": 123, "source_byte_end": 129, "source_byte_encoding": "utf-8"}
    with pytest.raises(ContractError, match="byte span status is contradictory"):
        _registered_event(service, content, byte_claim, "pdf-byte-guess")


def test_ingest_indexes_pdf_per_page_and_counts_unextractable_pages(research_store):
    index = PersistentVectorIndex(research_store, namespace="pdf-test", embedder=_LocalEmbedder())
    service = KnowledgeGraphResearchService(research_store, evidence_index=index)
    content = _pdf_with_text_pages(["FIRST PAGE", "", "THIRD PAGE"])
    document = _source_document(content)
    document["license_scope"] = "internal_display"
    document["raw_ref"] = service._persist_raw(SOURCE_ID, content, "bin")
    research_store.append("source_document", document, pit_anchor_at=_current_anchor())
    assert index.index_document(document, content)["reason"] == "source_permission_not_current_for_company_documents"
    permission = service.review_source_permission(
        document["doc_id"], dataset="company_documents", approved_for_research=True,
        reviewer_ref="synthetic-reviewer", reason="synthetic PDF index fixture",
        evidence_sha256=document["content_sha256"],
    )
    assert permission["status"] == "appended"
    batch = service.ingest_documents(
        [{"source_document": document, "content": content}],
        anchor_at=_current_anchor(), extractor_version="pdf-index-test-v1",
    )
    semantic = batch["semantic_index"]
    assert semantic["status"] == "partial"
    assert semantic["requested_chunks"] == semantic["indexed_chunks"] == 2
    assert semantic["rejected_chunks"] == 0
    assert semantic["pdf_pages"] == {
        "requested": 3, "text": 2, "no_text": 1, "failed": 0, "unassessed": 0, "fully_indexed": 2,
    }
    assert semantic["excluded_or_failed"] == {"pdf_some_pages_have_no_extractable_text": 1}

    result = service.search_evidence("PAGE", anchor_at=_current_anchor())
    hits = sorted(result["hits"], key=lambda row: row["pdf_page_number"])
    assert result["requested"] == result["available"] == 2
    assert [(hit["pdf_page_number"], hit["text"]) for hit in hits] == [(1, "FIRST PAGE"), (3, "THIRD PAGE")]
    parsed = parse_pdf_document(content)
    for hit in hits:
        proof = {**hit, "start_char": hit["char_start"], "end_char": hit["char_end"]}
        assert verify_pdf_page_span(parsed, proof) == (True, "verified")
        assert "source_byte_start" not in hit

    pre_index = datetime.fromisoformat(hits[0]["indexed_at"]) - timedelta(microseconds=1)
    assert service.search_evidence("PAGE", anchor_at=pre_index.isoformat())["requested"] == 0

    (research_store.root / document["raw_ref"]).write_bytes(b"changed archive")
    tampered = service.search_evidence("PAGE", anchor_at=_current_anchor())
    assert tampered["hits"] == []
    assert tampered["excluded"] == {"pdf_archive_hash_mismatch": 2}
