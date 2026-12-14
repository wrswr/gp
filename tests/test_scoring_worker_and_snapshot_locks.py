"""Fault injection uses temporary SQLite only; no live source or runtime writes."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
import logging
import sqlite3
import threading

import pytest

from analysis.async_opportunity_scorer import AsyncOpportunityScorer
from data_store.multi_day_decision_repo import save_decision_snapshot
from data_store.schema import migrate


def save(conn, snapshot_id="test"):
    return save_decision_snapshot(
        conn, trade_date="2026-11-13", decision_cutoff_at="2026-11-13T16:00:00+08:00",
        pool_type="research_observation", source_run_id=None, universe_version=None,
        framework_version=None, ruleset_version=None, config_hash=None,
        source_metadata={}, members=[{"code": "600460"}, {"code": "600699"}],
        snapshot_id=snapshot_id,
    )


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "lock.sqlite"
    conn = sqlite3.connect(path, isolation_level=None, timeout=0.05)
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    yield conn, path
    conn.close()


def test_member_failure_rolls_back_header_and_all_members(db):
    conn, path = db
    conn.execute("""CREATE TRIGGER reject_member BEFORE INSERT ON multi_day_decision_member
                    WHEN NEW.code='600699' BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        save(conn)
    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_snapshot").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_member").fetchone()[0] == 0
    other = sqlite3.connect(path, isolation_level=None, timeout=0.05)
    try:
        other.execute("BEGIN IMMEDIATE")  # failed writer retained no lock
        other.rollback()
    finally:
        other.close()


def test_outer_transaction_remains_owned_by_caller(db):
    conn, _ = db
    conn.execute("BEGIN IMMEDIATE")
    save(conn)
    assert conn.in_transaction
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_snapshot").fetchone()[0] == 0


