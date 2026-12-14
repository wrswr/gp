#!/usr/bin/env python3
"""Backfill verified historical daily turnover_rate (%) via BaoStock into turnover_rate_history."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_store.turnover_history_adapter import fetch_baostock_turnover_history
from data_store.turnover_history_repo import upsert_turnover_rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill historical daily turnover rate (%) via BaoStock")
    parser.add_argument("--codes", nargs="+", required=True, help="6-digit A-share stock codes")
    parser.add_argument("--days", type=int, default=90, help="Calendar lookback days (default: 90)")
    parser.add_argument("--end-date", help="YYYY-MM-DD end date (default: latest completed session)")
    args = parser.parse_args()

    tz_sh = ZoneInfo("Asia/Shanghai")
    now = datetime.now(tz_sh)
    if args.end_date:
        end_iso = args.end_date[:10]
    else:
        from data_store.official_calendar import calendar_rows
        rows, _ = calendar_rows((now.date() - timedelta(days=20)).isoformat(), now.date().isoformat())
        open_days = [f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d, is_open in rows if is_open == 1]
        if open_days and open_days[-1] == now.date().isoformat() and (now.hour, now.minute) < (15, 5):
            open_days = open_days[:-1]
        end_iso = open_days[-1] if open_days else now.date().isoformat()
    start_iso = (datetime.fromisoformat(end_iso).date() - timedelta(days=max(30, args.days))).isoformat()

    summary = {}
    for code in args.codes:
        fetched = fetch_baostock_turnover_history(code, start_iso, end_iso)
        if fetched.get("status") == "ready" and fetched.get("rows"):
            persisted = upsert_turnover_rows(fetched["rows"])
            summary[code] = {
                "status": "written",
                "rows": persisted["written"],
                "skipped": persisted["skipped"],
                "start": fetched["rows"][0]["trade_date"],
                "end": fetched["rows"][-1]["trade_date"],
                "source": fetched["source"],
                "contract_version": fetched["contract_version"],
            }
        else:
            summary[code] = {
                "status": fetched.get("status", "unavailable"),
                "reason": fetched.get("reason"),
            }
    print(json.dumps({"start_date": start_iso, "end_date": end_iso, "stocks": summary}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
