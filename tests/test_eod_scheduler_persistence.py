import pandas as pd
import datetime as dt
from zoneinfo import ZoneInfo

from scripts import eod_collector_scheduler as scheduler


def test_fetch_completion_freeze_is_only_for_today_after_official_close(monkeypatch):
    shanghai = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-14")

    today_after_close = dt.datetime(2026, 12, 14, 15, 6, tzinfo=shanghai)
    assert scheduler._should_freeze_scheduled_fetch_completion("2026-12-14", today_after_close)
    assert not scheduler._should_freeze_scheduled_fetch_completion("2026-12-11", today_after_close)

    before_close = dt.datetime(2026, 12, 14, 15, 4, tzinfo=shanghai)
    assert not scheduler._should_freeze_scheduled_fetch_completion("2026-12-14", before_close)

    weekend = dt.datetime(2026, 12, 19, 16, 0, tzinfo=shanghai)
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-18")
    assert not scheduler._should_freeze_scheduled_fetch_completion("2026-12-18", weekend)


def test_market_daily_mapping_keeps_only_known_raw_prices_and_converts_units():
    raw = {
        "ts_code": "600001.SH", "trade_date": "20261112", "source_id": "sina",
        "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
        "volume": 250_000.0, "amount": 2_550_000.0, "pct_chg": None,
        "adjustment_basis": "raw",
        "adjustment_contract": {
            "adjustment_mode": "raw", "basis_reference_status": "known",
            "basis_reference": "unadjusted",
        },
    }
    adjusted = {
        **raw, "ts_code": "000002.SZ", "source_id": "eastmoney",
        "adjustment_basis": "qfq",
        "adjustment_contract": {
            "adjustment_mode": "qfq", "basis_reference_status": "unknown",
            "basis_reference": None,
        },
    }

    frame, counts = scheduler._market_daily_frame([raw, adjusted])

    assert len(frame) == 1
    assert frame.iloc[0]["ts_code"] == "600001.SH"
    assert frame.iloc[0]["vol"] == 2500.0
    assert frame.iloc[0]["amount"] == 2550.0
    assert pd.isna(frame.iloc[0]["pct_chg"])
    assert counts["skipped_rows"]["unknown_or_adjusted_basis"] == 1


