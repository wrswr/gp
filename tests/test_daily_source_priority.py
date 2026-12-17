from __future__ import annotations

import pandas as pd
import pytest

from data_store import ohlcv_fetch
from data_store.daily_source_preferences import (
    DEFAULT_DAILY_OHLCV_PRIORITY,
    load_daily_priority,
    normalize_daily_priority,
)
from webui.services.configuration_service import RuntimeConfigurationService


def _one_bar() -> pd.DataFrame:
    return pd.DataFrame([{
        "timestamps": "2026-10-26 00:00:00",
        "open": 10.0,
        "high": 11.0,
        "low": 9.0,
        "close": 10.5,
        "volume": 100.0,
        "amount": 1050.0,
    }])


def test_daily_priority_defaults_to_tushare_last_and_normalizes_invalid_values():
    assert DEFAULT_DAILY_OHLCV_PRIORITY == ("eastmoney", "sina", "baostock", "tushare")
    assert normalize_daily_priority(["tushare", "bogus", "tushare"]) == (
        "tushare", "eastmoney", "sina", "baostock",
    )


def test_daily_priority_is_saved_per_user_and_exposed_in_settings_payload(tmp_path):
    service = RuntimeConfigurationService(
        project_root=tmp_path / "project",
        user_root=tmp_path / "user",
        apply_environment=False,
        use_env_config_dir=False,
    )
    result = service.save_data_source_preferences({
        "daily_ohlcv_priority": ["sina", "eastmoney", "baostock", "tushare"],
    })

    assert result["success"] is True
    assert load_daily_priority(service.user_config_dir) == ("sina", "eastmoney", "baostock", "tushare")
    payload = service.settings_payload()
    assert payload["data_sources"]["daily_ohlcv_priority"] == [
        "sina", "eastmoney", "baostock", "tushare",
    ]
    assert payload["data_sources"]["config_path"].endswith("data_source_preferences.json")
    assert [item["id"] for item in payload["data_sources"]["daily_ohlcv_sources"]] == [
        "eastmoney", "sina", "baostock", "tushare", "pingan_terminal",
    ]


def test_daily_fetch_tries_user_order_and_returns_unavailable_after_all_sources_fail(monkeypatch):
    attempted: list[str] = []

    def unavailable(name):
        def fetch(*_args, **_kwargs):
            attempted.append(name)
            return pd.DataFrame(columns=ohlcv_fetch._CANON)
        return fetch

    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_sina", unavailable("sina"))
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_eastmoney", unavailable("eastmoney"))
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_tushare", unavailable("tushare"))
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_baostock", unavailable("baostock"))
    monkeypatch.setattr(ohlcv_fetch, "fetch_efinance_ohlcv", unavailable("efinance"))
    monkeypatch.setattr(ohlcv_fetch, "source_is_allowed", lambda *_args, **_kwargs: True)

    frame, provenance = ohlcv_fetch._fetch_daily_with_provenance(
        "600000", "20261026", "20261026", require_policy=True,
        source_order=("sina", "eastmoney", "baostock", "tushare"),
    )

    assert attempted == ["sina", "eastmoney", "efinance", "baostock", "tushare"]
    assert frame.empty
    assert provenance["source"] == "unknown"
    assert provenance["permission_state"] == "attempted_unavailable"
    assert provenance["attempted_sources"] == ["sina", "eastmoney", "efinance", "baostock", "tushare"]


def test_daily_fetch_stops_at_first_available_source_in_user_order(monkeypatch):
    attempted: list[str] = []

    def fetch_sina(*_args, **_kwargs):
        attempted.append("sina")
        return _one_bar()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("later source must not be attempted after success")

    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_sina", fetch_sina)
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_eastmoney", forbidden)
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_tushare", forbidden)
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_baostock", forbidden)
    monkeypatch.setattr(ohlcv_fetch, "source_is_allowed", lambda *_args, **_kwargs: True)

    frame, provenance = ohlcv_fetch._fetch_daily_with_provenance(
        "600000", "20261026", "20261026", require_policy=True,
        source_order=("sina", "eastmoney", "baostock", "tushare"),
    )

    assert attempted == ["sina"]
    assert not frame.empty
    assert provenance["source"] == "sina"


