"""Explicit provider-schema adapters; unknown units/fields are rejected."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
import csv
import hashlib
import io
import math
from typing import Any, Iterable, Mapping

from .contracts import canonical_json, sha256_json, validate_record


class SourceFormatError(ValueError):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}:{detail}")
        self.code = code


@dataclass(frozen=True)
class OHLCVProfile:
    source_id: str
    exchange: str
    field_map: Mapping[str, str]
    date_format: str
    volume_unit: str
    amount_unit: str
    price_basis: str
    adjustment_version: str
    volume_scale_to_shares: float
    amount_scale_to_cny: float
    price_scale_to_cny: float = 1.0
    frequency: str = "1d"
    pct_change_unit: str = "unknown"
    pct_change_scale_to_percent: float = 1.0
    trade_status_field: str | None = None
    trade_status_map: Mapping[str, str] | None = None
    traded_only_feed: bool = False

    def validate(self) -> None:
        required = {"code", "trade_date", "open", "high", "low", "close", "volume", "amount"}
        if not self.source_id or not self.exchange or not required.issubset(self.field_map):
            raise SourceFormatError("profile_required_fields_missing")
        if any(not isinstance(key, str) or not isinstance(value, str) or not value for key, value in self.field_map.items()):
            raise SourceFormatError("field_map_must_be_text_to_text")
        if not self.date_format or self.volume_unit not in {"shares", "lots", "unknown"} or self.amount_unit not in {"CNY", "10k_CNY", "unknown"}:
            raise SourceFormatError("profile_units_or_date_format_invalid")
        if self.volume_unit == "unknown" or self.amount_unit == "unknown":
            raise SourceFormatError("provider_units_must_be_explicit")
        if self.price_basis not in {"raw", "qfq", "hfq"} or not self.adjustment_version:
            raise SourceFormatError("price_basis_and_adjustment_version_required")
        if "pct_change" in self.field_map and self.pct_change_unit not in {"percent", "fraction"}:
            raise SourceFormatError("pct_change_unit_must_be_explicit")
        if self.trade_status_field is None and not self.traded_only_feed:
            raise SourceFormatError("trade_status_contract_required")
        if self.trade_status_field is not None:
            allowed = {"traded", "suspended", "missing", "unknown"}
            if not isinstance(self.trade_status_map, Mapping) or not self.trade_status_map or any(value not in allowed for value in self.trade_status_map.values()):
                raise SourceFormatError("trade_status_map_required")
        for scale in (self.volume_scale_to_shares, self.amount_scale_to_cny, self.price_scale_to_cny, self.pct_change_scale_to_percent):
            if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(float(scale)) or scale <= 0:
                raise SourceFormatError("scale_must_be_positive_finite")


def _number(value: Any, field: str, *, optional: bool = False) -> float | None:
    if value is None or value == "":
        if optional:
            return None
        raise SourceFormatError("field_missing", field)
    if isinstance(value, bool):
        raise SourceFormatError("field_not_numeric", field)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise SourceFormatError("field_not_numeric", field) from exc
    if not math.isfinite(number):
        raise SourceFormatError("field_not_finite", field)
    return number


def normalize_daily_row(
    row: Mapping[str, Any], profile: OHLCVProfile, *,
    collected_at: str, instrument_id: str,
    code_map: Mapping[str, str],
) -> dict[str, Any]:
    """Map one provider row into the canonical bar contract with source lineage."""
    profile.validate()
    if not isinstance(row, Mapping):
        raise SourceFormatError("row_not_mapping")
    raw_code = row.get(profile.field_map["code"])
    if not isinstance(raw_code, str) or raw_code not in code_map:
        raise SourceFormatError("provider_code_unmapped")
    code = code_map[raw_code]
    raw_date = row.get(profile.field_map["trade_date"])
    if isinstance(raw_date, datetime):
        trade_day = raw_date.date()
    elif isinstance(raw_date, date):
        trade_day = raw_date
    elif isinstance(raw_date, str):
        try:
            trade_day = datetime.strptime(raw_date, profile.date_format).date()
        except ValueError as exc:
            raise SourceFormatError("trade_date_parse_failed") from exc
    else:
        raise SourceFormatError("trade_date_missing")

    def get_number(canonical: str, *, optional: bool = False) -> float | None:
        source_field = profile.field_map.get(canonical)
        if source_field is None:
            return None if optional else (_ for _ in ()).throw(SourceFormatError("field_map_missing", canonical))
        return _number(row.get(source_field), canonical, optional=optional)

    if profile.traded_only_feed:
        trade_status = "traded"
    else:
        raw_status = row.get(profile.trade_status_field)
        trade_status = profile.trade_status_map.get(str(raw_status)) if profile.trade_status_map else None
        if trade_status is None:
            raise SourceFormatError("trade_status_unmapped")
    if trade_status == "traded":
        open_value = get_number("open")
        high_value = get_number("high")
        low_value = get_number("low")
        close_value = get_number("close")
        volume = get_number("volume")
        amount = get_number("amount")
    else:
        open_value = high_value = low_value = close_value = None
        volume = get_number("volume", optional=True)
        amount = get_number("amount", optional=True)
    pre_close = get_number("pre_close", optional=True)
    pct_change = get_number("pct_change", optional=True)
    if trade_status == "traded" and (high_value < max(open_value, close_value, low_value) or low_value > min(open_value, close_value, high_value)):
        raise SourceFormatError("ohlc_relationship_invalid")
    if volume is not None and volume < 0 or amount is not None and amount < 0:
        raise SourceFormatError("negative_volume_or_amount")
    volume = volume * profile.volume_scale_to_shares if volume is not None else None
    amount = amount * profile.amount_scale_to_cny if amount is not None else None
    pct_change = pct_change * profile.pct_change_scale_to_percent if pct_change is not None else None
    if pct_change is not None and profile.pct_change_unit == "fraction":
        pct_change *= 100.0
    price_scale = profile.price_scale_to_cny
    raw_record = dict(row)
    raw_sha = hashlib.sha256(canonical_json(raw_record).encode("utf-8")).hexdigest()
    payload = {
        "schema_version": 1, "revision": 1,
        "bar_id": sha256_json({"source_id": profile.source_id, "code": code, "frequency": profile.frequency, "trade_date": trade_day.isoformat(), "raw_sha256": raw_sha}),
        "code": code, "exchange": profile.exchange, "trade_date": trade_day.isoformat(),
        "frequency": profile.frequency,
        "open": open_value * price_scale if open_value is not None else None,
        "high": high_value * price_scale if high_value is not None else None,
        "low": low_value * price_scale if low_value is not None else None,
        "close": close_value * price_scale if close_value is not None else None,
        "volume": volume, "amount": amount,
        "trade_status": trade_status, "source_id": profile.source_id,
        "collected_at": collected_at, "price_basis": profile.price_basis,
        "adjustment_version": profile.adjustment_version,
        "quality_status": "valid" if (trade_status != "traded" or pct_change is not None) else "incomplete",
        "row_sha256": "0" * 64,
        "pre_close": pre_close * price_scale if pre_close is not None else None,
        "pct_change": pct_change,
        "metadata": {"instrument_id": instrument_id, "raw_row_sha256": raw_sha, "volume_unit_input": profile.volume_unit, "amount_unit_input": profile.amount_unit, "canonical_volume_unit": "shares", "canonical_amount_unit": "CNY", "pct_change_unit_input": profile.pct_change_unit, "canonical_pct_change_unit": "percent", "profile_version": sha256_json({"source_id": profile.source_id, "field_map": dict(profile.field_map), "date_format": profile.date_format, "volume_scale": profile.volume_scale_to_shares, "amount_scale": profile.amount_scale_to_cny, "price_scale": profile.price_scale_to_cny, "pct_change_unit": profile.pct_change_unit, "pct_change_scale": profile.pct_change_scale_to_percent, "trade_status_field": profile.trade_status_field, "trade_status_map": dict(profile.trade_status_map or {}), "traded_only_feed": profile.traded_only_feed, "price_basis": profile.price_basis, "adjustment_version": profile.adjustment_version})},
    }
    payload["row_sha256"] = sha256_json({key: value for key, value in payload.items() if key != "row_sha256"})
    return validate_record("bar", payload)


def normalize_batch(
    rows: Iterable[Mapping[str, Any]], profile: OHLCVProfile, *,
    collected_at: str, instrument_id: str, code_map: Mapping[str, str],
) -> dict[str, Any]:
    """Return all accepted rows and explicit rejected counts; never shrink denominator silently."""
    accepted, excluded = [], Counter()
    requested = 0
    for row in rows:
        requested += 1
        try:
            accepted.append(normalize_daily_row(row, profile, collected_at=collected_at, instrument_id=instrument_id, code_map=code_map))
        except SourceFormatError as exc:
            excluded[exc.code] += 1
        except (ValueError, TypeError, KeyError):
            excluded["normalization_failed"] += 1
    return {
        "status": "complete", "source_id": profile.source_id,
        "profile_sha256": sha256_json({"source_id": profile.source_id, "field_map": dict(profile.field_map), "date_format": profile.date_format, "volume_unit": profile.volume_unit, "amount_unit": profile.amount_unit, "volume_scale": profile.volume_scale_to_shares, "amount_scale": profile.amount_scale_to_cny, "price_scale": profile.price_scale_to_cny, "pct_change_unit": profile.pct_change_unit, "pct_change_scale": profile.pct_change_scale_to_percent, "trade_status_field": profile.trade_status_field, "trade_status_map": dict(profile.trade_status_map or {}), "traded_only_feed": profile.traded_only_feed, "price_basis": profile.price_basis, "adjustment_version": profile.adjustment_version}),
        "requested": requested, "accepted": len(accepted), "rejected": sum(excluded.values()),
        "excluded": dict(sorted(excluded.items())), "bars": accepted,
    }


def read_csv_records(content: bytes, *, encoding: str = "utf-8-sig") -> dict[str, Any]:
    """Decode CSV only with an explicit supported encoding; no replacement chars."""
    if encoding.lower() not in {"utf-8", "utf-8-sig", "gb18030", "gbk"}:
        raise SourceFormatError("unsupported_csv_encoding")
    try:
        text = content.decode(encoding, errors="strict")
    except (UnicodeDecodeError, LookupError) as exc:
        raise SourceFormatError("csv_decode_failed") from exc
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise SourceFormatError("csv_header_missing")
    rows = list(reader)
    return {"content_sha256": hashlib.sha256(content).hexdigest(), "encoding": encoding, "headers": list(reader.fieldnames), "requested": len(rows), "rows": rows}
