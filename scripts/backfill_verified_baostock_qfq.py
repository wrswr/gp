#!/usr/bin/env python3
"""Backfill verified recent QFQ suffixes for the current mainboard universe."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
import json
from pathlib import Path
import time

from data_store.connection import readonly_conn
from data_store.review_qfq_fallback import _collect_stock
from data_store.stock_universe import is_sh_sz_mainboard_code


def pending_codes(day: str) -> list[str]:
    day_key = str(day).replace("-", "")[:8]
    with readonly_conn() as conn:
        rows = conn.execute(
            """SELECT code,
                      MAX(replace(substr(observed_end, 1, 10), '-', '')) AS last_day,
                      MAX(CASE
                            WHEN replace(substr(observed_end, 1, 10), '-', '') >= ?
                            THEN row_count ELSE 0
                          END) AS target_day_rows,
                      MAX(CASE
                            WHEN replace(substr(observed_end, 1, 10), '-', '') >= ?
                             AND source='baostock'
                             AND json_extract(provider_payload_json,
                                 '$[0].session_validation_status') IN (
                                     'complete_since_listing_by_provider_trade_status',
                                     'complete_active_sessions_by_provider_trade_status'
                                 )
                            THEN 1 ELSE 0
                          END) AS target_day_provider_history_complete
                 FROM ohlcv_observation_batch
                WHERE frequency='1d' AND fetch_status='success'
                  AND adjustment_contract_status='known'
                  AND json_extract(adjustment_contract_json, '$.adjustment_mode')='qfq'
                GROUP BY code
                HAVING last_day < ?
                    OR (target_day_rows < 200 AND target_day_provider_history_complete=0)
                ORDER BY code""",
            (day_key, day_key, day_key),
        ).fetchall()
    return [str(row["code"]) for row in rows if is_sh_sz_mainboard_code(row["code"])]


def _collect_with_identity_fallback(code: str, day: str, listing_date: str | None) -> dict:
    result = _collect_stock(code, day, listing_date=listing_date)
    if result.get("status") not in {
        "request_error", "qfq_source_unavailable", "missing_or_conflicting_raw_anchor",
        "unexpected_adjustment", "empty",
    }:
        return result

    # Only after the primary QFQ fetch fails, make one serial raw-day request
    # to establish exact-day traded/non-ST identity. That evidence unlocks the
    # existing Eastmoney/TuShare QFQ fallback path without guessing ST status.
    from data_store.reserve_daily_sources import fetch_reserve_daily

    raw_frame, meta = fetch_reserve_daily(
        "baostock", code, day, day, purpose="current_review",
    )
    trade_day = str(day).replace("-", "")[:8]
    trade_key = f"{trade_day[:4]}-{trade_day[4:6]}-{trade_day[6:8]}"
    st_by_date = meta.get("st_by_date") or {}
    trade_statuses = meta.get("trading_statuses") or {}
    is_st = st_by_date.get(trade_key, st_by_date.get(trade_day))
    trade_status = trade_statuses.get(trade_key, trade_statuses.get(trade_day))
    if (meta.get("status") != "returned" or raw_frame is None or len(raw_frame) != 1
            or str(is_st) != "0" or str(trade_status) != "1"):
        return {**result, "identity_fallback_status": meta.get("status") or "identity_unverified"}

    identity_reference = {
        "ts_code": code, "is_st": "0", "trade_status": "1",
        "identity_as_of": trade_day, "source": "baostock",
        "source_id": "baostock", "dataset": "security_identity",
        "identity_basis": "same_day_daily_bar_isST_and_tradestatus",
    }
    retried = _collect_stock(
        code, day, identity_reference=identity_reference, listing_date=listing_date,
    )
    return {
        **retried,
        "primary_attempt_status": result.get("status"),
        "identity_fallback_status": "verified_same_day_non_st",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", required=True, type=date.fromisoformat)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--codes", default="",
        help="optional comma-separated stock codes; when set, backfill only these codes",
    )
    args = parser.parse_args()
    # BaoStock's published access rules prohibit concurrent connections.
    # This adapter launches one provider worker per request, so enforce the
    # single-connection contract before reading the database or making requests.
    if args.workers != 1:
        parser.error("BaoStock prohibits concurrent connections; use --workers 1")
    day = args.trade_date.isoformat()
    explicit_codes = [
        value.strip().split(".", 1)[0].zfill(6)
        for value in str(args.codes or "").split(",") if value.strip()
    ]
    invalid_codes = [code for code in explicit_codes if not is_sh_sz_mainboard_code(code)]
    if invalid_codes:
        parser.error("--codes only accepts Shanghai/Shenzhen mainboard stock codes: "
                     + ",".join(invalid_codes))
    codes = list(dict.fromkeys(explicit_codes)) if explicit_codes else pending_codes(day)
    listing_dates = {}
    if explicit_codes:
        # The requested portfolio consists of already-listed mainboard stocks;
        # avoid a full-universe metadata request for a targeted repair.
        listing_metadata_status = "not_requested_for_explicit_codes"
    else:
        listing_metadata_status = "unavailable"
        try:
            # BaoStock stock-basic is a one-request, single-session lookup. Its
            # IPO date lets the history validator distinguish unlisted sessions.
            from scripts.backtest_intraday_universe_year import _fetch_universe

            universe = _fetch_universe()
            listing_dates = {
                str(item.get("code") or "").split(".", 1)[-1]: str(item.get("ipo_date") or "")
                for item in universe
                if item.get("code") and item.get("ipo_date")
            }
            listing_metadata_status = "ready" if listing_dates else "empty"
            if listing_dates:
                codes = [code for code in codes if code in listing_dates]
        except Exception as exc:
            listing_metadata_status = f"error:{type(exc).__name__}"
    if args.limit > 0:
        codes = codes[:args.limit]
    started = time.monotonic()
    results = []
    status_counts = {}
    with ThreadPoolExecutor(max_workers=1) as pool:
        futures = {
            pool.submit(_collect_with_identity_fallback, code, day, listing_dates.get(code)): code
            for code in codes
        }
        for index, future in enumerate(as_completed(futures), start=1):
            code = futures[future]
            try:
                result = future.result()
            except Exception as exc:
                result = {"status": "error", "error_type": type(exc).__name__}
            results.append({"code": code, **result})
            status = str(result.get("status") or "unknown")
            status_counts[status] = status_counts.get(status, 0) + 1
            if index == 1 or index % 25 == 0 or index == len(futures):
                written = sum(item.get("status") == "written" for item in results)
                compact = ",".join(f"{key}:{value}" for key, value in sorted(status_counts.items()))
                print(f"progress {index}/{len(futures)} written={written} statuses={compact}", flush=True)
    counts = {}
    for item in results:
        counts[item.get("status", "unknown")] = counts.get(item.get("status", "unknown"), 0) + 1
    root = Path(__import__("os").environ.get("KRONOS_USER_DIR", "runtime"))
    output = root / "research" / "verified_qfq_backfills" / day.replace("-", "")
    output.mkdir(parents=True, exist_ok=True)
    report = {
        "trade_date": day, "codes_requested": len(codes), "workers": args.workers,
        "listing_metadata_status": listing_metadata_status,
        "listing_metadata_codes": len(listing_dates),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "counts": counts, "results": results,
    }
    path = output / "baostock_qfq_report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"report": str(path), **{k: v for k, v in report.items() if k != "results"}},
                     ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
