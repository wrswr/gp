"""Ordinary review follows actual online timestamps, never an opening-day gate."""
from datetime import timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from data_store import connection, kline_range_contract, ohlcv_fetch, ohlcv_repo
from tests.test_source_access_settings import app_module


@pytest.fixture
def daily_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "data.sqlite"))
    monkeypatch.setattr(kline_range_contract, "w0_source_policy", lambda _r: True)
    monkeypatch.setattr(ohlcv_fetch, "_daily_calendar_days", lambda *_a: pytest.fail("calendar must not gate current review"))
    connection.reset_for_testing()
    yield
    connection.reset_for_testing()


def frame(day, price=10):
    return pd.DataFrame([{"timestamps": pd.Timestamp(day), "open": price, "high": price+1,
                          "low": price-1, "close": price+0.5, "volume": 100, "amount": 1000}])


def fake_fetch(monkeypatch, records):
    calls=[]
    def fetch(code, start, end, **_kwargs):
        calls.append((code,start,end))
        return records.copy(), {"source": "sina", "requested_start": start, "requested_end": end,
            "received_at": pd.Timestamp.now(tz="UTC").isoformat(),
            "adjustment_contract": {"provider": "sina", "adjustment_mode": "raw", "parameters": {},
                                    "basis_reference_status": "known", "basis_reference": "unadjusted"}}
    monkeypatch.setattr(ohlcv_fetch,"_fetch_daily_with_provenance",fetch)
    return calls


def test_latest_daily_observation_is_returned_and_saved_without_stale_cache_merge(daily_env, monkeypatch):
    today=pd.Timestamp.now(tz="Asia/Shanghai").date()
    old=frame(today-timedelta(days=4),99)
    from data_store.data_coverage_repo import record_observation_and_merge
    record_observation_and_merge(code="600460", frequency="1d", frame=old, received_at=pd.Timestamp.now(tz="UTC").isoformat(), source="sina", adjustment_contract={"provider":"sina", "adjustment_mode":"raw", "parameters":{}, "basis_reference_status":"known", "basis_reference":"unadjusted"}, requested_start=str(today-timedelta(days=10)), requested_end=str(today))
    latest=frame(today-timedelta(days=3),10)
    calls=fake_fetch(monkeypatch,latest)
    result, meta=ohlcv_fetch.ensure_daily_with_meta("600460",str(today-timedelta(days=10)),str(today),purpose="current_review")
    assert len(calls)==1 and len(result)==1
    assert result.close.iloc[0]==10.5
    assert meta["data_as_of"][:10]==str(today-timedelta(days=3))
    assert meta["online_observed"] and meta["observation_batch_ids"]
    assert meta["coverage"]["coverage_complete"] is False
    assert meta["calendar_coverage_known"] is False
    assert result.attrs["market_data"]["received_at"] == meta["received_at"]


@pytest.mark.parametrize("kind", ["empty", "future", "persistence_failure"])
def test_failed_online_observation_never_returns_cached_analysis_input(daily_env, monkeypatch, kind):
    today=pd.Timestamp.now(tz="Asia/Shanghai").date()
    ohlcv_repo.upsert_df("600460","1d",frame(today-timedelta(days=2),99))
    records=frame(today+timedelta(days=2)) if kind=="future" else frame(today-timedelta(days=1))
    if kind=="empty": records=records.iloc[:0]
    fake_fetch(monkeypatch,records)
    if kind=="persistence_failure":
        from data_store import data_coverage_repo
        monkeypatch.setattr(data_coverage_repo,"record_observation_and_merge",lambda **_k: (_ for _ in ()).throw(OSError("disk unavailable")))
    with pytest.raises(ohlcv_fetch.DailyRangeUnavailableError):
        ohlcv_fetch.ensure_daily_with_meta("600460",str(today-timedelta(days=10)),str(today),purpose="current_review")


def test_unknown_basis_current_review_is_persisted_as_observation_and_returned(daily_env, monkeypatch):
    today = pd.Timestamp.now(tz="Asia/Shanghai").date()
    records = frame(today - timedelta(days=1), 10)
    provenance = {
        "source": "sina",
        "requested_start": str(today - timedelta(days=10)),
        "requested_end": str(today),
        "received_at": pd.Timestamp.now(tz="UTC").isoformat(),
        "adjustment_contract": {
            "provider": "sina",
            "adjustment_mode": "unknown",
            "parameters": {"format": "sina-test-v1"},
            "basis_reference_status": "unknown",
            "basis_reference": None,
        },
    }
    monkeypatch.setattr(
        ohlcv_fetch, "_fetch_daily_with_provenance",
        lambda *_a, **_kw: (records.copy(), provenance),
    )

    result, metadata = ohlcv_fetch.ensure_daily_with_meta(
        "600460", str(today - timedelta(days=10)), str(today), purpose="current_review",
    )

    assert len(result) == 1
    assert result["close"].iloc[0] == 10.5
    assert metadata["online_observed"] is True
    assert metadata["observation_batch_ids"]
    assert metadata["adjustment_basis"]["status"] == "unknown"
    assert metadata["adjustment_basis"]["source_contracts"][0]["source"] == "sina"
    assert ohlcv_repo.load_dataframe("600460", "1d").empty

    from data_store.connection import get_conn
    batch = get_conn().execute(
        "SELECT persist_status, adjustment_contract_status FROM ohlcv_observation_batch WHERE batch_id=?",
        (metadata["observation_batch_ids"][0],),
    ).fetchone()
    assert tuple(batch) == ("raw_only", "unknown")


