from __future__ import annotations

import datetime as dt
import json
import sqlite3
import threading

import pytest

from data_store.capture_task_repo import CaptureTaskRepository
from data_store.prediction_input_ref import ensure_schema as ensure_input_ref_schema
from webui.services import intraday_forecast_journal as journal
from webui.services import intraday_prediction_service as prediction


UTC = dt.timezone.utc
T0 = dt.datetime.fromisoformat("2026-10-24T01:40:10+00:00")
EXPIRED = T0 + dt.timedelta(seconds=61)


def _create_business_tables(path):
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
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
    ensure_input_ref_schema(conn)
    return conn


def _repo(tmp_path):
    db = tmp_path / "atomic.sqlite"
    repo = CaptureTaskRepository(db)
    app_conn = _create_business_tables(db)
    return repo, app_conn


def _validated_task(repo, *, lease_seconds=60):
    run, _ = repo.get_or_create_active_run(
        idempotency_key="atomic-test:2026-10-24", trade_date="2026-10-24",
        pool=[{"code": "600000", "name": "fixture"}], seed=1,
        selection_version="fixture-v1", now=T0,
    )
    repo.ensure_tasks(run["run_id"], [{
        "instrument_id": "600000", "frequency": "5m",
        "slot_end": "2026-10-24T09:40:00+08:00",
        "due_at": "2026-10-24T09:40:10+08:00",
        "deadline_at": "2026-10-24T10:00:00+08:00",
    }])
    task = repo.claim_due_tasks(run["run_id"], "worker-a", now=T0, lease_seconds=lease_seconds)[0]
    assert repo.transition(task["task_id"], "worker-a", task["fencing_token"], "fetched", now=T0)
    assert repo.transition(task["task_id"], "worker-a", task["fencing_token"], "validated", now=T0)
    return run, task


