"""Offline consumer tests against the reviewed calendar; prices are synthetic."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from analysis.market_regime import forward_returns_for_dates, trailing_changes
from analysis.daily_forecast_service import DailyForecastService
from analysis.quant_contracts import build_kline_input_contract
from analysis.short_term_data_driven_engine import _calibrate_horizon, _compute_pit_features
from data_store.official_calendar import (
    calendar_rows, latest_completed_session, prospective_target_session,
    reviewed_calendar_window,
)
from scripts import eod_collector_scheduler as eod

SH = ZoneInfo("Asia/Shanghai")


def instant(day, clock):
    return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=SH)


def open_days(start, end):
    rows, _ = calendar_rows(start, end)
    return [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d, opened in rows if opened]


@pytest.mark.parametrize("day,clock,completed,next_target", [
    ("2026-12-17", "15:04:59", "2026-12-16", "2026-12-17"),
    ("2026-12-17", "15:05:00", "2026-12-17", "2026-12-18"),
    ("2026-12-28", "15:05:00", "2026-12-28", "2026-12-29"),
    ("2026-12-29", "15:05:00", "2026-12-29", "2026-12-30"),
    ("2026-12-30", "15:05:00", "2026-12-30", "2026-12-31"),
    ("2026-12-31", "15:04:59", "2026-12-30", "2026-12-31"),
    ("2026-12-31", "15:05:00", "2026-12-31", None),
    ("2027-01-01", "15:05:00", None, None),
])
def test_completed_and_next_session(day, clock, completed, next_target):
    at = instant(day, clock)
    assert latest_completed_session(at) == completed
    assert eod._latest_completed_session(at) == completed
    assert prospective_target_session(at) == next_target


def test_review_window_keeps_supported_year_data_at_year_boundary():
    window = reviewed_calendar_window("2026-12-23", before_days=7, after_days=14)
    assert window is not None
    start, end, schedule = window
    assert start == "2026-12-16"
    assert end == "2026-12-31"
    rows, _ = calendar_rows(start, end, schedule=schedule)
    open_dates = [f"{day[:4]}-{day[4:6]}-{day[6:]}" for day, is_open in rows if is_open]
    assert [day for day in open_dates if day > "2026-12-23"][:3] == [
        "2026-12-24", "2026-12-25", "2026-12-28",
    ]
    assert reviewed_calendar_window("2027-01-01") is None


@pytest.mark.parametrize("day,clock,expected", [
    ("2026-12-17", "15:04:59", ["2026-12-17", "2026-12-18", "2026-12-21"]),
    ("2026-12-17", "15:05:00", ["2026-12-18", "2026-12-21", "2026-12-22"]),
    ("2026-12-28", "15:05:00", ["2026-12-29", "2026-12-30", "2026-12-31"]),
    ("2026-12-29", "15:05:00", [None, None, None]),
    ("2026-12-31", "15:04:59", [None, None, None]),
    ("2026-12-31", "15:05:00", [None, None, None]),
])
def test_real_formal_forecast_calendar_contract(day, clock, expected):
    # Synthetic prices; dates come from the reviewed calendar.
    at = instant(day, clock)
    anchor = latest_completed_session(at)
    rows = [{"date": d, "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0}
            for d in open_days("2026-10-01", anchor)[-30:]]
    request_at = (at - timedelta(minutes=1)).isoformat()
    payload = {"code": "600000", "period": "daily", "purpose": "current_review",
               "source": "synthetic_test_fixture", "price_adjustment": "qfq",
               "adjustment_contract": {"adjustment_mode": "qfq", "basis_reference": "synthetic"},
               "request_at": request_at, "received_at": request_at,
               "data_as_of": anchor, "available": True, "data_stale": False,
               "provisional": False, "range_fill_persisted": True, "range_latest_refreshed": True,
               "range_coverage": {"timeline_trusted": True, "complete": True,
                   "coverage_status": "complete", "persisted": True,
                   "latest_refreshed": True, "gap_status": "complete"}, "records": rows}
    snapshot = {"code": "600000", "exchange": "SSE", "anchor_date": anchor, "records": rows,
                "input_contract": build_kline_input_contract(payload, request_at=request_at),
                "origin_mode": "prospective"}
    cal = {
        "exchange": "SSE", "source": "local-reviewed-calendar-test",
        "version": "test-projection", "as_of": "2025-12-23T16:00:00+08:00",
        "covered_from": anchor, "covered_through": "2026-12-31",
        "open_dates": open_days(anchor, "2026-12-31"), "complete": True,
    }
    result = DailyForecastService().predict(snapshot, "zero-return-b0-v1", generated_at=at.isoformat(),
                                            request_id=f"calendar-{day}-{clock}", calendar_ref=cal)
    assert [r["target_date"] for r in result["horizon_results"]] == expected
    if expected[0] is None:
        assert result["target_contract"]["target_resolution"] == "unconfirmed"
        assert "calendar_does_not_cover_three_sessions" in result["reason_codes"]
        assert all(r["label_state"] == "pending" for r in result["horizon_results"])


def test_five_day_legacy_and_current_historical_screen():
    # This is a historical five-bar screen, separate from the retired EOD producer.
    days = open_days("2025-01-01", "2026-12-31")
    close = [100 + i * 0.04 + (i % 7) * 0.02 for i in range(len(days))]
    frame = pd.DataFrame({"date": days, "open": close, "high": [x + 1 for x in close],
                          "low": [x - 1 for x in close], "close": close,
                          "volume": [10000 + i * 10 for i in range(len(days))]})
    result = _calibrate_horizon(frame, _compute_pit_features(frame), 5, data_source="synthetic")
    assert result["date_range"]["train_end"] == days[-6]
    assert result["date_range"]["realized_samples"] == min(240, len(days) - 5 - 20)
    assert result["probability_calibrated"] is False


@pytest.mark.parametrize("clock,expected", [("15:04:59", "not_due"), ("15:05:00", "retired")])
def test_retired_five_day_eod_gate(monkeypatch, clock, expected):
    import datetime as real_dt
    at = instant("2026-12-17", clock)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz) if tz else at.replace(tzinfo=None)
    monkeypatch.setattr(eod, "dt", SimpleNamespace(
        datetime=Clock, date=real_dt.date, time=real_dt.time,
        timedelta=real_dt.timedelta, timezone=real_dt.timezone,
    ))
    assert eod._mature_research_five_day("2026-12-17", {})["status"] == expected


def test_twenty_session_research_labels_do_not_shorten():
    days = open_days("2026-11-01", "2026-12-31")
    bars = [{"date": d, "open": 100 + i, "close": 101 + i} for i, d in enumerate(days)]
    anchors = [days[-21], days[-20], "2026-12-31"]
    five = forward_returns_for_dates(bars, anchors, horizon=5)
    twenty = forward_returns_for_dates(bars, anchors, horizon=20)
    assert set(twenty) == {days[-21]}
    assert set(five) == {days[-21], days[-20]}
    assert trailing_changes([b["close"] for b in bars], (20,))["chg_20d"] is not None


@pytest.mark.parametrize("day,clock,reason", [
    ("2026-12-17", "15:04:59", "after_close_cutoff_not_reached"),
    ("2027-01-01", "15:05:00", "official_completed_session_unavailable"),
])
def test_eod_maturity_blocks_before_close_or_unknown_year(tmp_path, day, clock, reason):
    db = tmp_path / "ledger.sqlite"
    result = eod.run_forward_ledger_maturity(db_path=str(db), now=instant(day, clock))
    assert result["reason"] == reason and result["matured"] == 0
    assert not db.exists()


@pytest.mark.parametrize("day", ["2026-12-17", "2026-12-31"])
def test_eod_maturity_on_known_completed_day(tmp_path, day):
    from analysis.forward_ledger import ensure_ledger_schema
    db = tmp_path / "ledger.sqlite"
    ensure_ledger_schema(db)
    result = eod.run_forward_ledger_maturity(db_path=str(db), now=instant(day, "15:05:00"))
    assert result["ok"] and result["maturity_as_of"] == day
    assert result["checked"] == result["matured"] == 0
    assert result["kg_label_maturity_separate"] is True


def test_year_end_due_label_is_counted_as_mature(tmp_path):
    from data_store.daily_forecast_maturity import mature_daily_forecast_labels
    from tests.test_daily_forecast_maturity import _manifest, _bar, _entry, _MemoryForecastRepository

    day = "2026-12-31"
    manifest = {**_manifest(), "snapshot_id": "a" * 64, "anchor_date": day,
                "created_at": "2026-12-31T16:00:00+08:00", "formal_chain_touched": False}
    path = tmp_path / day.replace("-", "") / manifest["snapshot_id"] / "manifest.json"
    path.parent.mkdir(parents=True)
    path.write_text("isolated synthetic manifest", encoding="utf-8")
    entry = _entry("000001", "SZ")
    entry["snapshot"]["horizon_results"] = entry["snapshot"]["horizon_results"][:1]
    entry["latest_labels"] = entry["latest_labels"][:1]
    entry["snapshot"]["horizon_results"][0]["target_date"] = day
    entry["latest_labels"][0]["target_date"] = day
    repo = _MemoryForecastRepository([entry])
    rows = [_bar("000001", "SZ", trade_date=day)]
    result = mature_daily_forecast_labels(
        day, result_status="ready", result_manifest=manifest, manifest_path=path,
        repository=repo, account_scope_status="complete", snapshot_root=tmp_path,
        snapshot_reader=lambda path, require_status: {
            "manifest": manifest, "rows": rows, "raw_path": str(tmp_path / "daily.json")},
    )
    assert result["matured"] == 1 and result["due_labels"] == 1
    assert len(repo.appended) == 1
