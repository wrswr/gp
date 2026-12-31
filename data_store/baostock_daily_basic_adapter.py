"""Free Baostock daily_basic (PE_TTM / PB_MRQ) adapter replacing Tushare daily_basic."""
from __future__ import annotations

import math
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo as _ZoneInfo

_CN_TZ = _ZoneInfo("Asia/Shanghai")

def _cn_now():
    return datetime.now(_CN_TZ)

from pathlib import Path
from typing import Any


def _to_bs_code(code: str) -> str | None:
    clean = re.sub(r"\D", "", str(code or "")).zfill(6)
    if len(clean) != 6 or not clean.isdigit():
        return None
    if clean.startswith(("6", "9")):
        return f"sh.{clean}"
    if clean.startswith(("0", "2", "3")):
        return f"sz.{clean}"
    return None


def _to_ts_code(code: str) -> str:
    clean = re.sub(r"\D", "", str(code or "")).zfill(6)
    suffix = "SH" if clean.startswith(("6", "9")) else ("BJ" if clean.startswith(("4", "8", "92")) else "SZ")
    return f"{clean}.{suffix}"


def _parse_float(raw: Any) -> float | None:
    try:
        v = float(str(raw or "").strip())
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def sync_baostock_daily_basic(
    codes: list[str],
    *,
    db_path: str | Path | None = None,
    lookback_days: int = 10,
) -> dict[str, Any]:
    """Fetch latest PE_TTM and PB_MRQ via free Baostock and upsert into daily_basic with received_at."""
    import baostock as bs
    from data_store.connection import db_path as resolve_db_path

    target_db = Path(db_path) if db_path is not None else resolve_db_path()
    norm_codes = list(dict.fromkeys(
        re.sub(r"\D", "", str(c or "")).zfill(6)
        for c in (codes or [])
        if re.sub(r"\D", "", str(c or "")).isdigit()
    ))
    if not norm_codes:
        return {"ok": True, "source": "baostock_daily_basic", "requested": 0, "updated": 0, "failed": 0}

    end_d = _cn_now().date().isoformat()
    start_d = (_cn_now().date() - timedelta(days=max(5, int(lookback_days)))).isoformat()
    now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    lg = bs.login()
    if lg.error_code != "0":
        return {"ok": False, "source": "baostock_daily_basic", "error": f"baostock_login_failed:{lg.error_msg}", "updated": 0}

    rows_to_write: list[tuple[str, str, float | None, float | None, str]] = []
    failed = 0
    try:
        for code in norm_codes:
            bs_code = _to_bs_code(code)
            if not bs_code:
                continue
            try:
                rs = bs.query_history_k_data_plus(
                    bs_code,
                    "date,code,close,peTTM,pbMRQ",
                    start_date=start_d,
                    end_date=end_d,
                    frequency="d",
                    adjustflag="3",
                )
                last_row = None
                while rs.error_code == "0" and rs.next():
                    last_row = rs.get_row_data()
                if last_row and len(last_row) >= 5:
                    td_compact = str(last_row[0] or "").replace("-", "")[:8]
                    pe_ttm = _parse_float(last_row[3])
                    pb_mrq = _parse_float(last_row[4])
                    if len(td_compact) == 8 and (pe_ttm is not None or pb_mrq is not None):
                        rows_to_write.append((_to_ts_code(code), td_compact, pe_ttm, pb_mrq, now_utc))
                else:
                    failed += 1
            except Exception:
                failed += 1
    finally:
        try:
            bs.logout()
        except Exception:
            pass

    written = 0
    if rows_to_write:
        conn = sqlite3.connect(str(target_db), timeout=30.0)
        try:
            conn.execute("PRAGMA busy_timeout=30000")
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(daily_basic)").fetchall()}
            if not cols:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS daily_basic (
                        ts_code TEXT NOT NULL,
                        trade_date TEXT NOT NULL,
                        pe_ttm REAL,
                        pb REAL,
                        received_at TEXT,
                        PRIMARY KEY (ts_code, trade_date)
                    )
                    """
                )
                cols = {"ts_code", "trade_date", "pe_ttm", "pb", "received_at"}
            has_received = "received_at" in cols
            with conn:
                for ts_code, td, pe, pb, rcv in rows_to_write:
                    if has_received:
                        conn.execute(
                            """
                            INSERT INTO daily_basic (ts_code, trade_date, pe_ttm, pb, received_at)
                            VALUES (?, ?, ?, ?, ?)
                            ON CONFLICT(ts_code, trade_date) DO UPDATE SET
                                pe_ttm = COALESCE(excluded.pe_ttm, daily_basic.pe_ttm),
                                pb = COALESCE(excluded.pb, daily_basic.pb),
                                received_at = excluded.received_at
                            """,
                            (ts_code, td, pe, pb, rcv),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO daily_basic (ts_code, trade_date, pe_ttm, pb)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(ts_code, trade_date) DO UPDATE SET
                                pe_ttm = COALESCE(excluded.pe_ttm, daily_basic.pe_ttm),
                                pb = COALESCE(excluded.pb, daily_basic.pb)
                            """,
                            (ts_code, td, pe, pb),
                        )
                    written += 1
        finally:
            conn.close()

    return {
        "ok": written > 0 or failed == 0,
        "source": "baostock_daily_basic",
        "requested": len(norm_codes),
        "updated": written,
        "failed": failed,
        "received_at": now_utc,
    }


