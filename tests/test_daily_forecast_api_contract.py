"""P4a Robyn API contracts invoked in-process; no server socket or live source."""
from __future__ import annotations

import importlib
import json
import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from analysis.quant_contracts import build_kline_input_contract


NOW = datetime.fromisoformat("2026-10-27T10:00:00+08:00")
CODE = "600000"
AUTH_TOKEN = "A" * 54


def _records(count=41):
    days = []
    cursor = date(2026, 10, 27)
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


def _payload(*, provisional=False, price_adjustment="qfq"):
    rows = _records()
    payload = {
        "code": CODE,
        "period": "daily",
        "purpose": "current_review",
        "source": "synthetic_test_fixture",
        "price_adjustment": price_adjustment,
        "adjustment_contract": {
            "adjustment_mode": price_adjustment,
            "basis_reference": "synthetic fixture; no vendor claim",
        },
        "request_at": NOW.isoformat(),
        "received_at": NOW.isoformat(),
        "data_as_of": rows[-1]["date"],
        "available": True,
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
            "gap_status": "complete",
        },
        "records": rows,
    }
    payload["input_contract"] = build_kline_input_contract(payload, request_at=NOW)
    return payload


def _calendar_supplier(*, exchange, anchor_date, generated_at, **_kwargs):
    open_dates = ["2026-10-28", "2026-10-29", "2026-10-30"]
    return {
        "exchange": exchange,
        "source": "synthetic_test_calendar",
        "version": "fixture-v1",
        # The fixture represents one persisted calendar snapshot.  Keeping its
        # evidence timestamp stable makes request retries idempotent, just as a
        # production calendar row would be when the target sessions are unchanged.
        "as_of": NOW.isoformat(),
        "covered_from": anchor_date,
        "covered_through": open_dates[-1],
        "open_dates": [anchor_date, *open_dates],
        "complete": True,
    }


@pytest.fixture
def robyn_module(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "user"))
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)
    monkeypatch.setattr(
        "data_store.official_calendar.prospective_target_session",
        lambda _generated_at: "2026-10-28",
    )
    module = importlib.import_module("webui.robyn_app")
    class FakeC6Auth:
        def user_for_token(self, token):
            if token == AUTH_TOKEN:
                return {"id": "daily-test-user", "username": "daily-test"}
            return None
    monkeypatch.setattr(module, "_C6_AUTH_SERVICE", FakeC6Auth())
    original_run = module.webui_core.run_daily_forecast
    def run_with_test_calendar(request_payload, **dependencies):
        dependencies.setdefault("calendar_supplier", _calendar_supplier)
        return original_run(request_payload, **dependencies)
    monkeypatch.setattr(module.webui_core, "run_daily_forecast", run_with_test_calendar)
    module.webui_core.RESULTS_DIR = Path(tmp_path / "results")
    module.webui_core.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    yield module
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)


def _request(body=None, *, path="/", path_params=None, raw_body=None):
    raw = raw_body if raw_body is not None else (
        b"" if body is None else json.dumps(body).encode("utf-8")
    )
    return SimpleNamespace(
        body=raw,
        headers={"authorization": f"Bearer {AUTH_TOKEN}"},
        path_params=path_params or {},
        ip_addr="127.0.0.1",
        url=SimpleNamespace(path=path),
        query_params=None,
    )


def _response_json(response):
    raw = response.description
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)


def _account_results_dir(robyn_module):
    """Mirror the authenticated request scope used by the production service."""
    return Path(robyn_module.webui_core.USER_ROOT) / "accounts" / "daily-test-user" / "results"


