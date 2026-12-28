"""P3a service-contract tests using synthetic OHLC only; no repo or live I/O."""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta
import json
import math
import statistics

import pytest

from analysis.quant_contracts import build_kline_input_contract
from analysis.daily_forecast_service import DailyForecastService
from data_store.eod_snapshot import sha256_json
from research.knowledge_graph.forecast import build_daily_research_candidates


GENERATED_AT = "2026-10-27T17:00:00+08:00"
REQUEST_AT = "2026-10-27T16:59:00+08:00"
MODEL_B0 = "zero-return-b0-v1"
MODEL_B1 = "legacy-drift-b1-v1"


def test_independent_b0_oracle_hand_checkable_zero_return_boundary():
    from decimal import Decimal

    from tests.p3_frozen_formula_oracle import b0 as b0_oracle

    result = b0_oracle(Decimal("12.34"))
    assert result["anchor_price"] == 12.34
    assert [item["point_return"] for item in result["horizons"]] == [0.0, 0.0, 0.0]
    assert [item["point_price"] for item in result["horizons"]] == [12.34, 12.34, 12.34]


def _records(n: int = 41, *, end: date = date(2026, 10, 27), closes=None, spread=1.0):
    """Create ordered weekday fixture bars; the dates are test data, not market data."""
    if closes is None:
        closes = [
            80.0 * math.exp(0.0017 * index + 0.004 * math.sin(index / 2.7)
                            + 0.0011 * math.cos(index / 4.1))
            for index in range(n)
        ]
    assert len(closes) == n
    days = []
    cursor = end
    while len(days) < n:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    days.reverse()
    rows = []
    for index, (day, raw_close) in enumerate(zip(days, closes)):
        close = float(raw_close)
        half = float(spread) * (1.0 + (index % 3) * 0.07)
        rows.append({
            "date": day,
            "open": close * (1.0 + 0.0005 * math.sin(index)),
            "high": close + half,
            "low": close - half,
            "close": close,
        })
    return rows


def _snapshot(rows=None, *, purpose="current_review", origin_mode="prospective",
              code="600000", exchange="SSE", adjustment="qfq", request_at=REQUEST_AT,
              data_status_overrides=None):
    rows = copy.deepcopy(rows if rows is not None else _records())
    last_date = rows[-1]["date"] if rows else None
    payload = {
        "code": code,
        "period": "daily",
        "purpose": purpose,
        "source": "synthetic_test_fixture",
        "price_adjustment": adjustment,
        "adjustment_contract": {
            "adjustment_mode": adjustment,
            "basis_reference": "synthetic fixture only; no supplier/source is asserted",
        },
        "request_at": request_at,
        "received_at": "2026-10-27T16:58:00+08:00",
        "data_as_of": last_date,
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
        "records": rows,
    }
    contract = build_kline_input_contract(payload, request_at=request_at)
    if data_status_overrides:
        contract.update(data_status_overrides)
    return {
        "code": code,
        "exchange": exchange,
        "anchor_date": last_date,
        "records": rows,
        "input_contract": contract,
        "origin_mode": origin_mode,
    }


def _predict(snapshot, model=MODEL_B1, *, generated_at=GENERATED_AT,
             request_id="p3a-fixture-request-001", calendar_ref=None):
    return DailyForecastService().predict(
        snapshot, model, request_id=request_id, generated_at=generated_at,
        calendar_ref=calendar_ref,
    )


def _assert_unavailable(result):
    assert isinstance(result, dict)
    assert result["data_status"] == "unavailable"
    assert result["reason_codes"]
    assert len(result["horizon_results"]) == 3
    assert [item["horizon_sessions"] for item in result["horizon_results"]] == [1, 2, 3]
    assert all(item["point_return"] is None and item["point_price"] is None
               for item in result["horizon_results"])


