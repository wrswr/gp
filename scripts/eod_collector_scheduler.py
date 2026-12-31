#!/usr/bin/env python3
"""独立运行的盘后采集 worker；页面只持久化开关，不承载任务生命周期。"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

# 允许从仓库根目录以 ``python scripts/...`` 直接运行，也与容器 WORKDIR=/app 一致。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from data_store.eod_collector import collect_eod_snapshot
from data_store import market_snapshot_repo
from data_store.eod_run_lock import eod_run_lock
from data_store.eod_control_state import (
    collector_preflight, configured_collection_sources, read_control, read_worker_status,
    resolve_expected_roster, write_worker_status, status_path,
)


logger = logging.getLogger("lumo.eod_collector")


def _enabled() -> bool:
    return read_control()["enabled"]


def _pingan_terminal_enabled() -> bool:
    return os.getenv("EOD_PINGAN_TERMINAL_ENABLED", "1").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _tz() -> ZoneInfo:
    try:
        return ZoneInfo(os.getenv("EOD_TIMEZONE", "Asia/Shanghai"))
    except Exception:  # noqa: BLE001
        return ZoneInfo("Asia/Shanghai")


def _normalized_trade_day(value: object) -> str | None:
    """Normalize an exact YYYYMMDD/ISO date without accepting timestamps."""
    raw = str(value or "").strip()
    if len(raw) == 8 and raw.isdigit():
        candidate = raw
    elif len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        candidate = raw.replace("-", "")
    else:
        return None
    try:
        dt.datetime.strptime(candidate, "%Y%m%d")
    except ValueError:
        return None
    return candidate


def _bind_frozen_trade_date(result: dict, scheduled_day: str) -> dict:
    """Bind the scheduler day only when the immutable manifest and request agree."""
    if not isinstance(result, dict):
        return {"status": "blocked", "reason": "frozen_eod_result_missing"}
    manifest = result.get("manifest") if isinstance(result.get("manifest"), dict) else {}
    request = result.get("request_record") if isinstance(result.get("request_record"), dict) else {}
    params = request.get("params") if isinstance(request.get("params"), dict) else {}
    expected = _normalized_trade_day(scheduled_day)
    manifest_day = _normalized_trade_day(manifest.get("anchor_date"))
    request_day = _normalized_trade_day(params.get("trade_date"))
    prior_value = result.get("trade_date")
    prior_present = bool(str(prior_value or "").strip())
    prior_result_day = _normalized_trade_day(prior_value)
    verified = bool(
        expected and manifest_day == expected and request_day == expected
        and (not prior_present or prior_result_day == expected)
    )
    binding = {
        "status": "verified" if verified else "blocked",
        "expected_trade_date": expected,
        "manifest_anchor_date": manifest_day,
        "request_trade_date": request_day,
        "result_trade_date_before_binding": prior_result_day,
        "result_trade_date_was_present": prior_present,
        "reason": None if verified else "frozen_eod_trade_date_mismatch",
    }
    if verified:
        result["trade_date"] = expected
    result["trade_date_binding"] = binding
    return binding


def _load_roster(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        payload = payload.get("roster", payload.get("items", []))
    if not isinstance(payload, list) or not payload:
        raise RuntimeError(f"expected roster is empty or invalid: {path}")
    return [dict(row) if isinstance(row, dict) else {"ts_code": str(row)} for row in payload]


def _fetch_daily(day: str, expected_roster: list[dict], *, pingan_import=None, roster_metadata=None):
    """Compatibility entry point; source selection lives in the shared service."""
    from data_store.market_data_service import collect_eod_batch

    return collect_eod_batch(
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
    from data_store.stock_universe import is_current_stock_universe_member

    mapped = []
    skipped = {"unknown_or_adjusted_basis": 0, "missing_required_fields": 0,
               "invalid_code": 0, "outside_current_stock_universe": 0}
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
            if not is_current_stock_universe_member(digits, row.get("name") or row.get("stock_name")):
                skipped["outside_current_stock_universe"] += 1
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
    from data_store.eod_snapshot import response_within_frozen_cutoff
    enabled = os.getenv("EOD_PERSIST_NORMALIZED", "1").strip().lower() in {"1", "true", "yes", "on"}
    base = {"table": "market_daily", "written_rows": 0}
    if not response_within_frozen_cutoff(manifest):
        return {**base, "status": "blocked_response_cutoff_unverified_or_late"}
    if not enabled:
        return {**base, "status": "disabled"}
    permission_status = str(manifest.get("permission_status") or "unknown").strip().lower()
    if permission_status != "verified":
        # An unverified permission decision is not the same as a confirmed
        # denial. Keep the receipt honest so missing identity/provider rows do
        # not get reported as a source-rights rejection.
        status = (
            "blocked_by_source_rights"
            if permission_status in {"blocked", "denied", "blocked_permission"}
            else "permission_unverified"
        )
        return {**base, "status": status, "permission_status": permission_status}
    frame, counts = _market_daily_frame(rows)
    if frame.empty:
        return {**base, "status": "no_safe_rows", **counts, "input_rows": len(rows)}

    written = int(market_snapshot_repo.upsert_daily_df(frame))
    from data_store.market_data_service import publish_eod_rows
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


def _collect_full_market_daily(day: str, previous: dict | None = None) -> dict:
    """Collect the traded SH/SZ mainboard without relying on desktop clients."""
    previous = previous if isinstance(previous, dict) else {}
    expected_rows = int(previous.get("expected_rows") or 0)
    received_rows = int(previous.get("received_rows") or 0)
    if (str(previous.get("trade_date") or "").replace("-", "") == str(day).replace("-", "")
            and previous.get("status") == "complete"
            and (previous.get("market_scan_freeze") or {}).get("status") == "published"
            and expected_rows > 0 and received_rows == expected_rows):
        return {**previous, "reused": True,
                "reuse_reason": "complete_same_day_batch_already_persisted"}
    if "tushare_batch" not in configured_collection_sources():
        return {"status": "source_not_selected", "trade_date": day,
                "source": "tushare_batch", "written_rows": 0}
    from data_store.eod_market_data_adapter import fetch_mainboard_daily_batch

    try:
        batch = fetch_mainboard_daily_batch(day)
    except Exception as exc:  # keep candidate EOD collection independently runnable
        logger.exception("Full-market adapter failed for %s", day)
        return {"status": "failed", "trade_date": day,
                "error_type": type(exc).__name__, "written_rows": 0}
    rows = list(batch.get("rows") or [])
    base = {
        "trade_date": day,
        "source": batch.get("source_id") or "tushare",
        "adjustment_basis": "raw_unadjusted",
        "analysis_adjustment_basis": "qfq",
        "adapter_status": batch.get("status"),
        "expected_rows": int((batch.get("params", {}).get("market_wide_scope") or {}).get(
            "verified_non_st_codes", 0)),
        "received_rows": len(rows),
        "provider_response_sha256": (batch.get("params", {}).get("market_wide_scope") or {}).get(
            "daily_response_sha256"),
        "status_identity": (batch.get("params", {}).get("market_wide_scope") or {}).get(
            "st_identity_status"),
    }
    if not rows:
        return {**base, "status": batch.get("status") or "not_ready",
                "reasons": batch.get("errors") or [], "written_rows": 0}

    frame, counts = _market_daily_frame(rows)
    if frame.empty:
        return {**base, "status": "no_safe_rows", "written_rows": 0, **counts}

    from data_store import market_data_service, market_snapshot_repo
    import math

    date_key = str(day).replace("-", "")
    existing = market_snapshot_repo.get_daily(date_key)
    existing_by_code = {
        str(row.get("ts_code") or ""): row
        for row in existing.to_dict(orient="records")
    } if existing is not None and not existing.empty else {}
    compare_fields = ("open", "high", "low", "close", "pre_close", "change", "pct_chg", "vol", "amount")
    repair_codes = set()
    incorrect_codes = set()
    for row in frame.to_dict(orient="records"):
        code = str(row["ts_code"])
        old = existing_by_code.get(code)
        if old is None:
            repair_codes.add(code)
            continue
        mismatch = False
        for field in compare_fields:
            expected_value, existing_value = row.get(field), old.get(field)
            if expected_value is None:
                continue
            try:
                if existing_value is None or not math.isclose(
                        float(expected_value), float(existing_value), rel_tol=1e-9, abs_tol=1e-8):
                    mismatch = True
                    break
            except (TypeError, ValueError, OverflowError):
                mismatch = True
                break
        if mismatch:
            repair_codes.add(code)
            incorrect_codes.add(code)
    write_frame = frame.loc[frame["ts_code"].astype(str).isin(repair_codes)]
    market_daily_written = market_snapshot_repo.upsert_daily_df(write_frame)

    # Keep per-stock source evidence in SQLite; exact repeats are skipped by
    # publish_eod_rows, so rerunning this backfill does not append duplicate bars.
    # The market-wide TuShare feed is raw/unadjusted. Keep its immutable
    # provider evidence, but never merge it into the analysis OHLCV stream,
    # whose required adjustment basis is QFQ.
    publication = market_data_service.publish_eod_rows(rows, merge_canonical=False)
    complete = batch.get("status") == "success" and len(rows) == len(frame)
    freeze = {"status": "blocked", "reason": "market_observations_not_clean"}
    if complete and not publication.get("conflicts") and not publication.get("errors"):
        from data_store.local_market_scan import publish_market_scan
        try:
            freeze = publish_market_scan(day, batch)
        except Exception as exc:
            # A failed independent master must never abort the selected-stock job.
            reason = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else type(exc).__name__
            freeze = {"status": "unavailable", "reason": reason}
            logger.warning("Market scan freeze unavailable: %s", reason)
    base["market_scan_freeze"] = freeze
    return {
        **base,
        "status": "complete" if complete else "partial",
        "market_daily_existing_rows": len(existing_by_code),
        "missing_rows_before": len(repair_codes - incorrect_codes),
        "incorrect_rows_before": len(incorrect_codes),
        "market_daily_written_rows": market_daily_written,
        "observation_rows_written": publication.get("written_rows", 0),
        "raw_only_observation_rows_written": publication.get("raw_only_rows_written", 0),
        "canonical_merge_enabled": publication.get("canonical_merge_enabled", True),
        "duplicate_observations_skipped": publication.get("duplicates_skipped", 0),
        "observation_conflicts": len(publication.get("conflicts", [])),
        "observation_errors": len(publication.get("errors", [])),
        "field_coverage": batch.get("field_coverage"),
        "source_errors": batch.get("errors") or [],
        "universe": batch.get("params", {}).get("market_wide_scope"),
        "sample_repaired_codes": sorted(repair_codes)[:20],
    }



def _collect_stock_news(roster: list[dict], *, as_of: str | None = None) -> dict:
    """Collect a bounded, deterministic set of candidate-linked messages after close."""
    if os.getenv("EOD_NEWS_COLLECTION_ENABLED", "1").strip().lower() not in {"1", "true", "yes", "on"}:
        return {"status": "disabled", "records_written": 0}
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from data_store import market_data_service, stock_related_news_repo

    try:
        max_stocks = max(0, min(50, int(os.getenv("EOD_NEWS_MAX_STOCKS", "10"))))
    except (TypeError, ValueError):
        max_stocks = 10
    candidates = [row for row in roster if isinstance(row, dict)][:max_stocks]
    skipped = max(0, len(roster) - len(candidates))
    if not candidates:
        return {"status": "empty_roster", "records_written": 0, "skipped_by_limit": skipped}

    def collect_one(row):
        raw_code = str(row.get("ts_code") or row.get("code") or row.get("symbol") or "").strip()
        as_of_day = str(as_of or "").strip()
        compact_day = as_of_day.replace("-", "")
        if len(compact_day) == 8 and compact_day.isdigit():
            as_of_day = f"{compact_day[:4]}-{compact_day[4:6]}-{compact_day[6:8]}"
        return raw_code, market_data_service.acquire_dataset(
            "stock_related_news",
            {"code": raw_code, "name": row.get("name") or row.get("stock_name"),
             "per_source_limit": 8, "include_sector": True, "as_of": as_of_day},
        )

    completed = []
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="eod-news") as pool:
        futures = [pool.submit(collect_one, row) for row in candidates]
        for future in as_completed(futures):
            try:
                completed.append(future.result())
            except Exception as exc:
                completed.append(("", {"status": "error", "records": [],
                                       "error": f"{type(exc).__name__}: {exc}"}))

    written, per_stock = 0, []
    for code, batch in completed:
        stock_code = "".join(char for char in code.split(".", 1)[0] if char.isdigit())
        records = batch.get("records") or []
        persistence_error = None
        if stock_code and records:
            try:
                written += stock_related_news_repo.merge_for_code(
                    stock_code, records,
                    str(batch.get("captured_at") or dt.datetime.now(_tz()).isoformat(timespec="seconds")),
                )
            except Exception as exc:
                persistence_error = f"{type(exc).__name__}: {exc}"
        per_stock.append({
            "code": stock_code or code, "status": batch.get("status"),
            "record_count": len(records), "providers": batch.get("providers"),
            "error": batch.get("error"), "persistence_error": persistence_error,
        })
    failed = any(row["status"] not in {"ready", "partial", "empty"} or row["persistence_error"] for row in per_stock)
    states = {row["status"] for row in per_stock}
    if failed or "partial" in states:
        status = "partial"
    elif states and states <= {"empty"}:
        status = "empty"
    elif "empty" in states:
        status = "partial"
    else:
        status = "ready"
    return {"status": status, "stocks_requested": len(candidates),
            "skipped_by_limit": skipped, "records_written": written, "per_stock": per_stock}


def _collect_eod_turnover_rate(day: str, roster: list[dict]) -> dict:
    """Fetch today's real turnover rate for explicit EOD targets via its adapter."""
    try:
        target = dt.datetime.strptime(str(day).replace("-", ""), "%Y%m%d").date()
    except ValueError:
        return {"status": "invalid_trade_date", "trade_date": str(day)}
    reason = _completed_session_error(target, dt.datetime.now(_tz()))
    if reason:
        return {"status": "not_due", "trade_date": target.isoformat(), "reason": reason}

    from data_store.eod_control_state import read_priority_roster
    from data_store.turnover_history_adapter import (
        CONTRACT_VERSION as TURNOVER_CONTRACT_VERSION,
        fetch_baostock_turnover_history_batch,
    )
    from data_store.turnover_history_repo import (
        read_turnover_series, turnover_observation_error, upsert_turnover_rows,
    )
    from data_store.stock_universe import normalize_stock_code

    try:
        priority_rows = read_priority_roster()
    except Exception as exc:
        return {"status": "failed", "trade_date": target.isoformat(),
                "error_type": type(exc).__name__}
    codes = []
    seen = set()
    for item in [*priority_rows, *(roster or [])]:
        row = item if isinstance(item, dict) else {"ts_code": item}
        code = normalize_stock_code(row.get("ts_code") or row.get("code") or row.get("symbol"))
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    if not codes:
        return {"status": "empty_roster", "trade_date": target.isoformat(), "stocks_requested": 0}

    day_iso = target.isoformat()
    observed = already_present = 0
    suspended = []
    missing = []
    blocked = []
    missing_codes = []
    observations = {}
    for code in codes:
        try:
            local_rows = read_turnover_series(code, day_iso, day_iso, source="baostock")
        except Exception as exc:
            missing.append({"code": code, "status": "local_read_error", "reason": type(exc).__name__})
            continue
        valid_local = next((row for row in (local_rows or []) if not turnover_observation_error(
            row, code, day_iso, TURNOVER_CONTRACT_VERSION)), None)
        if valid_local is not None:
            observations[code] = dict(valid_local)
            observed += 1
            already_present += 1
        else:
            missing_codes.append(code)

    fetched = {"status": "not_requested", "per_stock": {}, "rows": []}
    write_result = {"status": "not_requested", "written": 0, "conflicts": []}
    if missing_codes:
        try:
            fetched = fetch_baostock_turnover_history_batch(
                missing_codes, day_iso, day_iso, purpose="current_review",
            )
            expected_codes = set(missing_codes)
            candidates = fetched.get("rows") if isinstance(fetched.get("rows"), list) else []
            valid_rows = []
            for row in candidates:
                if not isinstance(row, dict):
                    continue
                code = normalize_stock_code(row.get("code"))
                if code in expected_codes and not turnover_observation_error(
                        row, code, day_iso, TURNOVER_CONTRACT_VERSION):
                    valid_rows.append(row)
            if valid_rows:
                write_result = upsert_turnover_rows(valid_rows)
        except Exception as exc:
            fetched = {"status": "error", "per_stock": {}, "rows": [],
                       "reason": type(exc).__name__}

    per_stock = fetched.get("per_stock") if isinstance(fetched.get("per_stock"), dict) else {}
    fetched_rows = fetched.get("rows") if isinstance(fetched.get("rows"), list) else []
    provider_outcomes: dict[str, dict] = {}
    conflicts_by_code = {row["code"]: row for row in (write_result or {}).get("conflicts", [])
                         if isinstance(row, dict) and row.get("code")}
    for code in missing_codes:
        conflict = conflicts_by_code.get(code)
        conflict_reason = (conflict or {}).get("reason")
        try:
            saved = read_turnover_series(code, day_iso, day_iso, source="baostock")
        except Exception:
            saved = []
        valid_saved = next((row for row in (saved or []) if not turnover_observation_error(
            row, code, day_iso, TURNOVER_CONTRACT_VERSION)), None)
        if valid_saved is not None and not conflict:
            observations[code] = dict(valid_saved)
            observed += 1
            provider_outcomes[code] = {
                "status": "persisted_and_read_back", "source": "baostock",
                "trade_date": day_iso,
            }
            continue
        result = per_stock.get(code) if isinstance(per_stock.get(code), dict) else {}
        result_rows = result.get("rows") if isinstance(result.get("rows"), list) else []
        provider_outcomes[code] = {
            "status": "stored_conflict" if conflict else str(result.get("status") or fetched.get("status") or "missing"),
            "reason": conflict_reason or "turnover_observation_conflict" if conflict else (
                result.get("reason") or result.get("reason_code") or fetched.get("reason")),
            "source": result.get("source") or fetched.get("source") or "baostock",
            "received_at": result.get("received_at") or fetched.get("received_at"),
            "returned_rows_for_code": len(result_rows),
            "skipped_suspended": result.get("skipped_suspended"),
            "skipped_invalid": result.get("skipped_invalid"),
        }
        if conflict:
            missing.append({"code": code, "status": "stored_conflict",
                            "reason": provider_outcomes[code]["reason"]})
        elif (result.get("status") == "empty" and result.get("code") == code
                and result.get("source") == "baostock" and result.get("unit") == "pct"
                and result.get("contract_version") == TURNOVER_CONTRACT_VERSION
                and result.get("received_at")
                and str(result.get("skipped_suspended") or "0").isdigit()
                and int(result.get("skipped_suspended") or 0) > 0):
            suspended.append(code)
            observations[code] = {"received_at": result["received_at"], "suspended": True}
        elif result.get("status") == "rights_blocked":
            blocked.append(code)
        else:
            missing.append({
                "code": code,
                "status": provider_outcomes[code]["status"],
                "reason": provider_outcomes[code]["reason"],
            })

    resolved = observed + len(suspended)
    status = "complete" if resolved == len(codes) else (
        "partial" if resolved else "blocked_permission" if len(blocked) == len(codes) else "unavailable"
    )
    return {
        "status": status,
        "trade_date": day_iso,
        "stocks_requested": len(codes),
        "observed": observed,
        "already_present": already_present,
        "verified_suspended": len(suspended),
        "missing": missing,
        "blocked_codes": blocked,
        "suspended_codes": suspended,
        "source": "baostock",
        "unit": "pct",
        "provider_status": fetched.get("status"),
        "provider_received_at": fetched.get("received_at"),
        "provider_returned_rows": len(fetched_rows),
        "persistence_result": write_result,
        "provider_outcomes_by_code": provider_outcomes,
        "observations_by_code": observations,
    }


def _turnover_at_cutoff(result, cutoff):
    """Assess the already-read observations against the actual snapshot cutoff."""
    from analysis.point_in_time_contract import parse_timestamp
    from data_store.turnover_history_adapter import CONTRACT_VERSION
    from data_store.turnover_history_repo import turnover_observation_error
    upper = parse_timestamp(cutoff)
    observations = result.get("observations_by_code") or {}
    usable, suspended, rejected = [], [], {}
    for code, row in observations.items():
        if upper is None:
            rejected[code] = "turnover_cutoff_unverified"
        elif row.get("suspended") is True:
            received = parse_timestamp(row.get("received_at"))
            if received is not None and received <= upper:
                suspended.append(code)
            else:
                rejected[code] = "turnover_received_at_unverified_or_late"
        else:
            error = turnover_observation_error(row, code, result["trade_date"], CONTRACT_VERSION, cutoff=cutoff)
            if error:
                rejected[code] = error
            else:
                usable.append(code)
    count = result.get("stocks_requested", 0)
    status = ("complete" if count and len(usable) + len(suspended) == count else
              "partial" if usable or suspended else "unavailable")
    return {**result, "collection_status": result.get("status"),
            "collection_observed": result.get("observed", 0), "status": status,
            "observation_cutoff_at": cutoff, "observed": len(usable),
            "verified_suspended": len(suspended), "suspended_codes": suspended,
            "cutoff_usable_codes": usable, "cutoff_rejected_by_code": rejected}