def test_failed_nested_snapshot_does_not_rollback_callers_work(db):
    conn, _ = db
    conn.execute("CREATE TABLE caller_work (value INTEGER)")
    conn.execute("""CREATE TRIGGER reject_member BEFORE INSERT ON multi_day_decision_member
                    WHEN NEW.code='600699' BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO caller_work VALUES (1)")
    with pytest.raises(sqlite3.IntegrityError):
        save(conn)
    assert conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_snapshot").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM caller_work").fetchone()[0] == 1
    conn.commit()


def test_competing_writer_error_is_visible_and_retry_after_release_works(db, caplog):
    conn, path = db
    holder = sqlite3.connect(path, isolation_level=None)
    try:
        holder.execute("BEGIN IMMEDIATE")
        with caplog.at_level(logging.INFO), pytest.raises(sqlite3.OperationalError, match="locked"):
            save(conn)
        assert not conn.in_transaction
        assert "sqlite_code=5" in caplog.text
        assert "outer_transaction=False" in caplog.text
        holder.rollback()
        save(conn)
        assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_member").fetchone()[0] == 2
    finally:
        holder.close()


def test_timeout_keeps_capacity_until_real_worker_exit_and_closes_connection(db, monkeypatch):
    _, path = db
    from data_store import connection
    scorer = AsyncOpportunityScorer.__new__(AsyncOpportunityScorer)
    scorer.max_concurrent = 1
    scorer.timeout_per_stock = .03
    scorer.use_v4_1 = False
    scorer.semaphore = asyncio.Semaphore(1)
    scorer._worker_slots = threading.BoundedSemaphore(1)
    scorer.executor = ThreadPoolExecutor(max_workers=1)
    scorer._error_lock = threading.Lock()
    scorer._scoring_error_details = {}
    release = threading.Event()
    started = threading.Event()
    closed = threading.Event()
    account = ContextVar("test_account", default="wrong")
    observed = []
    real_close = connection.close_conn

    def close():
        real_close()
        closed.set()

    def worker(code):
        observed.append(account.get())
        conn = sqlite3.connect(path, isolation_level=None)
        connection._local.connections = {str(path): conn}
        conn.execute("BEGIN IMMEDIATE")
        started.set()
        assert release.wait(3)
        return {"total_score": 75}

    monkeypatch.setattr(connection, "close_conn", close)
    scorer._score_base_sync = worker

    async def run():
        token = account.set("expected")
        try:
            assert await scorer._score_stock_with_timeout("600460") is None
            assert started.is_set() and not closed.is_set()
            assert await scorer._score_stock_with_timeout("600699") is None
            assert scorer.get_scoring_error_details(["600699"])[0]["error_type"] == "WorkerCapacityExceeded"
        finally:
            account.reset(token)

    try:
        asyncio.run(run())
        assert observed == ["expected"]
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            db[0].execute("BEGIN IMMEDIATE")
    finally:
        release.set()
        scorer.executor.shutdown(wait=True)
    assert closed.is_set()
    db[0].execute("BEGIN IMMEDIATE")
    db[0].rollback()
    assert scorer._worker_slots.acquire(blocking=False)
    assert scorer.get_scoring_error_details(["600460"])[0]["error_type"] == "TimeoutError"

    # The timed-out result must stay discarded, and a fresh scoring batch can
    # use its own bounded worker after the original synchronous worker exits.
    next_scorer = AsyncOpportunityScorer.__new__(AsyncOpportunityScorer)
    next_scorer.max_concurrent = 1
    next_scorer.timeout_per_stock = 1
    next_scorer.use_v4_1 = False
    next_scorer.scoring_run_id = "next-batch"
    next_scorer.semaphore = asyncio.Semaphore(1)
    next_scorer._worker_slots = threading.BoundedSemaphore(1)
    next_scorer.executor = ThreadPoolExecutor(max_workers=1)
    next_scorer._error_lock = threading.Lock()
    next_scorer._scoring_error_details = {}
    next_scorer._worker_counter = 0
    next_scorer._worker_counter_lock = threading.Lock()
    next_scorer._score_base_sync = lambda _code: {"total_score": 80}
    try:
        assert asyncio.run(next_scorer._score_stock_with_timeout("000001")) == {"total_score": 80}
        assert next_scorer.get_scoring_error_details(["000001"]) == []
    finally:
        next_scorer.shutdown()


def test_reader_blocked_commit_does_not_leave_snapshot_writer_transaction(db):
    conn, path = db
    reader = sqlite3.connect(path, isolation_level=None, timeout=0.05)
    probe = sqlite3.connect(path, isolation_level=None, timeout=0.05)
    try:
        # A real read transaction in DELETE mode prevents the writer's commit,
        # while still allowing BEGIN/INSERT to succeed.
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM multi_day_decision_snapshot").fetchone()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            save(conn, snapshot_id="blocked-commit")
        assert not conn.in_transaction, "failed commit retained the writer transaction"
        # Reader still holds SHARED; another connection must obtain RESERVED.
        probe.execute("BEGIN IMMEDIATE")
        probe.rollback()
        reader.rollback()
        assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_snapshot").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_member").fetchone()[0] == 0
        save(conn, snapshot_id="retry-after-reader-release")
        assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_snapshot").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_member").fetchone()[0] == 2
    finally:
        reader.close()
        probe.close()


def test_cross_process_reader_commit_failure_and_recovery(db, tmp_path, caplog):
    import subprocess
    import sys
    import time

    conn, path = db
    ready, release = tmp_path / "reader.ready", tmp_path / "reader.release"
    child_code = """
import os, sqlite3, sys, time
from pathlib import Path
path, ready, release = map(Path, sys.argv[1:])
conn = sqlite3.connect(path, isolation_level=None, timeout=0.05)
try:
    conn.execute('BEGIN')
    conn.execute('SELECT COUNT(*) FROM multi_day_decision_snapshot').fetchone()
    marker = ready.with_suffix('.pending')
    marker.write_text(str(os.getpid()), encoding='ascii')
    marker.replace(ready)
    deadline = time.monotonic() + 15
    while not release.exists():
        if time.monotonic() > deadline:
            raise RuntimeError('parent did not release test reader')
        time.sleep(0.01)
    conn.rollback()
    print('READER_RELEASED', flush=True)
finally:
    conn.close()
"""
    child = subprocess.Popen(
        [sys.executable, "-u", "-c", child_code, str(path), str(ready), str(release)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        if not ready.exists():
            if child.poll() is None:
                child.terminate()
            stdout, stderr = child.communicate(timeout=5)
            pytest.fail(f"reader not ready: exit={child.returncode} stdout={stdout!r} stderr={stderr!r}")
        # Windows venv launchers may spawn the actual interpreter as a child.
        # The handshake records the interpreter that really owns the read lock.
        import os
        reader_pid = int(ready.read_text(encoding="ascii"))
        assert reader_pid > 0 and reader_pid != os.getpid()
        with caplog.at_level(logging.INFO), pytest.raises(sqlite3.OperationalError, match="locked"):
            save(conn, snapshot_id="cross-process")
        assert not conn.in_transaction
        failure = [r.getMessage() for r in caplog.records
                   if "sqlite_write_scope failed operation=decision_snapshot_save" in r.getMessage()]
        assert len(failure) == 1
        assert "sqlite_code=5" in failure[0] and "transaction_open=False" in failure[0]
        assert "pid=" in failure[0] and "tid=" in failure[0] and "db_alias=" in failure[0]
        release.touch()
        stdout, stderr = child.communicate(timeout=5)
        assert child.returncode == 0, stderr
        assert "READER_RELEASED" in stdout
        assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_snapshot").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_member").fetchone()[0] == 0
        save(conn, snapshot_id="cross-process")
        assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_snapshot").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM multi_day_decision_member").fetchone()[0] == 2
        assert not conn.in_transaction
    finally:
        release.touch()
        if child.poll() is None:
            child.terminate()
        child.communicate(timeout=5)
