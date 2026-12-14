"""P4a orchestration contracts; synthetic daily bars and injected side effects only."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import math

import pytest

from analysis.quant_contracts import build_kline_input_contract
from webui.services.review_orchestration_service import (
    ReviewOrchestrationService,
    ReviewRequestError,
)


NOW = datetime.fromisoformat("2026-10-27T10:00:00+08:00")
CODE = "600000"
EXCHANGE = "SSE"


def _records(count: int = 41, end: date = date(2026, 10, 27)):
    days = []
    cursor = end
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    days.reverse()
    rows = []
    for index, day in enumerate(days):
        close = 30.0 * math.exp(0.001 * index + 0.003 * math.sin(index / 2.5))
        rows.append({
            "date": day,
            "open": close * 0.999,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": 1000 + index,
        })
    return rows


def _payload(records=None, *, purpose="current_review", available=True,
             gap_status="complete", provisional=False, price_adjustment="qfq"):
    rows = [dict(row) for row in (records if records is not None else _records())]
    payload = {
        "code": CODE,
        "period": "daily",
        "purpose": purpose,
        "source": "synthetic_test_fixture",
        "price_adjustment": price_adjustment,
        "adjustment_contract": {
            "adjustment_mode": price_adjustment,
            "basis_reference": "synthetic fixture; no vendor claim",
        },
        "request_at": NOW.isoformat(),
        "received_at": NOW.isoformat(),
        "data_as_of": rows[-1]["date"] if rows else None,
        "available": available,
        "data_stale": False,
        "permission_state": "allowed",
        "provisional": provisional,
        "range_fill_persisted": True,
        "range_latest_refreshed": True,
        "range_coverage": {
            "timeline_trusted": True,
            "complete": True,
            "coverage_status": "complete",
            "persisted": True,
            "latest_refreshed": True,
            "gap_status": gap_status,
        },
        "records": rows,
    }
    payload["input_contract"] = build_kline_input_contract(
        payload, request_at=NOW,
    )
    return payload


def _calendar_supplier(*, exchange, anchor_date, generated_at, **_kwargs):
    anchor = date.fromisoformat(anchor_date)
    sessions = []
    cursor = anchor
    while len(sessions) < 8:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            sessions.append(cursor.isoformat())
    return {
        "exchange": exchange,
        "source": "synthetic_test_calendar",
        "version": "fixture-v1",
        "as_of": generated_at.isoformat(),
        "covered_from": anchor.isoformat(),
        "covered_through": sessions[-1],
        "open_dates": [anchor.isoformat(), *sessions],
        "complete": True,
    }


class _Repo:
    def __init__(self):
        self.created = []
        self.snapshots = {}

    def create_forecast(self, snapshot):
        self.created.append(snapshot)
        forecast_id = snapshot["forecast_id"]
        self.snapshots.setdefault(forecast_id, snapshot)
        return self.snapshots[forecast_id]

    def get_forecast(self, forecast_id):
        if forecast_id not in self.snapshots:
            raise FileNotFoundError("unknown_daily_forecast")
        return self.snapshots[forecast_id]

    def list_events(self, _forecast_id):
        return []

    def list_labels(self, _forecast_id):
        return []


class _Forecast:
    def __init__(self, *, unavailable=False):
        self.calls = []
        self.unavailable = unavailable

    def predict(self, input_snapshot, model_ref, **kwargs):
        self.calls.append((input_snapshot, model_ref, kwargs))
        status = "unavailable" if self.unavailable else "available"
        return {
            "forecast_id": "dfv1-" + "a" * 64,
            "code": input_snapshot["code"],
            "exchange": input_snapshot["exchange"],
            "data_status": status,
            "reason_codes": ["model_input_not_applicable"] if self.unavailable else [],
            "horizon_results": [],
            "generated_at": kwargs["generated_at"],
        }


class _ExplodingForecast(_Forecast):
    def predict(self, input_snapshot, model_ref, **kwargs):
        raise RuntimeError("fixture model internals must not escape")


def _service(fetcher, *, forecast=None, repo=None, factors=None):
    return ReviewOrchestrationService(
        kline_fetcher=fetcher,
        daily_forecast_service=forecast or _Forecast(),
        repository=repo or _Repo(),
        clock=lambda: NOW,
        calendar_supplier=_calendar_supplier,
        factor_calculator=factors or (lambda records, input_contract: {
            "record_count": len(records), "input_hash": input_contract["input_hash"],
        }),
    )


def test_missing_calendar_is_unavailable_and_does_not_persist():
    repo = _Repo()
    service = ReviewOrchestrationService(
        kline_fetcher=lambda *_args, **_kwargs: (_payload(), None),
        daily_forecast_service=_Forecast(), repository=repo, clock=lambda: NOW,
        calendar_supplier=None,
    )

    result = service.analyze(_request())

    assert result["success"] is False
    assert result["validation_status"] == "unavailable"
    assert result["gate_state"] == "target_calendar_unavailable"
    assert result["daily_forecast"] is None
    assert result["persistence"]["status"] == "not_attempted"
    assert "target_calendar_unconfirmed" in result["reason_codes"]
    assert repo.created == []


def _request(**overrides):
    value = {
        "code": CODE,
        "exchange": EXCHANGE,
        "request_id": "p4a-synthetic-001",
        "mode": "current",
        "model_id": "legacy-drift-b1-v1",
    }
    value.update(overrides)
    return value


def test_omitted_model_uses_zero_return_baseline():
    request = _request()
    request.pop("model_id")
    parsed = ReviewOrchestrationService._parse_request(request)
    assert parsed["model_id"] == "zero-return-b0-v1"


def test_current_forces_fresh_review_fetch_and_shares_exact_p1_input():
    payload = _payload()
    fetch_calls, factor_inputs = [], []
    forecast, repo = _Forecast(), _Repo()

    def fetcher(code, **kwargs):
        fetch_calls.append((code, kwargs))
        return payload, None

    def factors(records, input_contract):
        factor_inputs.append((records, input_contract))
        return {"input_hash": input_contract["input_hash"]}

    result = _service(fetcher, forecast=forecast, repo=repo, factors=factors).analyze(_request())

    assert result["success"] is True
    assert result["fetcher_invoked"] is True
    assert result["provider_request_state"] == "attempted"
    assert fetch_calls == [(CODE, {
        "period": "daily", "limit": 500, "force_refresh": True,
        "purpose": "current_review",
    })]
    assert len(factor_inputs) == len(forecast.calls) == 1
    p3_input = forecast.calls[0][0]
    assert factor_inputs[0][0] == p3_input["records"] == payload["records"]
    assert factor_inputs[0][1] == p3_input["input_contract"] == payload["input_contract"]
    assert result["exchange_identity_status"] == "caller_asserted_unverified"
    assert repo.created == [result["daily_forecast"]]


def test_repeated_current_request_still_fetches_and_repository_keeps_first_snapshot():
    payload = _payload()
    fetches, times = [], iter([
        NOW,
        NOW + timedelta(minutes=5),
    ])
    repo = _Repo()
    forecast = _Forecast()
    service = ReviewOrchestrationService(
        kline_fetcher=lambda code, **kwargs: (fetches.append((code, kwargs)) or (payload, None)),
        daily_forecast_service=forecast,
        repository=repo,
        clock=lambda: next(times),
        calendar_supplier=_calendar_supplier,
        factor_calculator=lambda records, input_contract: {},
    )
    request = _request(request_id="retry-same-request")

    first = service.analyze(request)
    second = service.analyze(request)

    assert len(fetches) == 2
    assert all(call[1]["force_refresh"] is True for call in fetches)
    assert first["daily_forecast"]["generated_at"] == NOW.isoformat()
    assert second["daily_forecast"]["generated_at"] == NOW.isoformat()
    assert len(repo.created) == 2


def test_persistence_failure_keeps_computed_snapshot_but_is_not_success():
    class BrokenRepo(_Repo):
        def create_forecast(self, _snapshot):
            raise OSError("synthetic_write_failure")

    forecast = _Forecast()
    result = _service(
        lambda *_args, **_kwargs: (_payload(), None),
        forecast=forecast, repo=BrokenRepo(),
    ).analyze(_request())

    assert result["success"] is False
    assert result["gate_state"] == "persistence_failed"
    assert result["persistence"]["status"] == "persistence_failed"
    assert result["daily_forecast"] is not None
    assert result["daily_forecast"]["data_status"] == "available"
    assert "forecast_persistence_failed" in result["reason_codes"]


def test_model_runtime_failure_uses_stable_reason_without_exception_type():
    result = _service(
        lambda *_args, **_kwargs: (_payload(), None),
        forecast=_ExplodingForecast(),
    ).analyze(_request())

    assert result["success"] is False
    assert result["validation_status"] == "unavailable"
    assert "forecast_generation_failed" in result["reason_codes"]
    assert result["daily_forecast"] is None
    assert all("RuntimeError" not in reason for reason in result["reason_codes"])


def test_current_p1_gate_block_stops_factors_and_forecast_and_preserves_reason():
    payload = _payload(available=False, gap_status="unknown_expected_timeline")
    payload["input_contract"]["analysis_allowed"] = False
    payload["input_contract"]["reason_codes"] = ["unknown_expected_timeline"]
    factors = []
    forecast, repo = _Forecast(), _Repo()
    service = _service(
        lambda *_args, **_kwargs: (payload, None), forecast=forecast, repo=repo,
        factors=lambda *args, **kwargs: factors.append((args, kwargs)),
    )

    result = service.analyze(_request())

    assert result["success"] is False
    assert result["fetcher_invoked"] is True
    assert result["provider_request_state"] == "not_attempted"
    assert result["gap_status"] == "unknown_expected_timeline"
    assert "unknown_expected_timeline" in result["reason_codes"]
    assert result["daily_forecast"] is None
    assert result["review"]["quant_evidence"] is None
    assert factors == [] and forecast.calls == repo.created == []


def test_unknown_price_adjustment_returns_reason_without_formal_forecast_snapshot():
    payload = _payload(price_adjustment="unknown")
    forecast, repo = _Forecast(), _Repo()

    result = _service(
        lambda *_args, **_kwargs: (payload, None), forecast=forecast, repo=repo,
    ).analyze(_request())

    assert result["daily_forecast"] is None
    assert "price_adjustment_unknown" in result["reason_codes"]
    assert "forecast_input_not_applicable" in result["reason_codes"]
    assert result["validation_status"] == "unavailable"
    assert forecast.calls == repo.created == []


def test_source_failure_does_not_run_factors_forecast_or_return_old_conclusion():
    factors, forecast, repo = [], _Forecast(), _Repo()
    old_id = "dfv1-" + "b" * 64
    old_snapshot = {"forecast_id": old_id, "data_status": "available", "marker": "old"}
    repo.snapshots[old_id] = old_snapshot
    service = _service(
        lambda *_args, **_kwargs: (None, "synthetic_source_timeout"),
        forecast=forecast,
        repo=repo,
        factors=lambda *args, **kwargs: factors.append((args, kwargs)),
    )

    result = service.analyze(_request())

    assert result["success"] is False
    assert result["data_status"] == "unavailable"
    assert result["reason_codes"] == ["kline_fetch_failed"]
    assert result["daily_forecast"] is None
    assert result["daily_forecast"] != old_snapshot
    assert result.get("forecast_id") != old_id
    assert repo.get_forecast(old_id) == old_snapshot
    assert result["persistence"]["status"] == "not_attempted"
    assert factors == [] and forecast.calls == repo.created == []


def test_historical_slices_future_bars_and_rebuilds_p1_identity():
    rows = _records(43)
    anchor = rows[-4]["date"]
    payload = _payload(rows, purpose="display_history")
    forecast, repo = _Forecast(), _Repo()
    result = _service(
        lambda *_args, **_kwargs: (payload, None), forecast=forecast, repo=repo,
    ).analyze(_request(mode="historical", anchor_date=anchor))

    p3_input = forecast.calls[0][0]
    assert forecast.calls[0][1]["model_id"] == "legacy-drift-b1-v1"
    assert len(forecast.calls[0][1]["implementation_hash"]) == 64
    assert result["success"] is True
    assert result["origin_mode"] == "retrospective_reconstruction"
    assert result["reconstructed"] is True
    assert p3_input["records"][-1]["date"] == anchor
    assert all(row["date"] <= anchor for row in p3_input["records"])
    assert len(p3_input["records"]) == len(rows) - 3
    assert p3_input["input_contract"]["record_count"] == len(rows) - 3
    assert p3_input["input_contract"]["input_hash"] != payload["input_contract"]["input_hash"]
    assert p3_input["analysis_as_of"] == anchor


def test_historical_rejects_ambiguous_dates_and_missing_anchor_before_prediction():
    rows = _records(30)
    bad_rows = [dict(row) for row in rows]
    bad_rows[3]["date"] = "not-a-date"
    bad_payload = _payload(bad_rows, purpose="display_history")
    forecast = _Forecast()
    service = _service(lambda *_args, **_kwargs: (bad_payload, None), forecast=forecast)
    bad_result = service.analyze(_request(mode="historical", anchor_date=rows[-1]["date"]))
    assert bad_result["success"] is False
    assert "historical_record_date_invalid_or_ambiguous" in bad_result["reason_codes"]
    assert forecast.calls == []

    payload = _payload(rows, purpose="display_history")
    missing_anchor = "2026-10-28"
    result = _service(lambda *_args, **_kwargs: (payload, None), forecast=forecast).analyze(
        _request(mode="historical", anchor_date=missing_anchor)
    )
    assert result["success"] is False
    assert "historical_anchor_not_present_in_records" in result["reason_codes"]
    assert forecast.calls == []


def test_missing_exchange_is_unknown_never_inferred_from_code():
    payload = _payload()
    forecast = _Forecast()
    result = _service(lambda *_args, **_kwargs: (payload, None), forecast=forecast).analyze(
        _request(exchange=None)
    )

    assert result["exchange_identity_status"] == "unknown"
    assert result["identity_validation"] == "unknown"
    assert forecast.calls == []
    assert result["success"] is False
    assert result["gate_state"] == "model_not_applicable"
    snapshot = result["daily_forecast"]
    assert snapshot["data_status"] == "unavailable"
    assert snapshot["forecast_id"] is None
    assert "identity_unconfirmed" in snapshot["reason_codes"]
    assert snapshot["target_contract"]["target_dates"] == [None, None, None]
    assert len(snapshot["horizon_results"]) == 3
    assert all(item["target_date"] is None for item in snapshot["horizon_results"])
    assert all(item["point_return"] is None for item in snapshot["horizon_results"])
    assert all(item["point_price"] is None for item in snapshot["horizon_results"])
    assert "identity_unconfirmed" in result["reason_codes"]


def test_missing_exchange_with_real_p3_dependency_is_blocked_before_forecast_persistence(tmp_path):
    from analysis.daily_forecast_service import DailyForecastService
    from data_store.daily_forecast_repo import DailyForecastRepository

    payload = _payload()
    repository = DailyForecastRepository(tmp_path)
    factors = []
    forecast = DailyForecastService()
    predict_calls = []
    original_predict = forecast.predict

    def counted_predict(*args, **kwargs):
        predict_calls.append((args, kwargs))
        return original_predict(*args, **kwargs)

    forecast.predict = counted_predict
    service = ReviewOrchestrationService(
        kline_fetcher=lambda *_args, **_kwargs: (payload, None),
        daily_forecast_service=forecast,
        repository=repository,
        clock=lambda: NOW,
        calendar_supplier=_calendar_supplier,
        factor_calculator=lambda records, input_contract: factors.append(
            (records, input_contract)
        ) or {"record_count": len(records)},
    )

    # Positive control: the exact repository format is snapshot.jsonl, and a
    # valid explicit-exchange request really commits one before we test the gate.
    positive = service.analyze(_request(request_id="snapshot-positive-control", exchange="SSE"))
    assert positive["success"] is True
    saved_before = sorted(tmp_path.rglob("snapshot.jsonl"))
    assert len(saved_before) == 1
    assert repository.get_forecast(positive["daily_forecast"]["forecast_id"])["forecast_id"] == positive["daily_forecast"]["forecast_id"]
    assert len(predict_calls) == 1

    result = service.analyze(_request(request_id="missing-exchange-no-snapshot", exchange=None))

    assert result["success"] is False
    assert result["identity_validation"] == "unknown"
    assert result["gate_state"] == "model_not_applicable"
    snapshot = result["daily_forecast"]
    assert snapshot["data_status"] == "unavailable"
    assert snapshot["forecast_id"] is None
    assert "identity_unconfirmed" in snapshot["reason_codes"]
    assert snapshot["target_contract"]["target_dates"] == [None, None, None]
    assert len(snapshot["horizon_results"]) == 3
    assert all(item["target_date"] is None for item in snapshot["horizon_results"])
    assert all(item["point_return"] is None for item in snapshot["horizon_results"])
    assert all(item["point_price"] is None for item in snapshot["horizon_results"])
    assert factors and len(factors) == 2  # positive control plus gated facts remain reviewable
    assert len(predict_calls) == 1  # missing exchange stopped before P3
    assert sorted(tmp_path.rglob("snapshot.jsonl")) == saved_before
    assert not any("missing-exchange-no-snapshot" in path.read_text(encoding="utf-8") for path in saved_before)


def test_unknown_bar_completion_is_preserved_and_mocked_p3_remains_unavailable():
    payload = _payload(provisional=None)
    factors, forecast = [], _Forecast(unavailable=True)
    result = _service(
        lambda *_args, **_kwargs: (payload, None),
        forecast=forecast,
        factors=lambda records, input_contract: factors.append((records, input_contract)) or {
            "record_count": len(records), "input_hash": input_contract["input_hash"],
        },
    ).analyze(_request(exchange="SSE", request_id="unknown-bar-completion"))

    assert result["success"] is False
    assert result["data_status"] == "available"  # observed facts remain reviewable
    assert result["input_ref"]["provisional"] is None
    assert "bar_completion_unknown" in result["input_ref"]["reason_codes"]
    assert result["review"]["quant_evidence"]["record_count"] == len(payload["records"])
    assert result["daily_forecast"]["data_status"] == "unavailable"
    assert result["gate_state"] == "model_not_applicable"
    assert len(factors) == 1 and len(forecast.calls) == 1


@pytest.mark.parametrize("review_request,code", [
    (_request(mode="unknown"), "invalid_mode"),
    (_request(model_id="invented"), "unsupported_model_id"),
    (_request(mode="historical"), "historical_anchor_date_required"),
    (_request(mode="historical", anchor_date="2026-02-30"), "invalid_anchor_date"),
    (_request(exchange="NYSE"), "unsupported_exchange"),
])
def test_invalid_request_contract_is_rejected_before_fetch(review_request, code):
    calls = []
    service = _service(lambda *args, **kwargs: calls.append((args, kwargs)))
    with pytest.raises(ReviewRequestError) as exc:
        service.analyze(review_request)
    assert exc.value.code == code
    assert calls == []


def test_get_is_read_only_and_invalid_or_missing_ids_are_explicit():
    repo = _Repo()
    repo.snapshots["dfv1-" + "a" * 64] = {"forecast_id": "dfv1-" + "a" * 64}
    calls = []
    forecast = _Forecast()
    clock_calls = []
    service = ReviewOrchestrationService(
        kline_fetcher=lambda *args, **kwargs: calls.append("fetch"),
        daily_forecast_service=forecast, repository=repo,
        clock=lambda: clock_calls.append("clock"),
        factor_calculator=lambda *args, **kwargs: calls.append("factor"),
    )
    result = service.get(repo.snapshots.keys().__iter__().__next__())
    assert result["daily_forecast"]["forecast_id"] == "dfv1-" + "a" * 64
    assert result["events"] == result["labels"] == []
    assert calls == []
    assert forecast.calls == []
    assert clock_calls == []
    with pytest.raises(ReviewRequestError):
        service.get("bad-id")
    with pytest.raises(FileNotFoundError):
        service.get("dfv1-" + "b" * 64)
