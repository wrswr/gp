"""Historical daily turnover rate adapter (BaoStock primary).

Fetches official historical daily turnover rates (``turn``, unit: %) strictly
for active traded sessions (``tradestatus == '1'``), validates finiteness and
range, and persists into ``turnover_rate_history`` via ``turnover_history_repo``.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import math
from typing import Any

from data_store.stock_universe import current_stock_universe_rejection, normalize_stock_code
from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights
from data_store.turnover_history_repo import read_turnover_series, turnover_observation_error, upsert_turnover_rows

CONTRACT_VERSION = "baostock-daily-turnover-v1"


def _baostock_code(code: str) -> str:
    norm = normalize_stock_code(code)
    if not norm:
        raise ValueError(f"invalid_stock_code:{code}")
    prefix = "sh" if norm.startswith("6") else "sz"
    return f"{prefix}.{norm}"


def fetch_baostock_turnover_history(
    code: str,
    start_date: str,
    end_date: str,
    *,
    purpose: str = "current_review",
) -> dict[str, Any]:
    """Fetch verified historical daily turnover_rate (%) from BaoStock."""
    norm_code = normalize_stock_code(code)
    if not norm_code:
        return {
            "status": "rejected",
            "code": str(code),
            "reason": "outside_current_stock_universe",
            "rows": [],
        }

    batch = fetch_baostock_turnover_history_batch(
        [norm_code], start_date, end_date, purpose=purpose,
    )
    return batch.get("per_stock", {}).get(norm_code, {
        "status": "unavailable", "code": norm_code,
        "reason": "baostock_batch_result_missing", "rows": [],
    })


def fetch_baostock_turnover_history_batch(
    codes: list[str],
    start_date: str,
    end_date: str,
    *,
    purpose: str = "current_review",
) -> dict[str, Any]:
    """Fetch turnover for several codes in one BaoStock session.

    Each code still passes the same universe and source-rights checks as the
    single-code adapter. Per-code query failures are retained in ``per_stock``.
    """
    normalized = list(dict.fromkeys(filter(None, (normalize_stock_code(code) for code in (codes or [])))))
    start_iso = str(start_date or "").strip()[:10]
    end_iso = str(end_date or "").strip()[:10]
    if len(start_iso) != 10 or len(end_iso) != 10 or start_iso > end_iso:
        return {
            "status": "invalid_range", "rows": [], "per_stock": {
                code: {"status": "invalid_range", "code": code,
                       "reason": "invalid_date_range", "rows": []}
                for code in normalized
            },
        }

    per_stock: dict[str, dict[str, Any]] = {}
    eligible: list[str] = []
    for code in normalized:
        if current_stock_universe_rejection(code):
            per_stock[code] = {
                "status": "rejected", "code": code,
                "reason": "outside_current_stock_universe", "rows": [],
            }
            continue
        try:
            require_source_rights(
                "baostock", "turnover_rate", purpose, frequency="1d",
                requested_source_contract_version=CONTRACT_VERSION,
            )
        except SourceRightsBlocked as exc:
            per_stock[code] = {
                "status": "rights_blocked", "code": code, "source": "baostock",
                "reason": exc.reason_code, "reason_code": exc.reason_code, "rows": [],
            }
            continue
        eligible.append(code)

    if not eligible:
        return {"status": "empty", "source": "baostock", "unit": "pct",
                "contract_version": CONTRACT_VERSION, "rows": [], "per_stock": per_stock}

    try:
        import baostock as bs
    except ImportError:
        for code in eligible:
            per_stock[code] = {"status": "unavailable", "code": code,
                               "reason": "baostock_not_installed", "rows": []}
        return {"status": "unavailable", "source": "baostock", "unit": "pct",
                "contract_version": CONTRACT_VERSION, "rows": [], "per_stock": per_stock}

    login_res = bs.login()
    if getattr(login_res, "error_code", "1") != "0":
        reason = f"baostock_login_failed:{getattr(login_res, 'error_msg', '')}"
        for code in eligible:
            per_stock[code] = {"status": "unavailable", "code": code,
                               "reason": reason, "rows": []}
        return {"status": "unavailable", "source": "baostock", "unit": "pct",
                "contract_version": CONTRACT_VERSION, "rows": [], "per_stock": per_stock}

    all_rows: list[dict[str, Any]] = []
    try:
        for code in eligible:
            rows: list[dict[str, Any]] = []
            skipped_suspended = 0
            skipped_invalid = 0
            try:
                rs = bs.query_history_k_data_plus(
                    _baostock_code(code), "date,turn,tradestatus,isST",
                    start_date=start_iso, end_date=end_iso, frequency="d", adjustflag="3",
                )
                if getattr(rs, "error_code", "1") != "0":
                    raise RuntimeError(f"baostock_query_failed:{getattr(rs, 'error_msg', '')}")
                while rs.next():
                    rec = rs.get_row_data()
                    if len(rec) < 4:
                        skipped_invalid += 1
                        continue
                    day, raw_turn, trade_status, is_st = rec[0], rec[1], rec[2], rec[3]
                    day_iso = str(day or "").strip()[:10]
                    if len(day_iso) != 10 or day_iso < start_iso or day_iso > end_iso:
                        skipped_invalid += 1
                        continue
                    if str(trade_status).strip() == "0":
                        skipped_suspended += 1
                        continue
                    if str(trade_status).strip() != "1":
                        skipped_invalid += 1
                        continue
                    if str(is_st).strip() not in {"0", ""}:
                        skipped_invalid += 1
                        continue
                    try:
                        turn_val = float(raw_turn)
                    except (TypeError, ValueError, OverflowError):
                        skipped_invalid += 1
                        continue
                    if not math.isfinite(turn_val) or turn_val <= 0.0 or turn_val > 100.0:
                        skipped_invalid += 1
                        continue
                    rows.append({
                        "code": code, "trade_date": day_iso,
                        "turnover_rate": round(turn_val, 6), "source": "baostock",
                        "unit": "pct", "as_of": day_iso,
                        "contract_version": CONTRACT_VERSION,
                    })
                if getattr(rs, "error_code", "1") != "0":
                    raise RuntimeError(f"baostock_query_failed:{getattr(rs, 'error_msg', '')}")
                # A response is available only after its entire cursor has been read.
                received_at = datetime.now(timezone.utc).isoformat()
                for row in rows:
                    row["received_at"] = received_at
                per_stock[code] = {
                    "status": "ready" if rows else "empty", "code": code,
                    "source": "baostock", "unit": "pct",
                    "contract_version": CONTRACT_VERSION, "received_at": received_at,
                    "rows": rows, "skipped_suspended": skipped_suspended,
                    "skipped_invalid": skipped_invalid,
                }
                all_rows.extend(rows)
            except Exception as exc:
                per_stock[code] = {
                    "status": "unavailable", "code": code, "source": "baostock",
                    "reason": str(exc)[:240], "rows": [],
                }
    finally:
        try:
            bs.logout()
        except Exception:
            pass

    statuses = [result.get("status") for result in per_stock.values()]
    status = "ready" if statuses and all(item == "ready" for item in statuses) else (
        "partial" if all_rows else "empty" if statuses and all(item == "empty" for item in statuses)
        else "unavailable"
    )
    return {"status": status, "source": "baostock", "unit": "pct",
            "contract_version": CONTRACT_VERSION,
            "rows": all_rows, "per_stock": per_stock}


def get_historical_turnover_rate(
    code: str,
    start_date: str,
    end_date: str,
    *,
    allow_fetch: bool = False,
    purpose: str = "current_review",
    required_dates: list[str] | None = None,
    received_at_cutoff: str | None = None,
) -> dict[str, Any]:
    """Read a PIT turnover series and fill only missing requested sessions.

    Existing observations are never overwritten by this read-through path.
    When callers know their exact bar dates, ``required_dates`` makes coverage
    refer to those sessions (so suspensions and exchange holidays are excluded).
    """
    norm_code = normalize_stock_code(code)
    if not norm_code:
        return {"status": "invalid_code", "code": str(code), "rows": [], "by_date": {}}

    try:
        require_source_rights(
            "baostock",
            "turnover_rate",
            purpose,
            frequency="1d",
            requested_source_contract_version=CONTRACT_VERSION,
        )
    except SourceRightsBlocked as exc:
        return {
            "status": "rights_blocked",
            "code": norm_code,
            "source": "baostock",
            "reason": exc.reason_code,
            "reason_code": exc.reason_code,
            "rows": [],
            "by_date": {},
        }

    start_iso = str(start_date or "").strip()[:10]
    end_iso = str(end_date or "").strip()[:10]
    expected: set[str] | None = None
    if required_dates is not None:
        expected = {
            str(value or "").strip()[:10]
            for value in required_dates
            if len(str(value or "").strip()[:10]) == 10
            and start_iso <= str(value or "").strip()[:10] <= end_iso
        }
    else:
        try:
            from data_store.official_calendar import calendar_rows

            rows, _ = calendar_rows(start_iso, end_iso)
            if rows:
                expected = {
                    f"{day[:4]}-{day[4:6]}-{day[6:8]}"
                    for day, is_open in rows
                    if int(is_open) == 1
                }
        except (ValueError, OSError, KeyError, TypeError):
            expected = None

    # This adapter owns the BaoStock turnover contract. Keep a requested
    # window on one source instead of silently mixing other vendors' turnover
    # definitions with BaoStock values when filling a gap.
    local_rows = read_turnover_series(
        norm_code, start_iso, end_iso, source="baostock",
        **({"received_at_cutoff": received_at_cutoff} if received_at_cutoff is not None else {}),
    )
    if received_at_cutoff is not None:
        local_rows = [row for row in local_rows if not turnover_observation_error(
            row, norm_code, row.get("trade_date"), CONTRACT_VERSION, cutoff=received_at_cutoff)]
    existing_dates = {str(row.get("trade_date") or "")[:10] for row in local_rows}
    missing_dates = sorted(expected - existing_dates) if expected is not None else None
    should_fetch = bool(allow_fetch and received_at_cutoff is None
                        and (missing_dates if missing_dates is not None else True))
    fetched: dict[str, Any] = {"status": "not_requested", "rows": []}
    if should_fetch:
        fetched = fetch_baostock_turnover_history(
            norm_code, start_iso, end_iso, purpose=purpose
        )
        candidates = fetched.get("rows") if isinstance(fetched.get("rows"), list) else []
        # Fill gaps only. Keep any already persisted observation unchanged so
        # a refresh cannot silently replace a prior source/value.
        new_rows = [
            row for row in candidates
            if isinstance(row, dict)
            and str(row.get("trade_date") or "")[:10] not in existing_dates
            and (expected is None or str(row.get("trade_date") or "")[:10] in expected)
        ]
        if new_rows:
            upsert_turnover_rows(new_rows)
            local_rows = read_turnover_series(
                norm_code, start_iso, end_iso, source="baostock"
            )
            existing_dates = {str(row.get("trade_date") or "")[:10] for row in local_rows}
            missing_dates = sorted(expected - existing_dates) if expected is not None else None

    coverage_status = (
        "complete" if missing_dates == [] else
        "partial" if missing_dates is not None else
        "unknown"
    )
    fallback_status = fetched.get("status") if should_fetch else "unavailable"
    return {
        "status": "ready" if local_rows else (fallback_status or "unavailable"),
        "code": norm_code,
        "source": local_rows[-1]["source"] if local_rows else fetched.get("source"),
        "unit": local_rows[-1]["unit"] if local_rows else "pct",
        "as_of": local_rows[-1]["as_of"] if local_rows else None,
        "rows": local_rows,
        "by_date": {r["trade_date"]: r["turnover_rate"] for r in local_rows},
        "coverage_status": coverage_status,
        "expected_session_count": len(expected) if expected is not None else None,
        "missing_dates": missing_dates,
        "fetch_status": fetched.get("status"),
        "skipped_suspended": int(fetched.get("skipped_suspended") or 0),
        "skipped_invalid": int(fetched.get("skipped_invalid") or 0),
        "reason": fetched.get("reason"),
    }