def _calendar(anchor: str, *, exchange="SSE", complete=True, covered_through="2026-11-03",
              as_of="2026-10-27T16:00:00+08:00", open_dates=None):
    if open_dates is None:
        open_dates = [anchor, "2026-10-28", "2026-10-29", "2026-10-30"]
    return {
        "exchange": exchange,
        "source": "synthetic_calendar_fixture",
        "version": "fixture-calendar-v1",
        "as_of": as_of,
        "covered_from": anchor,
        "covered_through": covered_through,
        "open_dates": list(open_dates),
        "complete": complete,
    }


def test_f01_b0_is_three_horizon_zero_return_baseline_with_no_interval():
    from tests.p3_frozen_formula_oracle import b0 as b0_oracle

    snapshot = _snapshot(_records(3))
    expected = b0_oracle(snapshot["records"][-1]["close"])
    got = _predict(snapshot, MODEL_B0)
    assert got["data_status"] == "available"
    assert got["target_definition_version"] == "close-session-return-v1"
    assert got["anchor"]["price"] == pytest.approx(expected["anchor_price"], rel=1e-12, abs=1e-12)
    assert [row["horizon_sessions"] for row in got["horizon_results"]] == [1, 2, 3]
    for actual, oracle in zip(got["horizon_results"], expected["horizons"]):
        assert actual["point_return"] == oracle["point_return"] == 0.0
        assert actual["point_price"] == pytest.approx(oracle["point_price"], rel=1e-12, abs=1e-12)
        assert actual["interval"] is None
        assert actual["label_state"] == "pending"


@pytest.mark.parametrize("count", [11, 21, 61])
def test_f02_b1_three_horizons_match_independent_template_math_oracle(count):
    from tests.p3_frozen_formula_oracle import b1 as b1_oracle

    snapshot = _snapshot(_records(count))
    expected = b1_oracle(snapshot["records"])
    got = _predict(snapshot, MODEL_B1, request_id=f"b1-oracle-{count}")
    assert got["data_status"] == "available"
    for actual, oracle in zip(got["horizon_results"], expected["horizons"]):
        assert actual["horizon_sessions"] == oracle["target_horizon"]
        assert actual["point_return"] == pytest.approx(oracle["point_return"], rel=1e-12, abs=1e-12)
        assert actual["point_price"] == pytest.approx(oracle["point_price"], rel=1e-12, abs=1e-12)
        interval = actual["interval"]
        assert interval["lower_scenario"] == pytest.approx(oracle["lower"], rel=1e-12, abs=1e-12)
        assert interval["upper_scenario"] == pytest.approx(oracle["upper"], rel=1e-12, abs=1e-12)
        assert interval["method"] == "legacy_uncalibrated_1sigma"
        assert interval["nominal_coverage"] is None
        assert interval["calibration_n"] == 0
        assert interval["interval_target"] == "close_scenario_not_calibrated"


@pytest.mark.parametrize("sign", [1, -1])
def test_f03_drift_is_clipped_and_range_volatility_only_changes_band(sign):
    from tests.p3_frozen_formula_oracle import b1 as b1_oracle

    returns = [0.001 * (1 if index % 2 else -1) for index in range(15)] + [0.02 * sign] * 5
    closes = [100.0]
    for value in returns:
        closes.append(closes[-1] * (1.0 + value))
    narrow_rows = _records(21, closes=closes, spread=0.1)
    wide_rows = _records(21, closes=closes, spread=25.0)
    narrow, wide = _snapshot(narrow_rows), _snapshot(wide_rows)
    oracle_narrow = b1_oracle(narrow_rows)
    got_narrow = _predict(narrow, request_id=f"range-narrow-{sign}")
    got_wide = _predict(wide, request_id=f"range-wide-{sign}")
    assert (oracle_narrow["horizons"][0]["drift"] > 0) is (sign > 0)
    for left, right in zip(got_narrow["horizon_results"], got_wide["horizon_results"]):
        assert right["point_price"] == pytest.approx(left["point_price"], rel=1e-12, abs=1e-12)
        assert right["upper_scenario"] > left["upper_scenario"]
        assert right["lower_scenario"] < left["lower_scenario"]


