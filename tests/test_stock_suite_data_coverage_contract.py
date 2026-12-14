"""A04 contract: data freshness/coverage is reported instead of inferred confidence."""

from analysis.stock_analysis_suite import StockAnalysisSuite


def test_unavailable_or_stale_truthy_sources_are_explained_not_called_high_confidence():
    suite = StockAnalysisSuite()
    inputs = {
        "market_regime": "sideways",
        "capital_flow_ratio": None,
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
    sources = coverage["sources"]
    for name in ("chip", "capital_flow", "fundamental", "main_force_deep"):
        assert sources[name]["status"] == "unavailable"
        assert sources[name]["complete"] is False
    assert sources["models"]["status"] == "available"
    assert sources["models"]["model_count"] == 30
    assert sources["models"]["complete"] is False
