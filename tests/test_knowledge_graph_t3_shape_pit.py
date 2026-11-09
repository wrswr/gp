"""Shape search cases for the unified offline acceptance run."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from research.knowledge_graph.case_indexes import StoredCaseLoader, StoredPriceShapeIndex
from research.knowledge_graph.retrieval import _rank_hits
from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.store import KnowledgeGraphStore


@pytest.fixture
def shape_corpus():
    root = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph"
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root, prefix="t3-shape-") as run_root:
        store = KnowledgeGraphStore(run_root)
        service = KnowledgeGraphResearchService(store)
        now = datetime.now(timezone.utc)
        published_at = (now - timedelta(days=10)).isoformat()
        source = {
            "schema_version": 1, "revision": 1, "doc_id": "shape-synthetic-source",
            "source_id": "shape-fixture", "content_sha256": "a" * 64,
            "published_at": published_at, "first_seen_at": published_at, "time_precision": "instant",
            "capture_status": "captured", "license_scope": "internal_research",
        }
        store.append("source_document", source, pit_anchor_at=now.isoformat())
        review = service.review_source_permission(
            source["doc_id"], dataset="daily_ohlcv", approved_for_research=True,
            reviewer_ref="fixture", reason="synthetic data", evidence_sha256=source["content_sha256"],
        )
        assert review["status"] == "appended"
        reviewed_source = store.get_record("source_document", source["doc_id"])
        bars = []
        for position in range(4):
            collected = now - timedelta(days=6 - position)
            bar = {
                "schema_version": 1, "revision": 1, "bar_id": f"bar-{position}",
                "code": "600000", "exchange": "SSE", "trade_date": collected.date().isoformat(),
                "frequency": "1d", "open": 10, "high": 11, "low": 9, "close": 10,
                "volume": 100, "amount": 1000, "trade_status": "traded", "source_id": source["source_id"],
                "collected_at": collected.isoformat(), "price_basis": "raw", "adjustment_version": "none",
                "quality_status": "valid", "row_sha256": str(position + 1) * 64,
                "metadata": {
                    "instrument_id": "SSE:600000",
                    "source_permission_ref": {
                        "source_doc_id": source["doc_id"], "dataset": "daily_ohlcv",
                        "source_doc_payload_sha256": reviewed_source["payload_sha256"],
                    },
                },
            }
            store.append("bar", bar, pit_anchor_at=now.isoformat())
            bars.append(bar)
        session_dates = sorted(bar["trade_date"] for bar in bars)

        def calendar_resolver(*, exchange, start_day, end_day, as_of):
            if exchange != "SSE":
                return None, None, "trusted_market_calendar_missing_or_incomplete"
            sessions = [day for day in session_dates if start_day.isoformat() <= day <= end_day.isoformat()]
            return sessions, {
                "record_type": "market_calendar", "record_id": "a" * 64,
                "revision": 1, "payload_sha256": "b" * 64,
                "source_doc_id": "synthetic-calendar-source", "source_doc_revision": 1,
                "source_doc_payload_sha256": "c" * 64, "exchange": exchange,
                "start_date": start_day.isoformat(), "end_date": end_day.isoformat(), "as_of": as_of,
            }, None

        index = StoredPriceShapeIndex(store, StoredCaseLoader(store), calendar_resolver=calendar_resolver)
        filters = {
            "instrument_id": "SSE:600000", "shape_frequency": "1d", "shape_price_basis": "raw",
            "minimum_shape_bars": 3, "before_anchor": (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat(),
        }
        yield index, bars, filters


def test_shape_accepts_exact_available_bars_and_preserves_zero_cases(shape_corpus):
    index, bars, filters = shape_corpus
    result = index.search({"frequency": "1d", "price_basis": "raw", "bars": bars}, limit=5, filters=filters)
    assert result.status == "complete"
    assert result.diagnostics["requested_bars"] == result.diagnostics["valid_query_bars"] == 4
    assert result.diagnostics["query_calendar"]["expected_open_sessions"] == 4
    relative = result.diagnostics["relative_industry_context"]
    assert relative["status"] == "unknown"
    assert relative["reason"] == "pit_industry_membership_missing"
    assert relative["requested_sessions"] == 4 and relative["available_sessions"] == 0
    assert relative["included_in_shape_score"] is False
    assert result.diagnostics["case_candidates_before_limit"] == 0


def test_shape_rejects_future_and_modified_bars_with_full_input_counts(shape_corpus):
    index, bars, filters = shape_corpus
    future = datetime.fromisoformat(filters["before_anchor"]) + timedelta(days=1)
    changed_bars = [
        bars[0], {**bars[1], "close": 10.5},
        {**bars[2], "collected_at": future.isoformat()}, bars[3],
    ]
    result = index.search({"frequency": "1d", "price_basis": "raw", "bars": changed_bars}, limit=5, filters=filters)
    assert result.status == "unavailable"
    assert result.diagnostics["requested_bars"] == 4
    assert result.diagnostics["valid_query_bars"] == 2
    assert result.diagnostics["query_excluded"] == {
        "bar_collected_at_after_anchor": 1, "bar_ledger_unverified_asof": 1,
    }


def test_shape_rejects_missing_open_session_without_calendar_backfill(shape_corpus):
    index, bars, filters = shape_corpus
    result = index.search(
        {"frequency": "1d", "price_basis": "raw", "bars": [bars[0], bars[2], bars[3]]},
        limit=5, filters=filters,
    )
    assert result.status == "unavailable"
    assert result.diagnostics["reason"] == "shape_daily_window_not_contiguous"
    assert result.diagnostics["calendar_diagnostics"]["missing_open_sessions"] == [bars[1]["trade_date"]]


def test_shape_fails_closed_when_calendar_resolver_is_missing(shape_corpus):
    index, bars, filters = shape_corpus
    unconfigured = StoredPriceShapeIndex(index.store, index.case_loader)
    result = unconfigured.search(
        {"frequency": "1d", "price_basis": "raw", "bars": bars}, limit=5, filters=filters,
    )
    assert result.status == "unavailable"
    assert result.diagnostics["reason"] == "trusted_market_calendar_resolver_missing"
    assert result.diagnostics["requested_bars"] == result.diagnostics["valid_query_bars"] == 4


def test_shape_rejects_calendar_reference_for_different_scope(shape_corpus):
    index, bars, filters = shape_corpus
    index.calendar_resolver = lambda **kwargs: (
        [bar["trade_date"] for bar in bars],
        {"exchange": "SZSE", "start_date": bars[0]["trade_date"], "end_date": bars[-1]["trade_date"]},
        None,
    )
    result = index.search(
        {"frequency": "1d", "price_basis": "raw", "bars": bars}, limit=5, filters=filters,
    )
    assert result.status == "unavailable"
    assert result.diagnostics["reason"] == "trusted_market_calendar_reference_scope_mismatch"


def test_shape_hit_keeps_calendar_provenance_and_rejects_malformed_ref():
    ref = {
        "record_type": "market_calendar", "record_id": "a" * 64, "revision": 1,
        "payload_sha256": "b" * 64, "source_doc_id": "synthetic-calendar-source",
        "source_doc_revision": 1, "source_doc_payload_sha256": "c" * 64,
        "exchange": "SSE", "start_date": "2026-10-01", "end_date": "2026-10-10",
    }
    accepted, accepted_rejected = _rank_hits(
        [{"case_id": "case-1", "score": 0.9, "market_calendar_ref": ref}],
        require_market_calendar_ref=True,
    )
    assert accepted_rejected == {}
    assert accepted[0]["market_calendar_ref"] == ref

    rejected, rejected_counts = _rank_hits(
        [{"case_id": "case-1", "score": 0.9, "market_calendar_ref": {**ref, "payload_sha256": "bad"}}],
        require_market_calendar_ref=True,
    )
    assert rejected == []
    assert rejected_counts == {"invalid_market_calendar_ref": 1}

    missing, missing_counts = _rank_hits(
        [{"case_id": "case-1", "score": 0.9}], require_market_calendar_ref=True,
    )
    assert missing == []
    assert missing_counts == {"missing_market_calendar_ref": 1}
