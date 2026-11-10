"""R5 regression checks for diagnostic versus confirmatory intraday scores."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

import pytest

from webui.services import intraday_data_provenance as provenance
from webui.services import intraday_forecast_journal as journal
from webui.services import intraday_prediction_service as prediction_service


@pytest.fixture
def isolated_journal(monkeypatch):
    lab_tmp = Path(__file__).resolve().parents[1] / "lab_tmp" / "r5_intraday_admission_20261022"
    for name in ("config", "data", "results", "logs", "models"):
        (lab_tmp / name).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("KRONOS_USER_DIR", str(lab_tmp))
    monkeypatch.setenv("KRONOS_CONFIG_DIR", str(lab_tmp / "config"))
    monkeypatch.setenv("KRONOS_DATA_DIR", str(lab_tmp / "data"))
    monkeypatch.setenv("KRONOS_RESULTS_DIR", str(lab_tmp / "results"))
    monkeypatch.setenv("KRONOS_LOGS_DIR", str(lab_tmp / "logs"))
    monkeypatch.setenv("KRONOS_MODELS_DIR", str(lab_tmp / "models"))
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(lab_tmp / "intraday_test.sqlite"))
    monkeypatch.setenv("TUSHARE_TOKEN", "")

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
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
    monkeypatch.setattr(journal, "get_conn", lambda: conn)
    yield conn
    conn.close()


def _prediction(receipt_origin=None) -> dict:
    item = {
        "target_at": "2026-10-20 10:40:00+08:00",
        "target_time_basis": "next_trading_slot",
        "direction": "up",
        "price": 10.01,
        "change_pct": 0.1,
        "point_available": True,
        "neutral_band_pct": 0.05,
        "probability": {"down": 0.2, "neutral": 0.2, "up": 0.6},
        "forecast_source_available_at": "2026-10-20T10:35:10+08:00",
        "forecast_source_available_at_origin": "collection_event",
        "forecast_source_revision": "forecast-fixture-r1",
        "forecast_source_content_sha256": "d" * 64,
        "trust_policy_version": provenance.TRUST_POLICY_VERSION,
    }
    if receipt_origin is not None:
        item["forecast_received_at_origin"] = receipt_origin
    return {"5": item}


def _insert_snapshot(conn, *, source="unknown", received_at=None, as_of="2026-10-20T10:35:15+08:00",
                     created_at="2026-10-20T10:35:15+08:00", hashes=False, evaluation=None,
                     received_origin=None) -> str:
    predictions = json.dumps(_prediction(received_origin), ensure_ascii=False, separators=(",", ":"))
    conn.execute(
        """INSERT INTO intraday_forecast_snapshot
           (trade_date,code,anchor_bar_at,as_of,anchor_price,direction,predictions_json,
            model_version,created_at,evaluation_json,data_source,received_at,input_sha256,
            feature_sha256,model_sha256,observed_through_at,watermark_state)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            "2026-10-20", "600000", "2026-10-20 10:35:00", as_of, 10.0, "up", predictions,
            "mainboard-calibrated-fixture", created_at,
            json.dumps(evaluation, separators=(",", ":")) if evaluation is not None else None,
            source, received_at, "a" * 64 if hashes else None, "b" * 64 if hashes else None,
            "c" * 64 if hashes else None, "2026-10-20 10:35:00+08:00", "unknown",
        ),
    )
    return predictions


def _bars(*, proven=False, received_origin="collection_event", complete=False,
          completeness_source="trusted-fixture", completeness_code="600000", completeness_version="v1",
          complete_through="2026-10-20T10:40:30+08:00", completeness_received=None, data_version=None,
          source_available_at="2026-10-20T10:40:12+08:00"):
    bar = {"date": "2026-10-20 10:40:00", "close": 10.02}
    if proven:
        bar.update({
            "_data_source": "trusted-fixture",
            "_received_at": "2026-10-20T10:40:12+08:00",
            "_received_at_origin": received_origin,
            "_bar_timestamp_convention": "end",
            "_source_available_at": source_available_at,
            "_source_available_at_origin": "collection_event",
            "_source_revision": "bar-fixture-r1",
            "_source_content_sha256": "e" * 64,
        })
    if complete:
        bar.update({
            "_watermark_state": "complete_verified",
            "_complete_through_at": complete_through,
            "_completeness_evidence": "fixture-watermark",
            "_completeness_source": completeness_source,
            "_completeness_code": completeness_code,
            "_completeness_version": completeness_version,
            "_completeness_received_at": completeness_received or "2026-10-20T10:40:12+08:00",
            "_completeness_received_at_origin": "collection_event",
        })
    if data_version is not None:
        bar["_data_version"] = data_version
    return {"600000": [bar]}


