"""Deterministic, I/O-free portfolio input snapshot contracts (C1)."""
from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import math
import re
from typing import Any

_SCHEMA = {
    "candidate": "portfolio-candidate-snapshot-v1",
    "price": "portfolio-price-snapshot-v1",
    "account": "portfolio-account-snapshot-v1",
}
_CODE_RE = re.compile(r"^(?:(SH|SZ|BJ))?(\d{6})(?:\.(SH|SZ|BJ))?$", re.IGNORECASE)


def _json_safe(value: Any) -> Any:
    """Copy JSON-compatible values; stringify non-finite numbers for audit only."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("JSON object keys must be strings")
        return {key: _json_safe(item) for key, item in value.items()}
    raise ValueError("snapshot values must be JSON-compatible")


def _canonical_json(payload: dict) -> str:
    if not isinstance(payload, dict):
        raise ValueError("payload must be a dict")
    def reject_nonfinite(value: Any) -> None:
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("canonical JSON does not accept non-finite numbers")
        if isinstance(value, list):
            for item in value:
                reject_nonfinite(item)
        elif isinstance(value, dict):
            for item in value.values():
                reject_nonfinite(item)
    reject_nonfinite(payload)
    safe = _json_safe(payload)
    return json.dumps(safe, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def canonical_hash(payload: dict) -> str:
    """Hash the full envelope except its two self-referential identity fields."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be a dict")
    material = {key: value for key, value in payload.items() if key not in {"snapshot_id", "input_hash"}}
    return hashlib.sha256(_canonical_json(material).encode("utf-8")).hexdigest()


def _snapshot(kind: str, as_of: str, material: dict, status: str, reasons: list[str], counts: dict) -> dict:
    envelope = {
        "schema_version": _SCHEMA[kind],
        "as_of": as_of,
        "status": status,
        "reason_codes": sorted(set(reasons)),
        "effect_status": "not_confirmed",
        "counts": counts,
    }
    digest = canonical_hash({**envelope, **material})
    envelope["snapshot_id"] = f"{kind}-v1:{digest}"
    envelope["input_hash"] = digest
    return envelope


def _aware_time(value: Any, field: str) -> tuple[_dt.datetime | None, str | None]:
    if not isinstance(value, str) or not value.strip():
        return None, f"{field}_missing_or_invalid"
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = _dt.datetime.fromisoformat(text)
    except (TypeError, ValueError, OverflowError):
        return None, f"{field}_missing_or_invalid"
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None, f"{field}_timezone_missing"
    return parsed.astimezone(_dt.timezone.utc), None


def _time_text(value: _dt.datetime) -> str:
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _required_as_of(value: str) -> tuple[_dt.datetime, str]:
    parsed, reason = _aware_time(value, "as_of")
    if reason or parsed is None:
        raise ValueError("as_of must be ISO8601 with an explicit timezone")
    return parsed, _time_text(parsed)


def _code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    match = _CODE_RE.fullmatch(value.strip())
    if not match:
        return None
    prefix, digits, suffix = match.groups()
    if prefix and suffix and prefix.upper() != suffix.upper():
        return None
    return digits


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _nonempty(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _sort_key(value: Any) -> str:
    return _canonical_json({"value": _json_safe(value)})


def _as_code_requests(values: list) -> tuple[list[dict], list[str], list[str], int]:
    valid: dict[str, list[Any]] = {}
    invalid: dict[str, tuple[Any, int]] = {}
    for raw in values:
        code = _code(raw)
        if code is None:
            safe = _json_safe(raw)
            key = _sort_key(safe)
            previous = invalid.get(key)
            invalid[key] = (safe, (previous[1] + 1) if previous else 1)
        else:
            valid.setdefault(code, []).append(_json_safe(raw))
    outcomes = [{"code": code, "status": "requested", "duplicate_count": len(raws) - 1,
                 "raw_forms": sorted(raws, key=_sort_key),
                 "reason_codes": ["duplicate_request"] if len(raws) > 1 else []}
                for code, raws in sorted(valid.items())]
    outcomes.extend({"code": None, "status": "rejected", "raw": raw, "occurrences": count,
                     "reason_codes": ["invalid_code"]}
                    for raw, count in invalid.values())
    duplicate_count = sum(max(0, len(raws) - 1) for raws in valid.values())
    return outcomes, sorted(valid), sorted(valid), duplicate_count


def _validate_rows_list(value: Any, name: str) -> list:
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"{name} must be a list of objects")
    for row in value:
        _json_safe(row)
    return value


