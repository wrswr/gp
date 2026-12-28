import pandas as pd
import pytest

from data_store import eod_market_data_adapter as adapter


def _allow_identity(monkeypatch, codes, day="20261112"):
    monkeypatch.setattr(adapter.time, "strftime", lambda _fmt, *_args: day)
    from data_store import market_data_service
    monkeypatch.setattr(
        market_data_service, "acquire_dataset",
        lambda dataset, request, **_kwargs: {
            "status": "ready", "dataset": dataset,
            "records": [
                {"ts_code": code, "name": "测试股份", "is_st": "0",
                 "identity_as_of": day, "source_id": "eastmoney",
                 "source_contract_id": "eastmoney-quote-security-identity-v1",
                 "received_at": f"{day[:4]}-{day[4:6]}-{day[6:]}T08:00:00+00:00",
                 "response_sha256": "b" * 64}
                for code in codes
            ],
            "providers": [{"source_id": "eastmoney", "status": "ready"}],
        },
    )


def _disable_reserve_network(monkeypatch):
    from data_store import reserve_daily_sources
    monkeypatch.setattr(
        reserve_daily_sources,
        "fetch_reserve_daily",
        lambda *_args, **_kwargs: (None, {"status": "empty"}),
    )


def test_eod_adapter_keeps_other_free_source_running_after_provider_circuit_opens(monkeypatch):
    monkeypatch.setattr(adapter.time, "sleep", lambda _seconds: None)
    _disable_reserve_network(monkeypatch)
    codes = [f"00000{i}.SZ" for i in range(1, 6)]
    _allow_identity(monkeypatch, codes)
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
    roster = [{"ts_code": code, "status": "active"} for code in codes]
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
    _disable_reserve_network(monkeypatch)
    _allow_identity(monkeypatch, ["600001.SH", "600002.SH"])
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
    _disable_reserve_network(monkeypatch)
    _allow_identity(monkeypatch, ["600036.SH"])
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
    _disable_reserve_network(monkeypatch)
    _allow_identity(monkeypatch, ["600036.SH"])
    monkeypatch.setattr(adapter.time, 'sleep', lambda _: None)
    calls=[]
    def fetch(code,start,end,**kw):
        calls.append(code)
        if len(calls)==1:
            return pd.DataFrame(), {'source_attempts':[{'source':'sina','status':'request_error','row_count':0}]}
        return pd.DataFrame([{'timestamps':'2026-11-12 00:00:00','open':10,'high':11,'low':9,'close':10,
            'volume':100,'amount':1000,'pct_chg':0,'pre_close':10,'change':0}]), {
            'source':'sina','source_attempts':[{'source':'sina','status':'returned','row_count':1}],
            'adjustment_contract':{'adjustment_mode':'raw','basis_reference_status':'known','basis_reference':'unadjusted'}}
    monkeypatch.setattr('data_store.ohlcv_fetch._fetch_daily_with_provenance', fetch)
    result=adapter.fetch_eod_daily_batch('20261112',[{'ts_code':'600036.SH'}],source_order=('sina',))
    assert len(calls)==2
    assert len(result['rows'])==1
    assert result['request_count']==2
    assert result['source_details']['providers']['sina']['request_error']==1
    assert result['source_details']['providers']['sina']['returned']==1


