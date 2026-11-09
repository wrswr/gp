"""Fail-closed adapter from an immutable P3 forecast to a C6 forecast artifact.

This is an output adapter, not an F2 label-row generator. It preserves the
single-security forecast and the validated C6 run/candidate identity, withholds
P3's legacy uncalibrated bands, and keeps data-source/adjustment provenance
explicitly unverified until an authenticated evidence channel exists.
"""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import math
import re
from typing import Any, Mapping

from research.c6_prospective_forecast_contract import (
    SCHEMA_VERSION as C6_SCHEMA_VERSION,
    TARGET_DEFINITION_VERSION as C6_TARGET_VERSION,
    ForecastContractError,
    validate_manifest,
)


ADAPTER_SCHEMA_VERSION = "lumo-c6-p3-forecast-artifact-v1"
ADAPTER_VERSION = "p3-close-session-return-to-c6-v1"
P3_SCHEMA_VERSION = "daily-forecast-v1"
P3_TARGET_VERSION = "close-session-return-v1"
RETURN_DEFINITION = "C[t+h]/C[t]-1"
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class P3C6AdapterError(ValueError):
    """Stable, machine-readable failure from the P3-to-C6 adapter."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}:{detail}" if detail else code)


def _fail(code: str, detail: str = "") -> None:
    raise P3C6AdapterError(code, detail)


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise P3C6AdapterError("json_value_invalid") from exc


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _is_hash(value: Any) -> bool:
    return isinstance(value, str) and bool(_HASH_RE.fullmatch(value))


def _aware_datetime(value: Any, code: str) -> datetime:
    if not isinstance(value, str):
        _fail(code)
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (ValueError, TypeError):
        _fail(code)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _fail(code)
    return parsed


def _date(value: Any, code: str) -> date:
    if not isinstance(value, str):
        _fail(code)
    try:
        parsed = date.fromisoformat(value)
    except (ValueError, TypeError):
        _fail(code)
    if parsed.isoformat() != value:
        _fail(code)
    return parsed


def _source_date_and_timestamp(value: Any, code: str) -> tuple[date, datetime | None]:
    if not isinstance(value, str):
        _fail(code)
    try:
        parsed_date = date.fromisoformat(value)
        if parsed_date.isoformat() == value:
            return parsed_date, None
    except ValueError:
        pass
    parsed_datetime = _aware_datetime(value, code)
    return parsed_datetime.date(), parsed_datetime


def _positive_finite(value: Any, code: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(code)
    try:
        result = float(value)
    except (OverflowError, TypeError, ValueError):
        _fail(code)
    if not math.isfinite(result) or result <= 0:
        _fail(code)
    return result


def _finite_number(value: Any, code: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(code)
    try:
        result = float(value)
    except (OverflowError, TypeError, ValueError):
        _fail(code)
    if not math.isfinite(result):
        _fail(code)
    return result


def _verify_p3_snapshot(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(snapshot, Mapping):
        _fail("p3_snapshot_invalid")
    if snapshot.get("schema_version") != P3_SCHEMA_VERSION:
        _fail("p3_schema_unsupported")

    supplied_content_hash = snapshot.get("content_hash")
    if not _is_hash(supplied_content_hash):
        _fail("p3_content_hash_missing_or_invalid")
    body = dict(snapshot)
    body.pop("content_hash", None)
    if _sha256_json(body) != supplied_content_hash:
        _fail("p3_content_hash_mismatch")

    target = snapshot.get("target_contract")
    if not isinstance(target, Mapping):
        _fail("p3_target_contract_missing")
    if (snapshot.get("target_definition_version") != P3_TARGET_VERSION
            or target.get("version") != P3_TARGET_VERSION
            or target.get("return_definition") != RETURN_DEFINITION):
        _fail("target_version_or_formula_mismatch")
    horizons = target.get("horizons_sessions")
    if (not isinstance(horizons, list)
            or any(type(item) is not int for item in horizons)
            or horizons != [1, 2, 3]):
        _fail("p3_horizon_contract_invalid")
    if target.get("target_resolution") != "confirmed":
        _fail("p3_target_calendar_unconfirmed")

    code = snapshot.get("code")
    exchange = snapshot.get("exchange")
    if not isinstance(code, str) or not code.strip():
        _fail("p3_code_missing")
    if not isinstance(exchange, str) or not exchange.strip():
        _fail("p3_exchange_missing")
    if snapshot.get("origin_mode") != "prospective":
        _fail("p3_origin_not_prospective")
    if snapshot.get("data_status") != "available":
        _fail("p3_data_unavailable")

    request_id = snapshot.get("request_id")
    forecast_id = snapshot.get("forecast_id")
    identity_hash = snapshot.get("identity_hash")
    if not isinstance(request_id, str) or not request_id.strip():
        _fail("p3_request_id_missing")
    if (not isinstance(forecast_id, str) or not forecast_id.startswith("dfv1-")
            or not _is_hash(identity_hash) or forecast_id != "dfv1-" + identity_hash):
        _fail("p3_forecast_identity_invalid")
    identity = {
        "namespace": P3_SCHEMA_VERSION,
        "request_id": request_id,
        "code": code,
        "exchange": exchange,
        "origin_mode": "prospective",
        "anchor_date": (snapshot.get("anchor") or {}).get("date")
        if isinstance(snapshot.get("anchor"), Mapping) else None,
        "input_ref": snapshot.get("input_ref"),
        "model_ref": snapshot.get("model_ref"),
        "target_contract": target,
    }
    if _sha256_json(identity) != identity_hash:
        _fail("p3_identity_hash_mismatch")

    generated_at = _aware_datetime(snapshot.get("generated_at"), "p3_generated_at_invalid")
    input_evidence_ref = snapshot.get("input_evidence_ref")
    if not isinstance(input_evidence_ref, Mapping):
        _fail("p3_input_evidence_ref_missing")
    for field in (
        "source_sha256", "feature_sha256", "adjustment_definition_sha256",
        "input_calendar_sha256", "target_calendar_sha256",
        "persisted_range_input_sha256", "p1_input_contract_sha256",
    ):
        if not _is_hash(input_evidence_ref.get(field)):
            _fail("p3_input_evidence_hash_invalid", field)
    if any(not isinstance(input_evidence_ref.get(field), str)
           or not input_evidence_ref[field].strip()
           for field in ("request_id", "source_contract_version", "storage_schema_version")):
        _fail("p3_input_evidence_identity_missing")
    evidence_cutoff = _aware_datetime(
        input_evidence_ref.get("decision_cutoff"), "p3_evidence_cutoff_invalid"
    )
    source_received_at = _aware_datetime(
        input_evidence_ref.get("source_received_at"), "p3_source_received_at_invalid"
    )
    if evidence_cutoff != generated_at:
        _fail("p3_evidence_cutoff_generation_mismatch")
    if source_received_at > evidence_cutoff:
        _fail("p3_source_received_after_cutoff")
    analysis_as_of = snapshot.get("analysis_as_of")
    analysis_as_of_datetime: datetime | None = None
    analysis_as_of_precision: str
    if isinstance(analysis_as_of, str):
        try:
            as_of_day = date.fromisoformat(analysis_as_of)
            if as_of_day.isoformat() != analysis_as_of:
                raise ValueError("not_date_only")
            analysis_as_of_precision = "date"
        except ValueError:
            analysis_as_of_datetime = _aware_datetime(analysis_as_of, "p3_analysis_as_of_invalid")
            if analysis_as_of_datetime > generated_at:
                _fail("p3_analysis_as_of_after_generated_at")
            as_of_day = analysis_as_of_datetime.date()
            analysis_as_of_precision = "timestamp"
    else:
        _fail("p3_analysis_as_of_missing")
    anchor = snapshot.get("anchor")
    if not isinstance(anchor, Mapping):
        _fail("p3_anchor_missing")
    anchor_date = _date(anchor.get("date"), "p3_anchor_date_invalid")
    anchor_price = _positive_finite(anchor.get("price"), "p3_anchor_price_invalid")
    if as_of_day > anchor_date:
        _fail("p3_analysis_as_of_after_anchor")

    input_ref = snapshot.get("input_ref")
    if not isinstance(input_ref, Mapping):
        _fail("p3_input_ref_missing")
    input_hash = input_ref.get("input_hash")
    source = input_ref.get("source")
    basis = input_ref.get("price_adjustment")
    if not _is_hash(input_hash):
        _fail("p3_input_hash_missing_or_invalid")
    if input_evidence_ref.get("p1_input_contract_sha256") != input_hash:
        _fail("p3_input_contract_hash_binding_mismatch")
    if not isinstance(source, str) or not source.strip():
        _fail("p3_source_missing")
    if input_ref.get("frequency") != "1d":
        _fail("p3_input_frequency_unsupported")
    if basis not in {"raw", "qfq", "hfq"}:
        _fail("p3_price_adjustment_missing_or_unsupported")
    anchor_day = _date(anchor.get("date"), "p3_anchor_date_invalid")
    last_bar_day, last_bar_datetime = _source_date_and_timestamp(
        input_ref.get("last_bar_at"), "p3_last_bar_at_invalid"
    )
    if last_bar_day != anchor_day:
        _fail("p3_last_bar_anchor_mismatch")
    if last_bar_datetime is not None and last_bar_datetime > generated_at:
        _fail("p3_last_bar_after_generated_at")
    data_as_of = input_ref.get("data_as_of")
    data_as_of_day: date | None = None
    data_as_of_datetime: datetime | None = None
    if data_as_of not in (None, ""):
        data_as_of_day, data_as_of_datetime = _source_date_and_timestamp(
            data_as_of, "p3_data_as_of_invalid"
        )
        if data_as_of_day > anchor_day:
            _fail("p3_data_as_of_after_anchor")
        if data_as_of_datetime is not None and data_as_of_datetime > generated_at:
            _fail("p3_data_as_of_after_generated_at")

    model_ref = snapshot.get("model_ref")
    if not isinstance(model_ref, Mapping) or not isinstance(model_ref.get("model_id"), str):
        _fail("p3_model_ref_missing")
    implementation_hash = model_ref.get("implementation_hash")
    if implementation_hash is not None and not _is_hash(implementation_hash):
        _fail("p3_model_implementation_hash_invalid")

    target_dates = target.get("target_dates")
    p3_calendar = target.get("calendar_ref")
    if (not isinstance(target_dates, list) or len(target_dates) != 3
            or not isinstance(p3_calendar, Mapping) or p3_calendar.get("complete") is not True):
        _fail("p3_calendar_evidence_incomplete")
    if p3_calendar.get("exchange") != exchange:
        _fail("p3_calendar_exchange_mismatch")
    if (not isinstance(p3_calendar.get("source"), str) or not p3_calendar.get("source").strip()
            or not isinstance(p3_calendar.get("version"), str) or not p3_calendar.get("version").strip()):
        _fail("p3_calendar_provenance_missing")
    calendar_as_of = _aware_datetime(p3_calendar.get("as_of"), "p3_calendar_as_of_invalid")
    if calendar_as_of > generated_at:
        _fail("p3_calendar_as_of_after_generated_at")
    covered_from = _date(p3_calendar.get("covered_from"), "p3_calendar_coverage_invalid")
    covered_through = _date(p3_calendar.get("covered_through"), "p3_calendar_coverage_invalid")
    if covered_from > covered_through:
        _fail("p3_calendar_coverage_invalid")
    open_dates = p3_calendar.get("open_dates")
    if not isinstance(open_dates, list) or any(not isinstance(item, str) for item in open_dates):
        _fail("p3_calendar_open_dates_invalid")
    parsed_open_dates = [_date(item, "p3_calendar_open_date_invalid") for item in open_dates]
    if parsed_open_dates != sorted(set(parsed_open_dates)):
        _fail("p3_calendar_open_dates_not_unique_sorted")
    if anchor_date not in parsed_open_dates:
        _fail("p3_anchor_not_in_p3_calendar")
    if (anchor_date < covered_from or anchor_date > covered_through
            or any(_date(item, "p3_target_date_invalid") > covered_through for item in target_dates)):
        _fail("p3_calendar_coverage_insufficient")
    anchor_index = parsed_open_dates.index(anchor_date)
    normalized_target_dates = []
    for horizon in [1, 2, 3]:
        expected_index = anchor_index + horizon
        if expected_index >= len(parsed_open_dates):
            _fail("p3_calendar_does_not_cover_horizon")
        expected_day = parsed_open_dates[expected_index]
        supplied_day = _date(target_dates[horizon - 1], "p3_target_date_invalid")
        if supplied_day != expected_day:
            _fail("p3_target_date_calendar_mismatch", str(horizon))
        normalized_target_dates.append(supplied_day.isoformat())

    results = snapshot.get("horizon_results")
    if not isinstance(results, list) or len(results) != 3:
        _fail("p3_horizon_results_invalid")
    indexed_results: dict[int, Mapping[str, Any]] = {}
    for result in results:
        if not isinstance(result, Mapping):
            _fail("p3_horizon_result_invalid")
        horizon = result.get("horizon_sessions")
        if type(horizon) is not int or horizon not in (1, 2, 3) or horizon in indexed_results:
            _fail("p3_horizon_result_identity_invalid")
        if result.get("target_date") != normalized_target_dates[horizon - 1]:
            _fail("p3_horizon_result_date_mismatch", str(horizon))
        if (result.get("target_resolution") != "confirmed"
                or result.get("availability") != "available"
                or result.get("label_state") != "pending"):
            _fail("p3_horizon_result_not_forecast_ready", str(horizon))
        point_return = _finite_number(result.get("point_return"), "p3_point_return_invalid")
        point_price = _positive_finite(result.get("point_price"), "p3_point_price_invalid")
        implied_return = point_price / anchor_price - 1.0
        if not math.isclose(point_return, implied_return, rel_tol=1e-10, abs_tol=1e-12):
            _fail("p3_point_price_return_inconsistent", str(horizon))
        indexed_results[horizon] = result
    if set(indexed_results) != {1, 2, 3}:
        _fail("p3_horizon_results_incomplete")

    return {
        "snapshot_sha256": supplied_content_hash,
        "generated_at": generated_at,
        "analysis_as_of": analysis_as_of,
        "analysis_as_of_datetime": analysis_as_of_datetime,
        "analysis_as_of_precision": analysis_as_of_precision,
        "analysis_as_of_date": as_of_day,
        "anchor_date": anchor_date,
        "anchor_price": anchor_price,
        "code": code,
        "exchange": exchange,
        "input_ref": dict(input_ref),
        "input_evidence_ref": dict(input_evidence_ref),
        "last_bar_at_datetime": last_bar_datetime,
        "data_as_of_datetime": data_as_of_datetime,
        "data_as_of_date": data_as_of_day,
        "model_ref": dict(model_ref),
        "target_contract": dict(target),
        "target_dates": normalized_target_dates,
        "results": indexed_results,
        "p3_calendar": dict(p3_calendar),
    }


def adapt_p3_snapshot_to_c6_forecast_artifact(
    p3_snapshot: Mapping[str, Any],
    c6_manifest: Mapping[str, Any],
    *,
    security_id: str,
    p3_code: str,
    p3_adjustment_definition_sha256: str,
) -> dict[str, Any]:
    """Bind one P3 snapshot to a validated C6 candidate slot.

    The result is a forecast artifact only. It does not populate F2's
    ``target_value`` labels or claim that caller-declared calendar, security,
    source, or adjustment bindings are independently authenticated.
    """
    try:
        frozen = validate_manifest(c6_manifest)
    except ForecastContractError as exc:
        _fail("c6_manifest_invalid", exc.code)
    if frozen.get("schema_version") != C6_SCHEMA_VERSION:
        _fail("c6_schema_unsupported")
    if frozen.get("target_definition_version") != C6_TARGET_VERSION:
        _fail("c6_target_version_unsupported")
    if frozen.get("prediction_origin") != "prospective_at_cutoff":
        _fail("c6_origin_not_prospective")
    if not isinstance(security_id, str) or not security_id.strip():
        _fail("security_id_required")
    if not isinstance(p3_code, str) or not p3_code.strip():
        _fail("p3_code_binding_required")
    if p3_code != p3_snapshot.get("code"):
        _fail("p3_code_binding_mismatch")
    if not _is_hash(p3_adjustment_definition_sha256):
        _fail("p3_adjustment_definition_hash_required")
    if p3_adjustment_definition_sha256 != frozen.get("adjustment_definition_sha256"):
        _fail("adjustment_definition_hash_mismatch")

    p3 = _verify_p3_snapshot(p3_snapshot)
    if p3["code"] != p3_code:
        _fail("p3_code_binding_mismatch")
    if p3["input_ref"].get("price_adjustment") != frozen.get("price_adjustment"):
        _fail("price_adjustment_basis_mismatch")
    evidence_adjustment_hash = p3["input_evidence_ref"].get(
        "adjustment_definition_sha256"
    )
    if evidence_adjustment_hash != p3_adjustment_definition_sha256:
        _fail("p3_adjustment_evidence_hash_mismatch")
    if evidence_adjustment_hash != frozen.get("adjustment_definition_sha256"):
        _fail("adjustment_definition_hash_mismatch")

    session = p3["anchor_date"].isoformat()
    key = (security_id, session)
    candidate_slots = frozen.get("candidate_security_sessions", [])
    memberships = frozen.get("requested_security_sessions", [])
    exclusions = frozen.get("excluded_security_sessions", [])
    candidate_keys = {
        (item.get("security_id"), item.get("prediction_session"))
        for item in candidate_slots if isinstance(item, Mapping)
    }
    member_keys = {
        (item.get("security_id"), item.get("prediction_session"))
        for item in memberships if isinstance(item, Mapping)
    }
    excluded_keys = {
        (item.get("security_id"), item.get("prediction_session"))
        for item in exclusions if isinstance(item, Mapping)
    }
    if key not in candidate_keys:
        _fail("candidate_slot_not_requested")
    if key in excluded_keys or key not in member_keys:
        _fail("candidate_slot_not_member")

    calendar_cutoffs = frozen.get("calendar_cutoff_by_session", {})
    decision_cutoff_text = calendar_cutoffs.get(session)
    if not isinstance(decision_cutoff_text, str):
        _fail("decision_cutoff_missing_for_session")
    decision_cutoff = _aware_datetime(decision_cutoff_text, "decision_cutoff_invalid")
    manifest_cutoff = _aware_datetime(frozen.get("decision_cutoff"), "manifest_cutoff_invalid")
    if decision_cutoff > manifest_cutoff:
        _fail("session_cutoff_after_manifest_cutoff")
    if p3["generated_at"] > decision_cutoff:
        _fail("p3_generated_after_decision_cutoff")
    if (p3["analysis_as_of_datetime"] is not None
            and p3["analysis_as_of_datetime"] > decision_cutoff):
        _fail("p3_input_after_decision_cutoff")
    if p3["last_bar_at_datetime"] is not None and p3["last_bar_at_datetime"] > decision_cutoff:
        _fail("p3_input_after_decision_cutoff")
    if p3["data_as_of_datetime"] is not None and p3["data_as_of_datetime"] > decision_cutoff:
        _fail("p3_input_after_decision_cutoff")
    if p3["analysis_as_of_date"] > decision_cutoff.date():
        _fail("p3_input_after_decision_cutoff")

    calendar_ref = frozen.get("calendar_ref")
    p3_calendar = p3["p3_calendar"]
    p3_calendar_ids = {p3_calendar.get("source"), p3_calendar.get("version")}
    if not isinstance(calendar_ref, str) or calendar_ref not in p3_calendar_ids:
        _fail("calendar_reference_binding_mismatch")
    c6_calendar_dates = frozen.get("calendar_session_dates", [])
    if session not in c6_calendar_dates:
        _fail("prediction_session_not_in_c6_calendar")
    session_index = c6_calendar_dates.index(session)
    requested_horizons = list(frozen.get("horizons_sessions", []))
    forecast_values = []
    for horizon in requested_horizons:
        expected_index = session_index + horizon
        if expected_index >= len(c6_calendar_dates):
            _fail("c6_calendar_does_not_cover_horizon", str(horizon))
        expected_target_date = c6_calendar_dates[expected_index]
        p3_target_date = p3["target_dates"][horizon - 1]
        if p3_target_date != expected_target_date:
            _fail("p3_c6_horizon_date_mismatch", str(horizon))
        result = p3["results"][horizon]
        forecast_values.append({
            "horizon_sessions": horizon,
            "target_session": expected_target_date,
            "point_return": float(result["point_return"]),
            "point_price": float(result["point_price"]),
            "return_unit": "decimal_return",
            "availability": "available",
            "calibration_state": "uncalibrated",
            "interval_lower": None,
            "interval_upper": None,
            "legacy_interval_withheld": result.get("interval") is not None,
        })

    membership = next(item for item in memberships
                      if item.get("security_id") == security_id
                      and item.get("prediction_session") == session)
    membership_available_at = _aware_datetime(
        membership.get("membership_available_at"), "membership_available_at_invalid"
    )
    if membership_available_at > decision_cutoff:
        _fail("membership_available_after_cutoff")
    split = None
    for split_name in ("train", "validation", "confirmation"):
        interval = frozen["splits"][split_name]
        if interval["start_session"] <= session <= interval["end_session"]:
            split = split_name
            break
    if split is None:
        _fail("prediction_session_outside_frozen_split")
    if split == "confirmation":
        confirmation_frozen_at = _aware_datetime(
            frozen.get("confirmation_model_frozen_at"), "confirmation_model_frozen_at_invalid"
        )
        if confirmation_frozen_at > decision_cutoff:
            _fail("confirmation_model_frozen_after_prediction_cutoff")

    artifact = {
        "schema_version": ADAPTER_SCHEMA_VERSION,
        "adapter_version": ADAPTER_VERSION,
        "run_id": frozen["run_id"],
        "task_id": frozen["task_id"],
        "dataset_kind": frozen["dataset_kind"],
        "c6_manifest_sha256": _sha256_json(dict(c6_manifest)),
        "c6_source_bindings": {
            "universe_sha256": frozen["universe_sha256"],
            "calendar_sha256": frozen["calendar_sha256"],
            "bar_source_sha256": frozen["bar_source_sha256"],
            "adjustment_definition_sha256": frozen["adjustment_definition_sha256"],
            "feature_sha256": frozen["feature_sha256"],
            "target_sha256": frozen["target_sha256"],
        },
        "split": split,
        "prediction_origin": frozen["prediction_origin"],
        "target_definition_version": C6_TARGET_VERSION,
        "return_definition": RETURN_DEFINITION,
        "security_id": security_id,
        "p3_code": p3_code,
        "exchange": p3["exchange"],
        "prediction_session": session,
        "decision_cutoff": decision_cutoff.isoformat(),
        "membership_available_at": membership_available_at.isoformat(),
        "price_adjustment": frozen["price_adjustment"],
        "adjustment_definition_sha256": frozen["adjustment_definition_sha256"],
        "model_config_sha256": frozen["model_config_sha256"],
        "p3_model_ref": p3["model_ref"],
        "p3_forecast_id": p3_snapshot["forecast_id"],
        "p3_snapshot_sha256": p3["snapshot_sha256"],
        "p3_input_hash": p3["input_ref"]["input_hash"],
        "p3_source_ref": p3["input_ref"]["source"],
        "p3_input_evidence_ref": p3["input_evidence_ref"],
        "p3_analysis_as_of": p3["analysis_as_of"],
        "p3_analysis_as_of_precision": p3["analysis_as_of_precision"],
        "anchor_price": p3["anchor_price"],
        "forecast_values": forecast_values,
        "evidence_status": "not_confirmed",
        "security_mapping_status": "caller_declared_unverified",
        "calendar_binding_status": "declared_reference_and_session_match_unverified",
        "adjustment_binding_status": "snapshot_hash_bound_unverified_source",
        "source_authentication_status": "not_implemented",
        "forecast_quality_claim": False,
        "is_f2_label_dataset": False,
        "creates_f2_target_rows": False,
    }
    artifact["artifact_sha256"] = _sha256_json(artifact)
    return artifact
