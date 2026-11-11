#!/usr/bin/env python3
"""收盘后 EOD 快照计划任务。

默认关闭，必须显式设置 ``EOD_COLLECTOR_ENABLED=1`` 且准备好点时股票池、
Tushare 授权和来源契约。它作为独立容器/进程运行，不由页面请求触发网络。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

# 允许从仓库根目录以 ``python scripts/...`` 直接运行，也与容器 WORKDIR=/app 一致。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from data_store.eod_collector import collect_eod_snapshot
from data_store import market_snapshot_repo, tushare_client


logger = logging.getLogger("lumo.eod_collector")


def _enabled() -> bool:
    return os.getenv("EOD_COLLECTOR_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}


def _tz() -> ZoneInfo:
    try:
        return ZoneInfo(os.getenv("EOD_TIMEZONE", "Asia/Shanghai"))
    except Exception:  # noqa: BLE001
        return ZoneInfo("Asia/Shanghai")


def _load_roster(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        payload = payload.get("roster", payload.get("items", []))
    if not isinstance(payload, list) or not payload:
        raise RuntimeError(f"expected roster is empty or invalid: {path}")
    return [dict(row) if isinstance(row, dict) else {"ts_code": str(row)} for row in payload]


def _fetch_daily(day: str):
    pro = tushare_client.get_pro()
    if pro is None:
        return []
    frame = pro.daily(trade_date=day)
    if frame is None or getattr(frame, "empty", True):
        return []
    return frame.to_dict(orient="records")


def _has_snapshot(root: Path, day: str) -> bool:
    return any(root.joinpath(day).glob("*/manifest.json"))


def run_once(day: str) -> dict:
    if not _enabled():
        return {"status": "disabled", "trade_date": day}
    roster_path = Path(os.getenv("EOD_ROSTER_PATH", "/data/user/research/eod_roster/expected.json"))
    output_root = Path(os.getenv("EOD_OUTPUT_ROOT", "/data/user/research/eod_snapshots"))
    ledger_path = Path(os.getenv("EOD_REQUEST_LEDGER_PATH", "/data/user/research/eod_request_log.jsonl"))
    roster = _load_roster(roster_path)
    if _has_snapshot(output_root, day):
        return {"status": "already_recorded", "trade_date": day}
    now = dt.datetime.now(dt.timezone.utc)
    permission = os.getenv("EOD_PERMISSION_STATUS", "unknown")
    try:
        result = collect_eod_snapshot(
            anchor_date=day,
            batch_cutoff_at=now,
            expected_roster=roster,
            fetch_daily=_fetch_daily,
            output_root=output_root,
            source_id=os.getenv("EOD_SOURCE_ID", "tushare"),
            source_contract_id=os.getenv("EOD_SOURCE_CONTRACT_ID", "tushare-daily-v1"),
            source_revision=os.getenv("EOD_SOURCE_REVISION", "unrecorded"),
            adjustment_version=os.getenv("EOD_ADJUSTMENT_VERSION", "none"),
            code_version=os.getenv("EOD_CODE_VERSION", "dev"),
            permission_status=permission,
            required_fields_status=os.getenv("EOD_REQUIRED_FIELDS_STATUS", "unknown"),
            request_ledger_path=ledger_path,
            request_started_at=now,
            request_finished_at=dt.datetime.now(dt.timezone.utc),
            fetch_status="success" if tushare_client.get_pro() is not None else "blocked_permission",
            fetch_error="" if tushare_client.get_pro() is not None else "tushare_unavailable",
        )
    except Exception as exc:  # noqa: BLE001 — 任务失败写日志，下一交易日重试
        logger.exception("EOD collection failed for %s: %s", day, exc)
        return {"status": "failed", "trade_date": day, "error": str(exc)}
    if result["status"] == "ready" and os.getenv("EOD_PERSIST_NORMALIZED", "0") == "1":
        # 只有 manifest 已 ready 才能回写现有规范化行情缓存；失败时不把快照降级为 ready。
        import pandas as pd
        rows = json.loads(Path(result["raw_path"]).read_text(encoding="utf-8"))
        market_snapshot_repo.upsert_daily_df(pd.DataFrame(rows))
    logger.info("EOD collection %s: %s", day, result["status"])
    return result


def _next_run(now: dt.datetime, run_at: str) -> dt.datetime:
    hour, minute = (int(part) for part in run_at.split(":", 1))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += dt.timedelta(days=1)
    return candidate


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the opt-in close-after EOD snapshot collector")
    parser.add_argument("--once", action="store_true", help="run one explicit trade date and exit")
    parser.add_argument("--trade-date", help="YYYYMMDD or YYYY-MM-DD; required with --once")
    args = parser.parse_args()
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    if not _enabled():
        logger.warning("EOD_COLLECTOR_ENABLED is not set; collector remains disabled")
        return 0
    tz = _tz()
    if args.once:
        day = (args.trade_date or dt.datetime.now(tz).strftime("%Y%m%d")).replace("-", "")
        run_once(day)
        return 0
    run_at = os.getenv("EOD_RUN_AT", "16:30")
    while True:
        now = dt.datetime.now(tz)
        if now.weekday() < 5 and now.strftime("%H:%M") >= run_at:
            run_once(now.strftime("%Y%m%d"))
            time.sleep(60)
            continue
        target = _next_run(now, run_at)
        time.sleep(min(max((target - now).total_seconds(), 5), 60))


if __name__ == "__main__":
    raise SystemExit(main())