def test_baostock_adapter_normalizes_cursor_rows_and_logs_out(monkeypatch):
    from data_store import source_rights_gate

    events = []

    class Login:
        error_code = "0"
        error_msg = ""

    class Cursor:
        error_code = "0"
        error_msg = ""
        fields = ["date", "open", "high", "low", "close", "volume", "amount", "adjustflag"]

        def __init__(self):
            self.rows = iter([["2026-10-26", "10", "11", "9", "10.5", "1000", "10500", "2"]])

        def next(self):
            self.row = next(self.rows, None)
            return self.row is not None

        def get_row_data(self):
            return self.row

    class FakeBaoStock:
        @staticmethod
        def login():
            events.append("login")
            return Login()

        @staticmethod
        def query_history_k_data_plus(symbol, fields, **kwargs):
            events.append((symbol, fields, kwargs))
            return Cursor()

        @staticmethod
        def logout():
            events.append("logout")

    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setitem(__import__("sys").modules, "baostock", FakeBaoStock)

    frame = ohlcv_fetch.fetch_daily_baostock("600000", "20261026", "20261026")

    assert list(frame.columns) == ohlcv_fetch._CANON
    assert frame.iloc[0].to_dict() == {
        "timestamps": "2026-10-26 00:00:00", "open": 10.0, "high": 11.0,
        "low": 9.0, "close": 10.5, "volume": 1000.0, "amount": 10500.0,
    }
    assert events[0] == "login"
    assert events[1][0] == "sh.600000"
    assert events[1][2] == {
        "start_date": "2026-10-26", "end_date": "2026-10-26",
        "frequency": "d", "adjustflag": "2",
    }
    assert events[-1] == "logout"


def test_baostock_rights_gate_runs_before_sdk_import(monkeypatch):
    from data_store import source_rights_gate

    def blocked(*_args, **_kwargs):
        raise PermissionError("W0 pending")

    monkeypatch.setattr(source_rights_gate, "require_source_rights", blocked)
    monkeypatch.setitem(__import__("sys").modules, "baostock", None)
    with pytest.raises(PermissionError, match="W0 pending"):
        ohlcv_fetch.fetch_daily_baostock("600000", "20261026", "20261026")


def test_daily_adapter_maps_chinese_schema_compact_dates_and_lot_volume():
    provider_frame = pd.DataFrame([{
        "日期": 20261026,
        "开盘价": "10.00",
        "最高价": "11.20",
        "最低价": "9.80",
        "收盘价": "10.50",
        "成交量(手)": "1,234",
        "成交额(元)": "12,345.60",
    }])

    normalized = ohlcv_fetch._canonicalize_daily_frame(provider_frame, source="mock-cn")

    assert list(normalized.columns) == ohlcv_fetch._CANON
    assert normalized.loc[0, "timestamps"] == "2026-10-26 00:00:00"
    assert normalized.loc[0, "open"] == 10.0
    assert normalized.loc[0, "volume"] == 123400.0
    assert normalized.loc[0, "amount"] == 12345.6

    ten_thousand_yuan = provider_frame.rename(columns={"成交额(元)": "成交额（万元）"}).copy()
    ten_thousand_yuan["成交额（万元）"] = "1.23456"
    normalized_amount = ohlcv_fetch._canonicalize_daily_frame(ten_thousand_yuan, source="mock-cn-10k")
    assert normalized_amount.loc[0, "amount"] == 12345.6


