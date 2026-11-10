"""Read a bounded, exact persisted daily range for the first-screen contract.

This reader is deliberately local and read-only: it never fetches a provider,
merges overlapping ranges, or promotes unknown source rights into a usable
prediction input.  A range is displayable only when its persisted source
contract is currently verified; otherwise only provenance/coverage metadata is
returned and formal direction remains not confirmed.
"""
from __future__ import annotations

from datetime import date, timedelta
import hashlib
import json
from typing import Any

import pandas as pd

from data_store.connection import readonly_conn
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


def _load_exact_range(conn, code: str, start: str, end: str) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT request_id, source_id, adjustment_basis, coverage_status,
                  row_count, recorded_at
             FROM market_data_fetch_range
            WHERE dataset='ohlcv' AND instrument=? AND frequency='1d'
              AND requested_start=? AND requested_end=?
              AND coverage_status='provider_returned'
            ORDER BY recorded_at DESC LIMIT 1""",
        (code, start, end),
    ).fetchone()
    if not row:
        return None
    observations = conn.execute(
        """SELECT event_at AS timestamps, open, high, low, close, volume, amount
             FROM market_data_observation
            WHERE dataset='ohlcv' AND instrument=? AND frequency='1d'
              AND source_id=? AND adjustment_basis=?
              AND event_at >= ? AND event_at <= ?
            ORDER BY event_at""",
        (code, row["source_id"], row["adjustment_basis"],
         f"{start} 00:00:00", f"{end} 23:59:59"),
    ).fetchall()
    frame = pd.DataFrame([dict(item) for item in observations])
    if not frame.empty:
        frame["timestamps"] = pd.to_datetime(frame["timestamps"], errors="coerce")
    return {
        "request_id": row["request_id"],
        "source_id": row["source_id"],
        "adjustment_basis": row["adjustment_basis"],
        "coverage_status": row["coverage_status"],
        "recorded_at": row["recorded_at"],
        "frame": frame,
    }


def _source_contract(conn, source_id: str, code: str, start: str, end: str,
                     adjustment_basis: str | None) -> dict[str, Any]:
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


def _calendar_observation(conn, start: str, end: str) -> dict[str, Any]:
    """Return observed local calendar rows without promoting them to verified."""
    try:
        rows = conn.execute(
            """SELECT cal_date, is_open
                 FROM trade_calendar
                WHERE cal_date >= ? AND cal_date <= ?
                ORDER BY cal_date""",
            (start.replace("-", ""), end.replace("-", "")),
        ).fetchall()
    except Exception:
        return {
            "status": "unknown",
            "reason": "calendar_table_unavailable",
            "calendar_sha256": None,
            "session_dates": [],
        }
    observed = []
    for row in rows:
        raw_day = str(row[0] or "").strip()
        try:
            normalized_day = date.fromisoformat(raw_day).isoformat()
        except ValueError:
            try:
                normalized_day = date.fromisoformat(
                    f"{raw_day[:4]}-{raw_day[4:6]}-{raw_day[6:8]}"
                ).isoformat()
            except (ValueError, IndexError):
                continue
        observed.append({
            "date": normalized_day,
            "is_open": int(row[1]) if row[1] is not None else None,
        })
    canonical = json.dumps(observed, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return {
        "status": "observed_unverified" if observed else "unknown",
        "reason": "calendar_source_contract_missing" if observed else "calendar_rows_missing",
        "calendar_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest() if observed else None,
        "session_dates": [item["date"] for item in observed if item["is_open"] == 1],
        "observed_rows": observed,
        "formal_usable_for_prediction": False,
    }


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
    with readonly_conn() as conn:
        if conn is None:
            return _blocked("historical_local_database_missing", requested_start=start, requested_end=end)
        try:
            persisted = _load_exact_range(conn, normalized, start, end)
        except Exception:
            return _blocked("historical_local_schema_or_query_invalid", requested_start=start, requested_end=end)
        if not persisted:
            return _blocked("historical_local_range_missing", requested_start=start, requested_end=end)
        frame = persisted.get("frame")
        if frame is None or frame.empty:
            return _blocked("historical_local_observations_empty", requested_start=start, requested_end=end)
        contract = _source_contract(
            conn, str(persisted["source_id"]), normalized, start, end,
            str(persisted.get("adjustment_basis") or "unknown"),
        )
        calendar = _calendar_observation(conn, start, end)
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
        "calendar": calendar,
        "formal_usable_for_prediction": eligible,
        "reason_codes": [] if eligible else [str(contract.get("reason") or "source_contract_unverified")],
        # Historical price observation remains visible for diagnosis, but the
        # explicit flag keeps unverified rows out of formal prediction inputs.
        "records": rows,
    }


__all__ = ["DEFAULT_LOOKBACK_DAYS", "SCHEMA_VERSION", "read_local_history"]