def test_f04_sample_and_zero_volatility_fail_closed_but_b0_does_not_need_volatility():
    too_short = _snapshot(_records(10))
    _assert_unavailable(_predict(too_short, MODEL_B1, request_id="b1-too-short"))

    flat = [{"date": row["date"], "open": 10.0, "high": 10.0,
             "low": 10.0, "close": 10.0} for row in _records(21)]
    flat_snapshot = _snapshot(flat)
    _assert_unavailable(_predict(flat_snapshot, MODEL_B1, request_id="b1-flat"))
    b0 = _predict(flat_snapshot, MODEL_B0, request_id="b0-flat")
    assert b0["data_status"] == "available"
    assert [item["point_price"] for item in b0["horizon_results"]] == [10.0, 10.0, 10.0]

    extreme_rows = _records(21)
    extreme_rows[0]["close"] = extreme_rows[0]["open"] = extreme_rows[0]["low"] = extreme_rows[0]["high"] = 1e-300
    for row in extreme_rows[1:10]:
        row["close"] = row["open"] = row["low"] = row["high"] = 1e-300
    extreme_rows[-1]["close"] = extreme_rows[-1]["open"] = extreme_rows[-1]["low"] = extreme_rows[-1]["high"] = 1e300
    extreme = _snapshot(extreme_rows)
    outcome = _predict(extreme, MODEL_B1, request_id="b1-numeric-extreme")
    _assert_unavailable(outcome)
    json.dumps(outcome, allow_nan=False)


@pytest.mark.parametrize("mutation,reason", [
    ("duplicate", "daily_bar_dates_not_strictly_increasing"),
    ("out_of_order", "daily_bar_dates_not_strictly_increasing"),
    ("future_row", "daily_bar_after_anchor"),
    ("boolean_price", "daily_bar_close_invalid"),
    ("nan_price", "daily_bar_close_invalid"),
    ("infinite_price", "daily_bar_close_invalid"),
    ("bad_ohlc", "daily_bar_ohlc_relationship_invalid"),
    ("count_float", "input_record_count_invalid"),
    ("count_boolean", "input_record_count_invalid"),
    ("hash_bad", "input_contract_hash_invalid"),
    ("anchor_mismatch", "anchor_date_last_record_mismatch"),
    ("status_unavailable", "input_contract_data_not_available"),
    ("status_invalid", "input_contract_data_not_available"),
    ("status_gaps", "input_contract_data_not_available"),
    ("adjustment_unknown", "input_price_adjustment_unknown"),
    ("origin_unknown", "origin_mode_unsupported"),
])
def test_f05_invalid_or_future_input_is_unavailable_without_silent_row_dropping(mutation, reason):
    snapshot = _snapshot(_records(21))
    if mutation == "duplicate":
        snapshot["records"][10]["date"] = snapshot["records"][9]["date"]
    elif mutation == "out_of_order":
        snapshot["records"][10], snapshot["records"][11] = snapshot["records"][11], snapshot["records"][10]
    elif mutation == "future_row":
        snapshot["records"][-1]["date"] = (date.fromisoformat(snapshot["records"][-1]["date"]) + timedelta(days=1)).isoformat()
    elif mutation == "boolean_price":
        snapshot["records"][-1]["close"] = True
    elif mutation == "nan_price":
        snapshot["records"][-1]["close"] = float("nan")
    elif mutation == "infinite_price":
        snapshot["records"][-1]["close"] = float("inf")
    elif mutation == "bad_ohlc":
        snapshot["records"][-1]["low"] = snapshot["records"][-1]["high"] + 1
    elif mutation == "count_float":
        snapshot["input_contract"]["record_count"] = float(len(snapshot["records"]))
    elif mutation == "count_boolean":
        snapshot["input_contract"]["record_count"] = True
    elif mutation == "hash_bad":
        snapshot["input_contract"]["input_hash"] = "not-a-hash"
    elif mutation == "anchor_mismatch":
        snapshot["anchor_date"] = "2026-10-28"
    elif mutation == "status_unavailable":
        snapshot["input_contract"]["data_status"] = "unavailable"
    elif mutation == "status_invalid":
        snapshot["input_contract"]["data_status"] = "invalid"
    elif mutation == "status_gaps":
        snapshot["input_contract"]["data_status"] = "available_with_gaps"
    elif mutation == "adjustment_unknown":
        snapshot["input_contract"]["price_adjustment"] = "unknown"
        snapshot["input_contract"]["price_adjustment_evidence"] = None
    elif mutation == "origin_unknown":
        snapshot["origin_mode"] = "some_future_or_unknown_mode"
    result = _predict(snapshot, MODEL_B1, request_id=f"bad-input-{mutation}")
    _assert_unavailable(result)
    assert reason in result["reason_codes"]
    assert any(item["point_price"] is None for item in result["horizon_results"])


