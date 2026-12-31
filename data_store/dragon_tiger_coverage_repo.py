"""Point-in-time coverage ledger for complete dragon-tiger source windows."""
from __future__ import annotations

import json
import math
from datetime import datetime
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

from typing import Any

from data_store.connection import get_conn


CONTRACT_VERSION = "dragon-tiger-coverage-v1"


def _safe_json_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _safe_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe_json_value(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if hasattr(value, "item"):
        try:
            return _safe_json_value(value.item())
        except (TypeError, ValueError):
            pass
    return str(value)


def _json(value: Any) -> str:
    return json.dumps(_safe_json_value(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _code(value: Any) -> str:
    text = str(value or "").strip().upper().split(".")[0]
    return text.zfill(6) if text.isdigit() and len(text) <= 6 else ""


def save_query_result(code: str, result: dict[str, Any]) -> dict[str, Any]:
    """Persist an adapter query; a failed empty result never becomes verified_empty."""
    stock_code = _code(code)
    if not stock_code or not isinstance(result, dict):
        return {"status": "invalid", "written": 0}
    window_start = str(result.get("query_start") or "").strip()[:10]
    window_end = str(result.get("query_end") or "").strip()[:10]
    if len(window_start) != 10 or len(window_end) != 10 or window_start > window_end:
        return {"status": "invalid_window", "written": 0}

    records = result.get("records") if isinstance(result.get("records"), list) else []
    providers = result.get("provider_status") if isinstance(result.get("provider_status"), list) else []
    complete_empty_sources = [
        item for item in providers
        if isinstance(item, dict) and item.get("status") == "empty"
        and bool((item.get("metadata") or {}).get("query_complete"))
    ]
    complete_sources = [
        item for item in providers
        if isinstance(item, dict) and item.get("status") in {"ready", "empty", "partial"}
        and bool((item.get("metadata") or {}).get("query_complete"))
    ]
    if records:
        status = "available" if result.get("data_status") == "available" else "partial"
    elif result.get("data_status") == "verified_empty" and complete_empty_sources:
        status = "verified_empty"
    elif result.get("data_status") == "partial" or complete_sources:
        status = "partial"
    else:
        status = "unavailable"

    query_complete = status == "verified_empty" or bool(complete_sources and not result.get("error"))
    successful_sources = [
        str(item.get("source_id")) for item in complete_sources if item.get("source_id")
    ]
    captured_at = str(result.get("retrieved_at") or _cn_now().astimezone().isoformat(timespec="seconds"))
    get_conn().execute(
        """INSERT INTO dragon_tiger_coverage
           (stock_code,window_start,window_end,status,record_count,query_complete,
            source_ids_json,provider_status_json,captured_at,contract_version)
           VALUES(?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(stock_code,window_start,window_end) DO UPDATE SET
             status=excluded.status, record_count=excluded.record_count,
             query_complete=excluded.query_complete, source_ids_json=excluded.source_ids_json,
             provider_status_json=excluded.provider_status_json,
             captured_at=excluded.captured_at, contract_version=excluded.contract_version""",
        (stock_code, window_start, window_end, status, len(records), int(query_complete),
         _json(successful_sources), _json(providers), captured_at, CONTRACT_VERSION),
    )
    return {"status": status, "written": 1, "stock_code": stock_code,
            "window_start": window_start, "window_end": window_end,
            "record_count": len(records), "query_complete": query_complete,
            "source_ids": successful_sources}


def get_for_review_day(code: str, review_day: str) -> dict[str, Any] | None:
    stock_code = _code(code)
    day = str(review_day or "").strip()[:10]
    if not stock_code or len(day) != 10:
        return None
    row = get_conn().execute(
        """SELECT * FROM dragon_tiger_coverage
           WHERE stock_code=? AND window_end=?
           ORDER BY captured_at DESC LIMIT 1""",
        (stock_code, day),
    ).fetchone()
    if not row:
        return None
    payload = dict(row)
    for field in ("source_ids_json", "provider_status_json"):
        target = field.removesuffix("_json")
        try:
            payload[target] = json.loads(payload.get(field) or "[]")
        except (TypeError, ValueError):
            payload[target] = []
    return payload
