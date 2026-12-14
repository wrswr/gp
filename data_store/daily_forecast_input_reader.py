"""Read exact, source-aware daily ranges without fetching or mutating storage.

The caller supplies an already-open SQLite connection. This module executes
SELECT statements only; it never opens the app database, runs migrations,
contacts providers, or returns rows unless the C6 admission gate passes.
"""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import sqlite3
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from research.c6_daily_input_admission import assess_daily_input_admission


SHANGHAI = ZoneInfo("Asia/Shanghai")
DATASET = "ohlcv"
CONTRACT_DATASET = "ohlcv_daily"
OBSERVATION_SCHEMA = "daily-ohlcv-v1"
READ_BATCH_SIZE = 256
MAX_DAILY_INPUT_BARS = 5_000
MAX_FETCH_ATTEMPTS = 1_000


class _ReadLimitExceeded(ValueError):
    """Raised when a persisted request exceeds bounded admission limits."""


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _canonical_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _record_payload_hash(row: Mapping[str, Any]) -> str:
    values = {key: row.get(key) for key in ("open", "high", "low", "close", "volume", "amount")}
    normalized: dict[str, float | None] = {}
    for key, value in values.items():
        if value is None:
            normalized[key] = None
        else:
            number = float(value)
            if number != number or number in (float("inf"), float("-inf")):
                raise ValueError("daily_observation_numeric_invalid")
            normalized[key] = number
    return _canonical_hash(normalized)


def _rows_as_dicts(
    conn: sqlite3.Connection,
    sql: str,
    params: tuple[Any, ...],
    *,
    max_rows: int | None = None,
) -> list[dict[str, Any]]:
    cursor = conn.execute(sql, params)
    columns = [item[0] for item in cursor.description or ()]
    rows: list[dict[str, Any]] = []
    while True:
        batch_size = READ_BATCH_SIZE
        if max_rows is not None:
            # Read one extra row at most so callers can distinguish an exact
            # limit from an oversized result without materializing the range.
            batch_size = min(batch_size, max_rows - len(rows) + 1)
        batch = cursor.fetchmany(batch_size)
        if not batch:
            return rows
        if max_rows is not None and len(rows) + len(batch) > max_rows:
            raise _ReadLimitExceeded
        rows.extend(dict(zip(columns, row)) for row in batch)