def test_real_registered_post_and_get_routes_use_core_and_persist_under_temp_root(
    robyn_module, monkeypatch,
):
    from types import SimpleNamespace as NS
    from data_store.daily_forecast_repo import DailyForecastRepository

    payload = _payload()
    fetches = []

    def fetcher(code, **kwargs):
        fetches.append((code, kwargs))
        return payload, None

    monkeypatch.setattr(
        robyn_module.webui_core,
        "STOCK_KLINE_SERVICE",
        NS(get_payload=fetcher),
    )
    original_run = robyn_module.webui_core.run_daily_forecast

    def run_with_confirmed_calendar(request_payload):
        def calendar_supplier(*, exchange, anchor_date, generated_at, **_kwargs):
            open_dates = ["2026-10-28", "2026-10-29", "2026-10-30"]
            return {
                "exchange": exchange,
                "source": "synthetic_test_calendar",
                "version": "fixture-v1",
                "as_of": generated_at.isoformat(),
                "covered_from": anchor_date,
                "covered_through": open_dates[-1],
                "open_dates": open_dates,
                "complete": True,
            }

        return original_run(
            request_payload,
            calendar_supplier=calendar_supplier,
            clock=lambda: NOW + timedelta(seconds=1),
        )

    monkeypatch.setattr(
        robyn_module.webui_core, "run_daily_forecast", run_with_confirmed_calendar
    )
    routes = set(robyn_module.NATIVE_ROUTE_KEYS)
    assert ("POST", "/api/daily-forecast") in routes
    assert ("GET", "/api/daily-forecast/:forecast_id") in routes

    post = robyn_module.daily_forecast_create(_request({
        "code": CODE,
        "exchange": "SSE",
        "request_id": "api-p4a-001",
        "mode": "current",
        "model_id": "zero-return-b0-v1",
    }, path="/api/daily-forecast"))
    body = _response_json(post)

    assert post.status_code == 200
    assert body["success"] is True
    assert body["data"]["persistence"]["status"] == "saved"
    assert body["data"]["fetcher_invoked"] is True
    assert body["data"]["exchange_identity_status"] == "code_prefix_verified"
    assert fetches == [(CODE, {
        "period": "daily", "limit": 500, "force_refresh": True,
        "purpose": "current_review", "local_only": True,
        "observation_cutoff_at": None, "expected_trade_date": None,
    })]

    forecast_id = body["data"]["daily_forecast"]["forecast_id"]
    repository = DailyForecastRepository(_account_results_dir(robyn_module))
    committed_before = repository.get_forecast(forecast_id)
    assert [item["target_date"] for item in committed_before["horizon_results"]] == [
        "2026-10-28", "2026-10-29", "2026-10-30",
    ]
    event = {
        "event_id": "api-get-status-1",
        "event_type": "review_note",
        "recorded_at": NOW.isoformat(),
        "reason_codes": ["fixture"],
    }
    assert repository.append_status(forecast_id, event)["status"] == "appended"

    horizon = committed_before["horizon_results"][0]
    anchor_price = committed_before["anchor"]["price"]
    label_observed_at = datetime.fromisoformat(
        f"{horizon['target_date']}T16:10:00+08:00"
    )
    actual_close = anchor_price * 1.02
    actual_return = actual_close / anchor_price - 1.0
    label = {
        "label_event_id": "api-get-label-1",
        "target_horizon": 1,
        "target_date": horizon["target_date"],
        "label_state": "mature",
        "version": 1,
        "actual_close": actual_close,
        "actual_return": actual_return,
        "recorded_at": label_observed_at.isoformat(),
        "source": {
            "provider": "synthetic_label_fixture",
            "version": "fixture-v1",
            "code": committed_before["code"],
            "price_adjustment": committed_before["input_ref"]["price_adjustment"],
            "observed_at": label_observed_at.isoformat(),
            "source_complete_through_date": horizon["target_date"],
            "complete": True,
        },
    }
    assert repository.append_label(forecast_id, label)["status"] == "appended"
    expected_events = repository.list_events(forecast_id)
    expected_labels = repository.list_labels(forecast_id)
    committed_events = next(
        item for item in expected_events if item["event_id"] == "api-get-status-1"
    )
    committed_label = next(
        item for item in expected_labels
        if item["label_event_id"] == "api-get-label-1"
    )

    original_get = robyn_module.webui_core.get_daily_forecast
    side_effects = []

    def forbidden(name):
        def fail(*_args, **_kwargs):
            side_effects.append(name)
            raise AssertionError(f"GET must not invoke {name}")
        return fail

    robyn_module.webui_core.get_daily_forecast = lambda forecast_id: original_get(
        forecast_id,
        kline_fetcher=forbidden("fetch"),
        daily_forecast_service=SimpleNamespace(predict=forbidden("p3")),
        clock=forbidden("clock"),
        factor_calculator=forbidden("factor"),
    )
    committed_snapshot = next(
        _account_results_dir(robyn_module).rglob("snapshot.jsonl")
    )
    committed_bytes = committed_snapshot.read_bytes()
    get = robyn_module.daily_forecast_get(
        _request(path=f"/api/daily-forecast/{forecast_id}",
                 path_params={"forecast_id": forecast_id}),
        forecast_id=forecast_id,
    )
    get_body = _response_json(get)
    assert get.status_code == 200
    assert get_body["success"] is True
    assert get_body["data"]["daily_forecast"] == committed_before
    assert get_body["data"]["exchange_identity_status"] == "caller_asserted_unverified"
    assert committed_events in get_body["data"]["events"]
    assert committed_label in get_body["data"]["labels"]
    assert committed_label["actual_return"] == actual_return
    assert side_effects == []
    assert committed_snapshot.read_bytes() == committed_bytes
    assert fetches == [(CODE, {
        "period": "daily", "limit": 500, "force_refresh": True,
        "purpose": "current_review", "local_only": True,
        "observation_cutoff_at": None, "expected_trade_date": None,
    })]


