from datetime import datetime, timezone

import pytest

from analysis.c6_kronos_daily_adapter import build_kronos_daily_snapshot
from analysis.quant_contracts import build_kline_input_contract
from data_store.daily_forecast_repo import DailyForecastRepository


def _input_snapshot():
    records = []
    for day in range(1, 22):
        close = 10.0 + day / 10
        records.append({"date": f"2026-10-{day:02d}", "open": close,
                        "high": close * 1.02, "low": close * .98, "close": close})
    records.append({"date": "2026-11-03", "open": 13.0, "high": 13.2,
                    "low": 12.8, "close": 13.0})
    request_at = "2026-11-03T16:00:00+08:00"
    payload = {
        "code": "600000.SH", "period": "daily", "purpose": "current_review",
        "source": "synthetic_kronos_fixture", "price_adjustment": "qfq",
        "adjustment_contract": {"adjustment_mode": "qfq",
                                 "basis_reference": "synthetic fixture only"},
        "request_at": request_at, "received_at": "2026-11-03T16:01:00+08:00",
        "data_as_of": "2026-11-03", "available": True, "data_stale": False,
        "provisional": False, "range_fill_persisted": True,
        "range_latest_refreshed": True,
        "range_coverage": {"timeline_trusted": True, "complete": True,
                           "coverage_status": "complete", "persisted": True,
                           "latest_refreshed": True, "gap_status": "complete"},
        "records": records,
    }
    return {
        "code": "600000.SH", "exchange": "SSE", "anchor_date": "2026-11-03",
        "origin_mode": "prospective", "records": records,
        "input_contract": build_kline_input_contract(payload, request_at=request_at),
    }


def _kwargs():
    sessions = ["2026-11-04", "2026-11-05", "2026-11-06"]
    return {
        "model_ref": {
            "model_id": "northwind9898/Kronos-small",
            "model_version": "pinned-local-snapshot-v1",
            "weights_sha256": "b" * 64,
            "tokenizer_sha256": "c" * 64,
            "sampling": {"temperature": 0.0, "sample_count": 1},
        },
        "request_id": "kronos-test-1",
        "target_dates": sessions,
        "calendar_ref": {
            "exchange": "SSE", "source": "synthetic_kronos_calendar",
            "version": "fixture-v1", "as_of": "2026-11-03T16:00:00+08:00",
            "covered_from": "2026-11-03", "covered_through": "2026-11-06",
            "open_dates": ["2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"],
            "complete": True,
        },
        "generated_at": datetime(2026, 11, 3, 9, tzinfo=timezone.utc),
    }


def test_kronos_output_becomes_three_session_forecast_with_content_identity(tmp_path):
    result = build_kronos_daily_snapshot(
        _input_snapshot(), [{"close": 13.1}, {"close": 12.9}, {"close": 13.4}],
        **_kwargs(),
    )

    assert [row["horizon_sessions"] for row in result["horizon_results"]] == [1, 2, 3]
    assert [row["point_price"] for row in result["horizon_results"]] == [13.1, 12.9, 13.4]
    assert [row["point_return"] for row in result["horizon_results"]] == pytest.approx(
        [13.1 / 13 - 1, 12.9 / 13 - 1, 13.4 / 13 - 1]
    )
    assert result["model_ref"]["prediction_method"] == "kronos_daily_close_by_verified_session"
    assert len(result["model_ref"]["prediction_output_sha256"]) == 64
    assert result["target_contract"]["target_resolution"] == "confirmed"

    archived = DailyForecastRepository(tmp_path).create_snapshot(result)
    assert archived["forecast_id"] == result["forecast_id"]
    assert archived["content_hash"] == result["content_hash"]
    loaded = DailyForecastRepository(tmp_path).get_snapshot(result["forecast_id"])
    assert loaded["model_ref"] == result["model_ref"]


@pytest.mark.parametrize("field", ["weights_sha256", "tokenizer_sha256"])
def test_model_artifact_hash_is_required(field):
    kwargs = _kwargs()
    kwargs["model_ref"][field] = "not-a-hash"
    with pytest.raises(ValueError, match=f"kronos_model_{field}_required"):
        build_kronos_daily_snapshot(
            _input_snapshot(), [{"close": 13.1}] * 3, **kwargs,
        )


def test_requires_three_finite_positive_daily_closes():
    with pytest.raises(ValueError, match="kronos_output_requires_three_daily_bars"):
        build_kronos_daily_snapshot(_input_snapshot(), [{"close": 13.1}] * 2, **_kwargs())
    with pytest.raises(ValueError, match="kronos_output_close_not_positive"):
        build_kronos_daily_snapshot(
            _input_snapshot(), [{"close": 13.1}, {"close": 0}, {"close": 13.4}], **_kwargs(),
        )


def test_output_digest_changes_when_forecast_changes():
    kwargs = _kwargs()
    first = build_kronos_daily_snapshot(
        _input_snapshot(), [{"close": 13.1}, {"close": 12.9}, {"close": 13.4}], **kwargs,
    )
    second = build_kronos_daily_snapshot(
        _input_snapshot(), [{"close": 13.2}, {"close": 12.9}, {"close": 13.4}], **kwargs,
    )
    assert first["model_ref"]["prediction_output_sha256"] != second["model_ref"]["prediction_output_sha256"]
    assert first["forecast_id"] != second["forecast_id"]

