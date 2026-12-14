import datetime
import copy
import time

import pytest

from data_store import kline_cache_repo
from webui.services.kline_service import StockKlineService
from webui.services.capture_kline_service import StockKlineService as CaptureKlineService


@pytest.fixture(autouse=True)
def _isolate_provider_cache(monkeypatch):
    """Keep provider-cache tests independent from the developer's SQLite data."""
    cache = {}

    def get(code, interval, source="sina"):
        item = cache.get((source, str(code).zfill(6), str(interval)))
        return (copy.deepcopy(item[0]), item[1]) if item else (None, None)

    def set_(code, interval, payload, source="sina"):
        cache[(source, str(code).zfill(6), str(interval))] = (copy.deepcopy(payload), time.time())

    monkeypatch.setattr(kline_cache_repo, "get", get)
    monkeypatch.setattr(kline_cache_repo, "set_", set_)
    monkeypatch.setattr(kline_cache_repo, "prune_older_than", lambda: 0)
    return cache


class StubKlineService(StockKlineService):
    def __init__(self, records=None, error=None):
        super().__init__("unused")
        self.records = records if records is not None else []
        self.error = error

    def load_local_kline(self, stock_code, period, limit):
        return [], None

    def fetch_sina_kline(self, stock_code, period, limit):
        if self.error:
            raise self.error
        return self.records, ""

    def fetch_efinance_kline(self, stock_code, period, limit):
        # Unit tests must not use the live fallback provider.
        return []


def test_sina_symbol_and_scale_mapping():
    assert StockKlineService.sina_symbol_for_code("600000") == "sh600000"
    assert StockKlineService.sina_symbol_for_code("000001") == "sz000001"
    assert StockKlineService.sina_symbol_for_code("830000") == "bj830000"
    assert StockKlineService.period_to_sina_scale("1h") == "60"
    assert StockKlineService.period_to_sina_scale("daily") == "240"


def test_efinance_fallback_is_persisted_and_reused_by_source(_isolate_provider_cache, monkeypatch):
    service = StubKlineService()
    fetches = []

    def fetch(code, period, limit):
        fetches.append((code, period, limit))
        return [{"date": "2026-10-23 10:00:00", "close": 10.5}]

    monkeypatch.setattr(service, "fetch_efinance_kline", fetch)
    first, first_meta = service._fetch_efinance_kline_cached("600000", "5m", 20)
    second, second_meta = service._fetch_efinance_kline_cached("600000", "5m", 20)

    assert len(first) == len(second) == 1
    assert first_meta["cache_status"] == "seeded"
    assert second_meta["cache_status"] == "hit"
    assert second_meta["cache_source"] == "efinance"
    assert len(fetches) == 1
    # Sina and efinance cache namespaces remain distinct even for same symbol/interval.
    assert ("efinance", "600000", "5") in _isolate_provider_cache
    assert ("sina", "600000", "5") not in _isolate_provider_cache


def test_efinance_failure_returns_stale_persisted_records(_isolate_provider_cache, monkeypatch):
    service = StubKlineService()
    monkeypatch.setattr(service, "fetch_efinance_kline", lambda *_: [
        {"date": "2026-10-23 10:00:00", "close": 10.5}
    ])
    service._fetch_efinance_kline_cached("600001", "5m", 20)
    monkeypatch.setattr(kline_cache_repo, "get", lambda code, interval, source="sina": (
        {"schema_version": 1, "records": [{"date": "2026-10-23 10:00:00", "close": 10.5}]},
        time.time() - 120,
    ) if source == "efinance" else (None, None))
    monkeypatch.setattr(service, "fetch_efinance_kline", lambda *_: [])

    records, meta = service._fetch_efinance_kline_cached("600001", "5m", 20)
    assert records[0]["close"] == 10.5
    assert meta["cache_status"] == "stale_fallback"
    assert meta["data_stale"] is True


def test_parse_sina_klines_calculates_pct_change():
    records = StockKlineService.parse_sina_klines(
        [
            {"day": "2026-05-19", "open": "10", "close": "10", "high": "11", "low": "9"},
            {"day": "2026-05-20", "open": "10", "close": "11", "high": "11", "low": "10"},
        ]
    )

    assert records[0]["pct_chg"] == 0.0
    assert records[1]["pct_chg"] == 10.0


def test_local_frame_does_not_treat_open_to_close_as_daily_pct_or_missing_volume_as_zero():
    import pandas as pd

    records = CaptureKlineService.frame_to_kline_records(pd.DataFrame([{
        "date": "2026-11-10", "open": 10.0, "high": 12.0,
        "low": 9.5, "close": 11.0,
    }]), 10)

    assert records[0]["pct_chg"] is None
    assert records[0]["volume"] is None
    assert records[0]["amount"] is None


def test_get_payload_validates_code_without_network():
    service = StubKlineService()

    payload, error = service.get_payload("bad")

    assert payload is None
    assert error == "Invalid stock code"