def test_daily_adapter_accepts_tushare_date_and_vol_aliases_and_drops_only_bad_rows():
    provider_payload = {"data": [
        {"trade_date": "20261026", "open": "10", "high": "11", "low": "9", "close": "10.5", "vol": "100", "amount": "1000"},
        {"trade_date": "not-a-date", "open": "10", "high": "11", "low": "9", "close": "10.5", "vol": "100", "amount": "1000"},
        {"trade_date": "20261027", "open": "bad", "high": "11", "low": "9", "close": "10.5", "vol": "100", "amount": "1000"},
    ]}

    normalized = ohlcv_fetch._canonicalize_daily_frame(provider_payload, source="mock-tushare")

    assert len(normalized) == 1
    assert normalized.iloc[0]["timestamps"] == "2026-10-26 00:00:00"
    assert normalized.iloc[0]["volume"] == 100.0


def test_eastmoney_daily_kline_volume_lots_are_converted_to_canonical_shares():
    payload = {
        "data": {
            "klines": [
                "2026-10-23,9.69,9.53,9.73,9.52,755926,726344396,0,0,0,0"
            ]
        }
    }

    normalized = ohlcv_fetch._parse_em_klines(payload)

    assert normalized.loc[0, "volume"] == 75_592_600.0
    assert normalized.loc[0, "amount"] == 726_344_396.0


def test_sina_missing_amount_stays_unknown_instead_of_becoming_zero(monkeypatch):
    from data_store import source_rights_gate

    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        ohlcv_fetch,
        "_http_get_sina_json",
        lambda *_args, **_kwargs: ([{
            "day": "2026-10-23", "open": "9.69", "high": "9.73",
            "low": "9.52", "close": "9.53", "volume": "75592632",
        }], {"status": "returned", "provider_contract_version": "test"}),
    )

    normalized = ohlcv_fetch.fetch_daily_sina("600000", "20261023", "20261023")

    assert normalized.loc[0, "volume"] == 75_592_632.0
    assert pd.isna(normalized.loc[0, "amount"])


def test_tushare_daily_adapter_converts_lots_and_thousand_yuan(monkeypatch):
    import sys
    from types import SimpleNamespace
    from data_store import source_rights_gate

    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(ohlcv_fetch, "_tushare_token", lambda: "test-token")
    monkeypatch.setattr(ohlcv_fetch, "_TUSHARE_COOLDOWNS", {})
    fake_pro = SimpleNamespace(
        daily=lambda **_kwargs: pd.DataFrame([{
            "trade_date": "20261023", "open": 9.69, "high": 9.73,
            "low": 9.52, "close": 9.53, "vol": 755926,
            "amount": 726344.396,
        }]),
        adj_factor=lambda **_kwargs: pd.DataFrame([{
            "trade_date": "20261023", "adj_factor": 1.25,
        }]),
    )
    fake_ts = SimpleNamespace(
        set_token=lambda _token: None,
        pro_api=lambda: fake_pro,
    )
    monkeypatch.setitem(sys.modules, "tushare", fake_ts)

    normalized = ohlcv_fetch.fetch_daily_tushare("600000", "20261023", "20261023")

    assert normalized.loc[0, "close"] == pytest.approx(9.53)
    assert normalized.loc[0, "volume"] == 75_592_600.0
    assert normalized.loc[0, "amount"] == 726_344_396.0
    assert normalized.attrs["provider_observation"]["provider_endpoints"] == ["daily", "adj_factor"]


