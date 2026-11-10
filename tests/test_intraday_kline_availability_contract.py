"""API contract for current-session closed-bar availability."""

import copy
import datetime as dt
import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def core_module(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    monkeypatch.setenv("KRONOS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KRONOS_DISABLE_QUANT_RADAR_AUTOSAVE", "1")
    sys.modules.pop("webui.core", None)
    module = importlib.import_module("webui.core")
    yield module
    sys.modules.pop("webui.core", None)


def _closed_today_bar():
    return {
        "date": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat() + " 10:00:00",
        "open": 5.90,
        "high": 5.98,
        "low": 5.88,
        "close": 5.95,
        "volume": 12345,
    }


def _stable_legacy_fields(payload):
    """Select existing fields whose values must not depend on the new flag."""
    data = payload["data"]
    prediction = data["prediction_model"]
    action = prediction["action"]
    return {
        "success": payload["success"],
        "data": {
            key: data[key]
            for key in (
                "code",
                "name",
                "industry",
                "signal_type",
                "prediction_available",
                "entry_signal_validated",
                "entry_actionable",
                "pattern_state",
                "forecast_horizon_minutes",
                "industry_market",
                "event_status",
                "event_updated_at",
                "source_errors",
                "event_note",
                "kline_available",
                "kline_source",
                "quote_updated_at",
                "quote_applied",
            )
        },
        "prediction_model": {
            "model_status": prediction["model_status"],
            "prediction_available": prediction["prediction_available"],
            "model_version": prediction["model_version"],
            "sample_count": prediction["sample_count"],
            "labeled_sample_count": prediction["labeled_sample_count"],
            "trade_days": prediction["trade_days"],
            "horizons": prediction["horizons"],
            "action_code": action["code"],
            "action_label": action["label"],
            "action_position_note": action["position_note"],
            "action_resume_criteria": action["resume_criteria"],
        },
    }


def test_current_session_closed_bar_requires_today_online_bar(
    core_module, monkeypatch
):
    fixture_path = (
        Path(__file__).resolve().parent
        / "fixtures"
        / "api_intraday_review_002617.json"
    )
    frozen = json.loads(fixture_path.read_text(encoding="utf-8"))
    frozen_data = frozen["data"]
    assert frozen_data["kline_available"] is True
    assert frozen_data["bar_count"] == 0
    assert frozen_data["prediction_available"] is False

    actual_analyze = core_module.analyze_intraday_entry
    required_date = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()
    fixed_now = dt.datetime.fromisoformat(required_date + "T10:06:00+08:00")
    monkeypatch.setattr(
        core_module,
        "analyze_intraday_entry",
        lambda bars, *, context=None, now=None: actual_analyze(bars, context=context, now=now),
    )
    monkeypatch.setattr(
        core_module,
        "_online_quote_for_analysis",
        lambda code: ({"required_date": required_date}, None),
    )
    monkeypatch.setattr(
        core_module,
        "INTRADAY_REVIEW_SERVICE",
        SimpleNamespace(
            snapshot=lambda code, name="", industry="": {
                "industry": "",
                "industry_market": {},
                "event_status": "refreshing",
                "updated_at": None,
                "source_errors": [],
                "event_note": "fixture context",
                "evidence": [],
            }
        ),
    )
    monkeypatch.setattr(
        core_module,
        "collect_intraday_prediction_sample",
        lambda *args, **kwargs: copy.deepcopy(frozen_data["prediction_model"]),
    )

    def response_for(records):
        monkeypatch.setattr(
            core_module,
            "_get_stock_kline_payload",
            lambda code, period="daily", limit=120, **_kwargs: (
                {"available": True, "records": records, "source": "sina", "name": "露笑科技"},
                None,
            ),
        )
        return core_module._intraday_review_payload("002617", "露笑科技", now=fixed_now)

    zero_payload, zero_error = response_for([])
    one_payload, one_error = response_for([_closed_today_bar()])

    assert zero_payload is None
    assert zero_error and "停止分析预测" in zero_error
    assert one_error is None
    one = one_payload["data"]

    assert one["bar_count"] == 1
    assert one["current_session_closed_bar_available"] is True
    assert one["latest_bar_at"] == required_date + " 10:00:00"
    assert len(one["trend_records"]) == 1
    assert one["kline_provenance"]["source"] == "sina"
    assert one["kline_provenance"]["bar_timestamp_convention"] == "unknown"
    assert one["kline_provenance"]["price_adjustment"] == "unknown"
    assert one["kline_provenance"]["synthetic"] is False

    assert one["kline_available"] is True
    assert one["prediction_available"] is False
    assert one["prediction_model"]["prediction_available"] is False
    assert set(one) == set(frozen_data) | {"current_session_closed_bar_available", "data_as_of", "kline_provenance"}


def test_intraday_review_passes_provider_receipt_to_prediction(core_module, monkeypatch):
    bar = _closed_today_bar()
    payload = {
        "available": True,
        "records": [bar],
        "bar_timestamp_convention": "end",
        "source": "sina",
        "data_received_at": bar["date"].replace(" ", "T") + "+08:00",
        "data_stale": False,
    }
    monkeypatch.setattr(core_module, "_get_stock_kline_payload", lambda *args, **kwargs: (payload, None))
    monkeypatch.setattr(core_module, "INTRADAY_REVIEW_SERVICE", SimpleNamespace(snapshot=lambda *args, **kwargs: {}))
    monkeypatch.setattr(
        core_module,
        "analyze_intraday_entry",
        lambda *args, **kwargs: {"state": "watching", "latest_bar_at": bar["date"]},
    )
    captured = {}

    def collect(code, records, anchor_at, **kwargs):
        captured.update(records=records, anchor_at=anchor_at, **kwargs)
        return {"prediction_available": False, "action": {}}

    monkeypatch.setattr(core_module, "collect_intraday_prediction_sample", collect)
    result, error = core_module._intraday_review_payload(
        "002617", now=dt.datetime.fromisoformat(payload["data_received_at"]) + dt.timedelta(minutes=1)
    )

    assert error is None
    assert result["success"] is True
    assert captured["records"] == payload["records"]
    assert captured["anchor_at"] == bar["date"]
    assert captured["input_metadata"] is payload
    assert captured["allow_forecast"] is True
