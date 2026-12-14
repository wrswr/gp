"""Offline integration contract for the pinned efinance fallback adapter."""

from __future__ import annotations

import pandas as pd
import pytest


@pytest.fixture
def fake_efinance_package(monkeypatch):
    """Provide the lazy efinance surface without installing or calling it."""
    import sys
    import types

    import requests

    shared = types.ModuleType("efinance.shared")
    shared.session = requests.Session()
    package = types.ModuleType("efinance")
    package.__path__ = []
    package.stock = types.SimpleNamespace(get_quote_history=None)
    package.shared = shared
    monkeypatch.setitem(sys.modules, "efinance", package)
    monkeypatch.setitem(sys.modules, "efinance.shared", shared)
    return package, shared.session


def test_efinance_http_policy_bounds_timeout_retries_and_tls(monkeypatch, fake_efinance_package):
    import requests
    _, ef_session = fake_efinance_package

    from data_store import efinance_fallback as adapter

    captured = {}

    def fake_base_request(self, method, url, *args, **kwargs):
        captured.update(method=method, url=url, kwargs=kwargs.copy())
        return object()

    monkeypatch.setattr(requests.Session, "request", fake_base_request)
    adapter._session_is_bounded = False
    adapter._bound_efinance_http()
    ef_session.request("GET", "https://unit.invalid/kline", verify=False)

    assert captured["kwargs"].get("timeout") == (3.0, 5.0)
    assert captured["kwargs"].get("verify") is True
    assert ef_session.get_adapter("http://").max_retries.total == 0
    assert ef_session.get_adapter("https://").max_retries.total == 0


def test_efinance_adapter_calls_pinned_api_and_normalizes_cached_rows(monkeypatch, fake_efinance_package):
    ef, _ = fake_efinance_package

    from data_store import efinance_fallback as adapter
    from data_store import source_rights_gate

    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *args, **kwargs: None)
    adapter._cache.clear()
    adapter._failures.clear()
    calls = []
    raw = pd.DataFrame(
        [
            {"日期": "2026-10-23 09:35:00", "开盘": "10.0", "最高": "10.5", "最低": "9.9", "收盘": "10.2", "成交量": "123", "成交额": "456"},
            {"日期": "not-a-time", "开盘": "10.0", "最高": "10.5", "最低": "9.9", "收盘": "10.2", "成交量": "123", "成交额": "456"},
            {"日期": "2026-10-23 09:40:00", "开盘": "10.2", "最高": "10.6", "最低": "10.1", "收盘": "10.4", "成交量": "234", "成交额": "789"},
        ]
    )

    def fake_quote_history(code, **kwargs):
        calls.append((code, kwargs.copy()))
        return raw.copy()

    monkeypatch.setattr(ef.stock, "get_quote_history", fake_quote_history)
    result = adapter.fetch_efinance_ohlcv("600000", "2026-10-23", "2026-10-23", klt=5)
    assert calls == [
        (
            "600000",
            {"beg": "20261023", "end": "20261023", "klt": 5, "fqt": 1, "suppress_error": True},
        )
    ]
    assert list(result.columns) == adapter.OHLCV_COLUMNS
    assert result["timestamps"].tolist() == ["2026-10-23 09:35:00", "2026-10-23 09:40:00"]
    assert result["close"].tolist() == [10.2, 10.4]

    cached = adapter.fetch_efinance_ohlcv("600000", "2026-10-23", "2026-10-23", klt=5)
    assert len(calls) == 1
    assert cached.equals(result)


def test_efinance_denied_rights_blocks_process_cache_before_read(monkeypatch):
    from data_store import efinance_fallback as adapter
    from data_store import source_rights_gate

    cache_key = ("600000", "20261023", "20261023", 5, "current_review")
    cached = pd.DataFrame([{column: 1 for column in adapter.OHLCV_COLUMNS}])
    adapter._cache[cache_key] = (0.0, cached)

    def deny(*args, **kwargs):
        raise PermissionError("SOURCE_RIGHTS_PENDING")

    monkeypatch.setattr(source_rights_gate, "require_source_rights", deny)
    try:
        adapter.fetch_efinance_ohlcv(
            "600000", "2026-10-23", "2026-10-23", klt=5, purpose="current_review",
        )
        assert False, "rights denial must propagate before process-cache access"
    except PermissionError as exc:
        assert "SOURCE_RIGHTS_PENDING" in str(exc)
    finally:
        adapter._cache.pop(cache_key, None)


def test_efinance_moneyflow_denied_rights_blocks_process_cache_before_read(monkeypatch):
    from data_store import efinance_fallback as adapter
    from data_store import source_rights_gate

    cache_key = "600000"
    cached = pd.DataFrame([{"date": "2026-10-23", "net_amount": 1.0}])
    adapter._flow_cache[cache_key] = (0.0, cached)

    def deny(*args, **kwargs):
        raise PermissionError("SOURCE_RIGHTS_PENDING")

    monkeypatch.setattr(source_rights_gate, "require_source_rights", deny)
    try:
        adapter.fetch_efinance_moneyflow_history("600000")
        assert False, "rights denial must propagate before moneyflow cache access"
    except PermissionError as exc:
        assert "SOURCE_RIGHTS_PENDING" in str(exc)
    finally:
        adapter._flow_cache.pop(cache_key, None)


def test_efinance_moneyflow_requests_registered_snapshot_scope(monkeypatch):
    from data_store import efinance_fallback as adapter
    from data_store import source_rights_gate

    cache_key = "600000"
    cached = pd.DataFrame([{"date": "2026-11-20", "net_amount": 12.0}])
    adapter._flow_cache[cache_key] = (adapter.time.monotonic(), cached)
    decisions = []
    monkeypatch.setattr(
        source_rights_gate,
        "require_source_rights",
        lambda *args, **kwargs: decisions.append((args, kwargs)),
    )
    try:
        result = adapter.fetch_efinance_moneyflow_history("600000")
        assert result.to_dict("records") == cached.to_dict("records")
        assert decisions == [(
            ("eastmoney", "sentiment", "current_review"),
            {"frequency": "snapshot"},
        )]
    finally:
        adapter._flow_cache.pop(cache_key, None)


def test_efinance_moneyflow_preserves_provider_order_size_net_fields(monkeypatch, fake_efinance_package):
    ef, _ = fake_efinance_package
    from data_store import efinance_fallback as adapter
    from data_store import source_rights_gate

    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *args, **kwargs: None)
    monkeypatch.setattr(adapter, "_bound_efinance_http", lambda: None)
    adapter._flow_cache.clear()
    adapter._flow_failures.clear()
    ef.stock.get_history_bill = lambda _code: pd.DataFrame([{
        "日期": "2026-12-08", "股票代码": "600460", "股票名称": "士兰微",
        "主力净流入": 294440921.0, "超大单净流入": 279051380.0,
        "大单净流入": 15389541.0, "中单净流入": -104297268.0,
        "小单净流入": -190143651.0, "涨跌幅": 10.02, "收盘价": 24.49,
    }])
    try:
        result = adapter.fetch_efinance_moneyflow_history("600460", limit=5)
    finally:
        adapter._flow_cache.clear()
        adapter._flow_failures.clear()

    assert result.iloc[0]["super_large_net"] == pytest.approx(279051380.0)
    assert result.iloc[0]["large_net"] == pytest.approx(15389541.0)
    assert result.iloc[0]["medium_net"] == pytest.approx(-104297268.0)
    assert result.iloc[0]["small_net"] == pytest.approx(-190143651.0)
