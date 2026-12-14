from analysis.daily_horizon_windows import build_horizon_window_diagnostics


def test_b0_is_explicitly_a_zero_drift_reference_without_direction():
    bars = [{"date": "2026-12-01"}, {"date": "2026-12-02"}]
    result = build_horizon_window_diagnostics(
        bars, anchor_date="2026-12-02", model_id="zero-return-b0-v1")
    assert result["forecast_role"] == "zero_drift_reference"
    assert result["directional_model"] is False
    assert result["formal_forecast_uses"] == "anchor_close_zero_drift_reference_no_direction"


def test_b1_diagnostics_name_actual_model():
    bars = [{"date": "2026-12-01"}]
    result = build_horizon_window_diagnostics(
        bars, anchor_date="2026-12-01", model_id="legacy-drift-b1-v1")
    assert result["forecast_role"] == "legacy_recent_return_drift"
    assert result["directional_model"] is True
    assert result["formal_forecast_uses"] == "legacy_b1_recent_5_and_recent_20_returns"
