"""Append-only structured storage for Tushare ``pledge_stat`` snapshots.

This dataset is separate from pledge event details. ``end_date`` is the
provider's statistics date, not an announcement date. Provider responses do
not establish complete coverage, so this repository never marks coverage as
complete or an empty response as verified empty.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from datetime import date, datetime, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from data_store.connection import get_conn

_FIELDS = ("pledge_count", "unrest_pledge", "rest_pledge", "total_share", "pledge_ratio")
_STATUSES = {"observed", "unverified", "invalid", "unavailable", "stale"}


class PledgeStatObservationConflict(ValueError):
    """One observation identity was replayed with different contents."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _code(value: Any) -> str:
    text = str(value or "").strip().upper()
    match = re.fullmatch(r"(\d{6})(?:\.(SH|SZ|BJ))?", text)
    if not match:
        raise ValueError("pledge_stat_security_code_invalid")
    return match.group(1)


def _ts_code(value: Any, expected_code: str) -> str:
    text = str(value or "").strip().upper()
    match = re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", text)
    if not match or match.group(1) != expected_code:
        raise ValueError("pledge_stat_provider_security_identity_mismatch")
    to_ts_code = _to_ts_code_local

    if text != to_ts_code(expected_code):
        raise ValueError("pledge_stat_provider_security_identity_mismatch")
    return text


def _day(value: Any, field: str) -> str:
    text = str(value or "").strip()
    digits = re.sub(r"\D", "", text)
    if len(digits) == 8:
        text = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"pledge_stat_{field}_invalid") from exc


def _aware_utc(value: Any) -> str:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("pledge_stat_received_at_invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("pledge_stat_received_at_timezone_missing")
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _number(value: Any, field: str, *, integer: bool = False, maximum: float | None = None) -> int | float:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"pledge_stat_{field}_invalid")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"pledge_stat_{field}_invalid") from exc
    if not math.isfinite(number) or number < 0 or (maximum is not None and number > maximum):
        raise ValueError(f"pledge_stat_{field}_invalid")
    if integer:
        if not number.is_integer():
            raise ValueError(f"pledge_stat_{field}_must_be_integer")
        return int(number)
    return number


