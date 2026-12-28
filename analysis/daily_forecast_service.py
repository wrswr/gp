"""Deterministic three-session daily forecast snapshots (P3a).

This module is a pure calculation boundary: it validates the supplied P1
snapshot and produces B0/B1 scenarios without reading a clock, network, or
storage. The legacy B1 outer band is deliberately labelled uncalibrated.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import re
from typing import Any
from zoneinfo import ZoneInfo

from analysis.daily_horizon_windows import build_horizon_window_diagnostics


SCHEMA_VERSION = "daily-forecast-v1"
TARGET_DEFINITION_VERSION = "close-session-return-v1"
_INPUT_SCHEMA = "lumo-quant-input-v1"
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_HORIZONS = (1, 2, 3)
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_DATE_ALIASES = ("date", "timestamp", "timestamps", "datetime")
_FIELD_ALIASES = {
    "open": ("open", "o"),
    "high": ("high", "h"),
    "low": ("low", "l"),
    "close": ("close", "c"),
    "volume": ("volume", "vol"),
    "amount": ("amount", "turnover"),
}
_MODEL_IDS = {"zero-return-b0-v1", "legacy-drift-b1-v1", "asym-shrink-b2-v1"}


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _p1_canonical_value(value: Any) -> str | None:
    """Mirror quant_contracts._canonical_value for P1 input-hash parity."""
    if isinstance(value, bool) or value is None:
        return None if value is None else f"bool:{str(value).lower()}"
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError, AttributeError):
        try:
            encoded = json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                allow_nan=False, default=str,
            )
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


def _date_key(value: Any) -> str:
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, date):
        return value.isoformat()
    else:
        text = str(value or "").strip()
        if not text:
            raise ValueError("daily_bar_date_missing")
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            try:
                stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("daily_bar_date_invalid") from exc
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(_SHANGHAI)
    return stamp.date().isoformat()


def _bar_date(row: dict[str, Any]) -> str:
    present = [(name, row[name]) for name in _DATE_ALIASES if name in row]
    if not present:
        raise ValueError("daily_bar_date_missing")
    selected = _date_key(present[0][1])
    for _, raw in present[1:]:
        # P1 marks timestamp aliases conflicting unless their raw canonical
        # values match, even when two representations map to the same date.
        if _p1_canonical_value(raw) != _p1_canonical_value(present[0][1]):
            raise ValueError("daily_bar_date_alias_conflict")
        if _date_key(raw) != selected:
            raise ValueError("daily_bar_date_alias_conflict")
    return selected


def _field_value(row: dict[str, Any], field: str) -> Any:
    for name in _FIELD_ALIASES[field]:
        if name in row:
            return row[name]
    return None


def _validate_ohlc_aliases(row: dict[str, Any]) -> None:
    for field in ("open", "high", "low", "close"):
        values = [_p1_canonical_value(row[name]) for name in _FIELD_ALIASES[field] if name in row]
        if len(set(values)) > 1:
            raise ValueError(f"daily_bar_{field}_alias_conflict")


def _finite_number(value: Any, reason: str) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError(reason)
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(reason) from exc
    if not math.isfinite(result):
        raise ValueError(reason)
    return result


def _aware_datetime(value: Any, reason: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(reason) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(reason)
    return parsed


def _analysis_cutoff(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("analysis_as_of_missing")
    try:
        parsed_date = date.fromisoformat(text)
        if parsed_date.isoformat() == text:
            return text
    except ValueError:
        pass
    parsed = _aware_datetime(text, "analysis_as_of_invalid")
    return parsed.isoformat()


def _p1_source(value: Any) -> str:
    source = str(value or "unknown").strip().lower()
    for suffix in (":stale-cache", ":cache", ":stale"):
        if source.endswith(suffix):
            source = source[:-len(suffix)]
    return source or "unknown"


def _p1_reason_codes(value: Any) -> list[str] | None:
    """Copy P1's reason list without inventing or discarding partial data."""
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        return None
    return list(value)


def _p1_text_field(contract: Any, field: str) -> str | None:
    if not isinstance(contract, dict):
        return None
    value = contract.get(field)
    return value if isinstance(value, str) else None


def _calendar_identity_ref(calendar_ref: Any) -> dict[str, Any] | None:
    """Project only deterministic calendar-contract fields for identity."""
    if not isinstance(calendar_ref, dict):
        return None
    projected: dict[str, Any] = {}
    for field in (
        "exchange", "source", "version", "covered_from", "covered_through",
        "coverage_type", "calendar_status",
    ):
        value = calendar_ref.get(field)
        projected[field] = value if isinstance(value, str) else None
    official_complete = calendar_ref.get("official_complete")
    projected["official_complete"] = official_complete if isinstance(official_complete, bool) else None
    as_of = calendar_ref.get("as_of")
    if isinstance(as_of, datetime):
        projected["as_of"] = as_of.isoformat()
    elif isinstance(as_of, str):
        projected["as_of"] = as_of
    else:
        projected["as_of"] = None
    open_dates = calendar_ref.get("open_dates")
    projected["open_dates"] = (
        list(open_dates)
        if isinstance(open_dates, list) and all(isinstance(item, str) for item in open_dates)
        else None
    )
    complete = calendar_ref.get("complete")
    projected["complete"] = complete if isinstance(complete, bool) else None
    operational_complete = calendar_ref.get("operational_complete")
    projected["operational_complete"] = (
        operational_complete if isinstance(operational_complete, bool) else None
    )
    provisional_open_dates = calendar_ref.get("provisional_open_dates")
    projected["provisional_open_dates"] = (
        list(provisional_open_dates)
        if isinstance(provisional_open_dates, list)
        and all(isinstance(item, str) for item in provisional_open_dates)
        else None
    )
    source_urls = calendar_ref.get("source_urls")
    projected["source_urls"] = (
        {str(key): value for key, value in sorted(source_urls.items()) if isinstance(value, str)}
        if isinstance(source_urls, dict) else None
    )
    return projected


