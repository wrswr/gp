"""Daily basic (valuation/turnover) market snapshot repository."""
from __future__ import annotations

import datetime as dt
from typing import Optional

import pandas as pd

from data_store.connection import get_conn
from data_store.sqlite_atomic import atomic_savepoint


_FIELDS = (
    "ts_code", "trade_date",
    "close", "turnover_rate", "turnover_rate_f", "volume_ratio",
    "pe", "pe_ttm", "pb", "ps", "ps_ttm",
    "dv_ratio", "dv_ttm",
    "total_share", "float_share", "free_share",
    "total_mv", "circ_mv",
)


def upsert_df(df: pd.DataFrame) -> int:
    """Keep one latest daily-basic snapshot per symbol.

    ``daily_basic`` is used as a current valuation snapshot, not a historical
    backtest series. For each symbol, only the newest incoming date is applied;
    older stored dates are removed when a newer (or same-date replacement)
    arrives. An older import cannot roll the current snapshot backwards.
    """
    if df is None or df.empty:
        return 0
    work = df.copy()
    for col in _FIELDS:
        if col not in work.columns:
            work[col] = None
    work["ts_code"] = work["ts_code"].fillna("").astype(str).str.strip().str.upper()
    work["trade_date"] = work["trade_date"].map(_trade_date_key)
    work = work[(work["ts_code"] != "") & work["trade_date"].ne("")].copy()
    if work.empty:
        return 0

    conn = get_conn()
    # Acquire the writer lock before reading the current snapshot.
    with atomic_savepoint(conn):
        conn.execute("UPDATE daily_basic SET ts_code=ts_code WHERE 0")
        # This table is a current valuation snapshot, not a historical series.
        # Reject stale provider batches at ingestion so cleared old values cannot
        # be repopulated by a delayed sync job.
        fresh_dates = _fresh_snapshot_dates(
            work["trade_date"].unique().tolist(), conn=conn,
            as_of=dt.date.today(), max_trading_sessions=1,
        )
        work = work[work["trade_date"].isin(fresh_dates)].copy()
        if work.empty:
            return 0
        work = (work.sort_values(["ts_code", "trade_date"], kind="mergesort")
                     .drop_duplicates("ts_code", keep="last"))

        current_dates = {
            str(row[0]): str(row[1] or "")
            for row in conn.execute(
                "SELECT ts_code, MAX(REPLACE(trade_date, '-', '')) FROM daily_basic GROUP BY ts_code"
            )
        }
        work = work[
            work.apply(
                lambda row: current_dates.get(row["ts_code"], "") <= row["trade_date"],
                axis=1,
            )
        ].copy()
        if work.empty:
            return 0

        rows = [
            tuple(_to_native(getattr(row, col)) for col in _FIELDS)
            for row in work.itertuples(index=False)
        ]
        delete_rows = list(zip(work["ts_code"].tolist(), work["trade_date"].tolist()))
        placeholders = ",".join("?" * len(_FIELDS))
        set_clause = ", ".join(f"{c}=excluded.{c}" for c in _FIELDS if c not in ("ts_code", "trade_date"))
        conn.executemany(
            "DELETE FROM daily_basic WHERE ts_code=? AND REPLACE(trade_date, '-', '')<=?",
            delete_rows,
        )
        cur = conn.executemany(
            f"""
            INSERT INTO daily_basic({",".join(_FIELDS)}) VALUES({placeholders})
            ON CONFLICT(ts_code, trade_date) DO UPDATE SET {set_clause}
            """,
            rows,
        )
        return cur.rowcount if cur.rowcount is not None else len(work)


def clear_stale_values_before(trade_date: str) -> int:
    """Clear all numeric snapshot fields before a YYYYMMDD cutoff.

    Keep the symbol/date keys because the table also supplies the existing
    symbol roster to one maintenance job; old valuation/market values are
    removed and cannot leak into current analysis.
    """
    cutoff = _trade_date_key(trade_date)
    if not cutoff:
        raise ValueError("trade_date must be a valid YYYYMMDD date")
    value_fields = tuple(field for field in _FIELDS if field not in ("ts_code", "trade_date"))
    set_clause = ", ".join(f"{field}=NULL" for field in value_fields)
    any_value = " OR ".join(f"{field} IS NOT NULL" for field in value_fields)
    conn = get_conn()
    with conn:
        cur = conn.execute(
            f"UPDATE daily_basic SET {set_clause} "
            f"WHERE REPLACE(trade_date, '-', '')<? AND ({any_value})",
            (cutoff,),
        )
    return cur.rowcount if cur.rowcount is not None else 0


