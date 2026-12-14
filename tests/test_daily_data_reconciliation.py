from __future__ import annotations

import pandas as pd

from data_store.daily_data_reconciliation import reconcile_daily_candidates
from scripts import eod_collector_scheduler


DAY = "2026-11-12"


def _candidate(source: str, *, close: float = 10.0, basis: str = "raw",
               reference_status: str = "known", reference: str = "unadjusted",
               volume: float | None = 1000.0, amount: float | None = 10000.0):
    return {
        "ts_code": "600000.SH",
        "trade_date": "20261112",
        "timestamps": f"{DAY} 00:00:00",
        "open": 9.9,
        "high": max(10.1, close),
        "low": min(9.8, close),
        "close": close,
        "volume": volume,
        "amount": amount,
        "source_id": source,
        "adjustment_basis": basis,
        "adjustment_contract": {
            "adjustment_mode": basis,
            "basis_reference_status": reference_status,
            "basis_reference": reference,
        },
    }


def test_same_basis_sources_are_deduplicated_and_corroborated():
    rows, reports = reconcile_daily_candidates(
        [_candidate("sina"), _candidate("pingan_terminal", close=10.005)],
        source_priority=("sina", "pingan_terminal"),
    )
    assert len(rows) == 1
    assert rows[0]["source_id"] == "sina"
    assert rows[0]["source_reconciliation_status"] == "corroborated"
    assert rows[0]["supporting_sources"] == ["sina", "pingan_terminal"]
    assert reports[0]["candidate_sources"] == ["sina", "pingan_terminal"]


def test_unresolved_two_source_disagreement_is_not_averaged_or_selected():
    rows, reports = reconcile_daily_candidates(
        [_candidate("sina", close=10.0), _candidate("pingan_terminal", close=10.5)],
        source_priority=("sina", "pingan_terminal"),
    )
    assert rows == []
    assert reports[0]["status"] == "conflict_unresolved"
    assert set(reports[0]["conflicting_sources"]) == {"sina", "pingan_terminal"}
    assert {item["close"] for item in reports[0]["candidate_values"]} == {10.0, 10.5}


def test_price_conflict_tolerance_stays_one_tick_for_high_price_shares():
    first = _candidate("sina", close=100.0)
    second = _candidate("pingan_terminal", close=100.05)
    for row, close in ((first, 100.0), (second, 100.05)):
        row.update(open=99.0, high=101.0, low=98.0, close=close)
    rows, reports = reconcile_daily_candidates([first, second], source_priority=("sina", "pingan_terminal"))
    assert rows == []
    assert reports[0]["status"] == "conflict_unresolved"


def test_unique_majority_wins_and_outlier_is_recorded():
    rows, reports = reconcile_daily_candidates(
        [_candidate("sina"), _candidate("pingan_terminal", close=10.005),
         _candidate("eastmoney", close=10.5)],
        source_priority=("eastmoney", "sina", "pingan_terminal"),
    )
    assert rows[0]["source_id"] == "sina"
    assert rows[0]["source_reconciliation_status"] == "majority_agreement"
    assert reports[0]["conflicting_sources"] == ["eastmoney"]


def test_different_or_unverified_adjustment_basis_is_not_compared():
    rows, reports = reconcile_daily_candidates(
        [_candidate("eastmoney", close=10.5, basis="qfq", reference_status="unknown", reference=""),
         _candidate("sina", close=10.0)],
        source_priority=("eastmoney", "sina"),
    )
    assert len(rows) == 1
    assert rows[0]["source_id"] == "eastmoney"
    assert reports[0]["status"] == "sources_not_comparable"


def test_missing_optional_fields_remain_missing():
    rows, _ = reconcile_daily_candidates(
        [_candidate("sina", volume=None, amount=None)], source_priority=("sina",),
    )
    assert rows[0]["volume"] is None
    assert rows[0]["amount"] is None


def test_eod_fetcher_queries_all_configured_sources_and_writes_one_canonical_row(monkeypatch):
    calls = []
    sources = ("sina", "pingan_terminal")
    monkeypatch.setattr(eod_collector_scheduler, "configured_collection_sources", lambda: sources)
    monkeypatch.setattr("time.sleep", lambda *_args, **_kwargs: None)

    def fake_fetch(code, start, end, **kwargs):
        source = kwargs["source_order"][0]
        calls.append(source)
        close = 10.0 if source == "sina" else 10.005
        frame = pd.DataFrame([{
            "timestamps": f"{DAY} 00:00:00", "open": 9.9, "high": 10.1,
            "low": 9.8, "close": close, "volume": 1000.0, "amount": 10000.0,
        }])
        return frame, {
            "source": source,
            "source_attempts": [{"source": source, "status": "returned", "row_count": 1}],
            "adjustment_contract": {
                "provider": source, "adjustment_mode": "raw",
                "basis_reference_status": "known", "basis_reference": "unadjusted",
            },
            "received_at": "2026-11-12T09:00:00+00:00",
        }

    monkeypatch.setattr("data_store.daily_market_data_service.fetch_source_daily", fake_fetch)
    # This test exercises reconciliation after the independently tested ST gate.
    # Supply dated non-ST terminal evidence and disable inbox intake/network.
    monkeypatch.setattr("data_store.pingan_terminal_source.load_eod_day", lambda day: [
        {"ts_code": "600000.SH", "name": "合成股票"}])
    result = eod_collector_scheduler._fetch_daily(
        DAY, [{"ts_code": "600000.SH"}], pingan_import={"status": "synthetic_fixture"})

    assert calls == list(sources)
    assert len(result["rows"]) == 1
    assert result["rows"][0]["source_id"] == "sina"
    assert result["rows"][0]["source_reconciliation_status"] == "corroborated"
    assert result["params"]["source_reconciliation"][0]["candidate_sources"] == list(sources)
