import datetime as dt
import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from analysis import intraday_calibrated_model as model
from analysis.intraday_entry_review import analyze_intraday_entry
from data_store.connection import get_conn, reset_for_testing
from data_store.prediction_input_ref import get_run
from webui.services import intraday_forecast_journal as journal
from webui.services import intraday_prediction_service as service


def records():
    rows = []
    for day in ("2026-10-14", "2026-10-15", "2026-10-16", "2026-10-19", "2026-10-20"):
        for i, minute in enumerate(model.SLOT_MINUTES):
            close = 10 + .003 * i + .01 * np.sin(i)
            rows.append({"date": f"{day} {minute//60:02}:{minute%60:02}:00", "open": close - .005,
                         "close": close, "high": close + .02, "low": close - .02, "volume": 1000 + 10 * i})
    return rows


def constant_forest(value):
    return {"outputs": len(value), "trees": [{"feature": [-2], "left": [-1], "right": [-1], "threshold": [-2.], "value": [value]}]}


@pytest.fixture
def artifact(tmp_path, monkeypatch):
    path = tmp_path / "model.json"
    head = {"classifier": constant_forest([.2, .2, .6]), "regressor": constant_forest([.04]),
            "probability_mix": 1, "prior": [.3, .4, .3], "return_shrinkage": 1,
            "interval_radius": [.3], "volatility_edges": [], "direction_cutoff": .55,
            "approved_by_exchange": {"sh": True, "sz": False}, "direction_approved_by_exchange": {"sh": True},
            "point_approved_by_exchange": {"sh": True}, "interval_approved_by_exchange": {"sh": True},
            "test_by_exchange": {"sh": {"mae_pp": .12}}}
    obj = {"model_version": model.VERSION, "feature_version": model.FEATURE_VERSION, "features": list(model.FEATURES),
           "evaluation_through": "2026-10-19", "domain": {"lower": [-30]*len(model.FEATURES), "upper": [30]*len(model.FEATURES)},
           "validation_summary": {"type": "test_fixture"}, "horizons": {"5": head}}
    path.write_text(json.dumps(obj), encoding="utf-8")
    monkeypatch.setenv("LUMO_INTRADAY_MODEL_PATH", str(path))
    return obj


@pytest.fixture
def database(tmp_path, monkeypatch):
    reset_for_testing()
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "journal.sqlite"))
    yield get_conn()
    reset_for_testing()


def test_features_cannot_change_when_future_prices_or_volume_change():
    raw = records()
    anchor = "2026-10-20 10:35:00"
    prefix = [row for row in raw if row["date"] <= anchor]
    full = model.feature_frame(raw, "600000")
    before = model.feature_frame(prefix, "600000")
    pd.testing.assert_series_equal(full.loc[full.date == anchor, list(model.FEATURES)].iloc[0], before[list(model.FEATURES)].iloc[-1])
    for row in raw:
        if row["date"] > anchor:
            for key in ("open", "high", "low", "close"):
                row[key] *= 8
            row["volume"] *= 100
    mutated = model.feature_frame(raw, "600000")
    np.testing.assert_allclose(mutated.loc[mutated.date == anchor, list(model.FEATURES)], before[list(model.FEATURES)].tail(1))


def test_target_skips_lunch_and_does_not_cross_close():
    anchor = dt.datetime.fromisoformat("2026-10-20T11:30:00+08:00")
    assert model.target_at(anchor, 5).strftime("%H:%M") == "13:05"
    assert model.target_at(anchor, 15).strftime("%H:%M") == "13:15"
    assert model.target_at(anchor.replace(hour=14, minute=55), 15) is None


def test_known_endpoint_and_unknown_timestamp_have_distinct_completion_times():
    now = dt.datetime.fromisoformat("2026-10-20T10:35:15+08:00")
    end = analyze_intraday_entry(records(), now=now, context={"bar_timestamp_convention": "end"})
    unknown = analyze_intraday_entry(records(), now=now)
    assert end["latest_bar_at"] == "2026-10-20 10:35:00"
    assert unknown["latest_bar_at"] == "2026-10-20 10:30:00"


