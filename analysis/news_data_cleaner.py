"""Lossless normalization for announcement/news rows.

The collector must not discard a fetched record merely because one field is
malformed.  This module keeps every input row, adds normalized fields and
records field-level problems in a machine-readable report for later retry or
manual review.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

import hashlib
import re
from typing import Any, Iterable


_FULL_DATE_RE = re.compile(r"(?P<year>\d{4})[\-/\.年](?P<month>\d{1,2})[\-/\.月](?P<day>\d{1,2})日?")
_SHORT_DATE_RE = re.compile(r"(?P<month>\d{1,2})[\-/\.](?P<day>\d{1,2})")
_DATE_FIELDS = ("raw_date", "date", "publish_time", "notice_date", "time", "created_at")


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def normalize_record_date(value: Any, *, now: datetime | None = None) -> tuple[str, str, str | None]:
    """Return ``(normalized_date, status, error_code)`` without raising.

    Status is one of ``valid``, ``missing``, ``invalid`` or ``future``.  The
    returned date is ``YYYY-MM-DD`` for valid values and an empty string for
    the other states; the original value must remain in the row's
    ``raw_date`` field.
    """
    text = _text(value)
    if not text:
        return "", "missing", "missing_date"
    current = (now or _cn_now()).date()
    lowered = text.lower()
    if any(token in lowered for token in ("刚刚", "秒前", "分钟前", "小时前", "今天")):
        return current.isoformat(), "valid", None
    if "昨天" in lowered:
        return (current - timedelta(days=1)).isoformat(), "valid", None

    match = _FULL_DATE_RE.search(text)
    if match:
        year, month, day = (int(match.group(key)) for key in ("year", "month", "day"))
    else:
        short = _SHORT_DATE_RE.search(text)
        if not short:
            # Timestamps are accepted only when they are unambiguously numeric.
            if text.isdigit() and len(text) in (10, 13):
                try:
                    timestamp = int(text[:10])
                    parsed = datetime.fromtimestamp(timestamp).date()
                except (OverflowError, OSError, ValueError):
                    return "", "invalid", "invalid_timestamp"
                if parsed > current:
                    return "", "future", "future_date"
                return parsed.isoformat(), "valid", None
            return "", "invalid", "unparseable_date"
        year, month, day = current.year, int(short.group("month")), int(short.group("day"))

    try:
        parsed = date(year, month, day)
    except ValueError:
        return "", "invalid", "invalid_calendar_date"
    if parsed.year < 1970:
        return "", "invalid", "invalid_year"
    if parsed > current:
        return "", "future", "future_date"
    return parsed.isoformat(), "valid", None


def _row_key(row: dict[str, Any]) -> str:
    material = "|".join(
        _text(row.get(key)).casefold()
        for key in ("title", "date", "url", "source")
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def clean_news_rows(
    rows: Iterable[Any] | None,
    *,
    kind: str,
    now: datetime | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Normalize rows losslessly and return rows plus an error report.

    No row is filtered.  Non-mapping values are wrapped under ``raw_record``;
    malformed fields are retained under ``raw_*`` and marked with
    ``cleaning_errors``.  Duplicate rows are retained and point to the first
    row via ``duplicate_of`` so callers can choose a policy without losing
    evidence.
    """
    source_rows = list(rows or [])
    cleaned: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    counts = {
        "input": len(source_rows),
        "output": 0,
        "rows_with_errors": 0,
        "invalid_dates": 0,
        "missing_dates": 0,
        "future_dates": 0,
        "missing_titles": 0,
        "duplicates": 0,
    }

    for index, original in enumerate(source_rows):
        if isinstance(original, dict):
            row = dict(original)
        else:
            row = {"raw_record": original}
        row_errors: list[str] = []

        raw_date = next((_text(row.get(key)) for key in _DATE_FIELDS if _text(row.get(key))), "")
        row["raw_date"] = raw_date
        normalized_date, date_status, date_error = normalize_record_date(raw_date, now=now)
        row["date"] = normalized_date
        row["date_status"] = date_status
        if date_error:
            row_errors.append(date_error)
            counts_key = {
                "invalid_calendar_date": "invalid_dates",
                "invalid_year": "invalid_dates",
                "invalid_timestamp": "invalid_dates",
                "unparseable_date": "invalid_dates",
                "future_date": "future_dates",
                "missing_date": "missing_dates",
            }.get(date_error)
            if counts_key:
                counts[counts_key] += 1

        raw_title = row.get("title")
        row["raw_title"] = raw_title
        row["title"] = _text(raw_title)
        row["title_status"] = "valid" if row["title"] else "missing"
        if not row["title"]:
            row_errors.append("missing_title")
            counts["missing_titles"] += 1

        raw_url = row.get("url")
        row["raw_url"] = raw_url
        row["url"] = _text(raw_url)
        row["source"] = _text(row.get("source")) or "unknown"
        row["cleaning_errors"] = row_errors
        row["cleaning_status"] = "ok" if not row_errors else "needs_review"

        key = _row_key(row)
        if key in seen:
            row["duplicate_of"] = seen[key]
            counts["duplicates"] += 1
            row["cleaning_errors"] = [*row_errors, "duplicate_row"]
            row["cleaning_status"] = "needs_review"
        else:
            seen[key] = index

        if row["cleaning_errors"]:
            counts["rows_with_errors"] += 1
            errors.append({
                "index": index,
                "kind": kind,
                "codes": list(row["cleaning_errors"]),
                "raw_date": raw_date,
                "title": row["title"],
            })
        cleaned.append(row)

    if limit is not None:
        cleaned = cleaned[: max(0, int(limit))]
    counts["output"] = len(cleaned)
    return {"rows": cleaned, "errors": errors, "stats": counts}