@pytest.mark.parametrize("provisional", [True, None])
def test_f06_provisional_or_unknown_completion_is_rejected_but_historical_closed_anchor_is_allowed(provisional):
    snapshot = _snapshot(_records(21), data_status_overrides={"provisional": provisional})
    result = _predict(snapshot, MODEL_B1, request_id=f"provisional-{provisional}")
    _assert_unavailable(result)

    historic_rows = _records(21, end=date(2026, 4, 30))
    historical = _snapshot(historic_rows, purpose="display_history",
                           origin_mode="retrospective_reconstruction")
    # A historical closed anchor remains eligible for deterministic reconstruction
    # even when its calendar date is currently a market holiday.
    got = _predict(historical, MODEL_B1, request_id="holiday-history-anchor")
    assert got["origin_mode"] == "retrospective_reconstruction"
    assert got["input_ref"]["analysis_allowed"] is False
    assert got["anchor"]["date"] == "2026-04-30"


def test_f07_reconstruction_cannot_be_promoted_to_prospective_current_eligibility():
    snapshot = _snapshot(_records(21), purpose="display_history",
                         origin_mode="retrospective_reconstruction")
    got = _predict(snapshot, MODEL_B1, request_id="reconstruction-status")
    assert got["data_status"] == "available"
    assert got["origin_mode"] == "retrospective_reconstruction"
    assert got["input_ref"]["analysis_allowed"] is False
    assert got["input_ref"]["purpose"] == "display_history"
    assert got["input_ref"]["analysis_scope"] == "display_history_only"
    assert got["input_ref"]["data_status"] == "available"
    assert isinstance(got["input_ref"]["reason_codes"], list)

    wrongly_promoted = copy.deepcopy(snapshot)
    wrongly_promoted["origin_mode"] = "prospective"
    _assert_unavailable(_predict(wrongly_promoted, MODEL_B1, request_id="reconstruction-not-current"))


def test_f08_calendar_must_be_complete_covered_exchange_matched_and_asof_valid():
    rows = _records(21, end=date(2026, 4, 30))
    snapshot = _snapshot(
        rows,
        request_at="2026-04-30T16:59:00+08:00",
        data_status_overrides={"received_at": "2026-04-30T16:58:00+08:00"},
    )
    generated_at = "2026-04-30T17:00:00+08:00"
    good = _calendar(
        "2026-04-30", covered_through="2026-05-08",
        open_dates=["2026-04-30", "2026-05-06", "2026-05-07", "2026-05-08"],
        as_of="2026-04-30T16:00:00+08:00",
    )
    got = _predict(snapshot, generated_at=generated_at,
                   request_id="calendar-confirmed", calendar_ref=good)
    assert [item["target_date"] for item in got["horizon_results"]] == ["2026-05-06", "2026-05-07", "2026-05-08"]
    assert all(item["target_resolution"] == "confirmed" for item in got["horizon_results"])

    unconfirmed = _predict(snapshot, generated_at=generated_at, request_id="calendar-absent")
    assert all(item["target_date"] is None and item["target_resolution"] == "unconfirmed"
               for item in unconfirmed["horizon_results"])

    cases = [
        _calendar("2026-04-30", complete=False,
                  as_of="2026-04-30T16:00:00+08:00",
                  open_dates=["2026-04-30", "2026-05-06", "2026-05-07", "2026-05-08"]),
        _calendar("2026-04-30", covered_through="2026-05-07",
                  as_of="2026-04-30T16:00:00+08:00",
                  open_dates=["2026-04-30", "2026-05-06", "2026-05-07", "2026-05-08"]),
        _calendar("2026-04-30", exchange="SZSE",
                  as_of="2026-04-30T16:00:00+08:00",
                  open_dates=["2026-04-30", "2026-05-06", "2026-05-07", "2026-05-08"]),
        _calendar("2026-04-30", as_of="2026-10-27T18:00:00+08:00",
                  open_dates=["2026-04-30", "2026-05-06", "2026-05-07", "2026-05-08"]),
        _calendar("2026-04-30", as_of="2026-04-30T16:00:00+08:00",
                  open_dates=["2026-04-30", "2026-05-06", "2026-05-06", "2026-05-08"]),
    ]
    for index, calendar in enumerate(cases):
        unresolved = _predict(snapshot, generated_at=generated_at,
                              request_id=f"calendar-bad-{index}", calendar_ref=calendar)
        assert all(item["target_date"] is None and item["target_resolution"] == "unconfirmed"
                   for item in unresolved["horizon_results"])