def _trust_fixture(monkeypatch):
    monkeypatch.setattr(provenance, "TRUSTED_BAR_TIMESTAMP_BASIS", {"trusted-fixture": "end"})
    monkeypatch.setattr(provenance, "TRUSTED_COMPLETENESS_SOURCES", frozenset({"trusted-fixture"}))


def test_unproven_target_price_stays_diagnostic_and_old_snapshot_is_not_rewritten(isolated_journal):
    conn = isolated_journal
    old_evaluation = {
        "5": {
            "status": "scored", "maturity_state": "matured",
            "actual_at": "2026-10-20 10:40:00", "actual_price": 10.02,
            "actual_bar": {"date": "2026-10-20 10:40:00", "close": 10.02},
            "actual_change_pct": 0.2,
        }
    }
    original_predictions = _insert_snapshot(conn, evaluation=old_evaluation)

    result = journal.review_day(
        "2026-10-20", _bars(), now=dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00")
    )

    horizon = result["summary_by_horizon"]["5"]
    evaluation = result["snapshots"][0]["evaluation"]["5"]
    assert horizon["scored"] == 1 and horizon["probability_scored"] == 1
    assert horizon["metric_scope"] == "diagnostic_only"
    assert horizon["confirmatory"]["scored"] == 0
    assert horizon["confirmatory"]["probability_scored"] == 0
    assert horizon["confirmatory"]["exclusion_reasons"]["forecast_source_unknown"] == 1
    assert "forecast_receipt_missing" in evaluation["confirmatory_admission"]["reasons"]
    assert "target_bar_time_basis_unverified" in evaluation["confirmatory_admission"]["reasons"]
    assert evaluation["status"] == "scored" and evaluation["score_scope"] == "diagnostic"

    row = conn.execute(
        "SELECT predictions_json,received_at,created_at FROM intraday_forecast_snapshot"
    ).fetchone()
    assert row["predictions_json"] == original_predictions
    assert row["received_at"] is None
    assert row["created_at"] == "2026-10-20T10:35:15+08:00"
    saved = json.loads(row["predictions_json"])
    assert saved["5"]["target_at"] == "2026-10-20 10:40:00+08:00"


def test_proven_receipt_and_timestamp_basis_enter_confirmatory_scores(isolated_journal, monkeypatch):
    _trust_fixture(monkeypatch)
    conn = isolated_journal
    _insert_snapshot(
        conn,
        source="trusted-fixture",
        received_at="2026-10-20T10:35:10+08:00",
        received_origin="source_reported",
        as_of="2026-10-20T10:35:12+08:00",
        created_at="2026-10-20T10:35:15+08:00",
        hashes=True,
    )

    result = journal.review_day(
        "2026-10-20", _bars(proven=True), now=dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00")
    )

    horizon = result["summary_by_horizon"]["5"]
    evaluation = result["snapshots"][0]["evaluation"]["5"]
    assert evaluation["confirmatory_admission"]["eligible"] is False
    assert "target_completeness_watermark_missing" in evaluation["confirmatory_admission"]["reasons"]
    assert horizon["scored"] == 1 and horizon["confirmatory"]["scored"] == 0


def test_complete_matching_target_watermark_enters_confirmatory_scores(isolated_journal, monkeypatch):
    _trust_fixture(monkeypatch)
    conn = isolated_journal
    original_predictions = _insert_snapshot(
        conn, source="trusted-fixture", received_at="2026-10-20T10:35:10+08:00",
        received_origin="source_reported", as_of="2026-10-20T10:35:12+08:00",
        created_at="2026-10-20T10:35:15+08:00", hashes=True,
    )

    result = journal.review_day(
        "2026-10-20", _bars(proven=True, complete=True), now=dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00")
    )

    horizon = result["summary_by_horizon"]["5"]
    evaluation = result["snapshots"][0]["evaluation"]["5"]
    assert evaluation["confirmatory_admission"]["eligible"] is True
    assert evaluation["confirmatory_admission"]["reasons"] == []
    assert horizon["confirmatory"]["scored"] == 1
    assert horizon["confirmatory"]["probability_scored"] == 1
    assert horizon["confirmatory"]["multiclass_brier"] == pytest.approx(0.24)
    assert horizon["confirmatory"]["exclusion_reasons"] == {}
    assert conn.execute("SELECT predictions_json FROM intraday_forecast_snapshot").fetchone()[0] == original_predictions


