#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Legacy daily_basic rows without row-level lineage must not enter reviews."""
import sqlite3
from datetime import date

import pandas as pd
import pytest

from data_store.schema import migrate
from data_store import connection, daily_basic_repo
from analysis.fundamental_data_collector import FundamentalDataCollector


# --------------------------------------------------------------------------- 纯逻辑
def test_to_ts_code_suffix():
    assert FundamentalDataCollector("600519")._to_ts_code() == "600519.SH"
    assert FundamentalDataCollector("000001")._to_ts_code() == "000001.SZ"
    assert FundamentalDataCollector("300750")._to_ts_code() == "300750.SZ"
    assert FundamentalDataCollector("830799")._to_ts_code() == "830799.BJ"
    assert FundamentalDataCollector("900901")._to_ts_code() == "900901.SH"  # 沪 B 股


def test_financial_source_clock_rejects_future_and_uses_shanghai_time():
    normalize = FundamentalDataCollector._normalize_data_as_of
    assert normalize("2612-01-20 23:41:45") is None
    assert normalize("26120120234145") is None
    assert normalize("2026-01-05T17:30:00Z") == "2026-01-06 01:30:00"
    assert normalize("20260105") == "2026-01-05"


# --------------------------------------------------------------------------- 走库路径
@pytest.fixture
def db(tmp_path, monkeypatch):
    c = sqlite3.connect(str(tmp_path / "t.sqlite"), isolation_level=None)
    migrate(c)
    getter = lambda: c  # noqa: E731
    monkeypatch.setattr(connection, "get_conn", getter)
    monkeypatch.setattr(daily_basic_repo, "get_conn", getter)
    yield c
    c.close()


def test_indicators_reject_daily_basic_without_row_lineage(db, monkeypatch):
    daily_basic_repo.upsert_df(pd.DataFrame([{
        "ts_code": "000001.SZ", "trade_date": date.today().strftime("%Y%m%d"),
        "pe": 5.0, "pe_ttm": 4.8, "pb": 0.6, "ps": 1.3, "ps_ttm": 1.1,
        "total_mv": 21482351.0, "circ_mv": 21481999.92,  # 万元
    }]))
    collector = FundamentalDataCollector("000001")
    monkeypatch.setattr(collector, "_get_financial_indicators_tencent", lambda: None)
    monkeypatch.setattr(collector, "_request_get",
                        lambda *a, **k: (_ for _ in ()).throw(ConnectionError("offline fixture")))
    monkeypatch.setattr(collector, "_get_financial_indicators_fallback", lambda: None)
    monkeypatch.setattr(collector, "_get_local_baostock_daily_valuation", lambda: None)
    monkeypatch.setattr(daily_basic_repo, "get_latest_fresh_for_code",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(
                            AssertionError("无来源血缘的 daily_basic 不应被读取")))

    assert collector._get_indicators_from_daily_basic() is None
    assert collector.get_financial_indicators() is None
    assert collector.last_financial_indicator_attempts[0] == {
        "source": "daily_basic", "status": "blocked_missing_lineage",
    }


def test_indicators_fall_through_when_db_empty(db):
    # 库内无该股 → daily_basic 分支返回 None，交回原有实时抓取链
    collector = FundamentalDataCollector("000002")
    assert collector._get_indicators_from_daily_basic() is None


def test_fundamental_collector_passes_explicit_valuation_receipt_cutoff(monkeypatch):
    from data_store import daily_valuation_repo, official_calendar

    cutoff = "2026-12-14T16:40:00+08:00"
    calls = []

    def read_for_date(code, trade_date, *, source, received_at_cutoff=None):
        calls.append((code, trade_date, source, received_at_cutoff))
        return None

    monkeypatch.setattr(daily_valuation_repo, "read_daily_valuation_for_date", read_for_date)
    monkeypatch.setattr(
        official_calendar, "latest_completed_session",
        lambda: pytest.fail("historical valuation must use its requested session, not latest session"),
    )
    collector = FundamentalDataCollector(
        "600460", minimal_api_mode=True, valuation_received_at_cutoff=cutoff,
        valuation_trade_date="2026-12-14",
    )
    collector._attach_local_baostock_valuation({"data_as_of": "2026-12-13"})
    assert collector._get_local_baostock_daily_valuation() is None

    assert calls == [
        ("600460", "2026-12-13", "baostock", cutoff),
        ("600460", "2026-12-14", "baostock", cutoff),
    ]


