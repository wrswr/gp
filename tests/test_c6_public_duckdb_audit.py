from datetime import date

from scripts.research_c6_public_duckdb_audit import (
    audit_bar_key_uniqueness,
    classify_missing_ohlc_row,
    summarize_exchange_coverage,
)


class _FakeAggregateResult:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return self.value


class _FakeConnection:
    def __init__(self, value):
        self.value = value
        self.query = None

    def execute(self, query):
        self.query = query
        return _FakeAggregateResult(self.value)


def test_key_uniqueness_uses_grouped_duplicate_scan_and_returns_scalar_counts():
    connection = _FakeConnection((0, 0))

    result = audit_bar_key_uniqueness(connection, 14_496_343, "512MB")

    assert "GROUP BY security_id, trade_date HAVING count(*) > 1" in connection.query
    assert "COUNT(DISTINCT" not in connection.query
    assert result == {
        "status": "verified_unique",
        "rows": 14_496_343,
        "duplicate_key_groups": 0,
        "duplicate_rows": 0,
        "memory_limit": "512MB",
        "threads": 1,
        "method": "grouped_duplicate_key_scan",
    }


def test_key_uniqueness_reports_duplicate_groups_and_excess_rows():
    connection = _FakeConnection((2, 3))

    result = audit_bar_key_uniqueness(connection, 14_496_343)

    assert result["status"] == "duplicates_found"
    assert result["duplicate_key_groups"] == 2
    assert result["duplicate_rows"] == 3


def test_exchange_coverage_matches_declared_sh_sz_scope_without_claiming_pit_completeness():
    result = summarize_exchange_coverage([
        ("SSE", 2400, 2399),
        ("SZSE", 3000, 2998),
    ])

    assert result["observed_exchanges"] == ["SSE", "SZSE"]
    assert result["missing_declared_exchanges"] == []
    assert result["known_exchange_outside_declared_scope"] == ["BSE"]
    assert result["coverage_status"] == "declared_scope_observed_completeness_unproven"
    assert "does not prove point-in-time" in result["scope_note"]


def test_no_trade_shaped_missing_ohlc_record_is_not_mislabeled_as_proven_suspension():
    result = classify_missing_ohlc_row((
        "CN:SZSE:000022", date(2018, 12, 26), "SZSE", "000022", 0,
        None, None, None, None, None, None,
    ))

    assert result["classification"] == "no_trade_flag_and_no_ohlc"
    assert result["missing_ohlc_fields"] == ["open", "high", "low", "close"]
    assert "BaoStock API's documented suspension code" in result["interpretation"]
    assert "source authenticity is unconfirmed" in result["interpretation"]


def test_missing_ohlc_with_trade_or_turnover_evidence_requires_manual_review():
    result = classify_missing_ohlc_row((
        "CN:SZSE:000022", date(2018, 12, 26), "SZSE", "000022", 0,
        100.0, 1200.0, None, 10.0, 9.0, 9.5,
    ))

    assert result["classification"] == "requires_manual_review"
    assert "exclude from scoring" in result["interpretation"]
