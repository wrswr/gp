"""Strict point-in-time verification of consecutive limit-up sessions.

A simple sequence of rising closes is not evidence of limit-up boards. This
helper accepts only source-backed raw bars with an applicable verified limit
price or an authoritative per-session limit-up marker, and returns unknown
when the expected exchange-session window or receipt times are incomplete.
"""
from __future__ import annotations

from datetime import date, datetime
import math
from typing import Any, Mapping
from zoneinfo import ZoneInfo


def _aware_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _number(value: Any) -> float | None:
    try:
        if value in (None, "") or isinstance(value, bool):
            return None
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def verify_limit_up_streak_evidence(evidence: Any) -> dict[str, Any]:
    """Return a verified trailing board streak or an explicit unknown state."""
    unknown = {"status": "unknown", "streak_count": None, "event_dates": [],
               "reason_code": "limit_up_evidence_incomplete"}
    if not isinstance(evidence, Mapping):
        return {**unknown, "reason_code": "limit_up_evidence_missing"}
    cutoff = _aware_datetime(evidence.get("decision_cutoff_at"))
    anchor = evidence.get("anchor_date")
    security_code = "".join(ch for ch in str(evidence.get("security_code") or "") if ch.isdigit())
    dates_raw = evidence.get("expected_trade_dates")
    calendar_days_raw = evidence.get("calendar_open_dates")
    calendar_ref = evidence.get("calendar_reference")
    records = evidence.get("records")
    if (cutoff is None or not isinstance(anchor, str) or len(security_code) != 6
            or not isinstance(dates_raw, list) or not dates_raw
            or not isinstance(calendar_days_raw, list) or not isinstance(calendar_ref, Mapping)
            or not isinstance(records, list)):
        return {**unknown, "reason_code": "limit_up_pit_window_missing"}
    try:
        dates = [date.fromisoformat(str(item)).isoformat() for item in dates_raw]
        calendar_days = [date.fromisoformat(str(item)).isoformat() for item in calendar_days_raw]
        anchor_day = date.fromisoformat(anchor).isoformat()
    except (TypeError, ValueError):
        return {**unknown, "reason_code": "limit_up_session_dates_invalid"}
    cutoff_local = cutoff.astimezone(ZoneInfo("Asia/Shanghai"))
    if (cutoff_local.date().isoformat() == anchor_day
            and cutoff_local.strftime("%H:%M:%S") < "15:05:00"):
        return {**unknown, "reason_code": "limit_up_anchor_not_completed_at_cutoff"}
    required_calendar_fields = ("source", "version", "covered_from", "covered_through")
    if (any(not str(calendar_ref.get(key) or "").strip() for key in required_calendar_fields)
            or calendar_ref.get("complete") is not True
            or calendar_ref.get("covered_through") != anchor_day):
        return {**unknown, "reason_code": "limit_up_official_calendar_unverified"}
    if (dates != sorted(set(dates)) or calendar_days != sorted(set(calendar_days))
            or dates[-1] != anchor_day or dates != calendar_days[-len(dates):]):
        return {**unknown, "reason_code": "limit_up_session_window_not_contiguous"}
    by_day: dict[str, list[Mapping[str, Any]]] = {}
    for row in records:
        if not isinstance(row, Mapping):
            return {**unknown, "reason_code": "limit_up_record_invalid"}
        try:
            day = date.fromisoformat(str(row.get("trade_date") or "")[:10]).isoformat()
        except ValueError:
            return {**unknown, "reason_code": "limit_up_record_date_invalid"}
        by_day.setdefault(day, []).append(row)
    if set(by_day) != set(dates):
        return {**unknown, "reason_code": "limit_up_session_missing_or_duplicated"}
    states: list[tuple[str, bool]] = []
    for day in dates:
        day_rows = by_day.get(day) or []
        if len(day_rows) != 1:
            return {**unknown, "reason_code": "limit_up_session_missing_or_duplicated"}
        row = day_rows[0]
        row_code = "".join(ch for ch in str(row.get("code") or row.get("ts_code") or "") if ch.isdigit())
        if len(row_code) != 6 or row_code != security_code:
            return {**unknown, "reason_code": "limit_up_instrument_mismatch"}
        source = str(row.get("source_id") or "").strip()
        received = _aware_datetime(row.get("received_at"))
        if (not source or row.get("adjustment_mode") != "raw"
                or row.get("basis_reference_status") != "known"
                or row.get("basis_reference") != "unadjusted"):
            return {**unknown, "reason_code": "limit_up_raw_source_unverified"}
        if received is None or received > cutoff:
            return {**unknown, "reason_code": "limit_up_received_after_cutoff_or_unknown"}
        if row.get("status") not in {"observed", "available", "verified"}:
            return {**unknown, "reason_code": "limit_up_bar_status_unverified"}
        if row.get("suspended") is True or row.get("no_price_limit") is True:
            states.append((day, False))
            continue
        if row.get("suspended") not in {False, None} or row.get("no_price_limit") not in {False, None}:
            return {**unknown, "reason_code": "limit_up_session_rule_unknown"}

        marker = row.get("official_is_limit_up")
        marker_source = str(row.get("official_limit_up_source") or "").strip()
        rule_verified = row.get("limit_rule_status") == "verified"
        close = _number(row.get("close"))
        if close is None or close <= 0:
            return {**unknown, "reason_code": "limit_up_raw_close_unverified"}
        if isinstance(marker, bool) and marker_source and rule_verified:
            is_limit_up = marker
        else:
            upper = _number(row.get("upper_limit_price"))
            price_source = str(row.get("upper_limit_source") or "").strip()
            tick = _number(row.get("price_tick"))
            if (close is None or upper is None or tick is None or tick <= 0
                    or not price_source or not rule_verified):
                return {**unknown, "reason_code": "limit_up_price_or_rule_unverified"}
            is_limit_up = abs(close - upper) <= tick / 2.0 + 1e-9
        states.append((day, is_limit_up))

    count = 0
    event_dates: list[str] = []
    for day, is_limit_up in reversed(states):
        if not is_limit_up:
            break
        count += 1
        event_dates.append(day)
    event_dates.reverse()
    return {
        "status": "available", "streak_count": count, "event_dates": event_dates,
        "anchor_date": anchor_day, "decision_cutoff_at": cutoff.isoformat(),
        "reason_code": None,
    }