def test_verified_provider_negative_pe_marked_loss(db, monkeypatch):
    # Negative PE remains a valid loss marker when it comes from a provider path.
    collector = FundamentalDataCollector("300750")
    candidate = collector._format_indicators(
        -12.3, 2.0, 100_000_000, 80_000_000,
        data_source="tencent", pe_basis="ttm",
    )
    monkeypatch.setattr(collector, "_get_financial_indicators_tencent", lambda *a, **k: candidate)
    monkeypatch.setattr(collector, "_attach_local_baostock_valuation", lambda value, **_kwargs: value)
    ind = collector.get_financial_indicators()
    assert ind["data_source"] == "tencent"
    assert isinstance(ind["pe"], str) and "亏损" in ind["pe"]
    assert ind["pb"] == 2.0



def test_failed_indicator_sources_return_missing_with_attempt_diagnostics(monkeypatch):
    from analysis import fundamental_data_collector as module

    collector = FundamentalDataCollector("600460", minimal_api_mode=True)
    collector._get_indicators_from_daily_basic = lambda: None
    collector._get_financial_indicators_tencent = lambda: None
    collector._get_financial_indicators_fallback = lambda: None
    collector._get_local_baostock_daily_valuation = lambda: None
    monkeypatch.setattr(
        collector, "_request_get",
        lambda *args, **kwargs: (_ for _ in ()).throw(ConnectionError("fixture provider unavailable")),
    )

    assert collector.get_financial_indicators() is None
    assert collector.last_financial_indicator_attempts == [
        {"source": "daily_basic", "status": "blocked_missing_lineage"},
        {"source": "tencent", "status": "empty"},
        {"source": "eastmoney_stock_get", "status": "error",
         "error_type": "ConnectionError", "reason": "fixture provider unavailable"},
        {"source": "eastmoney_list_fallback", "status": "empty"},
        {"source": "baostock_local_daily_valuation", "status": "missing_or_stale"},
    ]


def test_tushare_daily_basic_fills_only_missing_share_and_free_turnover_fields(monkeypatch):
    from types import SimpleNamespace
    from data_store import tushare_client
    from data_store import source_rights_gate

    requested = {}
    pro = SimpleNamespace(
        daily_basic=lambda **kwargs: (
            requested.update(kwargs)
            or pd.DataFrame([{
                    "ts_code": "600460.SH",
                "trade_date": "20261208",
                "turnover_rate": 2.41,
                "turnover_rate_f": 3.12,
                "total_share": 166406.9,
                "float_share": 166406.9,
                "free_share": 118000.0,
            }])
        ),
        fina_indicator=lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("完整的财务字段无需再次查询 fina_indicator")
        ),
    )
    monkeypatch.setattr(tushare_client, "get_pro", lambda: pro)
    monkeypatch.setattr(tushare_client, "to_ts_code", lambda code: "600460.SH")
    monkeypatch.setenv("TUSHARE_ENABLED", "1")
    monkeypatch.setattr(
        source_rights_gate,
        "check_source_rights",
        lambda *args, **kwargs: SimpleNamespace(allowed=True, reason_code="TEST_OWNER_AUTHORIZED"),
    )
    monkeypatch.setattr(
        "data_store.official_calendar.latest_completed_session",
        lambda *_args, **_kwargs: "2026-12-14",
    )

    collector = FundamentalDataCollector("600460", minimal_api_mode=True)
    incoming = {
        "financial_indicators": {
            "data_as_of": "2026-12-08",
            "pe": 22.0,
            "pb": 2.0,
            "ps_ratio": 2.5,
            "total_market_cap": 40_000_000_000.0,
            "circulation_market_cap": 39_000_000_000.0,
            "turnover_rate": 2.0,
            "turnover_rate_f": float("nan"),
            "total_shares": float("nan"),
            "circulating_shares": None,
            "free_float_shares": None,
            "roe": 8.0,
            "gross_margin": 20.0,
        },
        "financial_reports": {"roe": 8.0, "net_profit_yoy": 3.0},
    }

    result = collector._augment_with_tushare(incoming)
    indicators = result["financial_indicators"]

    assert requested["ts_code"] == "600460.SH"
    assert requested["trade_date"] == "20261208"
    assert "turnover_rate,turnover_rate_f" in requested["fields"]
    assert indicators["turnover_rate"] == 2.0  # preserve the existing observation
    assert indicators["turnover_rate_f"] == 3.12
    assert indicators["turnover_rate_f_data_source"] == "tushare_daily_basic"
    assert indicators["turnover_rate_f_data_as_of"] == "2026-12-08"
    assert indicators["total_shares"] == 166406.9 * 10000
    assert indicators["circulating_shares"] == 166406.9 * 10000
    assert indicators["free_float_shares"] == 118000.0 * 10000
    assert indicators["share_data_source"] == "tushare_daily_basic"
    assert indicators["share_data_as_of"] == "2026-12-08"
    assert indicators["pe"] == 22.0
    assert indicators["pb"] == 2.0


