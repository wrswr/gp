"""A04 v2.1 edge contract: caller sentiment cannot mask missing source data."""

from analysis.stock_analysis_suite import StockAnalysisSuite


def test_sentiment_high_label_does_not_override_unavailable_or_partial_sources():
    suite = StockAnalysisSuite()
    inputs = {
        "market_regime": "sideways",
        "capital_flow_ratio": None,
        "sentiment": {"confidence_label": "高"},
        "chip": {"data_status": "fresh", "details": {"concentration_90": None}},
        "capital_flow": {"data_status": "unavailable", "details": {}},
        "models": {
            "data_status": "fresh",
            "buy_signal_count": 0,
            "sell_signal_count": 5,
            "hold_signal_count": 25,
            "total": 30,
        },
        "fundamental": {
            "data_status": "partial",
            "pe": None,
            "industry_prosperity": {"data_status": "unavailable"},
        },
        "main_force_deep": {"data_status": "stale", "last_updated": "2024-08-16"},
    }
    radar = {
        "main_force_phase": {"label": "数据不足", "score": None},
        "volume_price_game": {"label": "多空胶着", "score": 42},
    }

    signals = suite._build_key_signals(inputs, radar)
    coverage = next(item for item in signals if item["label"] == "数据覆盖/时效")

    assert coverage["value"] != "高"
    assert coverage["sources"] == {
        "chip": {"status": "fresh", "complete": False},
        "capital_flow": {"status": "unavailable", "complete": False},
        "models": {"status": "fresh", "complete": True},
        "fundamental": {"status": "partial", "complete": False},
        "main_force_deep": {"status": "stale", "complete": False},
    }