def test_get_payload_handles_sina_success_and_failure():
    service = StubKlineService(records=[{"date": "2026-05-20", "open": 1, "close": 1}])
    fail_service = StubKlineService(error=RuntimeError("offline"))

    payload, error = service.get_payload("600000", limit="999")
    failed, failed_error = fail_service.get_payload("000001")

    assert error is None
    assert payload["source"] == "sina"
    assert payload["available"] is True
    assert failed_error is None
    assert failed["available"] is False
    assert "暂无K线数据" in failed["message"]
    # Provider exceptions are intentionally swallowed by the stale-cache
    # fallback layer; the public response does not expose upstream internals.
    assert "detail" not in failed


def _today_str() -> str:
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()


def test_apply_realtime_quote_updates_today_bar():
    """最后一根是当日bar时，用实时价改写 close/high/pct_chg。"""
    records = [
        {"date": "2026-06-01", "open": 10, "close": 10.0, "high": 10.5, "low": 9.5, "pct_chg": 0.0},
        {"date": "2026-06-02", "open": 10, "close": 10.2, "high": 10.3, "low": 9.9, "pct_chg": 2.0},
    ]

    applied = StockKlineService._apply_quote_to_records(
        records, {"price": 10.8, "change_pct": 5.88}, "2026-06-02"
    )

    assert applied is True
    assert records[-1]["close"] == 10.8
    assert records[-1]["high"] == 10.8  # 实时价高于原高点，须顶上去
    assert records[-1]["pct_chg"] == 5.88  # 用报价的当日涨跌幅(对昨收)


def test_apply_realtime_quote_skips_when_last_bar_not_today():
    """当日bar尚未生成(盘前/隔日)时不伪造，原样保留。"""
    records = [{"date": "2026-06-02", "open": 10, "close": 10.2, "high": 10.3, "low": 9.9}]

    applied = StockKlineService._apply_quote_to_records(
        records, {"price": 11.0, "change_pct": 7.8}, "2026-06-03"
    )

    assert applied is False
    assert records[-1]["close"] == 10.2


def test_apply_realtime_quote_ignores_zero_price():
    """0 价 = 停牌/无效，按未取到处理。"""
    records = [{"date": "2026-06-03", "open": 10, "close": 10.2, "high": 10.3, "low": 9.9}]

    assert StockKlineService._apply_quote_to_records(records, {"price": 0}, "2026-06-03") is False


def test_get_payload_attaches_and_applies_realtime_quote():
    today = _today_str()
    service = StubKlineService(
        records=[{"date": today, "open": 1.0, "close": 1.0, "high": 1.0, "low": 1.0, "pct_chg": 0.0}]
    )
    service.set_quote_provider(
        lambda codes: {"600000": {"name": "测试股", "price": 1.5, "change_pct": 50.0,
                                   "change_amount": 0.5, "source": "fixture", "quote_date": today,
                                   "post_close_verified": True, "market_session_status": "verified",
                                   "forecast_input_allowed": True}}
    )

    payload, error = service.get_payload("600000")

    assert error is None
    assert payload["quoted"] is True
    assert payload["quote"]["price"] == 1.5
    assert payload["quote"]["applied"] is True
    assert payload["quote_updated_at"]
    assert payload["quote"]["received_at"].endswith("+00:00")
    assert payload["quote"]["source"] == "fixture"
    assert payload["quote"]["quote_date"] == today
    assert payload["quote"]["market_session_status"] == "unverified"
    assert payload["quote"]["post_close_verified"] is False
    assert payload["quote"]["forecast_input_allowed"] is False
    assert payload["records"][-1]["close"] == 1.5  # 当日bar被实时价改写
    assert payload["provider_last_bar"]["date"] == today
    assert payload["provider_last_bar"]["close"] == 1.0  # 预览恢复用的原始bar未被报价改写
    assert payload["name"] == "测试股"  # 报价名回填


def test_get_payload_attaches_quote_without_applying_when_bar_stale():
    """最后一根不是当日bar：附带实时价徽章，但不改写K线。"""
    service = StubKlineService(
        records=[{"date": "2026-06-02", "open": 1.0, "close": 1.0, "high": 1.0, "low": 1.0}]
    )
    service.set_quote_provider(lambda codes: {"600000": {"price": 1.5, "change_pct": 50.0}})

    payload, _ = service.get_payload("600000")

    assert payload["quoted"] is True
    assert payload["quote"]["applied"] is False
    assert payload["records"][-1]["close"] == 1.0  # 未改写


def test_get_payload_survives_quote_provider_failure():
    """报价源异常时静默降级，绝不阻断K线。"""
    service = StubKlineService(
        records=[{"date": "2026-06-02", "open": 1.0, "close": 1.0, "high": 1.0, "low": 1.0}]
    )

    def boom(codes):
        raise RuntimeError("quote offline")

    service.set_quote_provider(boom)

    payload, error = service.get_payload("600000")

    assert error is None
    assert payload["available"] is True
    assert payload["quoted"] is False
    assert payload["quote"] is None


def test_get_payload_without_quote_provider_is_unquoted():
    service = StubKlineService(records=[{"date": "2026-06-02", "open": 1.0, "close": 1.0}])

    payload, _ = service.get_payload("600000")

    assert payload["quoted"] is False
    assert payload["quote"] is None