def test_separate_probabilities_scope_and_freshness(artifact):
    now = dt.datetime.fromisoformat("2026-10-20T10:35:15+08:00")
    result = model.predict("600000", records(), "2026-10-20 10:35:00", now=now)
    assert result["prediction_available"]
    assert result["model_sha256"] == hashlib.sha256(model.artifact_path().read_bytes()).hexdigest()
    assert result["feature_version"] == model.FEATURE_VERSION
    p = result["horizons"]["5"]["probability"]
    assert p == {"down": .2, "neutral": .2, "up": .6}
    assert sum(p.values()) == pytest.approx(1)
    assert model.predict("000001", records(), "2026-10-20 10:35:00", now=now)["horizons"]["5"]["state"] == "validation_failed"
    assert not model.predict("300001", records(), "2026-10-20 10:35:00", now=now)["prediction_available"]
    assert model.predict("600000", records(), "2026-10-20 10:30:00", now=now)["model_status"] == "stale_anchor"
    old = dt.datetime.fromisoformat("2026-10-19T10:35:15+08:00")
    assert model.predict("600000", records(), "2026-10-19 10:35:00", now=old)["model_status"] == "historical_anchor"


def test_model_snapshot_keeps_hash_and_identity_after_file_replacement(artifact):
    path = model.artifact_path()
    snapshot = model.load_model_snapshot()
    assert snapshot is not None
    updated = {**artifact, "artifact_id": "replacement"}
    path.write_text(json.dumps(updated), encoding="utf-8")
    now = dt.datetime.fromisoformat("2026-10-20T10:35:15+08:00")
    anchor = "2026-10-20 10:35:00"

    first = model.predict("600000", records(), anchor, now=now, model_snapshot=snapshot)
    second = model.predict("600000", records(), anchor, now=now)
    assert first["model_version"] == snapshot["artifact_id"]
    assert first["model_sha256"] == snapshot["sha256"]
    assert second["model_version"] == "replacement"
    assert second["model_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert second["model_sha256"] != first["model_sha256"]


def test_live_collection_links_saved_forecast_to_run(database, artifact):
    now = dt.datetime.fromisoformat("2026-10-20T10:35:15+08:00")
    anchor = "2026-10-20 10:35:00"
    raw = [row for row in records() if row["date"] <= anchor]
    metadata = {"source": "sina", "data_received_at": now.isoformat(), "source_contract_version": "sina-kline-v1"}
    result = service.collect_and_label("600000", raw, anchor, now=now, input_metadata=metadata)

    assert result["snapshot"]["saved"]
    run_id = result["prediction_run"]["run_id"]
    run = get_run(run_id, conn=database)
    snapshot, = journal.list_day("2026-10-20")
    forecast = snapshot["predictions"]["5"]
    assert forecast["run_id"] == run_id
    assert forecast["input_batch_sha256"] == run["input_batch_sha256"]
    assert forecast["model_sha256"] == run["model_sha256"] == snapshot["model_sha256"]
    assert snapshot["input_source"] == "sina"
    assert snapshot["input_received_at"] == now.isoformat()
    assert run["source_contract_version"] == "sina-kline-v1"
    assert run["horizon_plan"]["5"]["state"] == "pending"

    stale = service.collect_and_label("600000", raw, anchor, now=now, input_metadata={**metadata, "data_stale": True})
    assert "prediction_run" not in stale
    assert database.execute("SELECT COUNT(*) FROM intraday_prediction_input_ref").fetchone()[0] == 1


def save_modern(direction="uncertain"):
    return journal.save_snapshot({"code": "600000", "anchor_bar_at": "2026-10-20 10:35:00", "anchor_price": 10,
                                  "direction": "多周期模型估计", "model_version": model.VERSION,
                                  "predictions": {"5": {"price": 10.01, "change_pct": .1, "direction": direction,
                                    "target_at": "2026-10-20T10:40:00+08:00", "neutral_band_pct": .03,
                                    "probability": {"down": .2, "neutral": .2, "up": .6}, "interval_80_pct": [-.2, .4]}}})


def test_journal_preserves_version_probabilities_and_idempotence(database):
    assert save_modern()["saved"]
    assert save_modern()["duplicate"]
    row = journal.list_day("2026-10-20")[0]
    assert row["model_version"] == model.VERSION
    assert row["predictions"]["5"]["probability"]["up"] == .6


def test_postfacto_and_future_bars_never_count_as_forecast_accuracy(database):
    save_modern("up")
    actual = {"600000": [{"date": "2026-10-20 10:40:00", "close": 10.02}]}
    database.execute("UPDATE intraday_forecast_snapshot SET created_at='2026-10-20T10:45:00+08:00'")
    now = dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00")
    assert journal.review_day("2026-10-20", actual, now=now)["snapshots"][0]["evaluation"]["5"]["status"] == "not_forward_prediction"
    database.execute("UPDATE intraday_forecast_snapshot SET created_at='2026-10-20T10:35:15+08:00'")
    now = now.replace(minute=39)
    assert journal.review_day("2026-10-20", actual, now=now)["summary_by_horizon"]["5"]["scored"] == 0
    result = journal.review_day("2026-10-20", actual, now=now.replace(minute=46))
    assert result["summary_by_horizon"]["5"]["direction_hit_rate_pct"] == 100


def test_abstention_still_scores_price_and_probability_without_faking_direction(database):
    save_modern()
    database.execute("UPDATE intraday_forecast_snapshot SET created_at='2026-10-20T10:35:15+08:00'")
    actual = {"600000": [{"date": "2026-10-20 10:40:00", "close": 10.02}]}
    value = journal.review_day("2026-10-20", actual, now=dt.datetime.fromisoformat("2026-10-20T10:46:00+08:00"))["summary_by_horizon"]["5"]
    assert value["scored"] == 1 and value["direction_scored"] == 0
    assert value["direction_hit_rate_pct"] is None
    assert value["multiclass_brier"] == pytest.approx(.24)
    assert value["mean_absolute_error_pp"] == pytest.approx(.1)


def test_missing_bar_does_not_shift_five_minute_label_to_later_bar(database):
    raw = records()
    anchor = "2026-10-20 10:35:00"
    service.collect_and_label("600000", [row for row in raw if row["date"] <= anchor], anchor, allow_forecast=False)
    missing = [row for row in raw if row["date"] != "2026-10-20 10:40:00"]
    service._label_mature_samples("600000", "2026-10-20", missing, dt.datetime.fromisoformat("2026-10-20T11:00:00+08:00"))
    row = database.execute("SELECT labels_json FROM intraday_prediction_sample WHERE anchor_bar_at=?", (anchor,)).fetchone()
    labels = json.loads(row[0])
    assert "5" not in labels and "15" in labels


def save_legacy_snapshot(code, anchor, horizon):
    return journal.save_snapshot({
        "code": code,
        "anchor_bar_at": anchor,
        "anchor_price": 10,
        "direction": "up",
        "model_version": "five-minute-drift-v4",
        "predictions": {str(horizon): {"price": 10.1, "change_pct": 1.0, "neutral_band_pct": 0.03}},
    })


def test_legacy_replay_uses_fixed_clock_when_planned_lunch_bar_is_missing(database):
    rows = [
        ("600001", "2026-10-20 11:20:00", 15, "2026-10-20 13:10:00"),
        ("600002", "2026-10-20 11:30:00", 5, "2026-10-20 13:10:00"),
        ("600003", "2026-10-20 11:30:00", 15, "2026-10-20 13:20:00"),
    ]
    bars = {}
    for code, anchor, horizon, later_bar in rows:
        save_legacy_snapshot(code, anchor, horizon)
        database.execute("UPDATE intraday_forecast_snapshot SET created_at=? WHERE code=?",
                         (f"{anchor[:10]}T{anchor[11:]}+08:00", code))
        bars[code] = [{"date": anchor, "close": 10.0}, {"date": later_bar, "close": 10.2}]

    result = journal.review_day("2026-10-20", bars,
                                now=dt.datetime.fromisoformat("2026-10-20T13:30:00+08:00"))
    by_code = {row["code"]: row["evaluation"] for row in result["snapshots"]}
    expected = {"600001": ("15", "13:05"), "600002": ("5", "13:05"), "600003": ("15", "13:15")}
    for code, (horizon, target_time) in expected.items():
        value = by_code[code][horizon]
        assert value["status"] == "source_incomplete"
        assert value["target_at"].endswith(target_time + ":00")
        assert value["target_rule_version"] == "fixed-session-slots-v1"
    assert result["summary_by_horizon"]["5"]["scored"] == 0
    assert result["summary_by_horizon"]["15"]["scored"] == 0


def test_legacy_replay_scores_exact_1305_bar_and_does_not_use_later_bar(database):
    save_legacy_snapshot("600004", "2026-10-20 11:30:00", 5)
    database.execute("UPDATE intraday_forecast_snapshot SET created_at='2026-10-20T11:29:00+08:00'")
    result = journal.review_day("2026-10-20", {"600004": [
        {"date": "2026-10-20 11:30:00", "close": 10.0},
        {"date": "2026-10-20 13:05:00", "close": 10.2},
        {"date": "2026-10-20 13:10:00", "close": 10.3},
    ]}, now=dt.datetime.fromisoformat("2026-10-20T13:20:00+08:00"))
    evaluation = result["snapshots"][0]["evaluation"]["5"]
    assert evaluation["status"] == "scored"
    assert evaluation["actual_at"] == "2026-10-20 13:05:00"
    assert evaluation["target_rule_version"] == "fixed-session-slots-v1"


def test_legacy_replay_archives_a_superseded_wrong_target_score(database):
    save_legacy_snapshot("600005", "2026-10-20 11:30:00", 5)
    database.execute("UPDATE intraday_forecast_snapshot SET created_at='2026-10-20T11:29:00+08:00', evaluation_json=?",
                     (json.dumps({"5": {"status": "scored", "actual_at": "2026-10-20 13:10:00",
                                        "actual_price": 10.2, "target_rule_version": "legacy-observed-afternoon-start-v0"}}),))
    base_bars = {"600005": [
        {"date": "2026-10-20 11:30:00", "close": 10.0},
        {"date": "2026-10-20 13:10:00", "close": 10.2},
    ]}
    first = journal.review_day("2026-10-20", base_bars,
                               now=dt.datetime.fromisoformat("2026-10-20T13:20:00+08:00"))
    missing = first["snapshots"][0]["evaluation"]["5"]
    assert missing["status"] == "source_incomplete"
    assert missing["superseded_evaluations"][0]["actual_at"] == "2026-10-20 13:10:00"

    complete_bars = {"600005": base_bars["600005"] + [{"date": "2026-10-20 13:05:00", "close": 10.1}]}
    second = journal.review_day("2026-10-20", complete_bars,
                                now=dt.datetime.fromisoformat("2026-10-20T13:20:00+08:00"))
    corrected = second["snapshots"][0]["evaluation"]["5"]
    assert corrected["status"] == "scored"
    assert corrected["actual_at"] == "2026-10-20 13:05:00"
    assert corrected["superseded_evaluations"][0]["actual_at"] == "2026-10-20 13:10:00"


def test_legacy_replay_never_advances_after_market_close():
    anchor = dt.datetime.fromisoformat("2026-10-20T14:55:00+08:00")
    assert journal._advance_trading_bars(anchor, 15, []) is None


def test_probability_only_forecast_is_not_a_fake_zero_price(database):
    save_modern()
    row = journal.list_day("2026-10-20")[0]
    forecast = row["predictions"]["5"]
    forecast.update({"point_available": False, "price": None, "change_pct": None})
    database.execute("DELETE FROM intraday_forecast_snapshot")
    journal.save_snapshot({"code": "600000", "anchor_bar_at": row["anchor_bar_at"], "anchor_price": 10,
                           "direction": "多周期模型估计", "model_version": model.VERSION, "predictions": {"5": forecast}})
    database.execute("UPDATE intraday_forecast_snapshot SET created_at='2026-10-20T10:35:15+08:00'")
    result = journal.review_day("2026-10-20", {"600000": [{"date": "2026-10-20 10:40:00", "close": 10.02}]},
                                now=dt.datetime.fromisoformat("2026-10-20T10:45:00+08:00"))
    value = result["summary_by_horizon"]["5"]
    assert value["multiclass_brier"] is not None
    assert value["mean_absolute_error_pp"] is None and value["price_scored"] == 0
    assert result["snapshots"][0]["predictions"]["5"]["price"] is None


def test_snapshot_persists_actual_input_receipt_provenance(database):
    saved = journal.save_snapshot({
        "code": "600006",
        "anchor_bar_at": "2026-10-20 10:35:00",
        "anchor_price": 10.0,
        "direction": "unknown",
        "model_version": model.VERSION,
        "as_of": "2026-10-20T10:35:20+08:00",
        "predictions": {"5": {"point_available": False, "price": None, "change_pct": None,
                                "probability": {"down": .2, "neutral": .6, "up": .2},
                                "direction": "neutral", "target_at": "2026-10-20 10:40:00"}},
        "input_provenance": {
            "source": "sina",
            "data_received_at": "2026-10-20T10:35:12+00:00",
            "payload_hash": "a" * 64,
            "status": "observed",
            "source_contract_version": "sina-kline-v1",
        },
    })
    row = journal.frozen_snapshot("600006", "2026-10-20 10:35:00", model.VERSION)
    assert saved["saved"] is True
    assert row["input_source"] == "sina"
    assert row["input_received_at"] == "2026-10-20T10:35:12+00:00"
    assert row["feature_cutoff_at"] == "2026-10-20 10:35:00+08:00"
    assert row["input_payload_hash"] == "a" * 64
    assert row["input_provenance_status"] == "observed"