def _clean_candidate_row(row: dict, as_of: _dt.datetime) -> tuple[dict | None, list[str]]:
    code = _code(row.get("code"))
    reasons: list[str] = []
    if code is None:
        reasons.append("invalid_code")
    status = row.get("status", "missing")
    if not isinstance(status, str):
        reasons.append("invalid_status")
    elif status != "ready":
        reasons.append("assessment_not_ready" if status in {"failed", "missing"} else "invalid_status")
    assessment_ref = _nonempty(row.get("assessment_ref"))
    if assessment_ref is None:
        reasons.append("assessment_ref_missing")
    score = _finite_number(row.get("score")) if row.get("score") is not None else None
    if score is None:
        reasons.append("score_missing_or_invalid")
    received = None
    if row.get("received_at") is not None:
        received, time_reason = _aware_time(row.get("received_at"), "received_at")
        if time_reason:
            reasons.append(time_reason)
        elif received and received > as_of:
            reasons.append("received_at_future")
    clean = {
        "code": code,
        "name": _nonempty(row.get("name")),
        "score": score,
        "assessment_ref": assessment_ref,
        "industry": _nonempty(row.get("industry")),
        "received_at": _time_text(received) if received else None,
        "status": status if isinstance(status, str) and status in {"ready", "failed", "missing"} else "invalid",
    }
    for field in ("forecast_ref", "coverage"):
        if field in row:
            clean[field] = _json_safe(row[field])
    return (clean if not reasons else None), sorted(set(reasons))