def _one_as_dict(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
    rows = _rows_as_dicts(conn, sql, params)
    return rows[0] if rows else None


def _blocked(reason: str, *, request_id: str | None = None) -> dict[str, Any]:
    return {
        "schema_version": "lumo-c6-local-daily-reader-v1",
        "status": "not_confirmed",
        "admission": {"admitted": False, "status": "not_confirmed", "reasons": [reason]},
        "request_id": request_id,
        "candidate": None,
        "records": None,
        "read_only": True,
    }


def read_local_daily_input(
    conn: sqlite3.Connection,
    *,
    code: str,
    requested_start: str,
    requested_end: str,
    evidence: Mapping[str, Any] | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read one exact persisted range and admit it only with server evidence.

    ``evidence.source_contract_version`` selects a server-resolved contract;
    callers must not copy it from user input. Dates must be exact ISO dates.
    When admission fails, observed rows are withheld from the result.
    """
    if not isinstance(conn, sqlite3.Connection):
        return _blocked("sqlite_connection_required")
    normalized_code = str(code or "").strip()
    try:
        start_day = date.fromisoformat(str(requested_start)).isoformat()
        end_day = date.fromisoformat(str(requested_end)).isoformat()
    except (TypeError, ValueError):
        return _blocked("requested_date_invalid")
    if not normalized_code or start_day > end_day:
        return _blocked("requested_range_invalid")
    evidence = evidence if isinstance(evidence, Mapping) else {}
    needed = {"market_data_fetch_range", "market_data_observation", "market_data_fetch_attempt",
              "data_source_contract"}
    if any(not _table_exists(conn, name) for name in needed):
        return _blocked("local_source_aware_schema_missing")
    if "valid_until" not in {row[1] for row in conn.execute("PRAGMA table_info(data_source_contract)")}:
        return _blocked("source_contract_validity_schema_missing")

    request_range = _one_as_dict(
        conn,
        """SELECT request_id, dataset, instrument, frequency, requested_start,
                  requested_end, source_id, adjustment_basis, coverage_status,
                  row_count, recorded_at
             FROM market_data_fetch_range
            WHERE dataset=? AND instrument=? AND frequency='1d'
              AND requested_start=? AND requested_end=?
            ORDER BY recorded_at DESC LIMIT 1""",
        (DATASET, normalized_code, start_day, end_day),
    )
    if not request_range:
        return _blocked("exact_persisted_range_missing")
    request_id = str(request_range["request_id"])
    if request_range.get("adjustment_basis") != "qfq":
        return _blocked("analysis_qfq_required", request_id=request_id)
    if request_range.get("coverage_status") != "provider_returned":
        return _blocked("persisted_range_not_provider_returned", request_id=request_id)
    try:
        expected_row_count = int(request_range.get("row_count"))
    except (TypeError, ValueError, OverflowError):
        return _blocked("persisted_observation_count_invalid", request_id=request_id)
    if expected_row_count < 0:
        return _blocked("persisted_observation_count_invalid", request_id=request_id)
    if expected_row_count > MAX_DAILY_INPUT_BARS:
        return _blocked("daily_input_range_exceeds_max_bars", request_id=request_id)

    try:
        observations = _rows_as_dicts(
            conn,
            """SELECT event_at, source_id, adjustment_basis, source_contract_version,
                      received_at, recorded_at, payload_hash, open, high, low, close,
                      volume, amount
                 FROM market_data_observation
                WHERE dataset=? AND instrument=? AND frequency='1d'
                  AND source_id=? AND adjustment_basis=?
                  AND event_at >= ? AND event_at <= ?
                ORDER BY event_at, payload_hash""",
            (DATASET, normalized_code, request_range["source_id"], request_range["adjustment_basis"],
             f"{start_day} 00:00:00", f"{end_day} 23:59:59"),
            max_rows=MAX_DAILY_INPUT_BARS,
        )
    except _ReadLimitExceeded:
        return _blocked("daily_input_range_exceeds_max_bars", request_id=request_id)
    if not observations or len(observations) != expected_row_count:
        return _blocked("persisted_observation_count_mismatch", request_id=request_id)

    event_dates: list[str] = []
    received_values = set()
    record_schema_versions = set()
    records: list[dict[str, Any]] = []
    for row in observations:
        day = str(row.get("event_at") or "")[:10]
        try:
            event_dates.append(date.fromisoformat(day).isoformat())
        except ValueError:
            return _blocked("persisted_event_date_invalid", request_id=request_id)
        received_values.add(row.get("received_at"))
        record_schema_versions.add(row.get("source_contract_version"))
        try:
            actual_hash = _record_payload_hash(row)
        except (TypeError, ValueError, OverflowError):
            return _blocked("persisted_observation_payload_invalid", request_id=request_id)
        if actual_hash != row.get("payload_hash"):
            return _blocked("persisted_observation_hash_mismatch", request_id=request_id)
        records.append({"date": day, **{key: row.get(key) for key in
                                         ("open", "high", "low", "close", "volume", "amount")}})
    if event_dates != sorted(set(event_dates)):
        return _blocked("persisted_daily_dates_duplicate_or_unsorted", request_id=request_id)
    if len(received_values) != 1 or None in received_values:
        return _blocked("persisted_receipt_time_inconsistent", request_id=request_id)
    if record_schema_versions != {OBSERVATION_SCHEMA}:
        return _blocked("observation_storage_schema_version_mismatch", request_id=request_id)
    received_at = next(iter(received_values))

    try:
        attempts = _rows_as_dicts(
            conn,
            """SELECT id, dataset, instrument, frequency, requested_start, requested_end,
                      source_id, status, started_at, finished_at, row_count, selected,
                      adjustment_basis
                 FROM market_data_fetch_attempt WHERE request_id=? ORDER BY id""",
            (request_id,),
            max_rows=MAX_FETCH_ATTEMPTS,
        )
    except _ReadLimitExceeded:
        return _blocked("fetch_attempt_denominator_exceeds_limit", request_id=request_id)
    attempt_scope_mismatch = any(
        item.get("dataset") != request_range.get("dataset")
        or item.get("instrument") != request_range.get("instrument")
        or item.get("frequency") != request_range.get("frequency")
        or item.get("requested_start") != request_range.get("requested_start")
        or item.get("requested_end") != request_range.get("requested_end")
        for item in attempts
    )
    selected = [item for item in attempts if item.get("selected") == 1]
    if (attempt_scope_mismatch or len(selected) != 1
            or selected[0].get("status") != "returned"
            or selected[0].get("source_id") != request_range.get("source_id")
            or selected[0].get("adjustment_basis") != request_range.get("adjustment_basis")
            or int(selected[0].get("row_count") or 0) != len(observations)
            or selected[0].get("finished_at") != received_at):
        return _blocked("selected_fetch_attempt_mismatch", request_id=request_id)
    try:
        attempt_started = datetime.fromisoformat(str(selected[0]["started_at"]).replace("Z", "+00:00"))
        attempt_finished = datetime.fromisoformat(str(selected[0]["finished_at"]).replace("Z", "+00:00"))
        if (attempt_started.tzinfo is None or attempt_finished.tzinfo is None or
                attempt_finished < attempt_started):
            raise ValueError("fetch attempt timestamp invalid")
    except (KeyError, TypeError, ValueError):
        return _blocked("selected_fetch_attempt_time_invalid", request_id=request_id)

    source_contract_version = evidence.get("source_contract_version")
    if not isinstance(source_contract_version, str) or not source_contract_version.strip():
        return _blocked("server_source_contract_version_missing", request_id=request_id)
    contract_row = _one_as_dict(
        conn,
        """SELECT source_id, dataset, contract_version, capability_status,
                  permission_status, event_time_semantics, receipt_time_semantics,
                  adjustment_basis, evidence_ref, limitations_json, checked_at,
                  valid_until
             FROM data_source_contract
            WHERE source_id=? AND dataset=? AND contract_version=?""",
        (request_range["source_id"], CONTRACT_DATASET, source_contract_version),
    )
    if not contract_row:
        return _blocked("source_contract_missing", request_id=request_id)
    contract = dict(contract_row)
    contract["limitations"] = json.loads(contract.pop("limitations_json") or "[]")
    signed_contract = evidence.get("signed_source_contract")
    contract_fields = (
        "source_id", "dataset", "contract_version", "capability_status",
        "permission_status", "event_time_semantics", "receipt_time_semantics",
        "adjustment_basis", "evidence_ref", "checked_at", "valid_until",
    )
    if (not isinstance(signed_contract, Mapping) or any(
            signed_contract.get(field) != contract.get(field) for field in contract_fields)):
        return _blocked("persisted_source_contract_does_not_match_signed_evidence",
                        request_id=request_id)

    cutoff = evidence.get("decision_cutoff")
    cutoff_at = None
    if isinstance(cutoff, str):
        try:
            cutoff_at = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
        except ValueError:
            pass
    current = now or datetime.now(SHANGHAI)
    if current.tzinfo is None:
        return _blocked("reader_now_timezone_required", request_id=request_id)
    max_input_age = evidence.get("max_input_age_seconds")
    received_at_instant = None
    if isinstance(received_at, str):
        try:
            received_at_instant = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
        except ValueError:
            pass
    freshness_verified = (
        evidence.get("input_freshness_verified") is True
        and isinstance(max_input_age, int) and not isinstance(max_input_age, bool)
        and 0 < max_input_age <= 7 * 86400
        and received_at_instant is not None and received_at_instant.tzinfo is not None
        and 0 <= (current.astimezone(ZoneInfo("UTC")) -
                 received_at_instant.astimezone(ZoneInfo("UTC"))).total_seconds() <= max_input_age
    )
    if cutoff_at is not None and cutoff_at.tzinfo is not None:
        if cutoff_at.astimezone(SHANGHAI) > current.astimezone(SHANGHAI):
            return _blocked("decision_cutoff_in_future", request_id=request_id)
    latest_day = event_dates[-1]
    current_day = current.astimezone(SHANGHAI).date().isoformat()
    latest_session_is_cutoff_day = False
    if cutoff_at is not None and cutoff_at.tzinfo is not None:
        latest_session_is_cutoff_day = latest_day == cutoff_at.astimezone(SHANGHAI).date().isoformat()
    provisional = (latest_day > current_day or
                   (latest_session_is_cutoff_day and evidence.get("session_closed_verified") is not True))
    calendar = evidence.get("calendar")
    calendar_matches = (isinstance(calendar, Mapping) and calendar.get("verified") is True
                        and calendar.get("session_dates") == event_dates)
    canonical_material = {
        "code": normalized_code, "frequency": "1d", "source_id": request_range["source_id"],
        "adjustment_basis": request_range["adjustment_basis"], "received_at": received_at,
        "requested_start": start_day, "requested_end": end_day,
        "request_id": request_id, "fetch_attempts": attempts,
        "records": records,
    }
    candidate = {
        "frequency": "1d",
        "completeness": "complete" if calendar_matches else "unverified",
        "provisional": provisional,
        "data_stale": not freshness_verified,
        "price_adjustment": request_range["adjustment_basis"],
        "input_sha256": _canonical_hash(canonical_material),
        "source_id": request_range["source_id"],
        "source_contract_version": source_contract_version,
        "storage_schema_version": OBSERVATION_SCHEMA,
        "received_at": received_at,
        "data_as_of": latest_day,
        "session_dates": event_dates,
    }
    admission = assess_daily_input_admission(candidate, contract, evidence)
    return {
        "schema_version": "lumo-c6-local-daily-reader-v1",
        "status": "input_ready_not_accuracy_confirmed" if admission["admitted"] else "not_confirmed",
        "admission": admission,
        "request_id": request_id,
        "source_contract_version": source_contract_version,
        "storage_schema_version": OBSERVATION_SCHEMA,
        "candidate": candidate,
        "records": records if admission["admitted"] else None,
        "read_only": True,
    }