def test_real_post_returns_structured_503_for_p1_gate_without_claiming_vendor_call(
    robyn_module, monkeypatch,
):
    blocked = _payload()
    blocked["available"] = False
    blocked["gap_status"] = "unknown_expected_timeline"
    blocked["range_coverage"]["gap_status"] = "unknown_expected_timeline"
    blocked["input_contract"].update({
        "data_status": "unavailable",
        "analysis_allowed": False,
        "reason_codes": ["unknown_expected_timeline"],
        "existing_gap_status": "unknown_expected_timeline",
    })
    monkeypatch.setattr(
        robyn_module.webui_core,
        "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: (blocked, None)),
    )

    response = robyn_module.daily_forecast_create(_request({
        "code": CODE, "exchange": "SSE", "request_id": "api-blocked-001",
        "mode": "current", "model_id": "legacy-drift-b1-v1",
    }, path="/api/daily-forecast"))
    body = _response_json(response)

    assert response.status_code == 503
    assert body["success"] is False
    assert body["error"]["code"] == "gate_blocked"
    assert body["data"]["provider_request_state"] == "not_attempted"
    assert body["data"]["gap_status"] == "unknown_expected_timeline"
    assert "unknown_expected_timeline" in body["data"]["reason_codes"]
    assert "unknown_expected_timeline" in body["error"]["reason_codes"]
    assert body["data"]["daily_forecast"] is None
    assert body["data"]["review"]["quant_evidence"] is None


def test_real_post_fetch_failure_never_returns_an_existing_snapshot(robyn_module, monkeypatch):
    payload = _payload()
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: (payload, None)),
    )
    success = robyn_module.daily_forecast_create(_request({
        "code": CODE, "exchange": "SSE", "request_id": "old-snapshot-positive",
        "mode": "current", "model_id": "zero-return-b0-v1",
    }, path="/api/daily-forecast"))
    saved = _response_json(success)
    old_forecast_id = saved["data"]["daily_forecast"]["forecast_id"]
    snapshot_files_before = sorted(_account_results_dir(robyn_module).rglob("snapshot.jsonl"))
    assert success.status_code == 200
    assert len(snapshot_files_before) == 1
    assert json.loads(snapshot_files_before[0].read_text(encoding="utf-8").splitlines()[0])["forecast_id"] == old_forecast_id

    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: (None, "synthetic_source_timeout")),
    )
    failed = robyn_module.daily_forecast_create(_request({
        "code": CODE, "exchange": "SSE", "request_id": "new-source-failure",
        "mode": "current", "model_id": "zero-return-b0-v1",
    }, path="/api/daily-forecast"))
    body = _response_json(failed)
    assert failed.status_code == 503
    assert body["success"] is False
    assert body["error"]["code"] == "fetch_failed"
    assert body["error"]["reason_codes"] == ["kline_fetch_failed"]
    assert body["data"]["reason_codes"] == ["kline_fetch_failed"]
    assert body["data"]["daily_forecast"] is None
    assert body["data"]["daily_forecast"] != saved["data"]["daily_forecast"]
    assert sorted(_account_results_dir(robyn_module).rglob("snapshot.jsonl")) == snapshot_files_before


def test_real_post_keeps_a_trusted_fetch_reason_code(robyn_module, monkeypatch):
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: (None, "kline_payload_unavailable")),
    )
    response = robyn_module.daily_forecast_create(_request({
        "code": CODE, "exchange": "SSE", "request_id": "trusted-fetch-code-001",
        "mode": "current", "model_id": "zero-return-b0-v1",
    }, path="/api/daily-forecast"))
    body = _response_json(response)

    assert response.status_code == 503
    assert body["success"] is False
    assert body["error"]["code"] == "fetch_failed"
    assert body["error"]["reason_codes"] == ["kline_payload_unavailable"]
    assert body["data"]["reason_codes"] == ["kline_payload_unavailable"]


