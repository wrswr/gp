"""Read a bounded, exact persisted daily range for the first-screen contract.

This reader is deliberately local and read-only: it never fetches a provider,
merges overlapping ranges, or promotes unknown source rights into a usable
prediction input.  A range is displayable only when its persisted source
contract is currently verified; otherwise only provenance/coverage metadata is
returned and formal direction remains not confirmed.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from data_store.connection import get_conn
from data_store.market_data_repo import load_persisted_range
from data_store.source_contract_repo import validation_eligibility


SCHEMA_VERSION = "lumo-first-screen-local-history-v1"
CONTRACT_DATASET = "ohlcv_daily"
DEFAULT_LOOKBACK_DAYS = 120
MAX_LOOKBACK_DAYS = 2_000


def _blocked(reason: str, *, requested_start: str | None = None,
            requested_end: str | None = None) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "unavailable",
        "read_only": True,
        "requested_start": requested_start,
        "requested_end": requested_end,
        "row_count": 0,
        "source_id": None,
        "adjustment_basis": None,
        "data_as_of": None,
        "source_contract": {"eligible": False, "reason": reason},
        "formal_usable_for_prediction": False,
        "reason_codes": [reason],
        "records": None,
    }


def _parse_day(value: str | None) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _window(*, as_of: str | None, requested_start: str | None,
            requested_end: str | None, lookback_days: int) -> tuple[date, date] | None:
    end = _parse_day(requested_end) or _parse_day(as_of)
    start = _parse_day(requested_start)
    if end is None:
        return None
    try:
        span = int(lookback_days)
    except (TypeError, ValueError, OverflowError):
        return None
    if span < 1 or span > MAX_LOOKBACK_DAYS:
        return None
    if start is None:
        start = end - timedelta(days=span)
    if start > end:
        return None
    return start, end


def _source_contract(source_id: str, code: str, start: str, end: str,
                     adjustment_basis: str | None) -> dict[str, Any]:
    conn = get_conn()
    versions = [
        row[0]
        for row in conn.execute(
            """SELECT DISTINCT source_contract_version
                 FROM market_data_observation
                WHERE dataset='ohlcv' AND instrument=? AND frequency='1d'
                  AND source_id=? AND event_at >= ? AND event_at <= ?
                ORDER BY source_contract_version""",
            (code, source_id, f"{start} 00:00:00", f"{end} 23:59:59"),
        ).fetchall()
        if row[0]
    ]
    if not versions:
        return {"eligible": False, "reason": "observation_contract_version_missing"}
    results = [
        validation_eligibility(
            conn,
            source_id=source_id,
            dataset=CONTRACT_DATASET,
            contract_version=str(version),
        )
        for version in versions
    ]
    eligible = next((item for item in results if item.get("eligible") is True), None)
    if eligible is not None:
        contract_basis = str(eligible.get("adjustment_basis") or "unknown")
        if contract_basis not in {str(adjustment_basis or "unknown"), "unknown"}:
            return {
                **eligible,
                "eligible": False,
                "reason": "source_contract_adjustment_basis_mismatch",
            }
        return eligible
    # Preserve the most specific failure rather than hiding an unknown/expired
    # contract behind a generic status.
    return results[0]


def read_local_history(*, code: str, as_of: str | None = None,
                       requested_start: str | None = None,
                       requested_end: str | None = None,
                       lookback_days: int = DEFAULT_LOOKBACK_DAYS) -> dict[str, Any]:
    """Read one exact local range without contacting or mutating a provider."""
    normalized = str(code or "").strip().zfill(6)
    if len(normalized) != 6 or not normalized.isdigit():
        return _blocked("stock_code_invalid")
    window = _window(
        as_of=as_of,
        requested_start=requested_start,
        requested_end=requested_end,
        lookback_days=lookback_days,
    )
    if window is None:
        return _blocked("historical_asof_or_range_invalid")
    start_day, end_day = window
    start = start_day.isoformat()
    end = end_day.isoformat()
    persisted = load_persisted_range(normalized, "1d", start, end, None)
    if not persisted:
        return _blocked("historical_local_range_missing", requested_start=start, requested_end=end)
    frame = persisted.get("frame")
    if frame is None or frame.empty:
        return _blocked("historical_local_observations_empty", requested_start=start, requested_end=end)
    contract = _source_contract(
        str(persisted["source_id"]), normalized, start, end,
        str(persisted.get("adjustment_basis") or "unknown"),
    )
    rows = frame.to_dict(orient="records")
    for row in rows:
        timestamp = row.pop("timestamps", None)
        row["date"] = timestamp.strftime("%Y-%m-%d") if hasattr(timestamp, "strftime") else str(timestamp)[:10]
    data_as_of = rows[-1].get("date") if rows else None
    eligible = contract.get("eligible") is True
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "ready" if eligible else "not_confirmed",
        "read_only": True,
        "requested_start": start,
        "requested_end": end,
        "row_count": len(rows),
        "source_id": persisted.get("source_id"),
        "adjustment_basis": persisted.get("adjustment_basis"),
        "coverage_status": persisted.get("coverage_status"),
        "recorded_at": persisted.get("recorded_at"),
        "data_as_of": data_as_of,
        "source_contract": contract,
        "formal_usable_for_prediction": eligible,
        "reason_codes": [] if eligible else [str(contract.get("reason") or "source_contract_unverified")],
        # Historical price observation remains visible for diagnosis, but the
        # explicit flag keeps unverified rows out of formal prediction inputs.
        "records": rows,
    }


__all__ = ["DEFAULT_LOOKBACK_DAYS", "SCHEMA_VERSION", "read_local_history"]
