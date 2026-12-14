"""Append-only OHLCV fetch observations and conservative canonical-basis guard.

This module owns its tables rather than editing the shared schema migration.
Observed date ranges describe returned rows; they do not assert complete
trading-session coverage or provider entitlement.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import uuid
from typing import Any, Callable, Optional

import pandas as pd

from data_store.connection import get_conn


_BAR_COLUMNS = ("timestamps", "open", "high", "low", "close", "volume", "amount")
_NUMERIC_COLUMNS = _BAR_COLUMNS[1:]


class AdjustmentBasisConflictError(RuntimeError):
    """A fetched OHLCV batch cannot safely merge into canonical rows."""

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        frequency: Optional[str] = None,
        status: Optional[str] = None,
    ):
        self.code = str(code).zfill(6) if code is not None else None
        self.frequency = str(frequency) if frequency is not None else None
        self.status = str(status) if status is not None else None
        super().__init__(str(message))


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _timestamp_text(value: Any) -> str:
    stamp = pd.Timestamp(value)
    if pd.isna(stamp):
        raise ValueError("OHLCV timestamp is invalid")
    if stamp.tzinfo is not None:
        stamp = stamp.tz_convert("UTC").tz_localize(None)
    return stamp.strftime("%Y-%m-%d %H:%M:%S")


def _number_text(value: Any) -> Optional[str]:
    if value is None or value is pd.NA:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("OHLCV values must be finite or null")
    return format(number, ".17g")


def _canonical_rows(frame: pd.DataFrame) -> list[list[Optional[str]]]:
    if frame is None or frame.empty:
        return []
    from data_store.ohlcv_validation import validate_ohlcv_frame

    validate_ohlcv_frame(frame)
    if "timestamps" not in frame.columns:
        raise ValueError("OHLCV frame is missing timestamps")
    work = frame.copy()
    for column in _NUMERIC_COLUMNS:
        if column not in work.columns:
            work[column] = None
    rows = []
    for row in work.loc[:, list(_BAR_COLUMNS)].itertuples(index=False, name=None):
        rows.append([_timestamp_text(row[0]), *(_number_text(value) for value in row[1:])])
    rows.sort(key=lambda row: row[0] or "")
    timestamps = [row[0] for row in rows]
    if len(timestamps) != len(set(timestamps)):
        raise ValueError("OHLCV observation batch contains duplicate timestamps")
    return rows


def payload_sha256(frame: pd.DataFrame) -> str:
    """Hash the complete, sorted canonical OHLCV row payload deterministically."""
    payload = json.dumps(
        _canonical_rows(frame), ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _normalise_contract(source: str, raw: dict[str, Any]) -> tuple[dict[str, Any], str]:
    provider = str(raw.get("provider") or source or "unknown").strip() or "unknown"
    mode = str(raw.get("adjustment_mode") or "unknown").strip().lower() or "unknown"
    params = raw.get("parameters") or {}
    if not isinstance(params, dict):
        params = {"value": str(params)}
    reference_status = str(raw.get("basis_reference_status") or "unknown").strip().lower()
    reference = raw.get("basis_reference")
    contract = {
        "source": str(source or "unknown").strip() or "unknown",
        "provider": provider,
        "adjustment_mode": mode,
        "parameters": params,
        "basis_reference_status": reference_status,
        "basis_reference": reference,
    }
    verified = (
        contract["source"] != "unknown"
        and provider != "unknown"
        and mode != "unknown"
        and reference_status == "known"
        and reference not in (None, "", "unknown")
    )
    return contract, "known" if verified else "unknown"


def _ensure_tables(conn=None):
    conn = conn or get_conn()
    conn.execute(
        """CREATE TABLE IF NOT EXISTS ohlcv_observation_batch (
            batch_id TEXT PRIMARY KEY,
            dataset TEXT NOT NULL,
            code TEXT NOT NULL,
            frequency TEXT NOT NULL,
            source TEXT NOT NULL,
            adjustment_contract_json TEXT NOT NULL,
            adjustment_contract_id TEXT NOT NULL,
            adjustment_contract_status TEXT NOT NULL,
            requested_start TEXT,
            requested_end TEXT,
            received_at TEXT NOT NULL,
            observed_start TEXT,
            observed_end TEXT,
            row_count INTEGER NOT NULL,
            payload_sha256 TEXT NOT NULL,
            fetch_status TEXT NOT NULL,
            persist_status TEXT NOT NULL,
            error_category TEXT,
            recorded_at TEXT,
            provider_contract_version TEXT,
            provider_complete_through TEXT,
            provider_published_at TEXT,
            provider_payload_json TEXT NOT NULL DEFAULT '[]'
        )"""
    )
    # Backward-compatible additive migration for existing isolated/user DBs.
    batch_columns = {str(row[1]) for row in conn.execute(
        "PRAGMA table_info(ohlcv_observation_batch)"
    ).fetchall()}
    if "recorded_at" not in batch_columns:
        conn.execute("ALTER TABLE ohlcv_observation_batch ADD COLUMN recorded_at TEXT")
    if "provider_payload_json" not in batch_columns:
        conn.execute(
            "ALTER TABLE ohlcv_observation_batch "
            "ADD COLUMN provider_payload_json TEXT NOT NULL DEFAULT '[]'"
        )
    if "provider_complete_through" not in batch_columns:
        conn.execute(
            "ALTER TABLE ohlcv_observation_batch "
            "ADD COLUMN provider_complete_through TEXT"
        )
    if "provider_contract_version" not in batch_columns:
        conn.execute(
            "ALTER TABLE ohlcv_observation_batch ADD COLUMN provider_contract_version TEXT"
        )
    if "provider_published_at" not in batch_columns:
        conn.execute(
            "ALTER TABLE ohlcv_observation_batch "
            "ADD COLUMN provider_published_at TEXT"
        )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS ohlcv_observation_bar (
            batch_id TEXT NOT NULL,
            ts TEXT NOT NULL,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume REAL,
            amount REAL,
            PRIMARY KEY(batch_id, ts),
            FOREIGN KEY(batch_id) REFERENCES ohlcv_observation_batch(batch_id)
        )"""
    )
    # Most current-review reads start from one stock's immutable observation
    # batches. Without this index SQLite scans the entire append-only batch
    # table before joining bars, holding a shared lock while collectors write.
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_ohlcv_observation_batch_code_recent
           ON ohlcv_observation_batch(
               code, frequency, fetch_status, received_at DESC, batch_id DESC,
               adjustment_contract_id
           )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS ohlcv_canonical_basis (
            code TEXT NOT NULL,
            frequency TEXT NOT NULL,
            adjustment_contract_json TEXT NOT NULL,
            adjustment_contract_id TEXT NOT NULL,
            adjustment_contract_status TEXT NOT NULL,
            first_batch_id TEXT NOT NULL,
            bound_at TEXT NOT NULL,
            PRIMARY KEY(code, frequency)
        )"""
    )
    for table in ("ohlcv_observation_batch", "ohlcv_observation_bar"):
        for action in ("UPDATE", "DELETE"):
            trigger = f"{table}_immutable_{action.lower()}"
            conn.execute(
                f"""CREATE TRIGGER IF NOT EXISTS {trigger}
                    BEFORE {action} ON {table}
                    BEGIN SELECT RAISE(ABORT, 'OHLCV observation batches are immutable'); END"""
            )
    return conn


def _received_at_text(value: Optional[str]) -> str:
    if value is None:
        value = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("received_at must be timezone-aware")
    return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _optional_aware_timestamp(value: Optional[str], field: str) -> Optional[str]:
    if value in (None, ""):
        return None
    stamp = pd.Timestamp(value)
    if pd.isna(stamp) or stamp.tzinfo is None:
        raise ValueError(f"{field} must be a timezone-aware timestamp")
    return stamp.tz_convert("UTC").isoformat()


def record_observation_and_merge(
    *,
    code: str,
    frequency: str,
    source: str,
    adjustment_contract: dict[str, Any],
    requested_start: Optional[str],
    requested_end: Optional[str],
    received_at: Optional[str],
    frame: pd.DataFrame,
    provider_payload: Optional[list[dict[str, Any]]] = None,
    merge_canonical: bool = True,
    provider_contract_version: Optional[str] = None,
    provider_complete_through: Optional[str] = None,
    provider_published_at: Optional[str] = None,
    before_commit: Optional[Callable[[], None]] = None,
) -> str:
    """Append a fetch batch and merge it only when its basis is demonstrably safe.

    The observation and canonical upsert use the same SQLite transaction. A
    blocked observation is committed with its complete rows before the typed
    exception is raised to the consumer.
    """
    if frame is None or frame.empty:
        raise ValueError("Only non-empty successful OHLCV batches can be recorded")

    code = str(code).strip().zfill(6)
    frequency = str(frequency).strip()
    if not code or not frequency:
        raise ValueError("code and frequency are required")
    source = str(source or "unknown").strip() or "unknown"
    contract, contract_status = _normalise_contract(source, adjustment_contract or {})
    contract_json = _canonical_json(contract)
    contract_id = hashlib.sha256(contract_json.encode("utf-8")).hexdigest()
    rows = _canonical_rows(frame)
    payload_hash = payload_sha256(frame)
    received = _received_at_text(received_at)
    complete_through = _optional_aware_timestamp(provider_complete_through, "provider_complete_through")
    published_at = _optional_aware_timestamp(provider_published_at, "provider_published_at")
    provider_contract_version = (
        str(provider_contract_version).strip()
        if provider_contract_version is not None and str(provider_contract_version).strip()
        else None
    )
    observed_start, observed_end = rows[0][0], rows[-1][0]
    batch_id = str(uuid.uuid4())
    status_to_raise = None

    conn = _ensure_tables()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if merge_canonical:
            canonical_count = conn.execute(
                "SELECT COUNT(*) FROM ohlcv WHERE code=? AND frequency=?", (code, frequency)
            ).fetchone()[0]
            current_basis = conn.execute(
                """SELECT adjustment_contract_id, adjustment_contract_status,
                          adjustment_contract_json
                   FROM ohlcv_canonical_basis WHERE code=? AND frequency=?""",
                (code, frequency),
            ).fetchone()

            def _is_compatible_unadjusted_raw(existing_json: Any, incoming: dict[str, Any]) -> bool:
                try:
                    existing = json.loads(existing_json) if isinstance(existing_json, str) else {}
                except (TypeError, ValueError):
                    return False
                if not isinstance(existing, dict) or not isinstance(incoming, dict):
                    return False
                return (
                    existing.get("adjustment_mode") == "raw"
                    and existing.get("basis_reference") == "unadjusted"
                    and existing.get("basis_reference_status") == "known"
                    and incoming.get("adjustment_mode") == "raw"
                    and incoming.get("basis_reference") == "unadjusted"
                    and incoming.get("basis_reference_status") == "known"
                )

            if canonical_count and current_basis is None:
                persist_status = "blocked_basis_unknown"
                status_to_raise = persist_status
            elif canonical_count and (
                current_basis[1] != "known" or contract_status != "known"
            ):
                persist_status = "blocked_basis_unknown"
                status_to_raise = persist_status
            elif (
                canonical_count
                and current_basis[0] != contract_id
                and not _is_compatible_unadjusted_raw(current_basis[2], contract)
            ):
                persist_status = "blocked_basis_conflict"
                status_to_raise = persist_status
            else:
                persist_status = "persisted"
        else:
            canonical_count = 0
            persist_status = "raw_only"

        raw_payload = provider_payload
        if raw_payload is None:
            raw_payload = [
                {
                    "timestamps": row[0], "open": row[1], "high": row[2],
                    "low": row[3], "close": row[4], "volume": row[5],
                    "amount": row[6],
                }
                for row in rows
            ]
        provider_payload_json = json.dumps(
            raw_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            default=str,
        )
        recorded_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")

        conn.execute(
            """INSERT INTO ohlcv_observation_batch (
                batch_id, dataset, code, frequency, source,
                adjustment_contract_json, adjustment_contract_id,
                adjustment_contract_status, requested_start, requested_end,
                received_at, observed_start, observed_end, row_count,
                payload_sha256, fetch_status, persist_status, error_category,
                recorded_at, provider_contract_version, provider_complete_through,
                provider_published_at, provider_payload_json
            ) VALUES (?, 'ohlcv', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'success', ?, NULL, ?, ?, ?, ?, ?)""",
            (
                batch_id, code, frequency, source, contract_json, contract_id,
                contract_status, requested_start, requested_end, received,
                observed_start, observed_end, len(rows), payload_hash, persist_status,
                recorded_at, provider_contract_version, complete_through, published_at,
                provider_payload_json,
            ),
        )
        conn.executemany(
            """INSERT INTO ohlcv_observation_bar
                (batch_id, ts, open, high, low, close, volume, amount)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (batch_id, row[0], *(
                    None if value is None else float(value) for value in row[1:]
                ))
                for row in rows
            ],
        )

        if merge_canonical and status_to_raise is None:
            from data_store import ohlcv_repo

            ohlcv_repo.upsert_df(code, frequency, frame)
            if not canonical_count:
                conn.execute(
                    """INSERT INTO ohlcv_canonical_basis (
                        code, frequency, adjustment_contract_json,
                        adjustment_contract_id, adjustment_contract_status,
                        first_batch_id, bound_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code, frequency) DO UPDATE SET
                        adjustment_contract_json=excluded.adjustment_contract_json,
                        adjustment_contract_id=excluded.adjustment_contract_id,
                        adjustment_contract_status=excluded.adjustment_contract_status,
                        first_batch_id=excluded.first_batch_id,
                        bound_at=excluded.bound_at""",
                    (
                        code, frequency, contract_json, contract_id,
                        contract_status, batch_id, received,
                    ),
                )
        # Deadline-aware callers can veto the transaction after row work but before commit.
        # Raising here rolls back observation and canonical rows atomically.
        if before_commit is not None:
            before_commit()
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    if status_to_raise is not None:
        raise AdjustmentBasisConflictError(
            f"OHLCV adjustment basis blocked for {code}/{frequency}: {status_to_raise}",
            code=code,
            frequency=frequency,
            status=status_to_raise,
        )
    return batch_id


