from datetime import datetime as RealDateTime, timedelta

import pandas as pd


def test_range_rejects_lagging_sohu_and_uses_exact_tushare(monkeypatch):
    import data_store.tencent_qfq_source as adapter
    import data_store.sohu_daily_source as sohu
    import data_store.reserve_daily_sources as reserve

    class FrozenDateTime(RealDateTime):
        @classmethod
        def now(cls, tz=None):
            return RealDateTime.now(tz).replace(hour=16, minute=0, second=0, microsecond=0)

    monkeypatch.setattr(adapter, "datetime", FrozenDateTime)
    day = FrozenDateTime.now(adapter._SHANGHAI).date().isoformat()
    previous_day = (FrozenDateTime.now(adapter._SHANGHAI).date() - timedelta(days=1)).isoformat()
    symbol = "sh600460"
    payload = {"code": "0", "data": {symbol: {"qfqday": [[day, "10", "10.2", "10.5", "9.8", "100"]]}}}
    monkeypatch.setattr(adapter, "_fetch_tencent_payload", lambda _: (payload, b"tencent-qfq-test"))
    monkeypatch.setattr(
        adapter, "_local_raw_anchor",
        lambda *_: ({"open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
                     "volume": 10000.0, "amount": 5000000.0},
                    {"source": "sina_daily_observation", "source_id": "sina",
                     "payload_sha256": "a" * 64, "received_at": "2026-12-09T08:00:00+00:00",
                     "local_observation": True}),
    )
    monkeypatch.setattr("data_store.source_rights_gate.require_source_rights", lambda *a, **kw: None)
    monkeypatch.setattr("data_store.ohlcv_fetch._daily_calendar_days", lambda *_: ([day.replace("-", "")], True))

    sohu_frame = pd.DataFrame([{
        "timestamps": f"{previous_day} 00:00:00", "open": 10.0, "high": 10.5,
        "low": 9.8, "close": 10.2, "volume": 10000.0, "amount": 5000000.0,
    }])
    sohu_frame.attrs["provider_observation"] = {
        "status": "returned", "endpoint": "https://sohu.example/daily",
        "response_sha256": "b" * 64, "provider_contract_version": "sohu-test-v1",
    }
    monkeypatch.setattr(sohu, "fetch_daily_sohu_raw", lambda *a, **kw: sohu_frame)

    tushare_frame = pd.DataFrame([{
        "timestamps": f"{day} 00:00:00", "open": 10.0, "high": 10.5,
        "low": 9.8, "close": 10.2, "volume": 10000.0, "amount": 5000000.0,
    }])
    monkeypatch.setattr(
        reserve, "fetch_reserve_daily",
        lambda *a, **kw: (tushare_frame, {
            "source": "tushare", "status": "returned", "rows": 1,
            "received_at": "2026-12-09T08:00:00+00:00",
            "provider_observation": {
                "provider_contract_version": "tushare-pro-daily-range-v1",
                "endpoint": "https://api.tushare.pro/daily", "response_sha256": "c" * 64,
            },
        }),
    )

    class IdentityBatch:
        status = "ready"
        records = [{"ts_code": "600460.SH", "is_st": "0", "name": "士兰微", "identity_as_of": day}]
        metadata = {"response_sha256": "d" * 64}

    class IdentityAdapter:
        def __init__(self, source):
            assert source == "sina"

        def acquire(self, *_args, **_kwargs):
            return IdentityBatch()

    monkeypatch.setattr("data_store.security_identity_adapter.WebQuoteSecurityIdentityAdapter", IdentityAdapter)

    frame = adapter.fetch_daily_tencent_range("600460", day, day, purpose="current_review")

    observation = frame.attrs["provider_observation"]
    contract = observation["adjustment_contract"]
    params = contract["parameters"]
    assert len(frame) == 1 and str(frame.iloc[0]["timestamps"])[:10] == day
    assert params["raw_turnover_source_id"] == "tushare"
    assert params["volume_source"] == params["amount_source"] == "tushare_daily_raw"
    assert params["raw_turnover_attempts"][0]["status"] == "session_mismatch"
    assert params["latest_is_st_source_id"] == "sina"
    assert frame.iloc[0]["volume"] == 10000.0
    assert frame.iloc[0]["amount"] == 5000000.0

def test_empty_qfq_result_preserves_diagnostic_keyword_details():
    import data_store.tencent_qfq_source as adapter

    frame = adapter._empty("qfq_range_has_unverified_missing_sessions", missing_session_count=2)
    observation = frame.attrs["provider_observation"]
    assert observation["status"] == "qfq_range_has_unverified_missing_sessions"
    assert observation["missing_session_count"] == 2
    assert observation["provider_contract_version"] == adapter.TENCENT_CONTRACT_VERSION