def sync_baostock_single_stock_history(
    code: str,
    *,
    db_path: str | Path | None = None,
    lookback_days: int = 260,
) -> dict[str, Any]:
    """Backfill ~180 trading days of market_daily + latest daily_basic for a newly added stock via free Baostock."""
    import baostock as bs
    from data_store.connection import db_path as resolve_db_path

    bs_code = _to_bs_code(code)
    if not bs_code:
        return {"ok": False, "source": "baostock_single_history", "error": "unsupported_code", "market_rows": 0, "basic_rows": 0}

    ts_code = _to_ts_code(code)
    target_db = Path(db_path) if db_path is not None else resolve_db_path()
    end_d = _cn_now().date().isoformat()
    start_d = (_cn_now().date() - timedelta(days=max(30, int(lookback_days)))).isoformat()
    now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    lg = bs.login()
    if lg.error_code != "0":
        return {"ok": False, "source": "baostock_single_history", "error": f"baostock_login_failed:{lg.error_msg}", "market_rows": 0, "basic_rows": 0}

    md_rows: list[tuple[Any, ...]] = []
    basic_rows: list[tuple[str, str, float | None, float | None, str]] = []
    try:
        rs = bs.query_history_k_data_plus(
            bs_code,
            "date,open,high,low,close,preclose,volume,amount,pctChg,peTTM,pbMRQ",
            start_date=start_d,
            end_date=end_d,
            frequency="d",
            adjustflag="3",
        )
        while rs.error_code == "0" and rs.next():
            r = rs.get_row_data()
            if len(r) < 11:
                continue
            td_compact = str(r[0] or "").replace("-", "")[:8]
            if len(td_compact) != 8:
                continue
            o = _parse_float(r[1])
            h = _parse_float(r[2])
            l = _parse_float(r[3])
            c = _parse_float(r[4])
            pc = _parse_float(r[5])
            vol = _parse_float(r[6])
            amt = _parse_float(r[7])
            pct = _parse_float(r[8])
            pe = _parse_float(r[9])
            pb = _parse_float(r[10])
            if c is None or c <= 0:
                continue
            chg = (c - pc) if (pc is not None and pc > 0) else None
            md_rows.append((ts_code, td_compact, o, h, l, c, pc, chg, pct, vol, amt))
            if pe is not None or pb is not None:
                basic_rows.append((ts_code, td_compact, pe, pb, now_utc))
    finally:
        try:
            bs.logout()
        except Exception:
            pass

    if not md_rows:
        return {"ok": False, "source": "baostock_single_history", "error": "no_rows", "ts_code": ts_code, "market_rows": 0, "basic_rows": 0}

    conn = sqlite3.connect(str(target_db), timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        with conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS market_daily (
                    ts_code TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    open REAL, high REAL, low REAL, close REAL,
                    pre_close REAL, change REAL, pct_chg REAL, vol REAL, amount REAL,
                    PRIMARY KEY (ts_code, trade_date)
                )
                """
            )
            conn.executemany(
                """
                INSERT INTO market_daily (
                    ts_code, trade_date, open, high, low, close,
                    pre_close, change, pct_chg, vol, amount
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ts_code, trade_date) DO UPDATE SET
                    open = COALESCE(excluded.open, market_daily.open),
                    high = COALESCE(excluded.high, market_daily.high),
                    low = COALESCE(excluded.low, market_daily.low),
                    close = COALESCE(excluded.close, market_daily.close),
                    pre_close = COALESCE(excluded.pre_close, market_daily.pre_close),
                    change = COALESCE(excluded.change, market_daily.change),
                    pct_chg = COALESCE(excluded.pct_chg, market_daily.pct_chg),
                    vol = COALESCE(excluded.vol, market_daily.vol),
                    amount = COALESCE(excluded.amount, market_daily.amount)
                """,
                md_rows,
            )
            if basic_rows:
                cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(daily_basic)").fetchall()}
                if not cols:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS daily_basic (
                            ts_code TEXT NOT NULL,
                            trade_date TEXT NOT NULL,
                            pe_ttm REAL,
                            pb REAL,
                            received_at TEXT,
                            PRIMARY KEY (ts_code, trade_date)
                        )
                        """
                    )
                    cols = {"ts_code", "trade_date", "pe_ttm", "pb", "received_at"}
                if "received_at" in cols:
                    conn.executemany(
                        """
                        INSERT INTO daily_basic (ts_code, trade_date, pe_ttm, pb, received_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(ts_code, trade_date) DO UPDATE SET
                            pe_ttm = COALESCE(excluded.pe_ttm, daily_basic.pe_ttm),
                            pb = COALESCE(excluded.pb, daily_basic.pb),
                            received_at = excluded.received_at
                        """,
                        basic_rows[-30:],
                    )
                else:
                    conn.executemany(
                        """
                        INSERT INTO daily_basic (ts_code, trade_date, pe_ttm, pb)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(ts_code, trade_date) DO UPDATE SET
                            pe_ttm = COALESCE(excluded.pe_ttm, daily_basic.pe_ttm),
                            pb = COALESCE(excluded.pb, daily_basic.pb)
                        """,
                        [(r[0], r[1], r[2], r[3]) for r in basic_rows[-30:]],
                    )
    finally:
        conn.close()

    return {
        "ok": True,
        "source": "baostock_single_history",
        "ts_code": ts_code,
        "market_rows": len(md_rows),
        "basic_rows": min(len(basic_rows), 30),
        "received_at": now_utc,
    }
