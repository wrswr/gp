"""Pending T3 assertions for point-in-time industry-relative shape context.

These tests are authored for the later unified acceptance run and were not
executed during the implementation freeze.
"""
import hashlib
from datetime import datetime, timedelta, timezone

from research.knowledge_graph.industry_context import (
    INDUSTRY_CONTEXT_VERSION,
    _effective_at,
    compute_relative_log_excess_sequence,
    resolve_pit_industry_benchmark,
)
from research.knowledge_graph.retrieval import _rank_hits
from research.knowledge_graph.contracts import sha256_json
from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.store import KnowledgeGraphStore


def _bar(instrument_id: str, day: str, close: float, *, bar_id: str | None = None):
    return {
        "schema_version": 1, "revision": 1,
        "bar_id": bar_id or f"{instrument_id}-{day}",
        "code": instrument_id.split(":", 1)[-1], "exchange": instrument_id.split(":", 1)[0],
        "trade_date": day, "frequency": "1d", "open": close, "high": close,
        "low": close, "close": close, "volume": 100, "amount": close * 100,
        "trade_status": "traded", "source_id": "fixture", "collected_at": f"{day}T16:00:00+08:00",
        "price_basis": "raw", "adjustment_version": "none", "quality_status": "valid",
        "row_sha256": "a" * 64, "metadata": {"instrument_id": instrument_id},
    }


class _EmptyStore:
    def iter_records(self, record_type=None, **filters):
        return iter(())


def _pit_mapping_fixture(root, *, membership_first_seen_at: str | None = None, extra_industry: bool = False):
    root.mkdir(parents=True, exist_ok=True)
    store = KnowledgeGraphStore(root, allowed_root=root.parent)
    service = KnowledgeGraphResearchService(store)
    observed_at = datetime.now(timezone.utc)
    anchor = observed_at + timedelta(days=2)
    published_at = observed_at - timedelta(days=5)
    source = {
        "schema_version": 1, "revision": 1, "doc_id": "industry-mapping-source",
        "source_id": "industry-catalog-fixture", "content_sha256": "a" * 64,
        "published_at": published_at.isoformat(), "first_seen_at": published_at.isoformat(),
        "time_precision": "instant", "capture_status": "captured",
        "license_scope": "internal_research",
    }
    store.append("source_document", source, pit_anchor_at=anchor.isoformat())
    for dataset in ("company_documents", "instrument_master"):
        service.review_source_permission(
            source["doc_id"], dataset=dataset, approved_for_research=True,
            reviewer_ref="fixture-reviewer", reason="isolated T3 fixture",
            evidence_sha256=source["content_sha256"],
        )

    industry_ids = ["industry:energy"]
    if extra_industry:
        industry_ids.append("industry:materials")
    for industry_id in industry_ids:
        entity = {
            "schema_version": 1, "revision": 1, "entity_id": industry_id,
            "entity_type": "industry", "canonical_name": industry_id,
            "aliases": [], "valid_from": published_at.isoformat(),
            "published_at": published_at.isoformat(), "first_seen_at": published_at.isoformat(),
            "time_precision": "instant", "state": "active",
            "source_refs": [{"doc_id": source["doc_id"], "content_sha256": source["content_sha256"]}],
        }
        store.append("entity", entity, pit_anchor_at=anchor.isoformat())
    benchmark = {
        "schema_version": 1, "revision": 1, "instrument_id": "SSE:000001",
        "code": "000001", "exchange": "SSE", "name": "fixture benchmark",
        "valid_from": "2000-01-01", "listing_date": "2000-01-01",
        "knowledge_at": published_at.isoformat(), "knowledge_precision": "instant",
        "state": "active", "source_id": source["source_id"],
    }
    store.append("instrument", benchmark, pit_anchor_at=anchor.isoformat())

    def append_relation(relation_id, subject_id, predicate, object_id, *, first_seen_at=None):
        matched_text = "Synthetic evidence for point-in-time industry mapping."
        relation = {
            "schema_version": 1, "revision": 1, "relation_id": relation_id,
            "subject_id": subject_id, "predicate": predicate, "object_id": object_id,
            "state": "implemented", "valid_from": published_at.isoformat(),
            "published_at": published_at.isoformat(),
            "first_seen_at": first_seen_at or published_at.isoformat(),
            "time_precision": "instant", "review_status": "reviewed",
            "metadata": {"review_audit": [{
                "review_status": "reviewed",
                "reviewed_at": (published_at + timedelta(days=1)).isoformat(),
            }]},
            "evidence_refs": [{
                "doc_id": source["doc_id"],
                "source_id": source["source_id"],
                "content_sha256": source["content_sha256"],
                "start_char": 0,
                "end_char": len(matched_text),
                "matched_text": matched_text,
                "matched_text_sha256": hashlib.sha256(matched_text.encode("utf-8")).hexdigest(),
            }],
        }
        store.append("relation", relation, pit_anchor_at=(anchor + timedelta(days=1)).isoformat())

    append_relation(
        "membership-energy", "SSE:600000", "industry_membership", industry_ids[0],
        first_seen_at=membership_first_seen_at,
    )
    if extra_industry:
        append_relation("membership-materials", "SSE:600000", "industry_membership", industry_ids[1])
    for industry_id in industry_ids:
        append_relation(f"benchmark-{industry_id}", industry_id, "industry_benchmark", benchmark["instrument_id"])
    return store, anchor, benchmark


