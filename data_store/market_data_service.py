"""Shared application boundary for daily market data.

Collectors, research APIs, and analysis modules should call this module rather
than selecting provider adapters themselves. Provider-specific transport and
format normalization stay behind the existing adapters; this facade preserves
their return contracts while giving the application one stable entry point.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable


def get_daily(
    code: str,
    start: str,
    end: str,
    *,
    purpose: str = "current_review",
    allow_fetch: bool = True,
    total_timeout_seconds: float = 45,
    as_of: str | None = None,
    required_adjustment_mode: str | None = None,
    allow_partial: bool = False,
):
    """Read canonical daily bars locally first, filling only through shared routing."""
    from data_store.daily_market_data_service import get_daily as _get_daily

    return _get_daily(
        code,
        start,
        end,
        purpose=purpose,
        allow_fetch=allow_fetch,
        total_timeout_seconds=total_timeout_seconds,
        as_of=as_of,
        required_adjustment_mode=required_adjustment_mode,
        allow_partial=allow_partial,
    )


def fetch_source_daily(code: str, start: str, end: str, **kwargs: Any):
    """Fetch one source through the shared provider policy and normalizer."""
    from data_store.daily_market_data_service import fetch_source_daily as _fetch

    return _fetch(code, start, end, **kwargs)


def collect_eod_batch(
    day: str,
    expected_roster: list[dict],
    *,
    source_order: Iterable[str],
    pingan_import: dict | None = None,
    roster_metadata: dict | None = None,
):
    """Collect the scheduled close-after batch using the shared source router."""
    from data_store.eod_market_data_adapter import fetch_eod_daily_batch

    return fetch_eod_daily_batch(
        day,
        expected_roster,
        source_order=source_order,
        pingan_import=pingan_import,
        roster_metadata=roster_metadata,
    )


def read_scheduled_daily_history(
    code: str,
    *,
    limit: int = 120,
    as_of: str | None = None,
    root: str | Path | None = None,
):
    """Read the immutable scheduled EOD snapshot without initiating a fetch."""
    from data_store.eod_history_reader import read_daily_snapshot_history

    return read_daily_snapshot_history(code, limit=limit, as_of=as_of, root=root)


def supplement_missing_amount(frame, code: str, *, purpose: str, cutoff_at: str):
    """Supplement missing turnover from authorized exact-bar observations, in memory only."""
    from data_store.daily_market_data_service import _supplement_missing_amount

    return _supplement_missing_amount(frame, code, purpose=purpose, cutoff_at=cutoff_at)


def supplement_kline_amount(records, code: str, *, purpose: str, cutoff_at: str):
    """Fill missing K-line turnover from matching authorized local raw bars only.

    The requested bars are never fetched here. Missing or mismatched rows remain
    null and are returned with a per-row reason and the candidate source refs.
    """
    import math
    import pandas as pd
    from data_store.daily_market_data_service import _amount_needs_supplement

    output = [dict(row) if isinstance(row, dict) else row for row in (records or [])]
    missing_indexes = [
        index for index, row in enumerate(output)
        if isinstance(row, dict) and _amount_needs_supplement(row.get("amount"), row.get("volume"))
    ]
    invalid_amounts: dict[int, Any] = {}
    for index in missing_indexes:
        row = output[index]
        raw_amount = row.get("amount")
        if raw_amount is not None:
            invalid_amounts[index] = raw_amount
            row["amount"] = None
            try:
                raw_amount_value = float(raw_amount)
            except (TypeError, ValueError, OverflowError):
                raw_amount_value = None
            try:
                raw_volume_value = float(row.get("volume"))
            except (TypeError, ValueError, OverflowError):
                raw_volume_value = None
            if raw_amount_value == 0 and raw_volume_value is not None and raw_volume_value > 0:
                invalid_reason = "zero_amount_with_positive_volume"
            elif raw_amount_value is not None and raw_amount_value > 0 and raw_volume_value == 0:
                invalid_reason = "positive_amount_with_zero_volume"
            else:
                invalid_reason = "amount_invalid_or_volume_unknown"
            row.setdefault("field_quality", {})["amount"] = {
                "status": "invalid_observation",
                "observed_value": raw_amount,
                "reason": invalid_reason,
            }
    result = {
        "field": "amount", "requested": len(missing_indexes), "filled": 0,
        "unresolved": len(missing_indexes), "rows": [],
    }
    if not missing_indexes:
        result["status"] = "complete"
        return output, result
    if purpose not in {"current_review", "display_history"}:
        result.update({"status": "unavailable", "reason": "historical_exact_cutoff_required"})
        return output, result

    dates = {}
    for index in missing_indexes:
        row = output[index]
        day = str(row.get("date") or row.get("timestamps") or row.get("timestamp") or "")[:10]
        if len(day) == 10:
            dates[index] = day
        else:
            result["rows"].append({"trade_date": day, "status": "unavailable", "reason": "trade_date_invalid"})
    if not dates:
        result["status"] = "unavailable"
        return output, result

    from data_store.daily_market_data_service import _aware_datetime
    cutoff = _aware_datetime(cutoff_at)
    if cutoff is None:
        result.update({"status": "unavailable", "reason": "exact_timezone_aware_cutoff_required"})
        return output, result
    result["cutoff_at"] = cutoff.isoformat()

    from data_store.daily_market_data_service import _local
    candidate_by_date: dict[str, tuple[dict, dict]] = {}
    first_day, last_day = min(dates.values()), max(dates.values())
    try:
        # Read the local candidate stream once. `get_daily(..., allow_fetch=False)`
        # rejects incomplete ranges; retrying it once per date turns an optional
        # amount supplement into hundreds of identical SQLite reads on long charts.
        # `_local` returns the best single-contract partial frame, which is enough
        # because each row is still checked against the exact displayed OHLCV below.
        local = _local(code, first_day, last_day, purpose)
        if local is not None:
            candidate_frame, _expected, contract = local
            candidate_meta = {
                "source": contract.get("source") if isinstance(contract, dict) else None,
                "adjustment_contract": contract,
            }
            candidate_by_date = {
                str(row.get("timestamps") or "")[:10]: (row, candidate_meta)
                for row in candidate_frame.to_dict(orient="records")
            }
    except Exception as range_error:
        result.update({
            "status": "unavailable",
            "reason": f"local_candidate_unavailable:{type(range_error).__name__}",
        })
        for index, day in dates.items():
            result["rows"].append({"trade_date": day, "status": "unavailable",
                                   "reason": "local_candidate_unavailable"})
        return output, result

    if not candidate_by_date:
        result.update({"status": "unavailable", "reason": "local_candidate_unavailable:no_local_rows"})
        for index, day in dates.items():
            result["rows"].append({"trade_date": day, "status": "unavailable",
                                   "reason": "local_candidate_unavailable"})
        return output, result

    fields = ("open", "high", "low", "close", "volume")
    for index, day in dates.items():
        original = output[index]
        candidate_entry = candidate_by_date.get(day)
        if not isinstance(candidate_entry, tuple):
            result["rows"].append({"trade_date": day, "status": "unavailable", "reason": "local_bar_missing"})
            continue
        candidate, candidate_meta = candidate_entry
        contract = candidate_meta.get("adjustment_contract") if isinstance(candidate_meta, dict) else None
        if not isinstance(contract, dict) or not (
            contract.get("adjustment_mode") == "raw"
            and contract.get("basis_reference_status") == "known"
            and contract.get("basis_reference") == "unadjusted"
        ):
            result["rows"].append({"trade_date": day, "status": "unavailable",
                                   "reason": "candidate_raw_basis_not_confirmed"})
            continue
        try:
            same_bar = all(
                math.isfinite(float(original.get(field)))
                and math.isfinite(float(candidate.get(field)))
                and float(original[field]) == float(candidate[field])
                for field in fields
            )
            amount = float(candidate.get("amount"))
            candidate_volume = float(candidate.get("volume"))
            amount_valid = (
                math.isfinite(amount) and amount >= 0
                and not (amount == 0 and candidate_volume > 0)
                and not (amount > 0 and candidate_volume == 0)
            )
        except (TypeError, ValueError, OverflowError):
            same_bar = amount_valid = False
            amount = None
        if not same_bar:
            result["rows"].append({"trade_date": day, "status": "unavailable", "reason": "ohlcv_mismatch"})
            continue
        if not amount_valid:
            source_supplement = candidate_meta.get("supplemental_fields")
            refs = {
                str(item.get("trade_date") or ""): item
                for item in (source_supplement.get("rows", []) if isinstance(source_supplement, dict) else [])
            }.get(day, {})
            reason = refs.get("reason") or "local_amount_missing"
            detail = {"trade_date": day, "status": "unavailable", "reason": reason}
            if refs.get("rejected_observations"):
                detail["rejected_observations"] = refs["rejected_observations"]
            if index in invalid_amounts:
                detail["original_invalid_value"] = invalid_amounts[index]
            result["rows"].append(detail)
            continue

        original["amount"] = amount
        source_supplement = candidate_meta.get("supplemental_fields")
        supplemental_rows = {
            str(item.get("trade_date") or ""): item
            for item in (source_supplement.get("rows", []) if isinstance(source_supplement, dict) else [])
        }
        refs = supplemental_rows.get(day)
        amount_observations = refs.get("observations", []) if refs else []
        rejected_observations = refs.get("rejected_observations", []) if refs else []
        amount_source_ids = sorted({
            str(item.get("source_id")) for item in amount_observations
            if isinstance(item, dict) and item.get("source_id")
        })
        if not amount_source_ids and candidate_meta.get("source"):
            amount_source_ids = [str(candidate_meta["source"])]
        evidence = {
            "status": "filled", "trade_date": day,
            "amount_origin": "immutable_supplemental_observation" if amount_observations else "canonical_raw_bar",
            "amount_source_ids": amount_source_ids,
            "bar_source_id": candidate_meta.get("source"),
            "candidate_adjustment_contract": contract,
            "supplemental_observations": amount_observations,
            "rejected_observations": rejected_observations,
            "original_invalid_value": invalid_amounts.get(index),
            "basis": "exact_OHLCV_match_to_authorized_raw_local_bar",
        }
        original.setdefault("supplemental_fields", {})["amount"] = evidence
        if index in invalid_amounts:
            original.setdefault("field_quality", {})["amount"] = {
                "status": "supplemented_after_invalid_observation",
                "observed_value": invalid_amounts[index],
                "replacement_source_ids": amount_source_ids,
            }
        result["filled"] += 1
        result["unresolved"] -= 1
        result["rows"].append(evidence)

    result["status"] = "complete" if result["unresolved"] == 0 else ("partial" if result["filled"] else "unavailable")
    return output, result


def ensure_daily_with_meta(code: str, start: str, end: str, **kwargs: Any):
    """Compatibility entry for exact-range research jobs."""
    from data_store.ohlcv_fetch import ensure_daily_with_meta as _ensure

    return _ensure(code, start, end, **kwargs)


def get_latest_security_status(code: str):
    from data_store.daily_market_data_service import get_latest_security_status as _get

    return _get(code)


def publish_eod_rows(rows: list[dict], *, merge_canonical: bool = True):
    """Publish scheduler observations to the shared provenance-aware cache."""
    from data_store.daily_market_data_service import publish_eod_rows as _publish

    return _publish(rows, merge_canonical=merge_canonical)


def market_daily_open_days(start: str, end: str) -> list[str]:
    """Return completed exchange days through the shared service boundary."""
    from data_store.market_daily_fetch import open_days

    return open_days(start, end)


def ensure_market_daily_dates(dates: Iterable[str], max_fetch: int | None = None) -> dict[str, int]:
    """Fill the legacy whole-market table through its existing compatible adapter."""
    from data_store.market_daily_fetch import ensure_dates

    return ensure_dates(dates, max_fetch=max_fetch)


def ensure_market_daily_pool_dates_background(
    since_date: str | None = None,
    max_fetch: int = 8,
) -> bool:
    from data_store.market_daily_fetch import ensure_pool_dates_background

    return ensure_pool_dates_background(since_date, max_fetch=max_fetch)


def latest_market_daily_date() -> str:
    from data_store.market_daily_fetch import latest_filled_date

    return latest_filled_date()


def ensure_verified_qfq_for_review(
    code: str,
    *,
    anchor_date: str | None = None,
) -> dict[str, Any]:
    """Ensure verified QFQ daily bars exist locally through the unified adapter layer.

    Checks local immutable verified QFQ observations first. If missing or stale
    for the latest completed exchange session, acquires and reconciles a
    same-day raw anchor + verified QFQ history via the shared EOD/QFQ adapters.
    """
    import datetime as dt
    from zoneinfo import ZoneInfo
    from data_store.official_calendar import calendar_rows
    from data_store.stock_universe import current_stock_universe_rejection, normalize_stock_code

    norm_code = normalize_stock_code(code)
    if not norm_code or current_stock_universe_rejection(norm_code):
        return {"status": "rejected", "code": str(code), "reason": "outside_current_stock_universe"}

    tz_sh = ZoneInfo("Asia/Shanghai")
    now = dt.datetime.now(tz_sh)
    if anchor_date:
        anchor_iso = str(anchor_date)[:10]
    else:
        end_iso = now.date().isoformat()
        start_iso = (now.date() - dt.timedelta(days=20)).isoformat()
        rows, _ = calendar_rows(start_iso, end_iso)
        open_days = [f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d, is_open in rows if is_open == 1]
        if not open_days:
            return {"status": "unavailable", "code": norm_code, "reason": "calendar_unavailable"}
        if open_days[-1] == end_iso and (now.hour, now.minute) < (15, 5):
            open_days = open_days[:-1]
        if not open_days:
            return {"status": "unavailable", "code": norm_code, "reason": "no_completed_session"}
        anchor_iso = open_days[-1]

    window_start = (dt.date.fromisoformat(anchor_iso) - dt.timedelta(days=730)).isoformat()
    try:
        frame, meta = get_daily(
            norm_code,
            window_start,
            anchor_iso,
            purpose="current_review",
            allow_fetch=False,
            required_adjustment_mode="qfq",
            allow_partial=True,
        )
        raw_contract = meta.get("adjustment_contract") if isinstance(meta, dict) else None
        basis_ref = str((raw_contract or {}).get("basis_reference") or "")
        if (
            frame is not None
            and not frame.empty
            and isinstance(raw_contract, dict)
            and raw_contract.get("adjustment_mode") == "qfq"
            and raw_contract.get("basis_reference_status") == "known"
            and basis_ref.startswith("front_adjusted_as_of_")
            and meta.get("data_stale") is False
            and str(meta.get("data_as_of") or "")[:10] == anchor_iso
        ):
            return {
                "status": "already_ready",
                "code": norm_code,
                "anchor_date": anchor_iso,
                "rows": len(frame),
                "source": raw_contract.get("source") or meta.get("source"),
            }
    except Exception:
        pass

    exchange = "SH" if norm_code.startswith("6") else "SZ"
    ts_code = f"{norm_code}.{exchange}"
    day_compact = anchor_iso.replace("-", "")
    roster = [{
        "ts_code": ts_code,
        "status": "active",
        "status_available_at": now.astimezone(dt.timezone.utc).isoformat(),
        "status_source": "on_demand_review_adapter",
    }]
    eod_batch = collect_eod_batch(day_compact, roster, source_order=["eastmoney", "sina"])
    checks = ((eod_batch.get("params") or {}).get("st_checks") or []) if isinstance(eod_batch, dict) else []
    identity_ref = next(
        (
            item for item in checks
            if isinstance(item, dict)
            and normalize_stock_code(item.get("ts_code")) == norm_code
            and item.get("status") == "verified_non_st"
            and item.get("is_st") == "0"
        ),
        None,
    )
    if identity_ref is None:
        return {
            "status": "unavailable",
            "code": norm_code,
            "anchor_date": anchor_iso,
            "reason": "same_day_non_st_identity_unverified",
        }

    from data_store.review_qfq_fallback import _collect_stock
    qfq_res = _collect_stock(
        norm_code,
        anchor_iso,
        verified_non_st=True,
        identity_reference=identity_ref,
    )
    return {
        "status": qfq_res.get("status", "unknown") if isinstance(qfq_res, dict) else "unknown",
        "code": norm_code,
        "anchor_date": anchor_iso,
        "detail": qfq_res,
    }


def get_historical_turnover_rate(
    code: str,
    start_date: str,
    end_date: str,
    *,
    allow_fetch: bool = False,
    purpose: str = 'current_review',
    required_dates: list[str] | None = None,
) -> dict[str, Any]:
    """Read PIT-bounded historical daily turnover_rate (%) through the unified adapter boundary."""
    from data_store.turnover_history_adapter import get_historical_turnover_rate as _get_turnover

    return _get_turnover(
        code, start_date, end_date, allow_fetch=allow_fetch, purpose=purpose,
        required_dates=required_dates,
    )


__all__ = [
    "collect_eod_batch",
    "ensure_daily_with_meta",
    "ensure_market_daily_dates",
    "ensure_market_daily_pool_dates_background",
    "ensure_verified_qfq_for_review",
    "fetch_source_daily",
    "get_daily",
    "get_historical_turnover_rate",
    "get_latest_security_status",
    "latest_market_daily_date",
    "market_daily_open_days",
    "publish_eod_rows",
    "read_scheduled_daily_history",
    "supplement_missing_amount",
    "supplement_kline_amount",
]

def acquire_dataset(dataset: str, request: dict | None = None, *, source_order=None, strategy=None):
    """Provider-neutral entry point for non-OHLCV research datasets."""
    import json
    if strategy is None:
        try:
            config_path = Path(__file__).resolve().parents[1] / "config" / "data_source_adapters.json"
            config = json.loads(config_path.read_text(encoding="utf-8"))
            strategy = ((config.get("datasets") or {}).get(dataset) or {}).get("strategy") or "merge_all"
        except (OSError, ValueError, TypeError, AttributeError):
            strategy = "merge_all"
    from data_store.data_acquisition_adapter import acquire_dataset as _acquire
    return _acquire(dataset, request, source_order=source_order, strategy=strategy)

