from datetime import date, timedelta

from analysis.daily_forecast_service import DailyForecastService
from analysis.quant_contracts import build_kline_input_contract
from data_store.daily_forecast_repo import DailyForecastRepository


def _fixture_snapshot():
    days = []
    cursor = date(2026, 10, 27)
    while len(days) < 21:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    days.reverse()
    records = []
    for index, day in enumerate(days, start=1):
        close = 20 + index * 0.1
        records.append({
            "date": day,
            "open": close,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": 1000 + index,
            "amount": 100000 + index,
        })
    request_at = "2026-10-27T16:58:00+08:00"
    payload = {
        "code": "600460.SH",
        "period": "daily",
        "purpose": "current_review",
        "source": "synthetic_test_fixture",
        "price_adjustment": "qfq",
        "adjustment_contract": {
            "adjustment_mode": "qfq",
            "basis_reference": "synthetic test fixture",
        },
        "request_at": request_at,
        "received_at": request_at,
        "data_as_of": days[-1],
        "available": True,
        "data_stale": False,
        "provisional": False,
        "range_fill_persisted": True,
        "range_latest_refreshed": True,
        "range_coverage": {
            "timeline_trusted": True,
            "complete": True,
            "coverage_status": "complete",
            "persisted": True,
            "latest_refreshed": True,
            "gap_status": "complete",
        },
        "records": records,
    }
    return {
        "code": "600460.SH",
        "exchange": "SSE",
        "anchor_date": days[-1],
        "records": records,
        "input_contract": build_kline_input_contract(payload, request_at=request_at),
        "origin_mode": "prospective",
    }


def test_baseline_forecast_archives_actual_feature_usage(tmp_path):
    snapshot = _fixture_snapshot()
    result = DailyForecastService().predict(
        snapshot,
        "legacy-drift-b1-v1",
        generated_at="2026-10-27T18:00:00+08:00",
        request_id="feature-audit-test",
        calendar_ref={
            "exchange": "SSE",
            "source": "fixture",
            "version": "fixture-calendar-v1",
            "as_of": "2026-10-27T16:00:00+08:00",
            "covered_from": "2026-10-27",
            "covered_through": "2026-10-30",
            "open_dates": ["2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30"],
            "complete": True,
        },
    )

    audit = result["model_ref"]["input_feature_audit"]
    assert result["model_ref"]["model_id"] == "legacy-drift-b1-v1"
    assert audit["schema"] == "daily-forecast-feature-audit-v1"
    assert audit["available_in_input"] == ["open", "high", "low", "close", "volume", "amount"]
    assert audit["unavailable_in_input"] == []
    assert audit["used_for_point_estimate"] == ["close"]
    assert audit["used_for_uncertainty"] == ["close", "high", "low"]
    assert audit["unused_available"] == ["open", "volume", "amount"]
    assert audit["not_in_model_input"] == ["index", "sector", "news", "money_flow"]
    assert result["model_input_snapshot"]["records"][-1]["volume"] == snapshot["records"][-1]["volume"]
    assert result["model_input_snapshot"]["records"][-1]["amount"] == snapshot["records"][-1]["amount"]
    repository = DailyForecastRepository(tmp_path / "feature-audit")
    stored = repository.create_forecast(result)
    assert stored["model_ref"]["input_feature_audit"] == audit


def test_missing_optional_market_fields_stay_missing_and_are_reported():
    snapshot = _fixture_snapshot()
    for row in snapshot["records"]:
        row.pop("volume", None)
        row.pop("amount", None)
    request_at = "2026-10-27T16:58:00+08:00"
    snapshot["input_contract"] = build_kline_input_contract({
        "code": snapshot["code"],
        "period": "daily",
        "purpose": "current_review",
        "source": "synthetic_test_fixture",
        "price_adjustment": "qfq",
        "adjustment_contract": {
            "adjustment_mode": "qfq",
            "basis_reference": "synthetic test fixture",
        },
        "request_at": request_at,
        "received_at": request_at,
        "data_as_of": snapshot["anchor_date"],
        "available": True,
        "data_stale": False,
        "provisional": False,
        "range_fill_persisted": True,
        "range_latest_refreshed": True,
        "range_coverage": {
            "timeline_trusted": True,
            "complete": True,
            "coverage_status": "complete",
            "persisted": True,
            "latest_refreshed": True,
            "gap_status": "complete",
        },
        "records": snapshot["records"],
    }, request_at=request_at)
    result = DailyForecastService().predict(
        snapshot,
        "legacy-drift-b1-v1",
        generated_at="2026-10-27T18:00:00+08:00",
        request_id="feature-audit-missing-test",
        calendar_ref={
            "exchange": "SSE",
            "source": "fixture",
            "version": "fixture-calendar-v1",
            "as_of": "2026-10-27T16:00:00+08:00",
            "covered_from": "2026-10-27",
            "covered_through": "2026-10-30",
            "open_dates": ["2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30"],
            "complete": True,
        },
    )
    audit = result["model_ref"]["input_feature_audit"]
    assert audit["unavailable_in_input"] == ["volume", "amount"]
    assert all("volume" not in row and "amount" not in row
               for row in result["model_input_snapshot"]["records"])