def _business_side_effects(conn):
    conn.execute("INSERT INTO intraday_prediction_sample (trade_date,code,anchor_bar_at,anchor_price,features_json,model_version,created_at,labels_json,label_status_json) VALUES(?,?,?,?,?,?,?,?,?)",
                 ("2026-10-24", "600000", "2026-10-24 09:40:00", 10, "{}", "fixture", "now", "{}", "{}"))
    conn.execute("UPDATE intraday_prediction_sample SET labels_json=?,label_status_json=? WHERE code=?",
                 (json.dumps({"5": 1}), json.dumps({"5": {"state": "matured"}}), "600000"))
    conn.execute("INSERT INTO intraday_forecast_snapshot (trade_date,code,anchor_bar_at,as_of,anchor_price,direction,predictions_json,model_version,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                 ("2026-10-24", "600000", "2026-10-24 09:40:00", "now", 10, "unknown", "{}", "fixture", "now"))
    return {"snapshot": {"saved": True, "id": 1}, "anchor_bar_at": "2026-10-24 09:40:00"}


def _table_counts(conn):
    return tuple(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                 for table in ("intraday_prediction_sample", "intraday_forecast_snapshot"))


def _prepared_capture(monkeypatch):
    calls = {"predict": 0}
    monkeypatch.setattr(prediction, "get_conn", lambda: (_ for _ in ()).throw(AssertionError("prepare opened DB")))
    monkeypatch.setattr(prediction, "status", lambda *a, **k: (_ for _ in ()).throw(AssertionError("prepare called status")))
    monkeypatch.setattr(prediction, "_feature_vector", lambda *a, **k: {"f": 1.0})
    monkeypatch.setattr(prediction, "_audit_bars", lambda *a, **k: ("a" * 64, dt.datetime(2026, 10, 24, 9, 40, tzinfo=dt.timezone(dt.timedelta(hours=8)))))
    monkeypatch.setattr(prediction, "_source_provenance", lambda *a, **k: {})
    monkeypatch.setattr(prediction, "_completeness_metadata", lambda *a, **k: (None, "observed_only", None))
    monkeypatch.setattr(prediction, "load_model_snapshot", lambda: {
        "sha256": "b" * 64, "artifact_id": "fixture-model",
    })

    def fake_predict(*args, **kwargs):
        calls["predict"] += 1
        return {"prediction_available": True, "model_version": "fixture-model", "anchor_price": 10.0,
                "horizons": {"5": {"state": "estimated", "minutes": 5, "direction": "up",
                                     "target_at": "2026-10-24T09:45:00+08:00", "point_change_pct": 1.0,
                                     "price": 10.1, "change_pct": 1.0,
                                     "probability": {"down": 0.1, "neutral": 0.2, "up": 0.7}}}}

    monkeypatch.setattr(prediction, "predict", fake_predict)
    records = [
        {"date": "2026-10-24 09:35:00", "open": 10, "high": 10, "low": 10, "close": 10, "volume": 1},
        {"date": "2026-10-24 09:40:00", "open": 10, "high": 10.1, "low": 10, "close": 10.05, "volume": 1,
         "_data_source": "real_market_data", "_bar_timestamp_convention": "end"},
    ]
    prepared = prediction.prepare_collection(
        "600000", records, "2026-10-24 09:40:00",
        now=T0.astimezone(dt.timezone(dt.timedelta(hours=8))),
    )
    return prepared, calls


def test_expired_worker_after_reclaim_has_no_sample_label_or_snapshot_side_effect(tmp_path):
    repo, conn = _repo(tmp_path)
    run, old = _validated_task(repo, lease_seconds=30)
    new = repo.claim_due_tasks(run["run_id"], "worker-b", now=EXPIRED, lease_seconds=60)[0]
    assert new["fencing_token"] == old["fencing_token"] + 1
    called = False

    def persist(tx):
        nonlocal called
        called = True
        return _business_side_effects(tx)

    result = repo.commit_capture_result(old["task_id"], "worker-a", old["fencing_token"], persist, clock=lambda: EXPIRED)
    assert result == {"committed": False, "reason": "stale_lease"}
    assert called is False
    assert _table_counts(conn) == (0, 0)
    assert repo.list_run_tasks(run["run_id"])[0]["fencing_token"] == new["fencing_token"]
    conn.close()


def test_lock_wait_uses_clock_only_after_begin_immediate_and_rejects_expired_lease(tmp_path):
    repo, conn = _repo(tmp_path)
    _run, task = _validated_task(repo, lease_seconds=30)
    blocker = sqlite3.connect(repo.db_path, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    begin_attempted = threading.Event()
    outcome = {}
    clock_calls = []
    original_connect = repo._connect

    class BeginSignal:
        def __init__(self, inner):
            self.inner = inner

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.inner.__exit__(*args)

        def execute(self, sql, *args):
            if sql == "BEGIN IMMEDIATE":
                begin_attempted.set()
            return self.inner.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    repo._connect = lambda: BeginSignal(original_connect())

    def run_commit():
        outcome.update(repo.commit_capture_result(
            task["task_id"], "worker-a", task["fencing_token"],
            lambda tx: (_business_side_effects(tx)),
            clock=lambda: clock_calls.append(EXPIRED) or EXPIRED,
        ))

    thread = threading.Thread(target=run_commit, name="blocked-commit")
    thread.start()
    assert begin_attempted.wait(3)
    # The transaction has not acquired the write lock, so the injected clock
    # must not yet have been read.
    assert clock_calls == []
    blocker.commit()
    thread.join(3)
    assert not thread.is_alive()
    assert clock_calls == [EXPIRED]
    assert outcome == {"committed": False, "reason": "stale_lease"}
    assert _table_counts(conn) == (0, 0)
    blocker.close()
    conn.close()


def test_commit_serializes_with_reclaim_and_duplicate_returns_first_receipt(tmp_path):
    repo, conn = _repo(tmp_path)
    run, task = _validated_task(repo, lease_seconds=30)
    inside_callback = threading.Event()
    release_callback = threading.Event()
    reclaim_begin = threading.Event()
    first_outcome = {}
    reclaim_result = {}
    original_connect = repo._connect

    class ReclaimSignal:
        def __init__(self, inner):
            self.inner = inner

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.inner.__exit__(*args)

        def execute(self, sql, *args):
            if threading.current_thread().name == "reclaimer" and sql == "BEGIN IMMEDIATE":
                reclaim_begin.set()
            return self.inner.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    repo._connect = lambda: ReclaimSignal(original_connect())

    def persist(tx):
        receipt = _business_side_effects(tx)
        inside_callback.set()
        assert release_callback.wait(3)
        return receipt

    def first_commit():
        first_outcome.update(repo.commit_capture_result(
            task["task_id"], "worker-a", task["fencing_token"], persist, clock=lambda: T0,
        ))

    def reclaim():
        reclaim_result["tasks"] = repo.claim_due_tasks(run["run_id"], "worker-b", now=EXPIRED, lease_seconds=30)

    writer = threading.Thread(target=first_commit, name="first-writer")
    writer.start()
    assert inside_callback.wait(3)
    claimant = threading.Thread(target=reclaim, name="reclaimer")
    claimant.start()
    assert reclaim_begin.wait(3)
    assert claimant.is_alive()  # blocked on writer transaction, cannot steal token
    release_callback.set()
    writer.join(3)
    claimant.join(3)
    assert not writer.is_alive() and not claimant.is_alive()
    assert first_outcome["committed"] is True
    assert reclaim_result["tasks"] == []
    assert _table_counts(conn) == (1, 1)
    row = repo.list_run_tasks(run["run_id"])[0]
    assert row["status"] == "completed"

    def must_not_run(_tx):
        raise AssertionError("duplicate completion must replay the stored receipt without side effects")

    duplicate = repo.commit_capture_result(task["task_id"], "worker-a", task["fencing_token"], must_not_run, clock=lambda: EXPIRED)
    assert duplicate["committed"] is True and duplicate["duplicate"] is True
    assert duplicate["result_ref"] == first_outcome["result_ref"]
    assert _table_counts(conn) == (1, 1)
    conn.close()


def test_callback_exception_rolls_back_sample_label_snapshot_and_task(tmp_path, monkeypatch):
    repo, conn = _repo(tmp_path)
    run, task = _validated_task(repo)
    prepared, _calls = _prepared_capture(monkeypatch)
    conn.execute("INSERT INTO intraday_prediction_sample (trade_date,code,anchor_bar_at,anchor_price,features_json,model_version,created_at,labels_json,label_status_json) VALUES(?,?,?,?,?,?,?,?,?)",
                 ("2026-10-24", "600000", "2026-10-24 09:35:00", 10, "{}", prediction._MODEL_VERSION, "old", "{}", '{"5":{"state":"pending"}}'))
    old_label = conn.execute("SELECT labels_json,label_status_json FROM intraday_prediction_sample WHERE anchor_bar_at='2026-10-24 09:35:00'").fetchone()

    def persist_then_fail(tx):
        prediction.persist_prepared(prepared, tx)
        raise RuntimeError("injected after all business writes")

    with pytest.raises(RuntimeError, match="injected"):
        repo.commit_capture_result(task["task_id"], "worker-a", task["fencing_token"], persist_then_fail, clock=lambda: T0)
    assert conn.execute("SELECT COUNT(*) FROM intraday_prediction_sample WHERE anchor_bar_at='2026-10-24 09:40:00'").fetchone()[0] == 0
    actual_old_label = conn.execute("SELECT labels_json,label_status_json FROM intraday_prediction_sample WHERE anchor_bar_at='2026-10-24 09:35:00'").fetchone()
    assert tuple(actual_old_label) == tuple(old_label)
    assert conn.execute("SELECT COUNT(*) FROM intraday_forecast_snapshot").fetchone()[0] == 0
    assert repo.list_run_tasks(run["run_id"])[0]["status"] == "validated"
    conn.close()


def test_prepare_is_write_free_and_inference_stays_outside_persist(tmp_path, monkeypatch):
    repo, conn = _repo(tmp_path)
    _run, task = _validated_task(repo)
    prepared, calls = _prepared_capture(monkeypatch)
    assert calls["predict"] == 1
    assert conn.execute("SELECT COUNT(*) FROM intraday_prediction_sample").fetchone()[0] == 0
    monkeypatch.setattr(prediction, "predict", lambda *a, **k: (_ for _ in ()).throw(AssertionError("inference inside transaction")))
    assert repo.connection_matches_db(conn)
    other = sqlite3.connect(tmp_path / "other.sqlite")
    assert not repo.connection_matches_db(other)
    other.close()
    outcome = repo.commit_capture_result(
        task["task_id"], "worker-a", task["fencing_token"],
        lambda tx: {"snapshot": prediction.persist_prepared(prepared, tx).get("snapshot"), "anchor_bar_at": prepared["anchor_text"]},
        clock=lambda: T0,
    )
    assert outcome["committed"] is True
    assert calls["predict"] == 1
    assert conn.execute("SELECT COUNT(*) FROM intraday_prediction_sample").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM intraday_forecast_snapshot").fetchone()[0] == 1
    conn.close()


def test_legacy_save_snapshot_call_remains_compatible(tmp_path, monkeypatch):
    db = tmp_path / "journal.sqlite"
    conn = _create_business_tables(db)
    monkeypatch.setattr(journal, "get_conn", lambda: conn)
    payload = {
        "code": "600000", "anchor_bar_at": "2026-10-24 09:40:00", "anchor_price": 10,
        "as_of": "2026-10-24T09:40:10+08:00", "direction": "fixture", "model_version": "fixture-v1",
        "predictions": {"5": {"price": 10.1, "change_pct": 1.0}},
    }
    result = journal.save_snapshot(payload)
    assert result["saved"] is True
    assert result["duplicate"] is False
    conn.close()


def test_legacy_collect_and_label_signature_remains_compatible(tmp_path, monkeypatch):
    conn = _create_business_tables(tmp_path / "legacy-service.sqlite")
    monkeypatch.setattr(prediction, "get_conn", lambda: conn)
    monkeypatch.setattr(prediction, "prepare_collection", lambda *args, **kwargs: {
        "special": True, "code": "600000", "trade_date": "2026-10-24",
    })
    result = prediction.collect_and_label("600000", [], "2026-10-24 09:40:00")
    assert result["model_status"] == "collecting_unvalidated"
    assert result["sample_count"] == 0
    assert conn.in_transaction is False
    conn.close()


def test_label_cas_conflict_preserves_newer_state_and_rolls_back_capture(monkeypatch, tmp_path):
    """A label mutation at the CAS seam cannot be overwritten by a stale plan."""
    repo, conn = _repo(tmp_path)
    run, task = _validated_task(repo)
    prepared, _calls = _prepared_capture(monkeypatch)
    conn.execute(
        """INSERT INTO intraday_prediction_sample
           (trade_date,code,anchor_bar_at,anchor_price,features_json,model_version,
            created_at,labels_json,label_status_json)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        ("2026-10-24", "600000", "2026-10-24 09:35:00", 10, "{}",
         prediction._MODEL_VERSION, "before", "{}", '{"5":{"state":"pending"}}'),
    )
    original_connect = repo._connect
    injected = {"done": False}

    class CasInterleaveConnection:
        def __init__(self, inner):
            self.inner = inner

        def __enter__(self):
            self.inner.__enter__()
            return self

        def __exit__(self, *args):
            return self.inner.__exit__(*args)

        def execute(self, sql, params=()):
            if (not injected["done"] and sql.lstrip().startswith("UPDATE intraday_prediction_sample")
                    and "WHERE id=? AND labels_json IS ? AND label_status_json IS ?" in sql):
                # BEGIN IMMEDIATE prevents another SQLite connection from
                # committing here. Inject a deterministic intervening change
                # on this connection to exercise the same CAS conflict seam.
                self.inner.execute(
                    "UPDATE intraday_prediction_sample SET labels_json=?,label_status_json=? WHERE id=1",
                    ('{"5":-0.75}', '{"5":{"state":"newer_observation"}}'),
                )
                injected["done"] = True
            return self.inner.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    repo._connect = lambda: CasInterleaveConnection(original_connect())
    with pytest.raises(prediction.LabelPlanConflict):
        repo.commit_capture_result(
            task["task_id"], "worker-a", task["fencing_token"],
            lambda tx: prediction.persist_prepared(prepared, tx), clock=lambda: T0,
        )

    assert injected["done"] is True
    # The simulated newer labels are preserved in the transaction view that
    # caused the conflict, then the repository rolls all of it back. The old
    # committed state remains, with no new sample, journal, or task receipt.
    old = conn.execute(
        "SELECT labels_json,label_status_json FROM intraday_prediction_sample WHERE id=1"
    ).fetchone()
    assert tuple(old) == ("{}", '{"5":{"state":"pending"}}')
    assert conn.execute("SELECT COUNT(*) FROM intraday_prediction_sample").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM intraday_forecast_snapshot").fetchone()[0] == 0
    assert repo.list_run_tasks(run["run_id"])[0]["status"] == "validated"
    conn.close()


def test_expiry_at_final_precommit_check_rolls_back_all_capture_writes(monkeypatch, tmp_path):
    repo, conn = _repo(tmp_path)
    run, task = _validated_task(repo, lease_seconds=30)
    prepared, _calls = _prepared_capture(monkeypatch)
    conn.execute(
        """INSERT INTO intraday_prediction_sample
           (trade_date,code,anchor_bar_at,anchor_price,features_json,model_version,
            created_at,labels_json,label_status_json)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        ("2026-10-24", "600000", "2026-10-24 09:35:00", 10, "{}",
         prediction._MODEL_VERSION, "before", "{}", '{"5":{"state":"pending"}}'),
    )
    clock_values = iter((T0, T0, T0, EXPIRED))

    outcome = repo.commit_capture_result(
        task["task_id"], "worker-a", task["fencing_token"],
        lambda tx: prediction.persist_prepared(prepared, tx),
        clock=lambda: next(clock_values),
    )

    assert outcome == {"committed": False, "reason": "lease_expired_at_commit"}
    assert conn.execute("SELECT COUNT(*) FROM intraday_prediction_sample").fetchone()[0] == 1
    old = conn.execute(
        "SELECT labels_json,label_status_json FROM intraday_prediction_sample WHERE id=1"
    ).fetchone()
    assert tuple(old) == ("{}", '{"5":{"state":"pending"}}')
    assert conn.execute("SELECT COUNT(*) FROM intraday_forecast_snapshot").fetchone()[0] == 0
    assert repo.list_run_tasks(run["run_id"])[0]["status"] == "validated"
    conn.close()
