#!/usr/bin/env python3
"""独立运行的盘后采集 worker；页面只持久化开关，不承载任务生命周期。"""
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
from data_store import market_snapshot_repo
from data_store.eod_control_state import (
    collector_preflight, configured_collection_sources, read_control, read_worker_status,
    resolve_expected_roster, write_worker_status,
)


logger = logging.getLogger("lumo.eod_collector")


def _enabled() -> bool:
    return read_control()["enabled"]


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


def _fetch_daily(day: str, expected_roster: list[dict], *, pingan_import=None, roster_metadata=None):
    """Compatibility entry point; provider logic lives in the EOD adapter."""
    from data_store.daily_market_data_service import get_eod_batch as fetch_eod_daily_batch

    return fetch_eod_daily_batch(
        day,
        expected_roster,
        source_order=configured_collection_sources(),
        pingan_import=pingan_import,
        roster_metadata=roster_metadata,
    )


def _market_daily_frame(rows: list[dict]) -> tuple[object, dict]:
    """Map safely verified raw bars to market_daily's Tushare-compatible units."""
    import math
    import pandas as pd

    mapped = []
    skipped = {"unknown_or_adjusted_basis": 0, "missing_required_fields": 0, "invalid_code": 0}
    for row in rows:
        source = str(row.get("source_id") or "").lower()
        contract = row.get("adjustment_contract") if isinstance(row.get("adjustment_contract"), dict) else {}
        if (
            source not in {"sina", "pingan_terminal", "baostock", "tushare", "jvquant"}
            or str(contract.get("adjustment_mode") or row.get("adjustment_basis") or "").lower() != "raw"
            or str(contract.get("basis_reference_status") or "").lower() != "known"
            or str(contract.get("basis_reference") or "").lower() != "unadjusted"
        ):
            skipped["unknown_or_adjusted_basis"] += 1
            continue
        try:
            digits = "".join(ch for ch in str(row.get("ts_code") or "").split(".", 1)[0] if ch.isdigit())
            if len(digits) != 6:
                skipped["invalid_code"] += 1
                continue
            exchange = str(row.get("ts_code") or "").split(".", 1)[1].upper() if "." in str(row.get("ts_code") or "") else ""
            if exchange not in {"SH", "SZ", "BJ"}:
                exchange = "SH" if digits.startswith("6") else "SZ" if digits.startswith(("0", "3")) else "BJ" if digits.startswith(("4", "8")) else ""
            if not exchange:
                skipped["invalid_code"] += 1
                continue
            values = [float(row.get(field)) for field in ("open", "high", "low", "close", "volume")]
            if (
                not all(math.isfinite(value) for value in values)
                or min(values[:4]) <= 0
                or values[4] < 0
                or values[2] > min(values[0], values[3])
                or max(values[0], values[3]) > values[1]
            ):
                raise ValueError("invalid required bar")
        except (TypeError, ValueError, OverflowError):
            skipped["missing_required_fields"] += 1
            continue
        amount = row.get("amount")
        pct_chg = row.get("pct_chg")
        pre_close = row.get("pre_close")
        change = row.get("change")
        def optional(value):
            try:
                parsed = float(value)
                return parsed if math.isfinite(parsed) else None
            except (TypeError, ValueError, OverflowError):
                return None
        amount, pct_chg, pre_close, change = [optional(v) for v in (amount, pct_chg, pre_close, change)]
        if amount is not None and amount < 0:
            amount = None
        try:
            amount = None if amount is None else float(amount) / 1000.0  # canonical CNY -> market_daily thousand CNY
            pct_chg = None if pct_chg is None else float(pct_chg)
            pre_close = None if pre_close is None else float(pre_close)
            change = None if change is None else float(change)
        except (TypeError, ValueError, OverflowError):
            skipped["missing_required_fields"] += 1
            continue
        mapped.append({
            "ts_code": f"{digits}.{exchange}",
            "trade_date": str(row.get("trade_date") or "").replace("-", ""),
            "open": values[0], "high": values[1], "low": values[2], "close": values[3],
            "pre_close": pre_close, "change": change, "pct_chg": pct_chg,
            "vol": values[4] / 100.0,  # canonical shares -> market_daily lots
            "amount": amount,
        })
    frame = pd.DataFrame(mapped)
    return frame, {"eligible_rows": len(mapped), "skipped_rows": skipped}


