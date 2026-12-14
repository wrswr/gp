"""Pure calculations for the frozen P0 daily factor set.

No pandas dependency, I/O, clock, sorting, row dropping, or mutation is used.
The factor values are deterministic numeric evidence, never model admission.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from analysis.factors.registry import (
    DAILY_FACTOR_REGISTRY,
    DAILY_FACTOR_SCHEMA_VERSION,
    DAILY_FACTOR_VERSION,
)


_SHANGHAI = ZoneInfo("Asia/Shanghai")
_FACTOR_KEYS = tuple(DAILY_FACTOR_REGISTRY)
_DATE_FIELDS = ("date", "timestamp", "timestamps", "datetime")
_OHLCV_FIELDS = ("date", "open", "high", "low", "close", "volume", "amount")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def _date_key(value: Any) -> str | None:
    if isinstance(value, dt.datetime):
        parsed = value
    elif isinstance(value, dt.date):
        return value.isoformat()
    else:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                return dt.date.fromisoformat(text).isoformat()
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(_SHANGHAI)
    return parsed.date().isoformat()


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _positive(value: Any) -> float | None:
    parsed = _number(value)
    return parsed if parsed is not None and parsed > 0 else None


def _json_safe(value: Any) -> Any:
    """Normalize optional metadata to strict JSON-compatible primitives."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return str(value)


def _canonical_number(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None if value is None else f"bool:{str(value).lower()}"
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError, AttributeError):
        try:
            encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), allow_nan=False, default=str)
        except (TypeError, ValueError):
            encoded = f"<{type(value).__name__}>"
        return f"invalid:{type(value).__name__}:{encoded}"
    if not number.is_finite():
        return f"invalid-nonfinite:{str(value)}"
    if number == 0:
        return "0"
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _selected_date(row: dict[str, Any]) -> Any:
    for field in _DATE_FIELDS:
        if field in row:
            return row[field]
    return None


def _date_aliases_conflict(row: dict[str, Any]) -> bool:
    keys = []
    for field in _DATE_FIELDS:
        if field not in row:
            continue
        value = row[field]
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        key = _date_key(value)
        if key is None:
            return False
        keys.append(key)
    return len(set(keys)) > 1


def _has_invalid_nonempty_date_alias(row: dict[str, Any]) -> bool:
    for field in _DATE_FIELDS:
        if field not in row:
            continue
        value = row[field]
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        if _date_key(value) is None:
            return True
    return False


def _stable_mean(values: list[float]) -> float:
    """Mean finite positive values without overflowing their sum."""
    scale = max(values)
    return scale * (math.fsum(value / scale for value in values) / len(values))


def _records_hash(records: list[Any]) -> str:
    canonical: list[dict[str, Any]] = []
    for row in records:
        if not isinstance(row, dict):
            canonical.append({"_invalid_row_type": type(row).__name__,
                              "_invalid_row_value": _canonical_number(row)})
            continue
        item: dict[str, Any] = {}
        stamp = _selected_date(row)
        item["date"] = _date_key(stamp) or _canonical_number(stamp)
        item["date_aliases"] = {
            field: (_date_key(row[field]) or _canonical_number(row[field]))
            for field in _DATE_FIELDS if field in row
        }
        for field in _OHLCV_FIELDS[1:]:
            item[field] = _canonical_number(row.get(field))
        canonical.append(item)
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _empty_values() -> dict[str, float | None]:
    return {key: None for key in _FACTOR_KEYS}