def _collect_unlock_schedule_eod(
    day: str, roster: list[dict], *, allow_fetch: bool = True,
) -> dict:
    """Scheduled unlock collection, fail-closed on rights and unit evidence."""
    try:
        target = dt.datetime.strptime(str(day).replace("-", ""), "%Y%m%d").date()
    except ValueError:
        return {"status": "blocked", "trade_date": str(day),
                "reason_codes": ["unlock_trade_date_invalid"], "provider_requests": 0}
    if os.getenv("EOD_UNLOCK_SCHEDULE_ENABLED", "1").strip().lower() not in {"1", "true", "yes", "on"}:
        return {"status": "disabled", "trade_date": target.isoformat(),
                "reason": "unlock_schedule_disabled", "provider_requests": 0}
    reason = _completed_session_error(target, dt.datetime.now(_tz()))
    if reason:
        return {"status": "not_due", "trade_date": target.isoformat(),
                "reason": reason, "provider_requests": 0}

    from data_store.source_rights_gate import check_source_rights
    from data_store.stock_universe import normalize_stock_code
    from data_store.unlock_schedule_repo import (
        collect_unlock_schedule_eod, registered_ratio_unit_contract,
    )

    rights = check_source_rights(
        "eastmoney", "unlock_schedule", "current_review",
        operations=("offline_research",),
    )
    unit_contract = registered_ratio_unit_contract()
    blockers = []
    if not rights.allowed:
        blockers.append({"code": rights.reason_code, "source_id": rights.source_id,
                         "dataset": rights.dataset, "purpose": rights.purpose})
    if unit_contract.get("status") != "ready":
        blockers.append({
            "code": unit_contract.get("reason") or "unlock_ratio_unit_contract_unavailable",
            "source_id": "eastmoney", "dataset": "unlock_schedule",
        })
    if blockers:
        return {
            "status": "blocked", "trade_date": target.isoformat(),
            "reason_codes": list(dict.fromkeys(item["code"] for item in blockers)),
            "blockers": blockers, "stocks_requested": 0, "provider_requests": 0,
        }
    if not allow_fetch:
        return {
            "status": "not_attempted_pipeline_preflight", "trade_date": target.isoformat(),
            "reason": "eod_collector_preflight_blocked", "stocks_requested": 0,
            "provider_requests": 0,
        }

    codes = []
    seen = set()
    for item in roster or []:
        row = item if isinstance(item, dict) else {"ts_code": item}
        code = normalize_stock_code(row.get("ts_code") or row.get("code") or row.get("symbol"))
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    if not codes:
        return {"status": "empty_roster", "trade_date": target.isoformat(),
                "stocks_requested": 0, "provider_requests": 0}

    per_stock = []
    provider_requests = 0
    for code in codes:
        result = collect_unlock_schedule_eod(
            code, as_of_date=target.isoformat(),
            ratio_unit=unit_contract["ratio_unit"],
            ratio_unit_evidence=unit_contract["ratio_unit_evidence"],
        )
        provider_requests += int(result.get("provider_requests") or 0)
        per_stock.append({
            "code": code, "status": result.get("status"),
            "reason": result.get("reason"),
            "completeness_status": result.get("completeness_status"),
            "received_at": result.get("received_at"),
            "persisted": result.get("persisted") is True,
        })
    states = {row["status"] for row in per_stock}
    status = "ready" if states == {"available"} else (
        "blocked" if states <= {"blocked_source_rights", "blocked_contract"} else "partial"
    )
    return {
        "status": status, "trade_date": target.isoformat(),
        "stocks_requested": len(codes), "provider_requests": provider_requests,
        "ratio_unit_contract": unit_contract, "per_stock": per_stock,
    }


def _collect_verified_sector_metrics(day: str) -> dict:
    """Publish sector metrics only when same-day source inputs reconcile."""
    normalized_day = day.replace("-", "")
    if not _pingan_terminal_enabled():
        return {"status": "disabled", "trade_date": normalized_day,
                "reason": "pingan_terminal_disabled"}
    try:
        from scripts import backfill_verified_sector_metrics

        built = backfill_verified_sector_metrics.build_day(day)
        flow_meta = built.get("flow_meta") if isinstance(built, dict) else None
        flow_rows = flow_meta.get("input_row_count") if isinstance(flow_meta, dict) else None
        eligible = built.get("eligible_member_count") if isinstance(built, dict) else None
        missing_qfq = built.get("missing_qfq_count") if isinstance(built, dict) else None
        outliers = built.get("crosscheck_outliers") if isinstance(built, dict) else None
        metrics = built.get("metrics") if isinstance(built, dict) else None
        manifest_hash = built.get("dataset_manifest_sha256") if isinstance(built, dict) else None
        if isinstance(outliers, list) and outliers:
            return {
                "status": "blocked_conflict", "trade_date": normalized_day,
                "reason": "pingan_flow_vs_qfq_return_conflict",
                "crosscheck_outlier_count": len(outliers),
            }
        if (isinstance(flow_rows, bool) or not isinstance(flow_rows, int) or flow_rows <= 0
                or isinstance(eligible, bool) or not isinstance(eligible, int)
                or isinstance(missing_qfq, bool) or not isinstance(missing_qfq, int)
                or eligible != flow_rows or missing_qfq != 0):
            return {
                "status": "partial_held", "trade_date": normalized_day,
                "reason": "same_day_mapping_or_qfq_coverage_incomplete",
                "flow_rows": flow_rows if isinstance(flow_rows, int) else None,
                "verified_qfq_members": eligible if isinstance(eligible, int) else None,
                "missing_qfq_members": missing_qfq if isinstance(missing_qfq, int) else None,
            }
        if (not isinstance(metrics, list) or not metrics
                or not isinstance(manifest_hash, str)
                or not re.fullmatch(r"[0-9a-f]{64}", manifest_hash)):
            return {
                "status": "blocked_data", "trade_date": normalized_day,
                "reason": "verified_sector_manifest_invalid",
            }

        persisted = backfill_verified_sector_metrics.persist(built)
        persistence_status = str((persisted or {}).get("status") or "unknown")
        if persistence_status not in {"inserted", "superseded_incomplete", "already_present_same_formula"}:
            return {
                "status": "blocked_persistence", "trade_date": normalized_day,
                "reason": "verified_sector_persistence_not_confirmed",
                "persistence": persisted,
            }
        return {
            "status": "ready", "trade_date": normalized_day,
            "flow_rows": flow_rows, "verified_qfq_members": eligible,
            "sector_count": len(metrics), "dataset_manifest_sha256": manifest_hash,
            "persistence": persisted,
        }
    except Exception as exc:
        logger.exception("Verified sector metric collection failed for %s", normalized_day)
        return {
            "status": "error", "trade_date": normalized_day,
            "error_type": type(exc).__name__,
        }


def _collect_eod_cyq(day: str, expected_roster: list[dict] | None = None) -> dict:
    """Refresh the configured CYQ adapter scope after a completed exchange session.

    This is an auxiliary snapshot, not a scored institutional-ownership fact.
    It reuses the existing provider chain and sync_log; it never substitutes an
    estimated chip distribution when upstream providers are unavailable.
    """
    enabled = os.getenv("EOD_CYQ_FORCE_ENABLE", "0").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        return {"status": "disabled", "trade_date": day, "source": "institutional_cyq_adapter"}

    target = dt.datetime.strptime(day.replace("-", ""), "%Y%m%d").date()
    now = dt.datetime.now(_tz())
    latest_completed = _latest_completed_session(now)
    if latest_completed != target.isoformat():
        return {
            "status": "not_latest_completed_session",
            "trade_date": target.isoformat(),
            "latest_completed_session": latest_completed,
            "source": "institutional_cyq_adapter",
            "records_observed": 0,
        }

    previous = (read_worker_status().get("last_result_detail") or {}).get("auxiliary_datasets") or {}
    previous_cyq = previous.get("cyq_distribution") or {}
    if previous_cyq.get("trade_date") == target.isoformat() and previous_cyq.get("checked_at"):
        try:
            checked_at = dt.datetime.fromisoformat(str(previous_cyq["checked_at"]))
            age_seconds = (now - checked_at.astimezone(_tz()) if checked_at.tzinfo else now.replace(tzinfo=None) - checked_at).total_seconds()
        except (TypeError, ValueError, OverflowError):
            age_seconds = -1
        if 0 <= age_seconds < 30 * 60 and previous_cyq.get("status") in {"ready", "partial", "unavailable"}:
            return {**previous_cyq, "reused": True, "reuse_reason": "same_session_retry_throttled"}

    from data_store.eod_control_state import read_priority_roster
    from data_store.stock_universe import current_stock_universe_rejection

    configured_codes = [value.strip() for value in os.getenv("EOD_CYQ_CODES", "600460").split(",") if value.strip()]
    rows: list[dict] = []
    if configured_codes:
        rows = [{"ts_code": value} for value in configured_codes]
    else:
        try:
            rows.extend(read_priority_roster())
        except (OSError, ValueError) as exc:
            logger.warning("Could not read priority roster for CYQ collection: %s", type(exc).__name__)
        rows.extend(expected_roster or [])

    codes: list[str] = []
    rejected: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        raw_code = row.get("ts_code") or row.get("code") or row.get("symbol")
        digits = "".join(ch for ch in str(raw_code or "").split(".", 1)[0] if ch.isdigit())
        name = row.get("name") or row.get("stock_name") or ""
        reason = current_stock_universe_rejection(digits, name)
        if reason:
            rejected.append({"code": digits or str(raw_code or ""), "reason": reason})
            continue
        if digits in seen:
            continue
        seen.add(digits)
        codes.append(digits)

    try:
        max_codes = max(1, int(os.getenv("EOD_CYQ_MAX_CODES", "10")))
    except (TypeError, ValueError):
        max_codes = 10
    selected = codes[:max_codes]
    skipped_by_limit = max(0, len(codes) - len(selected))
    if not selected:
        return {
            "status": "waiting_for_candidate_list",
            "trade_date": target.isoformat(),
            "source": "institutional_cyq_adapter",
            "requested_codes": 0,
            "rejected_codes": rejected,
            "records_observed": 0,
        }

    started_at = dt.datetime.now().isoformat(timespec="seconds")
    try:
        from scripts import sync_institutional_data

        exit_code = sync_institutional_data.run(argparse.Namespace(
            codes=",".join(selected), tables="cyq", all=False, watchlist=False,
            since=None, limit=None, jgdy_max_days=0,
        ))
    except Exception as exc:  # keep the daily market snapshot independent
        logger.exception("EOD CYQ adapter collection failed for %s", target.isoformat())
        return {
            "status": "failed",
            "trade_date": target.isoformat(),
            "source": "institutional_cyq_adapter",
            "error_type": type(exc).__name__,
            "requested_codes": len(selected),
            "rejected_codes": rejected,
            "skipped_by_limit": skipped_by_limit,
            "records_observed": 0,
        }

    from data_store import sentiment_repo, sync_log_repo

    details = []
    for code in selected:
        ts_code = f"{code}.SH" if code.startswith("6") else f"{code}.SZ"
        latest = sync_log_repo.latest("cyq", ts_code)
        current_attempt = bool(latest and str(latest.get("ran_at") or "") >= started_at)
        cache = sentiment_repo.get("cyq_em", ts_code)
        cache_data = cache[0] if cache and isinstance(cache[0], dict) else {}
        status = str(latest.get("status") or "missing_sync_log") if current_attempt else "missing_sync_log"
        error = latest.get("error") if current_attempt and latest else None
        if error:
            from analysis.institutional.cyq_provider import CyqProvider
            error = CyqProvider._safe_sync_error(error)
        data_as_of = str(cache_data.get("as_of") or "")
        data_as_of_key = data_as_of.replace("-", "")[:8]
        expected_key = target.strftime("%Y%m%d")
        details.append({
            "ts_code": ts_code,
            "status": status,
            "rows": latest.get("rows") if current_attempt and latest else 0,
            "error": error,
            "sync_log_at": latest.get("ran_at") if current_attempt and latest else None,
            "data_as_of": cache_data.get("as_of"),
            "freshness_status": "matches_trade_date" if data_as_of_key == expected_key else "source_date_mismatch",
            "data_source": cache_data.get("data_source"),
            "cache_retrieved_at": cache_data.get("retrieved_at"),
        })

    sync_ok_count = sum(1 for row in details if row["status"] == "ok")
    valid_count = sum(
        1 for row in details
        if row["status"] == "ok" and int(row.get("rows") or 0) > 0 and row.get("data_as_of")
    )
    dated_ok_count = sum(
        1 for row in details
        if row["status"] == "ok" and int(row.get("rows") or 0) > 0
        and row["freshness_status"] == "matches_trade_date"
    )
    status = "ready" if dated_ok_count == len(details) else "partial" if valid_count else "unavailable"
    return {
        "status": status,
        "trade_date": target.isoformat(),
        "checked_at": dt.datetime.now(_tz()).isoformat(timespec="seconds"),
        "source": "institutional_cyq_adapter",
        "adapter_exit_code": int(exit_code or 0),
        "requested_codes": len(selected),
        "sync_ok_codes": sync_ok_count,
        "valid_snapshot_codes": valid_count,
        "date_matched_codes": dated_ok_count,
        "rejected_codes": rejected,
        "skipped_by_limit": skipped_by_limit,
        "instruments": details,
        "records_observed": sum(int(row.get("rows") or 0) for row in details if row["status"] == "ok"),
    }


def _completed_session_error(target: dt.date, now: dt.datetime) -> str | None:
    from data_store.official_calendar import calendar_rows

    session, _ = calendar_rows(target.isoformat(), target.isoformat())
    if not session or not session[0][1]:
        return "trade_date_not_verified_open"
    if target > now.date() or (target == now.date() and now.time() < dt.time(15, 5)):
        return "trade_date_not_completed"
    return None


def _latest_completed_session(now: dt.datetime) -> str | None:
    """Return the latest official exchange session whose close is complete."""
    from data_store.official_calendar import calendar_rows

    if now.tzinfo is None or now.utcoffset() is None:
        return None
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    today = local.date()
    sessions, _ = calendar_rows((today - dt.timedelta(days=45)).isoformat(), today.isoformat())
    if not sessions:
        return None
    include_today = local.time() >= dt.time(15, 5)
    today_key = today.strftime("%Y%m%d")
    completed = [day for day, is_open in sessions
                 if is_open and (day < today_key or include_today)]
    if not completed:
        return None
    return dt.datetime.strptime(completed[-1], "%Y%m%d").date().isoformat()


