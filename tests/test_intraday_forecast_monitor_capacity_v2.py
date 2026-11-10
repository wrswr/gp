"""Offline versioned capacity and deterministic deadline-race contract for the main-board capture monitor.

This versioned acceptance file intentionally exercises the existing monitor
entry points with provider fixtures. It contains no live market I/O.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import shutil
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from data_store import calendar_repo, connection
from data_store.capture_task_repo import CaptureTaskRepository
from scripts import intraday_forecast_monitor as monitor
from webui.services import intraday_prediction_service as prediction
from webui.services import user_context


DAY = "2026-10-26"
TZ = ZoneInfo("Asia/Shanghai")
SLOT = "10:30"
SLOT_END = f"{DAY}T{SLOT}:00+08:00"


@pytest.fixture
def capacity_env(monkeypatch):
    base = monitor.ROOT / "lab_tmp" / f"monitor-capacity-v1-{uuid.uuid4().hex}"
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

    model_artifact = {"artifact_id": monitor.MODEL_VERSION, "fixture": "capacity-v2"}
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

    monkeypatch.setattr(monitor, "predict", fixed_prediction)
    monkeypatch.setattr(prediction, "predict", fixed_prediction)
    monkeypatch.setattr(prediction, "_feature_vector", lambda *a, **k: {"fixture_feature": 1.0})
    monkeypatch.setattr(prediction, "load_model_snapshot", lambda: model_snapshot)
    monkeypatch.setattr(monitor, "_write_report", lambda *_a, **_k: base / "offline-report.md")
    repo = CaptureTaskRepository(connection.db_path())
    try:
        yield {"base": base, "business_conn": business_conn, "clock": clock, "repo": repo, "results": results_dir}
    finally:
        connection.reset_for_testing()
        shutil.rmtree(base, ignore_errors=True)


def _stock(code: str, name: str | None = None) -> dict[str, str]:
    return {"code": str(code).zfill(6), "name": name or f"样本{code}", "industry": "fixture", "source": "fixture"}


def _market_rows(count: int = 205, start: int = 600000) -> list[dict[str, object]]:
    return [{**_stock(str(start + index)), "price": 10.0} for index in range(count)]


def _bars(last_time: str = "10:30") -> list[dict[str, object]]:
    hour, minute = (int(part) for part in last_time.split(":"))
    cursor = dt.datetime.fromisoformat(f"{DAY}T09:30:00")
    stop = dt.datetime.combine(dt.date.fromisoformat(DAY), dt.time(hour, minute))
    result = []
    while cursor <= stop:
        close = 10 + len(result) * 0.01
        result.append({
            "date": cursor.strftime("%Y-%m-%d %H:%M:%S"), "open": close - 0.01,
            "high": close + 0.03, "low": close - 0.03, "close": close,
            "volume": 1000 + len(result),
        })
        cursor += dt.timedelta(minutes=5)
    return result


def _payload(env, *, last_time: str = "10:30", received_at: str | None = None):
    return {
        "source": "sina", "cache_source": "sina", "cache_status": "seeded",
        "cache_age_seconds": 0, "data_stale": False,
        "received_at": received_at or env["clock"]["now"].isoformat(timespec="seconds"),
        "bar_timestamp_convention": "end", "records": _bars(last_time),
    }, None


def _create_run(env, stocks: list[dict[str, str]], *, suffix: str = "", metadata: dict | None = None):
    now = env["clock"]["now"]
    key = f"intraday-monitor:{DAY}:{monitor.SELECTION_VERSION}{suffix}"
    run, created = env["repo"].get_or_create_active_run(
        idempotency_key=key, trade_date=DAY, pool=stocks, seed=20261024,
        selection_version=monitor.SELECTION_VERSION,
        selection_metadata=metadata or {"requested_count": len(stocks), "selection_purpose": "capacity_research"},
        now=now,
    )
    assert created is True
    env["repo"].ensure_tasks(run["run_id"], [{
        "instrument_id": item["code"], "frequency": "5m",
        "slot_end": dt.datetime.fromisoformat(SLOT_END),
        "due_at": dt.datetime.fromisoformat(SLOT_END) + dt.timedelta(seconds=10),
        "deadline_at": dt.datetime.fromisoformat(SLOT_END) + dt.timedelta(seconds=120),
    } for item in stocks])
    return run


def _run_main(monkeypatch, argv: list[str]) -> int:
    monkeypatch.setattr(monitor.sys, "argv", ["intraday_forecast_monitor.py", *argv])
    return monitor.main()


def _capture_receipt(prepared, _conn, anchor_at):
    return {
        "code": prepared.get("code"), "anchor_bar_at": anchor_at,
        "snapshot": {"saved": True, "id": f"offline-{prepared.get('code')}", "created_at": "offline", "duplicate": False},
    }


def test_main_freezes_200_identities_before_kline_precheck_and_accounts_full_pool(monkeypatch, capacity_env):
    env = capacity_env
    rows = _market_rows(205)
    seed = 20261024
    shuffled = list(rows)
    random.Random(seed).shuffle(shuffled)
    expected_identity_codes = {str(row["code"]) for row in shuffled[:200]}
    events: list[tuple] = []
    event_lock = threading.Lock()
    source_codes: list[str] = []
    failure_kind: dict[str, str] = {}
    freeze_observations = []

    def market_rows(*_args, **_kwargs):
        with event_lock:
            events.append(("market",))
        return rows

    def provider_get_payload(code, **_kwargs):
        code = str(code).zfill(6)
        with event_lock:
            events.append(("kline", code))
            if code not in source_codes:
                source_codes.append(code)
                if len(source_codes) == 1:
                    failure_kind[code] = "source"
                elif len(source_codes) == 2:
                    failure_kind[code] = "suspended"
            kind = failure_kind.get(code)
        if kind == "source":
            return None, "fixture source unreachable"
        if kind == "suspended":
            return None, "停牌：当日无分钟成交"
        return _payload(env)

    original_create = CaptureTaskRepository.get_or_create_active_run

    def observed_create(self, **kwargs):
        result, created = original_create(self, **kwargs)
        if created:
            with event_lock:
                freeze_observations.append({
                    "event_index": len(events), "pool_codes": {item["code"] for item in kwargs["pool"]},
                    "metadata": dict(kwargs.get("selection_metadata") or {}),
                    "version": kwargs.get("selection_version"),
                })
                events.append(("freeze", len(kwargs["pool"])))
        return result, created

    original_poll = monitor._poll_once

    def observed_poll(*args, **kwargs):
        with event_lock:
            events.append(("poll",))
        return original_poll(*args, **kwargs)

    monkeypatch.setattr(monitor.MARKET_SERVICE, "fetch_market_cloud_stocks", market_rows)
    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)
    monkeypatch.setattr(CaptureTaskRepository, "get_or_create_active_run", observed_create)
    monkeypatch.setattr(monitor, "_poll_once", observed_poll)
    monkeypatch.setattr(monitor, "_persist_capture_receipt", _capture_receipt)

    result = _run_main(monkeypatch, ["--count", "200", "--seed", str(seed), "--close-time", "10:30"])

    run = env["repo"].get_run_by_key(f"intraday-monitor:{DAY}:{monitor.SELECTION_VERSION}")
    assert result == 0
    assert run is not None
    assert len(run["pool"]) == 200
    pool_codes = {item["code"] for item in run["pool"]}
    assert pool_codes == expected_identity_codes
    assert set(failure_kind).issubset(pool_codes)
    assert freeze_observations and freeze_observations[0]["pool_codes"] == pool_codes
    assert freeze_observations[0]["metadata"]["selection_purpose"] == "capacity_research"
    assert freeze_observations[0]["version"] != "random-sh-mainboard-v1"
    freeze_index = events.index(next(event for event in events if event[0] == "freeze"))
    first_kline_index = next(index for index, event in enumerate(events) if event[0] == "kline")
    poll_index = next(index for index, event in enumerate(events) if event[0] == "poll")
    preflight_codes = {event[1] for event in events[first_kline_index:poll_index] if event[0] == "kline"}
    assert freeze_index < first_kline_index < poll_index
    assert preflight_codes == pool_codes

    tasks = env["repo"].list_run_tasks(run["run_id"])
    current_slot_tasks = [
        task for task in tasks
        if dt.datetime.fromisoformat(task["slot_end"]).astimezone(TZ).isoformat(timespec="seconds") == SLOT_END
    ]
    assert len(current_slot_tasks) == 200
    source_code = next(code for code, kind in failure_kind.items() if kind == "source")
    suspended_code = next(code for code, kind in failure_kind.items() if kind == "suspended")
    source_task = next(task for task in current_slot_tasks if task["instrument_id"] == source_code)
    suspended_task = next(task for task in current_slot_tasks if task["instrument_id"] == suspended_code)
    assert source_code in pool_codes and suspended_code in pool_codes
    assert source_task["error_class"] == "source_error"
    assert "source unreachable" in source_task["last_error"]
    assert suspended_task["error_class"] != source_task["error_class"]
    assert "停牌" in suspended_task["last_error"]

    manifest_path = monitor._manifest_path(DAY)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    metrics = manifest["capacity_metrics"]
    assert metrics["pool_size"] == 200
    assert metrics["calendar_slot_count"] == 48
    assert metrics["task_denominator"] == 9600
    assert len(metrics["by_slot"]) == 48
    assert all(row["expected_pool_size"] == 200 for row in metrics["by_slot"].values())
    slot = metrics["by_slot"][SLOT_END]
    assert slot["expected_pool_size"] == 200
    assert slot["missing_count"] == 2
    assert sum(slot["status_counts"].values()) == 200
    assert slot["error_class_counts"]["source_error"] == 1
    assert slot["error_class_counts"][suspended_task["error_class"]] == 1
    latency = metrics["latency"]["received_at_minus_slot_end_seconds"]
    assert latency["n"] == 198
    assert latency["missing_n"] == 2
    assert latency["p50"] == pytest.approx(11.0)
    assert latency["p95"] == pytest.approx(11.0)
    assert latency["p99"] == pytest.approx(11.0)


def test_main_refuses_universe_smaller_than_200_without_creating_short_run(monkeypatch, capacity_env, caplog):
    env = capacity_env
    provider_calls = []
    monkeypatch.setattr(monitor.MARKET_SERVICE, "fetch_market_cloud_stocks", lambda **_k: _market_rows(199))

    def provider_get_payload(code, **kwargs):
        provider_calls.append(code)
        return _payload(env)

    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)

    result = _run_main(monkeypatch, ["--count", "200", "--seed", "7", "--close-time", "10:30"])

    assert result != 0
    assert env["repo"].get_run_by_key(f"intraday-monitor:{DAY}:{monitor.SELECTION_VERSION}") is None
    assert not provider_calls
    assert "200" in caplog.text


def test_main_rejects_count_above_capacity_without_market_or_provider_calls(monkeypatch, capacity_env, caplog):
    env = capacity_env
    market_calls = []
    provider_calls = []

    def fetch_market(**_kwargs):
        market_calls.append(True)
        return _market_rows(205)

    def provider_get_payload(code, **kwargs):
        provider_calls.append(code)
        return _payload(env)

    monkeypatch.setattr(monitor.MARKET_SERVICE, "fetch_market_cloud_stocks", fetch_market)
    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)

    result = _run_main(monkeypatch, ["--count", "201", "--seed", "7", "--close-time", "10:30"])

    assert result != 0
    assert not market_calls
    assert not provider_calls
    assert env["repo"].get_run_by_key(f"intraday-monitor:{DAY}:{monitor.SELECTION_VERSION}") is None
    assert "200" in caplog.text


def test_active_run_keeps_original_pool_when_count_changes(monkeypatch, capacity_env):
    env = capacity_env
    original_pool = [_stock("600010"), _stock("600011"), _stock("600012")]
    original = _create_run(env, original_pool, metadata={"requested_count": 3, "selection_purpose": "capacity_research"})
    calls = []

    monkeypatch.setattr(monitor.MARKET_SERVICE, "fetch_market_cloud_stocks", lambda **_k: (_ for _ in ()).throw(AssertionError("resume must not resample")))

    def provider_get_payload(code, **kwargs):
        calls.append((code, kwargs))
        return _payload(env)

    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)

    result = _run_main(monkeypatch, ["--count", "200", "--close-time", "10:30"])

    resumed = env["repo"].get_run(original["run_id"])
    assert result == 0
    assert resumed["pool"] == original_pool
    assert resumed["pool_sha256"] == original["pool_sha256"]
    assert len(resumed["pool"]) == 3
    assert calls


def test_explicit_new_run_creates_independent_pool(monkeypatch, capacity_env):
    env = capacity_env
    original_pool = [_stock("600010"), _stock("600011")]
    original = _create_run(env, original_pool, metadata={"requested_count": 2, "selection_purpose": "capacity_research"})
    new_market = _market_rows(5, start=601000)
    monkeypatch.setattr(monitor.MARKET_SERVICE, "fetch_market_cloud_stocks", lambda **_k: new_market)
    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", lambda code, **kwargs: _payload(env))

    result = _run_main(monkeypatch, ["--new-run", "--count", "3", "--seed", "51", "--close-time", "10:30"])

    with env["repo"]._connect() as conn:
        rows = conn.execute("SELECT * FROM intraday_capture_run WHERE trade_date=? ORDER BY created_at", (DAY,)).fetchall()
        runs = [env["repo"]._run_dict(row) for row in rows]
    new_runs = [item for item in runs if item["run_id"] != original["run_id"]]
    assert result == 0
    assert len(runs) == 2 and len(new_runs) == 1
    assert new_runs[0]["idempotency_key"].startswith(f"intraday-monitor:{DAY}:{monitor.SELECTION_VERSION}:new:")
    assert new_runs[0]["pool_sha256"] != original["pool_sha256"]
    assert {item["code"] for item in new_runs[0]["pool"]}.issubset({item["code"] for item in new_market})


def test_200_stock_task_grid_has_9600_rows_and_200_per_exchange_slot():
    stocks = [_stock(str(600000 + index)) for index in range(200)]

    rows = monitor._task_rows(stocks, DAY)

    slots = {}
    for row in rows:
        slots.setdefault(row["slot_end"], 0)
        slots[row["slot_end"]] += 1
    assert len(slots) == 48
    assert len(rows) == 9600
    assert set(slots.values()) == {200}


def test_poll_processes_fast_completions_without_waiting_for_slow_tail_and_caps_workers(monkeypatch, capacity_env):
    env = capacity_env
    stocks = [_stock(str(600000 + index)) for index in range(7)]
    run = _create_run(env, stocks, suffix=":completion-order")
    slow_code = stocks[0]["code"]
    slow_started = threading.Event()
    release_slow = threading.Event()
    quick_persisted = threading.Event()
    lock = threading.Lock()
    active = 0
    max_active = 0
    persisted_codes = []
    poll_errors = []

    def provider_get_payload(code, **kwargs):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        try:
            if code == slow_code:
                slow_started.set()
                assert release_slow.wait(4), "test cleanup released the slow fixture" 
            else:
                time.sleep(0.01)
            return _payload(env)
        finally:
            with lock:
                active -= 1

    def record_receipt(prepared, _conn, _anchor):
        code = prepared["code"]
        with lock:
            persisted_codes.append(code)
            if code != slow_code:
                quick_persisted.set()
        return {"code": code, "snapshot": {"saved": True, "id": code, "created_at": "offline", "duplicate": False}}

    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)
    monkeypatch.setattr(monitor, "_persist_capture_receipt", record_receipt)
    manifest = {"run_id": run["run_id"], "snapshot_count": 0, "scored_by_horizon": {}}
    thread = threading.Thread(target=lambda: _capture_poll_result(env, stocks, run, manifest, poll_errors), daemon=True)
    thread.start()
    assert slow_started.wait(2)
    quick_before_slow_release = quick_persisted.wait(0.3)
    release_slow.set()
    thread.join(8)

    assert not thread.is_alive()
    assert not poll_errors
    assert quick_before_slow_release is True
    assert len(persisted_codes) == 7
    assert max_active <= 6
    assert active == 0


def _capture_poll_result(env, stocks, run, manifest, errors):
    try:
        monitor._poll_once(stocks, DAY, run["run_id"], "capacity-worker", env["repo"], manifest, monitor._manifest_path(DAY))
    except Exception as exc:  # surfaced in the parent test thread
        errors.append(exc)


def test_poll_cancels_not_started_work_after_deadline_and_never_claims_active_http_was_killed(monkeypatch, capacity_env):
    env = capacity_env
    stocks = [_stock(str(600000 + index)) for index in range(8)]
    run = _create_run(env, stocks, suffix=":deadline-cancel")
    started = set()
    started_lock = threading.Lock()
    all_workers_started = threading.Event()
    release_active = threading.Event()
    active_count = 0
    cancel_success: list[tuple[str, bool]] = []
    cancel_event = threading.Event()
    cancel_attempts_complete = threading.Event()
    executor_closed = threading.Event()
    poll_errors = []
    real_executor = monitor.concurrent.futures.ThreadPoolExecutor

    class RecordingExecutor:
        def __init__(self, max_workers):
            self.executor = real_executor(max_workers=max_workers)
            self.max_workers = max_workers

        def submit(self, fn, *args, **kwargs):
            code = str(args[0])
            future = self.executor.submit(fn, *args, **kwargs)
            real_cancel = future.cancel

            def record_cancel():
                cancelled = real_cancel()
                cancel_success.append((code, cancelled))
                if cancelled:
                    cancel_event.set()
                if len(cancel_success) == len(stocks):
                    cancel_attempts_complete.set()
                return cancelled

            future.cancel = record_cancel
            return future

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            try:
                return self.executor.__exit__(exc_type, exc, tb)
            finally:
                executor_closed.set()

    def provider_get_payload(code, **kwargs):
        nonlocal active_count
        with started_lock:
            started.add(str(code))
            active_count += 1
            if len(started) >= 6:
                all_workers_started.set()
        assert release_active.wait(4), "active synchronous provider fixtures were released for cleanup"
        try:
            late = env["clock"]["now"].isoformat(timespec="seconds")
            return _payload(env, received_at=late)
        finally:
            with started_lock:
                active_count -= 1

    monkeypatch.setattr(monitor.concurrent.futures, "ThreadPoolExecutor", RecordingExecutor)
    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)
    monkeypatch.setattr(monitor, "_persist_capture_receipt", _capture_receipt)
    manifest = {"run_id": run["run_id"], "snapshot_count": 0, "scored_by_horizon": {}}
    thread = threading.Thread(target=lambda: _capture_poll_result(env, stocks, run, manifest, poll_errors), daemon=True)
    thread.start()
    assert all_workers_started.wait(2)
    deadline = dt.datetime.fromisoformat(SLOT_END) + dt.timedelta(seconds=120)
    env["clock"]["now"] = deadline + dt.timedelta(seconds=1)
    cancellations_observed_before_release = cancel_event.wait(0.5)
    all_cancel_attempts_finished_before_release = cancel_attempts_complete.wait(1.0)
    started_before_release = set(started)
    active_before_release = active_count
    release_active.set()
    thread.join(8)

    assert not thread.is_alive()
    assert not poll_errors
    assert cancellations_observed_before_release is True
    assert all_cancel_attempts_finished_before_release is True
    assert len(cancel_success) == len(stocks)
    assert active_before_release == 6
    assert len(started_before_release) == 6
    assert {code for code, cancelled in cancel_success if cancelled} == {item["code"] for item in stocks} - started_before_release
    assert executor_closed.is_set()
    assert active_count == 0
    tasks = env["repo"].list_run_tasks(run["run_id"])
    assert all(task["status"] != "completed" and task["result_ref"] is None for task in tasks)
    assert all(task["last_error"] for task in tasks)
    accounting = manifest["poll_accounting"]
    assert accounting["cancelled_before_start"] == 2
    assert accounting["in_flight_at_deadline"] == 6
    assert accounting["active_sync_requests_interrupted"] == 0



def test_poll_worker_started_after_deadline_skips_provider_io_and_keeps_denominator(monkeypatch, capacity_env):
    env = capacity_env
    stocks = [_stock("600020")]
    run = _create_run(env, stocks, suffix=":worker-deadline-guard")
    worker_entered = threading.Event()
    release_worker = threading.Event()
    provider_calls = []
    cancel_results = []
    poll_errors = []
    real_executor = monitor.concurrent.futures.ThreadPoolExecutor

    class GatedExecutor:
        def __init__(self, max_workers):
            self.executor = real_executor(max_workers=max_workers)

        def submit(self, fn, *args, **kwargs):
            def gated_call(*call_args, **call_kwargs):
                worker_entered.set()
                assert release_worker.wait(4), "test cleanup released the worker before invoking _fetch"
                return fn(*call_args, **call_kwargs)
            future = self.executor.submit(gated_call, *args, **kwargs)
            real_cancel = future.cancel

            def record_cancel():
                value = real_cancel()
                cancel_results.append(value)
                return value

            future.cancel = record_cancel
            return future

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return self.executor.__exit__(exc_type, exc, tb)

    def provider_get_payload(code, **kwargs):
        provider_calls.append(code)
        return _payload(env)

    monkeypatch.setattr(monitor.concurrent.futures, "ThreadPoolExecutor", GatedExecutor)
    monkeypatch.setattr(monitor.KLINE_SERVICE, "get_payload", provider_get_payload)
    monkeypatch.setattr(monitor, "_persist_capture_receipt", _capture_receipt)
    manifest = {"run_id": run["run_id"], "snapshot_count": 0, "scored_by_horizon": {}}
    thread = threading.Thread(target=lambda: _capture_poll_result(env, stocks, run, manifest, poll_errors), daemon=True)
    thread.start()
    assert worker_entered.wait(2)
    deadline = dt.datetime.fromisoformat(SLOT_END) + dt.timedelta(seconds=120)
    env["clock"]["now"] = deadline + dt.timedelta(seconds=1)
    try:
        deadline_seen = threading.Event()
        for _ in range(100):
            if cancel_results:
                deadline_seen.set()
                break
            time.sleep(0.01)
        assert deadline_seen.wait(0.1)
    finally:
        release_worker.set()
    thread.join(8)

    assert not thread.is_alive()
    assert not poll_errors
    assert cancel_results == [False]
    assert provider_calls == []
    task = env["repo"].list_run_tasks(run["run_id"])[0]
    assert task["status"] == "deadline_expired"
    assert task["result_ref"] is None
    assert task["error_class"] == "deadline_expired"
    assert manifest["capacity_metrics"]["pool_size"] == 1
    assert manifest["capacity_metrics"]["task_denominator"] == 48
    assert manifest["poll_accounting"]["cancelled_before_start"] == 0
    assert manifest["poll_accounting"]["in_flight_at_deadline"] == 1
    assert manifest["poll_accounting"]["active_sync_requests_interrupted"] == 0