@pytest.mark.parametrize("bad_return", [
    {"payload": _payload()},
    (_payload(),),
])
def test_real_post_maps_malformed_fetcher_return_to_structured_503(
    robyn_module, monkeypatch, bad_return,
):
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: bad_return),
    )
    response = robyn_module.daily_forecast_create(_request({
        "code": CODE, "exchange": "SSE", "request_id": "bad-fetch-contract",
        "mode": "current", "model_id": "zero-return-b0-v1",
    }, path="/api/daily-forecast"))
    body = _response_json(response)

    assert response.status_code == 503
    assert body["success"] is False
    assert body["error"]["code"] == "fetch_failed"
    assert body["error"]["reason_codes"] == ["kline_fetcher_return_contract_invalid"]
    assert body["data"]["reason_codes"] == ["kline_fetcher_return_contract_invalid"]
    assert body["data"]["daily_forecast"] is None
    assert body["data"]["persistence"]["status"] == "not_attempted"
    assert list(_account_results_dir(robyn_module).rglob("snapshot.jsonl")) == []


def test_real_post_fetch_failure_redacts_unknown_provider_details(
    robyn_module, monkeypatch,
):
    secret_path = r"C:\private\provider-config\token=sentinel-secret-7f3a"
    unknown_code = "provider_error:" + secret_path
    unknown_state = "state:" + secret_path

    class ProviderFailure(RuntimeError):
        error_code = unknown_code
        state = unknown_state

    def fail_fetch(*_args, **_kwargs):
        raise ProviderFailure("request failed at " + secret_path)

    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=fail_fetch),
    )
    response = robyn_module.daily_forecast_create(_request({
        "code": CODE, "exchange": "SSE", "request_id": "fetch-redaction-001",
        "mode": "current", "model_id": "zero-return-b0-v1",
    }, path="/api/daily-forecast"))
    body = _response_json(response)
    encoded = json.dumps(body, ensure_ascii=False)

    assert response.status_code == 503
    assert body["success"] is False
    assert body["error"]["code"] == "fetch_failed"
    assert body["error"]["reason_codes"] == ["kline_fetch_failed"]
    assert body["data"]["reason_codes"] == ["kline_fetch_failed"]
    assert secret_path not in encoded
    assert "sentinel-secret-7f3a" not in encoded
    assert "provider_error:" not in encoded
    assert "synthetic_source_timeout" not in encoded
    assert body["data"]["daily_forecast"] is None


@pytest.mark.parametrize(("payload_changes", "field", "expected", "reason"), [
    ({"provisional": True}, "provisional", True, "records_provisional"),
    ({"price_adjustment": "unknown"}, "price_adjustment", "unknown", "price_adjustment_unknown"),
])
def test_real_post_preserves_provisional_and_unknown_adjustment_as_not_applicable(
    robyn_module, monkeypatch, payload_changes, field, expected, reason,
):
    payload = _payload(**payload_changes)
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: (payload, None)),
    )
    response = robyn_module.daily_forecast_create(_request({
        "code": CODE, "exchange": "SSE", "request_id": f"unknown-input-{field}",
        "mode": "current", "model_id": "legacy-drift-b1-v1",
    }, path="/api/daily-forecast"))
    body = _response_json(response)

    assert response.status_code == 503
    assert body["success"] is False
    assert body["data"]["gate_state"] == "model_not_applicable"
    assert body["data"]["daily_forecast"] is None
    assert body["data"]["input_ref"][field] == expected
    assert reason in body["data"]["input_ref"]["reason_codes"]
    assert reason in body["data"]["reason_codes"]


