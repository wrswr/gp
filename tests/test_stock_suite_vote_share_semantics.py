"""A03 contract: model vote shares must not be represented as calibrated odds."""

import pytest

from analysis.stock_analysis_suite import StockAnalysisSuite


@pytest.mark.parametrize(
    ("models", "expected"),
    [
        (
            {"buy_signal_count": 0, "sell_signal_count": 5, "hold_signal_count": 25, "total": 30},
            {
                "kind": "vote_share",
                "bullish": 0,
                "bearish": 17,
                "sideways": 83,
                "counts": {"bullish": 0, "bearish": 5, "sideways": 25},
                "denominator": 30,
                "calibrated": False,
            },
        ),
        (
            {"buy_signal_count": 0, "sell_signal_count": 0, "hold_signal_count": 0, "total": 30},
            {
                "kind": "vote_share",
                "bullish": None,
                "bearish": None,
                "sideways": None,
                "counts": {"bullish": 0, "bearish": 0, "sideways": 0},
                "denominator": 0,
                "calibrated": False,
            },
        ),
    ],
    ids=("thirty-model-votes", "no-valid-votes"),
)
def test_scenario_output_discloses_vote_counts_denominator_and_calibration_status(models, expected):
    result = StockAnalysisSuite()._build_scenario_probability({"models": models})

    for key, value in expected.items():
        assert result[key] == value
    if expected["denominator"] == 0:
        assert result.get("status") == "not_available"
        assert result.get("reason")
