"""Refresh full-market daily_basic snapshot from TuShare (1 call per trade_date).

Respects TuShare's 1-call/hour rate limit on free/basic tokens and writes all
~5,500 A-shares for the requested trade_date into SQLite ``daily_basic``.
"""
from __future__ import annotations

import argparse
import datetime
import sqlite3
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def refresh_daily_basic(trade_date: str | None = None, db_path: str | None = None) -> dict:
    from data_store.connection import db_path as default_db_path
    from data_store.reserve_daily_sources import _reserve_tushare_token
    from webui.services.capture_kline_service import _expected_latest_eod_session

    target_iso = trade_date or _expected_latest_eod_session(datetime.datetime.now(datetime.timezone.utc))
    if not target_iso:
        return {"status": "calendar_unavailable", "rows": 0}
    target_key = str(target_iso).replace("-", "")[:8]

    target_db = Path(db_path) if db_path else Path(default_db_path())
    conn = sqlite3.connect(target_db, timeout=30)
    try:
        existing = conn.execute(
            "SELECT COUNT(*) FROM daily_basic WHERE trade_date=?", (target_key,)
        ).fetchone()[0]
        if existing >= 3000:
            return {"status": "already_fresh", "trade_date": target_key, "rows": int(existing)}

        token = _reserve_tushare_token()
        if not token:
            return {"status": "missing_tushare_token", "trade_date": target_key, "rows": 0}

        cols = [r[1] for r in conn.execute("PRAGMA table_info(daily_basic)").fetchall()]
        req_fields = ",".join(c for c in cols if c not in ("updated_at", "created_at", "source"))
        resp = requests.post(
            "https://api.tushare.pro",
            json={
                "api_name": "daily_basic",
                "token": token,
                "params": {"trade_date": target_key},
                "fields": req_fields,
            },
            timeout=20,
        )
        resp.raise_for_status()
        payload = resp.json()
        if str(payload.get("code")) != "0":
            return {
                "status": "provider_rejected",
                "trade_date": target_key,
                "code": payload.get("code"),
                "msg": payload.get("msg"),
                "rows": 0,
            }
        data = payload.get("data") or {}
        fields = data.get("fields") or []
        items = data.get("items") or []
        if not items:
            return {"status": "empty", "trade_date": target_key, "rows": 0}

        use_cols = [c for c in fields if c in cols]
        col_idx = [fields.index(c) for c in use_cols]
        sql = (
            "INSERT OR REPLACE INTO daily_basic ("
            + ",".join(use_cols)
            + ") VALUES ("
            + ",".join(["?"] * len(use_cols))
            + ")"
        )
        rows_to_write = [tuple(row[i] for i in col_idx) for row in items]
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(sql, rows_to_write)
        conn.commit()
        return {"status": "written", "trade_date": target_key, "rows": len(rows_to_write)}
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh TuShare daily_basic snapshot.")
    parser.add_argument("--trade-date", default=None, help="YYYYMMDD or YYYY-MM-DD (default: latest completed session)")
    parser.add_argument("--db-path", default=None, help="Optional SQLite DB path")
    args = parser.parse_args()
    result = refresh_daily_basic(trade_date=args.trade_date, db_path=args.db_path)
    print(result)
    return 0 if result.get("status") in {"written", "already_fresh"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
