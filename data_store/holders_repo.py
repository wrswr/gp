"""Holders repository: top10 float holders + holder number.

Tables: top10_floatholders, stk_holdernumber.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

import pandas as pd

from data_store.connection import get_conn


# --- top10_floatholders ---

_TOP10_FIELDS = (
    "ts_code", "end_date", "holder_rank", "holder_name",
    "hold_amount", "hold_ratio", "change_type", "change_amount",
)
_TOP10_PK = ("ts_code", "end_date", "holder_rank")


def _code_aliases(ts_code: str) -> tuple[str, ...]:
    """Return canonical and legacy code keys without changing stored rows.

    Historical imports exist under both ``600460`` and ``600460.SH``. The
    review page must read the same instrument across those keys, but it must
    never combine two batches for the same report date.
    """
    text = str(ts_code or "").strip().upper()
    core = text.split(".", 1)[0]
    if not re.fullmatch(r"\d{6}", core):
        return (text,) if text else ()
    supplied_suffix = text.split(".", 1)[1] if "." in text else ""
    if supplied_suffix in {"SH", "SZ", "BJ"}:
        exchange = supplied_suffix
    elif core.startswith("6"):
        exchange = "SH"
    elif core.startswith(("0", "1", "2", "3")):
        exchange = "SZ"
    elif core.startswith(("4", "8", "9")):
        exchange = "BJ"
    else:
        return tuple(dict.fromkeys((text, core)))
    canonical = f"{core}.{exchange}"
    return tuple(dict.fromkeys((canonical, core, text)))


def _date_key(value) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[:8] if len(digits) >= 8 else ""


def _iso_date(value) -> str:
    key = _date_key(value)
    return f"{key[:4]}-{key[4:6]}-{key[6:8]}" if len(key) == 8 else str(value or "")


def _row_signature(frame: pd.DataFrame, columns: tuple[str, ...]) -> tuple:
    def value_key(value):
        try:
            if pd.isna(value):
                return None
        except (TypeError, ValueError):
            pass
        return value.item() if hasattr(value, "item") else value
    rows = [tuple(value_key(row[c]) for c in columns) for _, row in frame.iterrows()]
    return tuple(sorted(rows, key=repr))


def _select_alias_batches(frame: pd.DataFrame, *, period_column: str,
                          payload_columns: tuple[str, ...], aliases: tuple[str, ...]):
    """Choose one complete code-key batch per date and retain conflict evidence."""
    if frame.empty:
        frame.attrs["code_alias_conflicts"] = []
        return frame
    frame = frame.copy()
    frame["_period_key"] = frame[period_column].map(_date_key)
    frame = frame[frame["_period_key"] != ""].copy()
    priority = {code: index for index, code in enumerate(aliases)}
    selected, conflicts = [], []
    for period_key, period_rows in frame.groupby("_period_key", sort=False):
        batches = [batch for _, batch in period_rows.groupby("ts_code", sort=False)]
        signatures = {_row_signature(batch, payload_columns) for batch in batches}
        if len(batches) > 1 and len(signatures) > 1:
            conflicts.append(_iso_date(period_key))
        def quality(batch):
            return (
                len(batch),
                sum(pd.notna(value) for value in batch.get("hold_amount", [])),
                sum(pd.notna(value) for value in batch.get("hold_ratio", [])),
                -priority.get(str(batch.iloc[0]["ts_code"]), len(priority)),
            )
        selected.append(max(batches, key=quality))
    result = pd.concat(selected, ignore_index=True)
    result[period_column] = result[period_column].map(_iso_date)
    result = result.drop(columns=["_period_key"], errors="ignore")
    result = result.sort_values([period_column, "holder_rank"], ascending=[False, True])
    result.attrs["code_alias_conflicts"] = conflicts
    return result.reset_index(drop=True)


def upsert_top10(rows: List[Dict]) -> int:
    """Insert or update top10 float holder rows."""
    if not rows:
        return 0
    placeholders = ",".join("?" * len(_TOP10_FIELDS))
    set_clause = ", ".join(
        f"{c}=excluded.{c}" for c in _TOP10_FIELDS if c not in _TOP10_PK
    )
    values = [
        tuple(_to_native(r.get(c)) for c in _TOP10_FIELDS) for r in rows
    ]
    cur = get_conn().executemany(
        f"""
        INSERT INTO top10_floatholders({",".join(_TOP10_FIELDS)}) VALUES({placeholders})
        ON CONFLICT({",".join(_TOP10_PK)}) DO UPDATE SET {set_clause}
        """,
        values,
    )
    return cur.rowcount if cur.rowcount else len(values)


def get_top10(ts_code: str, end_date: Optional[str] = None) -> pd.DataFrame:
    """Read one unmerged batch per report date across bare/suffixed stock codes."""
    aliases = _code_aliases(ts_code)
    if not aliases:
        return pd.DataFrame(columns=list(_TOP10_FIELDS))
    marks = ",".join("?" for _ in aliases)
    frame = pd.read_sql_query(
        f"SELECT {','.join(_TOP10_FIELDS)} FROM top10_floatholders "
        f"WHERE ts_code IN ({marks})",
        get_conn(), params=aliases,
    )
    if frame.empty:
        return frame
    if end_date:
        requested_key = _date_key(end_date)
        frame = frame[frame["end_date"].map(_date_key) == requested_key]
    result = _select_alias_batches(
        frame, period_column="end_date",
        payload_columns=("holder_rank", "holder_name", "hold_amount", "hold_ratio", "change_type", "change_amount"),
        aliases=aliases,
    )
    if end_date and not result.empty:
        result = result[result["end_date"] == _iso_date(end_date)].reset_index(drop=True)
        result.attrs["code_alias_conflicts"] = _select_alias_batches(
            frame, period_column="end_date",
            payload_columns=("holder_rank", "holder_name", "hold_amount", "hold_ratio", "change_type", "change_amount"),
            aliases=aliases,
        ).attrs.get("code_alias_conflicts", [])
    return result


def latest_top10(ts_code: str) -> pd.DataFrame:
    """Return the most recent period's top10 holders."""
    frame = get_top10(ts_code)
    if frame.empty:
        return pd.DataFrame(columns=list(_TOP10_FIELDS))
    latest = frame.iloc[0]["end_date"]
    result = frame[frame["end_date"] == latest].reset_index(drop=True)
    result.attrs["code_alias_conflicts"] = frame.attrs.get("code_alias_conflicts", [])
    return result


