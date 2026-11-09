"""Deterministic, descriptive price-window summaries for research snapshots.

The summaries expose what is present in the PIT input rows. They never imply
complete listing-to-date or exchange-calendar coverage without evidence.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from itertools import chain
import math
from typing import Any

from .contracts import ContractError, _parse_time, sha256_json
from .store import KnowledgeGraphStore


def _summarize(
    rows: list[dict[str, Any]], *, requested: int | None,
    window_start: date | None, window_end: date, reasons: Counter[str],
    expected_sessions: list[str] | None = None,
    observed_sessions: set[str] | None = None,
    calendar_ref: dict[str, Any] | None = None,
    calendar_reason: str | None = None,
) -> dict[str, Any]:
    coverage = _coverage_summary(
        expected_sessions=expected_sessions, observed_sessions=observed_sessions,
        calendar_ref=calendar_ref, calendar_reason=calendar_reason,
    )
    if not rows:
        return {
            "status": "unknown", **coverage, "requested_bars": requested,
            "bar_count": 0, "start_date": None, "end_date": None,
            "return_from_first_close": None, "max_drawdown": None,
            "realized_volatility": None, "mean_intraday_range": None,
            "source_ids": [], "price_basis": None, "adjustment_versions": [],
            "window_start": window_start.isoformat() if window_start else None,
            "window_end": window_end.isoformat(),
            "unknown_reasons": dict(sorted(reasons.items())) | coverage["coverage_reasons"] | ({} if reasons else {"no_eligible_bars": 1}),
        }
    rows = sorted(rows, key=lambda item: item["trade_date"])
    closes = [float(item["close"]) for item in rows]
    returns = [closes[index] / closes[index - 1] - 1.0 for index in range(1, len(closes)) if closes[index - 1] > 0]
    peak = closes[0]
    drawdowns = []
    for close in closes:
        peak = max(peak, close)
        drawdowns.append(close / peak - 1.0 if peak > 0 else 0.0)
    ranges = [
        (float(item["high"]) - float(item["low"])) / float(item.get("pre_close") or item["close"])
        for item in rows if float(item.get("pre_close") or item["close"]) > 0
    ]
    source_ids = sorted({str(item.get("source_id", "unknown")) for item in rows})
    bases = sorted({str(item.get("price_basis", "unknown")) for item in rows})
    adjustments = sorted({str(item.get("adjustment_version", "unknown")) for item in rows})
    expected_count = requested
    enough = expected_count is None or len(rows) >= expected_count
    unknown = dict(sorted(reasons.items()))
    unknown.update(coverage["coverage_reasons"])
    if not enough:
        unknown["fewer_than_requested_bars"] = 1
    if len(bases) != 1 or bases[0] == "unknown":
        unknown["mixed_or_unknown_price_basis"] = 1
    if len(adjustments) != 1 or adjustments[0] in {"unknown", "None"}:
        unknown["mixed_or_unknown_adjustment_version"] = 1
    compatible = len(bases) == 1 and bases[0] != "unknown" and len(adjustments) == 1 and adjustments[0] not in {"unknown", "None"}
    return {
        "status": "available" if compatible else "unknown",
        **coverage,
        "requested_bars": requested, "bar_count": len(rows),
        "start_date": rows[0]["trade_date"], "end_date": rows[-1]["trade_date"],
        "window_start": window_start.isoformat() if window_start else None,
        "window_end": window_end.isoformat(),
        "return_from_first_close": closes[-1] / closes[0] - 1.0 if closes[0] > 0 else None,
        "max_drawdown": min(drawdowns) if drawdowns else None,
        "realized_volatility": math.sqrt(sum(value * value for value in returns) / len(returns)) if returns else None,
        "mean_intraday_range": sum(ranges) / len(ranges) if ranges else None,
        "source_ids": source_ids, "price_basis": bases[0] if len(bases) == 1 else None,
        "adjustment_versions": adjustments, "unknown_reasons": unknown,
    }


def _coverage_summary(
    *, expected_sessions: list[str] | None, observed_sessions: set[str] | None,
    calendar_ref: dict[str, Any] | None, calendar_reason: str | None,
) -> dict[str, Any]:
    """Report completeness only when a trusted, point-in-time calendar is bound."""
    reasons: dict[str, int] = {}
    if not isinstance(calendar_ref, dict) or not isinstance(expected_sessions, list):
        reasons[calendar_reason or "trusted_exchange_calendar_unavailable"] = 1
        return {
            "coverage_status": "unknown", "expected_open_sessions": None,
            "observed_open_sessions": None, "missing_open_sessions": None,
            "missing_session_dates": [], "coverage_calendar_ref": None,
            "coverage_reasons": reasons,
        }
    if not expected_sessions or expected_sessions != sorted(set(expected_sessions)):
        reasons["trusted_calendar_has_no_valid_sessions_for_window"] = 1
        return {
            "coverage_status": "unknown", "expected_open_sessions": len(expected_sessions),
            "observed_open_sessions": 0, "missing_open_sessions": len(expected_sessions),
            "missing_session_dates": list(expected_sessions), "coverage_calendar_ref": calendar_ref,
            "coverage_reasons": reasons,
        }
    observed = observed_sessions if isinstance(observed_sessions, set) else set()
    missing = sorted(set(expected_sessions) - observed)
    return {
        "coverage_status": "complete" if not missing else "partial",
        "expected_open_sessions": len(expected_sessions),
        "observed_open_sessions": len(set(expected_sessions) & observed),
        "missing_open_sessions": len(missing), "missing_session_dates": missing,
        "coverage_calendar_ref": calendar_ref,
        "coverage_reasons": {"open_sessions_without_valid_bar_or_suspension_record": len(missing)} if missing else {},
    }


def build_time_window_summaries(
    store, input_refs: Any, *, instrument_id: str, anchor_at: str,
    calendar_resolver: Any = None,
) -> dict[str, Any]:
    """Summarize all locally stored PIT bars, not only the caller's short input list.

    ``_source_input_refs`` is consumed by the service and folded into the
    immutable snapshot input hash. It is removed before rendering metadata.
    """
    try:
        anchor = _parse_time(anchor_at, "anchor_at")
        anchor_day = anchor.date() if hasattr(anchor, "date") else anchor
    except (TypeError, ValueError):
        return {key: {"status": "unknown", "coverage_status": "unknown", "unknown_reasons": {"anchor_invalid": 1}} for key in ("long_term", "one_year", "twenty_trading_days")}
    rows = []
    coverage_rows_by_date: dict[str, dict[str, tuple[str, str]]] = {}
    excluded: Counter[str] = Counter()
    instrument_rows = []
    source_refs: dict[tuple[str, str, int], dict[str, Any]] = {}
    input_rows = input_refs if isinstance(input_refs, list) else []
    for ref in input_rows:
        if not isinstance(ref, dict):
            excluded["input_ref_invalid"] += 1
            continue
        if ref.get("record_type") not in {"bar", "instrument"}:
            continue
        record_id, revision = ref.get("record_id"), ref.get("revision")
        if not isinstance(record_id, str) or not record_id or isinstance(revision, bool) or not isinstance(revision, int):
            excluded["input_ref_identity_invalid"] += 1
            continue
        source_refs[(ref["record_type"], record_id, revision)] = ref

    # Resolve the latest append-only revision that had actually reached the
    # local ledger by the forecast anchor. Payload timestamps alone cannot
    # backdate a row imported later.
    try:
        anchor_clock = _parse_time(anchor_at, "anchor_at")
    except (TypeError, ValueError):
        anchor_clock = None
    latest_asof: dict[tuple[str, str], dict[str, Any]] = {}
    invalid_asof_keys: set[tuple[str, str]] = set()
    if anchor_clock is not None:
        iter_records = getattr(store, "iter_records", None)
        if callable(iter_records):
            relevant_records = chain(
                iter_records("instrument", record_id=instrument_id),
                iter_records(
                    "bar", instrument_id=instrument_id, frequency="1d",
                    trade_date_to=anchor_day.isoformat(),
                ),
            )
        else:
            # Compatibility for small test doubles; the production research
            # store uses the filtered streaming path above.
            relevant_records = chain(store.list_records("instrument"), store.list_records("bar"))
        for item in relevant_records:
            if not isinstance(item, dict):
                excluded["invalid_ledger_row"] += 1
                continue
            kind = item.get("record_type")
            if not isinstance(kind, str) or kind not in {"bar", "instrument"}:
                continue
            record_id = item.get("record_id")
            if not isinstance(record_id, str) or not record_id:
                excluded["ledger_identity_invalid"] += 1
                continue
            key = (kind, record_id)
            try:
                recorded_at = _parse_time(item.get("created_at"), "ledger_created_at")
            except (TypeError, ValueError):
                excluded["ledger_clock_invalid"] += 1
                # An unclocked revision cannot be proven to fall after the
                # anchor. Never fall back to an older row for this identity.
                invalid_asof_keys.add(key)
                latest_asof.pop(key, None)
                continue
            if recorded_at > anchor_clock:
                continue
            integrity_ok, integrity_reason = KnowledgeGraphStore.record_ledger_integrity(item)
            if not integrity_ok:
                excluded[f"ledger_row_invalid:{integrity_reason}"] += 1
                # A corrupt as-of revision makes the logical record unknown;
                # using an older revision would silently hide that conflict.
                invalid_asof_keys.add(key)
                latest_asof.pop(key, None)
                continue
            if key in invalid_asof_keys:
                continue
            prior = latest_asof.get(key)
            if prior is None or int(prior.get("revision", 0)) < int(item.get("revision", 0)):
                latest_asof[key] = item

    for item in latest_asof.values():
        kind = item["record_type"]
        payload = item["payload"]
        available, reason = KnowledgeGraphStore.record_pit_availability(item, anchor_at)
        if not available:
            excluded[f"record_pit_unavailable:{reason}"] += 1
            continue
        if kind == "instrument":
            if payload.get("instrument_id") == instrument_id:
                instrument_rows.append(payload)
                source_refs[(kind, item["record_id"], int(item["revision"]))] = {
                    "record_type": kind, "record_id": item["record_id"],
                    "revision": int(item["revision"]), "payload_sha256": item["payload_sha256"],
                }
            continue
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        if metadata.get("instrument_id") != instrument_id:
            continue
        if payload.get("frequency") != "1d":
            continue
        try:
            trade_day = date.fromisoformat(payload["trade_date"])
        except (KeyError, TypeError, ValueError):
            excluded["trade_date_invalid"] += 1
            continue
        if trade_day > anchor_day:
            continue
        source_refs[(kind, item["record_id"], int(item["revision"]))] = {
            "record_type": kind, "record_id": item["record_id"],
            "revision": int(item["revision"]), "payload_sha256": item["payload_sha256"],
        }
        if payload.get("trade_status") in {"traded", "suspended", "missing", "unknown"} and payload.get("quality_status") in {"valid", "invalid", "incomplete", "unknown"}:
            coverage_rows_by_date.setdefault(payload["trade_date"], {})[payload.get("row_sha256", item.get("payload_sha256", ""))] = (
                payload["trade_status"], payload["quality_status"],
            )
        if payload.get("quality_status") != "valid" or payload.get("trade_status") != "traded":
            excluded["not_valid_traded"] += 1
            continue
        rows.append(payload)
    by_date: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_date.setdefault(row["trade_date"], []).append(row)
    deduplicated = []
    for trade_date, group in sorted(by_date.items()):
        if len({row.get("row_sha256") for row in group}) != 1:
            excluded["same_date_conflicting_bars"] += len(group)
            continue
        deduplicated.append(group[0])
    instrument = max(instrument_rows, key=lambda item: int(item.get("revision", 0))) if instrument_rows else None
    listing_day = None
    delisting_day = None
    exchange = None
    if instrument:
        exchange = instrument.get("exchange") if isinstance(instrument.get("exchange"), str) else None
        try:
            listing_day = date.fromisoformat(instrument["listing_date"])
        except (KeyError, TypeError, ValueError):
            excluded["listing_date_unknown"] += 1
        if instrument.get("state") == "delisted":
            try:
                delisting_day = date.fromisoformat(instrument["delisting_date"])
            except (KeyError, TypeError, ValueError):
                excluded["delisting_date_unknown"] += 1
    window_end = min(anchor_day, delisting_day) if delisting_day is not None else anchor_day
    if listing_day is not None and listing_day > window_end:
        excluded["listing_date_after_window_end"] += 1
        listing_day = None
    year_start = window_end - timedelta(days=365)
    year_window_start = max(year_start, listing_day) if listing_day is not None else year_start
    year_rows = [row for row in deduplicated if year_window_start <= date.fromisoformat(row["trade_date"]) <= window_end]
    history_through_end = [row for row in deduplicated if date.fromisoformat(row["trade_date"]) <= window_end]
    twenty_rows = history_through_end[-20:]
    long_rows = [row for row in history_through_end if listing_day is None or date.fromisoformat(row["trade_date"]) >= listing_day]

    def coverage_for(start_day: date | None, end_day: date, *, last_n: int | None = None) -> tuple[list[str] | None, dict[str, Any] | None, str | None]:
        if not callable(calendar_resolver):
            return None, None, "trusted_exchange_calendar_resolver_unavailable"
        if not exchange:
            return None, None, "instrument_exchange_unknown_for_coverage"
        if start_day is None:
            return None, None, "coverage_window_start_unknown"
        if start_day > end_day:
            return None, None, "coverage_window_start_after_end"
        try:
            sessions, reference, reason = calendar_resolver(
                exchange=exchange, start_day=start_day, end_day=end_day, as_of=anchor_at,
            )
        except (ContractError, OSError, TypeError, ValueError):
            return None, None, "trusted_exchange_calendar_resolution_failed"
        if not isinstance(sessions, list) or not isinstance(reference, dict):
            return None, None, reason or "trusted_exchange_calendar_missing_or_incomplete"
        session_days = [day for day in sessions if isinstance(day, str) and start_day.isoformat() <= day <= end_day.isoformat()]
        if last_n is not None:
            if len(session_days) < last_n:
                return None, reference, "fewer_than_requested_verified_market_sessions"
            session_days = session_days[-last_n:]
        return session_days, reference, None

    def observed_for(expected: list[str] | None) -> set[str]:
        if not expected:
            return set()
        covered = set()
        for day in expected:
            rows_for_day = coverage_rows_by_date.get(day, {})
            states = set(rows_for_day.values())
            # Multiple distinct rows for one date remain ambiguous even when
            # their status flags match; unresolved duplicates are not coverage.
            if len(rows_for_day) == 1 and len(states) == 1:
                trade_status, quality_status = next(iter(states))
                if quality_status == "valid" and trade_status in {"traded", "suspended"}:
                    covered.add(day)
        return covered

    long_start = listing_day
    year_coverage_start = year_window_start
    twenty_calendar_start = max(window_end - timedelta(days=366), listing_day) if listing_day is not None else window_end - timedelta(days=366)
    long_sessions, long_calendar, long_calendar_reason = coverage_for(long_start, window_end)
    year_sessions, year_calendar, year_calendar_reason = coverage_for(year_coverage_start, window_end)
    twenty_sessions, twenty_calendar, twenty_calendar_reason = coverage_for(twenty_calendar_start, window_end, last_n=20)
    long_reasons = Counter(excluded)
    if listing_day is None:
        long_reasons["listing_date_missing"] += 1
    elif long_rows and date.fromisoformat(long_rows[0]["trade_date"]) > listing_day:
        long_reasons["archive_starts_after_listing"] += 1
    return {
        "long_term": _summarize(
            long_rows, requested=None, window_start=listing_day, window_end=window_end, reasons=long_reasons,
            expected_sessions=long_sessions, observed_sessions=observed_for(long_sessions),
            calendar_ref=long_calendar, calendar_reason=long_calendar_reason,
        ),
        "one_year": _summarize(
            year_rows, requested=None, window_start=year_window_start, window_end=window_end, reasons=excluded,
            expected_sessions=year_sessions, observed_sessions=observed_for(year_sessions),
            calendar_ref=year_calendar, calendar_reason=year_calendar_reason,
        ),
        "twenty_trading_days": _summarize(
            twenty_rows, requested=20, window_start=None, window_end=window_end, reasons=excluded,
            expected_sessions=twenty_sessions, observed_sessions=observed_for(twenty_sessions),
            calendar_ref=twenty_calendar, calendar_reason=twenty_calendar_reason,
        ),
        "_source_input_refs": [source_refs[key] for key in sorted(source_refs)] + [
            reference for reference in (long_calendar, year_calendar, twenty_calendar)
            if isinstance(reference, dict)
        ],
        "_source_input_refs_sha256": sha256_json(
            [source_refs[key] for key in sorted(source_refs)] + [
                reference for reference in (long_calendar, year_calendar, twenty_calendar)
                if isinstance(reference, dict)
            ]
        ),
    }