def _p1_hash(code: str, frequency: str, source: str, adjustment: str,
             records: list[dict[str, Any]]) -> str:
    canonical_rows: list[dict[str, Any]] = []
    for row in records:
        canonical: dict[str, Any] = {"time": _bar_date(row)}
        for field in ("open", "high", "low", "close", "volume", "amount"):
            canonical[field] = _p1_canonical_value(_field_value(row, field))
        canonical_rows.append(canonical)
    content = {
        "code": code,
        "frequency": frequency,
        "source": source,
        "price_adjustment": adjustment,
        "records": canonical_rows,
    }
    return hashlib.sha256(_canonical_json(content)).hexdigest()


def _validated_input(
    input_snapshot: Any, *, allow_unverified_adjustment: bool = False,
) -> dict[str, Any]:
    if not isinstance(input_snapshot, dict):
        raise ValueError("input_snapshot_invalid")
    contract = input_snapshot.get("input_contract")
    if not isinstance(contract, dict):
        raise ValueError("input_contract_missing")
    if contract.get("schema_version") != _INPUT_SCHEMA:
        raise ValueError("input_contract_schema_unsupported")
    if contract.get("frequency") != "1d":
        raise ValueError("daily_forecast_requires_1d_input")

    origin_mode = input_snapshot.get("origin_mode")
    if origin_mode not in {"prospective", "retrospective_reconstruction"}:
        raise ValueError("origin_mode_unsupported")
    if contract.get("data_status") != "available":
        raise ValueError("input_contract_data_not_available")
    if contract.get("provisional") is not False:
        raise ValueError("daily_forecast_requires_completed_daily_bars")
    if origin_mode == "prospective" and contract.get("analysis_allowed") is not True:
        raise ValueError("input_contract_analysis_not_allowed")
    if origin_mode == "prospective" and contract.get("purpose") != "current_review":
        raise ValueError("prospective_input_requires_current_review_scope")
    if origin_mode == "prospective" and contract.get("completeness") != "complete":
        raise ValueError("prospective_input_completeness_not_confirmed")

    code = str(input_snapshot.get("code") or "").strip()
    exchange = str(input_snapshot.get("exchange") or "").strip().upper()
    contract_code = str(contract.get("code") or "").strip()
    if not code or not contract_code:
        raise ValueError("input_code_missing")
    if code != contract_code:
        raise ValueError("input_code_contract_mismatch")
    if not exchange:
        raise ValueError("input_exchange_missing")

    source = str(contract.get("source") or "").strip().lower()
    if not source or source == "unknown":
        raise ValueError("input_source_unknown")
    adjustment = str(contract.get("price_adjustment") or "").strip().lower()
    if (not adjustment or adjustment == "unknown") and not (
        allow_unverified_adjustment
        and origin_mode == "retrospective_reconstruction"
    ):
        raise ValueError("input_price_adjustment_unknown")

    raw_anchor = input_snapshot.get("anchor_date")
    try:
        anchor_date = date.fromisoformat(str(raw_anchor).strip()).isoformat()
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("anchor_date_invalid") from exc
    if str(raw_anchor).strip() != anchor_date:
        raise ValueError("anchor_date_must_be_iso_date")

    rows = input_snapshot.get("records")
    if not isinstance(rows, list) or not rows:
        raise ValueError("daily_records_missing")
    evidence_ref = contract.get("price_adjustment_evidence_ref")
    if source == "eod_snapshot":
        evidence_basis = contract.get("price_adjustment_evidence")
        evidence_payload = (
            {key: value for key, value in evidence_ref.items() if key != "evidence_sha256"}
            if isinstance(evidence_ref, dict) else None
        )
        evidence_days = {
            item.get("trade_date") for item in evidence_ref.get("rows", [])
            if isinstance(item, dict)
        } if isinstance(evidence_ref, dict) and isinstance(evidence_ref.get("rows"), list) else set()
        input_days = {_bar_date(row) for row in rows if isinstance(row, dict)}
        if (adjustment not in {"raw", "qfq", "hfq"}
                or not isinstance(evidence_basis, str) or not evidence_basis.strip()
                or not isinstance(evidence_payload, dict)
                or evidence_ref.get("schema_version") != "eod-adjustment-evidence-v1"
                or evidence_ref.get("status") != "verified"
                or evidence_ref.get("price_adjustment") != adjustment
                or evidence_ref.get("basis_reference") != evidence_basis
                or not evidence_days or evidence_days != input_days
                or evidence_ref.get("evidence_sha256") != _sha256(evidence_payload)):
            raise ValueError("input_price_adjustment_evidence_unavailable")
    record_count = contract.get("record_count")
    if isinstance(record_count, bool) or not isinstance(record_count, int):
        raise ValueError("input_record_count_invalid")
    if record_count != len(rows):
        raise ValueError("input_record_count_mismatch")

    normalized: list[dict[str, Any]] = []
    previous_date: str | None = None
    for raw in rows:
        if not isinstance(raw, dict):
            raise ValueError("daily_bar_not_object")
        _validate_ohlc_aliases(raw)
        day = _bar_date(raw)
        if previous_date is not None and day <= previous_date:
            raise ValueError("daily_bar_dates_not_strictly_increasing")
        if day > anchor_date:
            raise ValueError("daily_bar_after_anchor")
        previous_date = day
        bar = {"date": day}
        for key in ("open", "high", "low", "close"):
            value = _finite_number(_field_value(raw, key), f"daily_bar_{key}_invalid")
            if value <= 0:
                raise ValueError(f"daily_bar_{key}_not_positive")
            bar[key] = value
        # Keep only observed, finite optional values in the immutable normalized
        # input.  P1's source hash still covers the original row (including a
        # missing/invalid optional field); this copy is the exact usable input
        # offered to downstream models.  Never synthesize a replacement value.
        for key in ("volume", "amount"):
            raw_value = _field_value(raw, key)
            if raw_value in (None, ""):
                continue
            try:
                value = _finite_number(raw_value, f"daily_bar_{key}_invalid")
            except (ValueError, TypeError, OverflowError):
                continue
            if value >= 0:
                bar[key] = value
        if not bar["low"] <= bar["open"] <= bar["high"]:
            raise ValueError("daily_bar_ohlc_relationship_invalid")
        if not bar["low"] <= bar["close"] <= bar["high"]:
            raise ValueError("daily_bar_ohlc_relationship_invalid")
        if bar["low"] > bar["high"]:
            raise ValueError("daily_bar_ohlc_relationship_invalid")
        normalized.append(bar)

    if normalized[-1]["date"] != anchor_date:
        raise ValueError("anchor_date_last_record_mismatch")
    last_bar = contract.get("last_bar_at")
    if not isinstance(last_bar, str) or _date_key(last_bar) != anchor_date:
        raise ValueError("input_last_bar_mismatch")
    valid_count = contract.get("valid_record_count")
    invalid_count = contract.get("invalid_record_count")
    if isinstance(valid_count, bool) or not isinstance(valid_count, int) or valid_count != record_count:
        raise ValueError("input_valid_record_count_mismatch")
    if isinstance(invalid_count, bool) or not isinstance(invalid_count, int) or invalid_count != 0:
        raise ValueError("input_invalid_record_count_mismatch")
    for count_key in ("duplicate_count", "out_of_order_count"):
        count = contract.get(count_key)
        if isinstance(count, bool) or not isinstance(count, int) or count != 0:
            raise ValueError(f"input_contract_{count_key}_invalid")

    supplied_hash = contract.get("input_hash")
    if not isinstance(supplied_hash, str) or not _HASH_RE.fullmatch(supplied_hash):
        raise ValueError("input_contract_hash_invalid")
    recomputed_hash = _p1_hash(contract_code, "1d", _p1_source(source), adjustment, rows)
    if recomputed_hash != supplied_hash:
        raise ValueError("input_contract_hash_mismatch")

    market_input_ref = input_snapshot.get("market_input_ref")
    if market_input_ref is not None:
        expected_market_fields = {
            "code", "source", "trade_date", "adjustment_mode", "basis_reference_status",
            "basis_reference", "data_as_of", "input_sha256", "observation_cutoff_at",
            "observation_batch_refs",
        }
        if (not isinstance(market_input_ref, dict)
                or set(market_input_ref) != expected_market_fields
                or market_input_ref.get("code") != code
                or market_input_ref.get("source") != source
                or market_input_ref.get("trade_date") != anchor_date
                or market_input_ref.get("data_as_of") != anchor_date
                or market_input_ref.get("adjustment_mode") != "qfq"
                or adjustment != "qfq"
                or market_input_ref.get("basis_reference_status") != "known"
                or market_input_ref.get("basis_reference") != f"front_adjusted_as_of_{anchor_date}"
                or not isinstance(market_input_ref.get("input_sha256"), str)
                or not _HASH_RE.fullmatch(market_input_ref["input_sha256"])):
            raise ValueError("batch_market_input_ref_invalid")
        try:
            cutoff = datetime.fromisoformat(
                str(market_input_ref.get("observation_cutoff_at") or "").replace("Z", "+00:00")
            )
            if cutoff.tzinfo is None or cutoff.utcoffset() is None:
                raise ValueError("batch_market_input_cutoff_invalid")
        except (TypeError, ValueError) as exc:
            raise ValueError("batch_market_input_cutoff_invalid") from exc
        refs = market_input_ref.get("observation_batch_refs")
        if not isinstance(refs, list) or not refs:
            raise ValueError("batch_market_input_observation_refs_missing")
        for ref in refs:
            if (not isinstance(ref, dict) or ref.get("code") != code
                    or ref.get("source") != source
                    or not isinstance(ref.get("batch_id"), str) or not ref["batch_id"].strip()
                    or not isinstance(ref.get("payload_sha256"), str)
                    or not _HASH_RE.fullmatch(ref["payload_sha256"])):
                raise ValueError("batch_market_input_observation_ref_invalid")
            try:
                received = datetime.fromisoformat(
                    str(ref.get("received_at") or "").replace("Z", "+00:00")
                )
                if received.tzinfo is None or received.utcoffset() is None:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("batch_market_input_received_at_invalid") from exc
            if received.astimezone(timezone.utc) > cutoff.astimezone(timezone.utc):
                raise ValueError("batch_market_input_observation_after_cutoff")
        try:
            import pandas as pd
            from data_store.data_coverage_repo import payload_sha256
            market_frame = pd.DataFrame(rows)
            if "date" in market_frame.columns and "timestamps" not in market_frame.columns:
                market_frame = market_frame.rename(columns={"date": "timestamps"})
            if payload_sha256(market_frame) != market_input_ref["input_sha256"]:
                raise ValueError("batch_market_input_hash_mismatch")
        except (TypeError, KeyError, OverflowError) as exc:
            raise ValueError("batch_market_input_hash_invalid") from exc

    raw_as_of = input_snapshot.get("analysis_as_of")
    if raw_as_of in (None, ""):
        raw_as_of = contract.get("data_as_of")
    if raw_as_of in (None, ""):
        # The explicitly supplied anchor is the data cutoff when P1 has only
        # date-granularity provenance; never synthesize a receipt timestamp.
        analysis_as_of = anchor_date
    else:
        analysis_as_of = _analysis_cutoff(raw_as_of)

    frozen_input_ref = {
        "schema_version": contract["schema_version"],
        "frequency": "1d",
        "input_hash": supplied_hash,
        "record_count": record_count,
        "source": source,
        "source_label": (
            contract.get("source_label")
            if isinstance(contract.get("source_label"), str)
            else None
        ),
        "price_adjustment": adjustment,
        "price_adjustment_evidence": (
            contract.get("price_adjustment_evidence")
            if isinstance(contract.get("price_adjustment_evidence"), str)
            else None
        ),
        "price_adjustment_evidence_ref": (
            evidence_ref if source == "eod_snapshot" and isinstance(evidence_ref, dict) else None
        ),
        "last_bar_at": last_bar,
        "data_as_of": (
            contract.get("data_as_of")
            if isinstance(contract.get("data_as_of"), str)
            else None
        ),
        "analysis_allowed": contract.get("analysis_allowed"),
        "completeness": contract.get("completeness"),
        "data_status": _p1_text_field(contract, "data_status"),
        "reason_codes": _p1_reason_codes(contract.get("reason_codes")),
        "purpose": _p1_text_field(contract, "purpose"),
        "analysis_scope": _p1_text_field(contract, "analysis_scope"),
    }
    if isinstance(market_input_ref, dict):
        frozen_input_ref["market_input_ref"] = dict(market_input_ref)
    return {
        "bars": normalized,
        "contract": contract,
        "code": code,
        "exchange": exchange,
        "anchor_date": anchor_date,
        "origin_mode": origin_mode,
        "analysis_as_of": analysis_as_of,
        "input_hash": supplied_hash,
        "input_ref": frozen_input_ref,
    }