def test_industry_mapping_is_unknown_without_reviewed_pit_relations_and_never_guesses():
    result = resolve_pit_industry_benchmark(
        _EmptyStore(), instrument_id="SSE:600000", anchor_at="2026-11-06T16:00:00+08:00",
    )
    assert result["status"] == "unknown"
    assert result["reason"] == "pit_industry_membership_missing"
    assert result["requested"] == 1 and result["available"] == 0


def test_industry_mapping_resolves_exact_reviewed_pit_chain_and_hashes_all_refs(tmp_path):
    store, anchor, benchmark = _pit_mapping_fixture(tmp_path)
    result = resolve_pit_industry_benchmark(
        store, instrument_id="SSE:600000", anchor_at=anchor.isoformat(),
    )
    assert result["status"] == "available"
    assert result["industry_entity_id"] == "industry:energy"
    assert result["benchmark_instrument_id"] == benchmark["instrument_id"]
    assert len(result["mapping_refs"]) == 4
    assert result["mapping_sha256"] == sha256_json(result["mapping_refs"])


def test_industry_mapping_rejects_future_knowledge_and_conflicting_destinations(tmp_path):
    future_root = tmp_path / "future"
    future_store, future_anchor, _ = _pit_mapping_fixture(
        future_root,
        membership_first_seen_at=(datetime.now(timezone.utc) + timedelta(days=4)).isoformat(),
    )
    future = resolve_pit_industry_benchmark(
        future_store, instrument_id="SSE:600000", anchor_at=future_anchor.isoformat(),
    )
    conflict_store, conflict_anchor, _ = _pit_mapping_fixture(tmp_path / "conflict", extra_industry=True)
    conflict = resolve_pit_industry_benchmark(
        conflict_store, instrument_id="SSE:600000", anchor_at=conflict_anchor.isoformat(),
    )
    assert future["status"] == "unknown"
    assert future["reason"] == "pit_industry_membership_missing"
    assert future["exclusions"]["record_not_available_asof:first_seen_at_after_anchor"] == 1
    assert future["requested"] == 1 and future["available"] == 0
    assert conflict["status"] == "unknown"
    assert conflict["reason"] == "pit_industry_membership_conflict"
    assert conflict["requested"] == 1 and conflict["available"] == 0


def test_industry_relation_effective_interval_is_half_open_and_anchor_local():
    relation = {"time_precision": "date", "valid_from": "2026-11-06", "valid_to": "2026-11-08"}
    assert _effective_at(relation, "2026-11-06T09:30:00+08:00") is True
    assert _effective_at(relation, "2026-11-07T15:00:00+08:00") is True
    assert _effective_at(relation, "2026-11-08T09:30:00+08:00") is False
    assert _effective_at({**relation, "valid_from": "2026-11-07"}, "2026-11-06T15:00:00+08:00") is False


def test_relative_series_computes_close_to_close_log_excess_on_exact_sessions():
    stock = [
        _bar("SSE:600000", "2026-11-05", 10.0),
        _bar("SSE:600000", "2026-11-06", 11.0),
        _bar("SSE:600000", "2026-11-09", 11.0),
    ]
    benchmark = [
        _bar("SSE:000001", "2026-11-05", 100.0),
        _bar("SSE:000001", "2026-11-06", 105.0),
        _bar("SSE:000001", "2026-11-09", 105.0),
    ]
    result = compute_relative_log_excess_sequence(
        stock, benchmark, stock_instrument_id="SSE:600000",
        benchmark_instrument_id="SSE:000001", expected_price_basis="raw",
    )
    assert result["status"] == "available"
    assert result["method_version"] == INDUSTRY_CONTEXT_VERSION
    assert result["requested_sessions"] == result["matched_sessions"] == 3
    assert result["return_count"] == 2
    assert result["trade_dates"] == ["2026-11-06", "2026-11-09"]
    assert result["sequence_sha256"] == sha256_json({
        "version": INDUSTRY_CONTEXT_VERSION,
        "stock_instrument_id": "SSE:600000",
        "benchmark_instrument_id": "SSE:000001",
        "price_basis": "raw",
        "dates": ["2026-11-06", "2026-11-09"],
        "values": result["log_excess_returns"],
    })