def test_f09_snapshot_contract_is_strict_json_immutable_and_idempotent_over_time():
    snapshot = _snapshot(_records(21))
    original = copy.deepcopy(snapshot)
    first = _predict(snapshot, MODEL_B1, generated_at=GENERATED_AT, request_id="stable-identity")
    later = _predict(snapshot, MODEL_B1, generated_at="2026-10-28T09:00:00+08:00",
                     request_id="stable-identity")
    assert first["schema_version"] == "daily-forecast-v1"
    assert first["target_definition_version"] == "close-session-return-v1"
    assert first["forecast_id"] == later["forecast_id"]
    assert len(first["horizon_results"]) == 3
    assert first["analysis_as_of"] == snapshot["input_contract"]["data_as_of"]
    assert first["generated_at"] == GENERATED_AT
    assert first["input_ref"]["price_adjustment"] == "qfq"
    assert first["input_ref"]["price_adjustment_evidence"] == "synthetic fixture only; no supplier/source is asserted"
    assert first["input_ref"]["source"] == "synthetic_test_fixture"
    assert first["input_ref"]["source_label"] == "synthetic_test_fixture"
    assert snapshot == original
    json.dumps(first, ensure_ascii=False, allow_nan=False)
    model_ref = first["model_ref"]
    assert model_ref["model_id"] == MODEL_B1
    assert model_ref["formula_version"]
    assert "implementation_hash" in model_ref
    if model_ref["implementation_hash"] is None:
        assert model_ref.get("implementation_hash_status") == "unavailable"
    else:
        assert len(model_ref["implementation_hash"]) == 64

    changed_input = _snapshot(_records(21, spread=2.2))
    changed = _predict(changed_input, MODEL_B1, request_id="stable-identity")
    changed_model = _predict(snapshot, MODEL_B0, request_id="stable-identity")
    assert changed["forecast_id"] != first["forecast_id"]
    assert changed_model["forecast_id"] != first["forecast_id"]
    calendar_a = _calendar(snapshot["anchor_date"])
    calendar_b = dict(calendar_a, version="fixture-calendar-v2")
    with_calendar_a = _predict(snapshot, MODEL_B1, request_id="stable-calendar", calendar_ref=calendar_a)
    with_calendar_b = _predict(snapshot, MODEL_B1, request_id="stable-calendar", calendar_ref=calendar_b)
    assert with_calendar_a["forecast_id"] != with_calendar_b["forecast_id"]


