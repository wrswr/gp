"""Offline integration checks through the real intraday monitor entry points.

Only market I/O and the prediction estimator are deterministic fixtures. The
tests exercise monitor.main/_poll_once, the real capture repository, app schema,
prediction service persistence, journal, and run/task recovery in an isolated
SQLite/runtime tree. They do not call a live provider or start the monitor loop.
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
import sqlite3
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from data_store import calendar_repo, connection
from data_store.prediction_input_ref import ensure_schema as ensure_input_ref_schema
from data_store.capture_task_repo import CaptureTaskRepository
from scripts import intraday_forecast_monitor as monitor
from webui.services import user_context
from webui.services import intraday_prediction_service as prediction


DAY = "2026-10-26"  # Monday, independently inserted into the isolated calendar.
TZ = ZoneInfo("Asia/Shanghai")
CODE = "600000"
POOL = [{"code": CODE, "name": "测试样本", "industry": "fixture", "source": "fixture"}]


@pytest.fixture
def monitor_env(monkeypatch):
    base = monitor.ROOT / "lab_tmp" / f"monitor-integration-{uuid.uuid4().hex}"
    user_dir = base / "user"
    results_dir = base / "results"
    db_file = base / "capture.sqlite"
    user_dir.mkdir(parents=True)
    results_dir.mkdir(parents=True)
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(db_file))
    monkeypatch.setenv("KRONOS_USER_DIR", str(user_dir))
    monkeypatch.setenv("KRONOS_RESULTS_DIR", str(results_dir))
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.setattr(user_context, "current_user_id", lambda: None)
    monkeypatch.setattr(monitor, "USER_DIR", user_dir)
    monkeypatch.setattr(monitor, "RESULTS_DIR", results_dir)

    connection.reset_for_testing()
    business_conn = connection.get_conn()
    # Initialize W3 reference tables before the capture transaction begins.
    ensure_input_ref_schema(business_conn)
    # The real repository returns YYYYMMDD. main() must normalize it against
    # its YYYY-MM-DD task date when checking exchange-day evidence.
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
    # Keep W3's trusted service clock aligned with this deterministic fixture.
    monkeypatch.setattr(prediction, "dt", SimpleNamespace(datetime=FrozenDateTime, timedelta=dt.timedelta))

    def fixed_prediction(code, records, anchor_at, *, now=None, model_snapshot=None):
        anchor_text = str(anchor_at).replace("T", " ")[:19]
        anchor = dt.datetime.fromisoformat(anchor_text).replace(tzinfo=TZ)
        matching = next((item for item in records if str(item.get("date", "")).replace("T", " ")[:19] == anchor_text), {})
        price = float(matching.get("close") or 10.0)
        target = anchor + dt.timedelta(minutes=5)
        return {
            "prediction_available": True,
            "model_version": monitor.MODEL_VERSION,
            "anchor_bar_at": anchor_text,
            "anchor_price": price,
            "generated_at": (now or clock["now"]).isoformat(timespec="seconds"),
            "direction_confident": False,
            "horizons": {
                "5": {
                    "state": "estimated", "minutes": 5, "direction": "uncertain",
                    "target_at": target.isoformat(timespec="seconds"),
                    "point_change_pct": 0.1, "change_pct": 0.1, "price": price * 1.001,
                    "probability": {"down": 0.25, "neutral": 0.25, "up": 0.5},
                    "interval_80_pct": [-0.5, 0.7], "neutral_band_pct": 0.1,
                },
            },
        }

    monkeypatch.setattr(monitor, "predict", fixed_prediction)
    monkeypatch.setattr(prediction, "predict", fixed_prediction)
    monkeypatch.setattr(prediction, "_feature_vector", lambda *a, **k: {"fixture_feature": 1.0})
    monkeypatch.setattr(prediction, "load_model_snapshot", lambda: {
        "sha256": "a" * 64, "artifact_id": monitor.MODEL_VERSION,
    })

    repo = CaptureTaskRepository(connection.db_path())
    try:
        yield {
            "base": base, "business_conn": business_conn, "clock": clock,
            "repo": repo, "results": results_dir, "user": user_dir,
        }
    finally:
        connection.reset_for_testing()
        shutil.rmtree(base, ignore_errors=True)


def _bars(day: str = DAY, last_time: str = "10:30") -> list[dict]:
    end_hour, end_minute = (int(part) for part in last_time.split(":"))
    start = dt.datetime.combine(dt.date.fromisoformat(day), dt.time(9, 30))
    stop = dt.datetime.combine(dt.date.fromisoformat(day), dt.time(end_hour, end_minute))
    bars = []
    cursor = start
    while cursor <= stop:
        index = len(bars)
        close = 10.0 + index * 0.01
        bars.append({
            "date": cursor.strftime("%Y-%m-%d %H:%M:%S"),
            "open": close - 0.01, "high": close + 0.03, "low": close - 0.03,
            "close": close, "volume": 1000 + index,
        })
        cursor += dt.timedelta(minutes=5)
    return bars


def _payload(last_time: str = "10:30"):
    return {
        "source": "sina", "cache_source": "sina", "cache_status": "seeded",
        "cache_age_seconds": 0, "data_stale": False,
        "received_at": f"{DAY}T{last_time}:11+08:00",
        "bar_timestamp_convention": "end", "records": _bars(last_time=last_time),
    }, None


def _create_run_and_task(env, *, slot="10:30", deadline_seconds=120):
    repo = env["repo"]
    now = env["clock"]["now"]
    run, created = repo.get_or_create_active_run(
        idempotency_key=f"intraday-monitor:{DAY}:{monitor.SELECTION_VERSION}",
        trade_date=DAY, pool=POOL, seed=20261026,
        selection_version=monitor.SELECTION_VERSION,
        selection_metadata={"requested_count": 1, "selection": "fixture"}, now=now,
    )
    assert created is True
    slot_end = dt.datetime.fromisoformat(f"{DAY}T{slot}:00+08:00")
    task = {
        "instrument_id": CODE, "frequency": "5m", "slot_end": slot_end,
        "due_at": slot_end + dt.timedelta(seconds=10),
        "deadline_at": slot_end + dt.timedelta(seconds=deadline_seconds),
    }
    repo.ensure_tasks(run["run_id"], [task])
    return run, repo.list_run_tasks(run["run_id"])[0]


def _poll(env, run, *, worker="integration-worker"):
    manifest_path = monitor._manifest_path(DAY)
    manifest = {"run_id": run["run_id"], "snapshot_count": 0, "scored_by_horizon": {}}
    monitor._poll_once(POOL, DAY, run["run_id"], worker, env["repo"], manifest, manifest_path)
    return manifest, manifest_path


def _business_counts(conn):
    samples = conn.execute("SELECT COUNT(*) FROM intraday_prediction_sample WHERE trade_date=? AND code=?", (DAY, CODE)).fetchone()[0]
    snapshots = conn.execute("SELECT COUNT(*) FROM intraday_forecast_snapshot WHERE trade_date=? AND code=?", (DAY, CODE)).fetchone()[0]
    return samples, snapshots


def test_main_recovers_frozen_run_pool_hash_and_polls_through_real_entry(monkeypatch, monitor_env):
    env = monitor_env
    env["clock"]["now"] = dt.datetime.fromisoformat(f"{DAY}T11:30:11+08:00")
    run, task = _create_run_and_task(env, slot="11:30")
    original_pool = list(run["pool"])
    original_hash = run["pool_sha256"]
    provider_calls = {"count": 0}

    def provider(*_args, **_kwargs):
        provider_calls["count"] += 1
        if provider_calls["count"] == 1:
            return None, "fixture provider disconnected"
        return _payload(last_time="11:30")

    def advance_clock(seconds):
        env["clock"]["now"] += dt.timedelta(seconds=seconds)

    monkeypatch.setattr(monitor, "_select_stocks", lambda *a, **k: (_ for _ in ()).throw(AssertionError("recovery must not resample")))
    monkeypatch.setattr(monitor, "_get_stock_kline_payload", provider)
    monkeypatch.setattr(monitor.time, "sleep", advance_clock)
    monkeypatch.setattr(monitor.sys, "argv", ["intraday_forecast_monitor.py", "--count", "1", "--close-time", "11:33"])

    result = monitor.main()

    assert result == 0
    recovered = env["repo"].get_run(run["run_id"])
    assert recovered["pool"] == original_pool
    assert recovered["pool_sha256"] == original_hash
    current_task = next(item for item in env["repo"].list_run_tasks(run["run_id"]) if item["task_id"] == task["task_id"])
    assert current_task["status"] == "completed"
    assert current_task["attempt_count"] == 2
    assert env["clock"]["now"] >= dt.datetime.fromisoformat(f"{DAY}T11:30:31+08:00")
    assert provider_calls["count"] == 3  # initial error, retry success, final offline review
    receipt = json.loads(current_task["result_ref"])
    assert receipt["snapshot"]["saved"] is True
    assert _business_counts(env["business_conn"]) == (1, 1)
    manifest_path = monitor._manifest_path(DAY)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["run_id"] == run["run_id"]
    assert manifest.get("pool", manifest["stocks"]) == original_pool
    assert manifest["pool_sha256"] == original_hash
    assert manifest["stocks"] == original_pool
    assert manifest["status"] == "finished"
    final_tasks = env["repo"].list_run_tasks(run["run_id"])
    task_counts = env["repo"].task_counts(run["run_id"])
    sqlite_task_total = env["business_conn"].execute(
        "SELECT COUNT(*) FROM intraday_capture_task WHERE run_id=?", (run["run_id"],)
    ).fetchone()[0]
    assert manifest["task_counts"] == task_counts
    assert sum(manifest["task_counts"].values()) == sqlite_task_total == len(final_tasks)
    assert manifest["task_counts"]["completed"] == 1
    assert manifest["task_counts"]["deadline_expired"] == sum(item["status"] == "deadline_expired" for item in final_tasks)
    assert manifest["task_counts"]["scheduled"] == sum(item["status"] == "scheduled" for item in final_tasks)
    assert all(item["status"] not in {"retry_wait", "permission_denied", "unsupported", "invalid_payload", "no_observation"} for item in final_tasks)
    db_snapshot_count = env["business_conn"].execute(
        "SELECT COUNT(*) FROM intraday_forecast_snapshot WHERE trade_date=? AND code=?", (DAY, CODE)
    ).fetchone()[0]
    assert manifest["snapshot_count"] == db_snapshot_count == 1
    assert manifest_path.parent == env["results"]
    assert manifest.get("review_file")
    report_path = Path(manifest["review_file"])
    assert report_path.exists()
    report = report_path.read_text(encoding="utf-8")
    assert f"| {CODE} |" in report
    assert "0.00%" not in report
    for horizon in ("5", "15", "30", "60"):
        stats = manifest["final_summary_by_horizon"][horizon]
        assert stats["scored"] == 0
        assert stats["direction_hit_rate_pct"] is None
        report_row = next(line for line in report.splitlines() if line.startswith(f"| +{horizon} 分钟 |"))
        assert "| 0 | 0 | — |" in report_row
    # Startup also creates earlier calendar slots. They expire as unobserved;
    # none receives a success receipt or a fabricated past forecast.
    past = [item for item in env["repo"].list_run_tasks(run["run_id"]) if item["slot_end"] < task["slot_end"]]
    assert past
    assert all(item["status"] == "deadline_expired" and item["result_ref"] is None for item in past)


def test_repeated_real_poll_does_not_duplicate_sample_snapshot_or_receipt(monkeypatch, monitor_env):
    env = monitor_env
    run, task = _create_run_and_task(env)
    service_calls = []

    def provider_get_payload(*args, **kwargs):
        service_calls.append((args, kwargs))
        return _payload()

    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)

    first_manifest, _ = _poll(env, run)
    first_task = env["repo"].list_run_tasks(run["run_id"])[0]
    first_receipt = first_task["result_ref"]
    counts_after_first = _business_counts(env["business_conn"])
    second_manifest, _ = _poll(env, run)

    second_task = env["repo"].list_run_tasks(run["run_id"])[0]
    assert task["task_id"] == first_task["task_id"] == second_task["task_id"]
    assert first_task["status"] == second_task["status"] == "completed"
    assert second_task["result_ref"] == first_receipt
    assert _business_counts(env["business_conn"]) == counts_after_first == (1, 1)
    assert second_manifest["captured_this_poll"] == 0
    assert service_calls and service_calls[0][1].get("force_refresh") is True


def test_expired_backlog_slot_is_not_claimed_or_written_as_a_past_forecast(monitor_env, monkeypatch):
    env = monitor_env
    run, task = _create_run_and_task(env, slot="10:00", deadline_seconds=120)
    monkeypatch.setattr(monitor, "_get_stock_kline_payload", lambda *a, **k: (_ for _ in ()).throw(AssertionError("expired backlog must not fetch")))

    manifest, _ = _poll(env, run)

    final_task = env["repo"].list_run_tasks(run["run_id"])[0]
    assert final_task["task_id"] == task["task_id"]
    assert final_task["status"] == "deadline_expired"
    assert final_task["result_ref"] is None
    assert "deadline elapsed" in final_task["last_error"]
    assert _business_counts(env["business_conn"]) == (0, 0)
    assert manifest["captured_this_poll"] == 0


def test_provider_failure_has_stable_reason_no_success_receipt_and_recovers(monkeypatch, monitor_env):
    env = monitor_env
    run, task = _create_run_and_task(env)
    service_calls = []

    def provider_get_payload(*args, **kwargs):
        service_calls.append((args, kwargs))
        if len(service_calls) == 1:
            return None, "fixture provider disconnected"
        payload, error = _payload()
        payload["received_at"] = env["clock"]["now"].isoformat(timespec="seconds")
        return payload, error

    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)
    first_manifest, _ = _poll(env, run)
    failed = env["repo"].list_run_tasks(run["run_id"])[0]
    assert failed["status"] == "retry_wait"
    assert failed["error_class"] == "source_error"
    assert failed["last_error"] == "fixture provider disconnected"
    assert failed["result_ref"] is None
    assert _business_counts(env["business_conn"]) == (0, 0)
    assert first_manifest["captured_this_poll"] == 0

    env["clock"]["now"] += dt.timedelta(seconds=21)
    second_manifest, _ = _poll(env, run)
    recovered = env["repo"].list_run_tasks(run["run_id"])[0]
    assert recovered["task_id"] == task["task_id"]
    assert recovered["status"] == "completed"
    assert recovered["error_class"] is None
    assert json.loads(recovered["result_ref"])["snapshot"]["saved"] is True
    assert _business_counts(env["business_conn"]) == (1, 1)
    assert second_manifest["captured_this_poll"] == 1
    assert len(service_calls) == 2
    assert all(kwargs.get("force_refresh") is True for _args, kwargs in service_calls)
    saved_sample = env["business_conn"].execute(
        "SELECT received_at FROM intraday_prediction_sample WHERE trade_date=? AND code=?", (DAY, CODE)
    ).fetchone()[0]
    assert saved_sample == env["clock"]["now"].isoformat(timespec="seconds")


def test_poll_rejects_provider_cache_hit_before_prediction_or_snapshot(monkeypatch, monitor_env):
    env = monitor_env
    run, _task = _create_run_and_task(env)
    original_received_at = f"{DAY}T10:30:06+08:00"
    payload = {
        "source": "sina", "cache_status": "hit", "cache_age_seconds": 5,
        "cache_source": "sina", "data_stale": False,
        "received_at": original_received_at,
        "bar_timestamp_convention": "end", "records": _bars(),
    }
    service_calls = []

    def provider_get_payload(*args, **kwargs):
        service_calls.append((args, kwargs))
        return payload, None

    prediction_calls = []
    real_predict = monitor.predict

    def tracked_predict(*args, **kwargs):
        prediction_calls.append(args[0] if args else None)
        return real_predict(*args, **kwargs)

    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)
    monkeypatch.setattr(monitor, "predict", tracked_predict)

    manifest, _ = _poll(env, run)

    task = env["repo"].list_run_tasks(run["run_id"])[0]
    assert service_calls and service_calls[0][1].get("force_refresh") is True
    assert prediction_calls == []
    assert task["status"] == "retry_wait"
    assert task["result_ref"] is None
    assert task["last_error"]
    assert task["next_due_at"] is not None
    assert manifest["captured_this_poll"] == 0
    assert _business_counts(env["business_conn"]) == (0, 0)
    assert payload["received_at"] == original_received_at


def test_poll_fails_closed_before_provider_or_cache_when_timeline_is_untrusted(monkeypatch, monitor_env):
    env = monitor_env
    run, _task = _create_run_and_task(env)
    from data_store import kline_cache_repo

    cache_bundle = {
        "schema_version": 1, "source": "fixture-cache", "interval": "5",
        "records": _bars(),
    }
    cache_reads = []
    provider_calls = []

    def cache_get(code, interval, source="sina"):
        cache_reads.append(source)
        return cache_bundle, fetched_at

    def fail_sina(*_args, **_kwargs):
        provider_calls.append("sina")
        return [], "fixture Sina unavailable"

    def fail_efinance(*_args, **_kwargs):
        provider_calls.append("efinance")
        return []

    original_get = monitor._get_stock_kline_payload
    observed_payloads = []

    def observed_get(*args, **kwargs):
        payload, error = original_get(*args, **kwargs)
        observed_payloads.append((payload, error))
        return payload, error

    monkeypatch.setattr(kline_cache_repo, "get", cache_get)
    monkeypatch.setattr(kline_cache_repo, "set_", lambda *_a, **_k: None)
    monkeypatch.setattr(kline_cache_repo, "prune_older_than", lambda *_a, **_k: 0)
    monkeypatch.setattr(monitor.KLINE_SERVICE, "fetch_sina_kline", fail_sina)
    monkeypatch.setattr(monitor.KLINE_SERVICE, "fetch_efinance_kline", fail_efinance)
    monkeypatch.setattr(monitor, "_get_stock_kline_payload", observed_get)
    prediction_calls = []
    real_predict = monitor.predict

    def tracked_predict(*args, **kwargs):
        prediction_calls.append(args[0] if args else None)
        return real_predict(*args, **kwargs)

    monkeypatch.setattr(monitor, "predict", tracked_predict)

    manifest, _ = _poll(env, run)

    task = env["repo"].list_run_tasks(run["run_id"])[0]
    assert task["status"] == "retry_wait"
    assert task["result_ref"] is None
    assert task["last_error"]
    assert task["next_due_at"] is not None
    # No trusted completed-bar timeline is injected in this fixture. The
    # current_review contract must stop before touching provider or cache;
    # stale local bars are not a substitute for current analysis inputs.
    assert provider_calls == []
    assert cache_reads == []
    assert observed_payloads and observed_payloads[0][1] is None
    blocked_payload = observed_payloads[0][0]
    assert blocked_payload["available"] is False
    assert blocked_payload["source"] == "none"
    assert blocked_payload["gap_status"] == "unknown_expected_timeline"
    assert blocked_payload["range_coverage"]["timeline_trusted"] is False
    assert blocked_payload["records"] == []
    assert prediction_calls == []
    assert manifest["captured_this_poll"] == 0
    assert _business_counts(env["business_conn"]) == (0, 0)


def test_poll_rejects_unknown_source_and_invalid_receipt_clocks_before_prediction(monkeypatch, monitor_env):
    env = monitor_env
    stocks = [
        {"code": "600001", "name": "来源未知", "industry": "fixture", "source": "fixture"},
        {"code": "600002", "name": "接收时间在未来", "industry": "fixture", "source": "fixture"},
        {"code": "600003", "name": "接收时间无时区", "industry": "fixture", "source": "fixture"},
        {"code": "600004", "name": "目标槽尚未到达", "industry": "fixture", "source": "fixture"},
    ]
    repo = env["repo"]
    now = env["clock"]["now"]
    run, created = repo.get_or_create_active_run(
        idempotency_key=f"intraday-monitor:{DAY}:{monitor.SELECTION_VERSION}:provenance-fixtures",
        trade_date=DAY, pool=stocks, seed=20261026,
        selection_version=monitor.SELECTION_VERSION,
        selection_metadata={"requested_count": len(stocks), "selection": "fixture"}, now=now,
    )
    assert created is True
    slot_end = dt.datetime.fromisoformat(f"{DAY}T10:30:00+08:00")
    repo.ensure_tasks(run["run_id"], [{
        "instrument_id": item["code"], "frequency": "5m", "slot_end": slot_end,
        "due_at": slot_end + dt.timedelta(seconds=10),
        "deadline_at": slot_end + dt.timedelta(seconds=120),
    } for item in stocks])
    received_values = {
        "600001": f"{DAY}T10:30:05+08:00",
        "600002": f"{DAY}T10:31:00+08:00",
        "600003": f"{DAY}T10:30:10",
        "600004": f"{DAY}T10:30:05+08:00",
    }
    payloads = {}
    for item in stocks:
        code = item["code"]
        payloads[code] = {
            "source": "mystery-provider" if code == "600001" else "sina",
            "cache_status": "seeded", "cache_age_seconds": 0, "data_stale": False,
            "received_at": received_values[code], "bar_timestamp_convention": "end",
            "records": _bars(last_time="10:25") if code == "600004" else _bars(),
        }
    service_calls = []

    def provider_get_payload(code, **kwargs):
        service_calls.append((code, kwargs))
        return payloads[code], None

    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)
    prediction_calls = []
    real_predict = monitor.predict

    def tracked_predict(*args, **kwargs):
        prediction_calls.append(args[0] if args else None)
        return real_predict(*args, **kwargs)

    monkeypatch.setattr(monitor, "predict", tracked_predict)
    manifest = {"run_id": run["run_id"], "snapshot_count": 0, "scored_by_horizon": {}}
    manifest_path = monitor._manifest_path(DAY)

    monitor._poll_once(stocks, DAY, run["run_id"], "provenance-worker", repo, manifest, manifest_path)

    tasks = repo.list_run_tasks(run["run_id"])
    assert {code for code, _kwargs in service_calls} == {item["code"] for item in stocks}
    assert all(kwargs.get("force_refresh") is True for _code, kwargs in service_calls)
    assert all(task["status"] == "retry_wait" for task in tasks)
    assert all(task["result_ref"] is None and task["last_error"] and task["next_due_at"] for task in tasks)
    stale_slot_task = next(task for task in tasks if task["instrument_id"] == "600004")
    assert "尚未观察到该时槽" in stale_slot_task["last_error"]
    assert prediction_calls == []
    assert manifest["captured_this_poll"] == 0
    total_samples = env["business_conn"].execute(
        "SELECT COUNT(*) FROM intraday_prediction_sample WHERE trade_date=?", (DAY,)
    ).fetchone()[0]
    total_snapshots = env["business_conn"].execute(
        "SELECT COUNT(*) FROM intraday_forecast_snapshot WHERE trade_date=?", (DAY,)
    ).fetchone()[0]
    assert (total_samples, total_snapshots) == (0, 0)
    assert {payload["received_at"] for payload in payloads.values()} == set(received_values.values())