def _write_cache_receipt(output_root: Path, manifest: dict, receipt: dict) -> str:
    target = output_root / str(manifest["anchor_date"]) / str(manifest["snapshot_id"]) / "cache_write_receipt.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    if target.exists():
        if target.read_text(encoding="utf-8") != payload:
            raise ValueError(f"cache write receipt conflict: {target}")
    else:
        target.write_text(payload, encoding="utf-8", newline="\n")
    return str(target)


def _persist_market_daily(rows: list[dict], manifest: dict, *, day: str, output_root: Path) -> dict:
    """Persist valid authorized raw rows, including partial batches, idempotently."""
    enabled = os.getenv("EOD_PERSIST_NORMALIZED", "1").strip().lower() in {"1", "true", "yes", "on"}
    base = {"table": "market_daily", "written_rows": 0}
    if not enabled:
        return {**base, "status": "disabled"}
    if manifest.get("permission_status") != "verified":
        return {**base, "status": "blocked_by_source_rights"}
    frame, counts = _market_daily_frame(rows)
    if frame.empty:
        return {**base, "status": "no_safe_rows", **counts, "input_rows": len(rows)}

    written = int(market_snapshot_repo.upsert_daily_df(frame))
    from data_store.daily_market_data_service import publish_eod_rows
    allowed_keys = set(frame['ts_code'])
    research_cache = publish_eod_rows([row for row in rows if row.get('ts_code') in allowed_keys])
    created_at = dt.datetime.now(dt.timezone.utc).isoformat()
    receipt = {
        "schema_version": "eod-cache-write-receipt-v1",
        "snapshot_id": manifest.get("snapshot_id"),
        "trade_date": day,
        "table": "market_daily",
        "status": "written",
        "written_rows": written,
        "research_cache": research_cache,
        "input_rows": len(rows),
        **counts,
        "unit_mapping": {
            "volume": "shares_to_lots_divide_by_100",
            "amount": "CNY_to_thousand_CNY_divide_by_1000",
        },
        "source_row_sha256": str(manifest.get("input_sha256") or ""),
        "created_at": created_at,
    }
    receipt_path = _write_cache_receipt(output_root, manifest, receipt)
    return {**receipt, "receipt_path": receipt_path}


def run_once(day: str) -> dict:
    if not _enabled():
        return {"status": "disabled", "trade_date": day}
    output_root = Path(os.getenv("EOD_OUTPUT_ROOT", "/data/user/research/eod_snapshots"))
    ledger_path = Path(os.getenv("EOD_REQUEST_LEDGER_PATH", "/data/user/research/eod_request_log.jsonl"))
    try:
        roster, roster_metadata = resolve_expected_roster(day)
    except (OSError, ValueError) as exc:
        return {"status": "failed", "trade_date": day, "error": str(exc)}
    if not roster:
        return {
            "status": "waiting_for_candidate_list",
            "trade_date": day,
            "roster_source": roster_metadata,
        }
    blockers = collector_preflight()
    if blockers:
        return {"status": "blocked_permission", "trade_date": day, "reasons": blockers}
    now = dt.datetime.now(dt.timezone.utc)
    try:
        result = collect_eod_snapshot(
            anchor_date=day,
            batch_cutoff_at=now,
            expected_roster=roster,
            fetch_daily=lambda requested_day: _fetch_daily(
                requested_day, roster, roster_metadata=roster_metadata,
            ),
            output_root=output_root,
            source_id="multi_source",
            source_contract_id="unverified",
            source_revision=os.getenv("EOD_SOURCE_REVISION", "unrecorded"),
            adjustment_version="per_row_source_contract",
            code_version=os.getenv("EOD_CODE_VERSION", "dev"),
            permission_status="unknown",
            required_fields_status="unavailable",
            request_ledger_path=ledger_path,
            request_started_at=now,
            request_finished_at=dt.datetime.now(dt.timezone.utc),
            persist_daily=lambda rows, manifest: _persist_market_daily(
                rows, manifest, day=day, output_root=output_root,
            ),
        )
    except Exception as exc:  # noqa: BLE001 — 任务失败写日志，下一交易日重试
        logger.exception("EOD collection failed for %s: %s", day, exc)
        return {"status": "failed", "trade_date": day, "error": str(exc)}
    manifest = result.get("manifest") or {}
    result["cache_write"] = result.get("persistence") or {"status": "not_recorded", "written_rows": 0}
    result["cache_write_receipt_path"] = result["cache_write"].get("receipt_path")
    result["roster_source"] = roster_metadata
    logger.info("EOD collection %s: %s", day, result["status"])
    return result