@pytest.mark.parametrize(
    ("message", "expected_window"),
    [
        ("接口(adj_factor)频率超限 1次/分钟", 60),
        ("接口(adj_factor)频率超限 1次/小时", 3600),
    ],
)
def test_tushare_rate_limit_classification_has_shared_per_endpoint_cooldown(
    monkeypatch, message, expected_window
):
    import sys
    from types import SimpleNamespace
    from data_store import source_rights_gate

    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(ohlcv_fetch, "_tushare_token", lambda: "test-token")
    monkeypatch.setattr(ohlcv_fetch, "_TUSHARE_COOLDOWNS", {})
    calls = {"daily": 0, "adj_factor": 0}

    def daily(**_kwargs):
        calls["daily"] += 1
        return pd.DataFrame([{
            "trade_date": "20261023", "open": 9.69, "high": 9.73,
            "low": 9.52, "close": 9.53, "vol": 100, "amount": 1000,
        }])

    def adj_factor(**_kwargs):
        calls["adj_factor"] += 1
        raise RuntimeError(message)

    fake_pro = SimpleNamespace(daily=daily, adj_factor=adj_factor)
    monkeypatch.setitem(sys.modules, "tushare", SimpleNamespace(
        set_token=lambda _token: None, pro_api=lambda: fake_pro,
    ))

    first = ohlcv_fetch.fetch_daily_tushare("600460", "20261023", "20261023")
    second = ohlcv_fetch.fetch_daily_tushare("600576", "20261023", "20261023")

    first_observation = first.attrs["provider_observation"]
    second_observation = second.attrs["provider_observation"]
    assert first.empty and second.empty
    assert first_observation["provider_failure_class"] == "rate_limited"
    assert first_observation["provider_endpoint"] == "adj_factor"
    assert first_observation["provider_quota_window_seconds"] == expected_window
    assert second_observation["provider_failure_class"] == "rate_limited_cooldown"
    assert second_observation["provider_endpoint"] == "adj_factor"
    assert calls == {"daily": 1, "adj_factor": 1}


def test_tushare_generic_error_is_not_misclassified_as_rate_limit(monkeypatch):
    import sys
    from types import SimpleNamespace
    from data_store import source_rights_gate

    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(ohlcv_fetch, "_tushare_token", lambda: "test-token")
    monkeypatch.setattr(ohlcv_fetch, "_TUSHARE_COOLDOWNS", {})
    fake_pro = SimpleNamespace(
        daily=lambda **_kwargs: pd.DataFrame([{
            "trade_date": "20261023", "open": 9.69, "high": 9.73,
            "low": 9.52, "close": 9.53, "vol": 100, "amount": 1000,
        }]),
        adj_factor=lambda **_kwargs: (_ for _ in ()).throw(OSError("ERROR.")),
    )
    monkeypatch.setitem(sys.modules, "tushare", SimpleNamespace(
        set_token=lambda _token: None, pro_api=lambda: fake_pro,
    ))

    frame = ohlcv_fetch.fetch_daily_tushare("600460", "20261023", "20261023")

    assert frame.empty
    assert frame.attrs["provider_observation"]["provider_failure_class"] == "provider_error"
    assert frame.attrs["provider_observation"]["provider_endpoint"] == "adj_factor"
    assert not ohlcv_fetch._TUSHARE_COOLDOWNS


def test_daily_source_chain_keeps_tushare_limit_reason_and_uses_allowed_next_source(monkeypatch):
    limited = pd.DataFrame(columns=ohlcv_fetch._CANON)
    limited.attrs["provider_observation"] = {
        "provider_failure_class": "rate_limited",
        "provider_endpoint": "adj_factor",
        "provider_quota_window_seconds": 3600,
        "provider_retry_after_seconds": 3599,
    }
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_tushare", lambda *_args, **_kwargs: limited.copy())
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_sina", lambda *_args, **_kwargs: _one_bar())
    monkeypatch.setattr(ohlcv_fetch, "source_is_allowed", lambda *_args, **_kwargs: True)

    frame, provenance = ohlcv_fetch._fetch_daily_with_provenance(
        "600460", "20261026", "20261026", require_policy=True,
        source_order=("tushare", "sina"),
    )

    assert not frame.empty
    assert provenance["source"] == "sina"
    assert provenance["source_attempts"][0]["status"] == "rate_limited"
    assert provenance["source_attempts"][0]["provider_endpoint"] == "adj_factor"
    assert provenance["source_attempts"][0]["provider_quota_window_seconds"] == 3600


