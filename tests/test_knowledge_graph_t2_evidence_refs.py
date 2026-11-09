"""Contract-level evidence-reference assertions; intentionally unrun until unified acceptance."""
from __future__ import annotations

import hashlib

import pytest

from research.knowledge_graph.contracts import ContractError, validate_record


TEXT = "公告原文证据"
CONTENT_SHA256 = hashlib.sha256(b"captured source bytes").hexdigest()


def _evidence_ref(**extra):
    return {
        "doc_id": "doc-1",
        "source_id": "source-1",
        "content_sha256": CONTENT_SHA256,
        "start_char": 3,
        "end_char": 9,
        "matched_text": TEXT,
        "matched_text_sha256": hashlib.sha256(TEXT.encode("utf-8")).hexdigest(),
        **extra,
    }


def _byte_verified_ref(**changes):
    ref = _evidence_ref(
        source_byte_start=0,
        source_byte_end=1,
        source_byte_encoding="utf-8",
        source_byte_location_status="verified",
    )
    ref.update(changes)
    return ref


def _byte_unknown_ref(**changes):
    ref = _evidence_ref(
        source_byte_location_status="unknown",
        source_byte_location_reason="source_byte_span_unavailable",
    )
    ref.update(changes)
    return ref


def _pdf_ref(**changes):
    ref = _evidence_ref(
        pdf_page_number=1,
        pdf_page_text_sha256=hashlib.sha256(b"pdf page text").hexdigest(),
        pdf_page_start_char=0,
        pdf_page_end_char=1,
        pdf_parser_id="pypdf",
        pdf_parser_version="6.x",
        pdf_extraction_version="knowledge_graph_pdf_text_v1",
        source_byte_location_status="unknown",
        source_byte_location_reason="pdf_container_object_offsets_not_supported",
    )
    ref.update(changes)
    return ref


def _record(record_type: str, evidence_refs):
    common = {
        "schema_version": 1,
        "revision": 1,
        "published_at": "2026-11-08T10:00:00+08:00",
        "first_seen_at": "2026-11-08T10:01:00+08:00",
        "time_precision": "instant",
        "evidence_refs": evidence_refs,
    }
    if record_type == "event":
        return {
            **common,
            "event_id": "event-1",
            "event_type": "price_change",
            "state": "announced",
            "subject_id": None,
            "occurred_at": None,
            "value": None,
            "unit": None,
            "value_type": "not_stated",
            "extractor_version": "t2-evidence-test-v1",
            "review_status": "candidate",
            "occurred_missing_reason": "not_stated_in_source",
            "value_missing_reason": "candidate_extractor_does_not_infer_numeric_effect",
        }
    return {
        **common,
        "relation_id": "relation-1",
        "subject_id": "entity-1",
        "predicate": "cooperation",
        "object_id": "entity-2",
        "state": "announced",
        "valid_from": None,
    }


@pytest.mark.parametrize("record_type", ["event", "relation"])
def test_event_and_relation_accept_text_byte_and_pdf_evidence_refs(record_type):
    byte_ref = _byte_verified_ref(
        source_byte_start=3,
        source_byte_end=3 + len(TEXT.encode("utf-8")),
    )
    pdf_ref = _pdf_ref(
        pdf_page_start_char=3,
        pdf_page_end_char=3 + len(TEXT),
    )

    result = validate_record(record_type, _record(record_type, [byte_ref, pdf_ref]))
    assert result["evidence_refs"] == [byte_ref, pdf_ref]


@pytest.mark.parametrize("record_type", ["event", "relation"])
def test_event_and_relation_accept_char_only_and_unknown_byte_location_refs(record_type):
    refs = [_evidence_ref(), _byte_unknown_ref()]

    result = validate_record(record_type, _record(record_type, refs))

    assert result["evidence_refs"] == refs


@pytest.mark.parametrize("record_type", ["event", "relation"])
@pytest.mark.parametrize("refs", [None, {}, "not-a-list", [], [None], ["not-an-object"]])
def test_event_and_relation_reject_empty_or_wrong_type_evidence_refs(record_type, refs):
    with pytest.raises(ContractError):
        validate_record(record_type, _record(record_type, refs))


@pytest.mark.parametrize("record_type", ["event", "relation"])
@pytest.mark.parametrize(
    "changes",
    [
        {"doc_id": "  "},
        {"source_id": 123},
        {"content_sha256": "A" * 64},
        {"matched_text": "  "},
        {"matched_text_sha256": "0" * 64},
        {"start_char": True},
        {"end_char": False},
        {"start_char": -1},
        {"start_char": 9, "end_char": 8},
    ],
)
def test_event_and_relation_reject_malformed_evidence_refs(record_type, changes):
    ref = _evidence_ref()
    ref.update(changes)
    with pytest.raises(ContractError):
        validate_record(record_type, _record(record_type, [ref]))


