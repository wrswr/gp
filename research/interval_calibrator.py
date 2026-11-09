"""Offline, fixed-centerline marginal close-interval calibration.

Production callers explicitly provide nominal coverage, target and unit,
horizon, calibration window/as-of, and algorithm/centerline versions. No
production defaults are supplied. ``alpha`` is optional and synthetic-fixture
only; when supplied it must complement nominal coverage and never changes the
production order-statistic formula. This module never fits or changes a point
forecast.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence


INTERVAL_SPEC_SCHEMA = "daily-close-interval-spec-v1"
SIMPLE_METHOD_VERSION = "matured-absolute-residual-order-statistic-v1"
_SHANGHAI_TZ = timezone(timedelta(hours=8))
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class IntervalContractError(ValueError):
    """Raised only by explicit validation helpers; calibration returns states."""


def _canonical_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _safe_hash(value: Any) -> str | None:
    try:
        return _canonical_hash(value)
    except (TypeError, ValueError):
        return None


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _iso_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _aware_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _as_shanghai_date(value: Any) -> date | None:
    parsed = _aware_datetime(value)
    return parsed.astimezone(_SHANGHAI_TZ).date() if parsed is not None else None


def _base_result(
    request: Mapping[str, Any] | None,
    interval_spec: Mapping[str, Any] | None,
    residual_records: Sequence[Mapping[str, Any]] | None,
    status: str,
    reason_code: str,
) -> dict[str, Any]:
    req = request if isinstance(request, Mapping) else {}
    spec = interval_spec if isinstance(interval_spec, Mapping) else {}
    requested = len(residual_records) if isinstance(residual_records, Sequence) and not isinstance(residual_records, (str, bytes)) else 0
    return {
        "prediction_id": req.get("prediction_id"),
        "code": req.get("code"),
        "exchange": req.get("exchange"),
        "horizon_sessions": req.get("horizon_sessions"),
        "interval_target": spec.get("interval_target"),
        "target_unit": spec.get("target_unit"),
        "centerline_version": req.get("centerline_version"),
        "center": _finite_number(req.get("center")),
        "lower": None,
        "upper": None,
        "nominal_coverage": _finite_number(spec.get("nominal_coverage")),
        "alpha": _finite_number(spec.get("alpha")),
        "calibration_n": 0,
        "calibration_as_of": spec.get("calibration_as_of"),
        "calibration_window": {
            "start_date": spec.get("calibration_window_start"),
            "end_date_exclusive": spec.get("calibration_window_end"),
        },
        "interval_method_version": spec.get("interval_method_version"),
        "interval_spec_sha256": _safe_hash(dict(spec)) if spec else None,
        "mature_residuals_sha256": None,
        "residual_denominators": {
            "requested": requested,
            "calibrated": 0,
            "immature": 0,
            "missing": 0,
            "rejected": 0,
            "duplicate": 0,
            "purged_cross_boundary": 0,
            "after_calibration_as_of": 0,
            "not_evaluated": 0,
        },
        "residual_reason_counts": {},
        "requested_forecast_slots": 1,
        "forecast_status_counts": {status: 1},
        "current_interval_baseline_status": "missing_current_interval_baseline",
        "status": status,
        "reason_code": reason_code,
        "effect_status": "not_confirmed",
    }


def _set_forecast_status(result: dict[str, Any], status: str, reason_code: str | None) -> None:
    result["status"] = status
    result["reason_code"] = reason_code
    result["forecast_status_counts"] = {status: 1}


def _validate_spec(request: Mapping[str, Any], spec: Mapping[str, Any]) -> tuple[float, float | None, date, date, date]:
    if spec.get("schema_version") != INTERVAL_SPEC_SCHEMA:
        raise IntervalContractError("interval_spec_schema_unsupported")
    if spec.get("interval_target") != "close":
        raise IntervalContractError("interval_target_must_be_close")
    unit = spec.get("target_unit")
    if not isinstance(unit, str) or not unit.strip():
        raise IntervalContractError("interval_target_unit_missing")
    horizon = spec.get("horizon_sessions")
    req_horizon = request.get("horizon_sessions")
    if not _valid_horizon(horizon):
        raise IntervalContractError("interval_horizon_invalid")
    if not _valid_horizon(req_horizon):
        raise IntervalContractError("request_horizon_invalid")
    if horizon != req_horizon:
        raise IntervalContractError("interval_horizon_request_mismatch")
    coverage = _finite_number(spec.get("nominal_coverage"))
    if coverage is None or not 0.0 < coverage < 1.0:
        raise IntervalContractError("interval_coverage_invalid")
    alpha: float | None = None
    if "alpha" in spec:
        if spec.get("is_synthetic_fixture") is not True:
            raise IntervalContractError("synthetic_interval_alpha_requires_fixture_context")
        alpha = _finite_number(spec.get("alpha"))
        if alpha is None or not 0.0 < alpha < 1.0:
            raise IntervalContractError("synthetic_interval_alpha_invalid")
        if not math.isclose(coverage + alpha, 1.0, rel_tol=0.0, abs_tol=1e-12):
            raise IntervalContractError("synthetic_interval_alpha_coverage_inconsistent")
    if spec.get("interval_method_version") != SIMPLE_METHOD_VERSION:
        raise IntervalContractError("interval_method_version_unsupported")
    centerline_version = spec.get("centerline_version")
    if not isinstance(centerline_version, str) or not centerline_version.strip():
        raise IntervalContractError("interval_centerline_version_missing")
    if request.get("centerline_version") != centerline_version:
        raise IntervalContractError("interval_centerline_version_mismatch")

    calibration_as_of = _as_shanghai_date(spec.get("calibration_as_of"))
    window_start = _iso_date(spec.get("calibration_window_start"))
    window_end = _iso_date(spec.get("calibration_window_end"))
    if calibration_as_of is None or window_start is None or window_end is None:
        raise IntervalContractError("interval_calibration_window_or_as_of_invalid")
    if window_end <= window_start or window_end > calibration_as_of:
        raise IntervalContractError("interval_calibration_window_invalid")

    request_as_of = _aware_datetime(request.get("as_of"))
    calibration_as_of_ts = _aware_datetime(spec.get("calibration_as_of"))
    if request_as_of is None or calibration_as_of_ts is None:
        raise IntervalContractError("request_or_calibration_as_of_timezone_required")
    if request_as_of.astimezone(timezone.utc) != calibration_as_of_ts.astimezone(timezone.utc):
        raise IntervalContractError("request_and_calibration_as_of_mismatch")
    if not _valid_snapshot_id(request.get("prediction_snapshot_id")):
        raise IntervalContractError("request_prediction_snapshot_id_missing_or_invalid")
    if request.get("prediction_id") != request.get("prediction_snapshot_id"):
        raise IntervalContractError("request_prediction_snapshot_id_mismatch")
    return coverage, alpha, window_start, window_end, calibration_as_of


def _valid_snapshot_id(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value.strip()) <= 256


def _valid_horizon(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value in (1, 2, 3)


def _residual_identity(row: Any) -> tuple[Any, ...] | None:
    if not isinstance(row, Mapping):
        return None
    snapshot_id = row.get("prediction_snapshot_id")
    code = row.get("code")
    exchange = row.get("exchange")
    horizon = row.get("horizon_sessions")
    target = row.get("interval_target")
    unit = row.get("target_unit")
    target_day = _iso_date(row.get("target_date"))
    if (
        not _valid_snapshot_id(snapshot_id)
        or row.get("prediction_id") != snapshot_id
        or not isinstance(code, str) or not code.strip()
        or not isinstance(exchange, str) or not exchange.strip()
        or not _valid_horizon(horizon)
        or target != "close"
        or not isinstance(unit, str) or not unit.strip()
        or target_day is None
    ):
        return None
    return (snapshot_id.strip(), code.strip(), exchange.strip(), horizon, target, unit.strip(), target_day.isoformat())


def _normalized_evidence(row: Mapping[str, Any]) -> str | None:
    """Canonical evidence used to distinguish true copies from conflicts."""
    normalized: dict[str, Any] = {}
    for key, value in row.items():
        if not isinstance(key, str):
            return None
        if key in {"prediction_as_of", "target_close_or_resolution_time", "label_received_at"}:
            parsed = _aware_datetime(value)
            normalized[key] = parsed.astimezone(timezone.utc).isoformat() if parsed is not None else value
        elif key == "target_date":
            parsed_date = _iso_date(value)
            normalized[key] = parsed_date.isoformat() if parsed_date is not None else value
        elif key in {"center_value", "actual_value"}:
            numeric = _finite_number(value)
            normalized[key] = numeric if numeric is not None else value
        elif key == "actual_source_sha256" and isinstance(value, str):
            normalized[key] = value.lower()
        else:
            normalized[key] = value
    try:
        return json.dumps(normalized, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        return None


def _residual_state(
    row: Any,
    request: Mapping[str, Any],
    spec: Mapping[str, Any],
    window_start: date,
    window_end: date,
    calibration_as_of: date,
    as_of_instant: datetime,
) -> tuple[str, float | None, dict[str, Any] | None]:
    if not isinstance(row, Mapping):
        return "rejected", None, None
    code = request.get("code")
    exchange = request.get("exchange")
    horizon = request.get("horizon_sessions")
    if not _valid_horizon(horizon):
        return "rejected", None, None
    if row.get("code") != code or row.get("exchange") != exchange or row.get("horizon_sessions") != horizon:
        return "rejected", None, None
    if not _valid_horizon(row.get("horizon_sessions")):
        return "rejected", None, None
    if row.get("centerline_version") != request.get("centerline_version"):
        return "rejected", None, None
    if not _valid_snapshot_id(row.get("prediction_snapshot_id")):
        return "rejected", None, None
    if row.get("prediction_id") != row.get("prediction_snapshot_id"):
        return "rejected", None, None
    if row.get("target_unit") != spec.get("target_unit") or row.get("interval_target") != "close":
        return "rejected", None, None
    if row.get("purged_cross_boundary") is True:
        return "purged_cross_boundary", None, None
    target_date = _iso_date(row.get("target_date"))
    if target_date is None:
        return "rejected", None, None
    if target_date > calibration_as_of:
        return "after_calibration_as_of", None, None
    if target_date < window_start or target_date >= window_end:
        return "rejected", None, None
    label_state = row.get("label_state")
    if not isinstance(label_state, str):
        return "rejected", None, None
    if label_state != "mature" or row.get("target_resolution") != "confirmed":
        if label_state in {"missing", "unavailable"}:
            return "missing", None, None
        return "immature", None, None

    prediction_as_of = _aware_datetime(row.get("prediction_as_of"))
    target_end = _aware_datetime(row.get("target_close_or_resolution_time"))
    label_received_at = _aware_datetime(row.get("label_received_at"))
    if prediction_as_of is None or target_end is None or label_received_at is None:
        return "rejected", None, None
    prediction_as_of = prediction_as_of.astimezone(timezone.utc)
    target_end = target_end.astimezone(timezone.utc)
    label_received_at = label_received_at.astimezone(timezone.utc)
    cutoff = as_of_instant.astimezone(timezone.utc)
    if target_end.astimezone(_SHANGHAI_TZ).date() != target_date:
        return "rejected", None, None
    if target_end > cutoff:
        return "immature", None, None
    if label_received_at > cutoff:
        return "after_calibration_as_of", None, None
    if not (prediction_as_of < target_end <= label_received_at):
        return "rejected", None, None
    if row.get("integrity_status") != "verified":
        return "rejected", None, None
    label_hash = row.get("actual_source_sha256")
    if not isinstance(label_hash, str) or _SHA256_RE.fullmatch(label_hash) is None:
        return "rejected", None, None

    actual = _finite_number(row.get("actual_value"))
    center = _finite_number(row.get("center_value"))
    if actual is None or center is None:
        return "missing", None, None
    residual = abs(actual - center)
    if not math.isfinite(residual):
        return "rejected", None, None
    used = {
        "prediction_id": row.get("prediction_id"),
        "prediction_snapshot_id": row.get("prediction_snapshot_id"),
        "code": code,
        "exchange": exchange,
        "horizon_sessions": horizon,
        "interval_target": "close",
        "target_unit": spec.get("target_unit"),
        "target_date": target_date.isoformat(),
        "centerline_version": row.get("centerline_version"),
        "label_state": row.get("label_state"),
        "target_resolution": row.get("target_resolution"),
        "prediction_as_of": prediction_as_of.isoformat(),
        "target_close_or_resolution_time": target_end.isoformat(),
        "label_received_at": label_received_at.isoformat(),
        "integrity_status": row.get("integrity_status"),
        "actual_source_sha256": label_hash.lower(),
        "center_value": center,
        "actual_value": actual,
        "absolute_residual": residual,
    }
    return "calibrated", residual, used


def calibrate_interval(
    *,
    request: Mapping[str, Any] | None,
    interval_spec: Mapping[str, Any] | None,
    residual_records: Sequence[Mapping[str, Any]] | None,
    current_interval: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Calibrate one forecast's marginal close interval from mature residuals.

    Request fields: prediction_id and prediction_snapshot_id (the same stable
    ID), code, exchange, horizon_sessions, as_of, center, centerline_version.
    Each residual carries its own matching prediction_id/prediction_snapshot_id,
    the same security/horizon/target/unit, target_date, centerline version,
    label state/resolution, values, prediction_as_of, target close/resolution
    time, label_received_at, integrity status and source SHA-256. If alpha is
    supplied, interval_spec must also explicitly set is_synthetic_fixture=True.
    Missing,
    immature, duplicate and rejected rows stay in the input denominator.
    """
    if not isinstance(request, Mapping):
        request = {}
    if not isinstance(interval_spec, Mapping):
        result = _base_result(request, interval_spec, residual_records, "uncalibrated", "uncalibrated_missing_interval_spec")
        result["residual_denominators"]["not_evaluated"] = result["residual_denominators"]["requested"]
        result["current_interval_baseline_status"] = classify_current_interval_baseline(
            current_interval=current_interval, request=request, interval_spec=None
        )
        return result
    if not isinstance(residual_records, Sequence) or isinstance(residual_records, (str, bytes)):
        residual_records = ()
    result = _base_result(request, interval_spec, residual_records, "rejected", "interval_request_invalid")
    center = _finite_number(request.get("center"))
    if (
        center is None
        or not _valid_snapshot_id(request.get("prediction_id"))
        or not isinstance(request.get("code"), str)
        or not request.get("code")
        or not isinstance(request.get("exchange"), str)
        or not request.get("exchange")
        or not _valid_horizon(request.get("horizon_sessions"))
        or request.get("prediction_id") != request.get("prediction_snapshot_id")
    ):
        result["residual_denominators"]["rejected"] = result["residual_denominators"]["requested"]
        result["current_interval_baseline_status"] = classify_current_interval_baseline(
            current_interval=current_interval, request=request, interval_spec=interval_spec
        )
        return result
    try:
        coverage, _alpha, window_start, window_end, calibration_as_of = _validate_spec(request, interval_spec)
    except IntervalContractError as exc:
        _set_forecast_status(
            result,
            "uncalibrated" if str(exc).startswith("interval_") else "rejected",
            str(exc),
        )
        result["residual_denominators"]["rejected"] = result["residual_denominators"]["requested"]
        result["current_interval_baseline_status"] = classify_current_interval_baseline(
            current_interval=current_interval, request=request, interval_spec=interval_spec
        )
        return result

    as_of_instant = _aware_datetime(interval_spec["calibration_as_of"])
    if as_of_instant is None:
        _set_forecast_status(result, "uncalibrated", "interval_calibration_as_of_invalid")
        result["residual_denominators"]["rejected"] = result["residual_denominators"]["requested"]
        result["current_interval_baseline_status"] = classify_current_interval_baseline(
            current_interval=current_interval, request=request, interval_spec=interval_spec
        )
        return result
    counters = result["residual_denominators"]
    accepted_residuals: list[float] = []
    accepted_records: list[dict[str, Any]] = []
    grouped: dict[tuple[Any, ...], list[tuple[Any, str | None]]] = {}
    for row in residual_records:
        label_state = row.get("label_state") if isinstance(row, Mapping) else None
        if not isinstance(label_state, str):
            counters["rejected"] += 1
            _increment_reason(result, "residual_label_state_invalid")
            continue
        identity = _residual_identity(row)
        if identity is None:
            counters["rejected"] += 1
            _increment_reason(result, "residual_identity_missing_or_invalid")
            continue
        fingerprint = _normalized_evidence(row) if isinstance(row, Mapping) else None
        grouped.setdefault(identity, []).append((row, fingerprint))

    candidates: list[Any] = []
    for identity, group in grouped.items():
        fingerprints = {fingerprint for _, fingerprint in group}
        if None in fingerprints or len(fingerprints) != 1:
            counters["rejected"] += len(group)
            _increment_reason(result, "residual_identity_evidence_conflict", len(group))
            continue
        candidates.append(group[0][0])
        counters["duplicate"] += len(group) - 1

    for row in candidates:
        state, residual, accepted = _residual_state(
            row, request, interval_spec, window_start, window_end, calibration_as_of, as_of_instant
        )
        counters[state] += 1
        if state == "calibrated" and residual is not None and accepted is not None:
            accepted_residuals.append(residual)
            accepted_records.append(accepted)
    counters["requested"] = len(residual_records)
    result["residual_denominators"] = counters
    result["calibration_n"] = len(accepted_residuals)
    accepted_records.sort(key=lambda item: json.dumps(
        item, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ))
    result["mature_residuals_sha256"] = _canonical_hash(accepted_records)
    result["current_interval_baseline_status"] = classify_current_interval_baseline(
        current_interval=current_interval, request=request, interval_spec=interval_spec
    )

    n = len(accepted_residuals)
    if n == 0:
        _set_forecast_status(result, "uncalibrated", "uncalibrated_insufficient_mature_residuals")
        return result
    k = math.ceil((n + 1) * coverage)
    if k < 1 or k > n:
        _set_forecast_status(result, "uncalibrated", "uncalibrated_insufficient_mature_residuals")
        result["order_statistic_k"] = k
        return result
    half_width = sorted(accepted_residuals)[k - 1]
    lower = center - half_width
    upper = center + half_width
    if not all(math.isfinite(value) for value in (lower, upper)):
        _set_forecast_status(result, "uncalibrated", "interval_bound_nonfinite")
        return result
    result["lower"] = lower
    result["upper"] = upper
    result["order_statistic_k"] = k
    result["half_width"] = half_width
    _set_forecast_status(result, "calibrated", None)
    return result


