"""A02 v2.1 edge contracts: below +15%, duplicate +15%, and above +50%."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from analysis.stock_analysis_suite import StockAnalysisSuite


def _ohlcv_with_recent_close_target(target_close: float) -> pd.DataFrame:
    close = np.full(120, 5.99, dtype=float)
    close[-2] = target_close
    return pd.DataFrame({
        "timestamps": pd.date_range("2026-01-01", periods=120, freq="D"),
        "open": close * 0.999,
        "high": close * 1.001,
        "low": close * 0.999,
        "close": close,
        "volume": np.full(120, 1_000_000.0),
        "amount": close * 1_000_000.0,
    })


@pytest.mark.parametrize(
    ("target_close", "expected_rows"),
    [
        (
            6.10,
            [
                ("第一止盈(目标位+1.8%)", 6.10, 30),
                ("第二止盈(+15%)", 6.89, 30),
                ("第三止盈(+30%)", 7.79, 25),
                ("终极止盈(+50%)", 8.98, 15),
            ],
        ),
        (6.89, None),  # Equals round(5.99 * 1.15, 2); explicit conflict, no ambiguous plan.
        (
            9.50,
            [
                ("第一止盈(+15%)", 6.89, 30),
                ("第二止盈(+30%)", 7.79, 25),
                ("第三止盈(+50%)", 8.98, 15),
                ("终极止盈(目标位+58.6%)", 9.50, 30),
            ],
        ),
    ],
    ids=("technical-target-below-plus-15", "technical-target-duplicates-plus-15", "technical-target-above-plus-50"),
)
def test_take_profit_target_boundaries_keep_sorted_rows_and_allocations(target_close, expected_rows):
    fixture_path = (
        Path(__file__).resolve().parents[3]
        / "fixtures"
        / "customer_api_002617"
        / "api_stock_suite_with_date_query.json"
    )
    customer_response = json.loads(fixture_path.read_text(encoding="utf-8"))
    current = customer_response["risk_control"]["price_basis"]["current_price"]
    assert current == 5.99

    suite = StockAnalysisSuite()
    frame = _ohlcv_with_recent_close_target(float(target_close))
    suite._load_ohlcv = lambda code: frame  # type: ignore[attr-defined]
    result = suite.compute_risk_control("002617")

    if expected_rows is None:
        assert result["available"] is False
        assert result["reason_code"] == "take_profit_price_conflict"
        assert result.get("tiered_take_profit", []) == []
        return

    tiers = result["tiered_take_profit"]
    assert [(row["label"], row["price"], row["sell_pct"]) for row in tiers] == expected_rows
    prices = [row["price"] for row in tiers]
    assert prices == sorted(prices)
    assert len(prices) == len(set(prices))
    assert sum(row["sell_pct"] for row in tiers) == 100
