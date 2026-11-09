"""Source-aware persistence for fetched market observations.

This repository is additive to the legacy ``ohlcv`` table. Observations are
immutable by content hash so a later provider revision cannot rewrite data
already referenced by a fetch result.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone

import pandas as pd

from data_store.connection import get_conn


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _request_key(code: str, frequency: str, start: str, end: str, adjustment: str) -> str:
    raw = "\x1f".join((str(code).zfill(6), frequency, start, end, adjustment))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def save_fetch_result(code: str, frequency: str, start: str, end: str,
                      adjustment: str, source: str, frame: pd.DataFrame,
                      attempts: list[dict], *, contract_version: str = "daily-ohlcv-v1") -> str:
    """Persist source attempts, immutable rows, and the exact returned range."""
    now = _now_utc()
    normalized_code = str(code).strip().zfill(6)
    request_id = _request_key(normalized_code, frequency, start, end, adjustment)
    conn = get_conn()
    selected = next((item for item in attempts if item.get("selected")), None)
    received_at = (selected or {}).get("finished_at") or now
    conn.execute("BEGIN IMMEDIATE")
    try:
        for attempt in attempts:
            conn.execute(
                """INSERT INTO market_data_fetch_attempt
                   (request_id, dataset, instrument, frequency, requested_start,
                    requested_end, source_id, status, started_at, finished_at,
                    row_count, error_class, selected, adjustment_basis)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (request_id, "ohlcv", normalized_code, frequency, start, end,
                 attempt["source_id"], attempt["status"], attempt["started_at"],
                 attempt["finished_at"], int(attempt.get("row_count", 0)),
                 attempt.get("error_class"), int(attempt.get("selected", False)),
                 attempt.get("adjustment_basis", "unknown")),
            )

        for row in frame.itertuples(index=False):
            timestamp = pd.to_datetime(row.timestamps, errors="coerce")
            if pd.isna(timestamp):
                continue
            event_at = timestamp.strftime("%Y-%m-%d %H:%M:%S")
            values = {
                "open": _as_float(getattr(row, "open", None)),
                "high": _as_float(getattr(row, "high", None)),
                "low": _as_float(getattr(row, "low", None)),
                "close": _as_float(getattr(row, "close", None)),
                "volume": _as_float(getattr(row, "volume", None)),
                "amount": _as_float(getattr(row, "amount", None)),
            }
            canonical = json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False)
            payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            conn.execute(
                """INSERT OR IGNORE INTO market_data_observation
                   (dataset, instrument, frequency, event_at, source_id,
                    adjustment_basis, source_contract_version, received_at,
                    recorded_at, payload_hash, open, high, low, close, volume, amount)
                   VALUES('ohlcv',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (normalized_code, frequency, event_at, source, adjustment,
                 contract_version, received_at, now, payload_hash, values["open"],
                 values["high"], values["low"], values["close"],
                 values["volume"], values["amount"]),
            )

        conn.execute(
            """INSERT INTO market_data_fetch_range
               (request_id, dataset, instrument, frequency, requested_start,
                requested_end, source_id, adjustment_basis, coverage_status,
                row_count, recorded_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(request_id) DO UPDATE SET
                 source_id=excluded.source_id,
                 adjustment_basis=excluded.adjustment_basis,
                 coverage_status=excluded.coverage_status,
                 row_count=excluded.row_count,
                 recorded_at=excluded.recorded_at""",
            (request_id, "ohlcv", normalized_code, frequency, start, end,
             source, adjustment,
             "provider_returned" if source != "none" else "no_compatible_source",
             len(frame), now),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return request_id


def load_recent_range(code: str, frequency: str, start: str, end: str,
                      adjustment: str | None, max_age_seconds: int) -> dict | None:
    """Return a recent exact-range response while retaining source and basis."""
    normalized_code = str(code).strip().zfill(6)
    row = get_conn().execute(
        """SELECT request_id, source_id, adjustment_basis, coverage_status,
                  row_count, recorded_at
             FROM market_data_fetch_range
            WHERE dataset='ohlcv' AND instrument=? AND frequency=?
              AND requested_start=? AND requested_end=?
              AND coverage_status='provider_returned'
              AND (? IS NULL OR adjustment_basis=?)
            ORDER BY recorded_at DESC LIMIT 1""",
        (normalized_code, frequency, start, end, adjustment, adjustment),
    ).fetchone()
    if not row:
        return None
    try:
        recorded = datetime.fromisoformat(row["recorded_at"])
        age = max(0.0, (datetime.now(timezone.utc) - recorded.astimezone(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None
    if age > max(0, int(max_age_seconds)):
        return None
    observations = get_conn().execute(
        """SELECT event_at AS timestamps, open, high, low, close, volume, amount
             FROM market_data_observation
            WHERE dataset='ohlcv' AND instrument=? AND frequency=?
              AND source_id=? AND adjustment_basis=?
              AND event_at >= ? AND event_at <= ?
            ORDER BY event_at""",
        (normalized_code, frequency, row["source_id"],
         row["adjustment_basis"], f"{start} 00:00:00", f"{end} 23:59:59"),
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
        "age_seconds": int(age),
        "frame": frame,
    }


def load_persisted_range(code: str, frequency: str, start: str, end: str,
                         adjustment: str | None) -> dict | None:
    """Load a previously fetched exact range without contacting a provider.

    This is intentionally exact-range only. A range row records what a
    provider returned, not proof that the provider supplied every expected
    trading bar; combining overlapping ranges would silently upgrade that
    weaker evidence into a completeness claim.
    """
    normalized_code = str(code).strip().zfill(6)
    row = get_conn().execute(
        """SELECT request_id, source_id, adjustment_basis, coverage_status,
                  row_count, recorded_at
             FROM market_data_fetch_range
            WHERE dataset='ohlcv' AND instrument=? AND frequency=?
              AND requested_start=? AND requested_end=?
              AND coverage_status='provider_returned'
              AND (? IS NULL OR adjustment_basis=?)
            ORDER BY recorded_at DESC LIMIT 1""",
        (normalized_code, frequency, start, end, adjustment, adjustment),
    ).fetchone()
    if not row:
        return None
    observations = get_conn().execute(
        """SELECT event_at AS timestamps, open, high, low, close, volume, amount
             FROM market_data_observation
            WHERE dataset='ohlcv' AND instrument=? AND frequency=?
              AND source_id=? AND adjustment_basis=?
              AND event_at >= ? AND event_at <= ?
            ORDER BY event_at""",
        (normalized_code, frequency, row["source_id"], row["adjustment_basis"],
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


def _as_float(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if pd.notna(number) and math.isfinite(number) else None
