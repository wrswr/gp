"""T2 source byte-location cases; authored for the unified test run and not run."""
from __future__ import annotations

from research.knowledge_graph.contracts import compute_source_byte_span, validate_source_byte_span
from research.knowledge_graph.extraction import _attach_source_byte_locations


def test_utf8_byte_location_counts_multibyte_prefix_exactly():
    text = "公告：产品涨价10%。"
    raw = text.encode("utf-8")
    start, end = text.index("涨价"), text.index("涨价") + len("涨价")
    location, reason = compute_source_byte_span(text, raw, start, end, "utf-8")
    assert reason is None
    assert location == {
        "source_byte_start": len(text[:start].encode("utf-8")),
        "source_byte_end": len(text[:end].encode("utf-8")),
        "source_byte_encoding": "utf-8",
    }
    assert raw[location["source_byte_start"]:location["source_byte_end"]].decode("utf-8") == "涨价"


def test_utf8_sig_byte_location_accounts_for_bom_without_shifting_text_chars():
    text = "公告：提价5%。"
    raw = text.encode("utf-8-sig")
    start, end = text.index("5%"), text.index("5%") + 2
    location, reason = compute_source_byte_span(text, raw, start, end, "utf-8-sig")
    assert reason is None
    assert location["source_byte_start"] == 3 + len(text[:start].encode("utf-8"))
    assert raw[location["source_byte_start"]:location["source_byte_end"]] == b"5%"


def test_gb18030_offsets_are_verified_against_original_bytes():
    text = "公司公告：项目投产。"
    raw = text.encode("gb18030")
    start, end = text.index("投产"), text.index("投产") + 2
    location, reason = compute_source_byte_span(text, raw, start, end, "gb18030")
    assert reason is None
    assert raw[location["source_byte_start"]:location["source_byte_end"]].decode("gb18030") == "投产"


def test_offsets_reject_invalid_or_nonroundtripping_source():
    text = "中文公告"
    raw = text.encode("utf-8")
    assert compute_source_byte_span(text, raw, -1, 2, "utf-8")[1] == "source_char_span_invalid"
    assert compute_source_byte_span(text, b"other", 0, 1, "utf-8")[1] == "source_byte_text_decode_mismatch"
    assert compute_source_byte_span(text, raw, 0, 1, "shift_jis")[1] == "source_byte_encoding_unsupported"


def test_byte_coordinate_verifier_accepts_exact_optional_location():
    text = "政策扶持"
    raw = text.encode("utf-8")
    location, reason = compute_source_byte_span(text, raw, 0, 2, "utf-8")
    evidence = {"start_char": 0, "end_char": 2, **location, "source_byte_location_status": "verified"}
    assert reason is None
    assert validate_source_byte_span(evidence, text, raw, "utf-8") == (True, "verified")


def test_byte_coordinate_verifier_rejects_tampered_offsets_and_status():
    text = "政策扶持"
    raw = text.encode("utf-8")
    evidence = {
        "start_char": 0, "end_char": 2, "source_byte_start": 1,
        "source_byte_end": 7, "source_byte_encoding": "utf-8",
        "source_byte_location_status": "verified",
    }
    valid, reason = validate_source_byte_span(evidence, text, raw, "utf-8")
    assert not valid
    assert reason == "source_byte_coordinates_mismatch"


def test_extraction_location_adapter_counts_and_marks_evidence_refs():
    text = "甲公告：产品涨价10%。"
    raw = text.encode("utf-8")
    start = text.index("涨价")
    rows = [{"evidence_refs": [{"start_char": start, "end_char": start + 2}]}]
    counts = _attach_source_byte_locations(rows, text=text, content=raw, encoding="utf-8")
    ref = rows[0]["evidence_refs"][0]
    assert counts == {"requested": 1, "verified": 1}
    assert ref["source_byte_location_status"] == "verified"
    assert raw[ref["source_byte_start"]:ref["source_byte_end"]].decode("utf-8") == "涨价"


def test_extraction_location_adapter_preserves_unknown_instead_of_guessing():
    text = "中文"
    rows = [{"evidence_refs": [{"start_char": 0, "end_char": 1}]}]
    counts = _attach_source_byte_locations(rows, text=text, content=b"not-the-decoded-source", encoding="utf-8")
    ref = rows[0]["evidence_refs"][0]
    assert counts == {"requested": 1, "unknown": 1}
    assert ref["source_byte_location_status"] == "unknown"
    assert ref["source_byte_location_reason"] == "source_byte_text_decode_mismatch"
    assert "source_byte_start" not in ref