def _malformed_extension_ref(case):
    if case == "unknown_nested_field":
        return _evidence_ref(unreviewed_location=True)
    if case == "verified_without_byte_coordinates":
        return _evidence_ref(source_byte_location_status="verified")
    if case == "partial_byte_group":
        return _evidence_ref(source_byte_start=0, source_byte_location_status="verified")
    if case == "byte_coordinates_without_status":
        return _evidence_ref(source_byte_start=0, source_byte_end=1, source_byte_encoding="utf-8")
    if case == "byte_boolean_start":
        return _byte_verified_ref(source_byte_start=True)
    if case == "byte_noninteger_end":
        return _byte_verified_ref(source_byte_end=1.5)
    if case == "byte_negative_start":
        return _byte_verified_ref(source_byte_start=-1)
    if case == "byte_reversed_span":
        return _byte_verified_ref(source_byte_start=2, source_byte_end=2)
    if case == "byte_unsupported_encoding":
        return _byte_verified_ref(source_byte_encoding="utf-16")
    if case == "verified_with_reason":
        return _byte_verified_ref(source_byte_location_reason="unexpected")
    if case == "unknown_with_coordinates":
        return _evidence_ref(
            source_byte_start=0, source_byte_end=1, source_byte_encoding="utf-8",
            source_byte_location_status="unknown", source_byte_location_reason="unavailable",
        )
    if case == "unknown_without_reason":
        return _evidence_ref(source_byte_location_status="unknown")
    if case == "unknown_blank_reason":
        return _byte_unknown_ref(source_byte_location_reason="  ")
    if case == "unsupported_byte_status":
        return _evidence_ref(source_byte_location_status="estimated", source_byte_location_reason="guess")
    if case == "nontxt_byte_status":
        return _evidence_ref(source_byte_location_status=1, source_byte_location_reason="unknown")
    if case == "reason_without_byte_status":
        return _evidence_ref(source_byte_location_reason="unavailable")
    if case == "partial_pdf_group":
        return _evidence_ref(pdf_page_number=1)
    if case == "pdf_boolean_page_number":
        return _pdf_ref(pdf_page_number=True)
    if case == "pdf_text_page_number":
        return _pdf_ref(pdf_page_number="1")
    if case == "pdf_zero_page_number":
        return _pdf_ref(pdf_page_number=0)
    if case == "pdf_boolean_page_start":
        return _pdf_ref(pdf_page_start_char=False)
    if case == "pdf_negative_page_start":
        return _pdf_ref(pdf_page_start_char=-1)
    if case == "pdf_reversed_page_span":
        return _pdf_ref(pdf_page_start_char=2, pdf_page_end_char=2)
    if case == "pdf_uppercase_hash":
        return _pdf_ref(pdf_page_text_sha256="A" * 64)
    if case == "pdf_blank_parser_id":
        return _pdf_ref(pdf_parser_id=" ")
    if case == "pdf_nontext_parser_version":
        return _pdf_ref(pdf_parser_version=6)
    if case == "pdf_blank_extraction_version":
        return _pdf_ref(pdf_extraction_version=" ")
    if case == "pdf_missing_unknown_byte_state":
        ref = _pdf_ref()
        ref.pop("source_byte_location_status")
        ref.pop("source_byte_location_reason")
        return ref
    if case == "pdf_conflicting_byte_coordinates":
        return _pdf_ref(
            source_byte_start=0, source_byte_end=1, source_byte_encoding="utf-8",
        )
    if case == "pdf_conflicting_verified_byte_state":
        return _pdf_ref(
            source_byte_location_status="verified",
            source_byte_location_reason="should-not-be-present",
        )
    raise AssertionError(f"unknown malformed-ref case: {case}")


@pytest.mark.parametrize("record_type", ["event", "relation"])
@pytest.mark.parametrize(
    "case",
    [
        "unknown_nested_field",
        "verified_without_byte_coordinates",
        "partial_byte_group",
        "byte_coordinates_without_status",
        "byte_boolean_start",
        "byte_noninteger_end",
        "byte_negative_start",
        "byte_reversed_span",
        "byte_unsupported_encoding",
        "verified_with_reason",
        "unknown_with_coordinates",
        "unknown_without_reason",
        "unknown_blank_reason",
        "unsupported_byte_status",
        "nontxt_byte_status",
        "reason_without_byte_status",
        "partial_pdf_group",
        "pdf_boolean_page_number",
        "pdf_text_page_number",
        "pdf_zero_page_number",
        "pdf_boolean_page_start",
        "pdf_negative_page_start",
        "pdf_reversed_page_span",
        "pdf_uppercase_hash",
        "pdf_blank_parser_id",
        "pdf_nontext_parser_version",
        "pdf_blank_extraction_version",
        "pdf_missing_unknown_byte_state",
        "pdf_conflicting_byte_coordinates",
        "pdf_conflicting_verified_byte_state",
    ],
)
def test_event_and_relation_reject_malformed_byte_and_pdf_extensions(record_type, case):
    ref = _malformed_extension_ref(case)

    with pytest.raises(ContractError):
        validate_record(record_type, _record(record_type, [ref]))
