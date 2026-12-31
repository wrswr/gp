"""Source-preserving daily valuation observations.

Unlike ``daily_basic``, this table allows different provider contracts and
provider revisions to coexist for the same symbol/session. Each row keeps the
provider date, receipt time and source payload hash; readers must choose an
explicit source and point-in-time date.
"""
from __future__ import annotations

import hashlib
import json
import math
import datetime as _dt
from typing import Any, Iterable, Mapping

from data_store.connection import get_conn, readonly_conn
from data_store.sqlite_atomic import atomic_savepoint, execute_statements
from data_store.stock_universe import normalize_stock_code


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS daily_valuation_observation (
    code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    source TEXT NOT NULL,
    contract_version TEXT NOT NULL,
    pe_ttm REAL,
    pb_mrq REAL,
    ps_ttm REAL,
    turnover_rate REAL,
    turnover_unit TEXT NOT NULL DEFAULT 'pct',
    as_of TEXT NOT NULL,
    received_at TEXT NOT NULL,
    source_url TEXT NOT NULL,
    raw_payload_sha256 TEXT NOT NULL,
    PRIMARY KEY (code, trade_date, source, contract_version, raw_payload_sha256)
);
CREATE INDEX IF NOT EXISTS idx_daily_valuation_code_date
    ON daily_valuation_observation (code, trade_date DESC, source);
"""


def _ensure_table(conn) -> None:
    execute_statements(conn, _SCHEMA_SQL)


def _aware_utc(value: Any) -> _dt.datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(_dt.timezone.utc)


def upsert_daily_valuation_rows(rows: Iterable[Mapping[str, Any]]) -> dict[str, int | str]:
    """Append validated observations, preserving same-day provider revisions."""
    accepted: list[tuple[Any, ...]] = []
    skipped = 0
    for row in rows:
        if not isinstance(row, Mapping):
            skipped += 1
            continue
        code = normalize_stock_code(row.get("code"))
        day = str(row.get("trade_date") or "").strip()[:10]
        source = str(row.get("source") or "").strip()
        contract = str(row.get("contract_version") or "").strip()
        as_of = str(row.get("as_of") or "").strip()[:10]
        received_at = str(row.get("received_at") or "").strip()
        source_url = str(row.get("source_url") or "").strip()
        digest = str(row.get("raw_payload_sha256") or "").strip().lower()
        try:
            values = [
                None if row.get(key) is None else float(row[key])
                for key in ("pe_ttm", "pb_mrq", "ps_ttm", "turnover_rate")
            ]
        except (TypeError, ValueError, OverflowError):
            skipped += 1
            continue
        if (
            not code or len(day) != 10 or as_of != day or not source or not contract
            or not received_at or not source_url or len(digest) != 64
            or not any(value is not None for value in values)
            or any(value is not None and not math.isfinite(value) for value in values)
        ):
            skipped += 1
            continue
        pe_ttm, pb_mrq, ps_ttm, turnover_rate = values
        # Preserve negative PB (pb_mrq < 0) so mine_sweeper insolvency detection works.
        if pb_mrq is not None and pb_mrq == 0:
            pb_mrq = None
        if ps_ttm is not None and ps_ttm <= 0:
            ps_ttm = None
        if turnover_rate is not None and not 0 < turnover_rate <= 100:
            turnover_rate = None
        if all(value is None for value in (pe_ttm, pb_mrq, ps_ttm, turnover_rate)):
            skipped += 1
            continue
        accepted.append((
            code, day, source, contract, pe_ttm, pb_mrq, ps_ttm,
            turnover_rate, str(row.get("turnover_unit") or "pct"), as_of,
            received_at, source_url, digest,
        ))
    if not accepted:
        return {"status": "empty", "written": 0, "skipped": skipped}

    conn = get_conn()
    with atomic_savepoint(conn):
        _ensure_table(conn)
        conn.executemany(
            """INSERT OR IGNORE INTO daily_valuation_observation
               (code, trade_date, source, contract_version, pe_ttm, pb_mrq, ps_ttm,
                turnover_rate, turnover_unit, as_of, received_at, source_url,
                raw_payload_sha256)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            accepted,
        )
    return {"status": "written", "written": len(accepted), "skipped": skipped}


def read_daily_valuation(
    code: str,
    start_date: str,
    end_date: str,
    *,
    source: str | None = None,
    received_at_cutoff: str | None = None,
) -> list[dict[str, Any]]:
    """Read local rows, optionally excluding versions received after a PIT cutoff.

    A cutoff must be timezone-aware. Rows with missing/naive receipt timestamps
    are ineligible when a cutoff is requested; the reader never guesses their
    timezone or promotes a later provider revision into a historical view.
    """
    normalized = normalize_stock_code(code)
    start = str(start_date or "").strip()[:10]
    end = str(end_date or "").strip()[:10]
    if not normalized or len(start) != 10 or len(end) != 10 or start > end:
        return []
    cutoff = _aware_utc(received_at_cutoff) if received_at_cutoff is not None else None
    if received_at_cutoff is not None and cutoff is None:
        return []
    with readonly_conn() as conn:
        if conn is None:
            return []
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_valuation_observation'"
        ).fetchone()
        if not exists:
            return []
        sql = """SELECT code, trade_date, source, contract_version, pe_ttm, pb_mrq,
                        ps_ttm, turnover_rate, turnover_unit, as_of, received_at,
                        source_url, raw_payload_sha256
                 FROM daily_valuation_observation
                 WHERE code=? AND trade_date>=? AND trade_date<=?"""
        params: tuple[Any, ...] = (normalized, start, end)
        if source:
            sql += " AND source=?"
            params += (str(source),)
        sql += " ORDER BY trade_date ASC, received_at DESC"
        rows = conn.execute(sql, params).fetchall()
    by_date: dict[str, dict[str, Any]] = {}
    received_by_date: dict[str, _dt.datetime | None] = {}
    for row in rows:
        item = dict(row)
        received = _aware_utc(item.get("received_at"))
        if cutoff is not None and (received is None or received > cutoff):
            continue
        day = item["trade_date"]
        previous = by_date.get(day)
        previous_received = received_by_date.get(day)
        if previous is None:
            by_date[day] = item
            received_by_date[day] = received
        elif received is not None and (previous_received is None or received > previous_received):
            by_date[day] = item
            received_by_date[day] = received
        elif (received is None and previous_received is None
              and str(item.get("received_at") or "") > str(previous.get("received_at") or "")):
            by_date[day] = item
    return [by_date[day] for day in sorted(by_date)]


def read_daily_valuation_for_date(
    code: str, trade_date: str, *, source: str = "baostock",
    received_at_cutoff: str | None = None,
) -> dict[str, Any] | None:
    rows = read_daily_valuation(
        code, trade_date, trade_date, source=source,
        received_at_cutoff=received_at_cutoff,
    )
    return rows[-1] if rows else None
