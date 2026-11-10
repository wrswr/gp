"""Quotes must not rewrite completed minute bars or research input records."""
import copy
import datetime

import pytest

from data_store import kline_range_contract
from data_store.kline_range_contract import RangeProviderCapability, TrustedBarTimeline
from webui.services import capture_kline_service as module


@pytest.mark.parametrize("source", ["sina", "efinance"])
@pytest.mark.parametrize("purpose,period,expected_calls", [
    ("current_review", "5m", 0),
    ("current_review", "daily", 0),
    ("historical_research", "5m", 0),
    ("historical_research", "daily", 0),
    ("display_history", "5m", 0),
    ("display_history", "daily", 1),
])
def test_quote_overlay_is_limited_to_daily_display(monkeypatch, tmp_path, source, purpose, period, expected_calls):
    monkeypatch.setattr(kline_range_contract, "w0_source_policy", lambda request: True)
    monkeypatch.setattr(module, "analyze_operations", lambda *args, **kwargs: {})
    day = datetime.date.today().isoformat()
    key = day + " 10:00:00"
    original = {"date": day if period == "daily" else key,
                "open": 10.0, "close": 10.0, "high": 10.5, "low": 9.5,
                "volume": 1000, "amount": 10000, "pct_chg": 0.0}
    metadata = {"data_stale": False, "range_fill_persisted": True,
                "range_latest_refreshed": True,
                "range_coverage": {"complete": True, "persisted": True,
                                   "latest_refreshed": True, "timeline_trusted": True}}
    service = module.StockKlineService(
        tmp_path,
        range_provider_capability=RangeProviderCapability(source, ("5m", "1d"), True, True, 100, "fixture-v1"),
        range_fetcher=lambda **kwargs: [],
    )
    monkeypatch.setattr(service, "_trusted_bar_timeline", lambda *args: TrustedBarTimeline(
        (key,), "fixture", "v1", True, as_of=key
    ))
    monkeypatch.setattr(service, "_pattern_payload", lambda *args: [])
    monkeypatch.setattr(service, "_fetch_sina_kline_cached",
                        lambda *args, **kwargs: ([copy.deepcopy(original)] if source == "sina" else [], copy.deepcopy(metadata)))
    monkeypatch.setattr(service, "_fetch_efinance_kline_cached",
                        lambda *args, **kwargs: ([copy.deepcopy(original)], copy.deepcopy(metadata)))
    calls = []

    def quotes(codes):
        calls.append(codes)
        return {"600000": {"name": "fixture", "price": 12.0, "change_pct": 20.0}}

    service.set_quote_provider(quotes)
    payload, error = service.get_payload("600000", period=period, purpose=purpose)

    assert error is None
    assert payload["available"] is True
    assert payload["source"] == source
    assert len(calls) == expected_calls
    if expected_calls:
        assert payload["records"][-1]["close"] == 12.0
        assert payload["quoted"] is True
    else:
        assert payload["records"] == [original]
        assert payload["quote"] is None
        assert payload["quoted"] is False