def get_for_date(trade_date: str) -> pd.DataFrame:
    return pd.read_sql_query(
        f"SELECT {','.join(_FIELDS)} FROM daily_basic WHERE trade_date=?",
        get_conn(),
        params=(str(trade_date),),
    )


def get_for_code(ts_code: str, limit: Optional[int] = None) -> pd.DataFrame:
    sql = f"SELECT {','.join(_FIELDS)} FROM daily_basic WHERE ts_code=? ORDER BY trade_date DESC"
    params: tuple = (ts_code,)
    if limit:
        sql += " LIMIT ?"
        params = (ts_code, int(limit))
    return pd.read_sql_query(sql, get_conn(), params=params)


def get_latest_fresh_for_code(
    ts_code: str,
    *,
    max_trading_sessions: int = 1,
    as_of: Optional[dt.date] = None,
) -> pd.DataFrame:
    """Return the latest valuation snapshot only while it is current enough.

    Daily-basic values are point-in-time market snapshots. A dated old row must
    not silently become today's PE/PB/capitalization merely because it is the
    newest row stored locally. Historical valuation series are not retained in
    this repository; current-analysis callers should use this freshness gate.
    """
    frame = get_for_code(ts_code, limit=1)
    if frame is None or frame.empty:
        return frame
    as_of = as_of or dt.date.today()
    raw_date = str(frame.iloc[0].get("trade_date") or "").strip()
    try:
        snapshot_date = (
            dt.datetime.strptime(raw_date, "%Y%m%d").date()
            if len(raw_date) == 8 and raw_date.isdigit()
            else dt.date.fromisoformat(raw_date[:10])
        )
    except ValueError:
        return frame.iloc[0:0].copy()
    if snapshot_date > as_of:
        return frame.iloc[0:0].copy()

    start_key = snapshot_date.strftime("%Y%m%d")
    end_key = as_of.strftime("%Y%m%d")
    try:
        row = get_conn().execute(
            """SELECT COUNT(*), SUM(CASE WHEN is_open=1 THEN 1 ELSE 0 END)
               FROM trade_calendar WHERE cal_date>? AND cal_date<=?""",
            (start_key, end_key),
        ).fetchone()
        calendar_rows = int(row[0] or 0) if row else 0
        session_age = int(row[1] or 0) if row else 0
    except Exception:
        calendar_rows = 0
        session_age = 0
    if calendar_rows == 0:
        session_age = len(pd.bdate_range(
            snapshot_date + dt.timedelta(days=1), as_of
        ))
    if session_age > max(0, int(max_trading_sessions)):
        return frame.iloc[0:0].copy()
    return frame


def count() -> int:
    row = get_conn().execute("SELECT COUNT(*) FROM daily_basic").fetchone()
    return int(row[0]) if row else 0


def _to_native(v):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, (int, float, str)):
        return v
    return str(v)


def _trade_date_key(value) -> str:
    """Normalize a provider date to YYYYMMDD, rejecting malformed values."""
    raw = "" if value is None else str(value).strip()
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) < 8:
        return ""
    key = digits[:8]
    try:
        dt.datetime.strptime(key, "%Y%m%d")
    except ValueError:
        return ""
    return key


def _fresh_snapshot_dates(
    trade_dates: list[str], *, conn, as_of: dt.date, max_trading_sessions: int,
) -> set[str]:
    """Return snapshot dates no more than N exchange sessions behind today."""
    accepted: set[str] = set()
    for key in trade_dates:
        try:
            snapshot = dt.datetime.strptime(str(key), "%Y%m%d").date()
        except (TypeError, ValueError):
            continue
        if snapshot > as_of:
            continue
        start_key, end_key = snapshot.strftime("%Y%m%d"), as_of.strftime("%Y%m%d")
        try:
            row = conn.execute(
                "SELECT SUM(CASE WHEN is_open=1 THEN 1 ELSE 0 END) "
                "FROM trade_calendar WHERE cal_date>? AND cal_date<=?",
                (start_key, end_key),
            ).fetchone()
            session_age = int(row[0] or 0) if row else 0
            calendar_available = bool(row and row[0] is not None)
        except Exception:
            session_age, calendar_available = 0, False
        if not calendar_available:
            session_age = len(pd.bdate_range(snapshot + dt.timedelta(days=1), as_of))
        if session_age <= max(0, int(max_trading_sessions)):
            accepted.add(start_key)
    return accepted