def _increment_reason(result: dict[str, Any], reason: str, count: int = 1) -> None:
    reasons = result["residual_reason_counts"]
    reasons[reason] = reasons.get(reason, 0) + count


def classify_current_interval_baseline(
    *,
    current_interval: Mapping[str, Any] | None,
    request: Mapping[str, Any] | None,
    interval_spec: Mapping[str, Any] | None,
) -> str:
    """Validate that a P3 interval baseline belongs to this exact forecast."""
    if current_interval is None:
        return "missing_current_interval_baseline"
    if not isinstance(current_interval, Mapping):
        return "rejected_mismatched_current_interval_baseline"
    req = request if isinstance(request, Mapping) else {}
    spec = interval_spec if isinstance(interval_spec, Mapping) else {}
    expected = {
        "prediction_id": req.get("prediction_id"),
        "prediction_snapshot_id": req.get("prediction_snapshot_id"),
        "code": req.get("code"),
        "exchange": req.get("exchange"),
        "horizon_sessions": req.get("horizon_sessions"),
        "centerline_version": req.get("centerline_version"),
        "interval_target": spec.get("interval_target"),
        "target_unit": spec.get("target_unit"),
    }
    if (
        not _valid_horizon(req.get("horizon_sessions"))
        or not _valid_horizon(spec.get("horizon_sessions"))
        or not _valid_horizon(current_interval.get("horizon_sessions"))
        or spec.get("horizon_sessions") != req.get("horizon_sessions")
        or not _valid_snapshot_id(req.get("prediction_snapshot_id"))
        or current_interval.get("prediction_snapshot_id") != req.get("prediction_snapshot_id")
        or any(value is None or current_interval.get(key) != value for key, value in expected.items())
    ):
        return "rejected_mismatched_current_interval_baseline"
    lower = _finite_number(current_interval.get("lower_scenario"))
    upper = _finite_number(current_interval.get("upper_scenario"))
    if lower is None or upper is None or lower > upper:
        return "rejected_mismatched_current_interval_baseline"
    return "available_current_interval_baseline"


__all__ = [
    "INTERVAL_SPEC_SCHEMA",
    "SIMPLE_METHOD_VERSION",
    "IntervalContractError",
    "calibrate_interval",
    "classify_current_interval_baseline",
]
