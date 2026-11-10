"""A02 contract: tier order, target description and sell size stay attached."""

import numpy as np
import pandas as pd

from analysis.stock_analysis_suite import StockAnalysisSuite


def test_take_profit_rows_are_ascending_and_keep_target_labels_and_sell_shares():
    # Frozen deterministic analogue of the customer fixture: current close 5.99,
    # previous 60-session high 7.49 (about +25%), then fixed +15/+30/+50 tiers.
    close = np.full(120, 5.99, dtype=float)
    close[-2] = 7.49
    frame = pd.DataFrame({
        "timestamps": pd.date_range("2026-01-01", periods=120, freq="D"),
        "open": close * 0.99,
        "high": close * 1.02,
        "low": close * 0.98,
        "close": close,
        "volume": np.full(120, 1_000_000.0),
        "amount": close * 1_000_000.0,
    })
    suite = StockAnalysisSuite()
    suite._load_ohlcv = lambda code: frame  # type: ignore[attr-defined]

    result = suite.compute_risk_control("002617")
    tiers = result["tiered_take_profit"]

    assert [row["price"] for row in tiers] == [6.89, 7.49, 7.79, 8.98]
    assert tiers == [
        {"label": "第一止盈(+15%)", "price": 6.89, "sell_pct": 30},
        {"label": "第二止盈(目标位+25%)", "price": 7.49, "sell_pct": 30},
        {"label": "第三止盈(+30%)", "price": 7.79, "sell_pct": 25},
        {"label": "终极止盈(+50%)", "price": 8.98, "sell_pct": 15},
    ]
    assert sum(row["sell_pct"] for row in tiers) == 100