def test_relative_series_keeps_missing_duplicate_and_basis_mismatch_unknown():
    stock = [
        _bar("SSE:600000", "2026-11-05", 10.0),
        _bar("SSE:600000", "2026-11-06", 11.0),
        _bar("SSE:600000", "2026-11-09", 11.0),
    ]
    benchmark = [
        _bar("SSE:000001", "2026-11-05", 100.0),
        _bar("SSE:000001", "2026-11-09", 105.0),
    ]
    missing = compute_relative_log_excess_sequence(
        stock, benchmark, stock_instrument_id="SSE:600000",
        benchmark_instrument_id="SSE:000001", expected_price_basis="raw",
    )
    duplicate = compute_relative_log_excess_sequence(
        stock, [*benchmark, _bar("SSE:000001", "2026-11-09", 106.0, bar_id="duplicate")],
        stock_instrument_id="SSE:600000", benchmark_instrument_id="SSE:000001",
        expected_price_basis="raw",
    )
    wrong_basis = compute_relative_log_excess_sequence(
        stock, [{**row, "price_basis": "qfq"} for row in [
            _bar("SSE:000001", "2026-11-05", 100.0),
            _bar("SSE:000001", "2026-11-06", 105.0),
            _bar("SSE:000001", "2026-11-09", 105.0),
        ]], stock_instrument_id="SSE:600000", benchmark_instrument_id="SSE:000001",
        expected_price_basis="raw",
    )
    assert missing["status"] == duplicate["status"] == wrong_basis["status"] == "unknown"
    assert missing["requested_sessions"] == 3 and missing["matched_sessions"] < 3


def test_relative_series_rejects_adjustment_version_changes_inside_a_window():
    stock = [
        _bar("SSE:600000", "2026-11-05", 10.0),
        _bar("SSE:600000", "2026-11-06", 11.0),
        _bar("SSE:600000", "2026-11-09", 11.0),
    ]
    changed_benchmark = [
        _bar("SSE:000001", "2026-11-05", 100.0),
        {**_bar("SSE:000001", "2026-11-06", 105.0), "adjustment_version": "other-version"},
        _bar("SSE:000001", "2026-11-09", 105.0),
    ]
    result = compute_relative_log_excess_sequence(
        stock, changed_benchmark, stock_instrument_id="SSE:600000",
        benchmark_instrument_id="SSE:000001", expected_price_basis="raw",
    )
    assert result["status"] == "unknown"
    assert result["exclusions"]["benchmark_adjustment_version_inconsistent"] == 1


def test_relative_context_hit_is_auditable_but_does_not_change_shape_score():
    mapping_refs = [
        {"record_type": "relation", "record_id": "membership", "revision": 1, "payload_sha256": "a" * 64},
        {"record_type": "entity", "record_id": "industry", "revision": 1, "payload_sha256": "b" * 64},
        {"record_type": "relation", "record_id": "benchmark-map", "revision": 1, "payload_sha256": "c" * 64},
        {"record_type": "instrument", "record_id": "SSE:000001", "revision": 1, "payload_sha256": "d" * 64},
    ]
    benchmark_refs = [
        {"record_type": "bar", "record_id": f"benchmark-{i}", "revision": 1, "payload_sha256": str(i) * 64}
        for i in (1, 2, 3)
    ]
    context = {
        "status": "available", "reason": None, "method_version": INDUSTRY_CONTEXT_VERSION,
        "industry_entity_id": "industry", "benchmark_instrument_id": "SSE:000001",
        "requested_return_points": 2, "matched_return_points": 2, "relative_shape_rmse": 0.012,
        "query_sequence_sha256": "e" * 64, "case_sequence_sha256": "f" * 64,
        "query_mapping_sha256": "1" * 64, "case_mapping_sha256": sha256_json(mapping_refs),
        "case_mapping_refs": mapping_refs, "case_benchmark_bar_refs": benchmark_refs,
        "case_benchmark_bar_refs_sha256": sha256_json(benchmark_refs),
    }
    accepted, rejected = _rank_hits([{
        "case_id": "case-a", "score": 0.75, "relative_industry": context,
    }])
    assert rejected == {}
    assert accepted[0]["score"] == 0.75
    assert accepted[0]["relative_industry"] == context

    tampered = {**context, "case_mapping_sha256": "0" * 64}
    rejected_hits, rejected_counts = _rank_hits([{
        "case_id": "case-a", "score": 0.75, "relative_industry": tampered,
    }])
    assert rejected_hits == []
    assert rejected_counts == {"invalid_relative_industry_available_context": 1}