def test_post_maps_and_persists_complete_unavailable_p3_snapshot(robyn_module, monkeypatch):
    from analysis.daily_forecast_service import DailyForecastService
    from data_store.daily_forecast_repo import DailyForecastRepository
    from analysis.daily_forecast_service import _unavailable

    payload = _payload()
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: (payload, None)),
    )
    p3_calls = []
    def return_unavailable(_self, input_snapshot, model_ref, **kwargs):
        p3_calls.append((input_snapshot, model_ref, kwargs))
        return _unavailable(
            request_id=kwargs["request_id"],
            generated_at=kwargs["generated_at"],
            input_snapshot=input_snapshot,
            model_ref=model_ref,
            reasons=["synthetic_p3_unavailable"],
            calendar_ref=kwargs.get("calendar_ref"),
        )

    monkeypatch.setattr(DailyForecastService, "predict", return_unavailable)
    response = robyn_module.daily_forecast_create(_request({
        "code": CODE, "exchange": "SSE", "request_id": "p3-unavailable-503",
        "mode": "current", "model_id": "zero-return-b0-v1",
    }, path="/api/daily-forecast"))
    body = _response_json(response)

    assert response.status_code == 503
    assert body["success"] is False
    assert body["error"]["code"] == "model_not_applicable"
    assert "synthetic_p3_unavailable" in body["error"]["reason_codes"]
    assert body["data"]["gate_state"] == "model_not_applicable"
    snapshot = body["data"]["daily_forecast"]
    assert snapshot["data_status"] == "unavailable"
    assert body["data"]["persistence"]["status"] == "saved"
    assert len(p3_calls) == 1
    repository = DailyForecastRepository(_account_results_dir(robyn_module))
    assert repository.get_forecast(snapshot["forecast_id"]) == snapshot
    assert p3_calls[0][0]["input_contract"] == payload["input_contract"]


def test_real_post_factor_failure_preserves_p1_and_stops_p3_and_persistence(
    robyn_module, monkeypatch,
):
    from analysis.daily_forecast_service import DailyForecastService
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services import review_orchestration_service

    payload = _payload()
    payload["gap_status"] = "complete"
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: (payload, None)),
    )
    factor_calls, p3_calls, persist_calls = [], [], []

    def fail_factor(*_args, **_kwargs):
        factor_calls.append(True)
        raise RuntimeError("synthetic_factor_failure")

    def observe_p3(*_args, **_kwargs):
        p3_calls.append(True)
        raise AssertionError("P3 must not run after factor failure")

    def observe_persistence(_self, _snapshot):
        persist_calls.append(True)
        raise AssertionError("persistence must not run after factor failure")

    monkeypatch.setattr(review_orchestration_service, "compute_daily_factors", fail_factor)
    monkeypatch.setattr(DailyForecastService, "predict", observe_p3)
    monkeypatch.setattr(DailyForecastRepository, "create_forecast", observe_persistence)

    response = robyn_module.daily_forecast_create(_request({
        "code": CODE, "exchange": "SSE", "request_id": "factor-failure-503",
        "mode": "current", "model_id": "zero-return-b0-v1",
    }, path="/api/daily-forecast"))
    body = _response_json(response)

    assert response.status_code == 503
    assert body["success"] is False
    assert body["error"]["code"] == "factor_calculation_failed"
    assert "factor_calculation_failed" in body["error"]["reason_codes"]
    assert body["data"]["gate_state"] == "factor_calculation_failed"
    assert body["data"]["data_status"] == "available"
    assert body["data"]["daily_forecast"] is None
    assert body["data"]["review"]["quant_evidence"] is None
    assert body["data"]["input_ref"]["input_hash"] == payload["input_contract"]["input_hash"]
    assert body["data"]["input_ref"]["reason_codes"] == payload["input_contract"]["reason_codes"]
    assert body["data"]["gap_status"] == "complete"
    assert "synthetic_factor_failure" not in json.dumps(body, ensure_ascii=False)
    assert len(factor_calls) == 1
    assert p3_calls == []
    assert persist_calls == []


def test_real_post_retry_reuses_the_committed_snapshot(robyn_module, monkeypatch):
    payload = _payload()
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: (payload, None)),
    )
    request = {
        "code": CODE, "exchange": "SSE", "request_id": "same-post-retry",
        "mode": "current", "model_id": "zero-return-b0-v1",
    }
    first = robyn_module.daily_forecast_create(_request(request, path="/api/daily-forecast"))
    second = robyn_module.daily_forecast_create(_request(request, path="/api/daily-forecast"))
    first_body, second_body = _response_json(first), _response_json(second)

    assert first.status_code == second.status_code == 200
    assert first_body["data"]["daily_forecast"]["forecast_id"] == second_body["data"]["daily_forecast"]["forecast_id"]
    assert first_body["data"]["daily_forecast"] == second_body["data"]["daily_forecast"]
    assert len(list(_account_results_dir(robyn_module).rglob("snapshot.jsonl"))) == 1