def _window_observation_counts(rows: list[Any]) -> dict[str, dict[str, int]]:
    """Count actual tail-window observations without dropping malformed rows."""
    n = len(rows)
    safe_rows = [row if isinstance(row, dict) else {} for row in rows]
    closes = [_positive(row.get("close")) for row in safe_rows]

    def close_count(key: str, required: int) -> dict[str, int]:
        actual = min(n, required)
        values = closes[n - actual:] if actual else []
        return {"required": required, "actual": actual,
                "valid": sum(value is not None for value in values)}

    atr_required = DAILY_FACTOR_REGISTRY["atr14_ratio"]["min_records"]
    atr_actual = min(n, atr_required)
    start = n - atr_actual
    atr_valid = 0
    for index in range(start, n):
        row = safe_rows[index]
        close = _positive(row.get("close"))
        if index == start:
            if close is not None:
                atr_valid += 1  # first row supplies the preceding close
            continue
        high = _positive(row.get("high"))
        low = _positive(row.get("low"))
        previous_close = _positive(safe_rows[index - 1].get("close"))
        if (high is not None and low is not None and close is not None
                and previous_close is not None and high >= low and low <= close <= high):
            atr_valid += 1
    return {
        "return_3d": close_count("return_3d", 4),
        "return_5d": close_count("return_5d", 6),
        "return_20d": close_count("return_20d", 21),
        "ma20_deviation": close_count("ma20_deviation", 20),
        "atr14_ratio": {"required": atr_required, "actual": atr_actual, "valid": atr_valid},
        "log_volatility20": close_count("log_volatility20", 21),
    }


