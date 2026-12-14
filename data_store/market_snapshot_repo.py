"""Full-market daily price (market_daily) + flow (market_flow_daily) repos."""
from __future__ import annotations

from typing import Iterable, Optional

import pandas as pd

from data_store.connection import get_conn


_DAILY_FIELDS = (
    "ts_code", "trade_date",
    "open", "high", "low", "close", "pre_close",
    "change", "pct_chg",
    "vol", "amount",
)

_FLOW_FIELDS = (
    "trade_date", "ts_code", "name", "pct_change", "close",
    "net_amount", "net_amount_rate",
    "buy_elg_amount", "buy_elg_amount_rate",
    "buy_lg_amount",  "buy_lg_amount_rate",
    "buy_md_amount",  "buy_md_amount_rate",
    "buy_sm_amount",  "buy_sm_amount_rate", "source", "detail_level",
)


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


def _upsert_generic(
    table: str, fields: tuple, key_cols: tuple, df: pd.DataFrame, *, preserve_existing_on_null: bool = False,
) -> int:
    if df is None or df.empty:
        return 0
    work = df.copy()
    for col in fields:
        if col not in work.columns:
            work[col] = None
    for col in key_cols:
        work[col] = work[col].astype(str)
    rows: Iterable = (tuple(_to_native(getattr(r, c)) for c in fields) for r in work.itertuples(index=False))
    placeholders = ",".join("?" * len(fields))
    if preserve_existing_on_null:
        set_clause = ", ".join(
            f"{c}=COALESCE(excluded.{c},{table}.{c})" for c in fields if c not in key_cols
        )
    else:
        set_clause = ", ".join(f"{c}=excluded.{c}" for c in fields if c not in key_cols)
    conflict_cols = ",".join(key_cols)
    cur = get_conn().executemany(
        f"""
        INSERT INTO {table}({",".join(fields)}) VALUES({placeholders})
        ON CONFLICT({conflict_cols}) DO UPDATE SET {set_clause}
        """,
        list(rows),
    )
    return cur.rowcount if cur.rowcount is not None else len(work)


def upsert_daily_df(df: pd.DataFrame) -> int:
    # A later fallback source may omit amount/pct_chg. Preserve known local
    # values instead of replacing them with NULL during the repair upsert.
    return _upsert_generic(
        "market_daily", _DAILY_FIELDS, ("ts_code", "trade_date"), df,
        preserve_existing_on_null=True,
    )


def upsert_flow_df(df: pd.DataFrame) -> int:
    return _upsert_generic(
        "market_flow_daily", _FLOW_FIELDS, ("trade_date", "ts_code"), df,
        preserve_existing_on_null=True,
    )


def get_daily(date: str) -> pd.DataFrame:
    return pd.read_sql_query(
        f"SELECT {','.join(_DAILY_FIELDS)} FROM market_daily WHERE trade_date=?",
        get_conn(),
        params=(str(date),),
    )


def get_flow(date: str) -> pd.DataFrame:
    return pd.read_sql_query(
        f"SELECT {','.join(_FLOW_FIELDS)} FROM market_flow_daily WHERE trade_date=?",
        get_conn(),
        params=(str(date),),
    )


def get_flow_by_code(ts_code: str, limit: Optional[int] = None) -> pd.DataFrame:
    """单只个股的资金流历史，按 trade_date 降序（最新在前）。供 CapitalFlowAnalyzer 复用（E5）。"""
    sql = f"SELECT {','.join(_FLOW_FIELDS)} FROM market_flow_daily WHERE ts_code=? ORDER BY trade_date DESC"
    params: tuple = (str(ts_code),)
    if limit:
        sql += " LIMIT ?"
        params = (str(ts_code), int(limit))
    return pd.read_sql_query(sql, get_conn(), params=params)