def run_forward_ledger_maturity(*, db_path: str | None = None,
                                now: dt.datetime | str | None = None) -> dict:
    """Mature forward-ledger outcomes only after a verified exchange close.

    This is separate from daily forecast/KG label maturity and never collects
    data. The ledger reader consumes only verified local observations received
    by the explicit cutoff.
    """
    instant = now or dt.datetime.now(_tz())
    if isinstance(instant, str):
        try:
            instant = dt.datetime.fromisoformat(instant.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return {"ok": False, "reason": "invalid_maturity_cutoff", "checked": 0, "matured": 0}
    if not isinstance(instant, dt.datetime) or instant.tzinfo is None or instant.utcoffset() is None:
        return {"ok": False, "reason": "invalid_maturity_cutoff", "checked": 0, "matured": 0}
    local = instant.astimezone(_tz())
    if local.time().replace(tzinfo=None) < dt.time(15, 5):
        return {"ok": False, "reason": "after_close_cutoff_not_reached", "checked": 0, "matured": 0}
    from data_store.official_calendar import calendar_rows
    today_rows, _ = calendar_rows(local.date().isoformat(), local.date().isoformat())
    if today_rows and not today_rows[0][1]:
        return {"ok": False, "reason": "today_exchange_closed", "checked": 0, "matured": 0,
                "latest_completed_session": _latest_completed_session(local)}
    try:
        latest = _latest_completed_session(local)
    except (OSError, ValueError):
        latest = None
    if not latest:
        return {"ok": False, "reason": "official_completed_session_unavailable", "checked": 0, "matured": 0}
    # A weekend/holiday request must not advance labels based on wall clock alone.
    if latest != local.date().isoformat():
        return {"ok": False, "reason": "today_not_verified_completed_session", "checked": 0, "matured": 0,
                "latest_completed_session": latest}
    try:
        gate = _completed_session_error(dt.date.fromisoformat(latest), local)
    except (OSError, ValueError):
        gate = "official_trade_calendar_unavailable"
    if gate:
        return {"ok": False, "reason": gate, "checked": 0, "matured": 0,
                "latest_completed_session": latest}
    try:
        from analysis.forward_ledger import DEFAULT_DB_PATH, backfill_matured_outcomes
        target_db = db_path or os.environ.get("LUMO_DB_PATH") or DEFAULT_DB_PATH
        result = backfill_matured_outcomes(
            target_db, now_iso=instant.astimezone(dt.timezone.utc).isoformat(),
        )
    except Exception as exc:
        logger.exception("Forward ledger outcome maturity failed")
        result = {"ok": False, "reason": "forward_ledger_maturity_failed",
                  "error_type": type(exc).__name__, "checked": 0, "matured": 0}
    return {**result, "gate": "official_session_after_1505", "maturity_as_of": latest,
            "label_domain": "forward_prediction_outcomes", "kg_label_maturity_separate": True}


def _should_freeze_same_session_fetch_completion(day: str, now: dt.datetime) -> bool:
    """Allow a new same-day after-close run to freeze at its real response time.

    Historical/cross-day diagnostics and weekend reruns must retain their caller
    cutoff and cannot replace a formal same-session snapshot.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        return False
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    text = str(day or "").strip()
    try:
        if len(text) == 8 and text.isdigit():
            target = dt.datetime.strptime(text, "%Y%m%d").date().isoformat()
        elif len(text) == 10:
            target = dt.date.fromisoformat(text).isoformat()
        else:
            return False
    except ValueError:
        return False
    return bool(
        target == local.date().isoformat()
        and local.time() >= dt.time(15, 5)
        and _latest_completed_session(now) == target
    )


def _should_freeze_scheduled_fetch_completion(day: str, now: dt.datetime) -> bool:
    """Backward-compatible name for the same-session freeze eligibility check."""
    return _should_freeze_same_session_fetch_completion(day, now)

def _collect_pingan_flow(day: str) -> dict:
    """Import local PingAn flow records via the shared source adapter."""
    if not _pingan_terminal_enabled():
        return {"status": "disabled", "trade_date": day, "reason": "pingan_terminal_disabled"}
    try:
        from data_store import market_data_service, market_flow_service
        from data_store.pingan_terminal_adapter import PingAnTerminalDataAdapter
        target = dt.date.fromisoformat(day)
        reason = _completed_session_error(target, dt.datetime.now(_tz()))
        if reason:
            return {"status": "unavailable", "error": reason}
        batch = market_data_service.acquire_dataset(
            "capital_flow", {"trade_date": day},
            source_order=["pingan_terminal"], strategy="first_usable",
        )
        records = batch.pop("records", [])
        pingan_records = [
            row["raw_record"] for row in records
            if isinstance(row, dict) and row.get("source_id") == "pingan_terminal"
            and isinstance(row.get("raw_record"), dict)
        ]
        persisted = market_flow_service.persist_pingan_flow_records(pingan_records)
        providers = batch.get("providers") or []
        pingan = next((item for item in providers if item.get("source_id") == "pingan_terminal"), None)
        source_cleanup = {"status": "retained", "reason": "pingan_provider_not_exclusively_imported"}
        if (batch.get("status") == "ready" and pingan
                and pingan.get("status") == "ready"
                and len(pingan_records) == len(records)
                and len(pingan_records) == int(pingan.get("record_count") or 0)):
            provider_batch = {"status": pingan["status"], "metadata": pingan.get("metadata") or {}}
            source_cleanup = PingAnTerminalDataAdapter.finalize_imported_exports(
                provider_batch, persisted, expected_rows=len(pingan_records),
            )
        return {**batch, "trade_date": target.isoformat(), "persistence": persisted,
                "source_cleanup": source_cleanup}
    except Exception as exc:
        logger.exception("PingAn capital-flow adapter failed for %s", day)
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}


def _configured_eod_auxiliary_flow_codes() -> list[str]:
    configured = os.getenv("EOD_AUXILIARY_FLOW_CODES")
    if configured is not None:
        values = configured.split(",")
    else:
        path = Path(__file__).resolve().parents[1] / "config" / "data_source_adapters.json"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            payload = {}
        values = ((payload.get("collection") or {}).get("eod_auxiliary_flow_codes") or [])
        if not values:
            # An empty config means "use the explicitly selected EOD roster".
            # A non-empty environment/config list remains an intentional override.
            try:
                from data_store.eod_control_state import read_expected_roster

                roster = read_expected_roster()
            except (OSError, ValueError, TypeError):
                roster = []
            values = []
            for item in roster:
                row = item if isinstance(item, dict) else {"ts_code": item}
                if str(row.get("status") or "active").strip().lower() not in {"", "active", "enabled"}:
                    continue
                values.append(row.get("ts_code") or row.get("code") or row.get("symbol"))
    from data_store.security_identity_adapter import _normalize_ts_code
    from data_store.stock_universe import current_stock_universe_rejection

    normalized = []
    for value in values:
        code = _normalize_ts_code(value)
        if code and not current_stock_universe_rejection(code):
            normalized.append(code)
    return list(dict.fromkeys(normalized))


def _collect_eastmoney_auxiliary_flow(day: str) -> dict:
    """Archive a configured short-window proxy without promoting it to the formal flow table."""
    target = dt.date.fromisoformat(day)
    reason = _completed_session_error(target, dt.datetime.now(_tz()))
    if reason:
        return {"status": "not_due", "trade_date": target.isoformat(), "reason": reason}
    codes = _configured_eod_auxiliary_flow_codes()
    if not codes:
        return {"status": "disabled", "trade_date": target.isoformat(), "reason": "no_auxiliary_flow_codes_configured"}

    from data_store.data_acquisition_adapter import acquire_dataset
    from data_store.external_moneyflow_repo import append_efinance_observations

    code_results = []
    for code in codes:
        try:
            batch = acquire_dataset(
                "capital_flow", {"code": code, "trade_date": target.isoformat()},
                source_order=["eastmoney_efinance"], strategy="first_usable",
            )
            candidates = [
                row for row in batch.get("records", [])
                if isinstance(row, dict) and row.get("source_id") == "eastmoney_efinance"
                and row.get("ts_code") == code
            ]
            records = []
            for row in candidates:
                row_day = str(row.get("trade_date") or "").strip()[:10]
                if len(row_day) == 8 and row_day.isdigit():
                    row_day = f"{row_day[:4]}-{row_day[4:6]}-{row_day[6:8]}"
                if len(row_day) == 10 and row_day <= target.isoformat():
                    records.append({**row, "trade_date": row_day})
            target_day_found = any(row.get("trade_date") == target.isoformat() for row in records)
            if not records:
                provider = next((item for item in batch.get("providers", [])
                                 if item.get("source_id") == "eastmoney_efinance"), {})
                provider_status = batch.get("status", "unavailable")
                if provider_status == "ready":
                    provider_status = "empty"
                code_results.append({
                    "code": code, "status": provider_status,
                    "record_count": 0, "expected_trade_date": target.isoformat(),
                    "target_trade_date_found": False, "provider_status": provider.get("status"),
                    "error": provider.get("error"),
                })
                continue

            persistence = append_efinance_observations(records)
            accepted = int(persistence.get("inserted", 0)) + int(persistence.get("identical_existing", 0))
            expected = int(persistence.get("candidate_rows", 0))
            persisted = accepted == expected and not persistence.get("conflicts")
            status = (
                "ready" if batch.get("status") == "ready" and persisted and target_day_found
                else "partial"
            )
            code_results.append({
                "code": code, "status": status, "record_count": len(records),
                "expected_trade_date": target.isoformat(),
                "target_trade_date_found": target_day_found,
                "latest_trade_date": max(row["trade_date"] for row in records),
                "persistence": persistence,
            })
        except Exception as exc:  # auxiliary source failures must not fail the EOD market batch
            logger.exception("Eastmoney auxiliary flow archive failed for %s (%s)", day, code)
            code_results.append({"code": code, "status": "error", "error": f"{type(exc).__name__}: {exc}"})

    statuses = [item.get("status") for item in code_results]
    overall = "ready" if statuses and all(status == "ready" for status in statuses) else (
        "partial" if any(status in {"ready", "partial"} for status in statuses)
        else (statuses[0] if statuses else "unavailable")
    )
    return {
        "status": overall, "trade_date": target.isoformat(),
        "source": "eastmoney_efinance", "codes": code_results,
        "persistence_target": "external_moneyflow_observation",
        "formal_usable_for_prediction": False,
    }


def _pending_qfq_refresh(result):
    coverage = result.get("qfq_coverage") or {}
    if coverage.get("available_for_next_freeze_codes"):
        return True
    stocks = ((result.get("auxiliary_datasets") or {}).get("review_qfq_fallback") or {}).get("stocks") or {}
    return any(a.get("status") in {"rate_limited", "rate_limited_cooldown", "request_error",
                                  "anchor_not_verified_as_traded_non_st"}
               for code in coverage.get("blocked_codes") or []
               for a in (stocks.get(code) or {}).get("attempts") or [])


def _has_retryable_eod_auxiliary_gap(result: dict) -> bool:
    """Retry once when daily adapter data may appear later than the close run."""
    auxiliary = result.get("auxiliary_datasets") or {}
    retryable = {"empty", "unavailable", "error", "partial", "failed", "not_due"}
    other_auxiliary_gap = any(
        (auxiliary.get(name) or {}).get("status") in retryable
        for name in ("auxiliary_capital_flow", "turnover_rate")
    )
    qfq = result.get("qfq_coverage") if isinstance(result.get("qfq_coverage"), dict) else {}
    try:
        qfq_missing = int(qfq.get("retryable_missing_count") or 0)
    except (TypeError, ValueError, OverflowError):
        qfq_missing = 0
    qfq_available_for_next_freeze = (
        qfq.get("status") == "available_for_next_freeze"
        and bool(qfq.get("available_for_next_freeze_codes"))
    )
    return (_pending_qfq_refresh(result) or other_auxiliary_gap or qfq_missing > 0
            or qfq.get("status") == "retryable_gap" or qfq_available_for_next_freeze)


def _eod_retry_assessment(result: dict) -> dict:
    """Explain the real scheduler retry decision without promoting readiness."""
    retry_reasons = []
    if result.get("status") in {"partial", "not_ready", "blocked_data", "failed"}:
        retry_reasons.append("snapshot_or_collection_incomplete")
    auxiliary = result.get("auxiliary_datasets") if isinstance(result.get("auxiliary_datasets"), dict) else {}
    index_status = (auxiliary.get("review_indices") or {}).get("status")
    if index_status in {"partial", "unavailable", "error"}:
        retry_reasons.append("index_dataset_gap")
    maturity_status = (result.get("label_maturity") or {}).get("status")
    if result.get("status") == "ready" and maturity_status in {"held", "partial", "failed"}:
        retry_reasons.append("label_maturity_incomplete")
    qfq = result.get("qfq_coverage") if isinstance(result.get("qfq_coverage"), dict) else {}
    try:
        qfq_missing_count = int(qfq.get("retryable_missing_count") or 0)
    except (TypeError, ValueError, OverflowError):
        qfq_missing_count = 0
    qfq_available_for_next_freeze = (
        qfq.get("status") == "available_for_next_freeze"
        and bool(qfq.get("available_for_next_freeze_codes"))
    )
    qfq_retryable = (
        qfq.get("status") == "retryable_gap" or qfq_missing_count > 0
        or qfq_available_for_next_freeze
    )
    if qfq_retryable or _pending_qfq_refresh(result):
        retry_reasons.append("qfq_verified_roster_gap")
    auxiliary_gap = _has_retryable_eod_auxiliary_gap(result)
    if auxiliary_gap and not qfq_retryable:
        retry_reasons.append("auxiliary_dataset_gap")
    forward = result.get("forward_ledger") if isinstance(result.get("forward_ledger"), dict) else {}
    if forward.get("retryable") is True and forward.get("reason") == "forward_cohort_sqlite_busy":
        retry_reasons.append("forward_ledger_sqlite_busy")
    return {
        "retryable": bool(retry_reasons),
        "reason_codes": retry_reasons,
        "qfq_status": qfq.get("status", "not_assessed"),
        "qfq_retryable_missing_count": qfq_missing_count,
    }


def _retry_time(result, now, remaining):
    """Reserve the last existing attempt for late bars, without raising the daily cap."""
    due = now + dt.timedelta(seconds=max(60, int(os.getenv("EOD_RETRY_DELAY_SECONDS", "900"))))
    stocks = ((result.get("auxiliary_datasets") or {}).get("review_qfq_fallback") or {}).get("stocks") or {}
    if (remaining == 1 and result.get("status") == "ready"
            and not (result.get("forward_ledger") or {}).get("retryable")
            and any(item.get("status") == "qfq_source_unavailable" and any(
                a.get("source") == "baostock" and a.get("status") == "anchor_not_verified_as_traded_non_st"
                for a in item.get("attempts") or []) for item in stocks.values())):
        evening = now.astimezone(_tz()).replace(hour=20, minute=30, second=0, microsecond=0)
        due = max(due, evening.astimezone(dt.timezone.utc))
    return due.isoformat()


def _worker_retry_plan(
    status: dict, trade_date: str, now_utc: dt.datetime, max_attempts: int,
) -> dict:
    """Pure worker decision for the current session's bounded retry budget.

    A consumed retry budget is terminal for this trade date, but a later
    session starts with a fresh budget. Keeping this separate makes the
    exhaustion boundary testable without starting the long-lived worker.
    """
    last_attempt = str(status.get("last_attempt_trade_date") or "")
    attempt_day = str(status.get("attempt_day") or "")
    count = int(status.get("attempt_count") or 0) if attempt_day == trade_date else 0
    if last_attempt != trade_date or attempt_day != trade_date:
        return {"should_attempt": True, "attempt_count": 0, "exhausted": False,
                "retry_due": True}
    # RAW status can be ready while auxiliary data still requires a retry.
    # The persisted composite assessment is authoritative after completion.
    state = status.get("state")
    detail = status.get("last_result_detail") or {}
    assessment = detail.get("retry_assessment") if isinstance(detail, dict) else None
    if state != "running" and state != "waiting_for_candidate_list":
        if isinstance(assessment, dict) and assessment.get("retryable") is False:
            return {"should_attempt": False, "attempt_count": count, "exhausted": False,
                    "retry_due": False}
        if (not isinstance(assessment, dict) and state != "retry_wait"
                and status.get("last_result") and not status.get("next_run_at")):
            return {"should_attempt": False, "attempt_count": count, "exhausted": False,
                    "retry_due": False}
    if count >= max(1, int(max_attempts)):
        return {"should_attempt": False, "attempt_count": count, "exhausted": True,
                "retry_due": False}
    if count <= 0 and status.get("state") != "waiting_for_candidate_list":
        return {"should_attempt": True, "attempt_count": 0, "exhausted": False,
                "retry_due": True}
    retry_at_text = str(status.get("next_run_at") or "")
    try:
        retry_at = dt.datetime.fromisoformat(retry_at_text.replace("Z", "+00:00"))
        retry_due = (
            retry_at.tzinfo is not None
            and now_utc.tzinfo is not None
            and now_utc.astimezone(dt.timezone.utc) >= retry_at.astimezone(dt.timezone.utc)
        )
    except (TypeError, ValueError, OverflowError):
        retry_due = False
    return {"should_attempt": bool(retry_due), "attempt_count": count,
            "exhausted": False, "retry_due": bool(retry_due)}


def _read_local_qfq_window(code: str, target: str, cutoff_at: dt.datetime) -> dict | None:
    """Read the exact local QFQ window at a supplied observation cutoff."""
    import pandas as pd
    from data_store.daily_market_data_service import _local

    target_iso = str(target or "").replace("-", "")[:8]
    target_date = dt.datetime.strptime(target_iso, "%Y%m%d").date()
    start = (target_date - dt.timedelta(days=730)).isoformat()
    selected = _local(
        code, start, target_date.isoformat(), "current_review", "qfq", as_of=target_date.isoformat(),
        observation_cutoff_at=cutoff_at,
    )
    if selected is None:
        return None
    frame, expected, contract, _status = selected
    latest = contract.get("_latest_bar_observation") or {}
    contract_params = contract.get("parameters") if isinstance(contract.get("parameters"), dict) else {}
    dates = pd.to_datetime(frame.get("timestamps"), errors="coerce")
    latest_day = dates.max().date().isoformat() if not dates.empty and dates.notna().any() else None
    expected_days = {str(value).replace("-", "")[:8] for value in (expected or []) if value}
    present_days = set(dates.dropna().dt.strftime("%Y%m%d")) if not dates.empty else set()
    missing_days = sorted(expected_days - present_days)
    return {
        "code": code,
        "latest_trade_date": latest_day,
        "window_start": min(expected_days) if expected_days else None,
        "window_end": max(expected_days) if expected_days else None,
        "expected_session_count": len(expected_days),
        "observed_session_count": len(expected_days & present_days),
        "missing_session_count": len(missing_days),
        "missing_session_examples": missing_days[:10],
        "complete_session_window": bool(expected_days)
            and target_iso in expected_days and not missing_days,
        "received_at": latest.get("received_at"),
        "adjustment_contract_id": latest.get("adjustment_contract_id"),
        "observation_batch_refs": contract.get("_observation_batches") or [],
        "source": contract.get("source"),
        "basis_reference": contract.get("basis_reference"),
        "basis_reference_status": contract.get("basis_reference_status"),
        "basis_trust": contract.get("_basis_trust"),
        "adjustment_mode": contract.get("adjustment_mode"),
        "adjustment_anchor_date": contract_params.get("adjustment_anchor_date"),
    }


def _qfq_window_verified(row: dict | None, target_day: str, cutoff_utc: dt.datetime) -> bool:
    if not isinstance(row, dict) or cutoff_utc.tzinfo is None:
        return False
    target_day_compact = str(target_day).replace("-", "")[:8]
    target_iso = dt.datetime.strptime(target_day_compact, "%Y%m%d").date().isoformat()
    def received(value):
        try:
            parsed = dt.datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError):
            return None
        return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None
    latest_received = received(row.get("received_at"))
    try:
        expected_count = int(row.get("expected_session_count") or 0)
        missing_count = int(row.get("missing_session_count") or 0)
    except (TypeError, ValueError, OverflowError):
        return False
    refs = row.get("observation_batch_refs")
    if not isinstance(refs, list) or not refs or not str(row.get("adjustment_contract_id") or "").strip():
        return False
    ref_times = []
    for ref in refs:
        if not isinstance(ref, dict) or not str(ref.get("batch_id") or "").strip():
            return False
        digest = str(ref.get("payload_sha256") or "").lower()
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            return False
        ref_time = received(ref.get("received_at"))
        if ref_time is None or ref_time.astimezone(dt.timezone.utc) > cutoff_utc.astimezone(dt.timezone.utc):
            return False
        ref_times.append(ref_time)
    try:
        anchor = str(row.get("adjustment_anchor_date") or "").replace("-", "")
    except Exception:
        return False
    return bool(
        row.get("latest_trade_date") == target_iso
        and row.get("complete_session_window") is True
        and expected_count > 0 and missing_count == 0
        and latest_received is not None
        and latest_received.astimezone(dt.timezone.utc) <= cutoff_utc.astimezone(dt.timezone.utc)
        and row.get("adjustment_mode") == "qfq"
        and str(row.get("source") or "").strip()
        and row.get("basis_reference_status") == "known"
        and row.get("basis_reference") == f"front_adjusted_as_of_{target_iso}"
        and anchor == target_day_compact
        and max(ref_times).astimezone(dt.timezone.utc) <= cutoff_utc.astimezone(dt.timezone.utc)
        and row.get("basis_trust") in {"verified_qfq_contract", "verified_derived_qfq_contract"}
    )


def _late_qfq_local_receipt(status: dict, now: dt.datetime, *, local_reader=None) -> dict | None:
    """Verify a complete same-pool QFQ view and identify late members.

    This is read-only. Partial coverage is diagnostic and cannot trigger a
    refreeze; every member in the frozen roster must have a verified local
    QFQ window and traceable observation batches at the same check time.
    """
    if not isinstance(status, dict) or now.tzinfo is None or now.utcoffset() is None:
        return None
    local = now.astimezone(_tz())
    day = local.strftime("%Y%m%d")
    if local.time().replace(tzinfo=None) < dt.time(15, 5) or _latest_completed_session(now) != local.date().isoformat():
        return None
    detail = status.get("last_result_detail") if isinstance(status.get("last_result_detail"), dict) else {}
    manifest = detail.get("manifest") if isinstance(detail.get("manifest"), dict) else {}
    if (str(status.get("last_attempt_trade_date") or "").replace("-", "")[:8] != day
            or str(detail.get("trade_date") or "").replace("-", "")[:8] != day
            or str(manifest.get("anchor_date") or "").replace("-", "")[:8] != day):
        return None
    try:
        prior_cutoff = dt.datetime.fromisoformat(str(manifest.get("batch_cutoff_at") or "").replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if prior_cutoff.tzinfo is None or prior_cutoff.utcoffset() is None:
        return None
    prior_utc = prior_cutoff.astimezone(dt.timezone.utc)
    now_utc = now.astimezone(dt.timezone.utc)
    if now_utc <= prior_utc:
        return None
    coverage = manifest.get("coverage") if isinstance(manifest.get("coverage"), dict) else {}
    old_qfq = detail.get("qfq_coverage") if isinstance(detail.get("qfq_coverage"), dict) else {}
    try:
        qfq_gap = old_qfq.get("status") != "complete" or int(old_qfq.get("retryable_missing_count") or 0) > 0
    except (TypeError, ValueError, OverflowError):
        return None
    if not qfq_gap:
        return None
    try:
        expected_count = int(coverage.get("expected_n") or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    roster = detail.get("target_roster")
    roster_codes = []
    roster_rows = []
    if isinstance(roster, list) and roster:
        from data_store.stock_universe import normalize_stock_code, is_sh_sz_mainboard_code
        for item in roster:
            row = item if isinstance(item, dict) else {"ts_code": item}
            code = normalize_stock_code(row.get("ts_code") or row.get("code") or row.get("symbol"))
            if not code or not is_sh_sz_mainboard_code(code):
                return None
            roster_codes.append(code)
            roster_rows.append(dict(row, ts_code=code))
    else:
        request = detail.get("request_record") if isinstance(detail.get("request_record"), dict) else {}
        params = request.get("params") if isinstance(request.get("params"), dict) else {}
        checks = params.get("st_checks")
        if not isinstance(checks, list):
            checks = params.get("security_identity_checks")
        if not isinstance(checks, list) or not checks:
            return None
        from data_store.stock_universe import normalize_stock_code, is_sh_sz_mainboard_code
        for item in checks:
            if not isinstance(item, dict):
                return None
            code = normalize_stock_code(item.get("ts_code") or item.get("code") or item.get("symbol"))
            if not code or not is_sh_sz_mainboard_code(code):
                return None
            roster_codes.append(code)
            roster_rows.append({"ts_code": code, "status": "active"})
    if not expected_count or len(roster_codes) != expected_count or len(set(roster_codes)) != expected_count:
        return None
    if local_reader is None:
        local_reader = _read_local_qfq_window
    verified_members = []
    late_codes = []
    missing_codes = []
    for code in sorted(roster_codes):
        try:
            current = local_reader(code, day, now_utc)
            from data_store.stock_universe import normalize_stock_code
            if (not isinstance(current, dict)
                    or normalize_stock_code(current.get("code")) != code
                    or not _qfq_window_verified(current, day, now_utc)):
                missing_codes.append(code)
                continue
            refs = current.get("observation_batch_refs") or []
            late_refs = []
            for ref in refs:
                if not isinstance(ref, dict):
                    raise ValueError("qfq_batch_reference_invalid")
                parsed = dt.datetime.fromisoformat(str(ref.get("received_at") or "").replace("Z", "+00:00"))
                if (parsed.tzinfo is None or parsed.utcoffset() is None
                        or parsed.astimezone(dt.timezone.utc) > now_utc):
                    raise ValueError("qfq_batch_reference_time_invalid")
                if parsed.astimezone(dt.timezone.utc) > prior_utc:
                    late_refs.append({
                        "batch_id": str(ref.get("batch_id")),
                        "payload_sha256": str(ref.get("payload_sha256")).lower(),
                        "received_at": parsed.astimezone(dt.timezone.utc).isoformat(),
                    })
            member = {
                "code": code,
                "source": str(current.get("source") or "").strip(),
                "adjustment_contract_id": str(current.get("adjustment_contract_id") or "").strip(),
                "adjustment_anchor_date": str(current.get("adjustment_anchor_date") or "").replace("-", "")[:8],
                "received_at": str(current.get("received_at") or ""),
                "observation_batch_refs": [dict(ref) for ref in refs],
                "late_batches": late_refs,
            }
            if not member["source"] or not member["adjustment_contract_id"]:
                missing_codes.append(code)
                continue
            verified_members.append(member)
            if late_refs:
                late_codes.append(code)
        except (OSError, ValueError, TypeError, PermissionError):
            missing_codes.append(code)
            continue
    if not verified_members or not late_codes:
        return None
    verified_codes = [item["code"] for item in verified_members]
    return {
        "status": "ready" if verified_codes == sorted(roster_codes) else "partial",
        "checked_at": now_utc.isoformat(),
        "source": "verified_local_qfq_observations",
        "signature": verified_members,
        "verified_codes": verified_codes,
        "verified_late_codes": sorted(late_codes),
        "missing_codes": sorted(set(missing_codes)),
        "target_roster_n": len(roster_codes),
    }


def _late_qfq_refreeze_candidate(status: dict, receipts: dict, now: dt.datetime) -> dict | None:
    """Plan one *new* same-session freeze after a late QFQ import.

    This is not a retry of the immutable manifest: the late import may only
    qualify for a separately collected snapshot with a new cutoff.  Historical
    sessions and receipts without a verifiable arrival time/signature are never
    promoted automatically.
    """
    if not isinstance(status, dict) or not isinstance(receipts, dict):
        return None
    if now.tzinfo is None or now.utcoffset() is None:
        return None
    local = now.astimezone(_tz())
    day = local.strftime("%Y%m%d")
    if local.time().replace(tzinfo=None) < dt.time(15, 5):
        return None
    if _latest_completed_session(now) != local.date().isoformat():
        return None
    max_attempts = max(1, int(os.getenv("EOD_MAX_ATTEMPTS_PER_DAY", "2")))
    if (str(status.get("attempt_day") or "").replace("-", "")[:8] != day
            or int(status.get("attempt_count") or 0) < max_attempts
            or not _worker_retry_plan(status, day, now.astimezone(dt.timezone.utc), max_attempts).get("exhausted")):
        return None
    if status.get("late_qfq_refreeze_in_progress"):
        return None
    if str(status.get("late_qfq_refreeze_attempt_day") or "").replace("-", "")[:8] == day:
        return None
    attempts = status.get("late_qfq_refreeze_attempts")
    if isinstance(attempts, list) and any(
            isinstance(item, dict)
            and str(item.get("trade_date") or "").replace("-", "")[:8] == day
            for item in attempts):
        return None
    detail = status.get("last_result_detail")
    detail = detail if isinstance(detail, dict) else {}
    manifest = detail.get("manifest")
    manifest = manifest if isinstance(manifest, dict) else {}
    if (str(status.get("last_attempt_trade_date") or "").replace("-", "")[:8] != day
            or str(detail.get("trade_date") or "").replace("-", "")[:8] != day
            or str(manifest.get("anchor_date") or "").replace("-", "")[:8] != day):
        return None
    receipt = receipts.get(day)
    if not isinstance(receipt, dict) or receipt.get("status") != "ready":
        return None
    signature = receipt.get("signature")
    if not isinstance(signature, list) or not signature:
        return None
    try:
        cutoff = dt.datetime.fromisoformat(str(manifest.get("batch_cutoff_at") or "").replace("Z", "+00:00"))
        checked_at = dt.datetime.fromisoformat(str(receipt.get("checked_at") or "").replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if (cutoff.tzinfo is None or cutoff.utcoffset() is None
            or checked_at.tzinfo is None or checked_at.utcoffset() is None
            or checked_at.astimezone(dt.timezone.utc) <= cutoff.astimezone(dt.timezone.utc)
            or checked_at.astimezone(dt.timezone.utc) > now.astimezone(dt.timezone.utc)
            or checked_at.astimezone(_tz()).strftime("%Y%m%d") != day):
        return None
    coverage = manifest.get("coverage") if isinstance(manifest.get("coverage"), dict) else {}
    qfq = detail.get("qfq_coverage") if isinstance(detail.get("qfq_coverage"), dict) else {}
    try:
        missing_qfq = int(qfq.get("retryable_missing_count") or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    qfq_gap = qfq.get("status") != "complete" or missing_qfq > 0
    if not qfq_gap:
        return None
    roster = detail.get("target_roster")
    if not isinstance(roster, list) or not roster:
        return None
    from data_store.stock_universe import (
        is_sh_sz_mainboard_code,
        normalize_sh_sz_mainboard_ts_code,
        normalize_stock_code,
    )
    roster_codes = []
    for item in roster:
        row = item if isinstance(item, dict) else {"ts_code": item}
        ts_code = normalize_sh_sz_mainboard_ts_code(
            row.get("ts_code") or row.get("code") or row.get("symbol")
        )
        code = normalize_stock_code(ts_code)
        if not ts_code or not code or not is_sh_sz_mainboard_code(code):
            return None
        roster_codes.append(code)
    try:
        expected_count = int(coverage.get("expected_n") or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if (not expected_count or len(roster_codes) != expected_count
            or len(set(roster_codes)) != expected_count):
        return None
    expected_codes = sorted(roster_codes)
    verified_late_codes = receipt.get("verified_late_codes")
    if (receipt.get("target_roster_n") != expected_count
            or sorted(receipt.get("verified_codes") or []) != expected_codes
            or not isinstance(verified_late_codes, list)
            or not verified_late_codes
            or not set(verified_late_codes).issubset(set(expected_codes))):
        return None
    members_by_code = {}
    for member in signature:
        if not isinstance(member, dict):
            return None
        code = normalize_stock_code(member.get("code"))
        if not code or code in members_by_code or code not in set(expected_codes):
            return None
        if (not str(member.get("source") or "").strip()
                or not str(member.get("adjustment_contract_id") or "").strip()
                or str(member.get("adjustment_anchor_date") or "").replace("-", "")[:8] != day):
            return None
        refs = member.get("observation_batch_refs")
        if not isinstance(refs, list) or not refs:
            return None
        batch_facts = set()
        for ref in refs:
            if not isinstance(ref, dict) or not str(ref.get("batch_id") or "").strip():
                return None
            digest = str(ref.get("payload_sha256") or "").lower()
            if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
                return None
            try:
                received = dt.datetime.fromisoformat(str(ref.get("received_at") or "").replace("Z", "+00:00"))
            except (TypeError, ValueError, OverflowError):
                return None
            if (received.tzinfo is None or received.utcoffset() is None
                    or received.astimezone(dt.timezone.utc) > checked_at.astimezone(dt.timezone.utc)):
                return None
            batch_facts.add((str(ref["batch_id"]), digest, received.astimezone(dt.timezone.utc)))
        late_refs = member.get("late_batches")
        if not isinstance(late_refs, list):
            return None
        for ref in late_refs:
            if not isinstance(ref, dict):
                return None
            digest = str(ref.get("payload_sha256") or "").lower()
            if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
                return None
            try:
                received = dt.datetime.fromisoformat(str(ref.get("received_at") or "").replace("Z", "+00:00"))
            except (TypeError, ValueError, OverflowError):
                return None
            if (received.tzinfo is None or received.utcoffset() is None
                    or received.astimezone(dt.timezone.utc) <= cutoff.astimezone(dt.timezone.utc)
                    or received.astimezone(dt.timezone.utc) > checked_at.astimezone(dt.timezone.utc)):
                return None
            if (str(ref.get("batch_id") or ""), digest,
                    received.astimezone(dt.timezone.utc)) not in batch_facts:
                return None
        members_by_code[code] = member
    if set(members_by_code) != set(expected_codes):
        return None
    actual_late_codes = sorted(
        code for code, member in members_by_code.items() if member.get("late_batches")
    )
    if actual_late_codes != sorted(set(verified_late_codes)):
        return None
    signature_hash = hashlib.sha256(json.dumps(
        signature, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    refreeze_key = f"{day}:{signature_hash}"
    processed = status.get("late_qfq_refreeze_keys") or []
    if not isinstance(processed, list):
        return None
    if refreeze_key in {str(item) for item in processed}:
        return None
    return {
        "trade_date": day,
        "refreeze_key": refreeze_key,
        "qfq_signature_sha256": signature_hash,
        "prior_snapshot_id": str(manifest.get("snapshot_id") or ""),
        "prior_cutoff_at": str(manifest.get("batch_cutoff_at") or ""),
        "qfq_checked_at": checked_at.isoformat(),
        "qfq_receipt_source": str(receipt.get("source") or "unspecified"),
        "same_pool_codes": expected_codes,
        "verified_codes": expected_codes,
        "verified_late_codes": actual_late_codes,
        "trigger": "late_qfq_import_requires_new_immutable_freeze",
    }


def _run_late_qfq_refreeze(day: str, status: dict, plan: dict) -> dict:
    """Create one new immutable EOD batch for the prior same-session roster.

    Only the existing rights-gated daily adapter is used to obtain a fresh
    response and dated identity evidence. QFQ is read locally at the new
    freeze cutoff. Auxiliary collectors and KG publication are intentionally
    not repeated by this narrow recovery pass.
    """
    target_day = str(day or "").replace("-", "")[:8]

    def blocked(reason, **extra):
        return {"status": "blocked_data", "trade_date": target_day,
                "late_qfq_refreeze": {"status": "blocked", "reason": reason, **extra},
                "forward_ledger": {"ok": False, "status": "blocked", "reason": reason,
                                   "inserted": 0}}

    if not isinstance(status, dict) or not isinstance(plan, dict):
        return blocked("late_qfq_refreeze_context_missing")
    detail = status.get("last_result_detail")
    detail = detail if isinstance(detail, dict) else {}
    prior_manifest = detail.get("manifest") if isinstance(detail.get("manifest"), dict) else {}
    if (target_day != str(plan.get("trade_date") or "").replace("-", "")[:8]
            or target_day != str(prior_manifest.get("anchor_date") or "").replace("-", "")[:8]
            or str(prior_manifest.get("snapshot_id") or "") != str(plan.get("prior_snapshot_id") or "")
            or str(prior_manifest.get("batch_cutoff_at") or "") != str(plan.get("prior_cutoff_at") or "")):
        return blocked("late_qfq_refreeze_prior_batch_changed")

    roster = detail.get("target_roster")
    if not isinstance(roster, list) or not roster:
        return blocked("late_qfq_refreeze_roster_missing")
    from data_store.stock_universe import (
        is_sh_sz_mainboard_code,
        normalize_sh_sz_mainboard_ts_code,
        normalize_stock_code,
    )
    roster_codes = []
    for item in roster:
        row = item if isinstance(item, dict) else {"ts_code": item}
        ts_code = normalize_sh_sz_mainboard_ts_code(
            row.get("ts_code") or row.get("code") or row.get("symbol")
        )
        code = normalize_stock_code(ts_code)
        if not ts_code or not code or not is_sh_sz_mainboard_code(code):
            return blocked("late_qfq_refreeze_roster_invalid")
        roster_codes.append(code)
    if (len(roster_codes) != len(set(roster_codes))
            or sorted(roster_codes) != sorted(plan.get("same_pool_codes") or [])):
        return blocked("late_qfq_refreeze_pool_changed",
                       expected_codes=plan.get("same_pool_codes"), actual_codes=sorted(roster_codes))
    try:
        frozen_roster = _freeze_roster_codes(roster)
    except ValueError as exc:
        return blocked(str(exc))
    if len(frozen_roster) != len(roster_codes):
        return blocked("late_qfq_refreeze_roster_normalization_mismatch")

    now = dt.datetime.now(_tz())
    if (_latest_completed_session(now) != f"{target_day[:4]}-{target_day[4:6]}-{target_day[6:8]}"
            or now.strftime("%Y%m%d") != target_day or now.time().replace(tzinfo=None) < dt.time(15, 5)):
        return blocked("late_qfq_refreeze_not_current_completed_session")
    permission_blockers = collector_preflight()
    if permission_blockers:
        return blocked("late_qfq_refreeze_source_rights_or_adapter_blocked",
                       blockers=permission_blockers)

    now_utc = now.astimezone(dt.timezone.utc)
    output_root = Path(os.getenv("EOD_OUTPUT_ROOT", "/data/user/research/eod_snapshots"))
    request_ledger_path = Path(os.getenv("EOD_REQUEST_LEDGER_PATH", "/data/user/research/eod_request_log.jsonl"))
    prior_roster_source = detail.get("roster_source")
    try:
        result = collect_eod_snapshot(
            anchor_date=target_day,
            batch_cutoff_at=now_utc,
            expected_roster=frozen_roster,
            fetch_daily=lambda requested_day: _fetch_daily(
                requested_day, frozen_roster,
                roster_metadata={"status": "ready", "source": "same_session_frozen_roster",
                                 "member_count": len(frozen_roster),
                                 "prior_source": prior_roster_source},
            ),
            output_root=output_root,
            source_id="multi_source",
            source_contract_id="unverified",
            source_revision=os.getenv("EOD_SOURCE_REVISION", "unrecorded"),
            adjustment_version="per_row_source_contract",
            code_version=os.getenv("EOD_CODE_VERSION", "dev"),
            permission_status="unknown",
            required_fields_status="unavailable",
            request_ledger_path=request_ledger_path,
            request_started_at=now_utc,
            freeze_at_fetch_completion=True,
            persist_daily=lambda rows, manifest: _persist_market_daily(
                rows, manifest, day=target_day, output_root=output_root,
            ),
        )
    except Exception as exc:  # noqa: BLE001 - keep recovery failure explicit
        logger.exception("Late QFQ refreeze failed for %s", target_day)
        return blocked("late_qfq_refreeze_collection_failed", error_type=type(exc).__name__)

    trade_date_binding = _bind_frozen_trade_date(result, target_day)
    result["target_roster"] = frozen_roster
    result["roster_source"] = {
        "status": "ready", "source": "same_session_frozen_roster",
        "member_count": len(frozen_roster), "prior_source": prior_roster_source,
    }
    result["cache_write"] = result.get("persistence") or {"status": "not_recorded", "written_rows": 0}
    result["cache_write_receipt_path"] = result["cache_write"].get("receipt_path")
    result["knowledge_graph"] = {"status": "not_attempted", "reason": "late_qfq_refreeze_does_not_publish_kg"}
    result["label_maturity"] = {"status": "not_attempted", "reason": "late_qfq_refreeze_is_input_recovery_only"}
    result["forward_ledger_maturity"] = {
        "ok": False, "reason": "late_qfq_refreeze_input_recovery_only",
        "checked": 0, "matured": 0, "kg_label_maturity_separate": True,
    }
    from data_store.eod_snapshot import response_within_frozen_cutoff
    response_on_time = response_within_frozen_cutoff(
        result.get("manifest") or {}, result.get("request_record") or {},
    )
    if response_on_time and trade_date_binding.get("status") == "verified":
        result["qfq_observation_checked_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            result["qfq_coverage"] = _verified_qfq_roster_coverage(result, target_day)
        except Exception as exc:
            logger.exception("Late QFQ refreeze coverage check failed for %s", target_day)
            result["qfq_coverage"] = {
                "status": "not_assessed", "reason": "qfq_coverage_read_failed",
                "error_type": type(exc).__name__, "retryable_missing_count": 0,
            }
        try:
            result["forward_ledger"] = record_forward_ledger_from_eod_result(result)
        except Exception as exc:
            logger.exception("Late QFQ refreeze forward ledger failed for %s", target_day)
            result["forward_ledger"] = {
                "ok": False, "status": "blocked", "reason": "forward_ledger_integration_error",
                "error_type": type(exc).__name__, "inserted": 0,
            }
    elif not response_on_time:
        result["qfq_coverage"] = {
            "status": "not_assessed", "reason": "refreeze_response_receipt_missing_or_late",
            "retryable_missing_count": 0,
        }
        result["forward_ledger"] = {
            "ok": False, "status": "blocked", "reason": "eod_response_receipt_missing_or_after_cutoff",
            "inserted": 0,
        }
    else:
        result["qfq_coverage"] = {
            "status": "blocked_contract", "reason": "frozen_eod_trade_date_mismatch",
            "retryable_missing_count": 0,
        }
        result["forward_ledger"] = {
            "ok": False, "status": "blocked", "reason": "frozen_eod_trade_date_mismatch",
            "inserted": 0,
        }
    result["retry_assessment"] = _eod_retry_assessment(result)
    result["stage_summary"] = _eod_stage_summary(result)
    ledger = result.get("forward_ledger") if isinstance(result.get("forward_ledger"), dict) else {}
    result["late_qfq_refreeze"] = {
        **plan,
        "status": "complete" if ledger.get("ok") is True else "blocked",
        "new_snapshot_id": (result.get("manifest") or {}).get("snapshot_id"),
        "new_cutoff_at": (result.get("manifest") or {}).get("batch_cutoff_at"),
    }
    return result


def _worker_result_detail(result: dict) -> dict:
    """Persist the exact frozen inputs and stage receipts needed for replay."""
    return {
        "eod_status": result.get("status"),
        "trade_date": result.get("trade_date"),
        "trade_date_binding": result.get("trade_date_binding"),
        "manifest": result.get("manifest"),
        "request_record": _persisted_request_record(result),
        "target_roster": result.get("target_roster"),
        "forward_ledger": result.get("forward_ledger"),
        "source_details": result.get("source_details"),
        "cache_write": result.get("cache_write"),
        "knowledge_graph": result.get("knowledge_graph"),
        "label_maturity": result.get("label_maturity"),
        "forward_ledger_maturity": result.get("forward_ledger_maturity"),
        "calendar_coverage": result.get("calendar_coverage"),
        "reasons": result.get("reasons"),
        "roster_source": result.get("roster_source"),
        "market_wide_daily": result.get("market_wide_daily"),
        "auxiliary_datasets": result.get("auxiliary_datasets"),
        "stage_summary": result.get("stage_summary"),
        "qfq_coverage": result.get("qfq_coverage"),
        "retry_assessment": result.get("retry_assessment"),
        "formal_validation_settlement": result.get("formal_validation_settlement"),
    }


def _late_qfq_refreeze_check_due(status: dict, now: dt.datetime) -> bool:
    """Throttle the full local QFQ roster scan after normal retries exhaust."""
    if now.tzinfo is None or now.utcoffset() is None:
        return False
    checked_text = str(status.get("late_qfq_refreeze_checked_at") or "")
    if not checked_text:
        return True
    try:
        checked = dt.datetime.fromisoformat(checked_text.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return True
    if checked.tzinfo is None or checked.utcoffset() is None:
        return True
    elapsed = (now.astimezone(dt.timezone.utc) - checked.astimezone(dt.timezone.utc)).total_seconds()
    return elapsed >= max(30, int(os.getenv("EOD_LATE_QFQ_POLL_SECONDS", "60")))


def _handle_exhausted_worker_attempt(trade_date: str, max_attempts: int,
                                     now: dt.datetime | None = None) -> dict:
    """Under the worker lock, re-read state and optionally run one late-QFQ batch."""
    day = str(trade_date or "").replace("-", "")[:8]
    instant = now or dt.datetime.now(_tz())
    if instant.tzinfo is None or instant.utcoffset() is None or len(day) != 8 or not day.isdigit():
        return {"status": "blocked", "reason": "late_qfq_worker_context_invalid"}
    with eod_run_lock(status_path().with_suffix(".run.lock")) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "eod_worker_lock_busy"}
        latest = read_worker_status()
        latest_plan = _worker_retry_plan(
            latest, day, instant.astimezone(dt.timezone.utc), max_attempts,
        )
        if not latest_plan.get("exhausted"):
            return {"status": "not_exhausted"}
        if latest.get("state") not in {
                "attempts_exhausted", "late_qfq_refreeze_running",
                "late_qfq_refreeze_interrupted", "late_qfq_refreeze_blocked",
                "late_qfq_refreeze_completed"}:
            write_worker_status(
                state="attempts_exhausted", next_run_at=None,
                blockers=["daily_attempt_limit_reached"],
                last_attempt_trade_date=day, attempt_day=day,
                attempt_count=latest_plan["attempt_count"],
            )
            latest = read_worker_status()

        attempted_day = str(latest.get("late_qfq_refreeze_attempt_day") or "").replace("-", "")[:8]
        if attempted_day == day:
            if (latest.get("late_qfq_refreeze_in_progress") is True
                    or latest.get("state") == "late_qfq_refreeze_running"):
                interrupted = {
                    "status": "interrupted", "reason": "worker_restarted_during_late_qfq_refreeze",
                    "trade_date": day, "refreeze_key": latest.get("late_qfq_refreeze_attempt_key"),
                }
                write_worker_status(
                    state="late_qfq_refreeze_interrupted", late_qfq_refreeze_state="interrupted",
                    late_qfq_refreeze_in_progress=False, late_qfq_refreeze_last_result=interrupted,
                    last_error="late_qfq_refreeze_interrupted_no_same_day_replay",
                )
                return interrupted
            if should_retry_forward_ledger_only(latest, day):
                detail = latest.get("last_result_detail") or {}
                manifest = detail.get("manifest") or {}
                previous = latest.get("late_qfq_refreeze_last_result") or {}
                if (not manifest.get("snapshot_id")
                        or manifest.get("snapshot_id") != previous.get("new_snapshot_id")):
                    return {"status": "blocked", "reason": "late_qfq_ledger_retry_snapshot_mismatch"}
                count = int(latest.get("late_qfq_ledger_retry_count") or 0)
                if count >= max_attempts:
                    return {"status": "blocked", "reason": "late_qfq_ledger_retry_exhausted"}
                if not _late_qfq_refreeze_check_due(latest, instant):
                    return {"status": "not_due"}
                stamp = instant.astimezone(dt.timezone.utc).isoformat()
                write_worker_status(late_qfq_ledger_retry_count=count + 1,
                                    late_qfq_refreeze_checked_at=stamp)
                try:
                    retried = retry_forward_ledger_from_worker_status(latest)
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Late QFQ ledger retry failed for %s", day)
                    return {"status": "blocked", "reason": "late_qfq_ledger_retry_failed",
                            "error_type": type(exc).__name__}
                ledger = retried.get("forward_ledger") or {}
                complete = ledger.get("ok") is True
                outcome = {**previous, "status": "completed" if complete else "blocked"}
                write_worker_status(
                    state="late_qfq_refreeze_completed" if complete else "late_qfq_refreeze_blocked",
                    last_result_detail=retried, late_qfq_refreeze_last_result=outcome,
                    late_qfq_refreeze_state=outcome["status"],
                    last_error=None if complete else ledger.get("reason"),
                    blockers=[] if complete else [str(ledger.get("reason") or "ledger_retry_failed")],
                )
                return outcome
            return {"status": "already_attempted", "trade_date": day}
        if latest.get("late_qfq_refreeze_in_progress") is True:
            write_worker_status(late_qfq_refreeze_in_progress=False,
                                late_qfq_refreeze_state="interrupted",
                                late_qfq_refreeze_last_result={
                                    "status": "interrupted", "reason": "prior_session_worker_interrupted",
                                    "trade_date": attempted_day,
                                })
            latest = read_worker_status()
        if not _enabled():
            return {"status": "blocked", "reason": "eod_collection_disabled"}
        if not _late_qfq_refreeze_check_due(latest, instant):
            return {"status": "not_due"}

        receipt = _late_qfq_local_receipt(latest, instant)
        receipts = {day: receipt} if isinstance(receipt, dict) else {}
        candidate = _late_qfq_refreeze_candidate(latest, receipts, instant)
        if candidate is None:
            missing = (receipt or {}).get("missing_codes") if isinstance(receipt, dict) else None
            check = {
                "status": "not_ready",
                "reason": ("late_qfq_roster_incomplete" if isinstance(receipt, dict)
                           and receipt.get("status") != "ready"
                           else "complete_verified_late_qfq_cohort_not_available"),
                "checked_at": instant.astimezone(dt.timezone.utc).isoformat(),
                "verified_count": len((receipt or {}).get("verified_codes") or []),
                "late_count": len((receipt or {}).get("verified_late_codes") or []),
                "target_roster_n": (receipt or {}).get("target_roster_n"),
                "missing_codes": missing or [],
            }
            write_worker_status(
                late_qfq_refreeze_checked_at=check["checked_at"],
                late_qfq_refreeze_last_check=check,
            )
            return check

        attempts = latest.get("late_qfq_refreeze_attempts")
        attempts = list(attempts) if isinstance(attempts, list) else []
        attempt = {"trade_date": day, "refreeze_key": candidate["refreeze_key"],
                   "state": "running", "started_at": instant.astimezone(dt.timezone.utc).isoformat()}
        attempts.append(attempt)
        keys = latest.get("late_qfq_refreeze_keys")
        keys = list(keys) if isinstance(keys, list) else []
        if candidate["refreeze_key"] not in keys:
            keys.append(candidate["refreeze_key"])
        write_worker_status(
            state="late_qfq_refreeze_running", next_run_at=None,
            last_attempt_trade_date=day, attempt_day=day,
            attempt_count=latest_plan["attempt_count"],
            late_qfq_refreeze_attempts=attempts,
            late_qfq_refreeze_keys=keys,
            late_qfq_refreeze_attempt_day=day,
            late_qfq_refreeze_attempt_key=candidate["refreeze_key"],
            late_qfq_refreeze_state="running", late_qfq_refreeze_in_progress=True,
            late_qfq_refreeze_started_at=attempt["started_at"],
            late_qfq_refreeze_checked_at=attempt["started_at"],
            late_qfq_refreeze_last_check={"status": "ready", **candidate},
            blockers=[],
        )
        # Re-read after the durable claim; no caller can reuse a stale snapshot
        # or initiate a second same-day refreeze after a restart.
        claimed = read_worker_status()
        if (str(claimed.get("late_qfq_refreeze_attempt_key") or "") != candidate["refreeze_key"]
                or claimed.get("late_qfq_refreeze_in_progress") is not True):
            return {"status": "blocked", "reason": "late_qfq_refreeze_claim_lost"}
        try:
            result = _run_late_qfq_refreeze(day, claimed, candidate)
        except Exception as exc:  # noqa: BLE001 - persist an actionable terminal reason
            logger.exception("Late QFQ refreeze worker failed for %s", day)
            result = {
                "status": "failed", "trade_date": day,
                "error": "late_qfq_refreeze_worker_exception",
                "late_qfq_refreeze": {**candidate, "status": "failed",
                                       "error_type": type(exc).__name__},
                "forward_ledger": {"ok": False, "reason": "late_qfq_refreeze_worker_exception",
                                   "inserted": 0},
            }
        ledger = result.get("forward_ledger") if isinstance(result.get("forward_ledger"), dict) else {}
        completed_at = dt.datetime.now(dt.timezone.utc).isoformat()
        final_state = "completed" if ledger.get("ok") is True else "blocked"
        result_detail = _worker_result_detail(result)
        if not result.get("manifest"):
            result_detail = dict(claimed.get("last_result_detail") or {})
            result_detail["forward_ledger"] = ledger
        result_detail["late_qfq_refreeze"] = {
            **(result.get("late_qfq_refreeze") if isinstance(result.get("late_qfq_refreeze"), dict) else candidate),
            "status": final_state,
            "completed_at": completed_at,
            "prior_snapshot_id": candidate.get("prior_snapshot_id"),
            "prior_cutoff_at": candidate.get("prior_cutoff_at"),
        }
        attempts[-1] = {**attempt, "state": final_state, "completed_at": completed_at,
                        "new_snapshot_id": (result.get("manifest") or {}).get("snapshot_id"),
                        "forward_ledger_reason": ledger.get("reason")}
        write_worker_status(
            state=("late_qfq_refreeze_completed" if final_state == "completed"
                   else "late_qfq_refreeze_blocked"),
            last_attempt_trade_date=day, attempt_day=day,
            attempt_count=latest_plan["attempt_count"],
            last_run_at=completed_at, last_result=result.get("status"),
            last_error=(None if final_state == "completed" else
                        str(ledger.get("reason") or result.get("error") or "late_qfq_refreeze_blocked")),
            last_result_detail=result_detail,
            late_qfq_refreeze_attempts=attempts,
            late_qfq_refreeze_state=final_state, late_qfq_refreeze_in_progress=False,
            late_qfq_ledger_retry_count=0,
            late_qfq_refreeze_last_result=result_detail["late_qfq_refreeze"],
            late_qfq_refreeze_checked_at=completed_at,
            next_run_at=None,
            blockers=[] if final_state == "completed" else [str(ledger.get("reason") or "late_qfq_refreeze_blocked")],
        )
        return result_detail["late_qfq_refreeze"]


def _verified_qfq_roster_coverage(result: dict, day: str, *, local_reader=None) -> dict:
    """Read-only QFQ coverage for this exact roster, date, and frozen cutoff.

    A source-level ``ready`` receipt is diagnostic only. Every active roster
    code must have one individually verified, same-session QFQ stream whose
    latest observation was received by the immutable EOD cutoff.
    """
    from data_store.stock_universe import normalize_stock_code

    roster = result.get("target_roster")
    if not isinstance(roster, list):
        return {"status": "blocked_contract", "reason": "frozen_target_roster_missing"}
    if not roster:
        return {
            "status": "not_ready_empty_roster", "stocks_requested": 0,
            "excluded_codes": [], "complete_codes": [], "missing_codes": [],
            "blocked_codes": [], "retryable_missing_codes": [],
            "retryable_missing_count": 0,
        }

    manifest = result.get("manifest") if isinstance(result.get("manifest"), dict) else {}
    request = result.get("request_record") if isinstance(result.get("request_record"), dict) else {}
    params = request.get("params") if isinstance(request.get("params"), dict) else {}
    target_day = str(day or "").replace("-", "")[:8]
    manifest_day = str(manifest.get("anchor_date") or "").replace("-", "")[:8]
    request_day = str(params.get("trade_date") or "").replace("-", "")[:8]
    if not manifest or not request:
        return {"status": "not_assessed", "reason": "missing_frozen_eod_manifest"}
    if target_day != manifest_day or request_day != target_day:
        return {"status": "blocked_contract", "reason": "qfq_target_day_mismatch"}
    cutoff_text = str(manifest.get("batch_cutoff_at") or "")
    try:
        cutoff = dt.datetime.fromisoformat(cutoff_text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        cutoff = None
    if cutoff is None or cutoff.tzinfo is None or cutoff.utcoffset() is None:
        return {"status": "blocked_contract", "reason": "qfq_frozen_cutoff_missing_or_invalid"}

    active_codes = []
    excluded_codes = []
    unknown_codes = []
    for item in roster:
        row = item if isinstance(item, dict) else {"ts_code": item}
        code = normalize_stock_code(row.get("ts_code") or row.get("code") or row.get("symbol"))
        if not code:
            continue
        status = str(row.get("status") or "active").strip().lower()
        if status in {"", "active", "enabled", "tradable", "normal"}:
            active_codes.append(code)
        elif status in {"suspended", "delisted", "not_listed", "st_excluded"}:
            excluded_codes.append(code)
        else:
            unknown_codes.append(code)
    active_codes = sorted(set(active_codes))
    excluded_codes = sorted(set(excluded_codes))
    unknown_codes = sorted(set(unknown_codes))
    if not roster or not (active_codes or unknown_codes):
        return {
            "status": "not_ready_empty_roster",
            "stocks_requested": 0,
            "excluded_codes": excluded_codes,
            "complete_codes": [], "missing_codes": [], "blocked_codes": [],
            "retryable_missing_codes": [], "retryable_missing_count": 0,
        }

    coverage = manifest.get("coverage") if isinstance(manifest.get("coverage"), dict) else {}
    raw_evidence_errors = coverage.get("identity_evidence_errors_by_code") or {}
    evidence_errors = {
        normalize_stock_code(code): reasons for code, reasons in raw_evidence_errors.items()
        if normalize_stock_code(code)
    }
    unknown_from_manifest = {
        normalize_stock_code(code) for code in (coverage.get("unknown_status_codes") or [])
        if normalize_stock_code(code)
    }
    auxiliary = result.get("auxiliary_datasets") if isinstance(result.get("auxiliary_datasets"), dict) else {}
    review_receipt = auxiliary.get("review_qfq_fallback") or {}
    raw_review_stocks = review_receipt.get("stocks") if isinstance(review_receipt.get("stocks"), dict) else {}
    review_stocks = {
        normalize_stock_code(code): row
        for code, row in raw_review_stocks.items()
        if normalize_stock_code(code) and isinstance(row, dict)
    }
    pingan_receipt = auxiliary.get("pingan_qfq") or {}
    pingan_rows = pingan_receipt.get("exports") if isinstance(pingan_receipt.get("exports"), list) else []
    pingan_stocks = {
        normalize_stock_code(row.get("code")): row
        for row in pingan_rows if isinstance(row, dict) and row.get("code")
    }

    if local_reader is None:
        def local_reader(code, target, cutoff_at):
            import pandas as pd
            from data_store.daily_market_data_service import _local

            start = (pd.Timestamp(target) - pd.Timedelta(days=730)).date().isoformat()
            selected = _local(
                code, start, target, "current_review", "qfq", as_of=target,
                observation_cutoff_at=cutoff_at,
            )
            if selected is None:
                return None
            frame, expected, contract, _status = selected
            latest = contract.get("_latest_bar_observation") or {}
            contract_params = contract.get("parameters") if isinstance(contract.get("parameters"), dict) else {}
            dates = pd.to_datetime(frame.get("timestamps"), errors="coerce")
            latest_day = dates.max().date().isoformat() if not dates.empty and dates.notna().any() else None
            expected_days = {str(value).replace("-", "")[:8] for value in (expected or []) if value}
            present_days = set(dates.dropna().dt.strftime("%Y%m%d")) if not dates.empty else set()
            missing_days = sorted(expected_days - present_days)
            return {
                "latest_trade_date": latest_day,
                "window_start": min(expected_days) if expected_days else None,
                "window_end": max(expected_days) if expected_days else None,
                "expected_session_count": len(expected_days),
                "observed_session_count": len(expected_days & present_days),
                "missing_session_count": len(missing_days),
                "missing_session_examples": missing_days[:10],
                "complete_session_window": bool(expected_days)
                    and target.replace("-", "") in expected_days and not missing_days,
                "received_at": latest.get("received_at"),
                "adjustment_contract_id": latest.get("adjustment_contract_id"),
                "observation_batch_refs": contract.get("_observation_batches") or [],
                "source": contract.get("source"),
                "basis_reference": contract.get("basis_reference"),
                "basis_reference_status": contract.get("basis_reference_status"),
                "basis_trust": contract.get("_basis_trust"),
                "adjustment_mode": contract.get("adjustment_mode"),
                "adjustment_anchor_date": contract_params.get("adjustment_anchor_date"),
            }

    complete_codes, missing_codes, blocked_codes, retryable_codes = [], [], [], []
    available_next_freeze_codes = []
    window_coverage_by_code = {}
    next_freeze_window_coverage_by_code = {}
    reasons = {}
    cutoff_utc = cutoff.astimezone(dt.timezone.utc)
    checked_text = str(result.get("qfq_observation_checked_at") or "")
    try:
        availability_cutoff = dt.datetime.fromisoformat(checked_text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        availability_cutoff = None
    if availability_cutoff is not None and (
            availability_cutoff.tzinfo is None or availability_cutoff.utcoffset() is None
            or availability_cutoff.astimezone(dt.timezone.utc) < cutoff_utc):
        availability_cutoff = None
    target_iso = dt.datetime.strptime(target_day, "%Y%m%d").date().isoformat()

    def _received_at(row):
        try:
            value = dt.datetime.fromisoformat(str(row.get("received_at") or "").replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        return value if value.tzinfo is not None and value.utcoffset() is not None else None

    def _valid_for_cutoff(row, upper_utc):
        if not isinstance(row, dict):
            return False
        received = _received_at(row)
        anchor = str(row.get("adjustment_anchor_date") or "").replace("-", "")
        try:
            expected_session_count = int(row.get("expected_session_count") or 0)
            missing_session_count = int(row.get("missing_session_count") or 0)
        except (TypeError, ValueError, OverflowError):
            return False
        batch_refs = row.get("observation_batch_refs")
        if not isinstance(batch_refs, list) or not batch_refs or not row.get("adjustment_contract_id"):
            return False
        batch_received = []
        for ref in batch_refs:
            if not isinstance(ref, dict) or not str(ref.get("batch_id") or "").strip():
                return False
            digest = str(ref.get("payload_sha256") or "").lower()
            if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                return False
            ref_received = _received_at(ref)
            if ref_received is None or ref_received.astimezone(dt.timezone.utc) > upper_utc:
                return False
            batch_received.append(ref_received.astimezone(dt.timezone.utc))
        return bool(
            row.get("latest_trade_date") == target_iso
            and row.get("complete_session_window") is True
            and expected_session_count > 0
            and missing_session_count == 0
            and received is not None
            and received.astimezone(dt.timezone.utc) <= upper_utc
            and row.get("adjustment_mode") == "qfq"
            and bool(str(row.get("source") or "").strip())
            and row.get("basis_reference_status") == "known"
            and row.get("basis_reference") == f"front_adjusted_as_of_{target_iso}"
            and anchor == target_day
            and max(batch_received) <= upper_utc
            and row.get("basis_trust") in {"verified_qfq_contract", "verified_derived_qfq_contract"}
        )

    def _record_window(target, code, row):
        if not isinstance(row, dict):
            return
        batch_receipts = []
        for ref in row.get("observation_batch_refs") or []:
            if not isinstance(ref, dict):
                continue
            parsed = _received_at(ref)
            if parsed is not None:
                batch_receipts.append(parsed)
        latest_batch_received = (
            max(batch_receipts, key=lambda value: value.astimezone(dt.timezone.utc)).isoformat()
            if batch_receipts else None
        )
        target[code] = {
            "start": row.get("window_start"),
            "end": row.get("window_end"),
            "expected_sessions": row.get("expected_session_count"),
            "observed_sessions": row.get("observed_session_count"),
            "missing_sessions": row.get("missing_session_count"),
            "complete": row.get("complete_session_window") is True,
            "batch_count": len(row.get("observation_batch_refs") or []),
            "latest_batch_received_at": latest_batch_received,
        }

    global_receipts = [review_receipt, pingan_receipt]
    for code in active_codes:
        if code in unknown_from_manifest or code in evidence_errors:
            blocked_codes.append(code)
            reasons[code] = "identity_evidence_not_verified"
            continue
        observed = None
        try:
            observed = local_reader(code, target_iso, cutoff)
        except PermissionError:
            blocked_codes.append(code)
            reasons[code] = "qfq_source_rights_blocked"
            continue
        except Exception as exc:
            observed = None
            read_error = type(exc).__name__
        else:
            read_error = None
        _record_window(window_coverage_by_code, code, observed)
        if _valid_for_cutoff(observed, cutoff_utc):
            complete_codes.append(code)
            continue

        later_observed = None
        later_read_error = None
        if availability_cutoff is not None and availability_cutoff.astimezone(dt.timezone.utc) > cutoff_utc:
            try:
                later_observed = local_reader(code, target_iso, availability_cutoff)
            except PermissionError:
                blocked_codes.append(code)
                missing_codes.append(code)
                reasons[code] = "qfq_source_rights_blocked"
                continue
            except Exception as exc:
                later_read_error = type(exc).__name__
        if isinstance(later_observed, dict):
            _record_window(next_freeze_window_coverage_by_code, code, later_observed)
        if (availability_cutoff is not None
                and _valid_for_cutoff(later_observed, availability_cutoff.astimezone(dt.timezone.utc))):
            missing_codes.append(code)
            available_next_freeze_codes.append(code)
            reasons[code] = "qfq_window_verified_after_initial_freeze_available_for_next_freeze"
            continue

        observed_for_contract = later_observed if isinstance(later_observed, dict) else observed
        if isinstance(observed_for_contract, dict) and (
                observed_for_contract.get("adjustment_mode") != "qfq"
                or observed_for_contract.get("basis_reference_status") != "known"
                or observed_for_contract.get("basis_trust") not in {
                    "verified_qfq_contract", "verified_derived_qfq_contract",
                }
                or observed_for_contract.get("basis_reference") != f"front_adjusted_as_of_{target_iso}"
                or str(observed_for_contract.get("adjustment_anchor_date") or "").replace("-", "") != target_day):
            blocked_codes.append(code)
            missing_codes.append(code)
            reasons[code] = "qfq_source_contract_unverified"
            continue

        window_candidate = later_observed if isinstance(later_observed, dict) else observed
        try:
            window_missing_count = int((window_candidate or {}).get("missing_session_count") or 0)
        except (TypeError, ValueError, OverflowError):
            window_missing_count = 0
        window_incomplete = isinstance(window_candidate, dict) and (
            window_candidate.get("complete_session_window") is not True or window_missing_count > 0
        )

        source_statuses = []
        row = review_stocks.get(code) if isinstance(review_stocks, dict) else None
        if isinstance(row, dict):
            source_statuses.append(str(row.get("status") or "unknown"))
        pingan_row = pingan_stocks.get(code)
        if isinstance(pingan_row, dict):
            source_statuses.append(str(pingan_row.get("status") or "unknown"))
        source_statuses.extend(
            str(receipt.get("status") or "unknown") for receipt in global_receipts
            if isinstance(receipt, dict) and receipt.get("status")
        )
        blocker_statuses = {
            "blocked_source_rights", "blocked_permission", "blocked_contract",
            "missing_same_day_eod_evidence", "no_eligible_codes",
            "not_current_completed_session", "invalid_same_day_non_st_identity",
            "missing_same_day_non_st_identity", "missing_local_qfq_or_calendar",
            "missing_local_qfq_or_calendar_after_status", "source_contract_unverified",
        }
        blocking = next((status for status in source_statuses
                         if status in blocker_statuses or "contract_unverified" in status
                         or "identity" in status or "rights_blocked" in status), None)
        missing_codes.append(code)
        if blocking or read_error or later_read_error:
            blocked_codes.append(code)
            reasons[code] = blocking or f"qfq_local_read_error:{read_error or later_read_error}"
        else:
            retryable_codes.append(code)
            reasons[code] = (
                "qfq_history_window_incomplete" if window_incomplete
                else "missing_verified_same_day_qfq_before_frozen_cutoff"
            )

    total = len(active_codes) + len(unknown_codes)
    if not total:
        status = "not_ready_empty_roster"
    elif retryable_codes:
        status = "retryable_gap"
    elif blocked_codes or unknown_codes:
        status = "blocked"
    elif len(complete_codes) == total:
        status = "complete"
    elif available_next_freeze_codes and len(complete_codes) + len(available_next_freeze_codes) == total:
        status = "available_for_next_freeze"
    else:
        status = "incomplete"
    return {
        "status": status,
        "trade_date": dt.datetime.strptime(target_day, "%Y%m%d").date().isoformat(),
        "frozen_cutoff_at": cutoff.isoformat(),
        "stocks_requested": total,
        "active_codes_checked": len(active_codes),
        "excluded_codes": excluded_codes,
        "complete_codes": sorted(complete_codes),
        "missing_codes": sorted(missing_codes),
        "frozen_cutoff_missing_codes": sorted(set(missing_codes)),
        "available_for_next_freeze_codes": sorted(available_next_freeze_codes),
        "window_coverage_by_code": window_coverage_by_code,
        "next_freeze_window_coverage_by_code": next_freeze_window_coverage_by_code,
        "blocked_codes": sorted(set(blocked_codes) | set(unknown_codes)),
        "retryable_missing_codes": sorted(retryable_codes),
        "retryable_missing_count": len(retryable_codes),
        "reasons_by_code": reasons,
        "source_receipts": {
            "review_qfq_fallback": review_receipt.get("status"),
            "pingan_qfq": pingan_receipt.get("status"),
        },
    }


def _freeze_roster_codes(roster: list[dict]) -> list[dict]:
    from data_store.stock_universe import (
        is_sh_sz_mainboard_code,
        normalize_sh_sz_mainboard_ts_code,
        normalize_stock_code,
    )

    frozen = []
    seen = set()
    for item in roster or []:
        row = item if isinstance(item, dict) else {"ts_code": item}
        raw_code = row.get("ts_code") or row.get("code") or row.get("symbol")
        ts_code = normalize_sh_sz_mainboard_ts_code(raw_code)
        digits = normalize_stock_code(raw_code)
        if not ts_code:
            if digits and is_sh_sz_mainboard_code(digits):
                raise ValueError("expected_roster_exchange_suffix_mismatch_or_invalid")
            continue
        code = normalize_stock_code(ts_code)
        if not code or code in seen:
            continue
        seen.add(code)
        # resolve_expected_roster has already applied scope filtering. An
        # omitted status therefore means a requested member; only an explicit
        # unknown status remains unresolved for the frozen cutoff.
        frozen.append({"ts_code": ts_code, "status": str(row.get("status") or "active").strip().lower()})
    return frozen


def _collect_recent_pingan_exports(day: str, previous: dict) -> dict:
    """Discover files staged late for completed sessions in the rolling window."""
    if not _pingan_terminal_enabled():
        return {"status": "disabled", "reason": "pingan_terminal_disabled", "sessions": {}}
    from data_store.official_calendar import calendar_rows
    from data_store.pingan_terminal_adapter import PingAnTerminalDataAdapter

    target = dt.date.fromisoformat(day)
    first = max(target - dt.timedelta(days=15), dt.datetime.now(_tz()).date() - dt.timedelta(days=15))
    if first >= target:
        return {"status": "empty", "sessions": {}}
    sessions, _ = calendar_rows(first.isoformat(), (target - dt.timedelta(days=1)).isoformat())
    receipts = {}
    for session, opened in sessions:
        if not opened:
            continue
        try:
            candidates, _roots = PingAnTerminalDataAdapter._candidate_batches(session.replace("-", ""))
            files = []
            for candidate in candidates:
                for path in candidate["paths"]:
                    stat = path.stat()
                    files.append([candidate["source"], str(path), stat.st_size, stat.st_mtime_ns])
        except OSError as exc:
            receipts[session] = {"status": "error", "error": type(exc).__name__}
            continue
        if not files:
            continue
        signature = sorted(files)
        prior = (previous.get("sessions") or {}).get(session) or {}
        if (prior.get("signature") == signature and prior.get("status") == "ready"
                and (prior.get("persistence") or {}).get("status") == "ready"):
            receipts[session] = prior
            continue
        receipts[session] = {**_collect_pingan_flow(session), "signature": signature}
    status = "empty" if not receipts else (
        "ready" if all(r.get("status") == "ready" and (r.get("persistence") or {}).get("status") == "ready"
                       for r in receipts.values()) else "partial"
    )
    return {"status": status, "sessions": receipts}


def _mature_research_five_day(day: str, previous: dict) -> dict:
    now = dt.datetime.now(_tz())
    receipt = {"checked_at": now.isoformat()}
    try:
        target = dt.date.fromisoformat(day)
        receipt["trade_date"] = target.isoformat()
        reason = _completed_session_error(target, now)
        if reason:
            return {**receipt, "status": "not_due", "reason": reason}
        if (previous.get("status") in {"completed", "error"}
                and previous.get("trade_date") == target.isoformat()
                and previous.get("checked_at")):
            last_check = dt.datetime.fromisoformat(previous["checked_at"])
            if dt.timedelta(0) <= now - last_check < dt.timedelta(minutes=15):
                return previous
        # The legacy research decision-snapshot ledger and its outcome backfill
        # runner are no longer part of the active scoring design. Do not import
        # a nonexistent module or imply that those historical samples matured.
        # The independent C6 forecast-label pipeline still runs below.
        return {
            **receipt,
            "status": "retired",
            "reason_codes": ["legacy_multi_day_decision_snapshot_contract_removed"],
            "replacement": "daily_forecast_maturity",
        }
    except Exception as exc:
        logger.exception("Five-day research label maturity failed for %s", day)
        return {**receipt, "status": "error", "reason": getattr(exc, "reason_code", type(exc).__name__)}


def _queue_pingan_terminal_export(day: str) -> dict:
    """Queue a host-side PingAn QFQ handoff for the current EOD run.

    The EOD worker runs in Linux/Docker while the licensed PingAn terminal runs
    on Windows. It therefore writes an atomic request into the shared runtime
    directory. The Windows bridge stages only verified per-stock PingAn QFQ text
    exports into the adapter inbox; native .盘后 files are not accepted as QFQ.
    """
    enabled = str(os.getenv("PINGAN_AUTO_EXPORT_ENABLED", "1")).strip().lower()
    if not _pingan_terminal_enabled() or enabled not in {"1", "true", "yes", "on"}:
        return {"status": "disabled", "trade_date": day, "reason": "host_bridge_disabled"}
    root = Path(os.getenv("PINGAN_AUTO_EXPORT_REQUEST_ROOT") or
                (Path(os.getenv("KRONOS_USER_DIR", "runtime")) /
                 "research" / "pingan_terminal_requests"))
    try:
        root.mkdir(parents=True, exist_ok=True)
        from data_store.eod_control_state import read_priority_roster

        roster, roster_meta = resolve_expected_roster(str(day))
        priority_rows = read_priority_roster()
        def code_digits(row):
            return str(row.get("ts_code") or row.get("code") or row.get("symbol") or "").split(".")[0]
        priority_codes = list(dict.fromkeys(code_digits(row) for row in priority_rows if code_digits(row)))
        candidate_codes = list(dict.fromkeys(code_digits(row) for row in roster if code_digits(row)))
        # Run the active review roster first. A missing terminal window for
        # another priority holding must not delay the stock under review.
        stock_codes = list(dict.fromkeys(candidate_codes + priority_codes))
        if not stock_codes:
            return {"status": "waiting_for_candidate_list", "trade_date": day}
        from data_store.source_rights_gate import require_source_rights

        anchor = dt.datetime.strptime(str(day).replace("-", ""), "%Y%m%d").date()
        reason = _completed_session_error(anchor, dt.datetime.now(_tz()))
        if reason:
            return {"status": "not_due", "trade_date": day, "reason": reason}
        require_source_rights("pingan_terminal", "ohlcv", "current_review", frequency="1d")
        request = {
            "schema_version": "pingan-qfq-export-request-v1",
            "trade_date": str(day).replace("-", ""),
            "requested_at": dt.datetime.now(_tz()).isoformat(),
            "purpose": "eod_adapter_collection",
            "artifact_type": "per_stock_daily_text",
            "adjustment_mode": "qfq",
            "stock_scope": "sh_sz_mainboard_non_st",
            "stock_codes": stock_codes,
            "priority_stock_codes": priority_codes,
            "stock_code_source": ("priority_holdings+" + str(roster_meta.get("source", "expected_roster"))),
            "consumer": "scripts.import_pingan_qfq_export.import_exports",
        }
        target = root / f"{request['trade_date']}.json"
        result_path = root / "results" / f"{request['trade_date']}.json"
        status = "queued"
        if target.is_file():
            status = "already_queued"
        else:
            try:
                receipt = json.loads(result_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                receipt = {}
            if isinstance(receipt, dict) and receipt.get("status") == "staged":
                exported = {item.get("code") for item in (receipt.get("exports") or [])
                            if isinstance(item, dict)}
                if set(stock_codes) <= exported:
                    status = "already_staged"
            if status == "queued":
                temporary = root / f".{request['trade_date']}.{os.getpid()}.tmp"
                temporary.write_text(json.dumps(request, ensure_ascii=False, sort_keys=True) + "\n",
                                     encoding="utf-8")
                os.replace(temporary, target)
        return {
            "status": status,
            "trade_date": day,
            "request_path": str(target),
            "result_path": str(result_path),
            "bridge": "scripts/pingan_terminal_auto_export.ps1 -Watch",
        }
    except PermissionError as exc:
        return {"status": "blocked_source_rights", "trade_date": day,
                "error": getattr(exc, "reason_code", type(exc).__name__)}
    except (OSError, ValueError) as exc:
        logger.warning("PingAn host export request failed for %s: %s", day, exc)
        return {"status": "error", "trade_date": day, "error": type(exc).__name__}


def _pingan_qfq_inbox_root() -> Path:
    return Path(os.getenv("PINGAN_TERMINAL_INBOX_ROOT") or
                (Path(os.getenv("KRONOS_USER_DIR", "runtime")) / "research" / "pingan_terminal_inbox"))


_PINGAN_QFQ_EXPORT_SCAN_LIMIT = 10000
_PINGAN_QFQ_DIRECTORY_ENTRY_LIMIT = 20000
_PINGAN_QFQ_ERROR_RETRY_SECONDS = 900


def _pingan_qfq_directory_signature(inbox: Path) -> list:
    """Fingerprint known inbox directories without recursively listing the root."""
    values = []
    for path in (inbox.parent.parent, inbox.parent, inbox):
        try:
            stat = os.stat(path, follow_symlinks=False)
            values.append([path.name, stat.st_mode, int(stat.st_mtime_ns), int(stat.st_size)])
        except FileNotFoundError:
            values.append([path.name, None])
        except OSError as exc:
            values.append([path.name, "error", type(exc).__name__])
    return values


def _receipt_age_seconds(previous: dict, now: dt.datetime) -> float | None:
    try:
        checked_at = dt.datetime.fromisoformat(str(previous.get("checked_at") or ""))
        if checked_at.tzinfo is None or now.tzinfo is None:
            return None
        return (now.astimezone(dt.timezone.utc) - checked_at.astimezone(dt.timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return None


def _can_reuse_pingan_qfq_receipt(
    previous: dict | None,
    signature: list,
    *,
    now: dt.datetime,
    partial_retry_seconds: int = 300,
    directory_signature: list | None = None,
) -> bool:
    """Reuse unchanged receipts and bound retries for unchanged bad/empty inputs."""
    if not isinstance(previous, dict) or previous.get("signature") != signature:
        return False
    status = previous.get("status")
    if status == "ready":
        return True
    age = _receipt_age_seconds(previous, now)
    if status == "partial":
        return age is not None and 0 <= age < max(60, int(partial_retry_seconds))
    if status in {"missing_export", "rejected", "scan_limit_exceeded"}:
        return (directory_signature is not None
                and previous.get("directory_signature") == directory_signature)
    if status in {"error", "blocked_source_rights"}:
        return (age is not None and 0 <= age < _PINGAN_QFQ_ERROR_RETRY_SECONDS
                and (directory_signature is None
                     or previous.get("directory_signature") == directory_signature))
    return False


def _collect_pingan_qfq(day: str, previous: dict | None = None) -> dict:
    day = day.replace("-", "")
    if os.getenv("EOD_PINGAN_TERMINAL_ENABLED", "1").strip().lower() not in {"1", "true", "yes", "on"}:
        return {
            "status": "disabled", "trade_date": day, "reason": "pingan_terminal_disabled",
            "rows_written": 0, "signature": [],
        }
    inbox = _pingan_qfq_inbox_root() / day / "qfq"
    now = dt.datetime.now(_tz())
    directory_signature = _pingan_qfq_directory_signature(inbox)
    signature = []
    try:
        if any(path.is_symlink() for path in (inbox.parent.parent, inbox.parent, inbox)):
            return {
                "status": "blocked_source_rights", "trade_date": day,
                "error": "pingan_qfq_inbox_symlink", "signature": signature,
                "directory_signature": directory_signature,
                "checked_at": now.isoformat(timespec="seconds"),
            }
        if not inbox.is_dir():
            if _can_reuse_pingan_qfq_receipt(
                previous, signature, now=now, directory_signature=directory_signature,
            ):
                return previous
            return {
                "status": "missing_export", "trade_date": day, "inbox": str(inbox),
                "rows_written": 0, "signature": signature,
                "directory_signature": directory_signature,
                "checked_at": now.isoformat(timespec="seconds"),
            }

        paths = []
        entries_seen = 0
        with os.scandir(inbox) as entries:
            for entry in entries:
                entries_seen += 1
                if entries_seen > _PINGAN_QFQ_DIRECTORY_ENTRY_LIMIT:
                    return {
                        "status": "scan_limit_exceeded", "trade_date": day,
                        "inbox": str(inbox), "observed_entry_count": entries_seen,
                        "scan_limit": _PINGAN_QFQ_DIRECTORY_ENTRY_LIMIT,
                        "signature": [], "directory_signature": directory_signature,
                        "checked_at": now.isoformat(timespec="seconds"),
                    }
                if (not entry.name.lower().endswith(".txt")
                        or not entry.is_file(follow_symlinks=False)):
                    continue
                paths.append(Path(entry.path))
                if len(paths) > _PINGAN_QFQ_EXPORT_SCAN_LIMIT:
                    return {
                        "status": "scan_limit_exceeded", "trade_date": day,
                        "inbox": str(inbox), "observed_export_count": len(paths),
                        "scan_limit": _PINGAN_QFQ_EXPORT_SCAN_LIMIT,
                        "signature": [], "directory_signature": directory_signature,
                        "checked_at": now.isoformat(timespec="seconds"),
                    }

        paths.sort(key=lambda path: path.name)
        for path in paths:
            stat = os.stat(path, follow_symlinks=False)
            signature.append([path.name, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])
        if _can_reuse_pingan_qfq_receipt(
            previous, signature, now=now, directory_signature=directory_signature,
        ):
            return previous
        if not paths:
            return {
                "status": "missing_export", "trade_date": day, "inbox": str(inbox),
                "rows_written": 0, "signature": signature,
                "directory_signature": directory_signature,
                "checked_at": now.isoformat(timespec="seconds"),
            }

        from scripts.import_pingan_qfq_export import import_exports

        anchor = dt.datetime.strptime(day, "%Y%m%d").date()
        result = import_exports(paths, anchor, write=True, isolate_invalid=True)
        return {
            **result, "signature": signature,
            "directory_signature": directory_signature,
            "checked_at": dt.datetime.now(_tz()).isoformat(timespec="seconds"),
        }
    except PermissionError as exc:
        return {
            "status": "blocked_source_rights", "trade_date": day,
            "error": getattr(exc, "reason_code", type(exc).__name__),
            "signature": signature, "directory_signature": directory_signature,
            "checked_at": now.isoformat(timespec="seconds"),
        }
    except (OSError, ValueError) as exc:
        logger.warning("PingAn QFQ rejected for %s: %s", day, exc)
        return {
            "status": "rejected", "trade_date": day, "error": str(exc),
            "signature": signature, "directory_signature": directory_signature,
            "checked_at": now.isoformat(timespec="seconds"),
        }
    except Exception as exc:
        logger.exception("PingAn QFQ import failed for %s", day)
        return {
            "status": "error", "trade_date": day, "error": type(exc).__name__,
            "signature": signature, "directory_signature": directory_signature,
            "checked_at": now.isoformat(timespec="seconds"),
        }


def _poll_pingan_qfq_inbox(now: dt.datetime, previous: dict) -> dict:
    """Probe only the 16 allowed date paths; avoid unbounded inbox listing."""
    root = _pingan_qfq_inbox_root()
    first_date = now.date() - dt.timedelta(days=15)
    today = now.strftime("%Y%m%d")
    receipts = {
        day: receipt for day, receipt in (previous.items() if isinstance(previous, dict) else [])
        if isinstance(day, str) and first_date.strftime("%Y%m%d") <= day <= today
        and isinstance(receipt, dict)
    }
    try:
        if root.is_symlink() or not root.is_dir():
            return receipts
        for offset in range(16):
            day = (first_date + dt.timedelta(days=offset)).strftime("%Y%m%d")
            if day == today and now.time() < dt.time(15, 5):
                continue
            receipts[day] = _collect_pingan_qfq(day, receipts.get(day))
    except OSError:
        logger.exception("PingAn QFQ late inbox probe failed")
    return receipts


def _eod_stage_summary(result: dict) -> dict:
    """Keep raw, identity, QFQ, auxiliary, and snapshot states distinct."""
    manifest = result.get("manifest") if isinstance(result.get("manifest"), dict) else {}
    coverage = manifest.get("coverage") if isinstance(manifest.get("coverage"), dict) else {}
    request_record = result.get("request_record") if isinstance(result.get("request_record"), dict) else {}
    auxiliary = result.get("auxiliary_datasets") if isinstance(result.get("auxiliary_datasets"), dict) else {}
    qfq_keys = sorted(key for key in auxiliary if "qfq" in str(key).lower())
    qfq_statuses = {
        key: str((auxiliary.get(key) or {}).get("status") or "unknown")
        for key in qfq_keys if isinstance(auxiliary.get(key), dict)
    }
    qfq_coverage = result.get("qfq_coverage") if isinstance(result.get("qfq_coverage"), dict) else None
    if qfq_coverage is not None:
        qfq_status = str(qfq_coverage.get("status") or "not_assessed")
    elif qfq_statuses:
        # Receipts describe source activity, not per-code verified coverage.
        qfq_status = "source_receipt_only_unverified"
    else:
        qfq_status = "not_assessed"

    unknown_identity = int(coverage.get("unknown_status_n") or 0)
    invalid_identity = int(coverage.get("identity_evidence_missing_or_invalid_n") or 0)
    if not coverage:
        identity_status = "not_checked"
    elif unknown_identity or invalid_identity or coverage.get("status") == "blocked_data":
        identity_status = "blocked_or_incomplete"
    elif coverage.get("status") == "ready":
        identity_status = "verified_for_roster"
    else:
        identity_status = "partial"

    return {
        "raw_daily": {
            "request_status": request_record.get("status", "not_recorded"),
            "returned_rows": request_record.get("returned_rows"),
            "expected_codes": coverage.get("expected_n"),
            "observed_active_codes": coverage.get("observed_active_n"),
            "missing_active_codes": coverage.get("missing_active_n"),
            "coverage_status": coverage.get("status", "not_checked"),
        },
        "identity": {
            "status": identity_status,
            "unknown_status_codes": unknown_identity,
            "missing_or_invalid_evidence": invalid_identity,
            "coverage_errors": coverage.get("errors", []),
        },
        "qfq": {"status": qfq_status, "coverage": qfq_coverage, "receipts": qfq_statuses},
        "auxiliary": {
            key: str(value.get("status") or "unknown")
            for key, value in auxiliary.items() if isinstance(value, dict)
        },
        # This is the immutable EOD snapshot's status, not review admission.
        "snapshot_manifest_status": manifest.get("status", result.get("status", "not_recorded")),
        "canonical_persistence": result.get("persistence") or result.get("cache_write") or {
            "status": "not_recorded"
        },
    }


def _persisted_request_record(result: dict) -> dict:
    """Retain exact request/identity provenance for manual and retry replay.

    The worker status is the input to ledger-only retry and the manual cohort
    endpoint.  Persist the original request record rather than a reduced
    ``trade_date + st_checks`` projection, and copy the exact identity rows
    from the supported adapter locations when needed.  Missing receipt fields
    remain missing and will continue to fail closed.
    """
    request = result.get("request_record") if isinstance(result, dict) else None
    if not isinstance(request, dict):
        return {}
    saved = json.loads(json.dumps(request, ensure_ascii=False, default=str))
    params = saved.get("params") if isinstance(saved.get("params"), dict) else {}
    source_details = result.get("source_details") if isinstance(result.get("source_details"), dict) else {}
    if "security_identity_checks" in source_details:
        params.setdefault("source_details_security_identity_checks", source_details.get("security_identity_checks"))
    checks = params.get("st_checks")
    if "st_checks" not in params:
        checks = params.get("security_identity_checks")
        if checks is None:
            checks = source_details.get("security_identity_checks")
        params["st_checks"] = checks if checks is not None else []
    params.setdefault(
        "identity_evidence_origin",
        "request_record_and_source_details"
        if source_details.get("security_identity_checks") is not None
        and params.get("source_details_security_identity_checks") is not None
        else "request_record.params" if params.get("st_checks") is not None else "missing",
    )
    saved["params"] = params
    return saved


def _daily_forecast_maturity_repository():
    """Use the single-user results archive that receives daily forecast writes."""
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services.paths import results_dir
    from webui.services.user_context import user_scope

    # EOD runs outside an HTTP request. Resolve the shared local root explicitly
    # so a stale request/account context cannot redirect the worker to a tenant.
    with user_scope(None):
        archive_root = results_dir()
    return DailyForecastRepository(archive_root)


def _with_label_maturity(day: str, result: dict) -> dict:
    """Finish independent local datasets and fail-closed labels at every EOD exit."""
    try:
        from data_store.official_calendar import calendar_coverage_health
        calendar_health = calendar_coverage_health(dt.datetime.now(_tz()))
        result["calendar_coverage"] = calendar_health
        if calendar_health.get("alert") in {"warning_90d", "critical_30d", "calendar_source_unknown"}:
            logger.warning("Official calendar coverage requires review: %s", calendar_health)
    except Exception as exc:
        result["calendar_coverage"] = {"status": "unavailable", "reason": type(exc).__name__}
    if result.get("status") != "disabled":
        datasets = result.setdefault("auxiliary_datasets", {})
        datasets["pingan_auto_export"] = _queue_pingan_terminal_export(day)
        previous_qfq = read_worker_status().get("pingan_qfq_inbox") or {}
        receipt = _collect_pingan_qfq(day, previous_qfq.get(day.replace("-", "")))
        datasets["pingan_qfq"] = receipt
        if receipt.get("signature"):
            write_worker_status(pingan_qfq_inbox={**previous_qfq, day.replace("-", ""): receipt})
        try:
            from data_store.review_index_fallback import collect_completed_index_bars

            datasets["review_indices"] = collect_completed_index_bars(day)
        except Exception as exc:
            logger.warning("Verified index collection failed for %s: %s", day, type(exc).__name__)
            datasets["review_indices"] = {"status": "error", "error_type": type(exc).__name__}
        if result.get("request_record"):
            try:
                from data_store.review_qfq_fallback import collect_verified_qfq_fallback

                datasets["review_qfq_fallback"] = collect_verified_qfq_fallback(day, result)
            except Exception as exc:
                logger.exception("Verified QFQ fallback failed for %s", day)
                datasets["review_qfq_fallback"] = {"status": "error", "error_type": type(exc).__name__}
        previous_datasets = (read_worker_status().get("last_result_detail") or {}).get("auxiliary_datasets") or {}
        previous = previous_datasets.get("capital_flow") or {}
        if (previous.get("trade_date", "").replace("-", "") == day.replace("-", "")
                and previous.get("status") == "ready"
                and (previous.get("persistence") or {}).get("status") == "ready"):
            datasets["capital_flow"] = previous
        else:
            datasets["capital_flow"] = _collect_pingan_flow(day)
        datasets["auxiliary_capital_flow"] = _collect_eastmoney_auxiliary_flow(day)
        datasets["verified_sector_metrics"] = _collect_verified_sector_metrics(day)
        try:
            datasets["recent_capital_flow_exports"] = _collect_recent_pingan_exports(
                day, previous_datasets.get("recent_capital_flow_exports") or {},
            )
        except (OSError, ValueError) as exc:
            logger.exception("Recent PingAn export discovery failed for %s", day)
            datasets["recent_capital_flow_exports"] = {"status": "error", "error": type(exc).__name__}
        datasets["research_five_day_maturity"] = _mature_research_five_day(
            day, previous_datasets.get("research_five_day_maturity") or {},
        )
        try:
            datasets["cyq_distribution"] = _collect_eod_cyq(day)
        except Exception as exc:  # auxiliary failure must not erase EOD market output
            logger.exception("CYQ adapter collection failed for %s", day)
            datasets["cyq_distribution"] = {
                "status": "failed", "trade_date": day,
                "source": "institutional_cyq_adapter", "error_type": type(exc).__name__,
                "written_rows": 0,
            }
    result["qfq_observation_checked_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    try:
        from data_store.daily_forecast_maturity import mature_daily_forecast_labels

        result["label_maturity"] = mature_daily_forecast_labels(
            day,
            result_status=str(result.get("status") or "unknown"),
            result_manifest=result.get("manifest"),
            manifest_path=result.get("manifest_path"),
            repository=_daily_forecast_maturity_repository(),
            account_scope_status="complete",
            snapshot_root=Path(os.getenv("EOD_OUTPUT_ROOT", "/data/user/research/eod_snapshots")),
        )
    except Exception as exc:  # maturity failure must not erase the EOD collection result
        logger.exception("Daily forecast label maturity failed for %s", day)
        result["label_maturity"] = {
            "status": "failed",
            "trade_date": day,
            "reason_codes": ["maturity_integration_error"],
            "error_type": type(exc).__name__,
        }
    try:
        result["qfq_coverage"] = _verified_qfq_roster_coverage(result, day)
    except Exception as exc:
        logger.exception("Read-only QFQ roster coverage failed for %s", day)
        result["qfq_coverage"] = {
            "status": "not_assessed", "reason": "qfq_coverage_read_failed",
            "error_type": type(exc).__name__, "retryable_missing_count": 0,
        }
    result["retry_assessment"] = _eod_retry_assessment(result)
    if result.get("status") == "disabled":
        result["forward_ledger_maturity"] = {
            "ok": False, "reason": "eod_disabled", "checked": 0, "matured": 0,
            "label_domain": "forward_prediction_outcomes", "kg_label_maturity_separate": True,
        }
    else:
        result["forward_ledger_maturity"] = run_forward_ledger_maturity()
    result["stage_summary"] = _eod_stage_summary(result)
    return result


def record_forward_ledger_from_eod_result(result: dict, *, db_path: str | None = None,
                                          generated_at: str | None = None) -> dict:
    """Write a forward cohort only from one complete frozen after-close EOD batch.

    This helper is shared by the scheduler and explicit manual endpoint. It is
    read-only with respect to collection: it never calls a market adapter.
    """
    from data_store.stock_universe import normalize_stock_code, is_sh_sz_mainboard_code

    def blocked(reason, **extra):
        return {"ok": False, "status": "blocked", "reason": reason,
                "inserted": 0, **extra}

    def parse_aware(value):
        try:
            parsed = dt.datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None

    if not isinstance(result, dict):
        return blocked("frozen_eod_result_missing")
    manifest = result.get("manifest") if isinstance(result.get("manifest"), dict) else {}
    request = result.get("request_record") if isinstance(result.get("request_record"), dict) else {}
    params = request.get("params") if isinstance(request.get("params"), dict) else {}
    coverage = manifest.get("coverage") if isinstance(manifest.get("coverage"), dict) else {}
    day = str(result.get("trade_date") or "").replace("-", "")[:8]
    manifest_day = str(manifest.get("anchor_date") or "").replace("-", "")[:8]
    request_day = str(params.get("trade_date") or "").replace("-", "")[:8]
    if not day or len(day) != 8 or not day.isdigit() or day != manifest_day or day != request_day:
        return blocked("frozen_eod_trade_date_mismatch")
    if result.get("status") != "ready" or manifest.get("status") != "ready":
        return blocked("eod_snapshot_not_ready", snapshot_status=manifest.get("status"))
    from data_store.eod_snapshot import response_within_frozen_cutoff
    if not response_within_frozen_cutoff(manifest, request):
        return blocked("eod_response_receipt_missing_or_after_cutoff")
    if (coverage.get("status") != "ready" or coverage.get("errors")
            or int(coverage.get("unknown_status_n") or 0)
            or int(coverage.get("identity_evidence_missing_or_invalid_n") or 0)
            or int(coverage.get("missing_active_n") or 0)
            or int(coverage.get("duplicate_expected_n") or 0)
            or int(coverage.get("duplicate_observed_n") or 0)):
        return blocked("eod_identity_or_roster_coverage_unverified")
    roster_sha = str(coverage.get("expected_roster_sha256") or "").lower()
    if len(roster_sha) != 64 or any(c not in "0123456789abcdef" for c in roster_sha):
        return blocked("frozen_roster_digest_missing")
    manifest_roster_sha = str(manifest.get("expected_roster_sha256") or "").lower()
    calendar_sha = str(manifest.get("calendar_sha256") or "").lower()
    snapshot_id = str(manifest.get("snapshot_id") or "").strip()
    if manifest_roster_sha != roster_sha:
        return blocked("manifest_roster_digest_mismatch")
    if (len(calendar_sha) != 64 or any(c not in "0123456789abcdef" for c in calendar_sha)
            or not str(manifest.get("calendar_version") or "").strip()
            or len(snapshot_id) != 64):
        return blocked("frozen_manifest_calendar_or_snapshot_evidence_missing")
    manifest_contract = str(manifest.get("source_contract_id") or "").strip().lower()
    if manifest_contract in {"", "unverified", "unknown", "none"}:
        return blocked("eod_source_contract_unverified")
    cutoff_text = str(manifest.get("batch_cutoff_at") or "")
    try:
        cutoff = dt.datetime.fromisoformat(cutoff_text.replace("Z", "+00:00"))
        if cutoff.tzinfo is None or cutoff.utcoffset() is None:
            raise ValueError("naive")
    except (TypeError, ValueError):
        return blocked("eod_frozen_cutoff_invalid")
    effective_generated = generated_at or dt.datetime.now(dt.timezone.utc).isoformat()
    try:
        generated = dt.datetime.fromisoformat(effective_generated.replace("Z", "+00:00"))
        if generated.tzinfo is None or generated.utcoffset() is None:
            raise ValueError("naive")
    except (TypeError, ValueError):
        return blocked("forward_generation_time_invalid")
    local = generated.astimezone(_tz())
    target_iso = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
    if local.date().isoformat() != target_iso or local.time().replace(tzinfo=None) < dt.time(15, 5):
        return blocked("after_close_or_current_session_not_verified")
    if generated.astimezone(dt.timezone.utc) < cutoff.astimezone(dt.timezone.utc):
        return blocked("forward_generation_precedes_frozen_cutoff")
    try:
        reason = _completed_session_error(dt.date.fromisoformat(target_iso), generated.astimezone(_tz()))
    except (OSError, ValueError):
        reason = "official_trade_calendar_unavailable"
    if reason:
        return blocked(reason)
    roster = result.get("target_roster")
    if not isinstance(roster, list) or not roster:
        return blocked("frozen_target_roster_missing")
    roster_codes: list[str] = []
    for item in roster:
        row = item if isinstance(item, dict) else {"ts_code": item}
        code = normalize_stock_code(row.get("ts_code") or row.get("code") or row.get("symbol"))
        if not code or not is_sh_sz_mainboard_code(code):
            return blocked("frozen_roster_contains_invalid_or_out_of_scope_code")
        roster_codes.append(code)
    if len(roster_codes) != len(set(roster_codes)):
        return blocked("frozen_roster_duplicate_code")
    if int(coverage.get("expected_n") or 0) != len(roster_codes):
        return blocked("frozen_roster_manifest_count_mismatch")

    from data_store.eod_snapshot import resolve_identity_evidence
    source_details = result.get("source_details") if isinstance(result.get("source_details"), dict) else {}
    identity_resolution = resolve_identity_evidence(params, source_details)
    if (identity_resolution["malformed_sources"] or identity_resolution["malformed_rows"]
            or identity_resolution["duplicate_codes"] or identity_resolution["conflict_codes"]):
        return blocked(
            "frozen_identity_evidence_conflict_or_malformed",
            malformed_sources=identity_resolution["malformed_sources"],
            malformed_rows=identity_resolution["malformed_rows"],
            duplicate_codes=identity_resolution["duplicate_codes"],
            conflict_codes=identity_resolution["conflict_codes"],
        )
    identity_rows = identity_resolution["rows"]
    if not isinstance(identity_rows, list):
        return blocked("frozen_identity_evidence_missing")
    identity_by_code = {}
    for item in identity_rows:
        if not isinstance(item, dict):
            return blocked("frozen_identity_evidence_invalid")
        code = normalize_stock_code(item.get("ts_code") or item.get("code"))
        if not code or code in identity_by_code:
            return blocked("frozen_identity_evidence_duplicate_or_invalid")
        identity_by_code[code] = item
    if set(identity_by_code) != set(roster_codes):
        return blocked("frozen_identity_roster_membership_mismatch",
                       missing_codes=sorted(set(roster_codes) - set(identity_by_code)),
                       unexpected_codes=sorted(set(identity_by_code) - set(roster_codes)))
    eligible_codes, excluded_codes = [], []
    for code in roster_codes:
        evidence = identity_by_code.get(code)
        if not evidence:
            return blocked("frozen_identity_evidence_missing", code=code)
        received = parse_aware(evidence.get("received_at"))
        digest = str(evidence.get("response_sha256") or "").lower()
        evidence_code = normalize_stock_code(evidence.get("ts_code") or evidence.get("code"))
        if (evidence_code != code or str(evidence.get("identity_as_of") or "").replace("-", "")[:8] != day
                or not received or received.astimezone(dt.timezone.utc) > cutoff.astimezone(dt.timezone.utc)
                or not str(evidence.get("source") or evidence.get("source_id") or "").strip()
                or not str(evidence.get("source_contract_id") or "").strip()
                or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)):
            return blocked("frozen_identity_evidence_invalid_or_late", code=code)
        identity_status = str(evidence.get("status") or "").strip().lower()
        is_st = str(evidence.get("is_st") or "").strip()
        if identity_status == "verified_non_st" and is_st == "0":
            eligible_codes.append(code)
        elif identity_status == "excluded_st" and is_st == "1":
            excluded_codes.append(code)
        else:
            return blocked("frozen_identity_not_verified_non_st", code=code)
    if not eligible_codes:
        return blocked("frozen_non_st_pool_empty")

    qfq = result.get("qfq_coverage") if isinstance(result.get("qfq_coverage"), dict) else {}
    qfq_cutoff = parse_aware(qfq.get("frozen_cutoff_at"))
    complete_qfq = {normalize_stock_code(code) for code in qfq.get("complete_codes", [])
                    if normalize_stock_code(code)}
    if (qfq.get("status") != "complete" or not qfq_cutoff
            or qfq_cutoff.astimezone(dt.timezone.utc) != cutoff.astimezone(dt.timezone.utc)
            or not set(eligible_codes).issubset(complete_qfq)):
        return blocked("frozen_qfq_pool_coverage_incomplete",
                       expected_count=len(eligible_codes),
                       verified_count=len(set(eligible_codes) & complete_qfq),
                       missing_codes=sorted(set(eligible_codes) - complete_qfq))

    from analysis.forward_ledger import DEFAULT_DB_PATH, record_forward_snapshot
    target_db = db_path or os.environ.get("LUMO_DB_PATH") or DEFAULT_DB_PATH
    rec = record_forward_snapshot(
        target_db, signal_date=target_iso, now_iso=generated.astimezone(dt.timezone.utc).isoformat(),
        observation_cutoff_at=cutoff.astimezone(dt.timezone.utc).isoformat(),
        expected_codes=eligible_codes, require_complete_cohort=True,
    )
    return {**rec, "status": "ready" if rec.get("ok") else "blocked",
            "trade_date": target_iso, "observation_cutoff_at": cutoff.isoformat(),
            "generated_at": generated.isoformat(), "pool_member_count": len(eligible_codes),
            "excluded_st_count": len(excluded_codes),
            "frozen_roster_sha256": roster_sha,
            "frozen_eod_snapshot_id": snapshot_id}


def retry_forward_ledger_from_worker_status(status: dict, *, db_path: str | None = None,
                                            generated_at: str | None = None) -> dict:
    """Retry only an atomic ledger write against the exact saved EOD freeze.

    No collection, manifest regeneration, or source read is performed here.
    """
    detail = status.get("last_result_detail") if isinstance(status, dict) else None
    detail = detail if isinstance(detail, dict) else {}
    frozen = dict(detail)
    frozen.update({
        "status": detail.get("eod_status") or status.get("last_result"),
        "trade_date": detail.get("trade_date") or status.get("last_attempt_trade_date"),
        "manifest": detail.get("manifest"),
        "request_record": detail.get("request_record"),
        "target_roster": detail.get("target_roster"),
        "qfq_coverage": detail.get("qfq_coverage"),
    })
    rec = record_forward_ledger_from_eod_result(
        frozen, db_path=db_path, generated_at=generated_at,
    )
    frozen["forward_ledger"] = rec
    frozen["retry_assessment"] = _eod_retry_assessment(frozen)
    frozen["forward_ledger_retry_only"] = True
    return frozen


def should_retry_forward_ledger_only(status: dict, trade_date: str) -> bool:
    """Accept a busy-write retry only for the still-claimed same EOD day."""
    if not isinstance(status, dict):
        return False
    target = str(trade_date or "").replace("-", "")[:8]
    detail = status.get("last_result_detail")
    detail = detail if isinstance(detail, dict) else {}
    forward = detail.get("forward_ledger")
    forward = forward if isinstance(forward, dict) else {}
    manifest = detail.get("manifest")
    manifest = manifest if isinstance(manifest, dict) else {}
    detail_day = str(detail.get("trade_date") or "").replace("-", "")[:8]
    manifest_day = str(manifest.get("anchor_date") or "").replace("-", "")[:8]
    return bool(
        len(target) == 8 and target.isdigit()
        and str(status.get("last_attempt_trade_date") or "").replace("-", "")[:8] == target
        and str(status.get("attempt_day") or "").replace("-", "")[:8] == target
        and detail_day == target and manifest_day == target
        and forward.get("retryable") is True
        and forward.get("reason") == "forward_cohort_sqlite_busy"
    )


def dispatch_eod_attempt(trade_date: str, status: dict, *, scheduled: bool = False) -> dict:
    """Retry safely, then run the formal settlement scheduler as a separate best-effort stage."""
    if should_retry_forward_ledger_only(status, trade_date):
        result = retry_forward_ledger_from_worker_status(status)
    else:
        result = run_once(trade_date, scheduled=True) if scheduled else run_once(trade_date)
    return _attach_formal_settlement_status(result)


def _attach_formal_settlement_status(result: dict) -> dict:
    """Run the separate due-settlement stage and retain the collector outcome."""
    try:
        from analysis.formal_validation_ledger import settle_matured_formal_runs
        account_id = str(os.getenv("EOD_FORMAL_VALIDATION_ACCOUNT_ID", "")).strip()
        if not account_id:
            settlement = {
                "status": "blocked", "settled": 0, "formal_write": False,
                "reason": "scheduler_account_scope_missing",
            }
        else:
            from data_store.connection import db_path as current_scoped_db_path
            from webui.services.user_context import user_scope
            with user_scope(account_id):
                settlement = settle_matured_formal_runs(
                    account_id=account_id, db_path=current_scoped_db_path(),
                )
        attached = dict(result)
        attached["formal_validation_settlement"] = settlement
        return attached
    except Exception as exc:  # formal research must never change the EOD collector outcome
        logger.exception("Formal settlement scheduler hook failed")
        return {**dict(result), "formal_validation_settlement": {
            "status": "blocked", "settled": 0, "formal_write": False,
            "reason": "formal_settlement_hook_exception", "error_type": type(exc).__name__,
        }}


def run_once(day: str, *, scheduled: bool = False) -> dict:
    if not _enabled():
        return _with_label_maturity(day, {
            "status": "disabled", "trade_date": day, "target_roster": [],
        })
    previous_detail = read_worker_status().get("last_result_detail") or {}
    market_wide_result = _collect_full_market_daily(
        day, previous=previous_detail.get("market_wide_daily"),
    )
    output_root = Path(os.getenv("EOD_OUTPUT_ROOT", "/data/user/research/eod_snapshots"))
    ledger_path = Path(os.getenv("EOD_REQUEST_LEDGER_PATH", "/data/user/research/eod_request_log.jsonl"))
    try:
        roster, roster_metadata = resolve_expected_roster(day)
    except (OSError, ValueError) as exc:
        return _with_label_maturity(day, {
            "status": "failed", "trade_date": day, "error": str(exc),
            "market_wide_daily": market_wide_result,
        })
    try:
        frozen_roster = _freeze_roster_codes(roster)
    except ValueError as exc:
        return _with_label_maturity(day, {
            "status": "blocked_contract", "trade_date": day,
            "error": str(exc), "target_roster": [],
            "market_wide_daily": market_wide_result,
        })
    turnover_result = _collect_eod_turnover_rate(day, roster)
    if not roster:
        return _with_label_maturity(day, {
            "status": "waiting_for_candidate_list",
            "trade_date": day,
            "target_roster": frozen_roster,
            "roster_source": roster_metadata,
            "market_wide_daily": market_wide_result,
            "auxiliary_datasets": {
                "turnover_rate": turnover_result,
                "unlock_schedule": {"status": "empty_roster", "provider_requests": 0},
            },
        })
    news_result = _collect_stock_news(roster, as_of=day)
    blockers = collector_preflight()
    if blockers:
        unlock_result = _collect_unlock_schedule_eod(day, roster, allow_fetch=False)
        return _with_label_maturity(day, {
            "status": "blocked_permission", "trade_date": day, "reasons": blockers,
            "target_roster": frozen_roster,
            "market_wide_daily": market_wide_result,
            "auxiliary_datasets": {
                "stock_related_news": news_result,
                "turnover_rate": turnover_result,
                "unlock_schedule": unlock_result,
            },
        })
    unlock_result = _collect_unlock_schedule_eod(day, roster)
    now = dt.datetime.now(dt.timezone.utc)
    try:
        result = collect_eod_snapshot(
            anchor_date=day,
            batch_cutoff_at=now,
            expected_roster=frozen_roster,
            fetch_daily=lambda requested_day: _fetch_daily(
                requested_day, frozen_roster, roster_metadata=roster_metadata,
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
            freeze_at_fetch_completion=_should_freeze_same_session_fetch_completion(day, now),
            persist_daily=lambda rows, manifest: _persist_market_daily(
                rows, manifest, day=day, output_root=output_root,
            ),
        )
    except Exception as exc:  # noqa: BLE001 — 任务失败写日志，下一交易日重试
        logger.exception("EOD collection failed for %s: %s", day, exc)
        return _with_label_maturity(day, {
            "status": "failed", "trade_date": day, "error": str(exc),
            "target_roster": frozen_roster,
            "market_wide_daily": market_wide_result,
            "auxiliary_datasets": {
                "stock_related_news": news_result,
                "turnover_rate": turnover_result,
                "unlock_schedule": unlock_result,
            },
        })
    manifest = result.get("manifest") or {}
    turnover_result = _turnover_at_cutoff(turnover_result, manifest.get("batch_cutoff_at"))
    result["target_roster"] = frozen_roster
    result["cache_write"] = result.get("persistence") or {"status": "not_recorded", "written_rows": 0}
    result["cache_write_receipt_path"] = result["cache_write"].get("receipt_path")
    result["roster_source"] = roster_metadata
    result["auxiliary_datasets"] = {
        "stock_related_news": news_result,
        "turnover_rate": turnover_result,
        "unlock_schedule": unlock_result,
    }
    trade_date_binding = _bind_frozen_trade_date(result, day)
    if trade_date_binding.get("status") != "verified":
        result["snapshot_status"] = result.get("status")
        result["status"] = "blocked_data"
        result["knowledge_graph"] = {
            "status": "not_attempted", "reason": "frozen_eod_trade_date_mismatch",
        }
        result["qfq_coverage"] = {
            "status": "blocked_contract", "reason": "frozen_eod_trade_date_mismatch",
            "retryable_missing_count": 0,
        }
        result["forward_ledger"] = {
            "ok": False, "status": "blocked", "reason": "frozen_eod_trade_date_mismatch",
            "inserted": 0,
        }
        result["retry_assessment"] = {
            "retryable": False, "reason_codes": ["frozen_eod_trade_date_mismatch"],
        }
        result["stage_summary"] = _eod_stage_summary(result)
        return result
    # Archive canonical bars before any later page request consumes the snapshot.
    # This is a separate receipt; immutable collector artifacts stay unchanged.
    from data_store.eod_snapshot import response_within_frozen_cutoff
    response_on_time = response_within_frozen_cutoff(manifest, result.get("request_record") or {})
    if not response_on_time:
        result["knowledge_graph"] = {"status": "not_attempted", "reason": "response_cutoff_unverified_or_late"}
    elif manifest.get("status") == "ready":
        try:
            from data_store.eod_knowledge_bridge import publish_to_shared_knowledge_graph
            result["knowledge_graph"] = publish_to_shared_knowledge_graph(result["manifest_path"])
        except Exception as exc:
            logger.exception("EOD knowledge ledger publication failed for %s", day)
            result["knowledge_graph"] = {"status": "failed", "error_type": type(exc).__name__}
    else:
        try:
            manifest_path = result.get("manifest_path")
            if not manifest_path:
                raise ValueError("snapshot_manifest_path_missing")
            if not Path(manifest_path).is_file():
                raise FileNotFoundError("snapshot_manifest_missing")
            from data_store.eod_knowledge_bridge import record_scheduled_snapshot_not_attempted
            not_attempted = record_scheduled_snapshot_not_attempted(
                manifest_path, reason="snapshot_not_ready",
            )
            if (not_attempted.get("bridge_status") == "not_attempted"
                    and not_attempted.get("receipt", {}).get("persisted") is True):
                result["knowledge_graph"] = not_attempted
            else:
                result["knowledge_graph"] = {
                    **not_attempted,
                    "status": "failed",
                    "bridge_status": "failed",
                }
        except Exception as exc:
            logger.exception("EOD knowledge ledger skip receipt failed for %s", day)
            result["knowledge_graph"] = {
                "status": "failed",
                "bridge_status": "failed",
                "error_type": type(exc).__name__,
            }
    result["market_wide_daily"] = market_wide_result
    logger.info("EOD collection %s: %s", day, result["status"])
    if response_on_time:
        result = _with_label_maturity(day, result)
    else:
        # A late batch must remain observation-only: do not freeze a snapshot,
        # mature labels, or write the forward ledger. The manual catch-up path
        # can still request licensed terminal QFQ exports for the latest
        # completed session, then import any already staged terminal files.
        result["stage_summary"] = _eod_stage_summary(result)
        if not scheduled:
            try:
                datasets = result.setdefault("auxiliary_datasets", {})
                datasets["pingan_auto_export"] = _queue_pingan_terminal_export(day)
                previous_qfq = read_worker_status().get("pingan_qfq_inbox") or {}
                receipt = _collect_pingan_qfq(day, previous_qfq.get(day.replace("-", "")))
                datasets["pingan_qfq"] = receipt
                if receipt.get("signature"):
                    write_worker_status(pingan_qfq_inbox={
                        **previous_qfq, day.replace("-", ""): receipt,
                    })
            except Exception as exc:  # auxiliary catch-up must not erase the EOD result
                logger.exception("Late PingAn QFQ catch-up failed for %s", day)
                result.setdefault("auxiliary_datasets", {})["pingan_auto_export"] = {
                    "status": "error", "trade_date": day,
                    "error_type": type(exc).__name__,
                }
    if not response_on_time:
        result["forward_ledger"] = {
            "ok": False, "status": "blocked", "reason": "eod_response_receipt_missing_or_after_cutoff",
            "inserted": 0,
        }
    else:
        try:
            result["forward_ledger"] = record_forward_ledger_from_eod_result(result)
        except Exception as exc:
            logger.exception("Frozen forward cohort failed for %s", day)
            result["forward_ledger"] = {
                "ok": False, "status": "blocked", "reason": "forward_ledger_integration_error",
                "error_type": type(exc).__name__, "inserted": 0,
            }
    result["retry_assessment"] = _eod_retry_assessment(result)
    return result


def _next_run(now: dt.datetime, run_at: str) -> dt.datetime:
    hour, minute = (int(part) for part in run_at.split(":", 1))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += dt.timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate += dt.timedelta(days=1)
    return candidate


def _freeze_pending_charts(session, now, freeze_hour, status):
    final = now.hour >= freeze_hour or now.date().isoformat() != session
    if status.get("last_watchlist_freeze_day") == session and (
            not final or status.get("last_watchlist_final_day") == session):
        return
    _record_scheduled_ui_action("watchlist_freeze_scheduled", session)
    try:
        from analysis.forecast_track_service import batch_freeze_watchlist_tracks
        result = batch_freeze_watchlist_tracks()
        complete = result.get("success") and result.get("anchor_date") == session
        logger.info("Watchlist chart archive %s: %s/%s",session,
                    result.get("chart_sample_count"),result.get("total"))
        with eod_run_lock(status_path().with_suffix(".run.lock")) as acquired:
            if acquired:
                write_worker_status(last_watchlist_freeze_day=session if complete else None,
                                    last_watchlist_final_day=session if complete and final else None,
                                    last_watchlist_freeze_result=result)
    except Exception:
        logger.exception("Watchlist chart archive failed for %s", session)


def _record_scheduled_ui_action(action_key: str, target: str) -> None:
    """Best-effort durable trigger history shared with the WebUI account views."""
    try:
        from webui.services.job_store import JobStore

        user_root = Path(os.getenv("KRONOS_USER_DIR") or "/data/user").expanduser()
        store = JobStore(user_root / "data" / "webui_jobs.sqlite")
        store.record_ui_action_trigger(
            action_key,
            scope_id="system",
            trigger_source="scheduled",
            target=target,
        )
    except Exception:  # noqa: BLE001 - indicator logging must not stop market data collection
        logger.exception("Scheduled UI trigger history write failed for %s", action_key)



def _manual_post_backfill_refreeze(day: str, result: dict, tz) -> dict:
    """After a manual run backfilled verified QFQ bars, freeze once more with a new cutoff.

    Uses the same immutable refreeze path as the scheduled late-QFQ recovery;
    nothing is promoted unless every roster member is verified at the new cutoff.
    """
    qfq_cov = result.get("qfq_coverage") if isinstance(result.get("qfq_coverage"), dict) else {}
    if (result.get("status") != "ready" or qfq_cov.get("status") == "complete"
            or not qfq_cov.get("available_for_next_freeze_codes")):
        return result
    now_refreeze = dt.datetime.now(tz)
    saved_status = read_worker_status()
    receipt = _late_qfq_local_receipt(saved_status, now_refreeze)
    if not isinstance(receipt, dict) or receipt.get("status") != "ready":
        return result
    prior_manifest = result.get("manifest") if isinstance(result.get("manifest"), dict) else {}
    signature = receipt.get("signature") or []
    sig_hash = hashlib.sha256(json.dumps(
        signature, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    plan = {
        "trade_date": day,
        "refreeze_key": f"{day}:{sig_hash}",
        "qfq_signature_sha256": sig_hash,
        "prior_snapshot_id": str(prior_manifest.get("snapshot_id") or ""),
        "prior_cutoff_at": str(prior_manifest.get("batch_cutoff_at") or ""),
        "qfq_checked_at": str(receipt.get("checked_at") or ""),
        "qfq_receipt_source": str(receipt.get("source") or "verified_local_qfq_observations"),
        "same_pool_codes": list(receipt.get("verified_codes") or []),
        "verified_codes": list(receipt.get("verified_codes") or []),
        "verified_late_codes": list(receipt.get("verified_late_codes") or []),
        "trigger": "manual_run_once_post_qfq_backfill_refreeze",
    }
    refrozen = _run_late_qfq_refreeze(day, saved_status, plan)
    if refrozen.get("status") != "ready" or not refrozen.get("manifest"):
        return result
    for keep_key in ("auxiliary_datasets", "market_wide_daily", "knowledge_graph",
                     "label_maturity", "forward_ledger_maturity", "calendar_coverage"):
        if result.get(keep_key) is not None:
            refrozen[keep_key] = result.get(keep_key)
    refrozen["retry_assessment"] = _eod_retry_assessment(refrozen)
    refrozen["stage_summary"] = _eod_stage_summary(refrozen)
    write_worker_status(
        state=refrozen.get("status", "unknown"),
        last_attempt_trade_date=day,
        last_run_at=dt.datetime.now(dt.timezone.utc).isoformat(),
        last_result=refrozen.get("status"),
        last_error=refrozen.get("error"),
        last_result_detail={**_worker_result_detail(refrozen),
                            "late_qfq_refreeze": refrozen.get("late_qfq_refreeze")},
    )
    return refrozen


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the page-controlled close-after EOD collector")
    parser.add_argument("--fresh-session", action="store_true")
    parser.add_argument("--once", action="store_true", help="run one explicitly enabled trade date and exit")
    parser.add_argument("--trade-date", help="YYYYMMDD or YYYY-MM-DD; used with --once")
    args = parser.parse_args()
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    tz = _tz()
    run_at = os.getenv("EOD_RUN_AT", "16:30")
    if args.once:
        with eod_run_lock(status_path().with_suffix(".run.lock")) as acquired:
            if not acquired:
                logger.warning("EOD run already active; manual run skipped")
                return 2
            day = (args.trade_date or dt.datetime.now(tz).strftime("%Y%m%d")).replace("-", "")
            result = run_once(day, scheduled=True) if args.fresh_session else run_once(day)
            result = _attach_formal_settlement_status(result)
            write_worker_status(
                state=result.get("status", "unknown"),
                last_attempt_trade_date=day,
                last_run_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                last_result=result.get("status"),
                last_error=result.get("error"),
                last_result_detail=_worker_result_detail(result),
            )
            try:
                result = _manual_post_backfill_refreeze(day, result, tz)
            except Exception:  # noqa: BLE001 - refreeze is best effort; first freeze stays saved
                logger.exception("Manual post-backfill QFQ refreeze failed for %s", day)
            return 0 if result.get("status") in {"ready", "partial", "not_ready", "waiting_for_candidate_list"} else 1
    logger.info("EOD worker started; collection is controlled by the persistent page setting")
    # Progress-bound heartbeat keeper: only renews heartbeat_at while main loop makes progress
    # (40 min window accommodates full 36-stock EOD QFQ+Baostock collection without false stall alarms,
    # while still stopping renewal on genuine deadlocks).
    import threading
    _last_loop_progress = [time.monotonic()]
    _max_stall_seconds = 2400.0
    def _heartbeat_keeper() -> None:
        while True:
            time.sleep(30)
            try:
                if time.monotonic() - _last_loop_progress[0] > _max_stall_seconds:
                    logger.warning("EOD main loop stalled > %.0fs; stopping heartbeat renewal", _max_stall_seconds)
                    continue
                write_worker_status()
            except Exception:  # noqa: BLE001
                logger.debug("EOD heartbeat keeper tick failed", exc_info=True)
    threading.Thread(target=_heartbeat_keeper, name="eod-heartbeat-keeper", daemon=True).start()
    next_qfq_poll = 0.0
    next_track_check = 0.0
    next_health_check = 0.0
    while True:
        _last_loop_progress[0] = time.monotonic()
        now = dt.datetime.now(tz)
        if time.monotonic() >= next_health_check:
            next_health_check = time.monotonic() + 900
            try:
                from analysis.research_health_watchdog import run_research_health_check
                run_research_health_check(now=now, trigger="scheduled", persist=True)
            except Exception:  # noqa: BLE001 - watchdog must never disrupt EOD collection
                logger.exception("Scheduled research health watchdog failed")
        status = read_worker_status()
        # Keep standby visible without replacing the last run or its retry plan.
        if time.monotonic() >= next_qfq_poll:
            with eod_run_lock(status_path().with_suffix(".run.lock")) as idle:
                if idle:
                    status = write_worker_status()
        freeze_hour = int(os.getenv("EOD_WATCHLIST_FREEZE_HOUR", "22"))
        today_iso = now.strftime("%Y-%m-%d")
        # A ready same-day close can be archived immediately. Keep 22:00 as
        # a final reconciliation and recover missed runs before the next open.
        detail = status.get("last_result_detail") or {}
        manifest = detail.get("manifest") or {}
        anchor_key = str(manifest.get("anchor_date") or "")
        ready_close = manifest.get("status") == "ready" and anchor_key == now.strftime("%Y%m%d")
        morning = now.hour < 9 or (now.hour == 9 and now.minute < 30)
        if _enabled() and status.get("state") == "disabled":
            status = write_worker_status(
                state="waiting",
                next_run_at=_next_run(now, run_at).isoformat(),
                blockers=[],
            )
        if (_enabled() and time.monotonic() >= next_track_check
                and (ready_close or now.hour >= freeze_hour or morning)):
            next_track_check = time.monotonic() + 900
            session = _latest_completed_session(now)
            if session and ((session == today_iso and not morning) or morning):
                _freeze_pending_charts(session, now, freeze_hour, status)
        last_attempt = str(status.get("last_attempt_trade_date") or "")
        if not _enabled():
            write_worker_status(state="disabled", next_run_at=None, blockers=[])
            time.sleep(15)
            continue

        if time.monotonic() >= next_qfq_poll:
            previous_qfq = status.get("pingan_qfq_inbox") or {}
            receipts = _poll_pingan_qfq_inbox(now, previous_qfq)
            if receipts != previous_qfq:
                status = write_worker_status(pingan_qfq_inbox=receipts)
                # The terminal can deliver a target-day export after the main
                # EOD attempt has finished. Recheck labels on that receipt.
                changed_days = [
                    day for day, receipt in receipts.items()
                    if receipt.get("status") in {"ready", "partial"}
                    and receipt.get("signature")
                    and receipt["signature"] != (previous_qfq.get(day) or {}).get("signature")
                ]
                if changed_days:
                    # Export day is an outcome anchor, not the maturity cutoff.
                    # Late exports must evaluate all labels through the latest
                    # officially completed exchange session.
                    latest_completed = _latest_completed_session(now)
                    if latest_completed:
                        maturity = _mature_research_five_day(latest_completed, {})
                    else:
                        maturity = {"status": "not_due",
                                    "reason": "latest_completed_session_unverified",
                                    "checked_at": now.isoformat()}
                    maturity["trigger_export_days"] = sorted(changed_days)
                    status = write_worker_status(pingan_qfq_maturity=maturity)
            next_qfq_poll = time.monotonic() + 60

        blockers = collector_preflight()
        if blockers:
            write_worker_status(state="blocked", next_run_at=None, blockers=blockers)
            time.sleep(60)
            continue

        next_run = _next_run(now, run_at)
        if now.weekday() < 5 and now.strftime("%H:%M") >= run_at:
            day = now.strftime("%Y%m%d")
            max_attempts = max(1, int(os.getenv("EOD_MAX_ATTEMPTS_PER_DAY", "2")))
            retry_plan = _worker_retry_plan(
                status, day, dt.datetime.now(dt.timezone.utc), max_attempts,
            )
            attempt_count = int(retry_plan["attempt_count"])
            retry_at_text = str(status.get("next_run_at") or "")
            if retry_plan["exhausted"]:
                _handle_exhausted_worker_attempt(day, max_attempts, now)
                time.sleep(15)
                continue
            if (not retry_plan["retry_due"] and status.get("state") == "retry_wait"
                    and retry_at_text):
                time.sleep(min(60, max(5, int(os.getenv("EOD_RETRY_POLL_SECONDS", "30")))))
                continue
            if not retry_plan["should_attempt"]:
                time.sleep(15)
                continue
            if retry_plan["should_attempt"]:
                with eod_run_lock(status_path().with_suffix(".run.lock")) as acquired:
                    if not acquired:
                        time.sleep(15)
                        continue
                    latest_status = read_worker_status()
                    latest_plan = _worker_retry_plan(
                        latest_status, day, dt.datetime.now(dt.timezone.utc), max_attempts
                    )
                    if not latest_plan["should_attempt"]:
                        continue
                    attempt_count = int(latest_plan["attempt_count"])
                    claim_time = dt.datetime.now(dt.timezone.utc)
                    write_worker_status(
                        state="running", last_attempt_trade_date=day, attempt_day=day,
                        attempt_count=attempt_count + 1, last_run_at=claim_time.isoformat(),
                        next_run_at=(claim_time + dt.timedelta(seconds=max(
                            60, int(os.getenv("EOD_RETRY_DELAY_SECONDS", "900"))
                        ))).isoformat(), last_error=None, blockers=[],
                    )
                    _record_scheduled_ui_action("eod_scheduled", day)
                    result = dispatch_eod_attempt(day, latest_status, scheduled=True)
                    if result.get("status") == "waiting_for_candidate_list":
                        next_check = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=60)
                        write_worker_status(
                            state="waiting_for_candidate_list",
                            last_attempt_trade_date=day, attempt_day=day,
                            attempt_count=attempt_count, next_run_at=next_check.isoformat(),
                            last_result=result.get("status"),
                            last_result_detail={
                                "eod_status": result.get("status"),
                                "trade_date": result.get("trade_date"),
                                "trade_date_binding": result.get("trade_date_binding"),
                                "manifest": result.get("manifest"),
                                "request_record": _persisted_request_record(result),
                                "target_roster": result.get("target_roster"),
                                "forward_ledger": result.get("forward_ledger"),
                                "roster_source": result.get("roster_source"),
                                "market_wide_daily": result.get("market_wide_daily"),
                                "calendar_coverage": result.get("calendar_coverage"),
                                "label_maturity": result.get("label_maturity"),
                                "forward_ledger_maturity": result.get("forward_ledger_maturity"),
                                "auxiliary_datasets": result.get("auxiliary_datasets"),
                                "stage_summary": result.get("stage_summary"),
                                "qfq_coverage": result.get("qfq_coverage"),
                                "retry_assessment": result.get("retry_assessment"),
                            },
                            blockers=[],
                        )
                        continue
                    completed_attempts = attempt_count + 1
                    retry_assessment = _eod_retry_assessment(result)
                    result["retry_assessment"] = retry_assessment
                    retry_status = bool(retry_assessment["retryable"])
                    can_retry = retry_status and completed_attempts < max_attempts
                    next_retry = _retry_time(
                        result, dt.datetime.now(dt.timezone.utc), max_attempts - completed_attempts,
                    ) if can_retry else None
                    write_worker_status(
                        state=("disabled" if not _enabled() else "retry_wait" if can_retry else result.get("status", "waiting")),
                        last_attempt_trade_date=day,
                        attempt_day=day,
                        attempt_count=completed_attempts,
                        last_result=result.get("status"),
                        last_error=result.get("error"),
                        last_result_detail={
                            "eod_status": result.get("status"),
                            "trade_date": result.get("trade_date"),
                            "trade_date_binding": result.get("trade_date_binding"),
                            "manifest": result.get("manifest"),
                            "request_record": _persisted_request_record(result),
                            "target_roster": result.get("target_roster"),
                            "forward_ledger": result.get("forward_ledger"),
                            "source_details": result.get("source_details"),
                            "cache_write": result.get("cache_write"),
                            "knowledge_graph": result.get("knowledge_graph"),
                            "label_maturity": result.get("label_maturity"),
                            "forward_ledger_maturity": result.get("forward_ledger_maturity"),
                            "calendar_coverage": result.get("calendar_coverage"),
                            "reasons": result.get("reasons"),
                            "roster_source": result.get("roster_source"),
                            "market_wide_daily": result.get("market_wide_daily"),
                            "auxiliary_datasets": result.get("auxiliary_datasets"),
                            "stage_summary": result.get("stage_summary"),
                            "qfq_coverage": result.get("qfq_coverage"),
                            "retry_assessment": retry_assessment,
                        },
                        next_run_at=next_retry,
                    )
                    continue
        write_worker_status(state="waiting", next_run_at=next_run.isoformat(), blockers=[])
        time.sleep(15)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