def test_real_post_reports_persistence_failure_without_claiming_saved(
    robyn_module, monkeypatch,
):
    from data_store.daily_forecast_repo import DailyForecastRepository

    payload = _payload()
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: (payload, None)),
    )

    def fail_persist(_self, _snapshot):
        raise OSError("synthetic_write_failure")

    original_create = DailyForecastRepository.create_forecast
    positive = robyn_module.daily_forecast_create(_request({
        "code": CODE, "exchange": "SSE", "request_id": "persist-positive-control",
        "mode": "current", "model_id": "zero-return-b0-v1",
    }, path="/api/daily-forecast"))
    positive_body = _response_json(positive)
    assert positive.status_code == 200
    assert positive_body["success"] is True
    positive_snapshots = sorted(_account_results_dir(robyn_module).rglob("snapshot.jsonl"))
    assert len(positive_snapshots) == 1
    positive_snapshot_path = positive_snapshots[0]
    positive_snapshot_bytes = positive_snapshot_path.read_bytes()
    positive_snapshot_id = json.loads(positive_snapshot_bytes.splitlines()[0])["forecast_id"]
    assert positive_snapshot_id == positive_body["data"]["daily_forecast"]["forecast_id"]

    request = {
        "code": CODE, "exchange": "SSE", "request_id": "persist-failure-001",
        "mode": "current", "model_id": "zero-return-b0-v1",
    }
    monkeypatch.setattr(DailyForecastRepository, "create_forecast", fail_persist)
    response = robyn_module.daily_forecast_create(_request(
        request, path="/api/daily-forecast"
    ))
    body = _response_json(response)

    assert response.status_code == 503
    assert body["success"] is False
    assert body["error"]["code"] == "persistence_failed"
    assert body["data"]["gate_state"] == "persistence_failed"
    assert body["data"]["persistence"]["status"] == "persistence_failed"
    assert body["data"]["data_status"] == "available"
    assert body["data"]["daily_forecast"]["data_status"] == "available"
    assert body["data"]["persistence"]["status"] != "saved"
    assert sorted(_account_results_dir(robyn_module).rglob("snapshot.jsonl")) == positive_snapshots
    assert positive_snapshot_path.read_bytes() == positive_snapshot_bytes

    monkeypatch.setattr(DailyForecastRepository, "create_forecast", original_create)
    retried = robyn_module.daily_forecast_create(_request(
        request, path="/api/daily-forecast"
    ))
    retried_body = _response_json(retried)
    assert retried.status_code == 200
    assert retried_body["success"] is True
    assert retried_body["data"]["persistence"]["status"] == "saved"
    assert retried_body["data"]["daily_forecast"]["forecast_id"] == body["data"]["daily_forecast"]["forecast_id"]
    saved_after_retry = sorted(_account_results_dir(robyn_module).rglob("snapshot.jsonl"))
    assert len(saved_after_retry) == 2
    assert positive_snapshot_path.read_bytes() == positive_snapshot_bytes


@pytest.mark.parametrize(("body", "expected_code"), [
    ({}, "invalid_stock_code"),
    ({"code": CODE, "request_id": "bad-mode", "mode": "future"}, "invalid_mode"),
    ({"code": CODE, "request_id": "bad-model", "mode": "current", "model_id": "not-allowed"}, "unsupported_model_id"),
])
def test_real_post_invalid_contract_returns_400_before_core_fetch(
    robyn_module, monkeypatch, body, expected_code,
):
    calls = []
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: calls.append("fetcher_called")),
    )
    response = robyn_module.daily_forecast_create(
        _request(body, path="/api/daily-forecast")
    )
    payload = _response_json(response)
    assert response.status_code == 400
    if expected_code == "invalid_stock_code":
        assert payload == {"error": "Invalid stock code"}
        assert calls == []
        return
    assert payload["success"] is False
    assert payload["data"] is None
    assert payload["error"]["code"] == expected_code
    assert isinstance(payload["error"]["message"], str)
    assert calls == []


@pytest.mark.parametrize("raw_body", [
    b"",        # empty body
    b"{",       # malformed JSON
    b"[]",      # valid JSON, wrong top-level type
])
def test_real_post_maps_empty_malformed_and_non_object_json_to_structured_400(
    robyn_module, monkeypatch, raw_body,
):
    calls = []
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: calls.append("fetcher_called")),
    )
    response = robyn_module.daily_forecast_create(_request(
        path="/api/daily-forecast", raw_body=raw_body
    ))
    body = _response_json(response)

    assert response.status_code == 400
    assert body == {"error": "Invalid stock code"}
    assert calls == []


