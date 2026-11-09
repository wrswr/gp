"""T2 source-grounded event-value extraction cases; intentionally unrun."""
from __future__ import annotations

import hashlib

import pytest

from research.knowledge_graph.contracts import ContractError
from research.knowledge_graph.extraction import _relation_candidates, extract_batch, extract_event_candidates


ANCHOR = "2026-11-08T16:00:00+08:00"
INSTRUMENT_ID = "SSE:600000"


def _instrument() -> dict:
    known = "2020-01-02T09:00:00+08:00"
    return {
        "schema_version": 1,
        "revision": 1,
        "instrument_id": INSTRUMENT_ID,
        "code": "600000",
        "exchange": "SSE",
        "name": "示例公司",
        "valid_from": known,
        "knowledge_at": known,
        "knowledge_precision": "instant",
        "state": "active",
        "source_id": "synthetic-security-master",
    }


def _source_document(content: bytes, *, doc_id: str, source_id: str) -> dict:
    return {
        "schema_version": 1,
        "revision": 1,
        "doc_id": doc_id,
        "source_id": source_id,
        "content_sha256": hashlib.sha256(content).hexdigest(),
        "published_at": "2026-11-07T10:00:00+08:00",
        "first_seen_at": "2026-11-07T10:01:00+08:00",
        "time_precision": "instant",
        "capture_status": "captured",
        "license_scope": "internal_research",
        "metadata": {"encoding": "utf-8", "instrument_id": INSTRUMENT_ID},
    }


def _extract(text: str, *, entities: list[dict] | None = None) -> dict:
    content = text.encode("utf-8")
    document = _source_document(
        content,
        doc_id="doc-" + hashlib.sha256(content).hexdigest()[:16],
        source_id="synthetic-company-disclosure",
    )
    return extract_event_candidates(
        document,
        content,
        anchor_at=ANCHOR,
        extractor_version="deterministic-rules-test-v1",
        instruments=[_instrument()],
        entities=entities or [],
    )


def _entity(entity_id: str, canonical_name: str) -> dict:
    return {
        "schema_version": 1,
        "revision": 1,
        "entity_id": entity_id,
        "entity_type": "company",
        "canonical_name": canonical_name,
        "aliases": [],
        "valid_from": "2020-01-02T09:00:00+08:00",
        "published_at": "2020-01-02T09:00:00+08:00",
        "first_seen_at": "2020-01-02T09:00:00+08:00",
        "time_precision": "instant",
        "state": "active",
        "source_refs": [{"source_id": "synthetic-entity-master"}],
    }


def _single_price_event(text: str) -> dict:
    result = _extract(text)
    assert result["requested"] == 1
    assert result["eligible"] == 1
    assert result["status"] == "complete"
    price_events = [row for row in result["event_candidates"] if row["event_type"] == "price_change"]
    assert len(price_events) == 1
    return price_events[0]