def test_unknown_identity_short_circuits_ohlcv_requests(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    monkeypatch.setattr(adapter.time, "sleep", lambda _: None)
    day = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
    monkeypatch.setattr(adapter.time, "strftime", lambda _fmt, *_args: day)
    from data_store import market_data_service
    monkeypatch.setattr(market_data_service, "acquire_dataset", lambda *_args, **_kwargs: {
        "status": "empty", "records": [], "providers": [{"source_id": "eastmoney", "status": "empty"}],
    })
    def forbidden_fetch(*_args, **_kwargs):
        raise AssertionError("OHLCV providers must not run without same-day ST identity")
    from data_store import reserve_daily_sources
    monkeypatch.setattr(reserve_daily_sources, "fetch_reserve_daily",
                        lambda *_args, **_kwargs: (None, {"status": "empty"}))
    monkeypatch.setattr("data_store.daily_market_data_service.fetch_source_daily", forbidden_fetch)

    result = adapter.fetch_eod_daily_batch(
        day, [{"ts_code": "600036.SH"}], source_order=("eastmoney", "sina"),
    )

    assert result["status"] == "not_ready"
    assert result["source_details"]["security_identity"]["unknown"] == 1
    assert result["source_details"]["providers"]["eastmoney"]["stocks_attempted"] == 0
    assert result["params"]["st_checks"][0]["reason"] == "dated_identity_evidence_missing_or_incomplete"


def test_single_source_manifest_contract_comes_from_selected_rows(monkeypatch):
    _allow_identity(monkeypatch, ["600001.SH"])
    monkeypatch.setattr(adapter.time, "sleep", lambda _seconds: None)
    from data_store import reserve_daily_sources
    monkeypatch.setattr(reserve_daily_sources, "fetch_reserve_daily",
                        lambda *_args, **_kwargs: (None, {"status": "empty"}))

    frame = pd.DataFrame([{
        "ts_code": "600001.SH", "timestamps": "2026-11-12 00:00:00",
        "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
        "volume": 1000.0, "amount": 10200.0,
    }])
    monkeypatch.setattr(reserve_daily_sources, "fetch_tushare_daily_market_batch", lambda *_args, **_kwargs: (
        frame,
        {"status": "returned", "endpoint": "tushare.pro/daily", "received_at": "2026-11-12T08:00:00+00:00",
         "adjustment_contract": {"adjustment_mode": "raw", "basis_reference_status": "known",
                                  "basis_reference": "unadjusted"}},
    ))

    result = adapter.fetch_eod_daily_batch(
        "20261112", [{"ts_code": "600001.SH", "status": "active"}],
        source_order=("tushare_batch",),
    )

    assert result["status"] == "success"
    assert result["source_id"] == "tushare"
    assert result["source_contract_id"] == "tushare-pro-daily-batch-v1"


def test_duplicate_identity_rows_fail_closed_and_preserve_both_rows(monkeypatch):
    import pytest
    from data_store import market_data_service, reserve_daily_sources
    from data_store.eod_snapshot import resolve_identity_evidence

    monkeypatch.setattr(adapter.time, "sleep", lambda _seconds: None)
    day = "20261112"
    code = "600036.SH"
    first = {
        "ts_code": code, "name": "测试股份", "is_st": "0", "identity_as_of": day,
        "source_id": "sina", "source_contract_id": "sina-security-identity-v1",
        "received_at": "2026-11-12T08:00:00+00:00", "response_sha256": "a" * 64,
    }
    second = {
        **first, "is_st": "1", "response_sha256": "b" * 64,
    }
    monkeypatch.setattr(adapter.time, "strftime", lambda _fmt, *_args: day)
    monkeypatch.setattr(market_data_service, "acquire_dataset", lambda *_args, **_kwargs: {
        "status": "ready", "records": [first, second], "providers": [],
    })
    monkeypatch.setattr(reserve_daily_sources, "fetch_reserve_daily",
                        lambda *_args, **_kwargs: (None, {"status": "empty"}))
    monkeypatch.setattr("data_store.daily_market_data_service.fetch_source_daily",
                        lambda *_args, **_kwargs: pytest.fail("conflicting identity must block OHLCV"))

    result = adapter.fetch_eod_daily_batch(day, [{"ts_code": code}], source_order=("sina",))
    st_check = result["params"]["st_checks"][0]
    assert st_check["status"] == "unknown"
    assert st_check["evidence_conflict"] is True
    assert st_check["reason"] == "conflicting_identity_records"
    assert st_check["conflicting_evidence"] == [first, second]
    resolution = resolve_identity_evidence(result["params"], result["source_details"])
    assert resolution["conflict_codes"] == [code]


def test_malformed_identity_provider_row_is_not_filtered_and_blocks_batch(monkeypatch):
    import pytest
    from data_store import market_data_service, reserve_daily_sources
    from data_store.eod_snapshot import resolve_identity_evidence

    monkeypatch.setattr(adapter.time, "sleep", lambda _seconds: None)
    day = "20261112"
    code = "600036.SH"
    valid = {
        "ts_code": code, "name": "测试股份", "is_st": "0", "identity_as_of": day,
        "source_id": "sina", "source_contract_id": "sina-security-identity-v1",
        "received_at": "2026-11-12T08:00:00+00:00", "response_sha256": "a" * 64,
    }
    malformed = "provider-row-without-identity-fields"
    monkeypatch.setattr(adapter.time, "strftime", lambda _fmt, *_args: day)
    monkeypatch.setattr(market_data_service, "acquire_dataset", lambda *_args, **_kwargs: {
        "status": "partial", "records": [valid, malformed], "providers": [],
    })
    monkeypatch.setattr(reserve_daily_sources, "fetch_reserve_daily",
                        lambda *_args, **_kwargs: pytest.fail("malformed batch must not use reserve identity"))
    monkeypatch.setattr("data_store.daily_market_data_service.fetch_source_daily",
                        lambda *_args, **_kwargs: pytest.fail("malformed identity must block OHLCV"))

    result = adapter.fetch_eod_daily_batch(day, [{"ts_code": code}], source_order=("sina",))
    assert result["params"]["identity_batch_malformed_records"] == [malformed]
    assert result["source_details"]["security_identity_malformed_records"] == [malformed]
    assert result["params"]["st_checks"][0]["evidence_conflict"] is True
    resolution = resolve_identity_evidence(result["params"], result["source_details"])
    assert resolution["malformed_rows"] == ["params.identity_batch_malformed_records[0]"]
    assert resolution["conflict_codes"] == [code]


@pytest.mark.parametrize("submitted", [
    [{"ts_code": "601800"}],
    [{"ts_code": "601800.SH"}],
    [{"ts_code": "601800"}, {"ts_code": "601800.SH"}],
])
def test_refrozen_bare_and_standard_rosters_match_identity_market_and_hash(monkeypatch, submitted):
    from data_store import reserve_daily_sources
    from data_store.eod_snapshot import roster_hash
    from scripts import eod_collector_scheduler as scheduler

    _allow_identity(monkeypatch, ["601800.SH"])
    monkeypatch.setattr(adapter.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(reserve_daily_sources, "fetch_reserve_daily",
                        lambda *_args, **_kwargs: (None, {"status": "empty"}))
    fetched = []

    def fake_fetch(code, start, end, *, source_order, **_kwargs):
        fetched.append(code)
        return pd.DataFrame([{
            "timestamps": "2026-11-12 00:00:00", "open": 10.0,
            "high": 10.5, "low": 9.8, "close": 10.2, "volume": 1000.0,
        }]), {
            "source": "sina", "source_attempts": [{
                "source": "sina", "status": "returned", "row_count": 1,
            }],
            "adjustment_contract": {
                "provider": "sina_daily_kline", "adjustment_mode": "raw",
                "basis_reference_status": "known", "basis_reference": "unadjusted",
            },
            "received_at": "2026-11-12T08:00:00+00:00",
        }

    monkeypatch.setattr("data_store.daily_market_data_service.fetch_source_daily", fake_fetch)
    refrozen = scheduler._freeze_roster_codes(submitted)
    result = adapter.fetch_eod_daily_batch("20261112", submitted, source_order=("sina",))

    assert refrozen == [{"ts_code": "601800.SH", "status": "active"}]
    assert fetched == ["601800"]
    assert result["status"] == "success"
    assert result["params"]["ts_codes"] == ["601800.SH"]
    assert result["params"]["duplicate_roster_code_count"] == max(0, len(submitted) - 1)
    assert result["rows"][0]["ts_code"] == "601800.SH"
    assert result["params"]["st_checks"][0]["ts_code"] == "601800.SH"
    assert result["params"]["st_checks"][0]["status"] == "verified_non_st"
    assert roster_hash(scheduler._freeze_roster_codes([submitted[0]])) == roster_hash(refrozen)
    assert result["params"]["ts_codes_sha256"] == __import__("hashlib").sha256(
        b'["601800.SH"]'
    ).hexdigest()


def test_wrong_exchange_suffix_is_rejected_before_fetch_or_identity_lookup(monkeypatch):
    from data_store.eod_snapshot import roster_hash
    from scripts import eod_collector_scheduler as scheduler

    with pytest.raises(ValueError, match="exchange_suffix"):
        scheduler._freeze_roster_codes([{"ts_code": "601800.SZ"}])
    monkeypatch.setattr("data_store.daily_market_data_service.fetch_source_daily",
                        lambda *_args, **_kwargs: pytest.fail("wrong exchange suffix must not fetch"))
    result = adapter.fetch_eod_daily_batch(
        "20261112", [{"ts_code": "601800.SZ"}], source_order=("sina",),
    )
    assert result["status"] == "not_ready"
    assert result["errors"] == ["expected_roster_exchange_suffix_mismatch_or_invalid"]
    assert result["params"]["rejected_roster_codes"] == ["601800.SZ"]
    assert roster_hash(scheduler._freeze_roster_codes(["601800"])) == roster_hash(
        scheduler._freeze_roster_codes(["601800.SH"])
    )
