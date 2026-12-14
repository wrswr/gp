from __future__ import annotations

from datetime import date
import time

import pandas as pd


def test_eastmoney_adapter_preserves_requested_year_range(monkeypatch):
    from data_store import efinance_fallback, stock_universe
    from data_store.eastmoney_flow_history_adapter import EastmoneyFlowHistoryAdapter

    seen = {}
    monkeypatch.setattr(
        "data_store.source_rights_gate.require_source_rights",
        lambda *args, **kwargs: seen.setdefault("rights", (args, kwargs)),
    )
    monkeypatch.setattr(stock_universe, "is_current_stock_universe_member", lambda *_args: True)

    frame = pd.DataFrame([
        {"date": "2025-12-15", "code": "600460", "name": "士兰微", "net_amount": 100.0},
        {"date": "2026-06-01", "code": "600460", "name": "士兰微", "net_amount": 200.0},
        {"date": "2026-12-11", "code": "600460", "name": "士兰微", "net_amount": 300.0},
    ])
    frame.attrs["source_fetch_status"] = "ready"

    def fetch(code, *, limit, purpose):
        seen["fetch"] = (code, limit, purpose)
        return frame

    monkeypatch.setattr(efinance_fallback, "fetch_efinance_moneyflow_history", fetch)
    batch = EastmoneyFlowHistoryAdapter().acquire(
        "capital_flow",
        {"code": "600460.SH", "start_date": "2025-12-14", "end_date": "2026-12-11", "history_limit": 400},
    )

    assert batch.status == "ready"
    assert len(batch.records) == 3
    assert [row["trade_date"] for row in batch.records] == ["2026-12-11", "2026-06-01", "2025-12-15"]
    assert seen["fetch"] == ("600460", 400, "historical_research")
    assert seen["rights"][0] == ("eastmoney", "sentiment", "historical_research")


