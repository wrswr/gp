"""Immutable-friendly historical daily turnover rate repository.

Stores per-(code, trade_date, source) historical turnover rate (%) records
separately from the single-snapshot ``daily_basic`` table so rolling 20-day
liquidity scoring can read exact point-in-time series without overwriting
prior trading dates.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Mapping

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
            or not received_at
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

    conn = get_conn()
    _ensure_table(conn)
    with conn:
        conn.executemany(
            """
            INSERT INTO turnover_rate_history
                (code, trade_date, turnover_rate, source, unit, as_of, received_at, contract_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(code, trade_date, source) DO UPDATE SET
                turnover_rate = excluded.turnover_rate,
                unit = excluded.unit,
                as_of = excluded.as_of,
                received_at = excluded.received_at,
                contract_version = excluded.contract_version
            """,
            valid_rows,
        )
    return {"status": "written", "written": len(valid_rows), "skipped": skipped}


def read_turnover_series(
    code: str,
    start_date: str,
    end_date: str,
    *,
    source: str | None = None,
) -> list[dict[str, Any]]:
    """Read strictly local PIT-bounded historical turnover_rate rows ordered by trade_date."""
    norm_code = normalize_stock_code(code)
    start_iso = str(start_date or "").strip()[:10]
    end_iso = str(end_date or "").strip()[:10]
    if not norm_code or len(start_iso) != 10 or len(end_iso) != 10:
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
        day = item["trade_date"]
        if day not in by_date:
            by_date[day] = item
    return [by_date[day] for day in sorted(by_date)]