def test_tushare_daily_basic_never_requests_latest_without_review_anchor(monkeypatch):
    from types import SimpleNamespace
    from data_store import tushare_client, source_rights_gate

    def unexpected_request(**kwargs):
        raise AssertionError("daily_basic must have an exact PIT trade_date")

    pro = SimpleNamespace(daily_basic=unexpected_request)
    monkeypatch.setattr(tushare_client, "get_pro", lambda: pro)
    monkeypatch.setattr(tushare_client, "to_ts_code", lambda code: "600460.SH")
    monkeypatch.setattr(
        source_rights_gate, "check_source_rights",
        lambda *args, **kwargs: SimpleNamespace(allowed=True, reason_code="TEST_OWNER_AUTHORIZED"),
    )
    monkeypatch.setenv("TUSHARE_ENABLED", "1")

    result = FundamentalDataCollector("600460", minimal_api_mode=True)._augment_with_tushare({
        "financial_indicators": {"turnover_rate_f": None},
        "financial_reports": {},
    })

    attempts = result["financial_indicator_acquisition"]["attempts"]
    assert attempts[-1]["source"] == "tushare_daily_basic"
    assert attempts[-1]["status"] == "unavailable"
    assert attempts[-1]["requested_as_of"] is None


def test_historical_valuation_cutoff_blocks_live_provider_fallback(monkeypatch):
    collector = FundamentalDataCollector(
        "600460", minimal_api_mode=True,
        valuation_trade_date="2026-12-08",
        valuation_received_at_cutoff="2026-12-08T16:00:00+08:00",
    )
    monkeypatch.setattr(collector, "_get_local_baostock_daily_valuation", lambda: None)
    for name in (
        "_get_indicators_from_daily_basic", "_get_financial_indicators_tencent",
        "_get_financial_indicators_fallback", "_request_get",
    ):
        monkeypatch.setattr(
            collector, name,
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("historical valuation must not call live providers")
            ),
        )

    assert collector.get_financial_indicators() is None
    assert collector.last_financial_indicator_attempts == [
        {"source": "baostock_local_daily_valuation", "status": "missing_or_stale"},
    ]


def test_historical_tushare_augmentation_is_blocked_before_adapter_call(monkeypatch):
    from data_store import data_acquisition_adapter

    monkeypatch.setattr(
        data_acquisition_adapter, "acquire_dataset",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("a live Tushare response cannot satisfy an old receipt cutoff")
        ),
    )
    collector = FundamentalDataCollector(
        "600460", minimal_api_mode=True,
        valuation_trade_date="2026-12-08",
        valuation_received_at_cutoff="2026-12-08T16:00:00+08:00",
    )
    incoming = {"financial_indicators": {"data_as_of": "2026-12-08", "free_float_shares": None}}

    result = collector._augment_with_tushare(incoming)

    assert result["financial_indicators"]["free_float_shares"] is None
    attempt = result["financial_indicator_acquisition"]["attempts"][-1]
    assert attempt["status"] == "blocked_historical_receipt_archive_unavailable"
    assert attempt["requested_as_of"] == "2026-12-08"


