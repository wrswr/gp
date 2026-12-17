"""Immutable-friendly historical daily turnover rate repository.

Stores per-(code, trade_date, source) historical turnover rate (%) records
separately from the single-snapshot ``daily_basic`` table so rolling 20-day
liquidity scoring can read exact point-in-time series without overwriting
prior trading dates.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Mapping

from analysis.point_in_time_contract import parse_timestamp
from data_store.connection import get_conn, readonly_conn
from data_store.stock_universe import normalize_stock_code

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS turnover_rate_history (
    code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    turnover_rate REAL NOT NULL,
    source TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT 'pct',
    as_of TEXT NOT NULL,
    received_at TEXT NOT NULL,
    contract_version TEXT NOT NULL,
    PRIMARY KEY (code, trade_date, source)
);
CREATE INDEX IF NOT EXISTS idx_turnover_rate_history_code_date
    ON turnover_rate_history (code, trade_date);
"""


def _ensure_table(conn) -> None:
    conn.executescript(_SCHEMA_SQL)


def upsert_turnover_rows(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Persist validated historical turnover rate rows (unit='pct')."""
    valid_rows: list[tuple[str, str, float, str, str, str, str, str]] = []
    skipped = 0
    for row in rows:
        if not isinstance(row, Mapping):
            skipped += 1
            continue
        code = normalize_stock_code(row.get("code"))
        trade_date = str(row.get("trade_date") or "").strip()[:10]
        source = str(row.get("source") or "").strip()
        unit = str(row.get("unit") or "pct").strip()
        as_of = str(row.get("as_of") or trade_date).strip()
        received_at = str(row.get("received_at") or "").strip()
        contract_version = str(row.get("contract_version") or "").strip()
        try:
            rate = float(row.get("turnover_rate"))
        except (TypeError, ValueError, OverflowError):
            skipped += 1
            continue
        if (
            not code
            or len(trade_date) != 10
            or not source
            or parse_timestamp(received_at) is None
            or not contract_version
            or not math.isfinite(rate)
            or rate <= 0.0
            or rate > 100.0
        ):
            skipped += 1
            continue
        valid_rows.append((code, trade_date, rate, source, unit, as_of, received_at, contract_version))

    if not valid_rows:
        return {"status": "empty", "written": 0, "skipped": skipped}

    # Inspect the whole response before inserting any member of a key.
    # Otherwise input order would decide which conflicting value becomes history.
    grouped = {}
    batch_conflicts = {}
    duplicate_counts = {}
    identical = 0
    for row in valid_rows:
        key = (row[0], row[1], row[3])
        previous = grouped.get(key)
        if previous is None:
            grouped[key] = row
        elif (previous[2], previous[4], previous[5], previous[7]) != (row[2], row[4], row[5], row[7]):
            batch_conflicts[key] = {"code": key[0], "trade_date": key[1], "source": key[2],
                                    "reason": "conflicting_batch_observations"}
        else:
            duplicate_counts[key] = duplicate_counts.get(key, 0) + 1
            if parse_timestamp(row[6]) < parse_timestamp(previous[6]):
                grouped[key] = row
    identical = sum(n for key, n in duplicate_counts.items() if key not in batch_conflicts)

    conn = get_conn()
    _ensure_table(conn)
    written = 0
    conflicts = list(batch_conflicts.values())
    with conn:
        for key, row in grouped.items():
            if key in batch_conflicts:
                continue
            cursor = conn.execute(
                """INSERT OR IGNORE INTO turnover_rate_history
                   (code, trade_date, turnover_rate, source, unit, as_of, received_at, contract_version)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", row,
            )
            if cursor.rowcount:
                written += 1
                continue
            existing = conn.execute(
                """SELECT turnover_rate, unit, as_of, contract_version FROM turnover_rate_history
                   WHERE code=? AND trade_date=? AND source=?""", (row[0], row[1], row[3]),
            ).fetchone()
            if existing and tuple(existing) == (row[2], row[4], row[5], row[7]):
                identical += 1
            else:
                conflicts.append({"code": row[0], "trade_date": row[1], "source": row[3],
                                  "reason": "conflicting_existing_observation"})
    return {"status": "conflict" if conflicts else "written", "written": written,
            "identical_existing": identical, "conflicts": conflicts, "skipped": skipped}


def read_turnover_series(
    code: str,
    start_date: str,
    end_date: str,
    *,
    source: str | None = None,
    received_at_cutoff: str | None = None,
) -> list[dict[str, Any]]:
    """Read strictly local PIT-bounded historical turnover_rate rows ordered by trade_date."""
    norm_code = normalize_stock_code(code)
    start_iso = str(start_date or "").strip()[:10]
    end_iso = str(end_date or "").strip()[:10]
    if not norm_code or len(start_iso) != 10 or len(end_iso) != 10:
        return []
    cutoff = parse_timestamp(received_at_cutoff)
    if received_at_cutoff is not None and cutoff is None:
        return []
    with readonly_conn() as conn:
        if conn is None:
            return []
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='turnover_rate_history'"
        ).fetchone()
        if not exists:
            return []
        if source:
            rows = conn.execute(
                """
                SELECT code, trade_date, turnover_rate, source, unit, as_of, received_at, contract_version
                FROM turnover_rate_history
                WHERE code = ? AND trade_date >= ? AND trade_date <= ? AND source = ?
                ORDER BY trade_date ASC
                """,
                (norm_code, start_iso, end_iso, source),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT code, trade_date, turnover_rate, source, unit, as_of, received_at, contract_version
                FROM turnover_rate_history
                WHERE code = ? AND trade_date >= ? AND trade_date <= ?
                ORDER BY trade_date ASC, received_at DESC
                """,
                (norm_code, start_iso, end_iso),
            ).fetchall()
    # Deduplicate per trade_date keeping the latest received_at from a single row
    by_date: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = dict(row)
        received = parse_timestamp(item.get("received_at"))
        if cutoff is not None and (received is None or received > cutoff):
            continue
        day = item["trade_date"]
        if day not in by_date:
            by_date[day] = item
    return [by_date[day] for day in sorted(by_date)]


def turnover_observation_error(row, code, day, contract_version, *, cutoff=None):
    """Validate a stored observation before counting it for an EOD cohort."""
    if not isinstance(row, Mapping) or normalize_stock_code(row.get("code")) != code:
        return "turnover_code_mismatch"
    if (row.get("trade_date") != day or row.get("as_of") != day
            or row.get("source") != "baostock" or row.get("unit") != "pct"
            or row.get("contract_version") != contract_version):
        return "turnover_contract_mismatch"
    try:
        value = float(row.get("turnover_rate"))
    except (TypeError, ValueError, OverflowError):
        return "turnover_value_invalid"
    if isinstance(row.get("turnover_rate"), bool) or not math.isfinite(value) or not 0 < value <= 100:
        return "turnover_value_invalid"
    received = parse_timestamp(row.get("received_at"))
    if received is None:
        return "turnover_received_at_unverified"
    if cutoff is not None:
        upper = parse_timestamp(cutoff)
        if upper is None:
            return "turnover_cutoff_unverified"
        if received > upper:
            return "turnover_received_after_cutoff"
    return None
