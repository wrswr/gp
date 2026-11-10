"""Customer-facing provenance and forecast-state contract (test data only)."""
import datetime as dt
from zoneinfo import ZoneInfo

from analysis.intraday_calibrated_model import predict, target_at
from analysis.intraday_entry_review import analyze_intraday_entry
from webui.services.intraday_prediction_service import _annotate_evidence, _evidence_class


TZ = ZoneInfo("Asia/Shanghai")


def test_synthetic_forecast_is_computed_but_never_business_usable():
    estimate = {
        "prediction_available": True,
        "horizons": {
            "5": {"state": "estimated", "direction": "uncertain", "point_available": False},
            "15": {"state": "estimated", "direction": "uncertain", "point_available": False},
        },
    }

    result = _annotate_evidence(estimate, "synthetic_test_only")

    assert result["prediction_available"] is True  # computation only
    assert result["calculation_status"] == "computed"
    assert result["evidence_class"] == "synthetic_test_only"
    assert result["direction_confident"] is False
    assert result["usable_for_business"] is False
    assert result["prediction_quality_evaluable"] is False
    assert result["entry_actionable"] is False
    assert "仅验证流程" in result["evidence_notice"]
    assert all(item["entry_actionable"] is False for item in result["horizons"].values())


def test_unknown_source_is_not_promoted_to_real_data():
    assert _evidence_class([], "") == "source_unverified"
    assert _evidence_class([], "fixture-provider") == "synthetic_test_only"
    assert _evidence_class([{"_synthetic": True, "_data_source": "sina"}], "sina") == "synthetic_test_only"
    assert _evidence_class([], "real_market_data") == "real_source_unvalidated"


def test_model_rejects_chinext_and_stale_anchor_before_loading_artifact():
    now = dt.datetime.fromisoformat("2026-10-23T10:10:00+08:00")
    unsupported = predict("300001", [], "2026-10-23 10:05:00", now=now)
    stale = predict("600559", [], "2026-10-23 10:05:00", now=now)

    assert unsupported["prediction_available"] is False
    assert unsupported["model_status"] == "unsupported_or_missing_anchor"
    assert stale["prediction_available"] is False
    assert stale["model_status"] == "stale_anchor"


def test_60_trading_minutes_cross_lunch_without_wall_clock_drift():
    anchor = dt.datetime(2026, 10, 22, 10, 55, tzinfo=TZ)
    assert target_at(anchor, 60) == dt.datetime(2026, 10, 22, 13, 25, tzinfo=TZ)


def test_only_closed_end_timestamp_bar_can_anchor_live_review():
    bar = {"date": "2026-10-23 10:00:00", "open": 5.9, "high": 6.0, "low": 5.8,
           "close": 5.95, "volume": 1000}
    early = analyze_intraday_entry(
        [bar], context={"bar_timestamp_convention": "end"},
        now=dt.datetime.fromisoformat("2026-10-23T10:00:05+08:00"),
    )
    closed = analyze_intraday_entry(
        [bar], context={"bar_timestamp_convention": "end"},
        now=dt.datetime.fromisoformat("2026-10-23T10:00:11+08:00"),
    )

    assert early["bar_count"] == 0
    assert early["entry_actionable"] is False
    assert closed["bar_count"] == 1
    assert closed["latest_bar_at"] == bar["date"]
    assert closed["entry_actionable"] is False