@pytest.mark.parametrize(
    ("bar_overrides", "reason"),
    [
        ({"completeness_source": "untrusted-fixture"}, "target_completeness_untrusted"),
        ({"completeness_code": "600001"}, "target_completeness_security_mismatch"),
        ({"completeness_version": "v2", "data_version": "v1"}, "target_completeness_version_mismatch"),
        ({"complete_through": "2026-10-20T10:39:59+08:00"}, "target_completeness_before_target"),
        ({"complete_through": "2026-10-20T10:46:30+08:00"}, "target_completeness_after_review_cutoff"),
        ({"completeness_received": "2026-10-20T10:46:30+08:00"}, "target_completeness_receipt_after_review_cutoff"),
        ({"source_available_at": "2026-10-20T10:46:30+08:00"}, "target_source_available_at_after_review_cutoff"),
    ],
)
def test_incomplete_or_mismatched_target_watermark_is_excluded(isolated_journal, monkeypatch, bar_overrides, reason):
    _trust_fixture(monkeypatch)
    conn = isolated_journal
    _insert_snapshot(
        conn, source="trusted-fixture", received_at="2026-10-20T10:35:10+08:00",
        received_origin="source_reported", as_of="2026-10-20T10:35:12+08:00",
        created_at="2026-10-20T10:35:15+08:00", hashes=True,
    )
    result = journal.review_day(
        "2026-10-20", _bars(proven=True, complete=True, **bar_overrides),
        now=dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00"),
    )

    evaluation = result["snapshots"][0]["evaluation"]["5"]
    assert evaluation["confirmatory_admission"]["eligible"] is False
    assert reason in evaluation["confirmatory_admission"]["reasons"]
    assert result["summary_by_horizon"]["5"]["confirmatory"]["scored"] == 0


def test_equal_receipt_without_origin_is_unknown_not_admitted(isolated_journal, monkeypatch):
    _trust_fixture(monkeypatch)
    conn = isolated_journal
    same_time = "2026-10-20T10:35:15+08:00"
    _insert_snapshot(conn, source="trusted-fixture", received_at=same_time, as_of=same_time,
                     created_at=same_time, hashes=True)

    result = journal.review_day(
        "2026-10-20", _bars(proven=True), now=dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00")
    )

    horizon = result["summary_by_horizon"]["5"]
    reasons = result["snapshots"][0]["evaluation"]["5"]["confirmatory_admission"]["reasons"]
    assert horizon["scored"] == 1
    assert horizon["confirmatory"]["scored"] == 0
    assert "forecast_receipt_origin_unknown" in reasons


def test_equal_collection_receipt_can_be_admitted_with_explicit_origin(isolated_journal, monkeypatch):
    _trust_fixture(monkeypatch)
    conn = isolated_journal
    same_time = "2026-10-20T10:35:15+08:00"
    _insert_snapshot(conn, source="trusted-fixture", received_at=same_time, as_of=same_time,
                     created_at=same_time, hashes=True, received_origin="collection_event")

    result = journal.review_day(
        "2026-10-20", _bars(proven=True, complete=True), now=dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00")
    )

    evaluation = result["snapshots"][0]["evaluation"]["5"]
    assert evaluation["confirmatory_admission"]["eligible"] is True
    assert evaluation["confirmatory_admission"]["evidence"]["forecast_received_at_origin"] == "collection_event"
    assert result["summary_by_horizon"]["5"]["confirmatory"]["scored"] == 1


def test_local_fallback_forecast_receipt_is_excluded(isolated_journal, monkeypatch):
    _trust_fixture(monkeypatch)
    conn = isolated_journal
    _insert_snapshot(
        conn, source="trusted-fixture", received_at="2026-10-20T10:35:10+08:00",
        received_origin="local_fallback", as_of="2026-10-20T10:35:12+08:00",
        created_at="2026-10-20T10:35:15+08:00", hashes=True,
    )

    result = journal.review_day(
        "2026-10-20", _bars(proven=True), now=dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00")
    )

    reasons = result["snapshots"][0]["evaluation"]["5"]["confirmatory_admission"]["reasons"]
    assert "forecast_receipt_local_fallback" in reasons
    assert result["summary_by_horizon"]["5"]["confirmatory"]["scored"] == 0


