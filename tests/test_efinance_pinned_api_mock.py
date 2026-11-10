"""Exercise efinance 0.5.9 through the project adapter with HTTP fully mocked."""

from __future__ import annotations

import pandas as pd


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_pinned_efinance_single_stock_api_call_is_bounded_and_normalized(monkeypatch):
    import requests
    import efinance as ef
    from efinance.shared import BASE_INFO_CACHE, SEARCH_RESULT_DICT

    from data_store import efinance_fallback as adapter
    from data_store import source_rights_gate

    calls = []
    BASE_INFO_CACHE.clear()
    SEARCH_RESULT_DICT.clear()
    adapter._cache.clear()
    adapter._failures.clear()
    # This fixture validates the pinned transport/normalizer only; rights are
    # intentionally tested as pending/blocked in separate boundary cases.
    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *args, **kwargs: None)

    def fake_base_request(self, method, url, *args, **kwargs):
        calls.append({"method": method, "url": url, "kwargs": kwargs.copy()})
        if "search-codetable.eastmoney.com/codetable/search/web" in url:
            return _FakeResponse(
                {
                    "result": [
                        {
                            "securityTypeName": "沪A",
                            "code": "600000",
                            "shortName": "浦发银行",
                            "pinyin": "PFYH",
                            "market": "1",
                            "innerCode": "100000000",
                        }
                    ]
                }
            )
        if "push2his.eastmoney.com/api/qt/stock/kline/get" in url:
            return _FakeResponse(
                {
                    "data": {
                        "name": "浦发银行",
                        "klines": [
                            "2026-10-23 09:35,10.0,10.2,10.5,9.9,123,456,0.6,2.0,0.2,1.0"
                        ],
                    }
                }
            )
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(requests.Session, "request", fake_base_request)
    result = adapter.fetch_efinance_ohlcv(
        "600000", "2026-10-23", "2026-10-23", klt=5
    )

    assert len(calls) == 2
    assert [call["url"].split("/")[2] for call in calls] == [
        "search-codetable.eastmoney.com",
        "push2his.eastmoney.com",
    ]
    for call in calls:
        assert call["kwargs"].get("timeout") == (3.0, 5.0)
        assert call["kwargs"].get("verify") is True
        assert call["kwargs"].get("allow_redirects") is False
    kline_params = dict(calls[1]["kwargs"]["params"])
    assert kline_params["secid"] == "1.600000"
    assert kline_params["beg"] == "20261023"
    assert kline_params["end"] == "20261023"
    assert kline_params["klt"] == "5"
    assert kline_params["fqt"] == "1"
    assert list(result.columns) == adapter.OHLCV_COLUMNS
    assert result["timestamps"].tolist() == ["2026-10-23 09:35:00"]
    assert result[["open", "high", "low", "close"]].iloc[0].tolist() == [
        10.0,
        10.5,
        9.9,
        10.2,
    ]