def test_explicit_price_percentage_is_numeric_and_has_its_own_source_span():
    text = "示例公司产品涨价10%。"
    event = _single_price_event(text)
    assert event["value_type"] == "numeric"
    assert event["value"] == 10.0
    assert event["unit"] == "percent"
    assert event["metadata"]["numeric_value_status"] == "captured_source_explicit"
    value_evidence = event["evidence_refs"][1]
    assert text[value_evidence["start_char"]:value_evidence["end_char"]] == "10%"
    assert hashlib.sha256("10%".encode("utf-8")).hexdigest() == value_evidence["matched_text_sha256"]
    assert value_evidence["content_sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_explicit_price_decrease_uses_source_direction_for_signed_pct_change():
    event = _single_price_event("示例公司产品降价3.5%。")
    assert event["value_type"] == "numeric"
    assert event["value"] == -3.5
    assert event["unit"] == "percent"
    assert event["metadata"]["event_value_direction"] == "down"
    assert event["metadata"]["direction"] == "unknown"  # not a stock forecast direction


def test_price_direction_without_percentage_stays_categorical():
    event = _single_price_event("示例公司产品提价。")
    assert event["value_type"] == "categorical"
    assert event["value"] == "up"
    assert event["unit"] is None
    assert event["metadata"]["numeric_value_status"] == "not_present"


def test_percentage_magnitude_without_explicit_direction_is_not_signed():
    event = _single_price_event("示例公司发布调价通知5%。")
    assert event["value_type"] == "numeric"
    assert event["value"] == 5.0
    assert event["unit"] == "percent_magnitude"
    assert event["metadata"]["event_value_direction"] == "unknown"


def test_explicit_numeric_sign_conflict_does_not_override_source_wording():
    event = _single_price_event("示例公司产品涨价-5%。")
    assert event["value_type"] == "categorical"
    assert event["value"] == "up"
    assert event["metadata"]["numeric_value_status"] == "direction_conflict"
    assert event["metadata"]["numeric_value_missing_reason"] == "explicit_numeric_sign_conflicts_with_price_wording"


def test_multiple_percentages_in_same_clause_are_not_misattributed():
    event = _single_price_event("示例公司产品涨价10%，收入增长20%。")
    assert event["value_type"] == "categorical"
    assert event["value"] == "up"
    assert event["metadata"]["numeric_value_status"] == "ambiguous_multiple_percentages"
    assert event["metadata"]["numeric_value_missing_reason"] == "source_clause_contains_multiple_percentages"
    percentage_spans = event["evidence_refs"][1:]
    assert ["10%", "20%"] == [
        "示例公司产品涨价10%，收入增长20%。"[ref["start_char"]:ref["end_char"]]
        for ref in percentage_spans
    ]


def test_nonlocal_percentage_is_not_assigned_to_price_event():
    event = _single_price_event(
        "同比增长20%，公告披露其他经营事项及上下游行业信息，市场背景还有一段较长且与价格事件无关的说明，在充分描述其他事项后，示例公司产品涨价。"
    )
    assert event["value_type"] == "categorical"
    assert event["value"] == "up"
    assert event["metadata"]["numeric_value_status"] == "percentage_not_local_to_event"
    assert event["metadata"]["numeric_value_missing_reason"] == "percentage_not_within_40_characters_of_price_phrase"


def test_lifecycle_state_is_bound_to_each_event_phrase_not_neighboring_event():
    result = _extract("示例公司签订采购合同后正式投产。")
    by_type = {row["event_type"]: row for row in result["event_candidates"]}
    assert by_type["commercial_contract"]["state"] == "signed"
    assert by_type["production_capacity"]["state"] == "implemented"


def test_immediately_governing_intention_does_not_become_completed_signing():
    result = _extract("示例公司拟签订采购合同。")
    contract = next(row for row in result["event_candidates"] if row["event_type"] == "commercial_contract")
    assert contract["state"] == "intention"


def test_conflicting_state_cues_on_the_same_phrase_remain_unknown():
    result = _extract("示例公司签署终止协议。")
    contract = next(row for row in result["event_candidates"] if row["event_type"] == "commercial_contract")
    assert contract["state"] == "unknown"


def test_relation_uses_pit_normalized_entity_matches_and_keeps_raw_source_span():
    text = "ＡＢＣ公司与测试供应商合作。"
    result = _extract(text, entities=[_entity("company:abc", "ＡＢＣ公司"), _entity("supplier:test", "测试供应商")])
    assert result["entity_scan"]["matched_entities"] == 2
    assert len(result["relation_candidates"]) == 1
    relation = result["relation_candidates"][0]
    assert {relation["subject_id"], relation["object_id"]} == {"company:abc", "supplier:test"}
    evidence = relation["evidence_refs"][0]
    assert text[evidence["start_char"]:evidence["end_char"]] == evidence["matched_text"]
    assert evidence["matched_text"] == text


def test_supplier_customer_requires_transactional_predicate_not_entity_name():
    text = "甲公司向乙公司供货。"
    result = _extract(text, entities=[_entity("company:a", "甲公司"), _entity("company:b", "乙公司")])
    assert len(result["relation_candidates"]) == 1
    assert result["relation_candidates"][0]["predicate"] == "supplier_customer"


def test_relation_rule_denominator_tracks_each_match_and_valid_candidate_outcome():
    text = "甲公司与乙公司合作并投资。"
    result = _extract(text, entities=[_entity("company:a", "甲公司"), _entity("company:b", "乙公司")])

    assert result["relation_rule_matches_requested"] == 2
    assert len(result["relation_match_outcomes"]) == 2
    assert result["relation_match_outcome_counts"] == {"valid_candidate": 2}
    assert result["relation_match_outcomes"][0]["outcome"] == "valid_candidate"
    assert result["relation_match_outcomes"][1]["outcome"] == "valid_candidate"
    assert len(result["relation_candidates"]) == 2
    assert sum(result["relation_match_outcome_counts"].values()) == result["relation_rule_matches_requested"]


def test_relation_rule_denominator_is_aggregated_for_batches():
    text = "甲公司与乙公司合作并投资。"
    content = text.encode("utf-8")
    result = extract_batch(
        [{
            "source_document": _source_document(content, doc_id="doc-rel-batch", source_id="source-rel-batch"),
            "content": content,
        }],
        anchor_at=ANCHOR,
        extractor_version="deterministic-rules-test-v1",
        entities=[_entity("company:a", "甲公司"), _entity("company:b", "乙公司")],
    )

    assert result["relation_rule_matches_requested"] == 2
    assert result["relation_match_outcome_counts"] == {"valid_candidate": 2}
    assert sum(result["relation_match_outcome_counts"].values()) == result["relation_rule_matches_requested"]
    assert len(result["documents"][0]["relation_match_outcomes"]) == 2


def test_relation_rule_denominator_counts_insufficient_entities_per_match():
    result = _extract("甲公司合作并投资。", entities=[_entity("company:a", "甲公司")])

    assert result["relation_rule_matches_requested"] == 2
    assert result["relation_match_outcome_counts"] == {"insufficient_entities": 2}
    assert {row["reason"] for row in result["relation_match_outcomes"]} == {"fewer_than_two_entities"}
    assert result["relation_candidates"] == []


def test_relation_rule_denominator_marks_multi_entity_sets_ambiguous_per_match():
    result = _extract(
        "甲公司与乙公司及丙公司合作并投资。",
        entities=[_entity("company:a", "甲公司"), _entity("company:b", "乙公司"), _entity("company:c", "丙公司")],
    )

    assert result["relation_rule_matches_requested"] == 2
    assert result["relation_match_outcome_counts"] == {"ambiguous_entity_set": 2}
    assert all(row["outcome"] == "ambiguous_entity_set" for row in result["relation_match_outcomes"])
    assert result["relation_candidates"] == []


def test_relation_rule_denominator_marks_invalid_source_evidence_per_match():
    text = "甲公司与乙公司合作并投资。"
    outcomes_candidates, excluded, outcomes = _relation_candidates(
        {"doc_id": "doc-invalid", "source_id": "source-invalid", "content_sha256": "not-a-hash"},
        text,
        [_entity("company:a", "甲公司"), _entity("company:b", "乙公司")],
        ANCHOR,
    )

    assert outcomes_candidates == []
    assert excluded["relation_evidence_invalid"] == 2
    assert len(outcomes) == 2
    assert {row["outcome"] for row in outcomes} == {"invalid_evidence"}


def test_relation_rule_denominator_marks_contract_rejection_per_match(monkeypatch):
    from research.knowledge_graph import contracts

    def reject_relation(record_type, payload):
        if record_type == "relation":
            raise ContractError("test_relation_rejected", "synthetic contract rejection")
        return payload

    monkeypatch.setattr(contracts, "validate_record", reject_relation)
    result = _extract("甲公司与乙公司合作并投资。", entities=[_entity("company:a", "甲公司"), _entity("company:b", "乙公司")])

    assert result["relation_rule_matches_requested"] == 2
    assert result["relation_match_outcome_counts"] == {"invalid_contract": 2}
    assert {row["reason"] for row in result["relation_match_outcomes"]} == {"test_relation_rejected"}
    assert result["relation_candidates"] == []


def test_exact_duplicate_announcements_group_sources_without_losing_denominator():
    text = "示例公司产品涨价10%。"
    content = text.encode("utf-8")
    documents = [
        {"source_document": _source_document(content, doc_id="doc-source-a", source_id="source-a"), "content": content},
        {"source_document": _source_document(content, doc_id="doc-source-b", source_id="source-b"), "content": content},
    ]
    result = extract_batch(
        documents,
        anchor_at=ANCHOR,
        extractor_version="deterministic-rules-test-v1",
        instruments=[_instrument()],
    )
    summary = result["duplicate_summary"]
    assert result["candidate_events"] == 2
    assert summary["candidate_records"] == 2
    assert summary["unique_group_count"] == 1
    assert summary["duplicate_records"] == 1
    assert summary["unidentified_records"] == 0
    assert summary["candidate_records"] == summary["unique_group_count"] + summary["duplicate_records"] + summary["unidentified_records"]
    group = summary["groups"][0]
    assert group["record_type"] == "event"
    assert group["member_count"] == 2
    assert {item["source_id"] for item in group["sources"]} == {"source-a", "source-b"}