def test_tushare_daily_basic_consumer_rejects_cross_day_or_uncontracted_rows(monkeypatch):
    from data_store import data_acquisition_adapter
    from data_store import tushare_client

    monkeypatch.setattr(
        data_acquisition_adapter, "acquire_dataset",
        lambda *args, **kwargs: {
            "status": "ready", "records": [{
                "ts_code": "600460.SH", "trade_date": "2026-12-07",
                "source_id": "tushare_daily_basic",
                "source_contract_version": "tushare-daily-basic-v1",
                "turnover_rate_free_pct": 3.12,
                "total_shares": 1_664_069_000,
                "circulating_shares": 1_664_069_000,
                "free_float_shares": 1_180_000_000,
            }], "providers": [],
        },
    )
    monkeypatch.setattr(tushare_client, "get_pro", lambda: None)
    collector = FundamentalDataCollector("600460", minimal_api_mode=True)
    incoming = {
        "financial_indicators": {
            "data_as_of": "2026-12-08", "pe": 22.0, "pb": 2.0, "pb_ratio": 2.0,
            "turnover_rate_f": float("nan"),
            "total_shares": None, "circulating_shares": None,
            "free_float_shares": None,
        },
        "financial_reports": {"roe": 8.0, "net_profit_yoy": 3.0},
    }

    result = collector._augment_with_tushare(incoming)

    assert pd.isna(result["financial_indicators"]["turnover_rate_f"])
    assert result["financial_indicators"]["total_shares"] is None
    assert result["financial_indicators"]["circulating_shares"] is None
    assert result["financial_indicators"]["free_float_shares"] is None
    attempt = result["financial_indicator_acquisition"]["attempts"][-1]
    assert attempt["status"] == "error"
    assert attempt["reason"] == "provider_row_identity_date_or_contract_mismatch"


def test_tushare_missing_free_share_is_not_derived_from_float_share(monkeypatch):
    from data_store import data_acquisition_adapter

    monkeypatch.setattr(
        data_acquisition_adapter, "acquire_dataset",
        lambda *args, **kwargs: {
            "status": "ready", "records": [{
                "ts_code": "600460.SH", "trade_date": "2026-12-08",
                "source_id": "tushare_daily_basic",
                "source_contract_version": "tushare-daily-basic-v1",
                "total_shares": 1_664_069_000,
                "circulating_shares": 1_664_069_000,
                "free_float_shares": None,
            }], "providers": [],
        },
    )
    collector = FundamentalDataCollector("600460", minimal_api_mode=True)
    result = collector._augment_with_tushare({
        "financial_indicators": {
            "data_as_of": "2026-12-08", "pe": 22.0, "pb": 2.0, "pb_ratio": 2.0,
            "total_shares": None,
            "circulating_shares": None, "free_float_shares": None,
        },
        "financial_reports": {"roe": 8.0, "net_profit_yoy": 3.0},
    })

    indicators = result["financial_indicators"]
    assert indicators["total_shares"] == 1_664_069_000
    assert indicators["circulating_shares"] == 1_664_069_000
    assert indicators["free_float_shares"] is None


def test_missing_financial_fields_are_not_numeric_defaults():
    collector = FundamentalDataCollector("600460", minimal_api_mode=True)
    result = collector._format_indicators(None, None, None, None, data_source="fixture")

    assert all(result[field] is None for field in (
        "pe", "pe_ratio", "pe_value", "pb", "pb_ratio", "ps_ratio",
        "total_market_cap", "circulation_market_cap", "roe", "gross_margin",
    ))
    assert not collector._has_valid_indicator_values(result)



def test_shareholder_endpoint_empty_row_is_unavailable(monkeypatch):
    from types import SimpleNamespace

    collector = FundamentalDataCollector('600460', minimal_api_mode=True)
    monkeypatch.setattr(collector, '_request_get', lambda *a, **kw: SimpleNamespace(
        json=lambda: {'gdrs': [{'END_DATE': '2026-09-30', 'HOLDER_NUM': None,
                              'HOLDER_NUM_CHANGE': None, 'AVG_HOLD_NUM': None}]}
    ))
    assert collector.get_shareholder_info() is None

    monkeypatch.setattr(collector, '_request_get', lambda *a, **kw: SimpleNamespace(
        json=lambda: {'gdrs': [{'END_DATE': '2026-09-30', 'HOLDER_NUM': 125000,
                              'HOLDER_NUM_CHANGE': None, 'AVG_HOLD_NUM': None}]}
    ))
    observed = collector.get_shareholder_info()
    assert observed['shareholder_count'] == 125000
    assert 'institutional_ratio' not in observed


def test_provider_request_clears_unavailable_tls_keylog_path(monkeypatch, tmp_path):
    import os
    from analysis import fundamental_data_collector as module

    missing_path = tmp_path / "removed-capture-tool" / "sslkeylogfile.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(missing_path))
    seen = {}

    class Response:
        def raise_for_status(self):
            return None

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, *args, **kwargs):
            seen["sslkeylogfile"] = os.environ.get("SSLKEYLOGFILE")
            return Response()

    monkeypatch.setattr(module.requests, "Session", Session)
    response = FundamentalDataCollector("600460")._request_get("https://example.invalid")

    assert response is not None
    assert seen["sslkeylogfile"] is None
