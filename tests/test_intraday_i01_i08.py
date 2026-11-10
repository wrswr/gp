"""Focused I01/I02/I07/I08 contract tests; synthetic clocks and SQLite only."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

import pytest

from analysis import intraday_calibrated_model as calibrated_model
from webui.services import intraday_forecast_journal as journal
from webui.services import intraday_prediction_service as prediction_service

TZ = dt.timezone(dt.timedelta(hours=8))
FIXTURE = Path(__file__).parent / "fixtures" / "intraday_i01_i08_fixtures.json"


@pytest.fixture
def sample_db(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE intraday_prediction_sample (
            id INTEGER PRIMARY KEY, trade_date TEXT, code TEXT, model_version TEXT,
            anchor_bar_at TEXT, anchor_price REAL, features_json TEXT, created_at TEXT,
            labels_json TEXT, label_status_json TEXT, labeled_at TEXT,
            label_status_updated_at TEXT, data_source TEXT, received_at TEXT,
            input_sha256 TEXT, feature_sha256 TEXT, model_sha256 TEXT,
            observed_through_at TEXT, watermark_state TEXT,
            complete_through_at TEXT, completeness_evidence TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE intraday_forecast_snapshot (
            id INTEGER PRIMARY KEY, trade_date TEXT NOT NULL, code TEXT NOT NULL,
            anchor_bar_at TEXT NOT NULL, as_of TEXT, anchor_price REAL NOT NULL,
            direction TEXT NOT NULL, predictions_json TEXT NOT NULL, model_version TEXT NOT NULL,
            created_at TEXT NOT NULL, evaluation_json TEXT, evaluated_at TEXT,
            data_source TEXT, received_at TEXT, input_sha256 TEXT, feature_sha256 TEXT,
            model_sha256 TEXT, observed_through_at TEXT, watermark_state TEXT,
            complete_through_at TEXT, completeness_evidence TEXT
        )"""
    )
    monkeypatch.setattr(prediction_service, "get_conn", lambda: conn)
    monkeypatch.setattr(journal, "get_conn", lambda: conn)
    yield conn
    conn.close()


def _insert_sample(conn, anchor="2026-10-23 10:35:00"):
    conn.execute(
        """INSERT INTO intraday_prediction_sample
           (trade_date,code,model_version,anchor_bar_at,anchor_price,labels_json,label_status_json)
           VALUES(?,?,?,?,?,?,?)""",
        ("2026-10-23", "600000", prediction_service._MODEL_VERSION, anchor, 10.0, "{}", "{}"),
    )
    conn.commit()


def _case(case_id):
    bundle = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
    return next(case for case in bundle["cases"] if case["id"].startswith(case_id))


def test_i01_target_maturity_boundary_is_pending_then_labels_exact_bar(sample_db):
    case = _case("I01")
    _insert_sample(sample_db)
    target = {"date": case["target_bar_at"].replace("T", " ")[:19], "close": case["actual_close"]}
    before = dt.datetime.fromisoformat(case["review_at_before_maturity"])
    exact = dt.datetime.fromisoformat(case["target_bar_at"])

    prediction_service._label_mature_samples(
        "600000", "2026-10-23", [target], before.replace(tzinfo=TZ), received_at=before.isoformat(),
    )
    row = sample_db.execute("SELECT labels_json,label_status_json FROM intraday_prediction_sample").fetchone()
    assert json.loads(row["labels_json"]) == {}
    status_before = json.loads(row["label_status_json"])["5"]
    assert status_before["state"] == case["expected"]["before"]
    assert status_before.get("stage_state") == "not_triggered"
    assert status_before.get("reason_code") == "target_not_mature"

    prediction_service._label_mature_samples(
        "600000", "2026-10-23", [target], exact, received_at=case["review_at_mature"],
    )
    row = sample_db.execute("SELECT labels_json,label_status_json FROM intraday_prediction_sample").fetchone()
    assert json.loads(row["labels_json"])["5"] == pytest.approx(0.2)
    status_after = json.loads(row["label_status_json"])["5"]
    assert status_after["state"] == "matured"
    assert status_after["target_at"] == case["target_bar_at"].replace("T", " ")[:19]


def test_i02_missing_exact_target_is_insufficient_and_never_rolls_forward(sample_db):
    case = _case("I02")
    _insert_sample(sample_db)
    later = {"date": case["available_bars"][0].replace("T", " ")[:19], "close": 10.08}
    through = dt.datetime.fromisoformat("2026-10-23T10:45:00+08:00")
    prediction_service._label_mature_samples(
        "600000", "2026-10-23", [later], through,
        observed_through_at=through, received_at=through.isoformat(),
    )
    row = sample_db.execute("SELECT labels_json,label_status_json FROM intraday_prediction_sample").fetchone()
    assert json.loads(row["labels_json"]) == {}
    result = json.loads(row["label_status_json"])["5"]
    assert result["state"] == "source_incomplete"
    assert result["target_at"] == case["target_bar_at"].replace("T", " ")[:19]
    assert result.get("stage_state") == "data_insufficient"
    assert result.get("reason_code") == "target_bar_missing"


