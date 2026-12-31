#!/usr/bin/env python3
"""Run an auditable 100-stock EOD multi-source pilot without touching live caches.

The pilot reads a frozen local main-board universe, queries the same scheduler
fetch/reconcile path used by EOD collection, checks the local key coverage, and
writes one immutable shadow snapshot.  Provider rights are checked normally;
the shadow manifest is deliberately non-formal until its roster/field gates are
verified.  No production canonical rows are overwritten by this test.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import logging
import os
import random
import sqlite3
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _normalize_day(value: str) -> str:
    compact = str(value or "").replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        raise ValueError("trade date must be YYYYMMDD or YYYY-MM-DD")
    dt.date(int(compact[:4]), int(compact[4:6]), int(compact[6:8]))
    return compact


def _main_board(code: str) -> bool:
    return str(code).zfill(6).startswith(("600", "601", "603", "605", "000", "001", "002", "003"))


def _pick_roster(universe_path: Path, db_path: Path, count: int, seed: int) -> list[dict[str, str]]:
    with universe_path.open("r", encoding="utf-8-sig", newline="") as stream:
        source_rows = list(csv.DictReader(stream))
    db = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=15.0)
    try:
        local_codes = {
            str(row[0]).zfill(6)
            for row in db.execute("SELECT DISTINCT code FROM ohlcv WHERE frequency='1d'")
        }
    finally:
        db.close()

    eligible: dict[str, str] = {}
    for row in source_rows:
        code = str(row.get("code") or "").strip().zfill(6)
        name = str(row.get("name") or "").strip()
        if (code in local_codes and _main_board(code)
                and "ST" not in name.upper() and "退" not in name):
            eligible.setdefault(code, name)
    if len(eligible) < count:
        raise RuntimeError(f"eligible local main-board universe has {len(eligible)} rows; need {count}")
    selected = list(eligible.items())
    random.Random(seed).shuffle(selected)
    return [{"ts_code": code, "name": name, "status": "unknown", "status_available_at": ""}
            for code, name in selected[:count]]


def _local_day_state(db_path: Path, roster: list[dict[str, str]], day: str) -> dict[str, dict]:
    db = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=15.0)
    db.row_factory = sqlite3.Row
    result = {}
    try:
        for item in roster:
            code = item["ts_code"]
            ts = f"{day[:4]}-{day[4:6]}-{day[6:]} 00:00:00"
            ohlcv = db.execute(
                "SELECT open,high,low,close,volume,amount FROM ohlcv "
                "WHERE code=? AND frequency='1d' AND ts=?", (code, ts),
            ).fetchone()
            suffix = ".SH" if code.startswith("6") else ".SZ"
            market = db.execute(
                "SELECT open,high,low,close,pre_close,pct_chg,vol,amount FROM market_daily "
                "WHERE ts_code IN (?,?) AND trade_date=? LIMIT 1",
                (code, code + suffix, day),
            ).fetchone()
            result[code] = {
                "ohlcv": dict(ohlcv) if ohlcv else None,
                "market_daily": dict(market) if market else None,
            }
    finally:
        db.close()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", default="2026-11-12")
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--seed", type=int, default=20261112)
    parser.add_argument(
        "--universe", default=str(ROOT / "runtime/research/1000_stock_sep_oct_3d_replay_20261103/universe.csv"),
    )
    args = parser.parse_args()
    day = _normalize_day(args.trade_date)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    # Resolve the already owner-confirmed local scopes for this one process;
    # do not edit the user's permission file or promote the shadow result.
    os.environ.setdefault("KRONOS_CONFIG_DIR", str(ROOT / "runtime/config"))
    os.environ["EOD_COLLECTION_SOURCES"] = "eastmoney,sina,pingan_terminal"
    roster = _pick_roster(Path(args.universe), ROOT / "runtime/data/lumo_data.sqlite", args.count, args.seed)
    local = _local_day_state(ROOT / "runtime/data/lumo_data.sqlite", roster, day)

    from data_store.eod_control_state import configured_collection_sources
    from data_store.eod_collector import collect_eod_snapshot
    from data_store.market_data_service import read_scheduled_daily_history
    from scripts.eod_collector_scheduler import _fetch_daily

    sources = configured_collection_sources()
    started = dt.datetime.now(dt.timezone.utc)
    batch = _fetch_daily(day, roster)
    finished = dt.datetime.now(dt.timezone.utc)
    rows = batch.get("rows") or []
    rows_by_code = {str(row.get("ts_code")): row for row in rows}
    inserts = sorted(code for code in rows_by_code if not any(local.get(code, {}).values()))
    existing_keys = sorted(code for code in rows_by_code if any(local.get(code, {}).values()))
    missing_fields = {
        field: sum(1 for row in rows if row.get(field) is None)
        for field in ("open", "high", "low", "close", "volume", "amount", "pct_chg")
    }

    # A shadow root avoids interrupting current-review users: the real EOD
    # collector still requires a verified point-in-time roster and field gate.
    pilot_root = ROOT / "runtime/research/eod_multisource_pilot" / f"{day}-seed{args.seed}"
    if pilot_root.exists():
        pilot_root = pilot_root / started.strftime("%H%M%S")
    result = collect_eod_snapshot(
        anchor_date=day,
        batch_cutoff_at=finished,
        expected_roster=roster,
        fetch_daily=lambda _requested_day: batch,
        output_root=pilot_root / "snapshots",
        source_id=batch.get("source_id") or "multi_source_pilot",
        source_contract_id=batch.get("source_contract_id") or "unverified",
        source_revision="local-pilot-v1",
        adjustment_version=batch.get("adjustment_version") or "per_row_source_contract",
        code_version="multi-source-eod-pilot-20261112",
        permission_status="unknown",
        required_fields_status="unknown",
        request_ledger_path=pilot_root / "request_ledger.jsonl",
        request_started_at=started,
        request_finished_at=finished,
    )

    # Read it back through the project's normal snapshot reader to confirm the
    # adapter wrote a usable row representation. Then drop fetched payload refs.
    round_trip_n = sum(
        1 for item in roster
        if read_scheduled_daily_history(item["ts_code"], root=pilot_root / "snapshots")
    )
    request_params = batch.get("params") or {}
    attempts = request_params.get("provider_attempts") or []
    source_stats: dict[str, dict[str, int]] = {}
    for stock in attempts:
        for run in stock.get("source_runs") or []:
            source = str(run.get("requested_source") or "unknown")
            stats = source_stats.setdefault(source, {"stocks_attempted": 0, "returned": 0, "empty_or_invalid": 0,
                                                     "blocked_by_policy": 0, "request_error": 0})
            stats["stocks_attempted"] += 1
            for attempt in run.get("attempts") or []:
                status = str(attempt.get("status") or "unknown")
                if status in stats:
                    stats[status] += 1
                if attempt.get("source") == "efinance":
                    efin = source_stats.setdefault("efinance_transport", {
                        "stocks_attempted": 0, "returned": 0, "empty_or_invalid": 0,
                        "blocked_by_policy": 0, "request_error": 0,
                    })
                    efin["stocks_attempted"] += 1
                    if status in efin:
                        efin[status] += 1

    summary = {
        "trade_date": day,
        "seed": args.seed,
        "requested_stock_count": len(roster),
        "configured_sources": list(sources),
        "local_target_date_rows_before_fetch": {
            "ohlcv": sum(1 for item in local.values() if item["ohlcv"]),
            "market_daily": sum(1 for item in local.values() if item["market_daily"]),
        },
        "fetched_and_reconciled_rows": len(rows),
        "rows_without_same_day_local_key": len(inserts),
        "rows_with_same_day_local_key": len(existing_keys),
        "missing_field_counts": missing_fields,
        "selected_source_counts": {
            source: sum(1 for row in rows if row.get("source_id") == source)
            for source in sorted({str(row.get("source_id") or "unknown") for row in rows})
        },
        "reconciliation_status_counts": {
            status: sum(1 for report in request_params.get("source_reconciliation", [])
                        if report.get("status") == status)
            for status in sorted({str(report.get("status") or "unknown")
                                  for report in request_params.get("source_reconciliation", [])})
        },
        "source_attempts": source_stats,
        "snapshot_status": result["status"],
        "snapshot_path": result["manifest_path"],
        "round_trip_read_stock_count": round_trip_n,
        "formal_use": False,
        "note": "shadow pilot; status/field gates intentionally unverified; production cache was not modified",
        "sample_codes": [{"code": item["ts_code"], "name": item["name"]} for item in roster],
    }
    pilot_root.mkdir(parents=True, exist_ok=True)
    (pilot_root / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    lines = [
        f"# EOD 多来源 100 股试采（{day}）", "",
        f"- 抽样数：{len(roster)}；返回并去重后的股票行：{len(rows)}。",
        f"- 本地同日已有 OHLCV 行：{summary['local_target_date_rows_before_fetch']['ohlcv']}；"
        f"market_daily 行：{summary['local_target_date_rows_before_fetch']['market_daily']}。",
        f"- 本地无同日键、在本次影子快照新增：{len(inserts)}；已有同日键需补缺字段：{len(existing_keys)}。",
        f"- 回读快照成功覆盖：{round_trip_n} 只。manifest 状态：`{result['status']}`（影子测试，不进入正式研判）。",
        "- 生产 `ohlcv` / `market_daily` 未写入或覆盖；临时供应商候选在快照落盘后释放。",
        "", "## 来源请求计数", "", "```json",
        json.dumps(source_stats, ensure_ascii=False, indent=2), "```", "",
        "## 缺失字段计数", "", "```json",
        json.dumps(missing_fields, ensure_ascii=False, indent=2), "```", "",
        "样本代码、来源尝试、交叉核对摘要和快照路径见同目录 `summary.json` 与 `request_ledger.jsonl`。",
    ]
    (pilot_root / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    rows.clear()
    batch.clear()
    del batch, rows, rows_by_code, local
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