def test_eod_adjustment_evidence_is_bound_through_forecast_input_ref():
    rows = _records(21)
    for index, row in enumerate(rows, start=1):
        row.update(volume=1000 + index, amount=100000 + index)
    evidence_rows = [{
        "trade_date": row["date"], "code": "600000", "manifest_row_index": index - 1,
        "snapshot_id": f"snapshot-{index}",
        "manifest_input_sha256": f"{index:064x}",
        "manifest_created_at": "2026-10-27T08:45:00+00:00",
        "manifest_source_id": "multi_source", "manifest_source_contract_id": "per_row_source_contract",
        "manifest_adjustment_version": "per_row_source_contract", "source_id": "sina",
        "row_adjustment_basis": "raw",
        "adjustment_contract": {
            "adjustment_mode": "raw", "basis_reference_status": "known",
            "basis_reference": "unadjusted",
        },
    } for index, row in enumerate(rows, start=1)]
    evidence_payload = {
        "schema_version": "eod-adjustment-evidence-v1", "status": "verified",
        "price_adjustment": "raw", "basis_reference": "unadjusted", "rows": evidence_rows,
    }
    evidence_ref = {**evidence_payload, "evidence_sha256": sha256_json(evidence_payload)}
    payload = {
        "code": "600000", "period": "daily", "purpose": "current_review",
        "source": "eod_snapshot", "price_adjustment": "raw",
        "adjustment_contract": {
            "adjustment_mode": "raw", "basis_reference_status": "known",
            "basis_reference": "unadjusted",
        }, "adjustment_evidence_ref": evidence_ref,
        "received_at": "2026-10-27T16:58:00+08:00", "data_as_of": rows[-1]["date"],
        "available": True, "data_stale": False, "provisional": False,
        "range_fill_persisted": True, "range_latest_refreshed": True,
        "range_coverage": {
            "timeline_trusted": True, "complete": True, "coverage_status": "complete", "persisted": True,
            "latest_refreshed": True,
        }, "records": rows,
    }
    contract = build_kline_input_contract(payload, request_at=REQUEST_AT)
    snapshot = {
        "code": "600000", "exchange": "SSE", "anchor_date": rows[-1]["date"],
        "analysis_as_of": rows[-1]["date"], "origin_mode": "prospective",
        "records": rows, "input_contract": contract,
    }
    result = DailyForecastService().predict(
        snapshot, MODEL_B1, request_id="eod-evidence-binding",
        generated_at=GENERATED_AT, calendar_ref=_calendar(rows[-1]["date"]),
    )
    assert result["data_status"] == "available"
    assert result["input_ref"]["price_adjustment"] == "raw"
    assert result["input_ref"]["price_adjustment_evidence"] == "unadjusted"
    assert result["input_ref"]["price_adjustment_evidence_ref"] == evidence_ref
    candidate = build_daily_research_candidates(
        {**snapshot, "candidate": {"provisional": False}},
        request_id="eod-candidate-evidence", generated_at=GENERATED_AT,
        anchor_at=GENERATED_AT, calendar_ref=_calendar(rows[-1]["date"]),
    )
    assert candidate["input_ref"]["price_adjustment_evidence_ref"] == evidence_ref


def test_eod_raw_without_manifest_evidence_is_unavailable():
    rows = _records(21)
    for index, row in enumerate(rows, start=1):
        row.update(volume=1000 + index, amount=100000 + index)
    payload = {
        "code": "600000", "period": "daily", "purpose": "current_review",
        "source": "eod_snapshot", "price_adjustment": "raw",
        "received_at": "2026-10-27T16:58:00+08:00", "data_as_of": rows[-1]["date"],
        "available": True, "data_stale": False, "provisional": False,
        "range_fill_persisted": True, "range_latest_refreshed": True,
        "range_coverage": {
            "timeline_trusted": True, "complete": True, "coverage_status": "complete", "persisted": True,
            "latest_refreshed": True,
        }, "records": rows,
    }
    contract = build_kline_input_contract(payload, request_at=REQUEST_AT)
    assert contract["price_adjustment"] == "unknown"
    assert contract["price_adjustment_evidence"] is None
    snapshot = {
        "code": "600000", "exchange": "SSE", "anchor_date": rows[-1]["date"],
        "analysis_as_of": rows[-1]["date"], "origin_mode": "prospective",
        "records": rows, "input_contract": contract,
    }
    result = DailyForecastService().predict(
        snapshot, MODEL_B1, request_id="eod-evidence-missing",
        generated_at=GENERATED_AT, calendar_ref=_calendar(rows[-1]["date"]),
    )
    assert result["data_status"] == "unavailable"
    assert "input_price_adjustment_unknown" in result["reason_codes"]
    candidate = build_daily_research_candidates(
        {**snapshot, "candidate": {"provisional": False}},
        request_id="eod-candidate-evidence-missing", generated_at=GENERATED_AT,
        anchor_at=GENERATED_AT, calendar_ref=_calendar(rows[-1]["date"]),
    )
    assert candidate["status"] == "unavailable"
    assert candidate["input_ref"]["price_adjustment"] == "unknown"
    assert candidate["input_ref"]["price_adjustment_evidence_ref"] is None


