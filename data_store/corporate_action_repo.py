"""Append-only, account-local corporate-action observations.

The repository stores raw-source references and explicitly incomplete coverage.
It does not drive production scoring or infer that a missing response means no
pledge/reduction event occurred.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Iterable

from data_store.connection import get_conn

_DATASETS = {"pledge_detail", "stk_holdertrade"}
_STATUSES = {
    "observed", "verified_empty", "partial", "not_covered",
    "unavailable", "unverified", "invalid", "stale",
}
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class CorporateActionObservationConflict(ValueError):
    """A replay key was presented with different source content."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _code(value: Any) -> str:
    text = str(value or "").strip().upper().split(".", 1)[0]
    if not re.fullmatch(r"\d{6}", text):
        raise ValueError("corporate_action_code_invalid")
    return text


def _aware_iso(value: Any) -> str:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("corporate_action_received_at_invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("corporate_action_received_at_timezone_missing")
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def append_snapshot(
    *, code: str,
    dataset: str,
    source_id: str,
    source_contract_version: str,
    received_at: str,
    data_status: str,
    coverage_complete: bool,
    rows: Iterable[dict[str, Any]] = (),
    window_start: str | None = None,
    window_end: str | None = None,
    reason_code: str | None = None,
    source_payload: Any = None,
    source_payload_sha256: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Atomically append one observation and its normalized event rows.

    `verified_empty` is accepted only with an explicit complete-coverage flag.
    The default is deliberately `unverified`; a transport response alone is
    not enough to assert there were no events.
    """
    code6 = _code(code)
    dataset_key = str(dataset or "").strip()
    status = str(data_status or "").strip()
    if dataset_key not in _DATASETS:
        raise ValueError("corporate_action_dataset_invalid")
    if status not in _STATUSES:
        raise ValueError("corporate_action_data_status_invalid")
    if not str(source_id or "").strip() or not str(source_contract_version or "").strip():
        raise ValueError("corporate_action_source_contract_missing")
    received = _aware_iso(received_at)
    event_rows = [dict(row) for row in rows]
    if status == "verified_empty" and (not coverage_complete or event_rows):
        raise ValueError("verified_empty_requires_complete_zero_row_coverage")
    if status == "observed" and not event_rows:
        raise ValueError("observed_requires_event_rows")
    if status == "not_covered" and (coverage_complete or event_rows):
        raise ValueError("not_covered_cannot_claim_complete_events")
    if source_payload_sha256 is not None:
        payload_hash = str(source_payload_sha256).strip().lower()
        if not _HASH_RE.fullmatch(payload_hash):
            raise ValueError("corporate_action_source_payload_hash_invalid")
    else:
        payload_hash = _sha256(source_payload if source_payload is not None else event_rows)

    normalized_events = []
    for row in event_rows:
        if _code(row.get("code", code6)) != code6:
            raise ValueError("corporate_action_event_code_mismatch")
        if str(row.get("dataset") or dataset_key) != dataset_key:
            raise ValueError("corporate_action_event_dataset_mismatch")
        event_kind = str(row.get("event_kind") or "").strip()
        if not event_kind:
            raise ValueError("corporate_action_event_kind_missing")
        event_date = row.get("event_date")
        if event_date is not None:
            try:
                event_date = datetime.fromisoformat(str(event_date)).date().isoformat()
            except (TypeError, ValueError) as exc:
                raise ValueError("corporate_action_event_date_invalid") from exc
        quantity_value = row.get("quantity_value")
        ratio_value = row.get("ratio_value")
        for field_name, value in (("quantity_value", quantity_value), ("ratio_value", ratio_value)):
            if value is not None:
                try:
                    number = float(value)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(f"corporate_action_{field_name}_invalid") from exc
                if not math.isfinite(number):
                    raise ValueError(f"corporate_action_{field_name}_invalid")
        quantity_unit = str(row.get("quantity_unit") or "unverified").strip()
        ratio_unit = str(row.get("ratio_unit") or "unverified").strip()
        event_payload = dict(row.get("raw_payload") or row)
        normalized_events.append({
            "code": code6,
            "dataset": dataset_key,
            "event_kind": event_kind,
            "event_date": event_date,
            "source_record_id": row.get("source_record_id"),
            "quantity_value": float(quantity_value) if quantity_value is not None else None,
            "quantity_unit": quantity_unit,
            "ratio_value": float(ratio_value) if ratio_value is not None else None,
            "ratio_unit": ratio_unit,
            "raw_payload_json": _canonical(event_payload),
        })

    identity = {
        "code": code6, "dataset": dataset_key, "source_id": source_id,
        "source_contract_version": source_contract_version,
        "window_start": window_start, "window_end": window_end,
        "received_at": received,
    }
    observation_id = _sha256(identity)
    manifest = {
        **identity,
        "payload_sha256": payload_hash,
        "data_status": status,
        "coverage_complete": bool(coverage_complete),
        "source_row_count": len(event_rows),
        "reason_code": reason_code,
    }
    database = conn if conn is not None else get_conn()
    database.execute("BEGIN IMMEDIATE")
    try:
        existing = database.execute(
            "SELECT payload_sha256,manifest_json FROM corporate_action_observation WHERE observation_id=?",
            (observation_id,),
        ).fetchone()
        if existing:
            if existing[0] != payload_hash or existing[1] != _canonical(manifest):
                raise CorporateActionObservationConflict("corporate_action_observation_replay_conflict")
            database.execute("COMMIT")
            return {"status": "duplicate", "observation_id": observation_id, "event_count": len(event_rows)}

        database.execute(
            """INSERT INTO corporate_action_observation
               (observation_id,code,dataset,source_id,source_contract_version,window_start,window_end,
                received_at,data_status,coverage_complete,source_row_count,payload_sha256,reason_code,manifest_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (observation_id, code6, dataset_key, source_id, source_contract_version,
             window_start, window_end, received, status, int(bool(coverage_complete)),
             len(event_rows), payload_hash, reason_code, _canonical(manifest)),
        )
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        for event in normalized_events:
            event_hash = _sha256({"observation_id": observation_id, **event})
            database.execute(
                """INSERT INTO corporate_action_event
                   (event_sha256,observation_id,code,dataset,event_kind,event_date,source_record_id,
                    quantity_value,quantity_unit,ratio_value,ratio_unit,raw_payload_json,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (event_hash, observation_id, code6, dataset_key, event["event_kind"],
                 event["event_date"], event["source_record_id"], event["quantity_value"],
                 event["quantity_unit"], event["ratio_value"], event["ratio_unit"],
                 event["raw_payload_json"], now),
            )
        database.execute("COMMIT")
    except Exception:
        if database.in_transaction:
            database.execute("ROLLBACK")
        raise
    return {"status": status, "observation_id": observation_id, "event_count": len(event_rows)}


def read_latest_observation(code: str, dataset: str, *, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    code6 = _code(code)
    if dataset not in _DATASETS:
        raise ValueError("corporate_action_dataset_invalid")
    database = conn if conn is not None else get_conn()
    row = database.execute(
        """SELECT observation_id,source_id,source_contract_version,window_start,window_end,
                  received_at,data_status,coverage_complete,source_row_count,payload_sha256,reason_code
           FROM corporate_action_observation WHERE code=? AND dataset=?
           ORDER BY received_at DESC,observation_id DESC LIMIT 1""",
        (code6, dataset),
    ).fetchone()
    if row is None:
        return None
    return dict(zip(("observation_id", "source_id", "source_contract_version", "window_start",
                     "window_end", "received_at", "data_status", "coverage_complete",
                     "source_row_count", "payload_sha256", "reason_code"), row))
