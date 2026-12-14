import json
import sqlite3

import pytest

from data_store.market_snapshot_repo import get_verified_pingan_flow_pairs


def _flow_connection():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE market_flow_daily (
            trade_date TEXT, ts_code TEXT, name TEXT, pct_change REAL, close REAL,
            net_amount REAL, buy_elg_amount REAL, buy_lg_amount REAL,
            buy_md_amount REAL, buy_sm_amount REAL, source TEXT, detail_level TEXT,
            PRIMARY KEY (trade_date, ts_code)
        );
        CREATE TABLE moneyflow_dc (
            trade_date TEXT, ts_code TEXT, top_n INTEGER, close REAL, pct_change REAL,
            net_amount REAL, buy_elg_amount REAL, buy_lg_amount REAL,
            buy_md_amount REAL, buy_sm_amount REAL, raw_json TEXT,
            PRIMARY KEY (trade_date, ts_code, top_n)
        );
        """
    )
    valid_evidence = json.dumps({
        "source": "pingan_terminal",
        "terminal_file_sha256": "a" * 64,
        "terminal_imported_at": "2026-12-01T12:00:00+08:00",
    })
    rows = [
        ("2026-12-01", "600460.SH", 10.0, valid_evidence),
        ("2026-12-01", "000001.SZ", 11.0, json.dumps({
            "source": "pingan_terminal",
            "terminal_file_sha256": "not-a-real-sha256",
            "terminal_imported_at": "2026-12-01T12:00:00+08:00",
        })),
    ]
    for day, code, close, raw_json in rows:
        conn.execute(
            """INSERT INTO market_flow_daily
               (trade_date,ts_code,name,pct_change,close,net_amount,buy_elg_amount,
                buy_lg_amount,buy_md_amount,buy_sm_amount,source,detail_level)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (day, code, code, 1.0, close, 2.0, None, 1.0, 0.5, 0.5,
             "pingan_terminal", "large_mid_small; super_large_unavailable"),
        )
        conn.execute(
            """INSERT INTO moneyflow_dc
               (trade_date,ts_code,top_n,close,pct_change,net_amount,buy_elg_amount,
                buy_lg_amount,buy_md_amount,buy_sm_amount,raw_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (day, code, 0, close, 1.0, 2.0, None, 1.0, 0.5, 0.5, raw_json),
        )
    return conn


def test_verified_pingan_flow_pairs_supports_candidate_code_filter():
    conn = _flow_connection()
    try:
        pairs = get_verified_pingan_flow_pairs(
            ts_codes=("600460.SH", "000001.SZ"),
            trade_dates=("2026-12-01",),
            connection=conn,
        )
        assert pairs == {("2026-12-01", "600460.SH")}
        assert get_verified_pingan_flow_pairs(
            ts_codes=(), trade_dates=("2026-12-01",), connection=conn,
        ) == set()
        with pytest.raises(ValueError):
            get_verified_pingan_flow_pairs(
                ts_code="600460.SH", ts_codes=("600460.SH",), connection=conn,
            )
    finally:
        conn.close()
