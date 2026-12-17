"""Isolated fixtures only; no provider requests or production databases."""
import datetime as dt
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pandas as pd
import pytest

from data_store import schema, daily_basic_repo, financial_statements_repo
from data_store.financial_report_pit_repo import (
    append_financial_observation, read_financial_observations,
)
from data_store.sqlite_atomic import atomic_savepoint
from data_store.capture_task_repo import CaptureTaskRepository


def db():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    schema.migrate(conn)
    return conn


def obs(conn, **changes):
    args = dict(code="600460", statement_type="key_indicators", report_date="2026-09-30",
                source="eastmoney_f10_zyzb", contract_version="fixture-v1",
                source_url="https://data.eastmoney.com/fixture",
                published_at="2026-10-25T10:00:00+08:00",
                received_at="2026-10-25T10:05:00+08:00", payload={"roe": 8.0})
    args.update(changes)
    return append_financial_observation(conn, **args)


def test_financial_versions_are_bounded_by_publication_and_receipt():
    conn = db()
    obs(conn)
    obs(conn, received_at="2026-10-25T11:00:00+08:00", payload={"roe": 9.0})
    rows = read_financial_observations(conn, "600460", "key_indicators", "2026-10-25T10:30:00+08:00")
    assert [r["payload"]["roe"] for r in rows] == [8.0]
    assert read_financial_observations(conn, "600460", "key_indicators", "2026-10-25T09:59:00+08:00") == []
    assert read_financial_observations(conn, "600460", "key_indicators", "2026-10-25") == []
    with pytest.raises(ValueError):
        obs(conn, published_at="2026-10-25", received_at="2026-10-25T10:05:00+08:00")
    with pytest.raises(ValueError):
        obs(conn, published_at="2026-10-25T11:00:00+08:00")
    obs(conn, payload={"roe": 7.0})
    assert read_financial_observations(conn, "600460", "key_indicators", "2026-10-25T10:30:00+08:00") == []


def test_legacy_financial_rows_never_infer_receipt(monkeypatch):
    conn = db()
    monkeypatch.setattr(financial_statements_repo, "get_conn", lambda: conn)
    financial_statements_repo.save_statements("600460", "income", [
        {"report_date": "2026-09-30", "items": {"profit": 10}}
    ], source="fixture")
    assert read_financial_observations(conn, "600460", "income", "2026-12-01T12:00:00+08:00") == []
    with pytest.raises(ValueError):
        financial_statements_repo.save_statements("600460", "income", [{
            "report_date": "2026-09-30", "items": {"profit": 20},
            "pit_evidence": {"contract_version": "v1", "source_url": "https://example.com",
                             "published_at": "2026-10-25", "received_at": "2026-10-25T10:05:00+08:00"}
        }], source="fixture")
    assert conn.execute("SELECT items_json FROM financial_statement").fetchone()[0] == '{"profit":10}'


def test_frozen_collector_does_not_use_live_or_unbounded_cache(monkeypatch):
    from analysis import fundamental_data_collector as mod
    collector = mod.FundamentalDataCollector("600460", minimal_api_mode=True,
        valuation_received_at_cutoff="2026-10-25T10:30:00+08:00", valuation_trade_date="2026-10-25")
    monkeypatch.setattr(collector, "_request_get", lambda *a, **k: pytest.fail("network"))
    monkeypatch.setattr(collector, "_augment_with_tushare", lambda *a: pytest.fail("live augmentation"))
    monkeypatch.setattr(collector, "get_shareholder_info", lambda: pytest.fail("live shareholder"))
    monkeypatch.setattr(collector, "get_financial_indicators", lambda: None)
    monkeypatch.setattr(collector, "get_financial_reports", lambda: None)
    monkeypatch.setitem(mod._COMPREHENSIVE_DATA_CACHE, "600460:1", {
        "timestamp": mod.time.time(), "data": {"leaked": True}})
    assert "leaked" not in collector.get_comprehensive_data()


def test_daily_basic_failed_insert_restores_deleted_snapshot(monkeypatch):
    conn = db()
    monkeypatch.setattr(daily_basic_repo, "get_conn", lambda: conn)
    monkeypatch.setattr(daily_basic_repo, "_fresh_snapshot_dates", lambda dates, **kw: set(dates))
    daily_basic_repo.upsert_df(pd.DataFrame([{"ts_code": "600460.SH", "trade_date": "20261214", "close": 10}]))
    conn.execute("CREATE TRIGGER fail_insert BEFORE INSERT ON daily_basic BEGIN SELECT RAISE(ABORT,'fixture failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        daily_basic_repo.upsert_df(pd.DataFrame([{"ts_code": "600460.SH", "trade_date": "20261215", "close": 20}]))
    assert conn.execute("SELECT trade_date,close FROM daily_basic").fetchone() == ("20261214", 10)
    assert not conn.in_transaction


def test_migration_rolls_back_ddl_and_version_and_preserves_outer_transaction(monkeypatch):
    conn = sqlite3.connect(":memory:", isolation_level=None)
    monkeypatch.setattr(schema, "_MIGRATIONS", [(1, "CREATE TABLE first(x);"),
        (2, "CREATE TABLE interrupted(x); INSERT INTO missing VALUES(1);")])
    with pytest.raises(sqlite3.OperationalError):
        schema.migrate(conn)
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 1
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='interrupted'").fetchone()
    monkeypatch.setattr(schema, "_MIGRATIONS", [(1, ""), (2, "CREATE TABLE interrupted(x);")])
    conn.execute("BEGIN")
    assert schema.migrate(conn) == 2
    assert conn.in_transaction
    conn.rollback()
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 1
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='interrupted'").fetchone()
    assert schema.migrate(conn) == 2


def test_two_workers_cannot_claim_same_task(tmp_path):
    repo = CaptureTaskRepository(tmp_path / "capture.sqlite")
    now = dt.datetime.fromisoformat("2026-10-24T01:36:00+00:00")
    run, _ = repo.get_or_create_active_run(idempotency_key="fixture", trade_date="2026-10-24",
        pool=[{"code": "600460"}], seed=1, selection_version="fixture", now=now)
    repo.ensure_tasks(run["run_id"], [{"instrument_id": "600460", "frequency": "5m",
        "slot_end": "2026-10-24T09:35:00+08:00", "due_at": "2026-10-24T09:35:10+08:00",
        "deadline_at": "2026-10-24T10:00:00+08:00"}])
    barrier = Barrier(2)
    def claim(worker):
        barrier.wait()
        return repo.claim_due_tasks(run["run_id"], worker, now=now, lease_seconds=30)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(claim, ["a", "b"]))
    assert sum(map(len, claims)) == 1


