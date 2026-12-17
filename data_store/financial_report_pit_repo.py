"""Explicit, append-only financial observations with publication and receipt clocks.

No timestamps are inferred from legacy report dates or mutable cache rows.
Callers must supply source-verified metadata captured at actual receipt.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from data_store.stock_universe import normalize_stock_code

_TYPES = {"balance", "income", "cashflow", "key_indicators", "report_summary"}


def _instant(value):
    try:
        parsed = dt.datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(dt.timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def _payload(value):
    if not isinstance(value, dict) or not value:
        raise ValueError("financial payload must be a nonempty object")
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def append_financial_observation(conn, *, code, statement_type, report_date, source,
                                 contract_version, source_url, published_at, received_at, payload):
    code = normalize_stock_code(code)
    published, received = _instant(published_at), _instant(received_at)
    try:
        period = dt.date.fromisoformat(str(report_date))
    except (ValueError, TypeError):
        raise ValueError("invalid report date") from None
    url = urlsplit(str(source_url or ""))
    if (not code or statement_type not in _TYPES or not str(source or "").strip()
        or not str(contract_version or "").strip() or url.scheme != "https" or not url.hostname
        or not published or not received or published > received
        or period > published.astimezone(ZoneInfo("Asia/Shanghai")).date()):
        raise ValueError("invalid financial provenance or timestamps")
    body = _payload(payload)
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    conn.execute("""INSERT OR IGNORE INTO financial_report_observation
        (code,statement_type,report_date,source,contract_version,source_url,published_at,received_at,payload_json,payload_sha256)
        VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (code, statement_type, period.isoformat(), str(source).strip(), str(contract_version).strip(),
         str(source_url), published.isoformat(timespec="microseconds"),
         received.isoformat(timespec="microseconds"), body, digest))
    return digest


def read_financial_observations(conn, code, statement_type, cutoff):
    """Return independently verified rows available at the cutoff, latest per source/period.

    Conflicting payloads with the same receipt timestamp are excluded.
    """
    code = normalize_stock_code(code)
    instant = _instant(cutoff)
    if not code or statement_type not in _TYPES or instant is None:
        return []
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='financial_report_observation'").fetchone():
        return []
    cursor = conn.execute("""SELECT report_date,source,contract_version,source_url,published_at,
          received_at,payload_json,payload_sha256 FROM financial_report_observation
          WHERE code=? AND statement_type=? ORDER BY report_date DESC,received_at DESC""",
          (code, statement_type))
    groups = {}
    local_day = instant.astimezone(ZoneInfo("Asia/Shanghai")).date()
    for day, source, contract, url, pub, rec, body, digest in cursor:
        published, received = _instant(pub), _instant(rec)
        try:
            period = dt.date.fromisoformat(day)
            obj = json.loads(body)
            valid_hash = hashlib.sha256(_payload(obj).encode("utf-8")).hexdigest() == digest
        except (ValueError, TypeError):
            continue
        parsed_url = urlsplit(url or "")
        if (not published or not received or published > received or received > instant
            or period > local_day or period > published.astimezone(ZoneInfo("Asia/Shanghai")).date()
            or not valid_hash or not source or not contract or parsed_url.scheme != "https"
            or not parsed_url.hostname):
            continue
        key = (day, source, contract)
        group = groups.setdefault(key, [])
        group.append((received, digest, dict(report_date=day, source=source, contract_version=contract,
            source_url=url, published_at=pub, received_at=rec, payload=obj, payload_sha256=digest)))
    result = []
    for group in groups.values():
        newest = max(item[0] for item in group)
        latest = [item for item in group if item[0] == newest]
        if len({item[1] for item in latest}) == 1:
            result.append(latest[0][2])
    return sorted(result, key=lambda row: (row["report_date"], row["received_at"]), reverse=True)