def test_moneyflow_source_revision_is_quarantined_without_overwrite(monkeypatch):
    import sqlite3
    from contextlib import nullcontext

    from data_store import external_moneyflow_repo, schema, stock_universe

    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    schema.migrate(conn)
    monkeypatch.setattr(external_moneyflow_repo, "get_conn", lambda: conn)
    monkeypatch.setattr(external_moneyflow_repo, "sqlite_write_scope", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(stock_universe, "is_current_stock_universe_member", lambda *_args: True)

    def row(main, raw_revision):
        return {
            "source_id": "eastmoney_efinance", "ts_code": "600460.SH", "trade_date": "2026-12-11",
            "name": "士兰微", "net_flow_amount_cny": main, "amount_unit": "CNY",
            "flow_basis": "provider_order_size_net_proxy", "source_url": "https://data.eastmoney.com/zjlx/600460.html",
            "captured_at": "2026-12-12T01:00:00+08:00", "provider_published_at": None,
            "raw_record": {"net_amount": main, "revision": raw_revision},
            "buy_super_large_net_cny": main, "buy_large_net_cny": 0.0,
            "buy_medium_net_cny": 0.0, "buy_small_net_cny": 0.0,
        }

    first = external_moneyflow_repo.append_efinance_observations([row(100.0, 1)])
    revised = external_moneyflow_repo.append_efinance_observations([row(120.0, 2)])

    canonical = conn.execute(
        "SELECT net_amount_cny FROM external_moneyflow_observation WHERE source_id='eastmoney_efinance'"
    ).fetchone()[0]
    quarantined = conn.execute(
        "SELECT COUNT(*) FROM external_moneyflow_conflict_observation"
    ).fetchone()[0]
    bucket_rows = conn.execute(
        "SELECT COUNT(*) FROM external_moneyflow_order_size_observation"
    ).fetchone()[0]
    assert first["inserted"] == 1
    assert revised["conflicts"]
    assert canonical == 100.0
    assert quarantined == 1
    assert bucket_rows == 1


def test_backfill_gap_count_uses_full_unresolved_count_not_capped_examples():
    from scripts.backfill_eastmoney_moneyflow_year import _archive_completeness

    result = _archive_completeness({
        "conflict_audit_available": True,
        "unresolved_session_eligibility_days": 20,
        "unresolved_session_examples": [f"2026-01-{day:02d}" for day in range(1, 16)],
        "missing_net_on_supported_active_days": ["2026-02-02", "2026-02-03"],
        "missing_verified_buckets_on_supported_active_days": ["2026-02-04"],
        "conflict_rows": 0,
    })

    assert result["net_missing_or_unclassified_session_count"] == 22
    assert result["bucket_missing_or_unclassified_session_count"] == 21
    assert len(result["missing_session_examples"]) == 15
    assert result["net_archive_complete"] is False
    assert result["verified_buckets_complete"] is False


def test_backfill_reports_unknown_when_postwrite_audit_is_incomplete():
    from scripts.backfill_eastmoney_moneyflow_year import _archive_completeness

    result = _archive_completeness({
        "conflict_audit_available": False,
        "unresolved_session_eligibility_days": 0,
        "missing_net_on_supported_active_days": [],
        "missing_verified_buckets_on_supported_active_days": [],
    })

    assert result["net_archive_complete"] is None
    assert result["verified_buckets_complete"] is None
    assert result["net_missing_or_unclassified_session_count"] is None


def test_annual_coverage_uses_per_stock_active_session_intersection():
    from scripts.backfill_eastmoney_moneyflow_year import _session_scope_metrics

    result = _session_scope_metrics(
        official_sessions={"2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"},
        active_sessions={"2026-01-05", "2026-01-06"},
        suspended_sessions={"2026-01-07"},
        unresolved_sessions={"2026-01-08", "2026-01-09"},
        net_dates={"2026-01-05"},
        bucket_history_dates={"2026-01-05"},
        bucket_effective_dates={"2026-01-05"},
        net_record_dates={"2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-10"},
        bucket_record_dates={"2026-01-05", "2026-01-07", "2026-01-10"},
        conflict_dates={"2026-01-06", "2026-01-10"},
        invalid_net_dates={"2026-01-06"},
    )

    assert result["valid_stock_sessions"] == 2
    assert result["net_verified_intersection_days"] == 1
    assert result["verified_bucket_intersection_days"] == 1
    assert result["net_coverage_pct_of_valid_stock_sessions"] == 50.0
    assert result["verified_bucket_coverage_pct_of_valid_stock_sessions"] == 50.0
    assert result["net_missing_on_valid_stock_sessions"] == 1
    assert result["net_invalid_days"] == 1
    assert result["net_record_days_official_nontrading"] == 1
    assert result["net_record_days_on_verified_suspension"] == 1
    assert result["net_record_days_on_unclassified_sessions"] == 1
    assert result["net_record_days_outside_valid_stock_sessions"] == 3
    assert result["bucket_record_days_outside_valid_stock_sessions"] == 2
    assert result["conflict_active_session_days"] == 1
    assert result["conflict_outside_valid_stock_session_days"] == 1


def test_off_scope_records_prevent_complete_archive_even_when_active_dates_are_covered():
    from scripts.backfill_eastmoney_moneyflow_year import _archive_completeness

    result = _archive_completeness({
        "conflict_audit_available": True,
        "unresolved_session_eligibility_days": 0,
        "missing_net_on_supported_active_days": [],
        "missing_verified_buckets_on_supported_active_days": [],
        "net_invalid_days": 0,
        "net_record_days_outside_valid_stock_sessions": 1,
        "bucket_record_days_outside_valid_stock_sessions": 1,
        "conflict_rows": 0,
        "net_record_dates_outside_valid_stock_sessions": ["2026-02-01"],
        "bucket_record_dates_outside_valid_stock_sessions": ["2026-02-01"],
    })

    assert result["net_archive_complete"] is False
    assert result["verified_buckets_complete"] is False
    assert result["net_record_days_outside_valid_stock_sessions"] == 1
    assert "2026-02-01" in result["missing_session_examples"]


def test_annual_summary_aggregates_only_successful_per_stock_database_audits():
    from scripts.backfill_eastmoney_moneyflow_year import _annual_intersection_summary

    summary = _annual_intersection_summary([
        {"audit_complete": True, "post_write_database_audit": {
            "valid_stock_sessions": 4,
            "net_verified_intersection_days": 3,
            "verified_bucket_intersection_days": 2,
            "verified_suspended_days": 1,
            "unresolved_session_eligibility_days": 0,
            "conflict_rows": 0,
        }},
        {"audit_complete": False, "post_write_database_audit": {
            "valid_stock_sessions": 100,
            "net_verified_intersection_days": 100,
            "verified_bucket_intersection_days": 100,
        }},
    ])

    assert summary["audited_stock_count"] == 1
    assert summary["unaudited_stock_count"] == 1
    assert summary["valid_stock_sessions"] == 4
    assert summary["net_coverage_pct_of_valid_stock_sessions"] == 75.0
    assert summary["verified_bucket_coverage_pct_of_valid_stock_sessions"] == 50.0
    assert summary["raw_provider_row_count_used_as_denominator"] is False


def test_conflicted_session_remains_in_archive_count_but_not_usable_coverage():
    from scripts.backfill_eastmoney_moneyflow_year import (
        _annual_intersection_summary, _session_scope_metrics,
    )

    sessions = {"2026-01-05", "2026-01-06"}
    per_stock = _session_scope_metrics(
        official_sessions=sessions,
        active_sessions=sessions,
        suspended_sessions=set(),
        unresolved_sessions=set(),
        net_dates=sessions,
        bucket_history_dates=sessions,
        bucket_effective_dates=sessions,
        net_record_dates=sessions,
        bucket_record_dates=sessions,
        conflict_dates={"2026-01-06"},
        invalid_net_dates=set(),
    )

    assert per_stock["net_verified_intersection_days"] == 2
    assert per_stock["verified_bucket_intersection_days"] == 2
    assert per_stock["net_coverage_pct_of_valid_stock_sessions"] == 100.0
    assert per_stock["verified_bucket_coverage_pct_of_valid_stock_sessions"] == 100.0
    assert per_stock["net_unconflicted_verified_intersection_days"] == 1
    assert per_stock["verified_bucket_unconflicted_intersection_days"] == 1
    assert per_stock["net_conflict_pending_intersection_days"] == 1
    assert per_stock["verified_bucket_conflict_pending_intersection_days"] == 1
    assert per_stock["net_unconflicted_usable_coverage_pct_of_valid_stock_sessions"] == 50.0
    assert per_stock["verified_bucket_unconflicted_usable_coverage_pct_of_valid_stock_sessions"] == 50.0

    summary = _annual_intersection_summary([{
        "audit_complete": True,
        "post_write_database_audit": per_stock,
    }])
    assert summary["net_verified_intersection_days"] == 2
    assert summary["verified_bucket_intersection_days"] == 2
    assert summary["net_unconflicted_verified_intersection_days"] == 1
    assert summary["verified_bucket_unconflicted_intersection_days"] == 1
    assert summary["net_unconflicted_usable_coverage_pct_of_valid_stock_sessions"] == 50.0
    assert summary["verified_bucket_unconflicted_usable_coverage_pct_of_valid_stock_sessions"] == 50.0


def test_historical_fetch_does_not_reuse_current_review_cache(monkeypatch):
    from types import SimpleNamespace
    import sys

    from data_store import efinance_fallback as fallback

    monkeypatch.setattr(
        "data_store.source_rights_gate.require_source_rights",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(fallback, "_bound_efinance_http", lambda: None)
    calls = []
    source_frame = pd.DataFrame([
        {"日期": "2025-12-15", "股票代码": "600460", "股票名称": "士兰微", "主力净流入": 1.0},
        {"日期": "2026-12-11", "股票代码": "600460", "股票名称": "士兰微", "主力净流入": 2.0},
    ])
    fake = SimpleNamespace(stock=SimpleNamespace(
        get_history_bill=lambda code: calls.append(code) or source_frame,
    ))
    monkeypatch.setitem(sys.modules, "efinance", fake)
    with fallback._cache_lock:
        fallback._flow_cache[("600460", "current_review")] = (
            time.monotonic(),
            pd.DataFrame([{
                "date": "2026-12-11", "code": "600460", "name": "士兰微", "net_amount": 2.0,
            }]),
        )
        fallback._flow_failures.pop(("600460", "historical_research"), None)

    result = fallback.fetch_efinance_moneyflow_history(
        "600460", limit=400, purpose="historical_research",
    )

    assert calls == ["600460"]
    assert len(result) == 2
    assert result.attrs["source_fetch_status"] == "ready"
    with fallback._cache_lock:
        fallback._flow_cache.pop(("600460", "current_review"), None)
        fallback._flow_cache.pop(("600460", "historical_research"), None)
        fallback._flow_failures.pop(("600460", "historical_research"), None)


def test_non_json_provider_response_is_not_reported_as_empty(monkeypatch):
    from types import SimpleNamespace
    import json
    import sys

    from data_store import efinance_fallback as fallback

    monkeypatch.setattr(
        "data_store.source_rights_gate.require_source_rights",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(fallback, "_bound_efinance_http", lambda: None)
    fake = SimpleNamespace(stock=SimpleNamespace(
        get_history_bill=lambda _code: (_ for _ in ()).throw(json.JSONDecodeError("bad response", "<html>", 0)),
    ))
    monkeypatch.setitem(sys.modules, "efinance", fake)
    with fallback._cache_lock:
        fallback._flow_failures.pop(("600460", "historical_research"), None)
        fallback._flow_cache.pop(("600460", "historical_research"), None)

    result = fallback.fetch_efinance_moneyflow_history(
        "600460", limit=400, purpose="historical_research",
    )

    assert result.empty
    assert result.attrs["source_fetch_status"] == "unavailable"
    assert result.attrs["source_reason_code"] == "provider_response_invalid_json"
    assert result.attrs["source_error_type"] == "JSONDecodeError"
    with fallback._cache_lock:
        fallback._flow_failures.pop(("600460", "historical_research"), None)


def test_backfill_database_audit_output_is_bounded():
    from scripts.backfill_eastmoney_moneyflow_year import _compact_backing_audit

    dates = [f"2026-01-{day:02d}" for day in range(1, 31)]
    compact = _compact_backing_audit({
        "missing_net_on_supported_active_days": dates,
        "missing_verified_buckets_on_supported_active_days": dates,
        "net_observation_dates": dates,
        "unresolved_session_examples": dates,
        "source_conflicts": [{"trade_date": day} for day in dates],
    })

    assert compact["missing_net_on_supported_active_days_count"] == 30
    assert len(compact["missing_net_on_supported_active_days_examples"]) == 15
    assert compact["net_observation_dates_count"] == 30
    assert len(compact["source_conflicts"]) == 15
    assert compact["source_conflicts_truncated"] == 15
