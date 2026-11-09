"""Fail-closed structural crosswalk for P3 daily forecasts and C6 F2.

This module diagnoses whether a persisted P3 snapshot has enough declared
structure to be reviewed against the F2 dataset contract. It never converts a
single-stock forecast into F2 label rows, authenticates caller evidence, or
claims forecast quality.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
from typing import Any, Mapping

from analysis.daily_forecast_service import (
    SCHEMA_VERSION as P3_SCHEMA_VERSION,
    TARGET_DEFINITION_VERSION as P3_TARGET_VERSION,
)
from research.c6_prospective_forecast_contract import (
    HORIZONS as F2_HORIZONS,
    SCHEMA_VERSION as F2_SCHEMA_VERSION,
    TARGET_DEFINITION_VERSION as F2_TARGET_VERSION,
)


ADAPTER_SCHEMA_VERSION = "lumo-c6-p3-crosswalk-v2"
F2_SCHEMA_VERSION = "lumo-c6-prospective-forecast-v1"
F2_TARGET_VERSION = "close-session-return-v1"
TARGET_FORMULA = "C[t+h]/C[t]-1"
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_BASIS = {"raw", "qfq", "hfq"}


def _sha256_json(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _valid_hash(value: Any) -> bool:
    return isinstance(value, str) and bool(_HASH_RE.fullmatch(value))


def _aware_instant(value: Any) -> datetime | None:
    """Parse an ISO timestamp only when it carries an explicit timezone."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _date_only(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _horizon_results_match(
    snapshot: Mapping[str, Any],
    expected_horizons: list[int],
    target_dates: Any,
) -> bool:
    """Check that each P3 result is bound to its declared horizon and date."""
    results = snapshot.get("horizon_results")
    if (not isinstance(target_dates, list)
            or len(target_dates) != len(expected_horizons)
            or not isinstance(results, list)
            or len(results) != len(expected_horizons)):
        return False
    for horizon, target_date, result in zip(expected_horizons, target_dates, results):
        if not isinstance(result, Mapping):
            return False
        result_horizon = result.get("horizon_sessions")
        if type(result_horizon) is not int or result_horizon != horizon:
            return False
        if result.get("target_date") != target_date:
            return False
    return True