def build_candidate_snapshot(*, source_id: str, source_kind: str, as_of: str, requested_codes: list,
                             records: list, source_total: int | None = None, complete: bool = True) -> dict:
    """Freeze requested and supplied candidates without truncation or inference."""
    source = _nonempty(source_id)
    if source is None:
        raise ValueError("source_id must be non-empty")
    if not isinstance(source_kind, str) or source_kind not in {"batch", "screen"}:
        raise ValueError("source_kind must be batch or screen")
    as_of_dt, as_of_text = _required_as_of(as_of)
    if not isinstance(requested_codes, list):
        raise ValueError("requested_codes must be a list")
    requested_raw = [_json_safe(item) for item in requested_codes]
    records = _validate_rows_list(records, "records")
    request_outcomes, _, requested_unique, request_duplicates = _as_code_requests(requested_codes)
    if source_total is None:
        source_total = len(requested_codes)
    if isinstance(source_total, bool) or not isinstance(source_total, int) or source_total < len(requested_unique):
        raise ValueError("source_total must be a non-negative integer at least the unique valid request count")
    if not isinstance(complete, bool):
        raise ValueError("complete must be bool")

    requested_set = set(requested_unique)
    grouped: dict[str, list[dict]] = {}
    raw_record_outcomes: list[dict] = []
    invalid_code_records = 0
    unrequested_records = 0
    invalid_record_rows = 0
    for row in records:
        code = _code(row.get("code"))
        safe_row = _json_safe(row)
        if code is None:
            invalid_code_records += 1
            raw_record_outcomes.append({"code": None, "status": "rejected", "reason_codes": ["invalid_code"], "record": safe_row})
        elif code not in requested_set:
            unrequested_records += 1
            raw_record_outcomes.append({"code": code, "status": "unrequested", "reason_codes": ["code_not_requested"], "record": safe_row})
        else:
            grouped.setdefault(code, []).append(row)
    candidates: list[dict] = []
    exclusions: list[dict] = []
    normalized_record_outcomes: list[dict] = []
    duplicate_records = 0
    conflicts = 0
    conflict_rows = 0
    invalid_rows = 0
    for code in sorted(grouped):
        rows = grouped[code]
        duplicate_records += len(rows) - 1
        fingerprints = {_sort_key({**_json_safe(row), "code": code}) for row in rows}
        if len(fingerprints) > 1:
            conflicts += 1
            conflict_rows += len(rows)
            exclusion = {"code": code, "status": "rejected", "reason_codes": ["conflicting_duplicate_records"],
                         "record_count": len(rows), "records": sorted((_json_safe(row) for row in rows), key=_sort_key)}
            exclusions.append(exclusion)
            normalized_record_outcomes.append(exclusion.copy())
            continue
        clean, reasons = _clean_candidate_row(rows[0], as_of_dt)
        audit_record = _json_safe(rows[0])
        if "code" in audit_record:
            audit_record["code"] = code
        received, received_reason = _aware_time(audit_record.get("received_at"), "received_at")
        if received and not received_reason:
            audit_record["received_at"] = _time_text(received)
        if clean is None:
            invalid_rows += 1
            invalid_record_rows += len(rows)
            exclusion = {"code": code, "status": "rejected", "reason_codes": reasons,
                         "record_count": len(rows), "record": audit_record}
            exclusions.append(exclusion)
            normalized_record_outcomes.append(exclusion.copy())
            continue
        candidates.append(clean)
        normalized_record_outcomes.append({"code": code, "status": "eligible", "reason_codes": [],
                                           "record_count": len(rows), "record": audit_record})
    present = set(grouped)
    missing = sorted(requested_set - present)
    for code in missing:
        exclusions.append({"code": code, "status": "missing", "reason_codes": ["record_missing"]})
    incomplete = (not complete) or source_total > len(requested_unique) or bool(missing) or bool(conflicts) or bool(invalid_rows) or bool(invalid_code_records)
    reasons = []
    if not complete:
        reasons.append("source_incomplete")
    if source_total > len(requested_unique):
        reasons.append("source_total_exceeds_requested")
    if missing:
        reasons.append("requested_records_missing")
    if conflicts:
        reasons.append("conflicting_duplicate_records")
    if invalid_rows or invalid_code_records:
        reasons.append("records_rejected")
    if unrequested_records:
        reasons.append("unrequested_records_present")
    if not candidates:
        reasons.append("no_eligible_candidates")
    status = "data_incomplete" if incomplete else ("ready" if candidates else "unavailable")
    outcomes = sorted(request_outcomes, key=lambda row: (row["code"] or "", row["status"], _sort_key(row)))
    record_audit = sorted(raw_record_outcomes + normalized_record_outcomes,
                          key=lambda row: (row.get("code") or "", row["status"], _sort_key(row)))
    exclusions.sort(key=lambda row: (row.get("code") or "", row["status"], _sort_key(row)))
    candidates.sort(key=lambda row: row["code"])
    invalid_request_count = sum(int(row.get("occurrences", 1)) for row in request_outcomes if row["code"] is None)
    counts = {
        "requested_raw": len(requested_raw), "requested_unique": len(requested_unique),
        "requested_invalid": invalid_request_count,
        "requested_duplicates": request_duplicates,
        "records_raw": len(records), "records_invalid_code": invalid_code_records,
        "records_unrequested": unrequested_records, "records_duplicate_extra": duplicate_records,
        "records_conflicting_codes": conflicts, "records_conflicting_rows": conflict_rows,
        "records_requested_code_groups": len(grouped),
        "records_rejected_groups": invalid_rows + conflicts,
        "records_rejected_rows": invalid_record_rows + conflict_rows + invalid_code_records,
        "records_rejected": invalid_record_rows + conflict_rows + invalid_code_records,
        "missing": len(missing), "eligible": len(candidates), "excluded": len(exclusions),
        "source_total": source_total,
    }
    material = {"source": {"source_id": source, "source_kind": source_kind,
                             "source_total": source_total, "complete": complete},
                "requested_codes": sorted(requested_raw, key=_sort_key),
                "request_outcomes": outcomes, "record_outcomes": record_audit,
                "candidates": candidates, "exclusions": exclusions, "counts": counts}
    snapshot = _snapshot("candidate", as_of_text, material, status, reasons, counts)
    snapshot.update(material)
    return copy.deepcopy(snapshot)