def test_efinance_eastmoney_kline_adapter_converts_lots_and_keeps_missing_amount(monkeypatch):
    import sys
    from types import SimpleNamespace
    from data_store import efinance_fallback, source_rights_gate

    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(efinance_fallback, "_bound_efinance_http", lambda: None)
    fake_ef = SimpleNamespace(stock=SimpleNamespace(get_quote_history=lambda *_args, **_kwargs: pd.DataFrame([{
        "日期": "2026-10-23", "开盘": 9.69, "最高": 9.73,
        "最低": 9.52, "收盘": 9.53, "成交量": 755926,
    }])))
    monkeypatch.setitem(sys.modules, "efinance", fake_ef)

    normalized = efinance_fallback._fetch_sync("600000", "20261023", "20261023", 101)

    assert normalized.loc[0, "volume"] == 75_592_600.0
    assert pd.isna(normalized.loc[0, "amount"])


def test_daily_source_chain_adapts_provider_schema_before_fallback(monkeypatch):
    provider_frame = pd.DataFrame([{
        "date": "2026/10/26",
        "open": "10.0",
        "high": "11.0",
        "low": "9.0",
        "close": "10.5",
        "volume": "1,000",
        "amount": "10,500",
    }])
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_sina", lambda *_args, **_kwargs: provider_frame)
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_eastmoney", lambda *_args, **_kwargs: pytest.fail("fallback must not run"))
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_tushare", lambda *_args, **_kwargs: pytest.fail("fallback must not run"))
    monkeypatch.setattr(ohlcv_fetch, "fetch_efinance_ohlcv", lambda *_args, **_kwargs: pytest.fail("fallback must not run"))
    monkeypatch.setattr(ohlcv_fetch, "source_is_allowed", lambda *_args, **_kwargs: True)

    normalized, provenance = ohlcv_fetch._fetch_daily_with_provenance(
        "600000", "20261026", "20261026", require_policy=True,
        source_order=("sina", "eastmoney", "tushare"),
    )

    assert list(normalized.columns) == ohlcv_fetch._CANON
    assert normalized.loc[0, "timestamps"] == "2026-10-26 00:00:00"
    assert provenance["source"] == "sina"


def test_eastmoney_fallback_passes_review_scope_and_deadline_to_efinance(monkeypatch):
    import time

    calls = []
    monkeypatch.setattr(
        ohlcv_fetch, "fetch_daily_eastmoney",
        lambda *_args, **_kwargs: pd.DataFrame(columns=ohlcv_fetch._CANON),
    )
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_sina", lambda *_args, **_kwargs: pytest.fail("Sina is later"))
    monkeypatch.setattr(ohlcv_fetch, "source_is_allowed", lambda *_args, **_kwargs: True)

    def efinance(code, start, end, *, klt, purpose, deadline_at):
        calls.append((code, start, end, klt, purpose, deadline_at))
        return _one_bar()

    monkeypatch.setattr(ohlcv_fetch, "fetch_efinance_ohlcv", efinance)
    deadline = time.monotonic() + 20
    frame, provenance = ohlcv_fetch._fetch_daily_with_provenance(
        "600000", "20261026", "20261026", require_policy=True,
        purpose="current_review", source_order=("eastmoney",), deadline_at=deadline,
    )

    assert not frame.empty
    assert provenance["source"] == "efinance"
    assert calls == [("600000", "20261026", "20261026", 101, "current_review", deadline)]

def test_sina_rejects_missing_or_invalid_required_high_low_without_synthesis(monkeypatch):
    from data_store import source_rights_gate

    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        ohlcv_fetch, "_http_get_sina_json",
        lambda *_args, **_kwargs: ([
            {"day": "2026-10-23", "open": "9.69", "high": "", "low": "9.52", "close": "9.53", "volume": "100"},
            {"day": "2026-10-24", "open": "9.69", "high": "9.60", "low": "9.70", "close": "9.53", "volume": "100"},
        ], {"status": "returned"}),
    )
    frame = ohlcv_fetch.fetch_daily_sina("600000", "20261023", "20261024")
    assert frame.empty
    assert frame.attrs["provider_observation"]["rejected_rows_missing_or_invalid_required_ohlc"] == 2