def _next_run(now: dt.datetime, run_at: str) -> dt.datetime:
    hour, minute = (int(part) for part in run_at.split(":", 1))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += dt.timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate += dt.timedelta(days=1)
    return candidate


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the page-controlled close-after EOD collector")
    parser.add_argument("--once", action="store_true", help="run one explicitly enabled trade date and exit")
    parser.add_argument("--trade-date", help="YYYYMMDD or YYYY-MM-DD; used with --once")
    args = parser.parse_args()
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    tz = _tz()
    run_at = os.getenv("EOD_RUN_AT", "16:30")
    if args.once:
        day = (args.trade_date or dt.datetime.now(tz).strftime("%Y%m%d")).replace("-", "")
        result = run_once(day)
        write_worker_status(
            state=result.get("status", "unknown"),
            last_attempt_trade_date=day,
            last_run_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            last_result=result.get("status"),
            last_error=result.get("error"),
            last_result_detail={
                "source_details": result.get("source_details"),
                "cache_write": result.get("cache_write"),
                "reasons": result.get("reasons"),
                "roster_source": result.get("roster_source"),
            },
        )
        return 0 if result.get("status") in {"ready", "partial", "not_ready", "waiting_for_candidate_list"} else 1

    logger.info("EOD worker started; collection is controlled by the persistent page setting")
    while True:
        now = dt.datetime.now(tz)
        status = read_worker_status()
        last_attempt = str(status.get("last_attempt_trade_date") or "")
        if not _enabled():
            write_worker_status(state="disabled", next_run_at=None, blockers=[])
            time.sleep(15)
            continue

        blockers = collector_preflight()
        if blockers:
            write_worker_status(state="blocked", next_run_at=None, blockers=blockers)
            time.sleep(300)
            continue

        next_run = _next_run(now, run_at)
        if now.weekday() < 5 and now.strftime("%H:%M") >= run_at:
            day = now.strftime("%Y%m%d")
            attempt_day = str(status.get("attempt_day") or "")
            attempt_count = int(status.get("attempt_count") or 0) if attempt_day == day else 0
            max_attempts = max(1, int(os.getenv("EOD_MAX_ATTEMPTS_PER_DAY", "2")))
            retry_at_text = str(status.get("next_run_at") or "")
            retry_due = True
            if last_attempt == day and attempt_day == day and attempt_count > 0:
                try:
                    retry_at = dt.datetime.fromisoformat(retry_at_text.replace("Z", "+00:00"))
                    retry_due = retry_at.tzinfo is not None and dt.datetime.now(dt.timezone.utc) >= retry_at.astimezone(dt.timezone.utc)
                except ValueError:
                    retry_due = False
                except TypeError:
                    retry_due = False
                if not retry_due and status.get("state") == "retry_wait" and retry_at_text:
                    write_worker_status(state="retry_wait", next_run_at=retry_at_text, blockers=[])
                    time.sleep(min(60, max(5, int(os.getenv("EOD_RETRY_POLL_SECONDS", "30")))))
                    continue
            if retry_due and attempt_count < max_attempts and (last_attempt != day or attempt_day == day):
                write_worker_status(
                    state="running",
                    last_run_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                    last_error=None,
                    blockers=[],
                )
                result = run_once(day)
                if result.get("status") == "waiting_for_candidate_list":
                    next_check = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=60)
                    write_worker_status(
                        state="waiting_for_candidate_list",
                        next_run_at=next_check.isoformat(),
                        last_result=result.get("status"),
                        last_result_detail={"roster_source": result.get("roster_source")},
                        blockers=[],
                    )
                    time.sleep(60)
                    continue
                completed_attempts = attempt_count + 1
                retry_status = result.get("status") in {"partial", "not_ready", "failed"}
                can_retry = retry_status and completed_attempts < max_attempts
                next_retry = (
                    dt.datetime.now(dt.timezone.utc)
                    + dt.timedelta(seconds=max(60, int(os.getenv("EOD_RETRY_DELAY_SECONDS", "900"))))
                ).isoformat() if can_retry else None
                write_worker_status(
                    state=("disabled" if not _enabled() else "retry_wait" if can_retry else result.get("status", "waiting")),
                    last_attempt_trade_date=day,
                    attempt_day=day,
                    attempt_count=completed_attempts,
                    last_result=result.get("status"),
                    last_error=result.get("error"),
                    last_result_detail={
                        "source_details": result.get("source_details"),
                        "cache_write": result.get("cache_write"),
                        "reasons": result.get("reasons"),
                        "roster_source": result.get("roster_source"),
                    },
                    next_run_at=next_retry,
                )
                continue

        write_worker_status(state="waiting", next_run_at=next_run.isoformat(), blockers=[])
        time.sleep(15)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