# --- stk_holdernumber ---

_HN_FIELDS = ("ts_code", "end_date", "holder_num", "avg_hold", "pct_change")
_HN_PK = ("ts_code", "end_date")


def upsert_holdernumber(rows: List[Dict]) -> int:
    """Insert or update holder number rows."""
    if not rows:
        return 0
    placeholders = ",".join("?" * len(_HN_FIELDS))
    set_clause = ", ".join(
        f"{c}=excluded.{c}" for c in _HN_FIELDS if c not in _HN_PK
    )
    values = [
        tuple(_to_native(r.get(c)) for c in _HN_FIELDS) for r in rows
    ]
    cur = get_conn().executemany(
        f"""
        INSERT INTO stk_holdernumber({",".join(_HN_FIELDS)}) VALUES({placeholders})
        ON CONFLICT({",".join(_HN_PK)}) DO UPDATE SET {set_clause}
        """,
        values,
    )
    return cur.rowcount if cur.rowcount else len(values)


def get_holdernumber_history(ts_code: str) -> pd.DataFrame:
    """Get one report-date row per instrument across bare/suffixed code keys."""
    aliases = _code_aliases(ts_code)
    if not aliases:
        return pd.DataFrame(columns=list(_HN_FIELDS))
    marks = ",".join("?" for _ in aliases)
    frame = pd.read_sql_query(
        f"SELECT {','.join(_HN_FIELDS)} FROM stk_holdernumber "
        f"WHERE ts_code IN ({marks})",
        get_conn(), params=aliases,
    )
    if frame.empty:
        return frame
    frame = frame.copy()
    frame["_period_key"] = frame["end_date"].map(_date_key)
    priority = {code: index for index, code in enumerate(aliases)}
    conflicts = []
    chosen = []
    for period_key, group in frame[frame["_period_key"] != ""].groupby("_period_key", sort=False):
        batches = [rows for _, rows in group.groupby("ts_code", sort=False)]
        signatures = {
            _row_signature(rows, ("holder_num", "avg_hold", "pct_change")) for rows in batches
        }
        if len(batches) > 1 and len(signatures) > 1:
            conflicts.append(_iso_date(period_key))
        chosen.append(min(batches, key=lambda rows: priority.get(str(rows.iloc[0]["ts_code"]), len(priority))).iloc[0])
    result = pd.DataFrame(chosen, columns=[*frame.columns]).drop(columns=["_period_key"], errors="ignore")
    result["end_date"] = result["end_date"].map(_iso_date)
    result = result.sort_values("end_date", ascending=False).reset_index(drop=True)
    result.attrs["code_alias_conflicts"] = conflicts
    return result


def latest_holdernumber(ts_code: str) -> Optional[Dict]:
    """Return the most recent holder number row as a dict, or None."""
    row = get_conn().execute(
        f"SELECT {','.join(_HN_FIELDS)} FROM stk_holdernumber "
        "WHERE ts_code=? ORDER BY end_date DESC LIMIT 1",
        (ts_code,),
    ).fetchone()
    if not row:
        return None
    return dict(zip(_HN_FIELDS, row))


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