def record_observation_only(
    *,
    code: str,
    frequency: str,
    source: str,
    adjustment_contract: dict[str, Any],
    requested_start: Optional[str],
    requested_end: Optional[str],
    received_at: Optional[str],
    frame: pd.DataFrame,
    provider_payload: Optional[list[dict[str, Any]]] = None,
    provider_contract_version: Optional[str] = None,
    provider_complete_through: Optional[str] = None,
    provider_published_at: Optional[str] = None,
    before_commit: Optional[Callable[[], None]] = None,
) -> str:
    """Append a source observation without merging it into canonical OHLCV.

    Used by provider-specific K-line/display paths whose timestamp or adjustment
    contract is not yet strong enough to safely rewrite the canonical table.
    The immutable raw observation remains available for later reconciliation.
    """
    return record_observation_and_merge(
        code=code,
        frequency=frequency,
        source=source,
        adjustment_contract=adjustment_contract,
        requested_start=requested_start,
        requested_end=requested_end,
        received_at=received_at,
        frame=frame,
        provider_payload=provider_payload,
        merge_canonical=False,
        provider_contract_version=provider_contract_version,
        provider_complete_through=provider_complete_through,
        provider_published_at=provider_published_at,
        before_commit=before_commit,
    )


def record_fetch_failure(
    *,
    code: str,
    frequency: str,
    source: str,
    adjustment_contract: dict[str, Any],
    requested_start: Optional[str],
    requested_end: Optional[str],
    received_at: Optional[str],
    error_category: str,
    fetch_status: str = "failed",
    provider_payload: Optional[list[dict[str, Any]]] = None,
) -> str:
    """Append a classified failed/empty fetch event with no fabricated bars."""
    allowed_status = {"failed", "empty", "invalid_payload"}
    allowed_category = {
        "network", "timeout", "rate_limited", "permission_denied",
        "unsupported", "invalid_payload", "empty_response", "unknown",
    }
    if fetch_status not in allowed_status:
        raise ValueError("unsupported fetch_status")
    if error_category not in allowed_category:
        raise ValueError("unsupported error_category")

    code = str(code).strip().zfill(6)
    frequency = str(frequency).strip()
    source = str(source or "unknown").strip() or "unknown"
    contract, contract_status = _normalise_contract(source, adjustment_contract or {})
    contract_json = _canonical_json(contract)
    contract_id = hashlib.sha256(contract_json.encode("utf-8")).hexdigest()
    received = _received_at_text(received_at)
    empty_hash = hashlib.sha256(b"[]").hexdigest()
    batch_id = str(uuid.uuid4())
    payload_json = json.dumps(
        provider_payload or [], ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), default=str,
    )
    recorded_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    conn = _ensure_tables()
    conn.execute(
        """INSERT INTO ohlcv_observation_batch (
            batch_id, dataset, code, frequency, source,
            adjustment_contract_json, adjustment_contract_id,
            adjustment_contract_status, requested_start, requested_end,
            received_at, observed_start, observed_end, row_count,
            payload_sha256, fetch_status, persist_status, error_category,
            recorded_at, provider_payload_json
        ) VALUES (?, 'ohlcv', ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 0, ?, ?, 'not_persisted', ?, ?, ?)""",
        (
            batch_id, code, frequency, source, contract_json, contract_id,
            contract_status, requested_start, requested_end, received,
            empty_hash, fetch_status, error_category, recorded_at, payload_json,
        ),
    )
    conn.commit()
    return batch_id


