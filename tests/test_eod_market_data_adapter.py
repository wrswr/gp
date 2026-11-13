import pandas as pd

from data_store import eod_market_data_adapter as adapter


def test_eod_adapter_keeps_other_free_source_running_after_provider_circuit_opens(monkeypatch):
    monkeypatch.setattr(adapter.time, "sleep", lambda _seconds: None)
    calls = {"eastmoney": 0, "sina": 0, "pingan_terminal": 0, "tushare": 0}

    def fake_fetch(code, start, end, *, source_order, **_kwargs):
        source = source_order[0]
        calls[source] += 1
        if source == "eastmoney":
            raise RuntimeError("upstream unavailable")
        if source == "pingan_terminal":
            return pd.DataFrame(), {
                "source": "unknown",
                "source_attempts": [{"source": source, "status": "empty_or_invalid", "row_count": 0}],
                "adjustment_contract": {},
                "received_at": "2026-11-12T08:00:00+00:00",
            }
        frame = pd.DataFrame([{
            "timestamps": f"{start[:4]}-{start[4:6]}-{start[6:]} 00:00:00",
            "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
            "volume": 1000.0, "amount": None, "pct_chg": None,
        }])
        return frame, {
            "source": source,
            "source_attempts": [{"source": source, "status": "returned", "row_count": 1}],
            "adjustment_contract": {
                "provider": "sina_daily_kline", "adjustment_mode": "raw",
                "basis_reference_status": "known", "basis_reference": "unadjusted",
            },
            "received_at": "2026-11-12T08:00:00+00:00",
        }

    monkeypatch.setattr("data_store.ohlcv_fetch._fetch_daily_with_provenance", fake_fetch)
    roster = [{"ts_code": f"00000{i}.SZ", "status": "active"} for i in range(1, 6)]
    result = adapter.fetch_eod_daily_batch(
        "20261112", roster,
        source_order=("eastmoney", "sina", "pingan_terminal", "tushare", "baostock"),
        roster_metadata={"source": "test_snapshot", "snapshot_id": "snapshot-1"},
    )

    assert calls == {"eastmoney": 3, "sina": 5, "pingan_terminal": 5, "tushare": 0}
    assert result["status"] == "success"
    assert result["permission_status"] == "verified"
    assert len(result["rows"]) == 5
    assert result["params"]["roster_source"]["snapshot_id"] == "snapshot-1"
    assert result["source_details"]["circuit_open_sources"]["eastmoney"] == "three_consecutive_provider_errors"
    assert result["source_details"]["providers"]["eastmoney"]["circuit_open"] == 2
    assert result["field_coverage"]["missing_field_counts"]["amount"] == 5


def test_eod_adapter_unions_rows_from_any_selected_free_source(monkeypatch):
    monkeypatch.setattr(adapter.time, "sleep", lambda _seconds: None)

    def fake_fetch(code, start, end, *, source_order, **_kwargs):
        source = source_order[0]
        frame = pd.DataFrame([{
            "timestamps": f"{start[:4]}-{start[4:6]}-{start[6:]} 00:00:00",
            "open": 2.0, "high": 2.2, "low": 1.9, "close": 2.1,
            "volume": 20.0,
        }]) if (code, source) == ("600001", "sina") else pd.DataFrame()
        attempts = [{"source": source, "status": "returned" if not frame.empty else "empty_or_invalid", "row_count": len(frame)}]
        return frame, {
            "source": source, "source_attempts": attempts,
            "adjustment_contract": {
                "provider": "sina_daily_kline", "adjustment_mode": "raw",
                "basis_reference_status": "known", "basis_reference": "unadjusted",
            },
            "received_at": "2026-11-12T08:00:00+00:00",
        }

    monkeypatch.setattr("data_store.ohlcv_fetch._fetch_daily_with_provenance", fake_fetch)
    result = adapter.fetch_eod_daily_batch(
        "20261112", [{"ts_code": "600001.SH"}, {"ts_code": "600002.SH"}],
        source_order=("eastmoney", "sina", "tushare"),
    )

    assert result["status"] == "partial"
    assert [row["ts_code"] for row in result["rows"]] == ["600001.SH"]
    assert result["params"]["source_order"] == ["eastmoney", "sina"]
    assert result["field_coverage"]["required_fields_status"] == "ready"


def test_source_deadline_does_not_skip_fallback(monkeypatch):
    from data_store.ohlcv_fetch import FetchDeadlineExceeded
    monkeypatch.setattr(adapter.time, "sleep", lambda _: None)
    calls = []
    def fetch(code, start, end, *, source_order, **kw):
        source = source_order[0]
        calls.append(source)
        if source == 'eastmoney':
            raise FetchDeadlineExceeded('primary deadline')
        return pd.DataFrame([{'timestamps':'2026-11-12 00:00:00',
            'open':10,'high':11,'low':9,'close':10,'volume':100}]), {
            'source': source, 'source_attempts':[{'source':source,'status':'returned','row_count':1}],
            'adjustment_contract':{'adjustment_mode':'raw','basis_reference_status':'known','basis_reference':'unadjusted'}}
    monkeypatch.setattr('data_store.ohlcv_fetch._fetch_daily_with_provenance',fetch)
    result=adapter.fetch_eod_daily_batch('20261112',[{'ts_code':'600036.SH'}],source_order=('eastmoney','sina'))
    assert calls==['eastmoney','sina']
    assert len(result['rows'])==1


def test_sina_transport_retry_keeps_both_attempts(monkeypatch):
    monkeypatch.setattr(adapter.time, 'sleep', lambda _: None)
    calls=[]
    def fetch(code,start,end,**kw):
        calls.append(code)
        if len(calls)==1:
            return pd.DataFrame(), {'source_attempts':[{'source':'sina','status':'request_error','row_count':0}]}
        return pd.DataFrame([{'timestamps':'2026-11-12 00:00:00','open':10,'high':11,'low':9,'close':10,'volume':100}]), {
            'source':'sina','source_attempts':[{'source':'sina','status':'returned','row_count':1}],
            'adjustment_contract':{'adjustment_mode':'raw','basis_reference_status':'known','basis_reference':'unadjusted'}}
    monkeypatch.setattr('data_store.ohlcv_fetch._fetch_daily_with_provenance', fetch)
    result=adapter.fetch_eod_daily_batch('20261112',[{'ts_code':'600036.SH'}],source_order=('sina',))
    assert len(calls)==2
    assert len(result['rows'])==1
    assert result['request_count']==2
    assert result['source_details']['providers']['sina']['request_error']==1
    assert result['source_details']['providers']['sina']['returned']==1
