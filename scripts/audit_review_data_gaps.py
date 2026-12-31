"""Read-only full-universe audit for after-close review data gaps.

The CSV intentionally keeps provider columns separate. It does not merge money
flow methods, infer that a stock had no announcement/LHB row, or treat news row
counts as verified positive evidence.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KRONOS_CONFIG_DIR", str(ROOT / "runtime" / "config"))

from data_store.market_snapshot_repo import get_verified_pingan_flow_pairs
from data_store.daily_market_data_service import _rights_source
from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

DEFAULT_DB = ROOT / "runtime" / "data" / "lumo_data.sqlite"
DEFAULT_OUTPUT = ROOT / "runtime" / "results" / "data_audit"
QFQ_AS_OF = "2026-11-20"
SCOPE_PREFIXES = ("000", "001", "002", "003", "600", "601", "603", "605")
OFFICIAL_HOST_SUFFIXES = (
    "gov.cn", "csrc.gov.cn", "sse.com.cn", "szse.cn", "bse.cn", "cninfo.com.cn",
)


def _code(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[-6:].zfill(6) if digits else ""


def _rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    return conn.execute(sql, params).fetchall()


def _load_qfq_universe(conn: sqlite3.Connection) -> tuple[dict[str, dict], str]:
    candidates = _rows(
        conn,
        """SELECT batch_id, code, adjustment_contract_json, adjustment_contract_id,
                  adjustment_contract_status, observed_start, observed_end, row_count,
                  source, fetch_status, persist_status
           FROM ohlcv_observation_batch
           WHERE dataset='ohlcv' AND frequency='1d' AND source='tongdaxin_terminal'
           ORDER BY observed_end DESC, received_at DESC""",
    )
    selected: dict[str, dict] = {}
    for row in candidates:
        code = _code(row[1])
        if not code or not code.startswith(SCOPE_PREFIXES) or code in selected:
            continue
        try:
            contract = json.loads(row[2] or "{}")
        except (TypeError, ValueError):
            contract = {}
        if (contract.get("adjustment_mode") != "qfq"
                or contract.get("basis_reference") != f"front_adjusted_as_of_{QFQ_AS_OF}"):
            continue
        selected[code] = {
            "batch_id": str(row[0]),
            "adjustment_contract_id": str(row[3] or ""),
            "adjustment_contract_status": str(row[4] or "unknown"),
            "observed_start": str(row[5] or ""),
            "observed_end": str(row[6] or ""),
            "declared_bar_count": int(row[7] or 0),
            "source": str(row[8] or ""),
            "fetch_status": str(row[9] or ""),
            "persist_status": str(row[10] or ""),
        }
    contract_ids = Counter(item["adjustment_contract_id"] for item in selected.values())
    contract_id = contract_ids.most_common(1)[0][0] if contract_ids else ""
    return selected, contract_id


def _count_by_code(rows: list[sqlite3.Row], code_index: int = 0) -> Counter:
    counts: Counter = Counter()
    for row in rows:
        code = _code(row[code_index])
        if code:
            counts[code] += 1
    return counts


def _selected_batch_bar_stats(conn: sqlite3.Connection, batch_ids: list[str]) -> dict[str, tuple[int, str]]:
    """Count bars on each selected batch, without assuming one shared contract id."""
    selected = list(dict.fromkeys(str(batch_id) for batch_id in batch_ids if batch_id))
    stats: dict[str, tuple[int, str]] = {}
    # Keep the parameter count below SQLite builds that still cap it at 999.
    for offset in range(0, len(selected), 500):
        chunk = selected[offset:offset + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows = _rows(
            conn,
            f"""SELECT b.batch_id, COUNT(o.ts) AS n, MAX(o.ts) AS latest_bar
                FROM ohlcv_observation_batch b
                LEFT JOIN ohlcv_observation_bar o ON o.batch_id=b.batch_id
                WHERE b.batch_id IN ({placeholders})
                GROUP BY b.batch_id""",
            tuple(chunk),
        )
        stats.update({str(row[0]): (int(row[1] or 0), str(row[2] or "")) for row in rows})
    return stats


def _audit_pingan_session(conn, codes, review_as_of):
    from data_store.official_calendar import calendar_rows
    from data_store.pingan_qfq_extension import CONTRACT_VERSION, _anchor_day

    cutoff = date.fromisoformat(review_as_of)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    if now < datetime.combine(cutoff, time(15, 5), now.tzinfo):
        raise ValueError("Only completed sessions can be audited")
    schedule, _ = calendar_rows((cutoff - timedelta(days=31)).isoformat(), review_as_of)
    sessions = [date.fromisoformat(day).isoformat() for day, opened in schedule if opened]
    if len(sessions) < 5 or sessions[-1] != review_as_of:
        raise ValueError("Audit date is not a confirmed exchange session")
    flow_days = sessions[-5:]
    verified_flow = defaultdict(set)
    for day, code in get_verified_pingan_flow_pairs(trade_dates=flow_days, connection=conn):
        verified_flow[_code(code)].add(day)
    batches = _rows(conn, """
        SELECT b.code,b.source,b.fetch_status,b.adjustment_contract_status,b.adjustment_contract_json,
               b.provider_contract_version,b.payload_sha256,b.observed_start
        FROM ohlcv_observation_batch b JOIN ohlcv_observation_bar o ON o.batch_id=b.batch_id
        WHERE b.source='pingan_terminal' AND b.dataset='ohlcv' AND b.frequency='1d'
          AND b.observed_end=? AND o.ts=b.observed_end
          AND o.low>0 AND o.open BETWEEN o.low AND o.high AND o.close BETWEEN o.low AND o.high
          AND o.volume>=0 AND o.amount>=0
        """, (review_as_of + " 00:00:00",))
    accepted = defaultdict(lambda: defaultdict(set))
    rights = {}
    for row in batches:
        code, version = _code(row["code"]), row["provider_contract_version"]
        if code not in codes or not row["payload_sha256"] or version not in {
            "pingan-desktop-qfq-daily-text-v1", CONTRACT_VERSION,
        }:
            continue
        if version not in rights:
            try:
                require_source_rights("pingan_terminal", "ohlcv", "current_review", frequency="1d",
                                      requested_source_contract_version=version)
                rights[version] = True
            except SourceRightsBlocked:
                rights[version] = False
        if not rights[version]:
            continue
        try:
            item = dict(row)
            item["contract"] = json.loads(row["adjustment_contract_json"])
            if _anchor_day(item) == review_as_of:
                accepted[code][row["observed_start"]].add(row["payload_sha256"])
        except (ValueError, TypeError, AttributeError):
            continue
    states = {code: "conflicting_batches" if any(len(hashes) > 1 for hashes in accepted[code].values())
              else "verified_anchor_present" if accepted[code] else "missing_verified_anchor"
              for code in codes}
    return states, verified_flow, flow_days


def build_audit(db_path: Path, *, review_as_of: str | None = None) -> tuple[list[dict], dict]:
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        universe, contract_id = _load_qfq_universe(conn)
        codes = set(universe)
        if not codes:
            raise RuntimeError(f"No TDX QFQ universe found for anchor {QFQ_AS_OF}")

        bars_by_batch = _selected_batch_bar_stats(
            conn, [item["batch_id"] for item in universe.values()],
        )

        status_rows = _rows(
            conn,
            "SELECT code, status, source, trade_date FROM security_daily_status WHERE trade_date=?",
            (QFQ_AS_OF,),
        )
        status_states: dict[str, set[str]] = defaultdict(set)
        status_sources: dict[str, set[str]] = defaultdict(set)
        for row in status_rows:
            code = _code(row[0])
            source = str(row[2] or "").strip().lower()
            if not code or not source:
                continue
            try:
                require_source_rights(
                    _rights_source(source), "ohlcv", "current_review", frequency="1d",
                )
            except SourceRightsBlocked:
                continue
            status_states[code].add(str(row[1] or "").strip())
            status_sources[code].add(source)

        flow_rows = _rows(
            conn,
            "SELECT ts_code, source, trade_date FROM market_flow_daily "
            "WHERE (source='pingan_terminal' AND trade_date='2026-11-19') "
            "OR (source='eastmoney' AND trade_date='2026-11-18')",
        )
        pingan_flow = Counter()
        eastmoney_flow = Counter()
        pingan_days = ("2026-11-13", "2026-11-19", QFQ_AS_OF)
        verified_pingan = {
            (day, _code(code))
            for day, code in get_verified_pingan_flow_pairs(trade_dates=pingan_days, connection=conn)
        }
        for row in flow_rows:
            code = _code(row[0])
            if code not in codes:
                continue
            if row[1] == "pingan_terminal":
                pingan_flow[code] += 1
            elif row[1] == "eastmoney":
                eastmoney_flow[code] += 1

        ths_rows = _rows(
            conn,
            "SELECT ts_code, source_id, trade_date FROM external_moneyflow_observation "
            "WHERE trade_date=?",
            (QFQ_AS_OF,),
        )
        ths_flow = Counter()
        ths_sources = Counter()
        for row in ths_rows:
            code = _code(row[0])
            if code in codes:
                ths_flow[code] += 1
                ths_sources[str(row[1] or "unknown")] += 1

        news_rows = _rows(
            conn,
            "SELECT code, published_at, url FROM stock_related_news",
        )
        news_count = Counter()
        dated_news_count = Counter()
        dated_official_host_news_count = Counter()
        for row in news_rows:
            code = _code(row[0])
            if code not in codes:
                continue
            news_count[code] += 1
            published = str(row[1] or "")[:10]
            if "2024-11-20" <= published <= QFQ_AS_OF:
                dated_news_count[code] += 1
                host = (urlparse(str(row[2] or "")).hostname or "").lower()
                if any(host == suffix or host.endswith("." + suffix)
                       for suffix in OFFICIAL_HOST_SUFFIXES):
                    dated_official_host_news_count[code] += 1

        lhb_list_rows = _rows(conn, "SELECT ts_code FROM dragon_tiger_list")
        lhb_inst_rows = _rows(conn, "SELECT ts_code FROM dragon_tiger_inst")
        lhb_list = _count_by_code(lhb_list_rows)
        lhb_inst = _count_by_code(lhb_inst_rows)

        output: list[dict] = []
        for code in sorted(codes):
            item = universe[code]
            bar_count, latest_bar = bars_by_batch.get(item["batch_id"], (0, ""))
            has_anchor_bar = latest_bar.startswith(QFQ_AS_OF)
            states = status_states.get(code, set())
            if has_anchor_bar:
                gap_classification = "present"
            elif states == {"0"}:
                gap_classification = "verified_suspended_no_bar_expected"
            elif states == {"1"}:
                gap_classification = "missing_bar_on_reported_trading_day"
            elif states:
                gap_classification = "market_status_conflict"
            else:
                gap_classification = "market_status_unknown"
            output.append({
                "code": code,
                "qfq_source": item["source"],
                "qfq_contract_id": item["adjustment_contract_id"],
                "qfq_contract_status": item["adjustment_contract_status"],
                "qfq_as_of": QFQ_AS_OF if latest_bar.startswith(QFQ_AS_OF) else latest_bar[:10],
                "qfq_bar_count": bar_count,
                "qfq_fetch_status": item["fetch_status"],
                "qfq_persist_status": item["persist_status"],
                "market_status_20261120": "/".join(sorted(states)) if states else "unknown",
                "market_status_source": "/".join(sorted(status_sources.get(code, set()))),
                "qfq_gap_classification": gap_classification,
                "pingan_flow_rows_20261119": pingan_flow[code],
                **{
                    f"pingan_verified_{day.replace('-', '')}": (day, code) in verified_pingan
                    for day in pingan_days
                },
                "eastmoney_flow_rows_20261118": eastmoney_flow[code],
                "ths_flow_rows_20261120_separate": ths_flow[code],
                "news_rows_total": news_count[code],
                "news_rows_dated_2y": dated_news_count[code],
                "news_rows_official_host_dated_2y": dated_official_host_news_count[code],
                "dragon_tiger_list_rows": lhb_list[code],
                "dragon_tiger_inst_rows": lhb_inst[code],
            })

        summary = {
            "as_of": QFQ_AS_OF,
            "universe": "Shanghai/Shenzhen main-board code prefixes; non-ST roster as exported in the anchored TDX QFQ batch",
            "universe_count": len(codes),
            "qfq_contract_id": contract_id if len({
                item["adjustment_contract_id"] for item in universe.values()
            }) <= 1 else None,
            "qfq_contract_ids": dict(Counter(
                item["adjustment_contract_id"] for item in universe.values()
            )),
            "qfq_bars_present_as_of": sum(bool(bars_by_batch.get(item["batch_id"], (0, ""))[1].startswith(QFQ_AS_OF)) for item in universe.values()),
            "qfq_empty_or_not_as_of": sum(not bars_by_batch.get(item["batch_id"], (0, ""))[1].startswith(QFQ_AS_OF) for item in universe.values()),
            "qfq_verified_suspended_no_bar_expected": sum(
                item["qfq_gap_classification"] == "verified_suspended_no_bar_expected" for item in output
            ),
            "qfq_missing_bar_on_reported_trading_day": sum(
                item["qfq_gap_classification"] == "missing_bar_on_reported_trading_day" for item in output
            ),
            "qfq_market_status_conflict": sum(
                item["qfq_gap_classification"] == "market_status_conflict" for item in output
            ),
            "qfq_market_status_unknown": sum(
                item["qfq_gap_classification"] == "market_status_unknown" for item in output
            ),
            "pingan_flow_codes_20261119": sum(pingan_flow[c] > 0 for c in codes),
            "pingan_verified_codes_by_date": {
                day: sum((day, code) in verified_pingan for code in codes)
                for day in pingan_days
            },
            "eastmoney_flow_codes_20261118": sum(eastmoney_flow[c] > 0 for c in codes),
            "ths_flow_codes_20261120_separate": sum(ths_flow[c] > 0 for c in codes),
            "ths_flow_source_ids": dict(ths_sources),
            "news_codes_any": sum(news_count[c] > 0 for c in codes),
            "news_codes_with_published_date_in_2y": sum(dated_news_count[c] > 0 for c in codes),
            "news_official_host_rows_dated_2y": sum(dated_official_host_news_count.values()),
            "news_codes_with_official_host_dated_2y": sum(
                dated_official_host_news_count[c] > 0 for c in codes
            ),
            "dragon_tiger_list_codes_any": sum(lhb_list[c] > 0 for c in codes),
            "dragon_tiger_inst_codes_any": sum(lhb_inst[c] > 0 for c in codes),
            "notes": [
                "Flow provider columns are kept separate; THS aggregate flow is not promoted into the size-bucket production table.",
                "News row counts are availability indicators, not verified positive evidence counts.",
                "Official-host counts are URL-host coverage only; they do not mean the linked original text or directional claim has been reviewed.",
                "No LHB row is not proof of not being listed unless the source supplied a complete, date-bounded result.",
                "A missing target-day bar is not treated as an acquisition gap when an authorized source verifies the stock was suspended that session.",
            ],
        }
        if review_as_of:
            states, verified_flow, flow_days = _audit_pingan_session(conn, codes, review_as_of)
            for item in output:
                code = item["code"]
                item["review_as_of"] = review_as_of
                item["pingan_qfq_anchor_status"] = states[code]
                item["pingan_flow_verified_sessions_5d"] = len(verified_flow[code])
            summary["pingan_review_session"] = {
                "review_as_of": review_as_of,
                "roster_anchor": QFQ_AS_OF,
                "roster_count": len(codes),
                "qfq_anchor_status_counts": dict(Counter(states.values())),
                "flow_sessions": flow_days,
                "verified_flow_codes_by_session": {day: sum(day in verified_flow[code] for code in codes)
                                                   for day in flow_days},
                "complete_five_session_flow_codes": sum(len(verified_flow[code]) == 5 for code in codes),
            }
        return output, summary
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--review-as-of", help="Also check exact-day PingAn coverage for this completed session")
    args = parser.parse_args()
    rows, summary = build_audit(args.db, review_as_of=args.review_as_of)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = date.today().strftime("%Y%m%d")
    if args.review_as_of:
        stamp += "_review_" + date.fromisoformat(args.review_as_of).strftime("%Y%m%d")
    csv_path = args.output_dir / f"mainboard_review_data_gaps_{stamp}.csv"
    json_path = args.output_dir / f"mainboard_review_data_gaps_{stamp}.json"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"summary": summary, "csv": str(csv_path), "json": str(json_path)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
