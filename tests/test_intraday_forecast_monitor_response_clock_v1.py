"""Versioned clock-order regression for live K-line fetch validation."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from data_store import calendar_repo, connection
from data_store.capture_task_repo import CaptureTaskRepository
from data_store.prediction_input_ref import ensure_schema as ensure_input_ref_schema
from scripts import intraday_forecast_monitor as monitor
from webui.services import intraday_prediction_service as prediction
from webui.services import user_context


DAY = "2026-10-26"
TZ = ZoneInfo("Asia/Shanghai")
CODE = "600010"
STOCKS = [{"code": CODE, "name": "时钟边界样本", "industry": "fixture", "source": "fixture"}]


@pytest.fixture
def response_clock_env(monkeypatch):
    base = monitor.ROOT / "lab_tmp" / f"monitor-response-clock-{uuid.uuid4().hex}"
    user_dir = base / "user"
    results_dir = base / "results"
    user_dir.mkdir(parents=True)
    results_dir.mkdir(parents=True)
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(base / "capture.sqlite"))
    monkeypatch.setenv("KRONOS_USER_DIR", str(user_dir))
    monkeypatch.setenv("KRONOS_RESULTS_DIR", str(results_dir))
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.setattr(user_context, "current_user_id", lambda: None)
    monkeypatch.setattr(monitor, "USER_DIR", user_dir)
    monkeypatch.setattr(monitor, "RESULTS_DIR", results_dir)
    connection.reset_for_testing()
    business_conn = connection.get_conn()
    # The capture transaction rejects DDL; match the production startup contract
    # used by the integration fixture and initialize W3 tables before polling.
    ensure_input_ref_schema(business_conn)
    calendar_repo.upsert([DAY.replace("-", "")], is_open=1)
    clock = {"now": dt.datetime.fromisoformat(f"{DAY}T10:30:11+08:00")}

    class FrozenDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            value = clock["now"]
            return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)

    monkeypatch.setattr(monitor, "dt", SimpleNamespace(
        datetime=FrozenDateTime, date=dt.date, time=dt.time, timedelta=dt.timedelta,
    ))
    monkeypatch.setattr(prediction, "dt", SimpleNamespace(datetime=FrozenDateTime, timedelta=dt.timedelta))

    model_artifact = {"artifact_id": monitor.MODEL_VERSION, "fixture": "response-clock-v1"}
    artifact_bytes = json.dumps(model_artifact, sort_keys=True, separators=(",", ":")).encode("utf-8")
    model_snapshot = {
        "artifact": model_artifact,
        "artifact_id": model_artifact["artifact_id"],
        "sha256": hashlib.sha256(artifact_bytes).hexdigest(),
    }

    def fixed_prediction(code, records, anchor_at, *, now=None, model_snapshot=None):
        anchor_text = str(anchor_at).replace("T", " ")[:19]
        anchor = dt.datetime.fromisoformat(anchor_text).replace(tzinfo=TZ)
        matching = next((row for row in records if str(row.get("date", "")).replace("T", " ")[:19] == anchor_text), {})
        price = float(matching.get("close") or 10.0)
        return {
            "prediction_available": True, "model_version": monitor.MODEL_VERSION,
            "anchor_bar_at": anchor_text, "anchor_price": price,
            "generated_at": (now or clock["now"]).isoformat(timespec="seconds"),
            "direction_confident": False,
            "horizons": {"5": {
                "state": "estimated", "minutes": 5, "direction": "uncertain",
                "target_at": (anchor + dt.timedelta(minutes=5)).isoformat(timespec="seconds"),
                "point_change_pct": 0.1, "change_pct": 0.1, "price": price * 1.001,
                "probability": {"down": 0.25, "neutral": 0.25, "up": 0.5},
                "interval_80_pct": [-0.5, 0.7], "neutral_band_pct": 0.1,
            }},
        }

    monkeypatch.setattr(prediction, "predict", fixed_prediction)
    monkeypatch.setattr(prediction, "_feature_vector", lambda *a, **k: {"fixture_feature": 1.0})
    monkeypatch.setattr(prediction, "load_model_snapshot", lambda: model_snapshot)
    repo = CaptureTaskRepository(connection.db_path())
    try:
        yield {"base": base, "business_conn": business_conn, "clock": clock, "repo": repo}
    finally:
        connection.reset_for_testing()
        shutil.rmtree(base, ignore_errors=True)


def _bars():
    start = dt.datetime.fromisoformat(f"{DAY}T09:30:00")
    end = dt.datetime.fromisoformat(f"{DAY}T10:30:00")
    result = []
    cursor = start
    while cursor <= end:
        close = 10.0 + len(result) * 0.01
        result.append({
            "date": cursor.strftime("%Y-%m-%d %H:%M:%S"),
            "open": close - 0.01, "high": close + 0.03, "low": close - 0.03,
            "close": close, "volume": 1000 + len(result),
        })
        cursor += dt.timedelta(minutes=5)
    return result


def test_response_clock_accepts_fetch_completed_after_poll_start_and_preserves_receipt(monkeypatch, response_clock_env):
    env = response_clock_env
    start_at = env["clock"]["now"]
    slot_end = dt.datetime.fromisoformat(f"{DAY}T10:30:00+08:00")
    run, created = env["repo"].get_or_create_active_run(
        idempotency_key=f"intraday-monitor:{DAY}:{monitor.SELECTION_VERSION}:response-clock-v1",
        trade_date=DAY, pool=STOCKS, seed=20261026,
        selection_version=monitor.SELECTION_VERSION,
        selection_metadata={"requested_count": 1, "selection": "response-clock-fixture"},
        now=start_at,
    )
    assert created is True
    env["repo"].ensure_tasks(run["run_id"], [{
        "instrument_id": CODE, "frequency": "5m", "slot_end": slot_end,
        "due_at": slot_end + dt.timedelta(seconds=10),
        "deadline_at": slot_end + dt.timedelta(seconds=120),
    }])
    received_at = (start_at + dt.timedelta(seconds=1)).isoformat(timespec="seconds")
    service_calls = []
    predictor_calls = []

    def provider_get_payload(code, **kwargs):
        service_calls.append((code, kwargs))
        env["clock"]["now"] = start_at + dt.timedelta(seconds=1)
        return {
            "source": "sina", "cache_source": "sina", "cache_status": "seeded",
            "cache_age_seconds": 0, "data_stale": False, "received_at": received_at,
            "bar_timestamp_convention": "end", "records": _bars(),
        }, None

    def unexpected_monitor_prediction(*args, **kwargs):
        predictor_calls.append(args)
        raise AssertionError("poll must defer forecasting until provenance and slot validation")

    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)
    monkeypatch.setattr(monitor, "predict", unexpected_monitor_prediction)
    manifest = {"run_id": run["run_id"], "snapshot_count": 0, "scored_by_horizon": {}}

    monitor._poll_once(STOCKS, DAY, run["run_id"], "response-clock-worker", env["repo"], manifest, monitor._manifest_path(DAY))

    task = env["repo"].list_run_tasks(run["run_id"])[0]
    stored_received_at = env["business_conn"].execute(
        "SELECT received_at FROM intraday_prediction_sample WHERE trade_date=? AND code=?",
        (DAY, CODE),
    ).fetchone()[0]
    receipt = json.loads(task["result_ref"])
    assert service_calls == [(CODE, {"period": "5m", "limit": 500, "force_refresh": True, "purpose": "current_review"})]
    assert task["status"] == "completed"
    assert task["result_ref"] is not None and receipt["snapshot"]["saved"] is True
    assert manifest["captured_this_poll"] == 1
    assert stored_received_at == received_at
    assert dt.datetime.fromisoformat(received_at) > start_at
    assert dt.datetime.fromisoformat(received_at) <= env["clock"]["now"]
    assert predictor_calls == []