def get_verified_pingan_flow_pairs(*, ts_code=None, ts_codes=None, trade_dates=None, connection=None) -> set[tuple[str, str]]:
    """Return (trade date, stock code) keys with matching rows and import evidence."""
    conn = connection if connection is not None else get_conn()
    sql = """
        SELECT f.trade_date, f.ts_code
        FROM market_flow_daily f
        JOIN moneyflow_dc m
          ON m.trade_date=f.trade_date AND m.ts_code=f.ts_code AND m.top_n=0
        JOIN json_each(CASE WHEN json_valid(m.raw_json) THEN m.raw_json ELSE '{}' END) evidence
          ON evidence.key='terminal_file_sha256'
        WHERE f.source='pingan_terminal'
          AND f.detail_level='large_mid_small; super_large_unavailable'
          AND typeof(evidence.value)='text' AND length(evidence.value)=64
          AND evidence.value NOT GLOB '*[^0-9a-f]*'
          AND json_extract(CASE WHEN json_valid(m.raw_json) THEN m.raw_json ELSE '{}' END,
                           '$.source')='pingan_terminal'
          AND datetime(json_extract(CASE WHEN json_valid(m.raw_json) THEN m.raw_json ELSE '{}' END,
                                    '$.terminal_imported_at')) IS NOT NULL
          AND f.close=m.close AND f.pct_change=m.pct_change AND f.net_amount=m.net_amount
          AND f.buy_elg_amount IS NULL AND m.buy_elg_amount IS NULL
          AND f.buy_lg_amount=m.buy_lg_amount AND f.buy_md_amount=m.buy_md_amount
          AND f.buy_sm_amount=m.buy_sm_amount
        """
    params = []
    if ts_code is not None:
        if ts_codes is not None:
            raise ValueError("pass either ts_code or ts_codes, not both")
        # Keep the verification join selective: without the explicit m-side
        # predicate SQLite may scan every top_n=0 money-flow row before
        # joining to the per-stock market_flow_daily index.
        sql += " AND f.ts_code=? AND m.ts_code=?"
        params.extend((str(ts_code), str(ts_code)))
    elif ts_codes is not None:
        codes = tuple(dict.fromkeys(str(code) for code in ts_codes if str(code)))
        if not codes:
            return set()
        placeholders = ",".join("?" for _ in codes)
        # The two tables are joined on the full exchange-qualified code. Put
        # the candidate restriction on both sides so SQLite can use the
        # composite (trade_date, ts_code[, top_n]) keys instead of validating
        # every stock's JSON import evidence for the requested dates.
        sql += f" AND f.ts_code IN ({placeholders}) AND m.ts_code IN ({placeholders})"
        params.extend(codes)
        params.extend(codes)
    if trade_dates is not None:
        dates = tuple(trade_dates)
        if not dates:
            return set()
        sql += " AND f.trade_date IN (" + ",".join("?" for _ in dates) + ")"
        params.extend(dates)
    return {(str(day), str(code)) for day, code in conn.execute(sql, params)}


def get_verified_pingan_flow_keys(ts_code: str) -> set[str]:
    """Return the dates of paired PingAn observations with import evidence."""
    rows = get_verified_pingan_flow_pairs(ts_code=ts_code)
    return {str(row[0]) for row in rows}


def get_verified_pingan_flow_observation(ts_code: str, trade_date: str) -> dict | None:
    import json

    conn = get_conn()
    if not get_verified_pingan_flow_pairs(
        ts_code=ts_code, trade_dates=(trade_date,), connection=conn
    ):
        return None
    row = conn.execute(
        """SELECT f.buy_lg_amount, m.raw_json FROM market_flow_daily f
           JOIN moneyflow_dc m USING (trade_date, ts_code)
           WHERE f.trade_date=? AND f.ts_code=? AND f.source='pingan_terminal' AND m.top_n=0""",
        (trade_date, ts_code),
    ).fetchone()
    if row is None:
        return None
    raw = json.loads(row[1])
    return {
        "trade_date": trade_date,
        "large_net_cny": float(row[0]) * 10000,
        "file_sha256": raw.get("terminal_file_sha256"),
        "captured_at": raw.get("terminal_flow_captured_at"),
        "imported_at": raw.get("terminal_imported_at"),
    }


def get_pingan_flow_conflict_count(ts_code: str, trade_date: str) -> int:
    """Number of preserved PingAn observations awaiting reconciliation for this key."""
    row = get_conn().execute(
        "SELECT COUNT(*) FROM pingan_flow_conflict_observation WHERE ts_code=? AND trade_date=?",
        (ts_code, trade_date),
    ).fetchone()
    return int(row[0])


def daily_count() -> int:
    row = get_conn().execute("SELECT COUNT(*) FROM market_daily").fetchone()
    return int(row[0]) if row else 0


def flow_count() -> int:
    row = get_conn().execute("SELECT COUNT(*) FROM market_flow_daily").fetchone()
    return int(row[0]) if row else 0