class CountingKlineService(StubKlineService):
    def __init__(self, records=None):
        super().__init__(records=records)
        self.fetch_calls = 0

    def fetch_sina_kline(self, stock_code, period, limit):
        self.fetch_calls += 1
        return super().fetch_sina_kline(stock_code, period, limit)


def test_get_payload_uses_persistent_provider_cache_within_ttl():
    """Fresh persisted provider data is reused without another Sina request."""
    service = CountingKlineService(
        records=[{"date": "2026-06-02", "open": 1.0, "close": 2.0, "high": 2.0, "low": 1.0}]
    )

    first, _ = service.get_payload("600000")
    second, _ = service.get_payload("600000")

    assert service.fetch_calls == 1
    assert second["records"] == first["records"]


def test_get_payload_cache_returns_independent_copies():
    """实时报价叠加会就地改写records，缓存命中必须返回独立副本。"""
    service = CountingKlineService(
        records=[{"date": "2026-06-02", "open": 1.0, "close": 2.0, "high": 2.0, "low": 1.0}]
    )

    first, _ = service.get_payload("600000")
    first["records"][-1]["close"] = 999.0
    second, _ = service.get_payload("600000")

    assert second["records"][-1]["close"] == 2.0


def test_get_payload_cache_expires_after_ttl(_isolate_provider_cache):
    service = CountingKlineService(
        records=[{"date": "2026-06-02", "open": 1.0, "close": 2.0, "high": 2.0, "low": 1.0}]
    )

    service.get_payload("600000")
    for key, (payload, fetched_at) in list(_isolate_provider_cache.items()):
        _isolate_provider_cache[key] = (payload, fetched_at - service.SINA_CACHE_TTL - 1)
    service.get_payload("600000")

    assert service.fetch_calls == 2


def test_get_payload_cache_reused_across_limits_but_separate_periods():
    service = CountingKlineService(
        records=[
            {"date": f"2026-06-{day:02d}", "open": 1.0, "close": 2.0,
             "high": 2.0, "low": 1.0}
            for day in range(1, 29)
        ]
    )

    service.get_payload("600000", limit=120)
    service.get_payload("600000", limit=240)
    service.get_payload("600000", period="60m", limit=120)

    assert service.fetch_calls == 2


def test_get_payload_does_not_cache_failures():
    service = CountingKlineService(records=[])

    service.get_payload("600000")
    service.get_payload("600000")

    assert service.fetch_calls == 2


def test_force_refresh_bypasses_warm_provider_cache(_isolate_provider_cache, monkeypatch):
    service = StubKlineService()
    rows = [{"date": "2026-10-23", "close": 10.5}]
    calls = []
    monkeypatch.setattr(service, "fetch_sina_kline", lambda *args: (calls.append(args) or (rows, "")))
    service._fetch_sina_kline_cached("600000", "daily", 1)
    service._fetch_sina_kline_cached("600000", "daily", 1)
    assert len(calls) == 1
    service._fetch_sina_kline_cached("600000", "daily", 1, force_refresh=True)
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("suspended_sessions", "bar_dates", "expected_latest", "complete", "missing"),
    [
        (["2026-12-09"], ["2026-12-08", "2026-12-10"], "2026-12-10", True, []),
        ([], ["2026-12-08", "2026-12-10"], "2026-12-10", False, ["20261209"]),
        (["2026-12-10"], ["2026-12-08", "2026-12-09"], "2026-12-09", True, []),
    ],
)
def test_current_review_qfq_coverage_excludes_only_verified_suspensions(
    monkeypatch, suspended_sessions, bar_dates, expected_latest, complete, missing,
):
    import pandas as pd
    import webui.services.capture_kline_service as capture_module
    from data_store import daily_market_data_service, official_calendar

    monkeypatch.setattr(capture_module, "_expected_latest_eod_session", lambda _now: "2026-12-10")
    monkeypatch.setattr(
        official_calendar,
        "calendar_rows",
        lambda *_args: ([('20261208', 1), ('20261209', 1), ('20261210', 1)], {"version": "test-calendar"}),
    )
    frame = pd.DataFrame([
        {"timestamps": day, "open": 10.0, "high": 10.5, "low": 9.5, "close": 10.2,
         "volume": 1000, "amount": 10000}
        for day in bar_dates
    ])
    monkeypatch.setattr(
        daily_market_data_service,
        "get_daily",
        lambda *_args, **_kwargs: (frame, {
            "source": "baostock",
            "data_stale": False,
            "cache_status": "hit",
            "adjustment_contract": {
                "source": "baostock",
                "adjustment_mode": "qfq",
                "basis_reference_status": "known",
                "basis_reference": "front_adjusted_as_of_2026-12-10",
            },
            "suspended_sessions": suspended_sessions,
            "status_conflict_sessions": [],
        }),
    )

    service = CaptureKlineService(".")
    payload = service._local_qfq_current_review_payload("002647", "daily", 3)

    assert payload is not None
    coverage = payload["range_coverage"]
    assert coverage["complete"] is complete
    assert coverage["missing_ranges"] == missing
    assert coverage["expected_latest_stock_session"] == expected_latest
    assert payload["data_stale"] is False
