from webui.services.daily_candidate_slot_service import build_daily_candidate_slot


def test_missing_forecast_slot_keeps_block_reason_and_candidate_state_separate():
    slot = build_daily_candidate_slot(
        "600460",
        "士兰微",
        {
            "reason_codes": ["price_adjustment_unknown", "forecast_input_not_applicable"],
            "daily_forecast": None,
            "candidate_diagnostics": {
                "status": "unavailable",
                "reason": "gate_blocked",
                "factor_model_score": {"status": "blocked_data", "direction": "unknown"},
            },
        },
    )

    assert slot["code"] == "600460"  # The requested slot is not dropped.
    assert slot["forecast_status"] == "no_output"
    assert slot["forecast_direction"] == "未产出"
    assert slot["forecast_reason_codes"] == [
        "price_adjustment_unknown", "forecast_input_not_applicable",
    ]
    assert slot["candidate_status"] == "blocked_data"
    assert slot["candidate_reason"] == "gate_blocked"
    assert slot["candidate_direction"] == "unknown"
    assert slot["candidate_run_status"] == "run_failed"


def test_unavailable_snapshot_is_distinct_from_missing_snapshot():
    slot = build_daily_candidate_slot(
        "600460", "士兰微", {"daily_forecast": {"data_status": "unavailable", "reason_codes": ["input_unavailable"]}},
    )

    assert slot["forecast_status"] == "unavailable"
    assert slot["forecast_reason_codes"] == ["input_unavailable"]