def test_local_fallback_target_receipt_is_excluded(isolated_journal, monkeypatch):
    _trust_fixture(monkeypatch)
    conn = isolated_journal
    _insert_snapshot(
        conn, source="trusted-fixture", received_at="2026-10-20T10:35:10+08:00",
        received_origin="source_reported", as_of="2026-10-20T10:35:12+08:00",
        created_at="2026-10-20T10:35:15+08:00", hashes=True,
    )

    result = journal.review_day(
        "2026-10-20", _bars(proven=True, received_origin="local_fallback"),
        now=dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00"),
    )

    reasons = result["snapshots"][0]["evaluation"]["5"]["confirmatory_admission"]["reasons"]
    assert "target_receipt_local_fallback" in reasons
    assert result["summary_by_horizon"]["5"]["confirmatory"]["scored"] == 0


def test_repeated_review_keeps_actual_bar_provenance_when_provider_returns_no_rows(isolated_journal, monkeypatch):
    _trust_fixture(monkeypatch)
    conn = isolated_journal
    original_predictions = _insert_snapshot(
        conn, source="trusted-fixture", received_at="2026-10-20T10:35:10+08:00",
        received_origin="source_reported", as_of="2026-10-20T10:35:12+08:00",
        created_at="2026-10-20T10:35:15+08:00", hashes=True,
    )
    snapshot_before = dict(conn.execute(
        "SELECT input_sha256,feature_sha256,model_sha256,predictions_json FROM intraday_forecast_snapshot"
    ).fetchone())
    review_time = dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00")

    first = journal.review_day("2026-10-20", _bars(proven=True, complete=True), now=review_time)
    second = journal.review_day("2026-10-20", {}, now=review_time + dt.timedelta(minutes=1))
    first_eval = first["snapshots"][0]["evaluation"]["5"]
    second_eval = second["snapshots"][0]["evaluation"]["5"]
    saved_bar = second_eval["actual_bar"]

    assert first["summary_by_horizon"]["5"]["confirmatory"]["scored"] == 1
    assert second["summary_by_horizon"]["5"]["confirmatory"]["scored"] == 1
    assert second["summary_by_horizon"]["5"]["confirmatory"]["exclusion_reasons"] == {}
    assert first_eval["actual_bar"] == saved_bar
    assert saved_bar["_data_source"] == "trusted-fixture"
    assert saved_bar["_received_at"] == "2026-10-20T10:40:12+08:00"
    assert saved_bar["_received_at_origin"] == "collection_event"
    assert saved_bar["_bar_timestamp_convention"] == "end"
    assert saved_bar["_watermark_state"] == "complete_verified"
    assert saved_bar["_complete_through_at"] == "2026-10-20T10:40:30+08:00"
    assert saved_bar["_completeness_code"] == "600000"
    assert saved_bar["_completeness_version"] == "v1"
    assert second_eval["data_provenance"]["completeness_evidence"] == "fixture-watermark"
    saved_snapshot = conn.execute(
        "SELECT input_sha256,feature_sha256,model_sha256,predictions_json FROM intraday_forecast_snapshot"
    ).fetchone()
    assert dict(saved_snapshot) == snapshot_before
    assert saved_snapshot["input_sha256"] == "a" * 64
    assert saved_snapshot["feature_sha256"] == "b" * 64
    assert saved_snapshot["model_sha256"] == "c" * 64
    assert saved_snapshot["predictions_json"] == original_predictions