def compute_daily_factors(records: Any, *, input_contract: Any = None) -> dict[str, Any]:
    """Compute six frozen P0 factors from ascending daily OHLCV row dictionaries."""
    is_list = isinstance(records, list)
    rows = records if is_list else []
    count = len(rows)
    factors: dict[str, float | None] = _empty_values()
    available = {key: False for key in _FACTOR_KEYS}
    reason_codes: dict[str, list[str]] = {key: [] for key in _FACTOR_KEYS}
    overall_reasons: set[str] = set()
    last_bar_at: str | None = None
    observation_counts = _window_observation_counts(rows)
    records_hash = _records_hash(rows)

    contract = input_contract if isinstance(input_contract, dict) else None
    contract_frequency = contract.get("frequency") if contract else None
    data_as_of = contract.get("data_as_of") if contract else None
    received_at = contract.get("received_at") if contract else None
    provisional = contract.get("provisional") if contract else None
    contract_data_status = contract.get("data_status") if contract else None
    contract_analysis_allowed = contract.get("analysis_allowed") if contract else None
    contract_reasons = contract.get("reason_codes") if contract else None
    if contract is None and input_contract is not None:
        overall_reasons.add("input_contract_invalid_type")
    elif contract is None:
        overall_reasons.add("input_reference_unverified")
    if isinstance(contract_reasons, list):
        overall_reasons.update(
            f"input_contract_reason:{str(item)}" for item in contract_reasons
            if isinstance(item, str) and item
        )
    if contract_data_status in {"unavailable", "invalid"}:
        overall_reasons.add(f"input_contract_data_status:{contract_data_status}")
    if contract_analysis_allowed is False:
        overall_reasons.add("input_contract_analysis_not_allowed")
    if provisional is True:
        overall_reasons.add("provisional_input")
    elif provisional is None:
        overall_reasons.add("provisional_status_unknown")

    schema = contract.get("schema_version") if contract else None
    digest = str(contract.get("input_hash") or "").lower() if contract else ""
    contract_record_count = contract.get("record_count") if contract else None
    contract_last_bar = contract.get("last_bar_at") if contract else None
    input_hash: str | None = None
    input_ref_status = "unverified"
    reference_reasons: set[str] = set()
    if contract is not None:
        if schema != "lumo-quant-input-v1":
            reference_reasons.add("input_contract_schema_unrecognized")
        if contract_frequency != "1d":
            reference_reasons.add("input_contract_frequency_not_daily")
        if not _HASH_RE.fullmatch(digest):
            reference_reasons.add("input_contract_hash_invalid")
        if (isinstance(contract_record_count, bool)
                or not isinstance(contract_record_count, int)
                or contract_record_count != count):
            reference_reasons.add("input_contract_record_count_mismatch")
    else:
        reference_reasons.add("input_contract_not_provided")

    base = {
        "schema_version": DAILY_FACTOR_SCHEMA_VERSION,
        "factor_version": DAILY_FACTOR_VERSION,
        "input_hash": input_hash,
        "input_ref_status": input_ref_status,
        "records_hash": records_hash,
        "record_count": count,
        "last_bar_at": None,
        "values": factors,
        "availability": available,
        "observation_counts": observation_counts,
        "reason_codes": reason_codes,
        "overall_status": "unavailable",
        "eligible_for_model": False,
        "provisional": provisional if isinstance(provisional, bool) else None,
        "data_as_of": _json_safe(data_as_of),
        "received_at": _json_safe(received_at),
        "input_frequency": _json_safe(contract_frequency),
        "input_contract_data_status": _json_safe(contract_data_status) or "unknown",
        "input_contract_analysis_allowed": contract_analysis_allowed if isinstance(contract_analysis_allowed, bool) else None,
        "input_contract_reason_codes": sorted(
            item for item in contract_reasons if isinstance(item, str)
        ) if isinstance(contract_reasons, list) else [],
        "overall_reason_codes": [],
    }

    if not is_list:
        overall_reasons.add("records_not_list")
        reason_codes = {key: ["records_not_list"] for key in _FACTOR_KEYS}
        base.update({"reason_codes": reason_codes, "overall_reason_codes": sorted(overall_reasons),
                     "overall_status": "invalid"})
        return base

    if isinstance(input_contract, dict) and contract_frequency not in (None, "1d"):
        overall_reasons.add("unsupported_frequency")
        reason_codes = {key: ["unsupported_frequency"] for key in _FACTOR_KEYS}
        base.update({"reason_codes": reason_codes, "overall_reason_codes": sorted(overall_reasons),
                     "overall_status": "unavailable"})
        return base

    dates: list[str | None] = []
    structural_reasons: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            dates.append(None)
            structural_reasons.add("record_not_object")
            continue
        stamp = _selected_date(row)
        key = _date_key(stamp)
        dates.append(key)
        if key is None:
            structural_reasons.add("invalid_or_missing_date")
        if _has_invalid_nonempty_date_alias(row):
            structural_reasons.add("invalid_date_alias")
        if _date_aliases_conflict(row):
            structural_reasons.add("conflicting_date_aliases")
    if any(key is None for key in dates):
        structural_reasons.add("invalid_date_sequence")
    valid_dates = [key for key in dates if key is not None]
    if len(valid_dates) != len(set(valid_dates)):
        structural_reasons.add("duplicate_dates")
    if any(left >= right for left, right in zip(valid_dates, valid_dates[1:])):
        structural_reasons.add("dates_not_strictly_ascending")
    if valid_dates:
        last_bar_at = dates[-1]
        base["last_bar_at"] = last_bar_at

    contract_key = _date_key(contract_last_bar) if contract_last_bar not in (None, "") else None
    if contract_last_bar in (None, "") or contract_key != last_bar_at:
        reference_reasons.add("input_contract_last_bar_mismatch")
    if (contract is not None and isinstance(contract_record_count, int)
            and not isinstance(contract_record_count, bool) and contract_record_count == count):
        if schema == "lumo-quant-input-v1" and contract_frequency == "1d" and _HASH_RE.fullmatch(digest) and not reference_reasons:
            input_hash = digest
            input_ref_status = "declared_p1_reference"
    if reference_reasons:
        overall_reasons.update(reference_reasons)
    base["input_hash"] = input_hash
    base["input_ref_status"] = input_ref_status

    if structural_reasons:
        overall_reasons.update(structural_reasons)
        reason_codes = {key: ["structural_input_invalid"] for key in _FACTOR_KEYS}
        for factor_key in reason_codes:
            reason_codes[factor_key].extend(sorted(structural_reasons))
            reason_codes[factor_key] = sorted(set(reason_codes[factor_key]))
        base.update({"last_bar_at": last_bar_at, "reason_codes": reason_codes,
                     "overall_reason_codes": sorted(overall_reasons), "overall_status": "invalid"})
        return base

    n = len(rows)
    closes = [_positive(row.get("close")) for row in rows]

    def set_reason(key: str, code: str) -> None:
        reason_codes[key].append(code)

    def close_window(key: str, window: int) -> list[float] | None:
        if n < window:
            set_reason(key, "insufficient_records")
            return None
        values = closes[n - window:n]
        if any(value is None for value in values):
            set_reason(key, "invalid_close_in_window")
            return None
        return [float(value) for value in values if value is not None]

    return_windows = (("return_3d", 3), ("return_5d", 5), ("return_20d", 20))
    for key, lag in return_windows:
        window = close_window(key, lag + 1)
        if window is not None:
            # Compare logarithms first: direct division can overflow for otherwise
            # finite positive inputs. A finite representable return remains exact
            # up to normal floating-point precision.
            log_ratio = math.log(window[-1]) - math.log(window[0])
            try:
                value = math.expm1(log_ratio)
            except OverflowError:
                value = float("inf")
            if math.isfinite(value):
                factors[key] = 0.0 if value == 0 else value
                available[key] = True
            else:
                set_reason(key, "nonfinite_result")

    ma_window = close_window("ma20_deviation", 20)
    if ma_window is not None:
        mean_close = _stable_mean(ma_window)
        value = ma_window[-1] / mean_close - 1.0 if mean_close > 0 else float("nan")
        if math.isfinite(value):
            factors["ma20_deviation"] = 0.0 if value == 0 else value
            available["ma20_deviation"] = True
        else:
            set_reason("ma20_deviation", "nonfinite_result")

    if n < 15:
        set_reason("atr14_ratio", "insufficient_records")
    else:
        start = n - 14
        true_ranges: list[float] = []
        invalid_count = 0
        for index in range(start, n):
            high = _positive(rows[index].get("high"))
            low = _positive(rows[index].get("low"))
            close = _positive(rows[index].get("close"))
            previous_close = _positive(rows[index - 1].get("close"))
            if (high is None or low is None or close is None or previous_close is None
                    or high < low or close < low or close > high):
                invalid_count += 1
                continue
            tr = max(high - low, abs(high - previous_close), abs(low - previous_close))
            if not math.isfinite(tr):
                invalid_count += 1
                continue
            true_ranges.append(tr)
        current_close = _positive(rows[-1].get("close"))
        if invalid_count or len(true_ranges) != 14 or current_close is None:
            set_reason("atr14_ratio", "invalid_ohlc_in_tr_window")
        else:
            largest_range = max(true_ranges)
            value = (largest_range / current_close) * (
                math.fsum(item / largest_range for item in true_ranges) / 14.0
            ) if largest_range else 0.0
            if math.isfinite(value):
                factors["atr14_ratio"] = 0.0 if value == 0 else value
                available["atr14_ratio"] = True
            else:
                set_reason("atr14_ratio", "nonfinite_result")

    vol_window = close_window("log_volatility20", 21)
    if vol_window is not None:
        log_returns = [math.log(vol_window[i]) - math.log(vol_window[i - 1])
                       for i in range(1, len(vol_window))]
        mean_return = math.fsum(log_returns) / len(log_returns)
        variance = math.fsum((value - mean_return) ** 2 for value in log_returns) / (len(log_returns) - 1)
        value = math.sqrt(max(variance, 0.0))
        if math.isfinite(value):
            factors["log_volatility20"] = 0.0 if value == 0 else value
            available["log_volatility20"] = True
        else:
            set_reason("log_volatility20", "nonfinite_result")

    for key in _FACTOR_KEYS:
        reason_codes[key] = sorted(set(reason_codes[key]))
    available_count = sum(available.values())
    if available_count == len(_FACTOR_KEYS):
        overall_status = "available"
    elif available_count:
        overall_status = "partial"
    else:
        overall_status = "unavailable"
    base.update({
        "last_bar_at": last_bar_at,
        "values": factors,
        "availability": available,
        "reason_codes": reason_codes,
        "observation_counts": observation_counts,
        "overall_status": overall_status,
        "eligible_for_model": bool(overall_status == "available" and not overall_reasons),
        "overall_reason_codes": sorted(overall_reasons),
    })
    return base
