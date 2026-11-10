"""Real subprocess crash recovery for A05 capture commit boundaries.

Only a temporary SQLite database and fixed fixture rows are used. The child
never imports or calls a market-data provider or monitor loop.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from data_store.capture_task_repo import CaptureTaskRepository

UTC = dt.timezone.utc
T0 = dt.datetime.fromisoformat("2026-10-24T01:40:10+00:00")
EXPIRED = T0 + dt.timedelta(seconds=31)

_CHILD = r'''\
import datetime as dt
from pathlib import Path
import sqlite3
import sys
import time
from data_store.capture_task_repo import CaptureTaskRepository

db_path, task_id, worker_id, token_text, marker_path, phase = sys.argv[1:]
repo = CaptureTaskRepository(db_path)
token = int(token_text)
frozen_now = dt.datetime.fromisoformat("2026-10-24T01:40:10+00:00")

def persist(conn):
    conn.execute(
        """INSERT INTO intraday_prediction_sample
           (trade_date,code,anchor_bar_at,anchor_price,features_json,model_version,created_at,
            labels_json,label_status_json)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        ("2026-10-24", "600000", "2026-10-24 09:40:00", 10.0, "{}", "fixture", "fixture",
         "{}", "{}"),
    )
    conn.execute(
        """INSERT INTO intraday_forecast_snapshot
           (trade_date,code,anchor_bar_at,as_of,anchor_price,direction,predictions_json,model_version,created_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        ("2026-10-24", "600000", "2026-10-24 09:40:00", "fixture", 10.0, "unknown", "{}",
         "fixture", "fixture"),
    )
    Path(marker_path).write_text("inside_transaction", encoding="utf-8")
    if phase == "before_commit":
        # Parent kills this actual child while BEGIN IMMEDIATE and its writes are open.
        while True:
            time.sleep(0.05)
    return {"snapshot": {"saved": True, "id": 1}, "anchor_bar_at": "2026-10-24 09:40:00"}

result = repo.commit_capture_result(
    task_id, worker_id, token, persist, clock=lambda: frozen_now,
)
if phase == "after_commit":
    # commit_capture_result returned only after SQLite COMMIT. Parent kills the
    # child here, then reopens the file as a fresh process would.
    Path(marker_path).write_text("after_commit:" + str(result.get("committed")), encoding="utf-8")
    while True:
        time.sleep(0.05)
'''


def _create_business_tables(path: Path) -> None:
    conn = sqlite3.connect(path, isolation_level=None)
    conn.executescript("""
        CREATE TABLE intraday_prediction_sample (
          id INTEGER PRIMARY KEY AUTOINCREMENT, trade_date TEXT NOT NULL, code TEXT NOT NULL,
          anchor_bar_at TEXT NOT NULL, anchor_price REAL NOT NULL, features_json TEXT NOT NULL,
          labels_json TEXT, model_version TEXT NOT NULL, created_at TEXT NOT NULL, labeled_at TEXT,
          data_source TEXT, received_at TEXT, input_sha256 TEXT, feature_sha256 TEXT, model_sha256 TEXT,
          observed_through_at TEXT, watermark_state TEXT NOT NULL DEFAULT 'unknown',
          label_status_json TEXT, label_status_updated_at TEXT, complete_through_at TEXT,
          completeness_evidence TEXT,
          UNIQUE(trade_date,code,anchor_bar_at,model_version)
        );
        CREATE TABLE intraday_forecast_snapshot (
          id INTEGER PRIMARY KEY AUTOINCREMENT, trade_date TEXT NOT NULL, code TEXT NOT NULL,
          anchor_bar_at TEXT NOT NULL, as_of TEXT NOT NULL, anchor_price REAL NOT NULL,
          direction TEXT NOT NULL, predictions_json TEXT NOT NULL, model_version TEXT NOT NULL,
          created_at TEXT NOT NULL, evaluation_json TEXT, evaluated_at TEXT, data_source TEXT,
          received_at TEXT, input_sha256 TEXT, feature_sha256 TEXT, model_sha256 TEXT,
          observed_through_at TEXT, watermark_state TEXT NOT NULL DEFAULT 'unknown',
          complete_through_at TEXT, completeness_evidence TEXT,
          UNIQUE(trade_date,code,anchor_bar_at,model_version)
        );
    """)
    conn.close()


def _prepare_run(tmp_path: Path, *, worker_id: str = "worker-a", lease_seconds: int = 30):
    db_path = tmp_path / "capture-crash.sqlite"
    repo = CaptureTaskRepository(db_path)
    _create_business_tables(db_path)
    run, created = repo.get_or_create_active_run(
        idempotency_key=f"a05-crash:{worker_id}", trade_date="2026-10-24",
        pool=[{"code": "600000", "name": "fixture"}], seed=7,
        selection_version="crash-fixture-v1", now=T0,
    )
    assert created is True
    repo.ensure_tasks(run["run_id"], [{
        "instrument_id": "600000", "frequency": "5m",
        "slot_end": "2026-10-24T09:40:00+08:00",
        "due_at": "2026-10-24T09:40:10+08:00",
        "deadline_at": "2026-10-24T10:00:00+08:00",
    }])
    task = repo.claim_due_tasks(run["run_id"], worker_id, now=T0, lease_seconds=lease_seconds)[0]
    assert repo.transition(task["task_id"], worker_id, task["fencing_token"], "fetched", now=T0)
    assert repo.transition(task["task_id"], worker_id, task["fencing_token"], "validated", now=T0)
    return db_path, repo, run, task


def _isolated_env(tmp_path: Path, db_path: Path) -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    lab = root / "lab_tmp"
    isolated = {
        "KRONOS_PROJECT_ROOT": str(root),
        "KRONOS_USER_DIR": str(lab / "user"),
        "KRONOS_SQLITE_PATH": str(db_path),
        "KRONOS_DATA_DIR": str(lab / "data"),
        "KRONOS_CONFIG_DIR": str(root / "config"),
        "KRONOS_RESULTS_DIR": str(lab / "results"),
        "KRONOS_LOGS_DIR": str(lab / "logs"),
        "KRONOS_MODELS_DIR": str(lab / "models"),
        "TUSHARE_TOKEN": "",
        "PYTHONPATH": os.pathsep.join((str(lab / "testdeps"), str(root))),
    }
    env = os.environ.copy()
    env.update(isolated)
    for name in ("user", "data", "results", "logs", "models"):
        (lab / name).mkdir(parents=True, exist_ok=True)
    return env


def _spawn_until_marker(tmp_path: Path, db_path: Path, task: dict, phase: str):
    marker = tmp_path / f"{phase}.marker"
    proc = subprocess.Popen(
        [sys.executable, "-c", _CHILD, str(db_path), task["task_id"], task["lease_owner"],
         str(task["fencing_token"]), str(marker), phase],
        cwd=Path(__file__).resolve().parents[1], env=_isolated_env(tmp_path, db_path),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.monotonic() + 10.0
    expected_marker = "inside_transaction" if phase == "before_commit" else "after_commit:True"
    while time.monotonic() < deadline:
        if marker.exists():
            try:
                if marker.read_text(encoding="utf-8") == expected_marker:
                    return proc, marker
            except OSError:
                # The child may be in the middle of replacing the phase marker.
                pass
        if proc.poll() is not None:
            stdout, stderr = proc.communicate()
            observed = marker.read_text(encoding="utf-8") if marker.exists() else "missing"
            raise AssertionError(
                f"crash child exited before {expected_marker!r}; marker={observed!r}; "
                f"rc={proc.returncode}; stdout={stdout}; stderr={stderr}"
            )
        time.sleep(0.02)
    proc.kill()
    stdout, stderr = proc.communicate(timeout=5)
    raise AssertionError(f"crash child did not reach {phase}; stdout={stdout}; stderr={stderr}")


def _kill_child(proc: subprocess.Popen) -> None:
    proc.kill()
    proc.wait(timeout=5)
    assert proc.returncode is not None


def _business_counts(db_path: Path) -> tuple[int, int]:
    conn = sqlite3.connect(db_path, timeout=3)
    try:
        sample = conn.execute("SELECT COUNT(*) FROM intraday_prediction_sample").fetchone()[0]
        snapshot = conn.execute("SELECT COUNT(*) FROM intraday_forecast_snapshot").fetchone()[0]
        return sample, snapshot
    finally:
        conn.close()


def _parent_persist(conn: sqlite3.Connection) -> dict:
    conn.execute(
        """INSERT INTO intraday_prediction_sample
           (trade_date,code,anchor_bar_at,anchor_price,features_json,model_version,created_at,
            labels_json,label_status_json)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        ("2026-10-24", "600000", "2026-10-24 09:40:00", 10.0, "{}", "fixture", "fixture", "{}", "{}"),
    )
    conn.execute(
        """INSERT INTO intraday_forecast_snapshot
           (trade_date,code,anchor_bar_at,as_of,anchor_price,direction,predictions_json,model_version,created_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        ("2026-10-24", "600000", "2026-10-24 09:40:00", "fixture", 10.0, "unknown", "{}", "fixture", "fixture"),
    )
    return {"snapshot": {"saved": True, "id": 1}, "anchor_bar_at": "2026-10-24 09:40:00"}


def _receipt(task: dict) -> dict:
    return json.loads(task["result_ref"])


def test_process_kill_before_commit_rolls_back_then_reclaims_with_fencing(tmp_path):
    db_path, repo, run, task = _prepare_run(tmp_path)
    proc, marker = _spawn_until_marker(tmp_path, db_path, task, "before_commit")
    assert marker.read_text(encoding="utf-8") == "inside_transaction"
    _kill_child(proc)

    # A fresh repository connection must recover the SQLite journal; no partial
    # capture-owned writes or completion receipt survive the killed transaction.
    assert _business_counts(db_path) == (0, 0)
    recovered = CaptureTaskRepository(db_path)
    run_again, created_again = recovered.get_or_create_active_run(
        idempotency_key="a05-crash:worker-a", trade_date="2026-10-24",
        pool=[{"code": "999999", "name": "must be ignored on resume"}], seed=8,
        selection_version="different-candidate", now=EXPIRED,
    )
    assert created_again is False
    assert run_again["run_id"] == run["run_id"]
    assert run_again["pool"] == run["pool"]
    assert recovered.ensure_tasks(run["run_id"], [{
        "instrument_id": "600000", "frequency": "5m",
        "slot_end": "2026-10-24T09:40:00+08:00",
        "due_at": "2026-10-24T09:40:10+08:00",
        "deadline_at": "2026-10-24T10:00:00+08:00",
    }]) == 0
    reclaimed = recovered.claim_due_tasks(run["run_id"], "worker-b", now=EXPIRED, lease_seconds=60)[0]
    assert reclaimed["fencing_token"] == task["fencing_token"] + 1

    stale_callback_called = False

    def stale_persist(_conn):
        nonlocal stale_callback_called
        stale_callback_called = True
        return _parent_persist(_conn)

    stale = recovered.commit_capture_result(
        task["task_id"], "worker-a", task["fencing_token"], stale_persist,
        clock=lambda: EXPIRED + dt.timedelta(seconds=1),
    )
    assert stale == {"committed": False, "reason": "stale_lease"}
    assert stale_callback_called is False
    assert _business_counts(db_path) == (0, 0)

    assert recovered.transition(task["task_id"], "worker-b", reclaimed["fencing_token"], "fetched", now=EXPIRED)
    assert recovered.transition(task["task_id"], "worker-b", reclaimed["fencing_token"], "validated", now=EXPIRED)
    committed = recovered.commit_capture_result(
        task["task_id"], "worker-b", reclaimed["fencing_token"], _parent_persist,
        clock=lambda: EXPIRED + dt.timedelta(seconds=1),
    )
    assert committed["committed"] is True
    assert _business_counts(db_path) == (1, 1)


def test_process_kill_after_commit_reopens_receipt_idempotently_without_duplicate_writes(tmp_path):
    db_path, _repo, run, task = _prepare_run(tmp_path, lease_seconds=60)
    proc, marker = _spawn_until_marker(tmp_path, db_path, task, "after_commit")
    assert marker.read_text(encoding="utf-8") == "after_commit:True"
    _kill_child(proc)
    assert _business_counts(db_path) == (1, 1)

    # This is a fresh post-crash instance: resume the same run, preserve the pool,
    # and observe the already completed task without claiming or writing it again.
    recovered = CaptureTaskRepository(db_path)
    run_again, created_again = recovered.get_or_create_active_run(
        idempotency_key="a05-crash:worker-a", trade_date="2026-10-24",
        pool=[{"code": "999999", "name": "must be ignored on resume"}], seed=99,
        selection_version="different-candidate", now=T0 + dt.timedelta(seconds=2),
    )
    assert created_again is False
    assert run_again["run_id"] == run["run_id"]
    assert run_again["pool"] == run["pool"]
    assert recovered.ensure_tasks(run["run_id"], [{
        "instrument_id": "600000", "frequency": "5m",
        "slot_end": "2026-10-24T09:40:00+08:00",
        "due_at": "2026-10-24T09:40:10+08:00",
        "deadline_at": "2026-10-24T10:00:00+08:00",
    }]) == 0
    assert recovered.claim_due_tasks(
        run["run_id"], "worker-b", now=T0 + dt.timedelta(seconds=2), lease_seconds=60,
    ) == []
    task_after_restart = recovered.list_run_tasks(run["run_id"])[0]
    assert task_after_restart["status"] == "completed"
    persisted_receipt = _receipt(task_after_restart)

    duplicate_callback_called = False

    def duplicate_persist(_conn):
        nonlocal duplicate_callback_called
        duplicate_callback_called = True
        return _parent_persist(_conn)

    duplicate = recovered.commit_capture_result(
        task["task_id"], "worker-a", task["fencing_token"], duplicate_persist,
        clock=lambda: T0 + dt.timedelta(seconds=3),
    )
    assert duplicate["committed"] is True
    assert duplicate["duplicate"] is True
    assert json.loads(duplicate["result_ref"]) == persisted_receipt
    assert duplicate_callback_called is False

    old_worker_write_called = False

    def old_worker_persist(_conn):
        nonlocal old_worker_write_called
        old_worker_write_called = True
        return _parent_persist(_conn)

    old_write = recovered.commit_capture_result(
        task["task_id"], "worker-b", task["fencing_token"] + 1, old_worker_persist,
        clock=lambda: T0 + dt.timedelta(seconds=4),
    )
    assert old_write == {"committed": False, "reason": "task_already_completed"}
    assert old_worker_write_called is False
    assert _business_counts(db_path) == (1, 1)
