from concurrent.futures import ThreadPoolExecutor
import json
import socket

import pytest

from webui.services.jvquant_fallback_service import (
    JvQuantFallbackService, active_service, individual_scope, parse_daily, sql_endpoint, supplement,
)


def candle(day="2026-11-02"):
    return {"date": day, "open": 10, "high": 12, "low": 9, "close": 11, "volume": 100, "amount": 1100}


def service(tmp_path, request=None, **settings):
    calls = []
    def supplier(url, params):
        calls.append((url, dict(params)))
        if "query/server" in url:
            return {"code": "0", "server": "https://database.example/sql"}
        return {"code": 0, "data": [candle()]}
    result = JvQuantFallbackService(tmp_path, request=request or supplier,
                                    endpoint_resolver=lambda value: value,
                                    clock=lambda: 1793678400.)
    result.settings.save({"token": "fixture-token-123456", "single_stock_enabled": True, **settings})
    return result, calls


def test_official_discovery_then_kline_params_and_cache(tmp_path):
    s, calls = service(tmp_path)
    first = s.fallback("600519")
    assert first["source"] == "jvquant" and first["adjustment_basis"] == "raw"
    assert first["provenance_status"] == "supplier_response_unverified"
    assert calls[0][1]["type"] == "sql" and calls[0][1]["market"] == "ab"
    assert calls[1][1]["mode"] == "kline" and calls[1][1]["fq"] == "不复权"
    assert s.fallback("600519") == first
    assert len(calls) == 2
    assert "fixture-token" not in json.dumps(first)


def test_disabled_and_minute_requests_never_connect(tmp_path):
    s, calls = service(tmp_path)
    assert s.fallback("600519", "5m")["status"] == "unsupported_complete_minute_ohlcv"
    s.settings.save({"single_stock_enabled": False})
    assert s.fallback("600519")["status"] == "disabled_or_unconfigured"
    assert calls == []


def test_failed_call_cooldown_budget_and_no_secret_echo(tmp_path):
    calls = []
    def failing(url, params):
        calls.append(1)
        raise RuntimeError("https://supplier/?token=fixture-token-123456")
    s, _ = service(tmp_path, request=failing, daily_query_limit=2)
    result = s.fallback("600519")
    assert result["status"] == "supplier_request_or_schema_failed"
    assert "token" not in json.dumps(result)
    assert s.fallback("600519")["status"] == "failure_cooldown"
    assert s.fallback("000001")["status"] == "local_budget_exhausted"
    assert len(calls) == 1


def test_atomic_symbol_and_request_budget_across_service_instances(tmp_path):
    s, _ = service(tmp_path, daily_symbol_limit=1, daily_query_limit=2)
    def request_one(code):
        other = JvQuantFallbackService(tmp_path, request=s.request, endpoint_resolver=s.resolve, clock=s.clock)
        return other.fallback(code)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(request_one, ["600519", "000001"]))
    assert sum(r["available"] for r in results) == 1
    assert sum(r.get("status") == "local_budget_exhausted" for r in results) == 1


def test_scope_and_existing_good_source_prevent_paid_calls(tmp_path):
    s, calls = service(tmp_path)
    missing = {"available": False, "records": []}
    assert active_service() is None
    assert supplement("600519", "daily", 120, missing) is missing
    good = {"available": True, "data_stale": False, "records": [candle()] * 40}
    with individual_scope(s):
        assert supplement("600519", "daily", 120, good) is good
    assert active_service() is None and calls == []
    with individual_scope(s):
        assert supplement("600519", "daily", 120, missing)["source"] == "jvquant"


@pytest.mark.parametrize("row", [
    {"时间": "10:00", "最新价": 10, "均价": 10, "成交量": 100},
    {**candle(), "high": 8}, {**candle(), "volume": -1},
    {**candle(), "close": float("nan")}, {**candle(), "open": True},
])
def test_incomplete_or_invalid_ohlcv_rejected(row):
    with pytest.raises((ValueError, TypeError)):
        parse_daily({"code": 0, "data": [row]})


def test_field_matrix_supported_but_unknown_schema_rejected():
    row = candle()
    assert parse_daily({"code": 0, "data": {"fields": list(row), "list": [list(row.values())]}}) == [row]
    for payload in ({"code": 1, "data": [row]}, {"code": 0, "data": [row, row]},
                    {"code": 0, "data": {"fields": ["时间", "最新价"], "list": [["10:00", 10]]}}):
        with pytest.raises(ValueError):
            parse_daily(payload)


def test_endpoint_requires_public_address_and_upgrades_https(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("8.8.8.8", 443))])
    assert sql_endpoint("http://db.example/sql") == "https://db.example/sql"
    for value in ("https://user:pass@db.example", "https://db.example/path", "ftp://db.example"):
        with pytest.raises(ValueError):
            sql_endpoint(value)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 443))])
    with pytest.raises(ValueError, match="server_not_public"):
        sql_endpoint("https://db.example")


def test_suite_uses_fallback_only_inside_scope_without_writing_shared_ohlcv(tmp_path, monkeypatch):
    import pandas as pd
    from datetime import timedelta
    from analysis.stock_analysis_suite import StockAnalysisSuite
    from data_store import ohlcv_repo
    s, calls = service(tmp_path)
    def supplier(url, params):
        calls.append((url, params))
        if "query/server" in url:
            return {"code": 0, "server": "https://fixture.example/sql"}
        return {"code": 0, "data": [candle((__import__('datetime').date(2026, 9, 1) + timedelta(days=i)).isoformat()) for i in range(40)]}
    s.request = supplier
    monkeypatch.setattr(ohlcv_repo, "load_dataframe", lambda *args: pd.DataFrame())
    monkeypatch.setattr(ohlcv_repo, "upsert_df", lambda *args: pytest.fail("must not write shared OHLCV"))
    suite = StockAnalysisSuite.__new__(StockAnalysisSuite)
    suite._auto_fetch = False
    with pytest.raises(FileNotFoundError):
        suite._load_ohlcv("600519")
    assert calls == []
    with individual_scope(s):
        result = suite._load_ohlcv("600519")
    assert len(result) == 40 and result.attrs["source"] == "jvquant"
    with pytest.raises(FileNotFoundError):
        suite._load_ohlcv("600519")
    assert len(calls) == 2