def load_observation_batch(batch_id: str) -> tuple[dict[str, Any], pd.DataFrame]:
    """Read one immutable batch header and its complete canonical OHLCV rows."""
    conn = _ensure_tables()
    record = conn.execute(
        "SELECT * FROM ohlcv_observation_batch WHERE batch_id=?", (str(batch_id),)
    ).fetchone()
    if record is None:
        raise KeyError(f"Unknown OHLCV observation batch: {batch_id}")
    metadata = dict(record)
    rows = conn.execute(
        """SELECT ts AS timestamps, open, high, low, close, volume, amount
           FROM ohlcv_observation_bar WHERE batch_id=? ORDER BY ts""",
        (str(batch_id),),
    ).fetchall()
    bars = pd.DataFrame([dict(row) for row in rows], columns=_BAR_COLUMNS)
    if not bars.empty:
        bars["timestamps"] = pd.to_datetime(bars["timestamps"])
    return metadata, bars


def load_observation_for_event(
    *, code: str, frequency: str, source: str, event_at: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Load the latest exact immutable observation for one market event.

    A returned bar is not by itself evidence of range completeness. Callers
    must separately require the provider's persisted completeness watermark
    and pass the source/purpose W0 gate before invoking this reader.
    """
    target = _timestamp_text(event_at)
    conn = _ensure_tables()
    row = conn.execute(
        """SELECT b.*, o.ts, o.open, o.high, o.low, o.close, o.volume, o.amount
           FROM ohlcv_observation_batch b
           JOIN ohlcv_observation_bar o ON o.batch_id=b.batch_id
           WHERE b.dataset='ohlcv' AND b.code=? AND b.frequency=? AND b.source=?
             AND b.fetch_status='success' AND o.ts=?
           ORDER BY b.received_at DESC, b.batch_id DESC LIMIT 1""",
        (str(code).zfill(6), str(frequency), str(source), target),
    ).fetchone()
    if row is None:
        return None
    item = dict(row)
    header = {key: item[key] for key in item if key not in {
        "ts", "open", "high", "low", "close", "volume", "amount"
    }}
    bar = {"timestamps": item["ts"], **{
        key: item[key] for key in ("open", "high", "low", "close", "volume", "amount")
    }}
    return header, bar