def test_late_completeness_evidence_is_only_admitted_on_later_review(isolated_journal, monkeypatch):
    _trust_fixture(monkeypatch)
    conn = isolated_journal
    _insert_snapshot(
        conn, source="trusted-fixture", received_at="2026-10-20T10:35:10+08:00",
        received_origin="source_reported", as_of="2026-10-20T10:35:12+08:00",
        created_at="2026-10-20T10:35:15+08:00", hashes=True,
    )
    first_bars = _bars(proven=True)
    late_bars = _bars(proven=True, complete=True, completeness_received="2026-10-20T10:46:30+08:00")
    first_at = dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00")
    first = journal.review_day("2026-10-20", first_bars, now=first_at)
    second = journal.review_day("2026-10-20", late_bars, now=first_at + dt.timedelta(minutes=1))
    first_eval = first["snapshots"][0]["evaluation"]["5"]
    second_eval = second["snapshots"][0]["evaluation"]["5"]

    assert first["summary_by_horizon"]["5"]["confirmatory"]["scored"] == 0
    assert first_eval["confirmatory_admission"]["eligible"] is False
    assert "target_completeness_watermark_missing" in first_eval["confirmatory_admission"]["reasons"]
    assert first_eval["reviewed_at"] == first_at.isoformat(timespec="seconds")
    assert second_eval["confirmatory_admission"]["eligible"] is True
    assert second["summary_by_horizon"]["5"]["confirmatory"]["scored"] == 1
    assert second_eval["actual_bar"]["_completeness_received_at"] == "2026-10-20T10:46:30+08:00"
    assert second_eval["confirmatory_admission"]["evidence"]["target_completeness_received_at"] == "2026-10-20T10:46:30+08:00"
    assert second_eval["prior_reviews"][0]["evaluation"]["confirmatory_admission"]["eligible"] is False
    assert second_eval["prior_reviews"][0]["evaluation"]["reviewed_at"] == first_at.isoformat(timespec="seconds")
    assert second_eval["reviewed_at"] == (first_at + dt.timedelta(minutes=1)).isoformat(timespec="seconds")
    assert second_eval["prior_reviews"][0]["evaluation"]["actual_bar"]["close"] == 10.02
    assert second_eval["prior_reviews"][0]["review_evidence_sha256"] != second_eval["review_evidence_sha256"]


def test_revised_target_bar_is_a_new_review_and_keeps_previous_bar_immutable(isolated_journal, monkeypatch):
    _trust_fixture(monkeypatch)
    conn = isolated_journal
    _insert_snapshot(
        conn, source="trusted-fixture", received_at="2026-10-20T10:35:10+08:00",
        received_origin="source_reported", as_of="2026-10-20T10:35:12+08:00",
        created_at="2026-10-20T10:35:15+08:00", hashes=True,
    )
    first_at = dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00")
    first = journal.review_day("2026-10-20", _bars(proven=True, complete=True), now=first_at)
    revised = _bars(proven=True, complete=True, completeness_version="v2", data_version="v2")
    revised["600000"][0].update({
        "close": 10.03,
        "_source_revision": "bar-fixture-r2",
        "_source_content_sha256": "f" * 64,
        "_received_at": "2026-10-20T10:48:00+08:00",
    })
    second = journal.review_day("2026-10-20", revised, now=first_at + dt.timedelta(minutes=3))
    previous, current = first["snapshots"][0]["evaluation"]["5"], second["snapshots"][0]["evaluation"]["5"]

    assert previous["actual_bar"]["close"] == 10.02
    assert current["actual_bar"]["close"] == 10.03
    assert current["actual_bar"]["_source_revision"] == "bar-fixture-r2"
    assert current["prior_reviews"][0]["evaluation"]["actual_bar"]["close"] == 10.02
    assert current["data_provenance"]["observed_bar_content_sha256"] != previous["data_provenance"]["observed_bar_content_sha256"]


def test_received_metadata_distinguishes_source_event_and_unknown():
    now = dt.datetime.fromisoformat("2026-10-22T10:00:00+08:00")
    assert prediction_service._received_metadata("2026-10-22T09:59:58+08:00", now) == (
        "2026-10-22T09:59:58+08:00", "collection_event",
    )
    assert prediction_service._received_metadata(None, now, source_reported_value="2026-10-22T09:59:57+08:00") == (
        "2026-10-22T09:59:57+08:00", "source_reported",
    )
    # Processing time is not evidence of when the source data was received.
    assert prediction_service._received_metadata(None, now) == (None, "unknown")
    assert prediction_service._received_metadata(None, None) == (None, "unknown")


def test_save_snapshot_does_not_fill_missing_received_at_with_save_time(isolated_journal):
    conn = isolated_journal
    journal.save_snapshot({
        "code": "600000",
        "anchor_bar_at": "2026-10-22 10:35:00",
        "anchor_price": 10.0,
        "as_of": "2026-10-22T10:35:12+08:00",
        "data_source": "fixture",
        "model_version": "r5-fixture",
        "predictions": {"5": {"price": 10.01, "change_pct": 0.1}},
    })
    row = conn.execute("SELECT received_at,created_at FROM intraday_forecast_snapshot").fetchone()
    assert row["received_at"] is None
    assert row["created_at"]
