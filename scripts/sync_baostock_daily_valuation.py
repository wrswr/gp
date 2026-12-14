#!/usr/bin/env python3
"""Fetch and persist source-dated BaoStock daily valuation observations."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_store.baostock_daily_valuation_adapter import fetch_baostock_daily_valuation
from data_store.daily_valuation_repo import upsert_daily_valuation_rows
from data_store.official_calendar import latest_completed_session


def _latest_completed_session(now: datetime) -> str:
    target = latest_completed_session(now)
    if target is None:
        raise RuntimeError("no_completed_session_in_local_calendar")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codes", nargs="+", required=True, help="6-digit supported A-share codes")
    parser.add_argument("--start-date", help="YYYY-MM-DD (default: 30 calendar days before end)")
    parser.add_argument("--end-date", help="YYYY-MM-DD (default: latest completed local session)")
    args = parser.parse_args()

    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    end = args.end_date[:10] if args.end_date else _latest_completed_session(now)
    start = args.start_date[:10] if args.start_date else (
        date.fromisoformat(end) - timedelta(days=30)
    ).isoformat()
    if len(start) != 10 or len(end) != 10 or start > end:
        parser.error("start/end date must be YYYY-MM-DD and start <= end")

    results: dict[str, dict[str, object]] = {}
    for code in args.codes:
        fetched = fetch_baostock_daily_valuation(code, start, end, purpose="current_review")
        if fetched.get("status") != "ready" or not fetched.get("rows"):
            results[code] = {
                "status": fetched.get("status", "unavailable"),
                "reason": fetched.get("reason"),
                "rows": 0,
            }
            continue
        written = upsert_daily_valuation_rows(fetched["rows"])
        rows = fetched["rows"]
        results[code] = {
            "status": written["status"],
            "written": written["written"],
            "skipped": written["skipped"],
            "first_date": rows[0]["trade_date"],
            "last_date": rows[-1]["trade_date"],
            "source": fetched["source"],
            "contract_version": fetched["contract_version"],
            "skipped_suspended": fetched.get("skipped_suspended", 0),
            "skipped_st": fetched.get("skipped_st", 0),
            "skipped_invalid": fetched.get("skipped_invalid", 0),
        }
    print(json.dumps({"start_date": start, "end_date": end, "stocks": results}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
