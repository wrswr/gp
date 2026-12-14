"""Versioned, deterministic input contracts for quantitative consumers.

This module is deliberately pure: it neither reads from providers nor mutates
the caller's payload. The contract describes the records actually returned by
the K-line service; it is not a model-validity or investment recommendation.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo


SCHEMA_VERSION = "lumo-quant-input-v1"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_OHLC_FIELDS = ("open", "high", "low", "close")
_OPTIONAL_FIELDS = ("volume", "amount")
_FIELD_ALIASES = {
    "date": ("date", "timestamp", "timestamps", "datetime"),
    "open": ("open", "o"),
    "high": ("high", "h"),
    "low": ("low", "l"),
    "close": ("close", "c"),
    "volume": ("volume", "vol"),
    "amount": ("amount", "turnover"),
}
_FREQUENCY_ALIASES = {
    "daily": "1d", "day": "1d", "1d": "1d", "240": "1d",
    "5": "5m", "5m": "5m", "15": "15m", "15m": "15m",
    "30": "30m", "30m": "30m", "60": "60m", "60m": "60m",
    "1h": "60m",
}


def _pick(row: dict[str, Any], field: str) -> tuple[Any, str | None, bool]:
    """Use the first present alias; report conflicting aliases deterministically."""
    aliases = _FIELD_ALIASES[field]
    found = [(name, row[name]) for name in aliases if name in row]
    if not found:
        return None, None, False
    selected = found[0][1]
    selected_value = _canonical_value(selected)
    conflict = any(_canonical_value(value) != selected_value for _, value in found[1:])
    return selected, found[0][0], conflict


def _canonical_value(value: Any) -> str | None:
    """Stable scalar representation that rejects JSON NaN/Infinity."""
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
    # Avoid Decimal.normalize(): it applies the ambient context precision and
    # can silently round a long provider value. This only normalizes notation.
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _time_key(value: Any, frequency: str) -> tuple[str | None, dt.datetime | None, str | None]:
    """Return Shanghai date/minute key, instant and a quality error if invalid."""
    text = str(value or "").strip()
    if not text:
        return None, None, "missing_timestamp"
    if frequency == "1d" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return dt.date.fromisoformat(text).isoformat(), None, None
        except ValueError:
            return None, None, "invalid_timestamp"
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None, None, "invalid_timestamp"
    if parsed.tzinfo is not None:
        instant = parsed.astimezone(dt.timezone.utc)
        local = parsed.astimezone(_SHANGHAI).replace(tzinfo=None)
    else:
        instant = None
        local = parsed
    if frequency == "1d":
        return local.date().isoformat(), instant, None
    local = local.replace(microsecond=0)
    return local.strftime("%Y-%m-%d %H:%M:%S"), instant, None


def _request_datetime(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        parsed = value
    else:
        try:
            parsed = dt.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except (ValueError, TypeError, AttributeError):
            return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(dt.timezone.utc)


def _aware_iso(value: Any) -> tuple[str | None, str | None]:
    if value in (None, ""):
        return None, "received_at_missing"
    parsed = _request_datetime(value)
    if parsed is None:
        return None, "received_at_timezone_unknown"
    return parsed.astimezone(_SHANGHAI).isoformat(), None


def _base_provider(value: Any) -> str:
    source = str(value or "unknown").strip().lower()
    for suffix in (":stale-cache", ":cache", ":stale"):
        if source.endswith(suffix):
            source = source[: -len(suffix)]
    return source or "unknown"


def _input_hash(code: str, frequency: str, source: str, adjustment: str,
                records: list[dict[str, Any]]) -> str:
    content = {
        "code": code,
        "frequency": frequency,
        "source": source,
        "price_adjustment": adjustment,
        "records": records,
    }
    encoded = json.dumps(
        content, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _verified_eod_adjustment_evidence(payload: dict[str, Any], adjustment: str) -> tuple[dict[str, Any] | None, str | None]:
    """Validate the EOD reader's manifest-bound adjustment evidence envelope."""
    contract = payload.get("adjustment_contract")
    ref = payload.get("adjustment_evidence_ref")
    if not isinstance(contract, dict) or not isinstance(ref, dict):
        return None, None
    if (ref.get("schema_version") != "eod-adjustment-evidence-v1"
            or ref.get("status") != "verified"
            or ref.get("price_adjustment") != adjustment
            or ref.get("basis_reference") != contract.get("basis_reference")
            or contract.get("adjustment_mode") != adjustment
            or contract.get("basis_reference_status") != "known"
            or not isinstance(contract.get("basis_reference"), str)
            or not contract["basis_reference"].strip()):
        return None, None
    rows = ref.get("rows")
    records = payload.get("records")
    if not isinstance(rows, list) or not rows or not isinstance(records, list) or not records:
        return None, None
    days = {str(row.get("date") or row.get("trade_date") or "")[:10]
            for row in records if isinstance(row, dict)}
    expected_code = str(payload.get("code") or "").strip().upper().split(".", 1)[0].zfill(6)
    evidence_days: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            return None, None
        day = row.get("trade_date")
        evidence_code = row.get("code")
        row_index = row.get("manifest_row_index")
        snapshot_id = row.get("snapshot_id")
        manifest_hash = row.get("manifest_input_sha256")
        source_id = row.get("source_id")
        row_contract = row.get("adjustment_contract")
        if (not isinstance(day, str) or len(day) != 10
                or evidence_code != expected_code
                or isinstance(row_index, bool) or not isinstance(row_index, int) or row_index < 0
                or not isinstance(snapshot_id, str) or not snapshot_id
                or not isinstance(manifest_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", manifest_hash)
                or not isinstance(source_id, str) or not source_id.strip()
                or not isinstance(row_contract, dict)
                or row_contract.get("adjustment_mode") != adjustment
                or row_contract.get("basis_reference_status") != "known"
                or row_contract.get("basis_reference") != contract.get("basis_reference")
                or row.get("row_adjustment_basis") != adjustment):
            return None, None
        if day in evidence_days:
            return None, None
        evidence_days.add(day)
    if evidence_days != days:
        return None, None
    evidence_payload = {key: value for key, value in ref.items() if key != "evidence_sha256"}
    try:
        digest = hashlib.sha256(json.dumps(
            evidence_payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
    except (TypeError, ValueError, OverflowError):
        return None, None
    if ref.get("evidence_sha256") != digest:
        return None, None
    return dict(ref), contract["basis_reference"]


def build_kline_input_contract(payload: Any, *, request_at: Any) -> dict[str, Any]:
    """Build a stable input/data-quality contract from a K-line response payload.

    Row order is preserved for hashing and validation. Date aliases are read
    in priority ``date``, ``timestamp``, ``timestamps``, ``datetime``; OHLCV
    aliases prefer canonical long names before short provider names. Conflicting
    aliases are reported and fail current analysis rather than silently guessed.
    """
    if not isinstance(payload, dict):
        payload = {}
    reasons: set[str] = set()
    code = str(payload.get("code") or "").strip()
    frequency_raw = str(payload.get("period") or "").strip().lower()
    frequency = _FREQUENCY_ALIASES.get(frequency_raw, frequency_raw or "unknown")
    purpose = str(payload.get("purpose") or "display_history").strip().lower()
    source_raw = payload.get("source")
    source = _base_provider(source_raw)
    if source == "unknown":
        reasons.add("source_unknown")
    if not code:
        reasons.add("code_missing")
    if frequency == "unknown":
        reasons.add("frequency_unknown")
    adjustment_raw = (
        payload.get("price_adjustment")
        or payload.get("adjustment")
        or payload.get("adjustment_mode")
    )
    if not adjustment_raw and isinstance(payload.get("adjustment_contract"), dict):
        adjustment_raw = payload["adjustment_contract"].get("adjustment_mode")
    adjustment = str(adjustment_raw or "unknown").strip().lower() or "unknown"
    adjustment_evidence_ref = None
    adjustment_evidence = None
    if source == "eod_snapshot":
        adjustment_evidence_ref, adjustment_evidence = _verified_eod_adjustment_evidence(
            payload, adjustment,
        )
        if adjustment_evidence_ref is None:
            adjustment = "unknown"
            reasons.add("price_adjustment_evidence_missing_or_invalid")
    if adjustment == "unknown":
        reasons.add("price_adjustment_unknown")

    request_dt = _request_datetime(request_at)
    if request_dt is None:
        reasons.add("request_at_invalid_or_timezone_unknown")
        request_iso = None
    else:
        request_iso = request_dt.astimezone(_SHANGHAI).isoformat()

    raw_received = payload.get("received_at")
    cache_status = str(payload.get("cache_status") or "unknown")
    if source.startswith("local") or cache_status == "local_fallback":
        # Legacy local fallback stamps service time, not the local file's
        # actual receipt/creation time. Do not promote that timestamp.
        received_at = None
        reasons.add("received_at_unavailable_for_local_file")
    else:
        received_at, received_reason = _aware_iso(raw_received)
        if received_reason:
            reasons.add(received_reason)

    raw_observation_refs = payload.get("source_observation_refs")
    observation_refs: list[dict[str, str]] | None = None
    observation_refs_invalid = False
    if raw_observation_refs is not None:
        observation_refs = []
        if not isinstance(raw_observation_refs, list):
            observation_refs_invalid = True
        else:
            for ref in raw_observation_refs:
                if not isinstance(ref, dict):
                    observation_refs_invalid = True
                    continue
                ref_code = str(ref.get("code") or "").strip()
                ref_source = str(ref.get("source") or "").strip().lower()
                batch_id = str(ref.get("batch_id") or "").strip()
                payload_sha256 = str(ref.get("payload_sha256") or "").strip().lower()
                ref_received_at, received_reason = _aware_iso(ref.get("received_at"))
                if (
                    ref_code != code
                    or ref_source != source
                    or not batch_id
                    or not re.fullmatch(r"[0-9a-f]{64}", payload_sha256)
                    or received_reason is not None
                    or ref_received_at is None
                ):
                    observation_refs_invalid = True
                    continue
                observation_refs.append({
                    "code": ref_code,
                    "source": ref_source,
                    "batch_id": batch_id,
                    "payload_sha256": payload_sha256,
                    "received_at": ref_received_at,
                })
        if observation_refs_invalid:
            reasons.add("source_observation_refs_invalid")
    source_lineage_sha256 = None
    if observation_refs:
        source_lineage_sha256 = hashlib.sha256(json.dumps(
            observation_refs, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()

    records_present = "records" in payload and isinstance(payload.get("records"), list)
    raw_records = payload.get("records")
    if not records_present:
        record_count: int | None = None
        rows = []
        reasons.add("records_missing_or_invalid_type")
    else:
        rows = raw_records
        record_count = len(rows)

    canonical_rows: list[dict[str, Any]] = []
    row_keys: list[str | None] = []
    valid_flags: list[bool] = []
    row_reason_counts: dict[str, int] = {}
    missing_optional: set[str] = set()
    invalid_optional: set[str] = set()
    zero_volume_values: list[Decimal] = []
    zero_amount_values: list[Decimal] = []

    for row in rows:
        if not isinstance(row, dict):
            canonical_rows.append({"_row_type": type(row).__name__, "_row_value": _canonical_value(row)})
            row_keys.append(None)
            valid_flags.append(False)
            row_reason_counts["record_not_object"] = row_reason_counts.get("record_not_object", 0) + 1
            continue
        canonical: dict[str, Any] = {}
        row_reasons: set[str] = set()
        raw_stamp, _, stamp_conflict = _pick(row, "date")
        key, instant, time_error = _time_key(raw_stamp, frequency)
        canonical["time"] = key if key is not None else _canonical_value(raw_stamp)
        row_keys.append(key)
        if time_error:
            row_reasons.add(time_error)
        if stamp_conflict:
            row_reasons.add("timestamp_alias_conflict")
        required_ok = time_error is None and not stamp_conflict

        numeric_values: dict[str, Decimal | None] = {}
        for field in (*_OHLC_FIELDS, *_OPTIONAL_FIELDS):
            raw_value, _, alias_conflict = _pick(row, field)
            if alias_conflict:
                row_reasons.add(f"{field}_alias_conflict" if field in _OHLC_FIELDS else f"optional_{field}_alias_conflict")
                if field in _OHLC_FIELDS:
                    required_ok = False
            canonical[field] = _canonical_value(raw_value)
            try:
                parsed_num = Decimal(str(raw_value).strip()) if not isinstance(raw_value, bool) else None
            except (InvalidOperation, ValueError, TypeError, AttributeError):
                parsed_num = None
            if parsed_num is None or not parsed_num.is_finite():
                numeric_values[field] = None
            else:
                numeric_values[field] = parsed_num
            if field in _OPTIONAL_FIELDS:
                if raw_value is None or raw_value == "":
                    missing_optional.add(field)
                    row_reasons.add(f"optional_{field}_missing")
                elif numeric_values[field] is None or numeric_values[field] < 0:
                    invalid_optional.add(field)
                    row_reasons.add(f"optional_{field}_invalid")
                elif field == "volume":
                    zero_volume_values.append(numeric_values[field])
                else:
                    zero_amount_values.append(numeric_values[field])

        for field in _OHLC_FIELDS:
            value = numeric_values[field]
            if value is None or not value.is_finite() or value <= 0:
                row_reasons.add(f"invalid_{field}")
                required_ok = False
        opening, high, low, close = (numeric_values[field] for field in _OHLC_FIELDS)
        if all(value is not None and value.is_finite() for value in (opening, high, low, close)):
            if high < max(opening, close) or low > min(opening, close) or high < low:
                row_reasons.add("ohlc_relationship_invalid")
                required_ok = False

        if frequency == "1d" and key is not None and request_dt is not None:
            if dt.date.fromisoformat(key) > request_dt.astimezone(_SHANGHAI).date():
                row_reasons.add("future_bar")
                required_ok = False
        elif frequency != "1d" and key is not None:
            if instant is not None and request_dt is not None and instant > request_dt:
                row_reasons.add("future_bar")
                required_ok = False
            elif instant is None:
                reasons.add("bar_timezone_convention_unknown")
                if request_dt is not None:
                    try:
                        local_key = dt.datetime.strptime(key, "%Y-%m-%d %H:%M:%S").replace(tzinfo=_SHANGHAI)
                        if local_key > request_dt.astimezone(_SHANGHAI):
                            row_reasons.add("future_bar")
                            required_ok = False
                    except ValueError:
                        pass

        canonical_rows.append(canonical)
        valid_flags.append(required_ok)
        for reason in row_reasons:
            row_reason_counts[reason] = row_reason_counts.get(reason, 0) + 1

    valid_record_count = sum(valid_flags)
    keys_seen: set[str] = set()
    duplicate_count = 0
    conflicting_duplicate_count = 0
    previous_key: str | None = None
    out_of_order_count = 0
    duplicate_payloads: dict[str, dict[str, Any]] = {}
    for key, canonical in zip(row_keys, canonical_rows):
        if key is None:
            continue
        if previous_key is not None and key < previous_key:
            out_of_order_count += 1
        previous_key = key
        if key in keys_seen:
            duplicate_count += 1
            if duplicate_payloads.get(key) != canonical:
                conflicting_duplicate_count += 1
        else:
            keys_seen.add(key)
            duplicate_payloads[key] = canonical
    if duplicate_count:
        reasons.add("duplicate_timestamps")
    if conflicting_duplicate_count:
        reasons.add("conflicting_duplicate_timestamps")
    if out_of_order_count:
        reasons.add("records_out_of_order")
    for reason in row_reason_counts:
        reasons.add(reason)

    if record_count is None:
        data_status = "unavailable" if payload.get("available") is False else "invalid"
    elif payload.get("available") is False:
        data_status = "unavailable"
        if payload.get("message"):
            reasons.add("service_unavailable_or_blocked")
    elif record_count == 0 or valid_record_count == 0:
        data_status = "invalid"
    elif valid_record_count < record_count or duplicate_count or out_of_order_count:
        data_status = "available_with_gaps"
    else:
        data_status = "available"

    valid_keys = [key for key, valid in zip(row_keys, valid_flags) if key is not None and valid]
    last_bar_at = valid_keys[-1] if valid_keys else None
    if last_bar_at is None:
        reasons.add("last_bar_unavailable")

    raw_as_of = payload.get("data_as_of")
    data_as_of: str | None = None
    if raw_as_of not in (None, ""):
        if frequency == "1d":
            as_of_key, _, as_of_error = _time_key(raw_as_of, "1d")
            data_as_of = as_of_key if not as_of_error else None
        else:
            data_as_of, _, as_of_error = _time_key(raw_as_of, frequency)
            if as_of_error:
                data_as_of = None
        if data_as_of is None:
            reasons.add("data_as_of_invalid")
    else:
        reasons.add("data_as_of_not_provided")

    range_coverage = payload.get("range_coverage")
    range_coverage = range_coverage if isinstance(range_coverage, dict) else {}
    raw_gap_status = payload.get("gap_status")
    if raw_gap_status in (None, ""):
        raw_gap_status = range_coverage.get("gap_status")
    existing_gap_status = (
        str(raw_gap_status).strip()
        if raw_gap_status not in (None, "") else None
    )
    if existing_gap_status:
        reasons.add(f"existing_gap_status:{existing_gap_status}")
    coverage_status_raw = range_coverage.get("coverage_status")
    timeline_is_trusted = range_coverage.get("timeline_trusted") is True
    if (
        timeline_is_trusted and range_coverage.get("complete") is True
        and coverage_status_raw == "complete"
    ):
        completeness = "complete"
    elif (
        timeline_is_trusted and range_coverage.get("complete") is False
        and coverage_status_raw == "incomplete"
    ):
        completeness = "incomplete"
    else:
        completeness = "unknown"
        reasons.add("completeness_unknown")

    if "volume" in missing_optional:
        reasons.add("optional_volume_missing")
    if "amount" in missing_optional:
        reasons.add("optional_amount_missing")
    if "volume" in invalid_optional:
        reasons.add("optional_volume_invalid")
    if "amount" in invalid_optional:
        reasons.add("optional_amount_invalid")
    if zero_volume_values and all(value == 0 for value in zero_volume_values):
        reasons.add("zero_volume_all")
    if zero_amount_values and all(value == 0 for value in zero_amount_values):
        reasons.add("zero_amount_all")

    data_stale = payload.get("data_stale")
    if data_stale is True:
        reasons.add("service_data_stale")
    quote_applied = payload.get("quote_applied") is True or payload.get("quote_overlay_applied") is True
    if isinstance(payload.get("quote"), dict):
        quote_applied = quote_applied or payload["quote"].get("applied") is True
    if quote_applied:
        reasons.add("records_include_quote_overlay")
    provisional = payload.get("provisional")
    if provisional is None and quote_applied:
        provisional = True
    if provisional is True:
        reasons.add("records_provisional")
    elif provisional is None:
        reasons.add("bar_completion_unknown")

    hard_quality_issue = bool(
        record_count is None or not records_present or record_count == 0
        or valid_record_count != record_count or duplicate_count or out_of_order_count
        or "future_bar" in row_reason_counts
        or observation_refs_invalid
    )
    base_allowed = (
        payload.get("available") is True
        and data_status == "available"
        and valid_record_count > 0
        and not hard_quality_issue
    )
    display_allowed = bool(base_allowed) if purpose == "display_history" else False
    if purpose == "display_history":
        analysis_allowed = False
        analysis_scope = "display_history_only"
    elif purpose == "current_review":
        analysis_scope = "current_review"
        analysis_allowed = bool(
            base_allowed
            and request_iso is not None
            and completeness == "complete"
            and data_stale is False
            and range_coverage.get("complete") is True
            and payload.get("range_fill_persisted") is True
            and payload.get("range_latest_refreshed") is True
            and range_coverage.get("persisted") is True
            and range_coverage.get("latest_refreshed") is True
        )
    else:
        analysis_scope = purpose or "unknown"
        analysis_allowed = False
        reasons.add("purpose_not_admitted_by_p1")
    if purpose == "display_history" and data_stale is True:
        # Display permission remains distinct from current-review freshness.
        reasons.add("display_history_is_stale")
    if purpose == "current_review" and not analysis_allowed:
        reasons.add("current_review_existing_gates_not_satisfied")

    if not payload.get("available"):
        reasons.add("payload_not_available")
    if payload.get("permission_state") == "unknown_or_denied":
        reasons.add("source_policy_blocked_reason_unspecified")

    contract_records: list[dict[str, Any]] = []
    for row, key in zip(canonical_rows, row_keys):
        item = dict(row)
        if key is not None:
            item["time"] = key
        contract_records.append(item)
    digest = _input_hash(code, frequency, source, adjustment, contract_records)

    field_provenance = payload.get("supplemental_fields")
    field_provenance_hash = None
    if isinstance(field_provenance, dict):
        try:
            provenance_bytes = json.dumps(
                field_provenance, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
            field_provenance_hash = hashlib.sha256(provenance_bytes).hexdigest()
        except (TypeError, ValueError, OverflowError):
            field_provenance = None
            reasons.add("supplemental_field_provenance_invalid")

    if source != "eod_snapshot":
        adjustment_evidence = None
        adjustment_contract = payload.get("adjustment_contract")
        if isinstance(adjustment_contract, dict):
            candidate_evidence = adjustment_contract.get("basis_reference")
            adjustment_evidence = (
                candidate_evidence if isinstance(candidate_evidence, str)
                and candidate_evidence.strip() else None
            )

    return {
        "schema_version": SCHEMA_VERSION,
        "code": code or None,
        "frequency": frequency,
        "purpose": purpose,
        "request_at": request_iso,
        "received_at": received_at,
        "last_bar_at": last_bar_at,
        "data_as_of": data_as_of,
        "source": source,
        "source_label": str(source_raw or "unknown"),
        "cache_status": cache_status,
        "price_adjustment": adjustment,
        "price_adjustment_evidence": adjustment_evidence,
        "price_adjustment_evidence_ref": adjustment_evidence_ref,
        "source_observation_refs": observation_refs,
        "source_lineage_sha256": source_lineage_sha256,
        "input_hash": digest,
        "supplemental_fields": field_provenance,
        "supplemental_fields_sha256": field_provenance_hash,
        "record_count": record_count,
        "valid_record_count": valid_record_count,
        "invalid_record_count": (record_count - valid_record_count) if record_count is not None else None,
        "row_reason_counts": dict(sorted(row_reason_counts.items())),
        "duplicate_count": duplicate_count,
        "conflicting_duplicate_count": conflicting_duplicate_count,
        "out_of_order_count": out_of_order_count,
        "data_status": data_status,
        "analysis_allowed": analysis_allowed,
        "analysis_scope": analysis_scope,
        "display_allowed": display_allowed,
        "completeness": completeness,
        "existing_gap_status": existing_gap_status,
        "missing_fields": sorted(
            {field for row, valid in zip(rows, valid_flags) if isinstance(row, dict) and not valid
             for field in _OHLC_FIELDS if _pick(row, field)[0] in (None, "")}
        ) if records_present else ["records"],
        "missing_optional_fields": sorted(missing_optional),
        "invalid_optional_fields": sorted(invalid_optional),
        "reason_codes": sorted(reasons),
        "quote_overlay_applied": quote_applied,
        "provisional": provisional if isinstance(provisional, bool) else None,
    }
