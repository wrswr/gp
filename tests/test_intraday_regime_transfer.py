import numpy as np

from scripts.run_intraday_regime_transfer_20261021 import paired_daily_block_ci, target_label_status


def test_target_label_status_counts_next_trading_slot_across_lunch_as_valid():
    # Slot 23 is 11:30; slot 24 is 13:05. They are adjacent trading slots.
    result = target_label_status(np.array([23]), np.array([24]), np.array([10.0]), steps=1)
    np.testing.assert_array_equal(result, [0])


def test_target_label_status_rejects_noncontiguous_slot_gap():
    result = target_label_status(np.array([23]), np.array([25]), np.array([10.0]), steps=1)
    np.testing.assert_array_equal(result, [2])


def test_target_label_status_marks_end_of_day_without_target():
    result = target_label_status(np.array([47]), np.array([np.nan]), np.array([np.nan]), steps=1)
    np.testing.assert_array_equal(result, [1])


def test_target_label_status_rejects_zero_or_missing_target_volume():
    result = target_label_status(np.array([22, 22]), np.array([23, 23]), np.array([0.0, np.nan]), steps=1)
    np.testing.assert_array_equal(result, [3, 3])


def test_target_label_status_rejects_invalid_prices_when_volume_is_positive():
    result = target_label_status(np.array([22, 22]), np.array([23, 23]), np.array([10.0, 10.0]), steps=1,
                                 anchor_close=np.array([10.0, 0.0]), target_close=np.array([np.nan, 11.0]))
    np.testing.assert_array_equal(result, [4, 4])


def test_paired_daily_block_ci_reports_weighted_mean_gain_not_mean_divided_twice():
    daily = [
        {"day": "2024-01-02", "gain": 0.10, "n": 1},
        {"day": "2024-01-03", "gain": 0.20, "n": 3},
    ]
    result = paired_daily_block_ci([daily], {"seed": 17, "replicates": 20, "block_days": 1})
    assert np.isclose(result["mean_row_weighted_brier_gain"], 0.175)
