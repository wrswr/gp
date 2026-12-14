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


def _read_verified_qfq_observation(*, code: str, start: str, end: str,
                                   prior_rejection: str | None = None) -> dict[str, Any]:
    """Read one existing, source-bound QFQ stream without fetching or writing.

    The EOD market-data service and this first-screen history reader use
    different tables. The market-data service can read immutable terminal
    observations, so use it as a read-only fallback when the legacy exact-range
    table has no QFQ range. Never accept an adjustment anchor after the requested
    as-of date.
    """
    try:
        from data_store.daily_market_data_service import get_daily
        frame, metadata = get_daily(
            code,
            start,
            end,
            purpose="historical_research",
            allow_fetch=False,
            as_of=f"{end}T23:59:59+08:00",
            required_adjustment_mode="qfq",
            allow_partial=True,
        )
    except Exception as exc:  # noqa: BLE001 - preserve a stable local-history contract
        result = _blocked(
            "historical_qfq_range_missing",
            requested_start=start,
            requested_end=end,
        )
        result["source_contract"]["read_error"] = f"{type(exc).__name__}: {exc}"
        if prior_rejection:
            result["source_contract"]["legacy_range_rejection"] = prior_rejection
        return result

    adjustment = metadata.get("adjustment_contract") or {}
    parameters = adjustment.get("parameters") or {}
    anchor = str(parameters.get("adjustment_anchor_date") or "")[:10]
    source_id = str(metadata.get("source") or adjustment.get("source") or "")
    if (adjustment.get("adjustment_mode") != "qfq"
            or adjustment.get("basis_reference_status") != "known"
            or not anchor):
        return _blocked(
            "historical_qfq_contract_unverified",
            requested_start=start,
            requested_end=end,
        )
    if anchor > end:
        result = _blocked(
            "historical_qfq_anchor_after_asof",
            requested_start=start,
            requested_end=end,
        )
        result["source_contract"].update({
            "source_id": source_id,
            "adjustment_basis": "qfq",
            "adjustment_anchor_date": anchor,
            "requested_as_of": end,
        })
        return result
    if frame is None or frame.empty:
        return _blocked(
            "historical_qfq_observations_empty",
            requested_start=start,
            requested_end=end,
        )

    stamps = pd.to_datetime(frame["timestamps"], errors="coerce")
    frame = frame.loc[stamps.notna() & (stamps <= pd.Timestamp(f"{end} 23:59:59"))].copy()
    frame["timestamps"] = pd.to_datetime(frame["timestamps"], errors="coerce")
    frame = frame.sort_values("timestamps").drop_duplicates("timestamps", keep="last")
    rows = frame.to_dict(orient="records")
    for row in rows:
        timestamp = row.pop("timestamps", None)
        row["date"] = timestamp.strftime("%Y-%m-%d") if hasattr(timestamp, "strftime") else str(timestamp)[:10]

    coverage_complete = (
        metadata.get("coverage_status") == "complete"
        and int(metadata.get("missing_session_count") or 0) == 0
        and not metadata.get("unresolved_ranges")
    )
    try:
        from data_store.source_rights_gate import check_source_rights

        decision = check_source_rights(
            source_id,
            "ohlcv",
            "historical_research",
            frequency="1d",
            requested_source_contract_version=(
                "tdx-advanced-export-v7.73"
                if source_id == "tongdaxin_terminal" else None
            ),
        )
        rights_allowed = bool(decision.allowed)
        rights_reason = decision.reason_code
        rights_evidence = decision.evidence_ref
    except Exception as exc:  # noqa: BLE001
        rights_allowed = False
        rights_reason = f"source_rights_check_failed:{type(exc).__name__}"
        rights_evidence = None

    eligible = coverage_complete and rights_allowed
    reason = None
    if not rights_allowed:
        reason = rights_reason
    elif not coverage_complete:
        reason = "historical_qfq_coverage_incomplete"
    batch_refs = adjustment.get("_observation_batches") or []
    recorded_at = max(
        (str(item.get("received_at") or "") for item in batch_refs),
        default=None,
    )
    last_date = rows[-1].get("date") if rows else None
    calendar = {
        "status": "complete" if metadata.get("calendar_coverage_known") and coverage_complete else "partial_or_unknown",
        "source": "trade_calendar_and_security_daily_status",
        "scheduled_session_count": metadata.get("scheduled_session_count"),
        "expected_session_count": metadata.get("expected_session_count"),
        "suspended_session_count": metadata.get("suspended_session_count"),
        "suspended_sessions": metadata.get("suspended_sessions") or [],
        "missing_session_count": metadata.get("missing_session_count"),
        "missing_sessions": metadata.get("missing_sessions") or [],
    }
    source_contract = {
        "eligible": eligible,
        "reason": reason,
        "source_id": source_id,
        "provider": adjustment.get("provider"),
        "adjustment_basis": "qfq",
        "adjustment_contract": adjustment,
        "adjustment_anchor_date": anchor,
        "rights_evidence_ref": rights_evidence,
        "rights_check": rights_reason,
        "observation_batches": batch_refs,
        "coverage_status": metadata.get("coverage_status"),
        "legacy_range_rejection": prior_rejection,
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "ready" if eligible else "not_confirmed",
        "read_only": True,
        "requested_start": start,
        "requested_end": end,
        "row_count": len(rows),
        "source_id": source_id or None,
        "adjustment_basis": "qfq",
        "coverage_status": metadata.get("coverage_status"),
        "recorded_at": recorded_at,
        "data_as_of": last_date,
        "source_contract": source_contract,
        "calendar": calendar,
        "formal_usable_for_prediction": eligible,
        "reason_codes": [] if eligible else [str(reason or "historical_qfq_not_confirmed")],
        "records": rows,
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
    prior_rejection = None
    with readonly_conn() as conn:
        if conn is None:
            return _blocked("historical_local_database_missing", requested_start=start, requested_end=end)
        try:
            persisted = _load_exact_range(conn, normalized, start, end)
        except Exception:
            persisted = None
            prior_rejection = "historical_local_schema_or_query_invalid"
        if persisted:
            basis = str(persisted.get("adjustment_basis") or "unknown").strip().lower()
            if basis != "qfq":
                prior_rejection = f"legacy_adjustment_basis_not_qfq:{basis}"
                persisted = None
            else:
                frame = persisted.get("frame")
                if frame is None or frame.empty:
                    prior_rejection = "historical_local_observations_empty"
                    persisted = None
                else:
                    contract = _source_contract(
                        conn, str(persisted["source_id"]), normalized, start, end, basis,
                    )
                    if contract.get("eligible") is True:
                        calendar = _calendar_observation(conn, start, end)
                        rows = frame.to_dict(orient="records")
                        for row in rows:
                            timestamp = row.pop("timestamps", None)
                            row["date"] = timestamp.strftime("%Y-%m-%d") if hasattr(timestamp, "strftime") else str(timestamp)[:10]
                        data_as_of = rows[-1].get("date") if rows else None
                        return {
                            "schema_version": SCHEMA_VERSION,
                            "status": "ready",
                            "read_only": True,
                            "requested_start": start,
                            "requested_end": end,
                            "row_count": len(rows),
                            "source_id": persisted.get("source_id"),
                            "adjustment_basis": "qfq",
                            "coverage_status": persisted.get("coverage_status"),
                            "recorded_at": persisted.get("recorded_at"),
                            "data_as_of": data_as_of,
                            "source_contract": contract,
                            "calendar": calendar,
                            "formal_usable_for_prediction": True,
                            "reason_codes": [],
                            "records": rows,
                        }
                    prior_rejection = str(contract.get("reason") or "legacy_qfq_contract_unverified")

    return _read_verified_qfq_observation(
        code=normalized,
        start=start,
        end=end,
        prior_rejection=prior_rejection,
    )


__all__ = ["DEFAULT_LOOKBACK_DAYS", "SCHEMA_VERSION", "read_local_history"]
