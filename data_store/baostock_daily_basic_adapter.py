"""Free Baostock daily_basic (PE_TTM / PB_MRQ) adapter replacing Tushare daily_basic."""
from __future__ import annotations

import math
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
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

    end_d = date.today().isoformat()
    start_d = (date.today() - timedelta(days=max(5, int(lookback_days)))).isoformat()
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