def _clean_price(row: dict, as_of_dt: _dt.datetime, max_age_seconds: int) -> tuple[dict, str, list[str]]:
    code = _code(row.get("code"))
    raw_error = _json_safe(row["raw_error"]) if "raw_error" in row else None
    price = _finite_number(row.get("price"))
    price_at, price_time_reason = _aware_time(row.get("price_at"), "price_at")
    received_at, received_time_reason = _aware_time(row.get("received_at"), "received_at")
    source_id = _nonempty(row.get("source_id"))
    basis = row.get("basis")
    reasons: list[str] = []
    status = "available"
    if code is None:
        reasons.append("invalid_code")
    if raw_error is not None:
        status = "source_error"
        reasons.append("source_error")
    elif not isinstance(basis, str):
        status = "invalid"
        reasons.append("basis_invalid")
    elif basis == "cost":
        status = "cost_only"
        reasons.append("cost_only_not_market_quote")
    elif basis != "quote":
        status = "invalid"
        reasons.append("basis_invalid")
    elif price is None or price <= 0:
        status = "invalid"
        reasons.append("price_missing_or_invalid")
    elif source_id is None:
        status = "invalid"
        reasons.append("source_id_missing")
    elif price_time_reason or received_time_reason or price_at is None or received_at is None:
        status = "invalid"
        reasons.extend(reason for reason in (price_time_reason, received_time_reason) if reason)
    elif price_at > received_at:
        status = "invalid"
        reasons.append("price_after_received")
    elif price_at > as_of_dt or received_at > as_of_dt:
        status = "future"
        reasons.append("price_timestamp_future")
    elif (as_of_dt - price_at).total_seconds() > max_age_seconds:
        status = "stale"
        reasons.append("price_stale")
    item = {"code": code, "price": price if status == "available" else None,
            "valuation_status": status, "reason_codes": sorted(set(reasons)),
            "price_at": _time_text(price_at) if price_at else _json_safe(row.get("price_at")),
            "received_at": _time_text(received_at) if received_at else _json_safe(row.get("received_at")),
            "source_id": source_id or _json_safe(row.get("source_id")),
            "basis": basis if isinstance(basis, str) and basis in {"quote", "cost"} else _json_safe(basis)}
    if "raw_error" in row:
        item["raw_error"] = raw_error
    return item, status, item["reason_codes"]


def build_price_snapshot(*, as_of: str, records: list, requested_codes: list,
                         max_age_seconds: int = 86400) -> dict:
    """Freeze quotes; cost metadata and invalid/future/stale rows never price holdings."""
    as_of_dt, as_of_text = _required_as_of(as_of)
    if isinstance(max_age_seconds, bool) or not isinstance(max_age_seconds, int) or max_age_seconds < 0:
        raise ValueError("max_age_seconds must be a non-negative integer")
    if not isinstance(requested_codes, list):
        raise ValueError("requested_codes must be a list")
    requested_raw = [_json_safe(item) for item in requested_codes]
    records = _validate_rows_list(records, "records")
    request_outcomes, _, requested_unique, request_duplicates = _as_code_requests(requested_codes)
    requested_set = set(requested_unique)
    grouped: dict[str, list[dict]] = {}
    raw_price_record_outcomes: list[dict] = []
    invalid_code = 0
    unrequested = 0
    for row in records:
        code = _code(row.get("code"))
        if code is None:
            invalid_code += 1
            raw_price_record_outcomes.append({"code": None, "status": "rejected", "records": 1,
                                              "reason_codes": ["invalid_code"], "record": _json_safe(row)})
        elif code not in requested_set:
            unrequested += 1
            raw_price_record_outcomes.append({"code": code, "status": "unrequested", "records": 1,
                                              "reason_codes": ["code_not_requested"], "record": _json_safe(row)})
        else:
            grouped.setdefault(code, []).append(row)
    prices: dict[str, dict] = {}
    price_record_outcomes: list[dict] = []
    duplicate_extra = 0
    conflicts = 0
    conflict_rows = 0
    for code in requested_unique:
        rows = grouped.get(code, [])
        if not rows:
            prices[code] = {"code": code, "price": None, "valuation_status": "missing",
                            "reason_codes": ["price_missing"], "price_at": None,
                            "received_at": None, "source_id": None, "basis": None}
            price_record_outcomes.append({"code": code, "status": "missing", "records": 0,
                                          "reason_codes": ["price_missing"]})
            continue
        duplicate_extra += len(rows) - 1
        fingerprints = {_sort_key(row) for row in rows}
        if len(fingerprints) > 1:
            conflicts += 1
            conflict_rows += len(rows)
            prices[code] = {"code": code, "price": None, "valuation_status": "invalid",
                            "reason_codes": ["conflicting_duplicate_price_records"], "price_at": None,
                            "received_at": None, "source_id": None, "basis": None}
            price_record_outcomes.append({"code": code, "status": "rejected", "records": len(rows),
                                          "reason_codes": ["conflicting_duplicate_price_records"]})
            continue
        item, _, _ = _clean_price(rows[0], as_of_dt, max_age_seconds)
        prices[code] = item
        price_record_outcomes.append({"code": code, "status": item["valuation_status"], "records": len(rows),
                                      "reason_codes": item["reason_codes"]})
    invalid_requested = sum(int(row.get("occurrences", 1)) for row in request_outcomes if row["code"] is None)
    available = sum(item["valuation_status"] == "available" for item in prices.values())
    nonavailable = len(prices) - available
    reasons = sorted({reason for item in prices.values() for reason in item["reason_codes"]})
    if invalid_requested:
        reasons.append("requested_codes_invalid")
    if invalid_code:
        reasons.append("price_records_invalid_code")
    if unrequested:
        reasons.append("unrequested_price_records")
    if conflicts:
        reasons.append("conflicting_duplicate_price_records")
    status = "ready" if nonavailable == 0 and not invalid_requested else ("unavailable" if available == 0 else "data_incomplete")
    counts = {"requested_raw": len(requested_raw), "requested_unique": len(requested_unique),
              "requested_invalid": invalid_requested, "requested_duplicates": request_duplicates,
              "records_raw": len(records), "records_invalid_code": invalid_code,
              "records_unrequested": unrequested, "records_requested_code_groups": len(grouped),
              "records_duplicate_extra": duplicate_extra, "records_conflicting_codes": conflicts,
              "records_conflicting_rows": conflict_rows, "available": available,
              "unavailable": nonavailable}
    normalized_records = sorted((_json_safe(row) for row in records), key=_sort_key)
    material = {"requested_codes": sorted(requested_raw, key=_sort_key), "request_outcomes": sorted(request_outcomes, key=lambda row: (row["code"] or "", row["status"], _sort_key(row))),
                "prices": {key: prices[key] for key in sorted(prices)}, "source_records": normalized_records,
                "record_outcomes": sorted(raw_price_record_outcomes + price_record_outcomes,
                                           key=lambda row: (row["code"] or "", row["status"], _sort_key(row))),
                "max_age_seconds": max_age_seconds, "counts": counts}
    snapshot = _snapshot("price", as_of_text, material, status, reasons, counts)
    snapshot.update(material)
    return copy.deepcopy(snapshot)


