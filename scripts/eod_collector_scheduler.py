#!/usr/bin/env python3
"""独立运行的盘后采集 worker；页面只持久化开关，不承载任务生命周期。"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import math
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
    enabled = os.getenv("EOD_PERSIST_NORMALIZED", "1").strip().lower() in {"1", "true", "yes", "on"}
    base = {"table": "market_daily", "written_rows": 0}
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
    from data_store.turnover_history_repo import read_turnover_series, upsert_turnover_rows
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
    for code in codes:
        try:
            local_rows = read_turnover_series(code, day_iso, day_iso, source="baostock")
        except Exception as exc:
            missing.append({"code": code, "status": "local_read_error", "reason": type(exc).__name__})
            continue
        valid_local = any(
            isinstance(row, dict)
            and str(row.get("trade_date") or "")[:10] == day_iso
            and row.get("source") == "baostock"
            and row.get("unit") == "pct"
            and str(row.get("as_of") or "")[:10] == day_iso
            and row.get("contract_version") == TURNOVER_CONTRACT_VERSION
            for row in (local_rows or [])
        )
        if valid_local:
            observed += 1
            already_present += 1
        else:
            missing_codes.append(code)

    fetched = {"status": "not_requested", "per_stock": {}, "rows": []}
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
                try:
                    turnover = float(row.get("turnover_rate"))
                except (TypeError, ValueError, OverflowError):
                    continue
                if (code in expected_codes
                        and str(row.get("trade_date") or "")[:10] == day_iso
                        and row.get("source") == "baostock"
                        and row.get("unit") == "pct"
                        and str(row.get("as_of") or "")[:10] == day_iso
                        and row.get("contract_version") == TURNOVER_CONTRACT_VERSION
                        and math.isfinite(turnover) and 0.0 < turnover <= 100.0):
                    valid_rows.append(row)
            if valid_rows:
                upsert_turnover_rows(valid_rows)
        except Exception as exc:
            fetched = {"status": "error", "per_stock": {}, "rows": [],
                       "reason": type(exc).__name__}

    per_stock = fetched.get("per_stock") if isinstance(fetched.get("per_stock"), dict) else {}
    for code in missing_codes:
        try:
            saved = read_turnover_series(code, day_iso, day_iso, source="baostock")
        except Exception:
            saved = []
        if any(
            isinstance(row, dict)
            and str(row.get("trade_date") or "")[:10] == day_iso
            and row.get("source") == "baostock"
            and row.get("unit") == "pct"
            and str(row.get("as_of") or "")[:10] == day_iso
            and row.get("contract_version") == TURNOVER_CONTRACT_VERSION
            for row in (saved or [])
        ):
            observed += 1
            continue
        result = per_stock.get(code) if isinstance(per_stock.get(code), dict) else {}
        if (result.get("status") == "empty"
                and str(result.get("skipped_suspended") or "0").isdigit()
                and int(result.get("skipped_suspended") or 0) > 0):
            suspended.append(code)
        elif result.get("status") == "rights_blocked":
            blocked.append(code)
        else:
            missing.append({
                "code": code,
                "status": result.get("status") or fetched.get("status") or "missing",
                "reason": result.get("reason") or result.get("reason_code") or fetched.get("reason"),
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
    }


def _collect_unlock_schedule_eod(
    day: str, roster: list[dict], *, allow_fetch: bool = True,
) -> dict:
    """Scheduled unlock collection, fail-closed on rights and unit evidence."""
    try:
        target = dt.datetime.strptime(str(day).replace("-", ""), "%Y%m%d").date()
    except ValueError:
        return {"status": "blocked", "trade_date": str(day),
                "reason_codes": ["unlock_trade_date_invalid"], "provider_requests": 0}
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


def _collect_eod_cyq(day: str, expected_roster: list[dict] | None = None) -> dict:
    """Refresh the configured CYQ adapter scope after a completed exchange session.

    This is an auxiliary snapshot, not a scored institutional-ownership fact.
    It reuses the existing provider chain and sync_log; it never substitutes an
    estimated chip distribution when upstream providers are unavailable.
    """
    enabled = os.getenv("EOD_CYQ_COLLECTION_ENABLED", "1").strip().lower()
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

    local = now.astimezone(_tz())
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


def _should_freeze_scheduled_fetch_completion(day: str, now: dt.datetime) -> bool:
    """Only a newly scheduled batch for today's completed session may freeze late.

    Historical/catch-up runs and weekend reruns must retain their caller cutoff.
    """
    local = now.astimezone(_tz())
    target = str(day or "").strip()[:10]
    return bool(
        target == local.date().isoformat()
        and local.time() >= dt.time(15, 5)
        and _latest_completed_session(now) == target
    )

def _collect_pingan_flow(day: str) -> dict:
    """Import local PingAn flow records via the shared source adapter."""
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


def _has_retryable_eod_auxiliary_gap(result: dict) -> bool:
    """Retry once when daily adapter data may appear later than the close run."""
    auxiliary = result.get("auxiliary_datasets") or {}
    retryable = {"empty", "unavailable", "error", "partial", "failed", "not_due"}
    return any(
        (auxiliary.get(name) or {}).get("status") in retryable
        for name in ("auxiliary_capital_flow", "turnover_rate")
    )


def _collect_recent_pingan_exports(day: str, previous: dict) -> dict:
    """Discover files staged late for completed sessions in the rolling window."""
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
    if enabled not in {"1", "true", "yes", "on"}:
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


def _can_reuse_pingan_qfq_receipt(
    previous: dict | None,
    signature: list,
    *,
    now: dt.datetime,
    partial_retry_seconds: int = 300,
) -> bool:
    """Reuse stable successes; throttle, but do not suppress, partial retries."""
    if not isinstance(previous, dict) or previous.get("signature") != signature:
        return False
    status = previous.get("status")
    if status == "ready":
        return True
    if status != "partial":
        return False
    try:
        checked_at = dt.datetime.fromisoformat(str(previous.get("checked_at") or ""))
        if checked_at.tzinfo is None or now.tzinfo is None:
            return False
        elapsed = (now.astimezone(dt.timezone.utc) - checked_at.astimezone(dt.timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return False
    return 0 <= elapsed < max(60, int(partial_retry_seconds))


def _collect_pingan_qfq(day: str, previous: dict | None = None) -> dict:
    day = day.replace("-", "")
    inbox = _pingan_qfq_inbox_root() / day / "qfq"
    try:
        if not inbox.is_dir():
            return {"status": "missing_export", "trade_date": day, "inbox": str(inbox), "rows_written": 0}
        paths = sorted(path for path in inbox.iterdir()
                       if path.is_file() and not path.is_symlink() and path.suffix.lower() == ".txt")
        if not paths:
            return {"status": "missing_export", "trade_date": day, "inbox": str(inbox), "rows_written": 0}
        from scripts.import_pingan_qfq_export import import_exports

        signature = []
        for path in paths:
            stat = path.stat()
            signature.append([path.name, stat.st_size, stat.st_mtime_ns])
        if _can_reuse_pingan_qfq_receipt(
            previous, signature, now=dt.datetime.now(_tz()),
        ):
            return previous
        anchor = dt.datetime.strptime(day, "%Y%m%d").date()
        return {
            **import_exports(paths, anchor, write=True, isolate_invalid=True),
            "signature": signature,
            "checked_at": dt.datetime.now(_tz()).isoformat(timespec="seconds"),
        }
    except PermissionError as exc:
        return {"status": "blocked_source_rights", "trade_date": day,
                "error": getattr(exc, "reason_code", type(exc).__name__)}
    except (OSError, ValueError) as exc:
        logger.warning("PingAn QFQ rejected for %s: %s", day, exc)
        return {"status": "rejected", "trade_date": day, "error": str(exc)}
    except Exception as exc:
        logger.exception("PingAn QFQ import failed for %s", day)
        return {"status": "error", "trade_date": day, "error": type(exc).__name__}


def _poll_pingan_qfq_inbox(now: dt.datetime, previous: dict) -> dict:
    """Import late desktop exports independently of the main EOD attempt result."""
    root = _pingan_qfq_inbox_root()
    first = (now.date() - dt.timedelta(days=15)).strftime("%Y%m%d")
    today = now.strftime("%Y%m%d")
    receipts = {day: receipt for day, receipt in previous.items() if first <= day <= today}
    try:
        folders = sorted(root.iterdir()) if root.is_dir() else []
        for folder in folders:
            day = folder.name
            if len(day) != 8 or not day.isascii() or not day.isdecimal() or not first <= day <= today:
                continue
            if folder.is_symlink() or (folder / "qfq").is_symlink():
                continue
            if day == today and now.time() < dt.time(15, 5):
                continue
            receipt = _collect_pingan_qfq(day, receipts.get(day))
            if receipt.get("status") != "missing_export":
                receipts[day] = receipt
    except OSError:
        logger.exception("PingAn QFQ late inbox discovery failed")
    return receipts


def _collect_verified_sector_metrics(day: str) -> dict:
    """Build sector metrics only from a complete, same-day verified input set.

    The scheduler must not turn a partial QFQ/flow overlap into an apparently
    complete sector snapshot. The existing backfill builder supplies the
    detailed conflict counts; this wrapper applies the EOD publication gate.
    """
    try:
        from scripts.backfill_verified_sector_metrics import build_day, persist

        built = build_day(day)
        flow_rows = int((built.get("flow_meta") or {}).get("input_row_count") or 0)
        included_rows = int(built.get("eligible_member_count") or 0)
        if flow_rows <= 0:
            return {"status": "blocked_data", "trade_date": day,
                    "reason": "verified_pingan_flow_rows_unavailable"}
        if built.get("crosscheck_outliers"):
            return {
                "status": "blocked_conflict", "trade_date": day,
                "reason": "pingan_flow_vs_qfq_return_conflict",
                "flow_rows": flow_rows, "verified_qfq_members": included_rows,
                "crosscheck_outliers": len(built["crosscheck_outliers"]),
                "sector_count_not_published": int(built.get("sector_count") or 0),
            }
        if included_rows != flow_rows:
            return {
                "status": "partial_held", "trade_date": day,
                "reason": "same_day_mapping_or_qfq_coverage_incomplete",
                "flow_rows": flow_rows, "verified_qfq_members": included_rows,
                "missing_qfq_count": int(built.get("missing_qfq_count") or 0),
                "crosscheck_outliers": len(built.get("crosscheck_outliers") or []),
                "sector_count_not_published": int(built.get("sector_count") or 0),
            }
        if not built.get("metrics"):
            return {"status": "blocked_data", "trade_date": day,
                    "reason": "no_sector_metrics_with_minimum_members",
                    "flow_rows": flow_rows, "verified_qfq_members": included_rows}
        receipt = persist(built)
        return {
            "status": "ready", "trade_date": day,
            "flow_rows": flow_rows, "verified_qfq_members": included_rows,
            "sector_count": int(built.get("sector_count") or 0),
            "qfq_source_counts": built.get("qfq_source_counts") or {},
            "dataset_manifest_sha256": built.get("dataset_manifest_sha256"),
            "persistence": receipt,
        }
    except Exception as exc:  # auxiliary dataset must not erase EOD market output
        logger.info("Verified sector metrics unavailable for %s: %s", day, type(exc).__name__)
        return {
            "status": "blocked_data", "trade_date": day,
            "reason": str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__,
            "error_type": type(exc).__name__,
        }


def _with_label_maturity(day: str, result: dict) -> dict:
    """Finish independent local datasets and fail-closed labels at every EOD exit."""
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
    try:
        from data_store.daily_forecast_maturity import mature_daily_forecast_labels

        result["label_maturity"] = mature_daily_forecast_labels(
            day,
            result_status=str(result.get("status") or "unknown"),
            result_manifest=result.get("manifest"),
            manifest_path=result.get("manifest_path"),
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
    return result


def run_once(day: str) -> dict:
    if not _enabled():
        return _with_label_maturity(day, {"status": "disabled", "trade_date": day})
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
    turnover_result = _collect_eod_turnover_rate(day, roster)
    if not roster:
        return _with_label_maturity(day, {
            "status": "waiting_for_candidate_list",
            "trade_date": day,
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
            freeze_at_fetch_completion=_should_freeze_scheduled_fetch_completion(day, now),
            persist_daily=lambda rows, manifest: _persist_market_daily(
                rows, manifest, day=day, output_root=output_root,
            ),
        )
    except Exception as exc:  # noqa: BLE001 — 任务失败写日志，下一交易日重试
        logger.exception("EOD collection failed for %s: %s", day, exc)
        return _with_label_maturity(day, {
            "status": "failed", "trade_date": day, "error": str(exc),
            "market_wide_daily": market_wide_result,
            "auxiliary_datasets": {
                "stock_related_news": news_result,
                "turnover_rate": turnover_result,
                "unlock_schedule": unlock_result,
            },
        })
    manifest = result.get("manifest") or {}
    result["cache_write"] = result.get("persistence") or {"status": "not_recorded", "written_rows": 0}
    result["cache_write_receipt_path"] = result["cache_write"].get("receipt_path")
    result["roster_source"] = roster_metadata
    result["auxiliary_datasets"] = {
        "stock_related_news": news_result,
        "turnover_rate": turnover_result,
        "unlock_schedule": unlock_result,
    }
    # Archive canonical bars before any later page request consumes the snapshot.
    # This is a separate receipt; immutable collector artifacts stay unchanged.
    if manifest.get("status") == "ready":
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
    return _with_label_maturity(day, result)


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
                "knowledge_graph": result.get("knowledge_graph"),
                "label_maturity": result.get("label_maturity"),
                "reasons": result.get("reasons"),
                "roster_source": result.get("roster_source"),
                "market_wide_daily": result.get("market_wide_daily"),
                "auxiliary_datasets": result.get("auxiliary_datasets"),
            },
        )
        return 0 if result.get("status") in {"ready", "partial", "not_ready", "waiting_for_candidate_list"} else 1

    logger.info("EOD worker started; collection is controlled by the persistent page setting")
    next_qfq_poll = 0.0
    while True:
        now = dt.datetime.now(tz)
        status = read_worker_status()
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
                        last_result_detail={
                            "roster_source": result.get("roster_source"),
                            "market_wide_daily": result.get("market_wide_daily"),
                            "label_maturity": result.get("label_maturity"),
                            "auxiliary_datasets": result.get("auxiliary_datasets"),
                        },
                        blockers=[],
                    )
                    time.sleep(60)
                    continue
                completed_attempts = attempt_count + 1
                maturity_status = (result.get("label_maturity") or {}).get("status")
                auxiliary = result.get("auxiliary_datasets") or {}
                index_status = (auxiliary.get("review_indices") or {}).get("status")
                retry_status = (
                    result.get("status") in {"partial", "not_ready", "blocked_data", "failed"}
                    or index_status in {"partial", "unavailable", "error"}
                    or (result.get("status") == "ready"
                        and maturity_status in {"held", "partial", "failed"})
                    or _has_retryable_eod_auxiliary_gap(result)
                )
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
                        "knowledge_graph": result.get("knowledge_graph"),
                        "label_maturity": result.get("label_maturity"),
                        "reasons": result.get("reasons"),
                        "roster_source": result.get("roster_source"),
                        "market_wide_daily": result.get("market_wide_daily"),
                        "auxiliary_datasets": result.get("auxiliary_datasets"),
                    },
                    next_run_at=next_retry,
                )
                continue

        write_worker_status(state="waiting", next_run_at=next_run.isoformat(), blockers=[])
        time.sleep(15)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

