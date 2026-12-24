from datetime import datetime, timezone

from webui.services.data_integrity_audit import build_data_integrity_audit


def test_audit_distinguishes_frozen_qfq_gap_from_saved_watchlist_samples():
    result = build_data_integrity_audit(
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
        worker_status={
            "last_attempt_trade_date": "20261223",
            "last_run_at": "2026-12-23T11:00:00+00:00",
            "last_result_detail": {
                "trade_date": "20261223",
                "manifest": {
                    "status": "ready",
                    "coverage": {"expected_n": 4, "observed_n": 4, "eligible_n": 4, "errors": []},
                    "persistence": {
                        "table": "market_daily", "input_rows": 4, "written_rows": 4,
                        "created_at": "2026-12-23T11:00:00+00:00",
                        "research_cache": {"canonical_rows_written": 3, "blocked_basis_unknown": ["600460"]},
                    },
                },
                "source_details": {
                    "security_identity": {"status": "ready", "verified_non_st": 4, "unknown": 0},
                    "providers": {"eastmoney": {
                        "stocks_attempted": 4, "returned": 0, "circuit_open": 2,
                        "empty_or_invalid": 1, "request_error": 1,
                    }},
                },
                "qfq_coverage": {
                    "stocks_requested": 4, "complete_codes": ["000001"],
                    "missing_codes": ["000002", "000003", "000004"],
                    "available_for_next_freeze_codes": ["000002", "000003"],
                    "frozen_cutoff_at": "2026-12-23T10:00:00+00:00",
                    "reasons_by_code": {"000002": "bar_received_after_freeze", "000003": "bar_received_after_freeze"},
                },
                "auxiliary_datasets": {
                    "turnover_rate": {"status": "complete", "stocks_requested": 4, "collection_observed": 4, "source": "baostock"},
                    "cyq_distribution": {"status": "disabled"},
                    "unlock_schedule": {"status": "blocked", "reason_codes": ["contract_missing"]},
                },
            },
        },
        watchlist_status={
            "success": True, "day": "20261223", "target_date": "2026-12-24", "total": 2,
            "single_forecast_count": 2, "track_forecast_count": 2,
            "chart_sample_count": 2, "composite_count": 2, "reasons": {},
        },
        market_intelligence_snapshot={
            "payload": {
                "updated_at": "2026-12-23T11:59:30+00:00",
                "jinshi": [{"title": "news"}], "ths_news": [], "sina_news": [], "eastmoney_news": [],
                "eastmoney": {"industry_boards": [], "concept_boards": [], "money_boards": [],
                              "hot_stocks": [], "top_gainers": [], "changes": []},
                "errors": {"eastmoney_money_boards": "eastmoney_clist_retry_backoff"},
            },
            "age_seconds": 30,
            "ttl_seconds": 180,
        },
        market_pulse_snapshot=None,
        policy_snapshot=None,
        sync_summary={"lhb": {"ok": 1, "failed": 1}},
    )

    by_id = {row["id"]: row for row in result["items"]}
    assert by_id["eod-roster"]["state"] == "complete"
    assert by_id["eod-frozen-snapshot"]["state"] == "complete"
    assert by_id["security-identity"]["state"] == "complete"
    assert by_id["qfq-frozen"]["state"] == "partial"
    assert "冻结后补齐" in by_id["qfq-frozen"]["reason"]
    assert by_id["eod-persistence"]["state"] == "partial"
    assert "复权口径未知拦下 1 只" in by_id["eod-persistence"]["reason"]
    assert by_id["watchlist-formal"]["state"] == "complete"
    assert by_id["watchlist-composite"]["completion_pct"] == 100
    assert by_id["provider-eastmoney"]["state"] == "missing"
    assert by_id["feed-eastmoney_money_boards"]["state"] == "missing"
    assert by_id["aux-turnover_rate"]["state"] == "complete"
    assert by_id["aux-cyq_distribution"]["state"] == "not_expected"
    assert by_id["aux-unlock_schedule"]["state"] == "missing"
    assert result["summary"]["status_counts"]["complete"] > 0
    assert result["summary"]["status_counts"]["partial"] > 0
    assert result["summary"]["status_counts"]["missing"] > 0
    assert result["summary"]["excluded_count"] >= 1
    assert result["summary"]["weighted_completion_pct"] < 100
    assert result["read_only"] is True


def test_empty_or_unobserved_data_is_not_falsely_marked_failed():
    result = build_data_integrity_audit(
        worker_status={},
        watchlist_status={"success": True, "total": 0},
        market_intelligence_snapshot=None,
        market_pulse_snapshot=None,
        policy_snapshot=None,
        sync_summary={},
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
    )

    assert result["summary"]["status_counts"]["unverified"] >= 5
    assert result["summary"]["status_counts"]["missing"] == 0
    assert any(row["state"] == "not_expected" for row in result["items"])


