"""BaoStock daily valuation adapter for source-dated PE/PB/PS/turnover fields."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Any

from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights
from data_store.stock_universe import current_stock_universe_rejection, normalize_stock_code

CONTRACT_VERSION = "baostock-daily-valuation-v1"
SOURCE_URL = "https://www.baostock.com/mainContent?file=DailyUpdates.md"


def _bs_code(code: str) -> str:
    normalized = normalize_stock_code(code)
    if not normalized:
        raise ValueError(f"invalid_stock_code:{code}")
    if normalized.startswith("6"):
        return f"sh.{normalized}"
    if normalized.startswith(("0", "2", "3")):
        return f"sz.{normalized}"
    raise ValueError("outside_supported_exchange")


def _number(value: Any, *, positive: bool = False) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(result) or (positive and result <= 0):
        return None
    return result


def fetch_baostock_daily_valuation(
    code: str,
    start_date: str,
    end_date: str,
    *,
    purpose: str = "current_review",
) -> dict[str, Any]:
    """Fetch real daily indicator fields; absent provider fields stay ``None``.

    Date format is YYYY-MM-DD. BaoStock's daily API returns ratios as scalar
    values, ``turn`` in percent, and an explicit trade/ST status per session.
    Suspended, ST, malformed, and all-empty rows are excluded.
    """
    normalized = normalize_stock_code(code)
    start = str(start_date or "").strip()[:10]
    end = str(end_date or "").strip()[:10]
    if not normalized or current_stock_universe_rejection(normalized):
        return {"status": "rejected", "code": str(code), "reason": "outside_current_stock_universe", "rows": []}
    if len(start) != 10 or len(end) != 10 or start > end:
        return {"status": "invalid_range", "code": normalized, "reason": "invalid_date_range", "rows": []}
    try:
        bs_code = _bs_code(normalized)
    except ValueError as exc:
        return {"status": "rejected", "code": normalized, "reason": str(exc), "rows": []}
    try:
        require_source_rights(
            "baostock", "daily_valuation", purpose, frequency="1d",
            requested_source_contract_version=CONTRACT_VERSION,
        )
    except SourceRightsBlocked as exc:
        return {
            "status": "rights_blocked", "code": normalized, "source": "baostock",
            "reason": exc.reason_code, "reason_code": exc.reason_code, "rows": [],
        }
    try:
        import baostock as bs
    except ImportError:
        return {"status": "unavailable", "code": normalized, "reason": "baostock_not_installed", "rows": []}

    received_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    login = bs.login()
    if getattr(login, "error_code", "1") != "0":
        return {
            "status": "unavailable", "code": normalized,
            "reason": f"baostock_login_failed:{getattr(login, 'error_msg', '')}", "rows": [],
        }
    rows: list[dict[str, Any]] = []
    skipped_suspended = 0
    skipped_st = 0
    skipped_invalid = 0
    try:
        result = bs.query_history_k_data_plus(
            bs_code,
            "date,code,peTTM,pbMRQ,psTTM,turn,tradestatus,isST",
            start_date=start,
            end_date=end,
            frequency="d",
            adjustflag="3",
        )
        if getattr(result, "error_code", "1") != "0":
            return {
                "status": "unavailable", "code": normalized,
                "reason": f"baostock_query_failed:{getattr(result, 'error_msg', '')}", "rows": [],
            }
        while result.next():
            raw = result.get_row_data()
            if len(raw) < 8:
                skipped_invalid += 1
                continue
            day, returned_code, pe_raw, pb_raw, ps_raw, turn_raw, trade_status, is_st = raw[:8]
            day = str(day or "").strip()[:10]
            if day < start or day > end or returned_code != bs_code:
                skipped_invalid += 1
                continue
            if str(trade_status).strip() != "1":
                skipped_suspended += 1
                continue
            if str(is_st).strip() != "0":
                skipped_st += 1
                continue
            pe = _number(pe_raw)
            pb = _number(pb_raw, positive=True)
            ps = _number(ps_raw, positive=True)
            turn = _number(turn_raw, positive=True)
            if turn is not None and turn > 100:
                turn = None
            if all(value is None for value in (pe, pb, ps, turn)):
                skipped_invalid += 1
                continue
            raw_material = json.dumps(
                {"date": day, "code": returned_code, "peTTM": pe_raw,
                 "pbMRQ": pb_raw, "psTTM": ps_raw, "turn": turn_raw,
                 "tradestatus": trade_status, "isST": is_st},
                ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")
            rows.append({
                "code": normalized,
                "trade_date": day,
                "pe_ttm": pe,
                "pb_mrq": pb,
                "ps_ttm": ps,
                "turnover_rate": turn,
                "turnover_unit": "pct",
                "source": "baostock",
                "source_url": SOURCE_URL,
                "contract_version": CONTRACT_VERSION,
                "as_of": day,
                "received_at": received_at,
                "raw_payload_sha256": hashlib.sha256(raw_material).hexdigest(),
            })
    finally:
        try:
            bs.logout()
        except Exception:
            pass
    return {
        "status": "ready" if rows else "empty",
        "code": normalized,
        "source": "baostock",
        "source_url": SOURCE_URL,
        "contract_version": CONTRACT_VERSION,
        "as_of": rows[-1]["trade_date"] if rows else None,
        "received_at": received_at,
        "rows": rows,
        "skipped_suspended": skipped_suspended,
        "skipped_st": skipped_st,
        "skipped_invalid": skipped_invalid,
    }
