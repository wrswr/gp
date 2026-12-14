#!/usr/bin/env python3
"""Persist current and prior-year same-period gross-margin snapshots.

The adapter must return both report dates and provider publication dates.
Existing key-indicator rows are insert-only: exact matches are idempotent;
conflicts stop the run instead of silently replacing local evidence.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import json
import math
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analysis.fundamental_data_collector import FundamentalDataCollector
from data_store.connection import get_conn, sqlite_write_scope
from data_store.source_rights_gate import SourceRightsBlocked, check_source_rights


SOURCE_ID = "eastmoney"
SOURCE_ROW = "eastmoney_f10_zyzb"
STATEMENT_TYPE = "key_indicators"


def _date(value: object) -> str | None:
    result = FundamentalDataCollector._normalize_data_as_of(value)
    return result[:10] if result else None


def _percent(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not 0.0 <= number <= 100.0:
        return None
    return round(number, 2)


def _prepare_rows(code: str, report: dict, as_of: str, received_at: str) -> list[dict]:
    report_date = _date(report.get("report_date"))
    published_at = _date(report.get("published_at"))
    gross_margin = _percent(report.get("gross_margin"))
    previous_report_date = _date(report.get("gross_margin_prev_report_date"))
    previous_published_at = _date(report.get("gross_margin_prev_published_at"))
    previous_gross_margin = _percent(report.get("gross_margin_prev"))
    source_url = str(report.get("source_url") or "").strip()

    if not report_date or not published_at or gross_margin is None:
        raise RuntimeError("current_gross_margin_or_publication_time_missing")
    if report_date > published_at or published_at > as_of:
        raise RuntimeError("current_gross_margin_not_visible_at_cutoff")
    if not source_url.startswith("https://data.eastmoney.com/bbsj/"):
        raise RuntimeError("unexpected_fundamental_source_url")
    if not previous_report_date or not previous_published_at or previous_gross_margin is None:
        raise RuntimeError("previous_same_period_gross_margin_or_publication_time_missing")
    try:
        current_day = date.fromisoformat(report_date)
        previous_day = date.fromisoformat(previous_report_date)
        previous_publication_day = date.fromisoformat(previous_published_at)
        cutoff = date.fromisoformat(as_of)
    except ValueError as exc:
        raise RuntimeError("invalid_report_or_publication_date") from exc
    if (previous_day.year != current_day.year - 1
            or previous_day.month != current_day.month
            or previous_day.day != current_day.day):
        raise RuntimeError("previous_report_is_not_same_period_last_year")
    if previous_day > previous_publication_day or previous_publication_day > cutoff:
        raise RuntimeError("previous_gross_margin_not_visible_at_cutoff")

    ts_code = f"{code}.{ 'SH' if code.startswith('6') else 'SZ' }"
    result = []
    for row_date, margin, published in (
        (report_date, gross_margin, published_at),
        (previous_report_date, previous_gross_margin, previous_published_at),
    ):
        result.append({
            "code": code,
            "ts_code": ts_code,
            "statement_type": STATEMENT_TYPE,
            "report_date": row_date,
            "period": "same_period_gross_margin",
            "source": SOURCE_ROW,
            "items": {
                "gross_margin": margin,
                "published_at": published,
                "source_url": source_url,
                "data_source": report.get("data_source"),
                "source_id": SOURCE_ID,
                "metric_contract": "eastmoney_RPT_LICO_FN_CPD_XSMLL_percent",
                "received_at": received_at,
            },
        })
    return result


def _existing_action(conn, row: dict) -> str:
    existing = conn.execute(
        """SELECT source,items_json FROM financial_statement
            WHERE code=? AND statement_type=? AND report_date=?""",
        (row["code"], row["statement_type"], row["report_date"]),
    ).fetchone()
    if existing is None:
        return "insert"
    try:
        items = json.loads(existing["items_json"] or "{}")
    except (TypeError, ValueError):
        raise RuntimeError(f"existing_key_indicator_json_invalid:{row['report_date']}")
    expected = row["items"]
    if (
        str(existing["source"] or "") == row["source"]
        and _percent(items.get("gross_margin")) == expected["gross_margin"]
        and _date(items.get("published_at")) == expected["published_at"]
        and str(items.get("source_url") or "") == expected["source_url"]
    ):
        return "unchanged"
    raise RuntimeError(f"existing_key_indicator_conflict:{row['report_date']}")


def persist(rows: list[dict]) -> dict:
    conn = get_conn()
    actions = [(row, _existing_action(conn, row)) for row in rows]
    inserts = [(row, action) for row, action in actions if action == "insert"]
    now = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    if not inserts:
        return {"status": "already_present_same_values", "inserted": 0, "unchanged": len(rows)}

    conn.execute("BEGIN IMMEDIATE")
    try:
        with sqlite_write_scope(
            conn, operation="verified_gross_margin_snapshot_backfill",
            correlation_id=rows[0]["code"],
        ):
            for row, _ in inserts:
                conn.execute(
                    """INSERT INTO financial_statement(
                           code,ts_code,statement_type,report_date,period,
                           source,currency,items_json,created_at
                       ) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        row["code"], row["ts_code"], row["statement_type"],
                        row["report_date"], row["period"], row["source"], "CNY",
                        json.dumps(row["items"], ensure_ascii=False, sort_keys=True), now,
                    ),
                )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {
        "status": "inserted_verified_snapshots",
        "inserted": len(inserts),
        "unchanged": len(rows) - len(inserts),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="适配器补录带披露时点的同报告期毛利率快照")
    parser.add_argument("--code", required=True, help="六位沪深股票代码")
    parser.add_argument("--as-of", required=True, help="PIT 截止日 YYYY-MM-DD")
    parser.add_argument("--dry-run", action="store_true", help="只获取和核验，不写库")
    args = parser.parse_args()
    code = str(args.code).strip()
    if len(code) != 6 or not code.isdigit():
        raise SystemExit("code must be six digits")
    try:
        date.fromisoformat(args.as_of)
    except ValueError as exc:
        raise SystemExit("as-of must be YYYY-MM-DD") from exc

    try:
        rights = check_source_rights(
            SOURCE_ID, "fundamental", "current_review", frequency="snapshot",
        )
        if not rights.allowed:
            raise SourceRightsBlocked(rights)
        received_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
        report = FundamentalDataCollector(code, minimal_api_mode=True).get_financial_reports() or {}
        rows = _prepare_rows(code, report, args.as_of, received_at)
        actions = [_existing_action(get_conn(), row) for row in rows]
        persistence = (
            {"status": "dry_run", "insert": actions.count("insert"),
             "unchanged": actions.count("unchanged")}
            if args.dry_run else persist(rows)
        )
        print(json.dumps({
            "status": persistence["status"],
            "source": SOURCE_ID,
            "code": code,
            "as_of": args.as_of,
            "reports": [{
                "report_date": row["report_date"],
                "gross_margin": row["items"]["gross_margin"],
                "published_at": row["items"]["published_at"],
                "source_url": row["items"]["source_url"],
            } for row in rows],
            "persistence": persistence,
        }, ensure_ascii=False, sort_keys=True))
        return 0
    except (SourceRightsBlocked, RuntimeError) as exc:
        print(json.dumps({"status": "blocked_or_invalid", "reason": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