def test_qfq_fallback_counts_existing_complete_bars_as_available():
    result = build_data_integrity_audit(
        worker_status={"last_result_detail": {"auxiliary_datasets": {
            "review_qfq_fallback": {
                "stocks": {
                    "000001": {"status": "already_complete"},
                    "000002": {"status": "written"},
                    "000003": {"status": "blocked_basis_unknown"},
                },
                "rows_written": 12,
            },
        }}},
        watchlist_status={"success": True, "total": 0},
        market_intelligence_snapshot=None,
        market_pulse_snapshot=None,
        policy_snapshot=None,
        sync_summary={},
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
    )
    row = next(item for item in result["items"] if item["id"] == "aux-review_qfq_fallback")
    assert row["completed"] == 2
    assert row["total"] == 3
    assert "前复权可用 2/3 只" in row["reason"]


def test_tushare_batch_rows_are_not_divided_by_watchlist_attempt_count():
    result = build_data_integrity_audit(
        worker_status={"last_attempt_trade_date": "20261223", "last_result_detail": {
            "trade_date": "20261223",
            "source_details": {"providers": {"tushare_batch": {
                "stocks_attempted": 53, "returned": 5575,
            }}},
            "market_wide_daily": {
                "status": "complete", "expected_rows": 3048, "received_rows": 3048,
                "status_identity": "ready",
                "provider_response_sha256": "a" * 64,
                "field_coverage": {"required_fields_status": "ready"},
                "universe": {"provider_rows": 5575},
                "market_scan_freeze": {
                    "status": "blocked", "reason": "market_batch_or_session_unverified",
                },
            },
        }},
        watchlist_status={"success": True, "total": 0},
        market_intelligence_snapshot=None,
        market_pulse_snapshot=None,
        policy_snapshot=None,
        sync_summary={},
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
    )

    by_id = {row["id"]: row for row in result["items"]}
    tushare = by_id["provider-tushare_batch"]
    assert tushare["state"] == "complete"
    assert (tushare["completed"], tushare["total"]) == (3048, 3048)
    assert "5575 行" in tushare["reason"]
    assert "候选名单 53 只属于另一统计口径" in tushare["reason"]
    assert "5575/53" not in tushare["reason"]
    assert by_id["market-wide-freeze"]["state"] == "missing"
    assert "market_batch_or_session_unverified" in by_id["market-wide-freeze"]["reason"]


def test_tushare_batch_without_validated_market_rows_remains_unverified():
    result = build_data_integrity_audit(
        worker_status={"last_result_detail": {"source_details": {"providers": {
            "tushare_batch": {"stocks_attempted": 53, "returned": 5575},
        }}}},
        watchlist_status={"success": True, "total": 0},
        market_intelligence_snapshot=None,
        market_pulse_snapshot=None,
        policy_snapshot=None,
        sync_summary={},
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
    )

    row = next(item for item in result["items"] if item["id"] == "provider-tushare_batch")
    assert row["state"] == "unverified"
    assert row["completed"] is None and row["total"] is None
    assert "单位不同" in row["reason"]


def test_tushare_equal_row_count_with_invalid_fields_is_not_complete():
    result = build_data_integrity_audit(
        worker_status={"last_result_detail": {
            "source_details": {"providers": {"tushare_batch": {
                "stocks_attempted": 53, "returned": 3055,
            }}},
            "market_wide_daily": {
                "status": "complete", "expected_rows": 3048, "received_rows": 3048,
                "status_identity": "ready", "provider_response_sha256": "a" * 64,
                "field_coverage": {"required_fields_status": "invalid"},
            },
        }},
        watchlist_status={"success": True, "total": 0},
        market_intelligence_snapshot=None,
        market_pulse_snapshot=None,
        policy_snapshot=None,
        sync_summary={},
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
    )

    row = next(item for item in result["items"] if item["id"] == "provider-tushare_batch")
    assert row["state"] == "partial"
    assert (row["completed"], row["total"]) == (3048, 3048)
    assert "必需字段 invalid" in row["reason"]


def test_blocked_eod_manifest_keeps_roster_coverage_separate_from_frozen_snapshot():
    result = build_data_integrity_audit(
        worker_status={"last_attempt_trade_date": "20261223", "last_result_detail": {
            "trade_date": "20261223",
            "manifest": {"status": "blocked_data", "coverage": {
                "expected_n": 53, "observed_n": 53, "eligible_n": 53, "errors": [],
            }},
        }},
        watchlist_status={"success": True, "total": 0},
        market_intelligence_snapshot=None,
        market_pulse_snapshot=None,
        policy_snapshot=None,
        sync_summary={},
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
    )

    by_id = {item["id"]: item for item in result["items"]}
    assert by_id["eod-roster"]["state"] == "complete"
    assert (by_id["eod-roster"]["completed"], by_id["eod-roster"]["total"]) == (53, 53)
    assert by_id["eod-frozen-snapshot"]["state"] == "missing"
    assert (by_id["eod-frozen-snapshot"]["completed"], by_id["eod-frozen-snapshot"]["total"]) == (0, 1)
