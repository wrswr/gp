"""Explicit provider capability/permission records used by data quality gates."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone


def _aware_instant(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def upsert_contract(conn: sqlite3.Connection, *, source_id: str, dataset: str,
                    contract_version: str, capability_status: str = "unverified",
                    permission_status: str = "unverified",
                    event_time_semantics: str = "unknown",
                    receipt_time_semantics: str = "system_observed_only",
                    adjustment_basis: str = "unknown",
                    evidence_ref: str | None = None,
                    limitations: list[str] | None = None,
                    checked_at: str | None = None,
                    valid_until: str | None = None) -> None:
    """Store an audited contract; no default promotes an unverified source."""
    if not source_id or not dataset or not contract_version:
        raise ValueError("source_id, dataset and contract_version are required")
    recorded_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        """INSERT INTO data_source_contract
           (source_id, dataset, contract_version, capability_status, permission_status,
            event_time_semantics, receipt_time_semantics, adjustment_basis,
            evidence_ref, limitations_json, checked_at, recorded_at, valid_until)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(source_id, dataset, contract_version) DO UPDATE SET
             capability_status=excluded.capability_status,
             permission_status=excluded.permission_status,
             event_time_semantics=excluded.event_time_semantics,
             receipt_time_semantics=excluded.receipt_time_semantics,
             adjustment_basis=excluded.adjustment_basis,
             evidence_ref=excluded.evidence_ref,
             limitations_json=excluded.limitations_json,
             checked_at=excluded.checked_at,
             recorded_at=excluded.recorded_at,
             valid_until=excluded.valid_until""",
        (source_id, dataset, contract_version, capability_status, permission_status,
         event_time_semantics, receipt_time_semantics, adjustment_basis, evidence_ref,
         json.dumps(limitations or [], ensure_ascii=False, separators=(",", ":")),
         checked_at, recorded_at, valid_until),
    )


def validation_eligibility(conn: sqlite3.Connection, *, source_id: str,
                           dataset: str, contract_version: str) -> dict:
    """Fail closed for confirmation evaluation unless both rights and capability are verified."""
    row = conn.execute(
        """SELECT capability_status, permission_status, evidence_ref, limitations_json,
                  event_time_semantics, receipt_time_semantics, adjustment_basis,
                  checked_at, contract_version, valid_until
           FROM data_source_contract
           WHERE source_id=? AND dataset=? AND contract_version=?""",
        (source_id, dataset, contract_version),
    ).fetchone()
    if not row:
        return {"eligible": False, "reason": "source_contract_missing"}
    now = datetime.now(timezone.utc)
    checked_at = _aware_instant(row[7])
    valid_until = _aware_instant(row[9])
    eligible = (
        row[0] == "available" and row[1] == "verified" and bool(row[2])
        and checked_at is not None and checked_at <= now
        and valid_until is not None and valid_until >= now
    )
    if eligible:
        reason = "verified"
    elif row[0] != "available" or row[1] != "verified" or not row[2]:
        reason = "source_or_permission_unverified"
    elif checked_at is None or checked_at > now:
        reason = "source_contract_check_time_invalid"
    elif valid_until is None:
        reason = "source_contract_validity_window_missing"
    else:
        reason = "source_contract_expired"
    return {
        "eligible": eligible,
        "reason": reason,
        "capability_status": row[0],
        "permission_status": row[1],
        "limitations": json.loads(row[3] or "[]"),
        "event_time_semantics": row[4],
        "receipt_time_semantics": row[5],
        "adjustment_basis": row[6],
        "checked_at": row[7],
        "contract_version": row[8],
        "valid_until": row[9],
    }