def test_real_get_maps_invalid_and_missing_ids_and_stock_kline_route_is_unchanged(
    robyn_module, monkeypatch,
):
    get_invalid = robyn_module.daily_forecast_get(
        _request(path="/api/daily-forecast/bad", path_params={"forecast_id": "bad"}),
        forecast_id="bad",
    )
    get_missing_id = "dfv1-" + "b" * 64
    get_missing = robyn_module.daily_forecast_get(
        _request(path=f"/api/daily-forecast/{get_missing_id}",
                 path_params={"forecast_id": get_missing_id}),
        forecast_id=get_missing_id,
    )
    assert get_invalid.status_code == 400
    assert get_missing.status_code == 404
    invalid_body = _response_json(get_invalid)
    missing_body = _response_json(get_missing)
    assert invalid_body["success"] is False
    assert invalid_body["data"] is None
    assert invalid_body["error"]["code"] == "invalid_forecast_id"
    assert isinstance(invalid_body["error"]["message"], str)
    assert missing_body["success"] is False
    assert missing_body["data"] is None
    assert missing_body["error"]["code"] == "forecast_not_found"

    fixture_payload = {"code": CODE, "source": "synthetic", "records": [{"date": "2026-10-27"}]}
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_get_stock_kline_payload",
        lambda code, **_kwargs: (fixture_payload, None),
    )
    old_route = robyn_module.get_stock_kline(
        _request(path=f"/api/stock-kline/{CODE}", path_params={"stock_code": CODE}),
        stock_code=CODE,
    )
    assert old_route.status_code == 200
    assert _response_json(old_route) == {"success": True, "data": fixture_payload}
    assert ("GET", "/api/stock-kline/:stock_code") in set(robyn_module.NATIVE_ROUTE_KEYS)


def test_current_daily_forecast_api_ignores_research_factor_payload_for_formal_snapshot(
    robyn_module, monkeypatch,
):
    from analysis.factors.daily import compute_daily_factors

    payload = _payload()
    research_evidence = compute_daily_factors(
        payload["records"], input_contract=payload["input_contract"],
    )
    assert research_evidence["overall_status"] == "available"
    monkeypatch.setattr(
        robyn_module.webui_core, "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_args, **_kwargs: (payload, None)),
    )

    def create(request_id, include_research):
        body = {
            "code": CODE, "exchange": "SSE", "request_id": request_id,
            "mode": "current", "model_id": "zero-return-b0-v1",
        }
        if include_research:
            body["daily_factor_evidence"] = research_evidence
        response = robyn_module.daily_forecast_create(
            _request(body, path="/api/daily-forecast"),
        )
        data = _response_json(response)
        assert response.status_code == 200, data
        assert data["success"] is True
        return data["data"]

    baseline = create("research-isolation-without-factors", False)
    with_research = create("research-isolation-with-factors", True)
    baseline_forecast = baseline["daily_forecast"]
    research_forecast = with_research["daily_forecast"]
    assert baseline["gate_state"] == with_research["gate_state"] == "admitted"
    assert baseline["persistence"]["status"] == with_research["persistence"]["status"] == "saved"
    assert baseline["input_ref"] == with_research["input_ref"]
    assert baseline["review"] == with_research["review"]
    assert baseline_forecast["input_ref"] == research_forecast["input_ref"]
    assert baseline_forecast["model_input_snapshot"] == research_forecast["model_input_snapshot"]
    assert baseline_forecast["model_ref"] == research_forecast["model_ref"]
    assert baseline_forecast["target_contract"] == research_forecast["target_contract"]
    assert baseline_forecast["horizon_results"] == research_forecast["horizon_results"]
    assert baseline_forecast["data_status"] == research_forecast["data_status"] == "available"
    assert baseline["candidate_diagnostics"]["knowledge_graph_archive"]["status"] == "not_configured"
    assert with_research["candidate_diagnostics"]["knowledge_graph_archive"]["status"] == "not_configured"
    assert baseline_forecast["input_ref"]["input_hash"] == research_forecast["input_ref"]["input_hash"]
    assert "daily_factor_evidence" not in json.dumps(research_forecast, ensure_ascii=False)
    assert "decision_score" not in research_forecast
    assert "framework" not in research_forecast