def assess_target_contract_compatibility(p3_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Compare only the declared P3/F2 target contracts, never dataset evidence.

    This code-level crosswalk answers whether target version, formula, and
    supported horizons have the same shape. It deliberately does not imply
    that two datasets share a calendar, price adjustment, cutoff, or source.
    Those evidence checks remain in :func:`assess_p3_f2_crosswalk`.
    """
    contract = p3_snapshot.get("target_contract") if isinstance(p3_snapshot, Mapping) else None
    reasons: list[str] = []
    if not isinstance(p3_snapshot, Mapping) or p3_snapshot.get("schema_version") != P3_SCHEMA_VERSION:
        reasons.append("p3_snapshot_schema_unsupported")
    if not isinstance(contract, Mapping):
        reasons.append("p3_target_contract_missing")
        contract = {}
    p3_version = contract.get("version")
    if p3_version != P3_TARGET_VERSION:
        reasons.append("p3_target_version_unsupported")
    if contract.get("return_definition") != TARGET_FORMULA:
        reasons.append("target_formula_mismatch")
    p3_horizons = contract.get("horizons_sessions")
    if (not isinstance(p3_horizons, list)
            or any(type(item) is not int for item in p3_horizons)
            or p3_horizons != list(F2_HORIZONS)):
        reasons.append("horizon_contract_mismatch")
    if not _horizon_results_match(
            p3_snapshot, list(F2_HORIZONS), contract.get("target_dates")):
        reasons.append("p3_horizon_results_contract_mismatch")
    bridge_required = p3_version != F2_TARGET_VERSION
    reasons = sorted(set(reasons))
    return {
        "schema_version": "lumo-c6-target-contract-crosswalk-v1",
        "structurally_compatible": not reasons,
        "p3_schema_version": p3_snapshot.get("schema_version") if isinstance(p3_snapshot, Mapping) else None,
        "p3_target_version": contract.get("version"),
        "f2_schema_version": F2_SCHEMA_VERSION,
        "f2_target_version": F2_TARGET_VERSION,
        "formula": TARGET_FORMULA,
        "horizons_sessions": list(F2_HORIZONS),
        "bridge": {
            "status": "formula_horizon_bridge_only" if not reasons else "incompatible",
            "p3_target_version": p3_version,
            "f2_target_version": F2_TARGET_VERSION,
            "version_bridge_required": bridge_required,
            "return_unit": "decimal_fraction",
            "calibration_state": "uncalibrated",
            "interval_claim_permitted": False,
        },
        "evidence_status": "not_confirmed",
        "evaluation_status": "not_run",
        "reasons": reasons + ["calendar_adjustment_source_and_cutoff_evidence_required"],
        "claims_forecast_quality": False,
        "creates_f2_rows": False,
    }


def assess_p3_f2_crosswalk(
    p3_snapshot: Mapping[str, Any],
    f2_manifest: Mapping[str, Any],
    *,
    evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return structural compatibility and explicit missing-evidence reasons.

    ``structurally_compatible`` only means known versions/formula/horizons can
    be described by the same crosswalk. ``evidence_status`` remains
    ``not_confirmed`` because P3/F2 evidence currently has no authenticated
    identity/receipt channel. Callers must not use this diagnostic as an
    acceptance or prediction-quality result.
    """
    reasons: list[str] = []
    structurally_compatible = True
    evidence = evidence if isinstance(evidence, Mapping) else {}

    p3_contract = p3_snapshot.get("target_contract") if isinstance(p3_snapshot, Mapping) else None
    f2_horizons = f2_manifest.get("horizons_sessions") if isinstance(f2_manifest, Mapping) else None
    if not isinstance(p3_snapshot, Mapping) or p3_snapshot.get("schema_version") != P3_SCHEMA_VERSION:
        reasons.append("p3_snapshot_schema_unsupported")
        structurally_compatible = False
    if not isinstance(f2_manifest, Mapping) or f2_manifest.get("schema_version") != F2_SCHEMA_VERSION:
        reasons.append("f2_manifest_schema_unsupported")
        structurally_compatible = False

    if not isinstance(p3_contract, Mapping):
        reasons.append("p3_target_contract_missing")
        structurally_compatible = False
    else:
        if p3_contract.get("version") != P3_TARGET_VERSION:
            reasons.append("p3_target_version_unsupported")
            structurally_compatible = False
        if p3_contract.get("return_definition") != TARGET_FORMULA:
            reasons.append("target_formula_mismatch")
            structurally_compatible = False
        p3_horizons = p3_contract.get("horizons_sessions")
        if (not isinstance(p3_horizons, list)
                or any(type(item) is not int for item in p3_horizons)
                or p3_horizons != list(F2_HORIZONS)
                or not isinstance(f2_horizons, list) or not f2_horizons):
            reasons.append("horizon_contract_mismatch")
            structurally_compatible = False
        elif any(isinstance(item, bool) or item not in p3_horizons for item in f2_horizons):
            reasons.append("horizon_contract_mismatch")
            structurally_compatible = False
        if f2_manifest.get("target_definition_version") != F2_TARGET_VERSION:
            reasons.append("f2_target_version_unsupported")
            structurally_compatible = False

    target_dates_for_results = (
        p3_contract.get("target_dates") if isinstance(p3_contract, Mapping) else None
    )
    if not _horizon_results_match(p3_snapshot, list(F2_HORIZONS), target_dates_for_results):
        reasons.append("p3_horizon_results_contract_mismatch")
        structurally_compatible = False

    input_ref = p3_snapshot.get("input_ref") if isinstance(p3_snapshot, Mapping) else None
    input_ref = input_ref if isinstance(input_ref, Mapping) else {}
    basis = input_ref.get("price_adjustment")
    if basis not in _BASIS:
        reasons.append("price_adjustment_basis_missing_or_unsupported")
    elif isinstance(f2_manifest, Mapping) and f2_manifest.get("price_adjustment") != basis:
        reasons.append("price_adjustment_basis_mismatch")

    if not _valid_hash(input_ref.get("input_hash")):
        reasons.append("p3_input_hash_missing_or_invalid")
    if not _valid_hash(evidence.get("adjustment_definition_sha256")):
        reasons.append("adjustment_definition_hash_missing")
    elif isinstance(f2_manifest, Mapping) and evidence.get("adjustment_definition_sha256") != f2_manifest.get("adjustment_definition_sha256"):
        reasons.append("adjustment_definition_hash_mismatch")

    target_dates = p3_contract.get("target_dates") if isinstance(p3_contract, Mapping) else None
    calendar_ref = p3_contract.get("calendar_ref") if isinstance(p3_contract, Mapping) else None
    if (not isinstance(p3_contract, Mapping) or p3_contract.get("target_resolution") != "confirmed"
            or not isinstance(calendar_ref, Mapping) or not calendar_ref):
        reasons.append("p3_calendar_not_confirmed")
    if not isinstance(target_dates, list) or len(target_dates) != 3 or any(not value for value in target_dates):
        reasons.append("target_dates_missing")
    else:
        try:
            parsed_dates = [date.fromisoformat(str(value)) for value in target_dates]
            anchor = date.fromisoformat(str((p3_snapshot.get("anchor") or {}).get("date")))
            if any(item <= anchor for item in parsed_dates) or parsed_dates != sorted(set(parsed_dates)):
                reasons.append("target_dates_invalid_or_not_after_anchor")
        except (TypeError, ValueError):
            reasons.append("target_dates_invalid_or_not_after_anchor")
    if not _valid_hash(evidence.get("calendar_sha256")):
        reasons.append("calendar_hash_missing")
    elif isinstance(f2_manifest, Mapping) and evidence.get("calendar_sha256") != f2_manifest.get("calendar_sha256"):
        reasons.append("calendar_hash_mismatch")
    if isinstance(calendar_ref, Mapping):
        declared_calendar_ref = evidence.get("calendar_ref")
        if not isinstance(declared_calendar_ref, Mapping) or dict(declared_calendar_ref) != dict(calendar_ref):
            reasons.append("calendar_reference_mismatch")
    if (isinstance(f2_manifest, Mapping)
            and isinstance(evidence.get("calendar_ref"), Mapping)
            and evidence.get("calendar_ref") != f2_manifest.get("calendar_ref")):
        reasons.append("f2_calendar_reference_mismatch")
    horizon_results = p3_snapshot.get("horizon_results") if isinstance(p3_snapshot, Mapping) else None
    if (not isinstance(horizon_results, list)
            or len(horizon_results) != 3
            or any(not isinstance(row, Mapping) or row.get("target_resolution") != "confirmed"
                   for row in horizon_results)):
        reasons.append("p3_horizon_calendar_status_unconfirmed")

    if not isinstance(evidence.get("decision_cutoff"), str) or not evidence.get("decision_cutoff"):
        reasons.append("decision_cutoff_missing")
    available = evidence.get("feature_available_at")
    if not isinstance(available, Mapping) or not available:
        reasons.append("feature_availability_evidence_missing")
    if not _valid_hash(evidence.get("feature_sha256")):
        reasons.append("feature_hash_missing")
    if not _valid_hash(evidence.get("source_sha256")):
        reasons.append("source_hash_missing")

    # Check declared chronology without authenticating it. Date-only P3 input
    # provenance cannot establish an exact intraday cutoff, so it stays
    # unconfirmed even if the date is not after the claimed decision cutoff.
    timing_reasons: list[str] = []
    generated_at = _aware_instant(p3_snapshot.get("generated_at") if isinstance(p3_snapshot, Mapping) else None)
    decision_cutoff = _aware_instant(evidence.get("decision_cutoff"))
    if generated_at is None:
        timing_reasons.append("p3_generated_at_missing_or_invalid")
    if decision_cutoff is None:
        if not evidence.get("decision_cutoff"):
            timing_reasons.append("decision_cutoff_missing")
        else:
            timing_reasons.append("decision_cutoff_invalid_or_timezone_unknown")
    if generated_at is not None and decision_cutoff is not None and generated_at < decision_cutoff:
        timing_reasons.append("p3_generated_before_decision_cutoff")

    analysis_as_of = p3_snapshot.get("analysis_as_of") if isinstance(p3_snapshot, Mapping) else None
    analysis_instant = _aware_instant(analysis_as_of)
    analysis_date = _date_only(analysis_as_of)
    if analysis_instant is not None:
        if decision_cutoff is not None and analysis_instant > decision_cutoff:
            timing_reasons.append("p3_input_as_of_after_decision_cutoff")
        if generated_at is not None and analysis_instant > generated_at:
            timing_reasons.append("p3_input_as_of_after_generated_at")
    elif analysis_date is not None:
        cutoff_session_date = (
            decision_cutoff.astimezone(timezone(timedelta(hours=8))).date()
            if decision_cutoff is not None else None
        )
        if cutoff_session_date is not None and analysis_date > cutoff_session_date:
            timing_reasons.append("p3_input_as_of_after_decision_cutoff")
        timing_reasons.append("p3_input_as_of_date_only")
    else:
        timing_reasons.append("p3_input_as_of_missing_or_invalid")

    if not isinstance(available, Mapping) or not available:
        timing_reasons.append("feature_availability_evidence_missing")
    else:
        for feature_id, available_text in available.items():
            available_at = _aware_instant(available_text)
            if not isinstance(feature_id, str) or not feature_id.strip() or available_at is None:
                timing_reasons.append("feature_availability_timestamp_invalid")
            elif decision_cutoff is not None and available_at > decision_cutoff:
                timing_reasons.append("feature_available_after_decision_cutoff")

    reasons.extend(timing_reasons)
    if any(reason in timing_reasons for reason in (
            "p3_generated_before_decision_cutoff",
            "decision_cutoff_invalid_or_timezone_unknown",
            "p3_input_as_of_after_decision_cutoff",
            "p3_input_as_of_after_generated_at",
            "feature_availability_timestamp_invalid",
            "feature_available_after_decision_cutoff")):
        temporal_compatibility = "incompatible"
    elif any(reason in timing_reasons for reason in (
            "p3_generated_at_missing_or_invalid", "decision_cutoff_missing",
            "p3_input_as_of_missing_or_invalid", "p3_input_as_of_date_only",
            "feature_availability_evidence_missing")):
        temporal_compatibility = "unconfirmed"
    else:
        temporal_compatibility = "declared_compatible"

    reasons.append("evidence_authentication_not_implemented")
    reasons = sorted(set(reasons))
    return {
        "schema_version": ADAPTER_SCHEMA_VERSION,
        "structurally_compatible": structurally_compatible,
        "evidence_status": "not_confirmed",
        "evaluation_status": "not_run",
        "temporal_compatibility": temporal_compatibility,
        "p3_target_version": p3_contract.get("version") if isinstance(p3_contract, Mapping) else None,
        "f2_target_version": f2_manifest.get("target_definition_version") if isinstance(f2_manifest, Mapping) else None,
        "p3_snapshot_sha256": _sha256_json(dict(p3_snapshot)) if isinstance(p3_snapshot, Mapping) else None,
        "f2_manifest_sha256": _sha256_json(dict(f2_manifest)) if isinstance(f2_manifest, Mapping) else None,
        "target_bridge": {
            "status": "formula_horizon_bridge_only" if structurally_compatible else "incompatible",
            "p3_target_version": p3_contract.get("version") if isinstance(p3_contract, Mapping) else None,
            "f2_target_version": f2_manifest.get("target_definition_version") if isinstance(f2_manifest, Mapping) else None,
            "return_unit": "decimal_fraction",
            "calibration_state": "uncalibrated",
            "interval_claim_permitted": False,
        },
        "reasons": reasons,
        "claims_forecast_quality": False,
        "creates_f2_rows": False,
    }
