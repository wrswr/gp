"""Frozen characterization of the pre-treatment split-connection race.

This test intentionally models only the legacy lease-check/reclaim and
unfenced business-write sequence. It has no imports from the new capture
repository API, network calls, or wall-clock sleeps, so it can run against a
baseline checkout that predates that API.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3


UTC = dt.timezone.utc
T0 = dt.datetime.fromisoformat("2026-10-24T01:36:00+00:00")


def _stamp(value: dt.datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _legacy_renew_and_check(conn: sqlite3.Connection, task_id: str, now: dt.datetime) -> bool:
    """Match the old repo-connection renew/check performed before journal I/O."""
    now_text = _stamp(now)
    new_expiry = _stamp(now + dt.timedelta(seconds=30))
    updated = conn.execute(
        """UPDATE capture_task SET lease_expires_at=?
           WHERE task_id=? AND lease_owner='worker-a' AND fencing_token=1
             AND lease_expires_at>? AND deadline_at>?""",
        (new_expiry, task_id, now_text, now_text),
    )
    return updated.rowcount == 1


def test_legacy_split_connection_path_allows_old_worker_journal_write_after_reclaim(tmp_path):
    """A's valid pre-I/O lease check cannot fence a later separate DB write."""
    database = tmp_path / "legacy-race.sqlite"
    repo_conn = sqlite3.connect(database, isolation_level=None, timeout=2)
    repo_conn.row_factory = sqlite3.Row
    repo_conn.executescript("""
        CREATE TABLE capture_task (
          task_id TEXT PRIMARY KEY, status TEXT NOT NULL, lease_owner TEXT NOT NULL,
          lease_expires_at TEXT NOT NULL, deadline_at TEXT NOT NULL,
          fencing_token INTEGER NOT NULL, result_ref TEXT
        );
        CREATE TABLE intraday_prediction_sample (
          id INTEGER PRIMARY KEY, code TEXT NOT NULL, anchor_bar_at TEXT NOT NULL,
          labels_json TEXT, label_status_json TEXT
        );
        CREATE TABLE intraday_forecast_snapshot (
          id INTEGER PRIMARY KEY, code TEXT NOT NULL, anchor_bar_at TEXT NOT NULL,
          predictions_json TEXT NOT NULL
        );
    """)
    task_id = "fixture-task"
    deadline = T0 + dt.timedelta(minutes=5)
    repo_conn.execute(
        "INSERT INTO capture_task VALUES(?,?,?,?,?,?,NULL)",
        (task_id, "validated", "worker-a", _stamp(T0 + dt.timedelta(seconds=30)), _stamp(deadline), 1),
    )

    # Legacy worker A verifies/renews in its repository connection immediately
    # before the gap in which time passes or a slow inference/journal begins.
    checked_at = T0 + dt.timedelta(seconds=20)
    assert _legacy_renew_and_check(repo_conn, task_id, checked_at)
    assert repo_conn.execute(
        "SELECT lease_expires_at>? FROM capture_task WHERE task_id=?",
        (_stamp(checked_at), task_id),
    ).fetchone()[0] == 1

    # The task lease expires while A is between its check and business writes.
    # Worker B atomically reclaims it and receives the next fencing token.
    reclaim_at = T0 + dt.timedelta(seconds=51)
    repo_conn.execute("BEGIN IMMEDIATE")
    reclaimed = repo_conn.execute(
        """UPDATE capture_task SET status='leased',lease_owner='worker-b',
             lease_expires_at=?,fencing_token=fencing_token+1
           WHERE task_id=? AND lease_expires_at<=? AND deadline_at>?""",
        (_stamp(reclaim_at + dt.timedelta(minutes=1)), task_id, _stamp(reclaim_at), _stamp(reclaim_at)),
    )
    assert reclaimed.rowcount == 1
    repo_conn.commit()
    current_task = repo_conn.execute("SELECT * FROM capture_task WHERE task_id=?", (task_id,)).fetchone()
    assert current_task["lease_owner"] == "worker-b"
    assert current_task["fencing_token"] == 2

    # The old path writes through its separate business connection and carries
    # no task token into sample, label, or forecast-journal persistence.
    business_conn = sqlite3.connect(database, isolation_level=None, timeout=2)
    business_conn.execute("BEGIN IMMEDIATE")
    business_conn.execute(
        "INSERT INTO intraday_prediction_sample VALUES(1,'600000','2026-10-24 09:35:00','{}','{}')"
    )
    business_conn.execute(
        "INSERT INTO intraday_prediction_sample VALUES(2,'600000','2026-10-24 09:40:00','{}','{}')"
    )
    business_conn.execute(
        "UPDATE intraday_prediction_sample SET labels_json=?,label_status_json=? WHERE id=1",
        (json.dumps({"5": 0.25}), json.dumps({"5": {"state": "matured"}})),
    )
    business_conn.execute(
        "INSERT INTO intraday_forecast_snapshot VALUES(1,'600000','2026-10-24 09:40:00',?)",
        (json.dumps({"5": {"probability": {"up": 0.6, "down": 0.4}}}),),
    )
    business_conn.commit()

    # A's later task-state completion is rejected by the stale token, but its
    # already-committed business side effects remain visible.
    stale_completion = repo_conn.execute(
        """UPDATE capture_task SET status='completed',result_ref='worker-a'
           WHERE task_id=? AND lease_owner='worker-a' AND fencing_token=1
             AND lease_expires_at>?""",
        (task_id, _stamp(reclaim_at)),
    )
    assert stale_completion.rowcount == 0
    assert tuple(repo_conn.execute(
        "SELECT lease_owner,fencing_token FROM capture_task WHERE task_id=?", (task_id,)
    ).fetchone()) == ("worker-b", 2)
    assert business_conn.execute("SELECT COUNT(*) FROM intraday_prediction_sample").fetchone()[0] == 2
    assert json.loads(business_conn.execute(
        "SELECT labels_json FROM intraday_prediction_sample WHERE id=1"
    ).fetchone()[0]) == {"5": 0.25}
    assert business_conn.execute("SELECT COUNT(*) FROM intraday_forecast_snapshot").fetchone()[0] == 1

    business_conn.close()
    repo_conn.close()