def append_observation(
    *, code: str,
    query_end_date: str,
    source_id: str,
    source_contract_version: str,
    received_at: str,
    data_status: str,
    rows: Iterable[dict[str, Any]] = (),
    reason_code: str | None = None,
    source_payload: Any = None,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Atomically append one provider observation and its structured rows.

    The endpoint documents a per-call maximum, but no completeness manifest.
    Consequently ``coverage_complete`` is stored as false for every record.
    """
    code6 = _code(code)
    cutoff = _day(query_end_date, "query_end_date")
    status = str(data_status or "").strip()
    if status not in _STATUSES:
        raise ValueError("pledge_stat_data_status_invalid")
    if not str(source_id or "").strip() or not str(source_contract_version or "").strip():
        raise ValueError("pledge_stat_source_contract_missing")
    received = _aware_utc(received_at)
    raw_rows = [dict(item) for item in rows]
    if len(raw_rows) > 1000:
        raise ValueError("pledge_stat_provider_row_limit_exceeded")
    if status == "observed" and not raw_rows:
        raise ValueError("pledge_stat_observed_requires_rows")
    if status != "observed" and raw_rows:
        raise ValueError("pledge_stat_non_observed_cannot_have_rows")

    normalized: list[dict[str, Any]] = []
    seen_days: set[str] = set()
    for item in raw_rows:
        _ts_code(item.get("ts_code"), code6)
        row_day = _day(item.get("end_date"), "end_date")
        if row_day != cutoff:
            raise ValueError("pledge_stat_row_end_date_mismatch")
        if row_day in seen_days:
            raise ValueError("pledge_stat_duplicate_end_date")
        seen_days.add(row_day)
        row = {
            "code": code6,
            "end_date": row_day,
            "pledge_count": _number(item.get("pledge_count"), "pledge_count", integer=True),
            "unrest_pledge": _number(item.get("unrest_pledge"), "unrest_pledge"),
            "rest_pledge": _number(item.get("rest_pledge"), "rest_pledge"),
            "total_share": _number(item.get("total_share"), "total_share"),
            "pledge_ratio": _number(item.get("pledge_ratio"), "pledge_ratio", maximum=100),
            "raw_payload_json": _canonical(item),
        }
        normalized.append(row)

    payload_hash = _sha256(source_payload if source_payload is not None else raw_rows)
    identity = {
        "code": code6, "query_end_date": cutoff, "source_id": source_id,
        "source_contract_version": source_contract_version, "received_at": received,
    }
    observation_id = _sha256(identity)
    manifest = {
        **identity, "payload_sha256": payload_hash, "data_status": status,
        "coverage_complete": False, "source_row_count": len(normalized),
        "reason_code": reason_code,
    }
    database = conn if conn is not None else get_conn()
    database.execute("BEGIN IMMEDIATE")
    try:
        existing = database.execute(
            "SELECT payload_sha256,manifest_json FROM tushare_pledge_stat_observation WHERE observation_id=?",
            (observation_id,),
        ).fetchone()
        if existing:
            if existing[0] != payload_hash or existing[1] != _canonical(manifest):
                raise PledgeStatObservationConflict("pledge_stat_observation_replay_conflict")
            database.execute("COMMIT")
            return {"status": "duplicate", "observation_id": observation_id, "row_count": len(normalized)}

        database.execute(
            """INSERT INTO tushare_pledge_stat_observation
               (observation_id,code,query_end_date,source_id,source_contract_version,received_at,
                data_status,coverage_complete,source_row_count,payload_sha256,reason_code,manifest_json)
               VALUES(?,?,?,?,?,?,?,0,?,?,?,?)""",
            (observation_id, code6, cutoff, source_id, source_contract_version, received,
             status, len(normalized), payload_hash, reason_code, _canonical(manifest)),
        )
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        for row in normalized:
            row_hash = _sha256({"observation_id": observation_id, **row})
            database.execute(
                """INSERT INTO tushare_pledge_stat_row
                   (row_sha256,observation_id,code,end_date,pledge_count,unrest_pledge,rest_pledge,
                    total_share,pledge_ratio,raw_payload_json,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (row_hash, observation_id, row["code"], row["end_date"], row["pledge_count"],
                 row["unrest_pledge"], row["rest_pledge"], row["total_share"],
                 row["pledge_ratio"], row["raw_payload_json"], now),
            )
        database.execute("COMMIT")
    except Exception:
        if database.in_transaction:
            database.execute("ROLLBACK")
        raise
    return {"status": status, "observation_id": observation_id, "row_count": len(normalized)}


def read_as_of(code: str, as_of_date: str | datetime, *, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    """Read the latest observation known by an as-of date or precise instant.

    Date-only values use Shanghai end-of-day. Timestamps must have a timezone
    and filter by actual UTC receipt time. A latest unverified/empty observation
    is returned as such without falling back to an older successful value.
    """
    code6 = _code(code)
    if isinstance(as_of_date, datetime):
        instant = as_of_date
    else:
        raw_as_of = str(as_of_date or "").strip()
        if "T" in raw_as_of or " " in raw_as_of:
            try:
                instant = datetime.fromisoformat(raw_as_of.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("pledge_stat_as_of_date_invalid") from exc
        else:
            as_of = _day(raw_as_of, "as_of_date")
            instant = datetime.combine(date.fromisoformat(as_of), datetime.max.time(), ZoneInfo("Asia/Shanghai"))
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("pledge_stat_as_of_timezone_missing")
    as_of = instant.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
    cutoff_utc = instant.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    database = conn if conn is not None else get_conn()
    observation = database.execute(
        """SELECT observation_id,query_end_date,source_id,source_contract_version,received_at,
                  data_status,coverage_complete,source_row_count,payload_sha256,reason_code
           FROM tushare_pledge_stat_observation
           WHERE code=? AND query_end_date<=? AND received_at<=?
           ORDER BY query_end_date DESC,received_at DESC,observation_id DESC LIMIT 1""",
        (code6, as_of, cutoff_utc),
    ).fetchone()
    if observation is None:
        return None
    keys = ("observation_id", "query_end_date", "source_id", "source_contract_version", "received_at",
            "data_status", "coverage_complete", "source_row_count", "payload_sha256", "reason_code")
    result = dict(zip(keys, observation))
    result["rows"] = []
    if result["data_status"] == "observed":
        records = database.execute(
            """SELECT code,end_date,pledge_count,unrest_pledge,rest_pledge,total_share,pledge_ratio,
                      raw_payload_json
               FROM tushare_pledge_stat_row WHERE observation_id=? ORDER BY end_date""",
            (result["observation_id"],),
        ).fetchall()
        row_keys = ("code", "end_date", "pledge_count", "unrest_pledge", "rest_pledge",
                    "total_share", "pledge_ratio", "raw_payload_json")
        to_ts_code = _to_ts_code_local

        result["rows"] = []
        for record in records:
            row = dict(zip(row_keys, record))
            row["ts_code"] = to_ts_code(row.pop("code"))
            result["rows"].append(row)
    return result

def _to_ts_code_local(code: str) -> str:
    clean = "".join(ch for ch in str(code or "") if ch.isdigit()).zfill(6)
    suffix = "SH" if clean.startswith(("6", "9")) else ("BJ" if clean.startswith(("4", "8", "92")) else "SZ")
    return f"{clean}.{suffix}"