@pytest.mark.parametrize("generated_at", [None, "2026-10-27T17:00:00", "not-a-time"])
def test_f10_generated_at_must_be_injected_aware_and_not_before_anchor(generated_at):
    snapshot = _snapshot(_records(21))
    _assert_unavailable(_predict(
        snapshot, MODEL_B1, generated_at=generated_at,
        request_id=f"bad-clock-{generated_at}",
    ))
    _assert_unavailable(_predict(
        snapshot, MODEL_B1, generated_at="2026-10-26T17:00:00+08:00",
        request_id="before-anchor-clock",
    ))


def test_f10_unknown_model_returns_explicit_unavailable_without_fallback():
    result = _predict(_snapshot(_records(21)), "unregistered-model-v9", request_id="unknown-model")
    _assert_unavailable(result)


def test_f10_service_does_not_read_wall_clock_when_generated_at_is_injected(monkeypatch):
    import analysis.daily_forecast_service as module

    class ClockMustNotBeRead:
        @staticmethod
        def now(*args, **kwargs):
            raise AssertionError("DailyForecastService must use the caller-injected generated_at")

        @staticmethod
        def fromisoformat(value):
            return datetime.fromisoformat(value)

    monkeypatch.setattr(module, "datetime", ClockMustNotBeRead)
    result = _predict(_snapshot(_records(21)), MODEL_B1, request_id="injected-clock-only")
    assert result["generated_at"] == GENERATED_AT


def test_unavailable_identity_binds_origin_and_p1_admission_context_but_not_generated_at():
    original = _snapshot(_records(21))
    original["input_contract"]["data_status"] = "invalid"
    original["input_contract"]["reason_codes"] = ["fixture_reason_a"]

    def predict(value, generated_at=GENERATED_AT):
        return _predict(value, MODEL_B1, generated_at=generated_at,
                        request_id="stable-unavailable-identity")

    prospective = predict(original)
    later_retry = predict(original, "2026-10-28T09:00:00+08:00")
    assert prospective["data_status"] == "unavailable"
    assert prospective["reason_codes"] == ["input_contract_data_not_available"]
    assert prospective["forecast_id"] == later_retry["forecast_id"]

    retrospective = copy.deepcopy(original)
    retrospective["origin_mode"] = "retrospective_reconstruction"
    other_origin = predict(retrospective)
    assert other_origin["reason_codes"] == prospective["reason_codes"]
    assert other_origin["forecast_id"] != prospective["forecast_id"]

    other_p1_status = copy.deepcopy(original)
    other_p1_status["input_contract"]["data_status"] = "unavailable"
    changed_status = predict(other_p1_status)
    assert changed_status["reason_codes"] == prospective["reason_codes"]
    assert changed_status["input_ref"]["data_status"] != prospective["input_ref"]["data_status"]
    assert changed_status["forecast_id"] != prospective["forecast_id"]

    other_p1_reason = copy.deepcopy(original)
    other_p1_reason["input_contract"]["reason_codes"] = ["fixture_reason_b"]
    changed_reason = predict(other_p1_reason)
    assert changed_reason["reason_codes"] == prospective["reason_codes"]
    assert changed_reason["input_ref"]["reason_codes"] != prospective["input_ref"]["reason_codes"]
    assert changed_reason["forecast_id"] != prospective["forecast_id"]