def test_eod_lock_is_exclusive_across_processes(tmp_path):
    import subprocess
    import sys
    from data_store.eod_run_lock import eod_run_lock
    path = tmp_path / "worker.run.lock"
    child = (
        "from data_store.eod_run_lock import eod_run_lock; "
        "import sys; "
        "lock=eod_run_lock(sys.argv[1]); "
        "print(int(lock.__enter__())); lock.__exit__(None,None,None)"
    )
    with eod_run_lock(path) as acquired:
        assert acquired
        result = subprocess.run([sys.executable, "-B", "-c", child, str(path)],
                                capture_output=True, text=True, timeout=15, check=True)
        assert result.stdout.strip() == "0"
    with eod_run_lock(path) as acquired:
        assert acquired


def test_eod_claim_recovery_and_success_do_not_consume_extra_attempts():
    from scripts.eod_collector_scheduler import _worker_retry_plan
    now = dt.datetime.fromisoformat("2026-12-15T09:00:00+00:00")
    status = dict(last_attempt_trade_date="20261215", attempt_day="20261215", attempt_count=1,
                  state="running", next_run_at="2026-12-15T09:10:00+00:00")
    assert not _worker_retry_plan(status, "20261215", now, 2)["should_attempt"]
    assert _worker_retry_plan(status, "20261215", now + dt.timedelta(minutes=11), 2)["should_attempt"]
    status.update(state="ready", last_result="ready", next_run_at=None,
                  last_result_detail={"retry_assessment": {"retryable": False}})
    assert not _worker_retry_plan(status, "20261215", now, 1)["exhausted"]
    status.update(state="waiting_for_candidate_list", attempt_count=0,
                  next_run_at="2026-12-15T09:10:00+00:00")
    assert not _worker_retry_plan(status, "20261215", now, 2)["should_attempt"]
    assert _worker_retry_plan(status, "20261215", now + dt.timedelta(minutes=11), 2)["should_attempt"]


def test_persisted_worker_retry_decisions(tmp_path, monkeypatch):
    from data_store.eod_control_state import write_worker_status, read_worker_status
    from scripts.eod_collector_scheduler import _worker_retry_plan
    monkeypatch.setenv("EOD_WORKER_STATUS_PATH", str(tmp_path / "status.json"))
    now = dt.datetime.fromisoformat("2026-12-15T09:00:00+00:00")
    day = "20261215"
    common = dict(last_attempt_trade_date=day, attempt_day=day, attempt_count=1)
    write_worker_status(**common, state="retry_wait", last_result="ready",
        next_run_at="2026-12-15T09:10:00+00:00",
        last_result_detail={"retry_assessment": {"retryable": True, "reasons": ["qfq_gap"]},
                            "calendar_coverage": {"status": "ready"}})
    assert not _worker_retry_plan(read_worker_status(), day, now, 2)["should_attempt"]
    later = now + dt.timedelta(minutes=11)
    assert _worker_retry_plan(read_worker_status(), day, later, 2)["should_attempt"]
    write_worker_status(last_attempt_trade_date=day, attempt_day=day, attempt_count=2,
        state="ready", last_result="ready", next_run_at=None,
        last_result_detail={"retry_assessment": {"retryable": False}})
    assert not _worker_retry_plan(read_worker_status(), day, later, 2)["should_attempt"]
    assert not _worker_retry_plan(read_worker_status(), day, later, 2)["exhausted"]
    write_worker_status(last_result_detail={"retry_assessment": {"retryable": True}},
        state="partial", last_result="partial", next_run_at=None)
    assert _worker_retry_plan(read_worker_status(), day, later, 2)["exhausted"]
    write_worker_status(attempt_count=1, state="blocked", last_result="blocked_permission",
        next_run_at=None, last_result_detail={"retry_assessment": {"retryable": False}})
    assert not _worker_retry_plan(read_worker_status(), day, later, 2)["should_attempt"]
    assert _worker_retry_plan(read_worker_status(), "20261216", later, 2)["should_attempt"]
    write_worker_status(state="running", next_run_at="2026-12-15T09:10:00+00:00")
    assert not _worker_retry_plan(read_worker_status(), day, now, 2)["should_attempt"]
    assert _worker_retry_plan(read_worker_status(), day, later, 2)["should_attempt"]