def _integer_quantity(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if not math.isfinite(value) or value < 0 or not value.is_integer():
        return None
    return int(value)


def build_account_snapshot(*, as_of: str, account: dict | None, positions: list,
                           prices: dict, source_id: str) -> dict:
    """Freeze account valuation from explicit cash and fresh quote provenance only."""
    source = _nonempty(source_id)
    if source is None:
        raise ValueError("source_id must be non-empty")
    as_of_dt, as_of_text = _required_as_of(as_of)
    positions = _validate_rows_list(positions, "positions")
    if account is not None and not isinstance(account, dict):
        raise ValueError("account must be dict or None")
    if account is not None:
        _json_safe(account)
    if not isinstance(prices, dict) or prices.get("schema_version") != _SCHEMA["price"] or not isinstance(prices.get("prices"), dict):
        raise ValueError("prices must be a build_price_snapshot output")
    _json_safe(prices)
    same_as_of = prices.get("as_of") == as_of_text
    price_ref = {"snapshot_id": prices.get("snapshot_id"), "input_hash": prices.get("input_hash"), "as_of": prices.get("as_of")}
    reasons: list[str] = []
    if not same_as_of:
        reasons.append("price_snapshot_as_of_mismatch")
    rebuilt_prices: dict | None = None
    try:
        if (isinstance(prices.get("as_of"), str)
                and isinstance(prices.get("source_records"), list)
                and isinstance(prices.get("requested_codes"), list)
                and isinstance(prices.get("max_age_seconds"), int)):
            rebuilt_prices = build_price_snapshot(
                as_of=prices["as_of"], records=prices["source_records"],
                requested_codes=prices["requested_codes"],
                max_age_seconds=prices["max_age_seconds"])
    except (TypeError, ValueError, OverflowError):
        rebuilt_prices = None
    try:
        price_hash_valid = (
            rebuilt_prices is not None
            and prices == rebuilt_prices
            and canonical_hash(prices) == rebuilt_prices.get("input_hash")
            and prices.get("input_hash") == rebuilt_prices.get("input_hash")
            and prices.get("snapshot_id") == rebuilt_prices.get("snapshot_id")
        )
    except (TypeError, ValueError):
        price_hash_valid = False
    if not price_hash_valid:
        reasons.append("price_snapshot_hash_invalid")

    raw_positions = [_json_safe(row) for row in positions]
    grouped: dict[str, list[dict]] = {}
    invalid_position_rows: list[dict] = []
    for row in positions:
        code = _code(row.get("code"))
        if code is None:
            invalid_position_rows.append({"code": None, "status": "rejected", "reason_codes": ["invalid_code"],
                                          "record": _json_safe(row)})
        else:
            grouped.setdefault(code, []).append(row)
    normalized_positions: list[dict] = []
    position_exclusions: list[dict] = []
    conflicts = 0
    conflict_rows = 0
    duplicate_extra = 0
    position_invalid = 0
    partial_market_value = 0.0
    all_positions_valid = True
    for code in sorted(grouped):
        rows = grouped[code]
        duplicate_extra += len(rows) - 1
        if len({_sort_key(row) for row in rows}) > 1:
            conflicts += 1
            conflict_rows += len(rows)
            all_positions_valid = False
            position_exclusions.append({"code": code, "status": "rejected",
                                        "reason_codes": ["conflicting_duplicate_positions"],
                                        "record_count": len(rows),
                                        "records": sorted((_json_safe(row) for row in rows), key=_sort_key)})
            continue
        row = rows[0]
        qty = _integer_quantity(row.get("qty"))
        available_qty = _integer_quantity(row.get("available_qty"))
        locked_qty = _integer_quantity(row.get("locked_qty"))
        avg_cost = _finite_number(row.get("avg_cost")) if row.get("avg_cost") is not None else None
        pos_reasons: list[str] = []
        if qty is None or available_qty is None or locked_qty is None:
            pos_reasons.append("quantity_invalid")
        elif available_qty + locked_qty != qty:
            pos_reasons.append("quantity_lock_mismatch")
        if row.get("avg_cost") is not None and (avg_cost is None or avg_cost <= 0):
            pos_reasons.append("avg_cost_invalid")
        quote = prices.get("prices", {}).get(code) if isinstance(prices.get("prices", {}).get(code), dict) else {}
        quote_price = _finite_number(quote.get("price"))
        quote_valid = (same_as_of and price_hash_valid and quote.get("valuation_status") == "available"
                       and quote_price is not None and quote_price > 0 and quote.get("basis") == "quote"
                       and _nonempty(quote.get("source_id")) is not None)
        market_value = None
        if not quote_valid:
            quote_reasons = quote.get("reason_codes")
            if isinstance(quote_reasons, list) and all(isinstance(reason, str) for reason in quote_reasons):
                pos_reasons.extend(quote_reasons or ["valid_quote_missing"])
            else:
                pos_reasons.append("valid_quote_missing")
        if not pos_reasons and quote_valid:
            try:
                computed_market_value = float(qty * quote_price)
            except OverflowError:
                computed_market_value = math.inf
            next_partial_market_value = partial_market_value + computed_market_value
            if not math.isfinite(computed_market_value) or not math.isfinite(next_partial_market_value):
                pos_reasons.append("market_value_overflow")
            else:
                market_value = computed_market_value
                partial_market_value = next_partial_market_value
        if pos_reasons:
            position_invalid += 1
            all_positions_valid = False
        normalized_positions.append({"code": code, "qty": qty, "available_qty": available_qty,
                                     "locked_qty": locked_qty, "avg_cost": avg_cost,
                                     "market_value": market_value,
                                     "valuation_status": "available" if market_value is not None else "incomplete",
                                     "reason_codes": sorted(set(pos_reasons)),
                                     "price_ref": {"snapshot_id": price_ref["snapshot_id"], "input_hash": price_ref["input_hash"],
                                                   "source_id": quote.get("source_id"), "price_at": quote.get("price_at"),
                                                   "received_at": quote.get("received_at"), "basis": quote.get("basis")}})
    if invalid_position_rows:
        all_positions_valid = False
        position_invalid += len(invalid_position_rows)
        position_exclusions.extend(invalid_position_rows)

    account_value: dict | None
    account_status: str
    computed_equity: float | None = None
    reported_check: dict = {"status": "not_provided", "reported_equity": None, "computed_equity": None, "difference": None}
    if account is None:
        account_value = None
        account_status = "not_provided" if not positions else "data_incomplete"
        if positions:
            reasons.append("positions_without_account")
            all_positions_valid = False
    else:
        account_id = _nonempty(account.get("account_id"))
        source_kind = account.get("source_kind")
        cash = _finite_number(account.get("cash"))
        valuation_dt, valuation_reason = _aware_time(account.get("valuation_at"), "valuation_at")
        reported_equity = _finite_number(account.get("reported_equity")) if account.get("reported_equity") is not None else None
        account_valid = True
        if account_id is None:
            reasons.append("account_id_missing")
            account_valid = False
        if not isinstance(source_kind, str) or source_kind not in {"paper", "user_input", "external"}:
            reasons.append("account_source_kind_invalid")
            account_valid = False
        if cash is None or cash < 0:
            reasons.append("cash_missing_or_invalid")
            account_valid = False
        if valuation_reason or valuation_dt is None:
            reasons.append(valuation_reason or "valuation_at_missing_or_invalid")
            account_valid = False
        elif valuation_dt > as_of_dt:
            reasons.append("valuation_at_future")
            account_valid = False
        if account.get("reported_equity") is not None and (reported_equity is None or reported_equity < 0):
            reasons.append("reported_equity_invalid")
            account_valid = False
        if not same_as_of:
            account_valid = False
        complete_inputs = account_valid and all_positions_valid and not conflicts and not invalid_position_rows
        if complete_inputs:
            candidate_equity = float(cash + partial_market_value)
            if math.isfinite(candidate_equity):
                computed_equity = candidate_equity
                account_status = "ready"
            else:
                reasons.append("account_equity_overflow")
                account_status = "data_incomplete"
        else:
            account_status = "data_incomplete"
        if reported_equity is not None and computed_equity is not None:
            difference = computed_equity - reported_equity
            mismatch = abs(difference) > 0.01
            reported_check = {"status": "mismatch" if mismatch else "matched",
                              "reported_equity": reported_equity, "computed_equity": computed_equity,
                              "difference": difference}
            if mismatch:
                reasons.append("reported_equity_mismatch")
                account_status = "data_incomplete"
        elif account.get("reported_equity") is not None:
            reported_check = {"status": "unavailable", "reported_equity": _json_safe(account.get("reported_equity")),
                              "computed_equity": computed_equity, "difference": None}
        account_value = {"account_id": account_id, "source_kind": source_kind,
                         "cash": cash, "valuation_at": _time_text(valuation_dt) if valuation_dt else _json_safe(account.get("valuation_at")),
                         "reported_equity": reported_equity, "computed_equity": computed_equity,
                         "account_input": _json_safe(account)}

    if not same_as_of:
        reasons.append("account_price_as_of_mismatch")
    if conflicts:
        reasons.append("conflicting_duplicate_positions")
    if position_invalid:
        reasons.append("positions_or_quotes_incomplete")
    if account is None and positions:
        account_status = "data_incomplete"
    if account is None and not positions:
        account_status = "not_provided"
    counts = {"positions_raw": len(raw_positions), "positions_invalid_code_rows": len(invalid_position_rows),
              "positions_unique": len(grouped), "positions_included": len(normalized_positions),
              "positions_invalid": position_invalid, "positions_duplicate_extra": duplicate_extra,
              "positions_conflicting_codes": conflicts, "positions_conflicting_rows": conflict_rows,
              "positions_missing_price": sum(row["market_value"] is None for row in normalized_positions),
              "prices_available": sum(row["market_value"] is not None for row in normalized_positions)}
    normalized_positions.sort(key=lambda row: row["code"])
    position_exclusions.sort(key=lambda row: (row.get("code") or "", row["status"], _sort_key(row)))
    material = {"source_id": source, "account_status": account_status,
                "account": account_value, "positions": normalized_positions,
                "position_exclusions": position_exclusions, "raw_positions": sorted(raw_positions, key=_sort_key),
                "price_snapshot_ref": price_ref, "partial_market_value": float(partial_market_value),
                "reported_equity_check": reported_check, "counts": counts}
    reasons = sorted(set(reasons + [reason for row in position_exclusions for reason in row.get("reason_codes", [])]))
    status = account_status
    snapshot = _snapshot("account", as_of_text, material, status, reasons, counts)
    snapshot.update(material)
    snapshot["account_status"] = account_status
    snapshot["partial_market_value"] = float(partial_market_value)
    return copy.deepcopy(snapshot)