def test_daily_upsert_preserves_existing_non_null_fields_when_refresh_is_partial(monkeypatch):
    import sqlite3
    from data_store import market_snapshot_repo

    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE market_daily (
        ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,
        pre_close REAL, change REAL, pct_chg REAL, vol REAL, amount REAL,
        PRIMARY KEY(ts_code, trade_date)
    )""")
    monkeypatch.setattr(market_snapshot_repo, "get_conn", lambda: conn)
    first = pd.DataFrame([{
        "ts_code": "600001.SH", "trade_date": "20261112", "open": 10,
        "high": 10.5, "low": 9.8, "close": 10.2, "vol": 2500,
        "amount": 2550, "pct_chg": 1.0,
    }])
    refresh = pd.DataFrame([{
        "ts_code": "600001.SH", "trade_date": "20261112", "close": 10.3,
        "vol": 2501, "amount": None, "pct_chg": None,
    }])

    market_snapshot_repo.upsert_daily_df(first)
    market_snapshot_repo.upsert_daily_df(refresh)
    row = conn.execute(
        "SELECT close,vol,amount,pct_chg FROM market_daily WHERE ts_code='600001.SH'"
    ).fetchone()

    assert row == (10.3, 2501.0, 2550.0, 1.0)
    conn.close()


def test_invalid_optional_fields_do_not_erase_valid_bar():
    from scripts import eod_collector_scheduler as scheduler
    row={'ts_code':'600036.SH','trade_date':'20261112','source_id':'sina',
         'open':10,'high':11,'low':9,'close':10,'volume':100,
         'amount':'invalid','pct_chg':float('inf'),
         'adjustment_contract':{'adjustment_mode':'raw','basis_reference_status':'known','basis_reference':'unadjusted'}}
    frame,counts=scheduler._market_daily_frame([row])
    assert len(frame)==1
    assert pd.isna(frame.iloc[0]['amount'])
    assert pd.isna(frame.iloc[0]['pct_chg'])


def test_pingan_qfq_receipt_reuses_ready_and_retries_partial_after_throttle():
    now = dt.datetime(2026, 12, 3, 18, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    signature = [["600460.txt", 1024, 123456789]]
    ready = {"status": "ready", "signature": signature}
    assert scheduler._can_reuse_pingan_qfq_receipt(ready, signature, now=now)

    recent_partial = {
        "status": "partial", "signature": signature,
        "checked_at": (now - dt.timedelta(seconds=299)).isoformat(),
    }
    expired_partial = {
        "status": "partial", "signature": signature,
        "checked_at": (now - dt.timedelta(seconds=300)).isoformat(),
    }
    assert scheduler._can_reuse_pingan_qfq_receipt(recent_partial, signature, now=now)
    assert not scheduler._can_reuse_pingan_qfq_receipt(expired_partial, signature, now=now)
    assert not scheduler._can_reuse_pingan_qfq_receipt(
        {"status": "partial", "signature": signature}, signature, now=now,
    )
    assert not scheduler._can_reuse_pingan_qfq_receipt(
        ready, [["600460.txt", 1025, 123456790]], now=now,
    )


def test_pingan_qfq_partial_receipt_expiry_reaches_importer(tmp_path, monkeypatch):
    from scripts import import_pingan_qfq_export

    inbox = tmp_path / "inbox"
    export_dir = inbox / "20261203" / "qfq"
    export_dir.mkdir(parents=True)
    export = export_dir / "600460.txt"
    export.write_text("export-placeholder", encoding="utf-8")
    stat = export.stat()
    signature = [[export.name, stat.st_size, stat.st_mtime_ns]]
    now = dt.datetime.now(ZoneInfo("Asia/Shanghai"))
    previous = {
        "status": "partial", "signature": signature,
        "checked_at": (now - dt.timedelta(seconds=301)).isoformat(),
    }
    calls = []
    monkeypatch.setattr(scheduler, "_pingan_qfq_inbox_root", lambda: inbox)
    monkeypatch.setattr(import_pingan_qfq_export, "import_exports", lambda *args, **kwargs: (
        calls.append((args, kwargs)) or {"status": "partial", "exports": []}
    ))

    result = scheduler._collect_pingan_qfq("2026-12-03", previous)

    assert len(calls) == 1
    assert result["status"] == "partial"
    assert result["signature"] == signature
    assert result["checked_at"]


def test_eod_cyq_collection_is_scoped_and_rejects_old_source_dates(monkeypatch):
    from data_store import sentiment_repo, sync_log_repo
    from scripts import sync_institutional_data

    monkeypatch.setenv("EOD_CYQ_COLLECTION_ENABLED", "1")
    monkeypatch.setenv("EOD_CYQ_CODES", "600460")
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-07")
    monkeypatch.setattr(scheduler, "read_worker_status", lambda: {})
    calls = []
    monkeypatch.setattr(sync_institutional_data, "run", lambda args: calls.append(args) or 0)
    monkeypatch.setattr(sync_log_repo, "latest", lambda *_args: {
        "ran_at": dt.datetime.now().isoformat(timespec="seconds"),
        "status": "ok", "rows": 30, "error": None,
    })
    monkeypatch.setattr(sentiment_repo, "get", lambda *_args: ({
        "as_of": "2026-12-04", "data_source": "eastmoney_stock_cyq_em",
        "retrieved_at": "2026-12-07T16:00:00+08:00",
    }, 1.0))

    result = scheduler._collect_eod_cyq("2026-12-07")

    assert calls and calls[0].codes == "600460"
    assert calls[0].tables == "cyq"
    assert result["status"] == "partial"
    assert result["instruments"][0]["freshness_status"] == "source_date_mismatch"
    assert result["instruments"][0]["data_as_of"] == "2026-12-04"


def test_eod_cyq_collection_skips_non_latest_session_without_fetch(monkeypatch):
    monkeypatch.setenv("EOD_CYQ_COLLECTION_ENABLED", "1")
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-07")
    called = []

    result = scheduler._collect_eod_cyq("2026-12-04")

    assert result["status"] == "not_latest_completed_session"
    assert result["latest_completed_session"] == "2026-12-07"
    assert called == []


def test_eod_turnover_rate_uses_unique_priority_and_candidate_codes(monkeypatch):
    from data_store import eod_control_state, turnover_history_adapter, turnover_history_repo

    monkeypatch.setattr(scheduler, "_completed_session_error", lambda *_args: None)
    monkeypatch.setattr(eod_control_state, "read_priority_roster", lambda: [
        {"ts_code": "600460.SH"}, {"ts_code": "000001.SZ"},
    ])
    calls = []

    def read(code, start, end, *, source=None):
        if code == "600460" and start == end == "2026-12-08" and source == "baostock":
            return [{
                "code": code, "trade_date": "2026-12-08", "turnover_rate": 2.5763,
                "source": "baostock", "unit": "pct", "as_of": "2026-12-08",
                "received_at": "2026-12-08T12:00:00+00:00",
                "contract_version": turnover_history_adapter.CONTRACT_VERSION,
            }]
        return []

    def fetch(codes, start, end, **kwargs):
        calls.append((list(codes), start, end, kwargs))
        return {
            "status": "empty", "rows": [], "per_stock": {
                code: {"status": "empty", "skipped_suspended": 1, "rows": []}
                for code in codes
            },
        }

    monkeypatch.setattr(turnover_history_repo, "read_turnover_series", read)
    monkeypatch.setattr(turnover_history_repo, "upsert_turnover_rows", lambda _rows: None)
    monkeypatch.setattr(turnover_history_adapter, "fetch_baostock_turnover_history_batch", fetch)
    result = scheduler._collect_eod_turnover_rate("20261208", [
        {"ts_code": "600460.SH"}, {"ts_code": "600703.SH"},
    ])

    assert result["status"] == "complete"
    assert result["trade_date"] == "2026-12-08"
    assert result["stocks_requested"] == 3
    assert result["observed"] == 1
    assert result["verified_suspended"] == 2
    assert calls == [(["000001", "600703"], "2026-12-08", "2026-12-08",
                      {"purpose": "current_review"})]


def test_eod_turnover_rate_does_not_fetch_incomplete_session(monkeypatch):
    from data_store import market_data_service

    monkeypatch.setattr(scheduler, "_completed_session_error", lambda *_args: "trade_date_not_completed")
    monkeypatch.setattr(market_data_service, "get_historical_turnover_rate",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not fetch")))

    result = scheduler._collect_eod_turnover_rate("20261209", [{"ts_code": "600460.SH"}])

    assert result == {
        "status": "not_due", "trade_date": "2026-12-09",
        "reason": "trade_date_not_completed",
    }


def test_auxiliary_flow_requires_target_day_and_triggers_eod_retry(monkeypatch):
    from data_store import data_acquisition_adapter, external_moneyflow_repo

    monkeypatch.setattr(scheduler, "_completed_session_error", lambda *_args: None)
    monkeypatch.setattr(scheduler, "_configured_eod_auxiliary_flow_codes", lambda: ["600460.SH"])
    monkeypatch.setattr(data_acquisition_adapter, "acquire_dataset", lambda *_args, **_kwargs: {
        "status": "ready", "records": [{
            "source_id": "eastmoney_efinance", "ts_code": "600460.SH",
            "trade_date": "2026-12-08",
        }],
    })
    monkeypatch.setattr(external_moneyflow_repo, "append_efinance_observations", lambda rows: {
        "inserted": len(rows), "identical_existing": 0, "candidate_rows": len(rows), "conflicts": [],
    })

    result = scheduler._collect_eastmoney_auxiliary_flow("2026-12-09")

    assert result["status"] == "partial"
    assert result["codes"][0]["target_trade_date_found"] is False
    assert result["codes"][0]["latest_trade_date"] == "2026-12-08"
    assert scheduler._has_retryable_eod_auxiliary_gap({
        "auxiliary_datasets": {"auxiliary_capital_flow": result["codes"][0]},
    })

    monkeypatch.setattr(data_acquisition_adapter, "acquire_dataset", lambda *_args, **_kwargs: {
        "status": "ready", "records": [{
            "source_id": "eastmoney_efinance", "ts_code": "600460.SH",
            "trade_date": "2026-12-09",
        }],
    })
    ready = scheduler._collect_eastmoney_auxiliary_flow("2026-12-09")
    assert ready["status"] == "ready"
    assert ready["codes"][0]["target_trade_date_found"] is True
    assert not scheduler._has_retryable_eod_auxiliary_gap({
        "auxiliary_datasets": {"auxiliary_capital_flow": ready["codes"][0]},
    })