def _model_descriptor(model_ref: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(model_ref, str):
        model_id = model_ref.strip()
        supplied: dict[str, Any] = {}
    elif isinstance(model_ref, dict):
        model_id = str(model_ref.get("model_id") or "").strip()
        supplied = model_ref
    else:
        raise ValueError("model_ref_invalid")
    if model_id not in _MODEL_IDS:
        raise ValueError("model_ref_unsupported")
    implementation_hash = supplied.get("implementation_hash")
    if implementation_hash is not None and (
        not isinstance(implementation_hash, str)
        or not _HASH_RE.fullmatch(implementation_hash)
    ):
        raise ValueError("model_implementation_hash_invalid")
    descriptor = {
        "model_id": model_id,
        "formula_version": model_id,
        "implementation_hash": implementation_hash,
        "implementation_hash_status": (
            "provided" if implementation_hash is not None else "unavailable"
        ),
    }
    return model_id, descriptor


def _model_input_feature_audit(model_id: str, bars: list[dict[str, Any]]) -> dict[str, Any]:
    """Describe fields present in the admitted input and those each baseline uses."""
    fields = ("open", "high", "low", "close", "volume", "amount")
    available = [
        field for field in fields
        if bars and all(field in bar and isinstance(bar[field], (int, float))
                        and math.isfinite(float(bar[field])) for bar in bars)
    ]
    if model_id == "zero-return-b0-v1":
        point_features = ["close"]
        interval_features: list[str] = []
    elif model_id in {"legacy-drift-b1-v1", "asym-shrink-b2-v1"}:
        point_features = ["close"]
        interval_features = ["close", "high", "low"]
    else:
        point_features, interval_features = [], []
    used = list(dict.fromkeys(point_features + interval_features))
    excluded_context = ["index", "sector", "news", "money_flow"]
    return {
        "schema": "daily-forecast-feature-audit-v1",
        "model_id": model_id,
        "available_in_input": available,
        "unavailable_in_input": [field for field in ("volume", "amount") if field not in available],
        "used": used,
        "used_for_point_estimate": point_features,
        "used_for_uncertainty": interval_features,
        "unused_available": [field for field in available if field not in used],
        "not_in_model_input": excluded_context,
        "excluded": {
            **{field: "available_but_not_consumed_by_model_formula"
               for field in available if field not in used},
            **{field: "not_in_forecast_input_contract" for field in excluded_context},
        },
    }


def calendar_is_officially_complete(calendar_ref: Any) -> bool:
    """Strict check for official full-year calendar provenance."""
    return bool(
        isinstance(calendar_ref, dict)
        and calendar_ref.get("official_complete") is True
        and calendar_ref.get("coverage_type") == "full_year_reviewed"
    )


def _calendar_targets(calendar_ref: Any, exchange: str, anchor_date: str,
                      generated: datetime, *, require_official: bool = False
                      ) -> tuple[list[str] | None, dict[str, Any] | None, str | None]:
    if calendar_ref is None:
        return None, None, "target_calendar_unconfirmed"
    if not isinstance(calendar_ref, dict):
        return None, None, "calendar_reference_invalid"
    required = ("exchange", "source", "version", "as_of", "covered_from",
                "covered_through", "open_dates", "complete")
    if any(key not in calendar_ref for key in required):
        return None, None, "calendar_reference_incomplete"
    if str(calendar_ref.get("exchange") or "").strip().upper() != exchange:
        return None, None, "calendar_exchange_mismatch"
    official_complete = calendar_ref.get("official_complete")
    operational_complete = calendar_ref.get("operational_complete")
    if require_official and not calendar_is_officially_complete(calendar_ref):
        return None, None, "calendar_not_officially_complete"
    if calendar_ref.get("complete") is not True and operational_complete is not True:
        return None, None, "calendar_not_complete"
    source = str(calendar_ref.get("source") or "").strip()
    version = str(calendar_ref.get("version") or "").strip()
    if not source or source.lower() == "unknown" or not version:
        return None, None, "calendar_provenance_missing"
    try:
        as_of = _aware_datetime(calendar_ref["as_of"], "calendar_as_of_invalid")
        covered_from = date.fromisoformat(str(calendar_ref["covered_from"])).isoformat()
        covered_through = date.fromisoformat(str(calendar_ref["covered_through"])).isoformat()
    except (ValueError, TypeError) as exc:
        return None, None, str(exc) if str(exc).startswith("calendar_") else "calendar_coverage_invalid"
    if as_of.astimezone(timezone.utc) > generated.astimezone(timezone.utc):
        return None, None, "calendar_as_of_after_generated_at"
    if covered_from > anchor_date or covered_through < anchor_date or covered_from > covered_through:
        return None, None, "calendar_does_not_cover_anchor"
    raw_open_dates = calendar_ref.get("open_dates")
    if not isinstance(raw_open_dates, list):
        return None, None, "calendar_open_dates_invalid"
    open_dates: list[str] = []
    try:
        for item in raw_open_dates:
            if not isinstance(item, str):
                raise ValueError
            normalized = date.fromisoformat(item).isoformat()
            if item != normalized:
                raise ValueError
            open_dates.append(normalized)
    except ValueError:
        return None, None, "calendar_open_dates_invalid"
    if any(right <= left for left, right in zip(open_dates, open_dates[1:])):
        return None, None, "calendar_open_dates_not_unique_sorted"
    if any(day < covered_from or day > covered_through for day in open_dates):
        return None, None, "calendar_open_dates_outside_coverage"
    provisional_dates = calendar_ref.get("provisional_open_dates", [])
    if not isinstance(provisional_dates, list):
        return None, None, "calendar_provisional_dates_invalid"
    if any(item not in open_dates for item in provisional_dates):
        return None, None, "calendar_provisional_dates_not_open"
    targets = [day for day in open_dates if day > anchor_date][:3]
    if len(targets) != 3:
        return None, None, "calendar_does_not_cover_three_sessions"
    ref = {
        "exchange": exchange,
        "source": source,
        "version": version,
        "as_of": as_of.isoformat(),
        "covered_from": covered_from,
        "covered_through": covered_through,
        "open_dates": open_dates,
        "complete": calendar_ref.get("complete") is True,
        "operational_complete": operational_complete,
        "official_complete": official_complete,
        "coverage_type": calendar_ref.get("coverage_type"),
        "calendar_status": calendar_ref.get("calendar_status"),
        "provisional_open_dates": list(provisional_dates),
        "source_urls": calendar_ref.get("source_urls"),
    }
    return targets, ref, None


def _b1_parameters(bars: list[dict[str, Any]]) -> tuple[float, float]:
    if len(bars) < 11:
        raise ValueError("b1_requires_11_daily_closes")
    closes = [bar["close"] for bar in bars]
    returns = [closes[index] / closes[index - 1] - 1.0
               for index in range(1, len(closes))]
    if any(not math.isfinite(value) for value in returns):
        raise ValueError("b1_return_nonfinite")
    last5 = returns[-5:]
    last20 = returns[-20:]
    mu = (math.fsum(last5) / len(last5) + math.fsum(last20) / len(last20)) / 2.0
    mean20 = math.fsum(last20) / len(last20)
    if len(last20) < 2:
        raise ValueError("b1_close_volatility_unavailable")
    variance = math.fsum((value - mean20) ** 2 for value in last20) / (len(last20) - 1)
    sigma_close = math.sqrt(max(variance, 0.0))
    range_parts = []
    for bar in bars[-20:]:
        # Use the same Parkinson-style expression as the frozen frontend.
        part = math.log(bar["high"] / bar["low"]) ** 2 / (4.0 * math.log(2.0))
        if not math.isfinite(part):
            raise ValueError("b1_range_volatility_nonfinite")
        range_parts.append(part)
    sigma_range = math.sqrt(math.fsum(range_parts) / len(range_parts)) if len(range_parts) >= 5 else 0.0
    sigma_band = max(sigma_close, sigma_range)
    if not all(math.isfinite(value) for value in (mu, sigma_close, sigma_band)):
        raise ValueError("b1_volatility_nonfinite")
    if sigma_band <= 0:
        raise ValueError("b1_volatility_unavailable")
    drift = min(max(mu, -0.5 * sigma_close), 0.5 * sigma_close)
    return drift, sigma_band


def _b2_asym_parameters(bars: list[dict[str, Any]]) -> tuple[float, float]:
    """Research-only asymmetric shrinkage candidate (asym-shrink-b2-v1).

    The previously cited broad walk-forward result was not independently
    validated for point-in-time inputs and an untouched holdout. Keep this
    formula available for explicit comparison; it is not a confirmed model.
    """
    b1_drift, sigma_band = _b1_parameters(bars)
    closes = [bar["close"] for bar in bars]
    returns = [closes[index] / closes[index - 1] - 1.0 for index in range(1, len(closes))]
    last5 = returns[-5:]
    last20 = returns[-20:]
    mean5 = math.fsum(last5) / len(last5)
    mean20 = math.fsum(last20) / len(last20)
    variance = math.fsum((value - mean20) ** 2 for value in last20) / (len(last20) - 1)
    sigma_close = math.sqrt(max(variance, 0.0))

    ret5_pct = (closes[-1] / closes[-6] - 1.0) * 100.0 if len(closes) >= 6 and closes[-6] > 0 else 0.0
    if ret5_pct >= 5.0:
        drift = min(max(-0.20 * mean5, -0.25 * sigma_close), 0.25 * sigma_close)
    else:
        drift = 0.25 * b1_drift
    return drift, sigma_band


def _unavailable(
    *, request_id: str | None, generated_at: str | None, input_snapshot: Any,
    model_ref: Any, reasons: list[str], calendar_ref: Any = None,
) -> dict[str, Any]:
    code = input_snapshot.get("code") if isinstance(input_snapshot, dict) else None
    exchange = input_snapshot.get("exchange") if isinstance(input_snapshot, dict) else None
    anchor_date = input_snapshot.get("anchor_date") if isinstance(input_snapshot, dict) else None
    contract = input_snapshot.get("input_contract") if isinstance(input_snapshot, dict) else None
    input_hash = contract.get("input_hash") if isinstance(contract, dict) else None
    safe_code = code if isinstance(code, str) else None
    safe_exchange = exchange if isinstance(exchange, str) else None
    safe_anchor = anchor_date if isinstance(anchor_date, str) else None
    safe_origin_mode = (
        input_snapshot.get("origin_mode")
        if isinstance(input_snapshot, dict) and isinstance(input_snapshot.get("origin_mode"), str)
        else None
    )
    safe_model_ref: dict[str, Any] | str | None
    if isinstance(model_ref, str):
        safe_model_ref = model_ref
    elif isinstance(model_ref, dict):
        safe_model_ref = {
            key: value for key, value in model_ref.items()
            if key in {"model_id", "formula_version", "implementation_hash",
                       "implementation_hash_status"}
            and (isinstance(value, (str, int, float, bool)) or value is None)
            and not (isinstance(value, float) and not math.isfinite(value))
        }
    else:
        safe_model_ref = None
    safe_input_ref = {
        "schema_version": _p1_text_field(contract, "schema_version"),
        "frequency": _p1_text_field(contract, "frequency"),
        "input_hash": input_hash if isinstance(input_hash, str) else None,
        "record_count": (
            contract.get("record_count")
            if isinstance(contract, dict)
            and isinstance(contract.get("record_count"), int)
            and not isinstance(contract.get("record_count"), bool)
            else None
        ),
        "source": _p1_text_field(contract, "source"),
        "price_adjustment": _p1_text_field(contract, "price_adjustment"),
        "price_adjustment_evidence": _p1_text_field(contract, "price_adjustment_evidence"),
        "price_adjustment_evidence_ref": (
            contract.get("price_adjustment_evidence_ref")
            if isinstance(contract, dict) and isinstance(contract.get("price_adjustment_evidence_ref"), dict)
            else None
        ),
        "last_bar_at": _p1_text_field(contract, "last_bar_at"),
        "data_as_of": _p1_text_field(contract, "data_as_of"),
        "analysis_allowed": (
            contract.get("analysis_allowed")
            if isinstance(contract, dict) and isinstance(contract.get("analysis_allowed"), bool)
            else None
        ),
        "completeness": _p1_text_field(contract, "completeness"),
        "provisional": (
            contract.get("provisional")
            if isinstance(contract, dict) and isinstance(contract.get("provisional"), bool)
            else None
        ),
        "data_status": _p1_text_field(contract, "data_status"),
        "reason_codes": _p1_reason_codes(
            contract.get("reason_codes") if isinstance(contract, dict) else None
        ),
        "purpose": _p1_text_field(contract, "purpose"),
        "analysis_scope": _p1_text_field(contract, "analysis_scope"),
    }
    target_identity = {
        "version": TARGET_DEFINITION_VERSION,
        "return_definition": "C[t+h]/C[t]-1",
        "horizons_sessions": list(_HORIZONS),
        "resolution": "unconfirmed",
        "calendar_ref": _calendar_identity_ref(calendar_ref),
    }
    identity = {
        "request_id": request_id,
        "code": safe_code,
        "exchange": safe_exchange,
        "anchor_date": safe_anchor,
        "origin_mode": safe_origin_mode,
        "input_ref": safe_input_ref,
        "model_ref": safe_model_ref,
        "target_contract": target_identity,
        "status": "unavailable",
        "reason_codes": sorted(set(reasons)),
    }
    identity_hash = _sha256(identity)
    snapshot = {
        "schema_version": SCHEMA_VERSION,
        "request_id": request_id,
        "forecast_id": "dfv1-" + identity_hash,
        "identity_hash": identity_hash,
        "code": safe_code,
        "exchange": safe_exchange,
        "origin_mode": safe_origin_mode,
        "generated_at": generated_at,
        "analysis_as_of": None,
        "data_status": "unavailable",
        "reason_codes": sorted(set(reasons)),
        "anchor": {
            "date": safe_anchor,
            "price": None,
        },
        "input_ref": safe_input_ref,
        "model_ref": safe_model_ref,
        "horizon_window_diagnostics": None,
        "target_definition_version": TARGET_DEFINITION_VERSION,
        "horizon_results": [
            {
                "horizon_sessions": h,
                "target_date": None,
                "target_resolution": "unconfirmed",
                "point_return": None,
                "point_price": None,
                "lower_scenario": None,
                "upper_scenario": None,
                "interval": None,
                "availability": "unavailable",
                "reason_codes": sorted(set(reasons)),
                "label_state": "pending",
            }
            for h in _HORIZONS
        ],
    }
    snapshot["content_hash"] = _sha256(snapshot)
    return snapshot


class DailyForecastService:
    """Purely calculate deterministic B0/B1 close-to-close scenarios."""

    def predict(
        self,
        input_snapshot: dict[str, Any],
        model_ref: str | dict[str, Any],
        *,
        generated_at: str,
        request_id: str,
        calendar_ref: dict[str, Any] | None = None,
        allow_unverified_adjustment: bool = False,
        require_official_calendar: bool = False,
    ) -> dict[str, Any]:
        reasons: list[str] = []
        request = request_id.strip() if isinstance(request_id, str) and request_id.strip() else None
        try:
            generated_dt = _aware_datetime(generated_at, "generated_at_invalid_or_timezone_unknown")
            generated_iso = generated_dt.isoformat()
        except ValueError as exc:
            return _unavailable(
                request_id=request, generated_at=None, input_snapshot=input_snapshot,
                model_ref=model_ref, reasons=[str(exc)], calendar_ref=calendar_ref,
            )
        if request is None:
            return _unavailable(
                request_id=None, generated_at=generated_iso, input_snapshot=input_snapshot,
                model_ref=model_ref, reasons=["request_id_required"], calendar_ref=calendar_ref,
            )
        try:
            context = _validated_input(
                input_snapshot,
                allow_unverified_adjustment=allow_unverified_adjustment,
            )
            model_id, model_descriptor = _model_descriptor(model_ref)
        except (ValueError, TypeError, OverflowError) as exc:
            return _unavailable(
                request_id=request, generated_at=generated_iso, input_snapshot=input_snapshot,
                model_ref=model_ref, reasons=[str(exc) or "input_unavailable"],
                calendar_ref=calendar_ref,
            )

        anchor_date = context["anchor_date"]
        if context["input_ref"].get("price_adjustment") == "unknown":
            reasons.append("price_adjustment_basis_unknown")
        if generated_dt.astimezone(_SHANGHAI).date() < date.fromisoformat(anchor_date):
            return _unavailable(
                request_id=request, generated_at=generated_iso, input_snapshot=input_snapshot,
                model_ref=model_descriptor, reasons=["generated_at_before_anchor"],
                calendar_ref=calendar_ref,
            )
        cutoff = context["analysis_as_of"]
        try:
            try:
                cutoff_date = date.fromisoformat(cutoff)
            except ValueError:
                cutoff_dt = _aware_datetime(cutoff, "analysis_as_of_invalid")
                if cutoff_dt.astimezone(timezone.utc) > generated_dt.astimezone(timezone.utc):
                    raise ValueError("analysis_as_of_after_generated_at")
            else:
                if cutoff_date > generated_dt.astimezone(_SHANGHAI).date():
                    raise ValueError("analysis_as_of_after_generated_at")
        except ValueError as exc:
            return _unavailable(
                request_id=request, generated_at=generated_iso, input_snapshot=input_snapshot,
                model_ref=model_descriptor, reasons=[str(exc)], calendar_ref=calendar_ref,
            )
        bars = context["bars"]
        model_descriptor["input_feature_audit"] = _model_input_feature_audit(model_id, bars)
        horizon_window_diagnostics = build_horizon_window_diagnostics(
            bars,
            anchor_date=anchor_date,
            model_id=model_id,
        )
        # Keep the exact normalized rows consumed by the forecast with the
        # immutable result.  The raw P1 input hash remains the source-contract
        # identity; this second digest pins the normalized model input itself.
        model_input_payload = {
            "schema_version": "daily-forecast-model-input-v1",
            "records": bars,
        }
        model_input_sha256 = _sha256(model_input_payload)
        input_ref = {
            **context["input_ref"],
            "model_input_snapshot_sha256": model_input_sha256,
        }
        anchor_price = bars[-1]["close"]
        try:
            if model_id == "zero-return-b0-v1":
                drift, sigma_band = 0.0, None
            elif model_id == "asym-shrink-b2-v1":
                drift, sigma_band = _b2_asym_parameters(bars)
            else:
                drift, sigma_band = _b1_parameters(bars)
        except (ValueError, OverflowError, ZeroDivisionError) as exc:
            return _unavailable(
                request_id=request, generated_at=generated_iso, input_snapshot=input_snapshot,
                model_ref=model_descriptor, reasons=[str(exc) or "model_calculation_unavailable"],
                calendar_ref=calendar_ref,
            )

        targets, normalized_calendar, calendar_reason = _calendar_targets(
            calendar_ref, context["exchange"], anchor_date, generated_dt,
            require_official=require_official_calendar,
        )
        if calendar_reason:
            reasons.append(calendar_reason)
        if targets and context["origin_mode"] == "prospective":
            from data_store.official_calendar import prospective_target_session

            requested_target = prospective_target_session(generated_dt)
            if requested_target is None or targets[0] != requested_target:
                unavailable = _unavailable(
                    request_id=request, generated_at=generated_iso, input_snapshot=input_snapshot,
                    model_ref=model_descriptor, reasons=["prospective_forecast_anchor_out_of_date"],
                    calendar_ref=calendar_ref,
                )
                unavailable["forecast_target_session"] = requested_target
                # This diagnostic is part of the immutable API snapshot. The
                # unavailable helper has already hashed its base payload, so
                # recompute the digest after adding the field.
                unavailable.pop("content_hash", None)
                unavailable["content_hash"] = _sha256(unavailable)
                return unavailable
        target_dates = targets or [None, None, None]
        provisional_target_dates = set(
            normalized_calendar.get("provisional_open_dates", [])
            if isinstance(normalized_calendar, dict) else []
        )
        target_resolution = (
            "unconfirmed" if not targets
            else "provisional" if any(day in provisional_target_dates for day in target_dates)
            else "confirmed"
        )
        if context["origin_mode"] == "retrospective_reconstruction":
            reasons.append("retrospective_reconstruction_not_prospective")
        target_contract = {
            "version": TARGET_DEFINITION_VERSION,
            "return_definition": "C[t+h]/C[t]-1",
            "horizons_sessions": list(_HORIZONS),
            "target_dates": target_dates,
            "target_resolution": target_resolution,
            "provisional_target_dates": sorted(
                day for day in target_dates if day in provisional_target_dates
            ),
            "calendar_ref": normalized_calendar,
        }
        identity = {
            "namespace": SCHEMA_VERSION,
            "request_id": request,
            "code": context["code"],
            "exchange": context["exchange"],
            "origin_mode": context["origin_mode"],
            "anchor_date": anchor_date,
            "input_ref": input_ref,
            "model_ref": model_descriptor,
            "target_contract": target_contract,
        }
        identity_hash = _sha256(identity)
        horizon_results = []
        for horizon, target_date in zip(_HORIZONS, target_dates):
            try:
                if model_id == "zero-return-b0-v1":
                    point_price = anchor_price
                    point_return = 0.0
                    lower = upper = None
                    interval = None
                else:
                    exponent = drift * horizon
                    root_horizon = math.sqrt(horizon)
                    point_price = anchor_price * math.exp(exponent)
                    point_return = point_price / anchor_price - 1.0
                    upper = anchor_price * math.exp(exponent + sigma_band * root_horizon)
                    lower = anchor_price * math.exp(exponent - sigma_band * root_horizon)
                    if not all(math.isfinite(value) and value > 0 for value in (point_price, upper, lower)):
                        raise ValueError("b1_forecast_numeric_boundary")
                    if not math.isfinite(point_return):
                        raise ValueError("b1_forecast_return_nonfinite")
                    interval = {
                        "method": "legacy_uncalibrated_1sigma",
                        "nominal_coverage": None,
                        "calibration_n": 0,
                        "interval_target": "close_scenario_not_calibrated",
                        "lower_scenario": lower,
                        "upper_scenario": upper,
                    }
                horizon_results.append({
                    "horizon_sessions": horizon,
                    "target_date": target_date,
                    "target_resolution": (
                        "provisional" if target_date in provisional_target_dates else
                        "confirmed" if targets else "unconfirmed"
                    ),
                    "point_return": point_return,
                    "point_price": point_price,
                    "lower_scenario": lower,
                    "upper_scenario": upper,
                    "interval": interval,
                    "availability": "available",
                    "reason_codes": [],
                    "label_state": "pending",
                })
            except (OverflowError, ValueError, ZeroDivisionError) as exc:
                reason = str(exc) or "forecast_numeric_boundary"
                reasons.append(reason)
                horizon_results.append({
                    "horizon_sessions": horizon,
                    "target_date": target_date,
                    "target_resolution": (
                        "provisional" if target_date in provisional_target_dates else
                        "confirmed" if targets else "unconfirmed"
                    ),
                    "point_return": None,
                    "point_price": None,
                    "lower_scenario": None,
                    "upper_scenario": None,
                    "interval": None,
                    "availability": "unavailable",
                    "reason_codes": [reason],
                    "label_state": "pending",
                })

        if any(item["availability"] == "unavailable" for item in horizon_results):
            # Keep the forecast atomic: a numeric-boundary failure does not
            # leave a partial three-horizon snapshot looking complete.
            reasons = sorted(set(reasons))
            for item in horizon_results:
                item.update({
                    "point_return": None,
                    "point_price": None,
                    "lower_scenario": None,
                    "upper_scenario": None,
                    "interval": None,
                    "availability": "unavailable",
                })
                item["reason_codes"] = sorted(set(item["reason_codes"] + reasons))
            data_status = "unavailable"
        else:
            data_status = "available"

        snapshot = {
            "schema_version": SCHEMA_VERSION,
            "request_id": request,
            "forecast_id": "dfv1-" + identity_hash,
            "identity_hash": identity_hash,
            "code": context["code"],
            "exchange": context["exchange"],
            "origin_mode": context["origin_mode"],
            "generated_at": generated_iso,
            "analysis_as_of": context["analysis_as_of"],
            "data_status": data_status,
            "reason_codes": sorted(set(reasons)),
            "anchor": {"date": anchor_date, "price": anchor_price},
            "input_ref": input_ref,
            "model_input_snapshot": {
                **model_input_payload,
                "sha256": model_input_sha256,
            },
            "model_ref": model_descriptor,
            "horizon_window_diagnostics": horizon_window_diagnostics,
            "target_definition_version": TARGET_DEFINITION_VERSION,
            "target_contract": target_contract,
            "horizon_results": horizon_results,
        }
        snapshot["content_hash"] = _sha256(snapshot)
        return snapshot
