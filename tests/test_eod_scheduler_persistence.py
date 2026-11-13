import pandas as pd

from scripts import eod_collector_scheduler as scheduler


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
