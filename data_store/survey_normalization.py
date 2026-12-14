"""Normalize institutional-survey source rows without inventing identities."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import re
from typing import Any

import pandas as pd


_GENERIC_RECIPIENTS = {
    "投资者", "境内投资者", "境外投资者", "境内外投资者", "全体投资者",
    "机构", "机构投资者", "全体机构投资者", "公众投资者", "中小投资者",
    "线上投资者", "其他投资者", "未知", "其他",
}


def source_text(value: Any) -> str:
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    return "" if text.lower() in {
        "", "nan", "nat", "none", "null", "n/a", "--", "-", "无", "暂无", "未知"
    } else text


def iso_date(value: Any) -> str | None:
    text = source_text(value)
    if not text:
        return None
    text = text[:10].replace("/", "-")
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        digits = re.sub(r"\D", "", text)
        if len(digits) == 8:
            try:
                return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8])).isoformat()
            except ValueError:
                pass
    return None


def _normalize_code(value: Any) -> str | None:
    text = source_text(value).upper()
    digits = re.sub(r"\D", "", text)
    if len(digits) != 6:
        return None
    suffix = ".SH" if digits.startswith("6") else ".SZ"
    return digits + suffix


def _real_participant(value: Any) -> str | None:
    text = source_text(value)
    compact = re.sub(r"[\s,，、;；]", "", text)
    if not compact or compact in _GENERIC_RECIPIENTS:
        return None
    return text


def _record_id(raw: dict[str, Any], source_id: str) -> str:
    payload = json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(f"{source_id}\n{payload}".encode("utf-8")).hexdigest()


def normalize_eastmoney_rows(
    df, requested_ts_code: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Return qualified institutional records and rejected-row count.

    `RECEIVE_START_DATE` is the event date; `NOTICE_DATE` is retained separately
    as its public availability date. Generic audiences such as "投资者" are not
    accepted as named institutions.
    """
    if df is None or getattr(df, "empty", True):
        return [], 0
    requested = _normalize_code(requested_ts_code) if requested_ts_code else None
    if requested_ts_code and not requested:
        return [], len(df)

    rows: list[dict[str, Any]] = []
    rejected = 0
    for _, series in df.iterrows():
        raw = {str(k): source_text(v) for k, v in series.to_dict().items()}
        code = _normalize_code(raw.get("SECUCODE") or raw.get("SECURITY_CODE") or raw.get("代码"))
        event_date = iso_date(raw.get("RECEIVE_START_DATE") or raw.get("接待日期") or raw.get("调研日期"))
        notice_date = iso_date(raw.get("NOTICE_DATE") or raw.get("公告日期"))
        participant = _real_participant(
            raw.get("RECEIVE_OBJECT") or raw.get("接待机构") or raw.get("调研机构") or raw.get("机构名称")
        )
        if (requested and code != requested) or not code or not event_date or not participant:
            rejected += 1
            continue
        reception = source_text(raw.get("RECEIVE_WAY_EXPLAIN") or raw.get("接待方式")) or None
        topic = source_text(raw.get("RECEIVE_PLACE") or raw.get("接待地点")) or None
        rows.append({
            "ts_code": code,
            "survey_date": event_date,
            "inst_name": participant,
            "reception": reception,
            "topic": topic,
            "source_id": "eastmoney",
            "source_record_id": _record_id(raw, "eastmoney"),
            "notice_date": notice_date,
            "raw_payload_json": json.dumps(raw, ensure_ascii=False, sort_keys=True),
        })
    return rows, rejected


def normalize_tushare_row(
    *, ts_code: Any, survey_date: Any, inst_name: Any,
    reception: Any = None, topic: Any = None, raw_payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    code = _normalize_code(ts_code)
    event_date = iso_date(survey_date)
    participant = _real_participant(inst_name)
    if not code or not event_date or not participant:
        return None
    raw = {str(k): source_text(v) for k, v in (raw_payload or {}).items()}
    return {
        "ts_code": code,
        "survey_date": event_date,
        "inst_name": participant,
        "reception": source_text(reception) or None,
        "topic": source_text(topic) or None,
        "source_id": "tushare_pro",
        "source_record_id": _record_id(raw or {
            "ts_code": code, "survey_date": event_date, "inst_name": participant,
            "reception": source_text(reception), "topic": source_text(topic),
        }, "tushare_pro"),
        "notice_date": iso_date(raw.get("ann_date")),
        "raw_payload_json": json.dumps(raw, ensure_ascii=False, sort_keys=True),
    }
