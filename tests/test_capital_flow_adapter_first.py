from __future__ import annotations

from analysis.investor_sentiment import InvestorSentimentAnalyzer


class _Cache:
    def __init__(self, value=None):
        self.value = value
        self.saved = None

    def get_capital_flow(self, _code):
        return self.value

    def set_capital_flow(self, _code, value):
        self.saved = value


def _analyzer(cache):
    analyzer = InvestorSentimentAnalyzer.__new__(InvestorSentimentAnalyzer)
    analyzer.stock_code = "600460"
    analyzer.global_cache = cache
    return analyzer


def test_capital_flow_uses_adapter_before_legacy_http(monkeypatch):
    from analysis import investor_sentiment

    cache = _Cache()
    analyzer = _analyzer(cache)
    adapter_result = {
        "date": "2026-12-07",
        "source_id": "eastmoney_efinance",
        "data_source": "eastmoney_efinance",
        "data_status": "available",
        "main_inflow": -65_459_488.0,
    }
    adapter_calls = []
    http_calls = []
    monkeypatch.setattr(
        analyzer,
        "_get_capital_flow_from_adapters",
        lambda anchor, max_age_days: adapter_calls.append((anchor, max_age_days)) or adapter_result,
    )
    monkeypatch.setattr(
        investor_sentiment.requests,
        "get",
        lambda *args, **kwargs: http_calls.append((args, kwargs)),
    )

    result = analyzer.get_capital_flow(review_day="2026-12-07")

    assert result is adapter_result
    assert adapter_calls
    assert http_calls == []


def test_capital_flow_does_not_reuse_unattributed_legacy_cache(monkeypatch):
    from analysis import investor_sentiment

    cache = _Cache({
        "date": "2026-12-07",
        "data_source": "东方财富日频资金流（订单大小估算）",
        "data_status": "available",
        "main_inflow": 12_345_678.0,
    })
    analyzer = _analyzer(cache)
    monkeypatch.setattr(analyzer, "_get_capital_flow_from_adapters", lambda *_: None)
    monkeypatch.setattr(
        investor_sentiment.requests,
        "get",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("legacy HTTP path must not run")),
    )

    result = analyzer.get_capital_flow(review_day="2026-12-07")

    assert result["data_status"] == "unavailable"
    assert result["main_inflow"] is None


def test_market_wide_pingan_adapter_batch_is_scoped_to_requested_stock(monkeypatch):
    from datetime import date
    from data_store import external_moneyflow_repo, market_data_service

    analyzer = _analyzer(_Cache())
    analyzer._classify_capital_strength = lambda *_args: "test"
    request_seen = {}
    bundle = {
        "captured_at": "2026-12-09T05:39:00+08:00",
        "records": [
            {
                "ts_code": "600519.SH", "trade_date": "2026-12-09",
                "source_id": "pingan_terminal", "net_flow_amount_cny": 900_000.0,
                "buy_medium_net_cny": 30.0, "buy_small_net_cny": 20.0,
            },
            {
                "ts_code": "600460.SH", "trade_date": "2026-12-08",
                "source_id": "pingan_terminal", "net_flow_amount_cny": 100_000.0,
                "buy_medium_net_cny": -20.0, "buy_small_net_cny": -10.0,
            },
        ],
    }

    def acquire(dataset, request, **kwargs):
        request_seen.update(dataset=dataset, request=request, **kwargs)
        return bundle

    monkeypatch.setattr(market_data_service, "acquire_dataset", acquire)
    monkeypatch.setattr(
        external_moneyflow_repo, "append_efinance_observations",
        lambda _records: {"conflicts": [], "inserted": 0, "identical_existing": 0},
    )

    result = analyzer._get_capital_flow_from_adapters(date(2026, 12, 9), 15)

    assert request_seen["dataset"] == "capital_flow"
    assert request_seen["strategy"] == "fill_missing_codes"
    assert request_seen["request"]["ts_codes"] == ["600460.SH"]
    assert result["source_id"] == "pingan_terminal"
    assert result["date"] == "2026-12-08"
    assert result["main_inflow"] == 100_000.0


def test_adapter_conflict_falls_back_to_validated_order_size_archive(monkeypatch):
    from datetime import date
    from data_store import external_moneyflow_repo, market_data_service

    analyzer = _analyzer(_Cache())
    analyzer._classify_capital_strength = lambda *_args: "test"
    monkeypatch.setattr(market_data_service, "acquire_dataset", lambda *_args, **_kwargs: {
        "captured_at": "2026-12-09T05:39:00+08:00",
        "records": [{
            "ts_code": "600460.SH", "trade_date": "2026-12-08",
            "source_id": "eastmoney_efinance", "net_flow_amount_cny": 294_440_921.0,
            "buy_super_large_net_cny": 279_051_380.0,
            "buy_large_net_cny": 15_389_541.0,
            "buy_medium_net_cny": -104_297_268.0,
            "buy_small_net_cny": -190_143_651.0,
        }],
    })
    monkeypatch.setattr(external_moneyflow_repo, "append_efinance_observations", lambda _records: {
        "conflicts": [{
            "source_id": "eastmoney_efinance", "trade_date": "2026-12-08",
            "ts_code": "600460.SH",
        }],
        "inserted": 0, "identical_existing": 0,
    })
    monkeypatch.setattr(external_moneyflow_repo, "get_eastmoney_order_size_observation", lambda *_args, **_kwargs: {
        "source_id": "eastmoney_efinance", "trade_date": "2026-12-08",
        "data_as_of": "2026-12-08", "data_status": "available",
        "main_net_cny": 294_440_921.0, "super_large_net_cny": 279_051_380.0,
        "large_net_cny": 15_389_541.0, "medium_net_cny": -104_297_268.0,
        "small_net_cny": -190_143_651.0, "method": "provider_order_size_net_proxy",
        "source_url": "https://data.eastmoney.com/zjlx/600460.html",
        "captured_at": "2026-12-09T05:39:00+08:00",
        "provider_published_at": None, "raw_row_sha256": "verified-digest",
    })

    result = analyzer._get_capital_flow_from_adapters(date(2026, 12, 9), 15)

    assert result["data_status"] == "available"
    assert result["source_id"] == "eastmoney_efinance"
    assert result["date"] == "2026-12-08"
    assert result["main_inflow"] == 294_440_921.0
    assert result["formal_usable_for_prediction"] is False
