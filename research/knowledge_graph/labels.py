"""Immutable mature-label construction for next_3_valid_stock_bars_v1."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timezone
import math
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .contracts import ContractError, sha256_json, validate_record


TARGET_VERSION = "next_3_valid_stock_bars_v1"


def _as_instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timezone_required")
    return parsed.astimezone(timezone.utc)


def target_anchor_day(snapshot: dict[str, Any]) -> date:
    """Keep the market-bar target date distinct from the information cutoff."""
    cutoff_day = _as_instant(snapshot["anchor_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date()
    metadata = snapshot.get("metadata") if isinstance(snapshot.get("metadata"), dict) else {}
    explicit = metadata.get("target_anchor_date")
    if explicit is None:
        return cutoff_day
    if not isinstance(explicit, str):
        raise ValueError("target_anchor_date_invalid")
    day = date.fromisoformat(explicit)
    if day.isoformat() != explicit or day > cutoff_day:
        raise ValueError("target_anchor_date_after_information_cutoff")
    return day


def _digest(value: Any) -> bool:
    return (
        isinstance(value, str) and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _ledger_verified(bar: dict[str, Any], maturity_clock: datetime) -> bool:
    metadata = bar.get("metadata") if isinstance(bar.get("metadata"), dict) else {}
    try:
        created_at = _as_instant(metadata.get("_kg_ledger_created_at"))
        collected_at = _as_instant(bar["collected_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return (
        _digest(metadata.get("_kg_ledger_payload_sha256"))
        and created_at <= maturity_clock
        and collected_at <= maturity_clock
    )


def build_label(
    snapshot: dict[str, Any], bars: Iterable[dict[str, Any]], *,
    anchor_bar: dict[str, Any] | None,
    market_sessions: Iterable[str] | None,
    calendar_ref: dict[str, Any] | None,
    calendar_reason: str | None = None,
    matured_at: str,
    revision: int = 1,
) -> dict[str, Any]:
    """Label the first three valid post-anchor daily bars from the lab ledger.

    The frozen research target uses the compounded vendor ``pct_change``
    fields. Bars are accepted only with service-attached immutable-ledger
    provenance. The exact anchor close and one point-in-time market-calendar
    record are also mandatory; missing provenance never becomes a label.
    """
    snapshot = validate_record("forecast_snapshot", snapshot)
    anchor = _as_instant(snapshot["anchor_at"])
    anchor_day = target_anchor_day(snapshot)
    try:
        maturity_clock = _as_instant(matured_at)
    except (ValueError, TypeError, AttributeError):
        raise ValueError("matured_at_must_be_timezone_aware")

    excluded: Counter[str] = Counter()
    input_count = 0
    candidates: list[dict[str, Any]] = []
    for raw in bars:
        input_count += 1
        try:
            bar = validate_record("bar", raw)
        except (ContractError, TypeError):
            excluded["invalid_bar_contract"] += 1
            continue
        metadata = bar.get("metadata") if isinstance(bar.get("metadata"), dict) else {}
        if not _ledger_verified(bar, maturity_clock):
            excluded["bar_missing_immutable_ledger_proof"] += 1
            continue
        if metadata.get("instrument_id") != snapshot["instrument_id"]:
            excluded["instrument_mismatch"] += 1
            continue
        if bar["exchange"] != (anchor_bar or {}).get("exchange"):
            excluded["exchange_mismatch"] += 1
            continue
        if bar["frequency"] != "1d":
            excluded["not_daily"] += 1
            continue
        if date.fromisoformat(bar["trade_date"]) <= anchor_day:
            excluded["not_after_anchor"] += 1
            continue
        if bar["trade_status"] != "traded" or bar["quality_status"] != "valid":
            excluded["not_valid_traded_bar"] += 1
            continue
        if bar.get("pct_change") is None:
            excluded["pct_change_missing"] += 1
            continue
        if float(bar["pct_change"]) <= -100.0:
            excluded["pct_change_out_of_domain"] += 1
            continue
        candidates.append(bar)

    # Resolve one source/price stream from the stored anchor. Never switch
    # vendors or adjustment versions mid-label to fill a missing day.
    anchor_valid = False
    anchor_metadata: dict[str, Any] = {}
    if isinstance(anchor_bar, dict):
        try:
            anchor_bar = validate_record("bar", anchor_bar)
            anchor_metadata = anchor_bar.get("metadata") if isinstance(anchor_bar.get("metadata"), dict) else {}
            anchor_valid = (
                _ledger_verified(anchor_bar, maturity_clock)
                and anchor_metadata.get("instrument_id") == snapshot["instrument_id"]
                and anchor_bar["frequency"] == "1d"
                and anchor_bar["trade_date"] == anchor_day.isoformat()
                and anchor_bar["trade_status"] == "traded"
                and anchor_bar["quality_status"] == "valid"
                and anchor_bar["price_basis"] != "unknown"
                and _as_instant(anchor_bar["collected_at"]) <= anchor
            )
        except (ContractError, KeyError, TypeError, ValueError):
            anchor_valid = False
    if not anchor_valid:
        excluded["trusted_anchor_bar_missing_or_invalid"] += 1
    else:
        pinned = (anchor_bar["source_id"], anchor_bar["price_basis"], anchor_bar["adjustment_version"], anchor_bar["exchange"])
        retained = []
        for bar in candidates:
            stream = (bar["source_id"], bar["price_basis"], bar["adjustment_version"], bar["exchange"])
            if stream != pinned or bar["price_basis"] == "unknown":
                excluded["source_or_price_basis_mismatch"] += 1
                continue
            retained.append(bar)
        candidates = retained

    # The first three calendar dates with valid candidates are the target
    # slots. If a date contains differing ledger rows, do not skip it and
    # silently use a later bar as a substitute.
    by_day: dict[str, list[dict[str, Any]]] = {}
    for bar in candidates:
        by_day.setdefault(bar["trade_date"], []).append(bar)
    first_days = sorted(by_day)[:3]
    selected: list[dict[str, Any]] = []
    conflicted_days: set[str] = set()
    for day in first_days:
        rows = by_day[day]
        content_ids = {
            (row["row_sha256"], (row.get("metadata") or {}).get("_kg_ledger_payload_sha256"))
            for row in rows
        }
        if len(content_ids) > 1:
            conflicted_days.add(day)
            excluded["same_day_conflicting_ledger_rows"] += len(rows)
        else:
            selected.append(rows[0])
            excluded["identical_duplicate_rows"] += len(rows) - 1

    status, reason = "immature", "fewer_than_three_valid_stock_bars"
    actual_return = None
    direction = "unknown"
    span = 0
    sessions: list[date] | None = None
    if market_sessions is not None:
        parsed_sessions = []
        for session in market_sessions:
            try:
                parsed_sessions.append(date.fromisoformat(session))
            except (TypeError, ValueError):
                excluded["invalid_market_session_date"] += 1
        if parsed_sessions == sorted(set(parsed_sessions)):
            sessions = parsed_sessions
        else:
            excluded["calendar_sessions_unordered_or_duplicated"] += 1

    if not input_count:
        status, reason = "missing", "no_stored_post_anchor_bar_rows"
    elif not anchor_valid:
        status, reason = "invalid", "trusted_anchor_bar_missing_or_invalid"
    elif conflicted_days:
        status, reason = "invalid", "first_three_target_dates_have_conflicting_rows"
    elif not candidates:
        status, reason = "invalid", "no_valid_post_anchor_bar_rows"
    elif len(first_days) < 3 or len(selected) < 3:
        status, reason = "immature", "fewer_than_three_valid_stock_bars"
    elif sessions is None:
        status, reason = "immature", calendar_reason or "trusted_market_calendar_missing"
    else:
        selected = selected[:3]
        selected_dates = [date.fromisoformat(bar["trade_date"]) for bar in selected]
        last_day = selected_dates[-1]
        if not isinstance(calendar_ref, dict) or not _digest(calendar_ref.get("payload_sha256")):
            status, reason = "immature", "trusted_market_calendar_reference_missing"
        elif any(day not in sessions for day in selected_dates):
            status, reason = "invalid", "selected_bar_not_in_trusted_market_calendar"
        elif any(not (anchor_day <= day <= last_day) for day in sessions if day >= anchor_day):
            status, reason = "invalid", "calendar_scope_exceeds_label_window"
        else:
            span = sum(anchor_day < day <= last_day for day in sessions)
            if span < 1:
                status, reason = "invalid", "market_session_span_invalid"
            elif maturity_clock < _as_instant(selected[2]["collected_at"]):
                status, reason = "invalid", "maturity_precedes_third_bar_collection"
            else:
                actual_return = math.prod(1.0 + float(bar["pct_change"]) / 100.0 for bar in selected) - 1.0
                direction = "up" if actual_return > 0 else ("down" if actual_return < 0 else "flat")
                status, reason = "matured", "three_valid_bars_and_pit_calendar_verified"

    label_id = sha256_json({"snapshot_id": snapshot["snapshot_id"], "target_version": TARGET_VERSION})
    payload = {
        "schema_version": 1, "revision": revision, "label_id": label_id,
        "snapshot_id": snapshot["snapshot_id"], "target_version": TARGET_VERSION,
        "bar_dates": [bar["trade_date"] for bar in selected[:3]],
        "bar_sha256s": [bar["row_sha256"] for bar in selected[:3]],
        "actual_session_span": span, "return_value": actual_return,
        "direction": direction, "status": status,
        "matured_at": matured_at if status == "matured" else None,
        "missing_reason": None if status == "matured" else reason,
        "metadata": {
            "requested_stored_bar_rows": input_count,
            "valid_candidate_rows": len(candidates),
            "target_date_count": len(first_days),
            "selected_bar_count": len(selected[:3]),
            "excluded": dict(sorted(excluded.items())),
            "reason": reason,
            "return_basis": "compounded_vendor_pct_change",
            "source_id": anchor_bar["source_id"] if anchor_valid else None,
            "price_basis": anchor_bar["price_basis"] if anchor_valid else None,
            "adjustment_version": anchor_bar["adjustment_version"] if anchor_valid else None,
            "anchor_bar_date": anchor_bar["trade_date"] if anchor_valid else None,
            "anchor_bar_sha256": anchor_bar["row_sha256"] if anchor_valid else None,
            "anchor_bar_payload_sha256": anchor_metadata.get("_kg_ledger_payload_sha256") if anchor_valid else None,
            "future_bar_payload_sha256s": [((bar.get("metadata") or {}).get("_kg_ledger_payload_sha256")) for bar in selected[:3]],
            "market_calendar_ref": calendar_ref,
        },
    }
    return validate_record("label_event", payload)