def _minimal_collect_mocks(monkeypatch, sample_db, model_status, horizons=None):
    record = {"date": "2026-10-23 14:55:00", "open": 10.0, "high": 10.1,
              "low": 9.9, "close": 10.0, "volume": 100}
    monkeypatch.setattr(prediction_service, "_feature_vector", lambda *args: {"fixture": 1.0})
    monkeypatch.setattr(prediction_service, "_audit_bars", lambda *args: ("a" * 64, dt.datetime(2026, 10, 23, 14, 55, tzinfo=TZ)))
    monkeypatch.setattr(prediction_service, "_source_provenance", lambda *args: {})
    monkeypatch.setattr(prediction_service, "_completeness_metadata", lambda *args: (None, "unknown", None))
    monkeypatch.setattr(prediction_service, "_label_mature_samples", lambda *args, **kwargs: 0)
    monkeypatch.setattr(prediction_service, "current_model_hash", lambda: "c" * 64)
    monkeypatch.setattr(prediction_service, "current_model_identity", lambda: "fixture-model-v1")
    monkeypatch.setattr(journal, "frozen_snapshot", lambda *args: None)
    monkeypatch.setattr(prediction_service, "status", lambda *args: {"horizons": {}, "sample_count": 0})
    estimate = {"model_status": model_status, "prediction_available": bool(horizons), "horizons": horizons or {},
                "anchor_price": 10.0, "model_version": "fixture-model-v1"}
    monkeypatch.setattr(prediction_service, "predict", lambda *args, **kwargs: dict(estimate))
    return [record]


def test_i07_session_clock_stale_data_and_unavailable_model_are_distinct(sample_db, monkeypatch, tmp_path):
    case = _case("I07")
    lunch = dt.datetime.fromisoformat(case["lunch_anchor_at"])
    close = dt.datetime.fromisoformat(case["close_anchor_at"])
    assert calibrated_model.target_at(lunch, case["lunch_horizon_minutes"]) == dt.datetime.fromisoformat(case["expected_lunch_target_at"])
    assert calibrated_model.target_at(close, case["close_horizon_minutes"]) is None

    # Service-stage mapping is mocked at the model boundary; no provider clock semantics are asserted.
    records = _minimal_collect_mocks(monkeypatch, sample_db, "outside_session",
                                     {"5": {"state": "outside_session", "target_at": None}})
    closed = prediction_service.collect_and_label("600000", records, case["close_anchor_at"],
        now=close, allow_forecast=True)
    assert closed.get("stage_state") == "session_refused"
    assert closed.get("reason_code") == "target_outside_session"

    stale_input = {"model_status": "stale_anchor", "prediction_available": False, "horizons": {}}
    monkeypatch.setattr(prediction_service, "predict", lambda *args, **kwargs: dict(stale_input))
    stale = prediction_service.collect_and_label("600000", records, case["stale_anchor"]["anchor_at"],
        now=dt.datetime.fromisoformat(case["stale_anchor"]["now"]), allow_forecast=True)
    assert stale.get("stage_state") == "data_stale"
    assert stale.get("reason_code") == "forecast_anchor_stale"

    unavailable_input = {"model_status": "model_unavailable", "prediction_available": False, "horizons": {}}
    monkeypatch.setattr(prediction_service, "predict", lambda *args, **kwargs: dict(unavailable_input))
    unavailable = prediction_service.collect_and_label("600000", records, case["stale_anchor"]["anchor_at"],
        now=dt.datetime.fromisoformat(case["stale_anchor"]["anchor_at"]), allow_forecast=True)
    assert unavailable.get("stage_state") == "prediction_unavailable"
    assert unavailable.get("reason_code") == "model_artifact_unavailable"


def test_i08_save_and_write_failure_return_distinct_durable_states(sample_db, monkeypatch):
    case = _case("I08")
    payload = {
        "code": "600000", "anchor_bar_at": "2026-10-23 10:35:00", "anchor_price": 10.0,
        "as_of": "2026-10-23T10:35:12+08:00", "data_source": "fixture",
        "model_version": "fixture-model-v1", "predictions": {"5": {"price": 10.01, "change_pct": 0.1}},
    }
    saved = journal.save_snapshot(payload)
    assert saved["saved"] is True
    assert saved.get("stage_state") == case["expected"]["stage_state_success"]
    assert saved.get("reason_code") == case["expected"]["reason_code_success"]
    assert sample_db.execute("SELECT id FROM intraday_forecast_snapshot").fetchone()["id"] == saved["id"]

    class FailingConnection:
        def execute(self, *_args, **_kwargs):
            raise sqlite3.OperationalError("fixture injected before commit")

    monkeypatch.setattr(journal, "get_conn", lambda: FailingConnection())
    failed = journal.save_snapshot({**payload, "anchor_bar_at": "2026-10-23 10:40:00"})
    assert failed["saved"] is False
    assert failed.get("stage_state") == case["expected"]["stage_state_failure"]
    assert failed.get("reason_code") == case["expected"]["reason_code_failure"]
    assert sample_db.execute("SELECT COUNT(*) FROM intraday_forecast_snapshot").fetchone()[0] == 1