def test_quote_uses_provider_cutoff_with_no_calendar_or_today_requirement(app_module, monkeypatch):
    from data_store import calendar_repo, source_rights_gate
    monkeypatch.setattr(calendar_repo,"get_conn",lambda: pytest.fail("calendar must not be consulted"))
    monkeypatch.setattr(source_rights_gate,"check_source_rights",lambda **_k: SimpleNamespace(allowed=True,reason_code="TEST"))
    captured={}
    def quotes(codes,**kwargs):
        captured.update(kwargs)
        return {codes[0]:{"price":10,"quote_date":"2026-10-23","quote_at":"2026-10-23T15:00:00+08:00","source":"tencent"}}
    monkeypatch.setattr(app_module.webui_core.WATCHLIST_SERVICE,"quotes",quotes)
    quote,error=app_module.webui_core._online_quote_for_analysis("600460")
    assert error is None and quote["data_as_of"]=="2026-10-23T15:00:00+08:00"
    assert "required_date" not in captured and captured["purpose"]=="current_review"


@pytest.mark.parametrize("quote", [{}, {"price": 0, "quote_date": "2026-10-23"},
    {"price": 10}, {"price": float('nan'), "quote_date": "2026-10-23"},
    {"price": 10, "quote_date": "2099-01-01"}])
def test_invalid_or_missing_online_quote_still_stops_analysis(app_module, monkeypatch, quote):
    from data_store import source_rights_gate
    monkeypatch.setattr(source_rights_gate,"check_source_rights",lambda **_k:SimpleNamespace(allowed=True,reason_code="TEST"))
    monkeypatch.setattr(app_module.webui_core.WATCHLIST_SERVICE,"quotes",lambda *_a,**_k:{"600460":quote})
    value,error=app_module.webui_core._online_quote_for_analysis("600460")
    assert value is None and error


def test_old_minute_observations_remain_chartable_without_new_live_forecast(app_module,monkeypatch):
    core=app_module.webui_core
    monkeypatch.setattr(core,"_online_quote_for_analysis",lambda _c: ({"price":10,"data_as_of":"2026-10-23"},None))
    captured={}
    rows=[{"date":"2026-10-23 14:55:00","open":10,"high":11,"low":9,"close":10,"volume":1},
          {"date":"2026-10-23 15:00:00","open":10,"high":11,"low":9,"close":10.2,"volume":1}]
    def kline(_code,**kwargs):
        captured.update(kwargs)
        return {"records":rows,"source":"sina","available":True,"data_stale":False,"bar_timestamp_convention":"end"},None
    monkeypatch.setattr(core,"_get_stock_kline_payload",kline)
    monkeypatch.setattr(core.INTRADAY_REVIEW_SERVICE,"snapshot",lambda *_a,**_k:{})
    monkeypatch.setattr(core,"analyze_intraday_entry",lambda *_a,**_k:{"state":"outside_session","bar_count":0,"summary":"按截止时点回看"})
    def collect(*_a,**kwargs):
        assert kwargs["allow_forecast"] is False
        return {"prediction_available":False,"action":{}}
    monkeypatch.setattr(core,"collect_intraday_prediction_sample",collect)
    result,error=core._intraday_review_payload("600460")
    assert error is None
    result=result["data"]
    assert result["trend_records"]==rows
    assert result["data_as_of"]=="2026-10-23 15:00:00"
    assert captured["purpose"]=="display_history" and captured["force_refresh"] is True
    assert result["current_session_closed_bar_available"] is False


def test_journal_api_returns_real_bars_for_saved_date_and_forces_refresh(app_module,monkeypatch):
    from robyn.testing import TestClient
    journal=app_module.intraday_forecast_journal
    monkeypatch.setattr(journal,"list_day",lambda _day:[{"code":"600460"}])
    monkeypatch.setattr(journal,"review_day",lambda day,bars:{"trade_date":day,"snapshots":[],"snapshot_count":0})
    row={"date":"2026-10-23 15:00:00","open":10,"high":11,"low":9,"close":10.2,"volume":5}
    def fetch(_code,**kwargs):
        assert kwargs["force_refresh"] is True
        return {"records":[row],"data_stale":False,"source":"sina","bar_timestamp_convention":"end"},None
    monkeypatch.setattr(app_module.webui_core,"_get_stock_kline_payload",fetch)
    with TestClient(app_module.app) as client:
        result=client.get("/api/intraday-forecast-journal/2026-10-23").json()["data"]
    assert result["actual_records_by_code"]["600460"]==[row]
    assert result["actual_meta_by_code"]["600460"]["source"]=="sina"





def test_online_current_batch_is_independent_of_unknown_legacy_basis(daily_env, monkeypatch):
    today=pd.Timestamp.now(tz='Asia/Shanghai').date()
    old=frame(today-timedelta(days=4),99)
    ohlcv_repo.upsert_df('600460','1d',old)
    fake_fetch(monkeypatch,frame(today-timedelta(days=1),10))
    result,meta=ohlcv_fetch.ensure_daily_with_meta('600460',str(today-timedelta(days=10)),str(today),purpose='current_review')
    assert len(result)==1 and result.close.iloc[0]==10.5
    assert meta['observation_batch_ids']
    cached=ohlcv_repo.load_dataframe('600460','1d')
    assert len(cached)==1 and cached.close.iloc[0]==99.5

