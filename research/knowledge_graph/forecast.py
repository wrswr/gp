"""Research-only daily forecast assembly for the isolated knowledge-graph path.

This module reuses the already versioned P1 input contract, frozen P0 factor
calculator and P3 B0/B1 implementation.  It does not decide recommendations,
fit a model, calibrate probabilities, or alter the formal forecast chain.
"""
from __future__ import annotations

import hashlib
import math
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

from analysis.daily_forecast_service import DailyForecastService
from analysis.factors.daily import compute_daily_factors

from .contracts import ContractError, _parse_time, sha256_json, validate_record
from .feature_preprocessing import apply_feature_preprocessor
from .pipeline_manifest import PIPELINE_SOURCE_FILES as _PIPELINE_SOURCE_FILES
from .pipeline_manifest import PIPELINE_VERSION, pipeline_code_manifest
from .trial_protocol import validate_candidate_direction_rule


C1_LAMBDAS = (0.0, 0.25, 0.5, 0.75, 1.0)


def _pipeline_code_manifest() -> dict[str, Any]:
    """Compatibility wrapper for the shared immutable source manifest."""
    return pipeline_code_manifest()


def _p0_evidence(input_snapshot: Any) -> dict[str, Any]:
    if not isinstance(input_snapshot, dict):
        return {"status": "unavailable", "reason": "input_snapshot_invalid"}
    rows = input_snapshot.get("records")
    contract = input_snapshot.get("input_contract")
    if not isinstance(rows, list) or not isinstance(contract, dict):
        return {"status": "unavailable", "reason": "daily_input_contract_or_records_missing"}
    try:
        result = compute_daily_factors(rows, input_contract=contract)
    except Exception as exc:
        return {
            "status": "unavailable", "reason": f"p0_factor_calculation_failed:{type(exc).__name__}",
            "record_count": len(rows), "eligible_for_model": False,
            "values": {}, "availability": {}, "observation_counts": {},
            "reason_codes": {}, "overall_reason_codes": ["p0_factor_calculation_failed"],
        }
    values = result.get("values") if isinstance(result.get("values"), dict) else {}
    availability = result.get("availability") if isinstance(result.get("availability"), dict) else {}
    reasons = result.get("reason_codes") if isinstance(result.get("reason_codes"), dict) else {}
    return {
        "status": result.get("overall_status", "unavailable"),
        "factor_version": result.get("factor_version", "unknown"),
        "input_hash": result.get("input_hash"),
        "records_hash": result.get("records_hash"),
        "record_count": result.get("record_count", len(rows)),
        "last_bar_at": result.get("last_bar_at"),
        "eligible_for_model": result.get("eligible_for_model") is True,
        "values": values,
        "availability": availability,
        "observation_counts": result.get("observation_counts", {}),
        "reason_codes": reasons,
        "overall_reason_codes": result.get("overall_reason_codes", []),
    }


def _candidate_model_score(
    model: Any, factor_evidence: dict[str, Any], *, anchor_at: str,
    expected_pipeline_code_sha256: str,
) -> dict[str, Any]:
    """Return an uncalibrated raw score and only the frozen candidate direction."""
    if not isinstance(model, dict):
        return {"status": "not_confirmed", "reason": "candidate_model_not_supplied"}
    try:
        artifact = validate_record("factor_weight_snapshot", model)
    except (ContractError, TypeError):
        return {"status": "unavailable", "reason": "candidate_model_contract_invalid"}
    if artifact.get("status") not in {"candidate", "trial"}:
        return {"status": "not_confirmed", "reason": "model_not_in_candidate_or_trial_state"}
    if artifact.get("factor_set_version") != factor_evidence.get("factor_version"):
        return {"status": "not_confirmed", "reason": "model_factor_set_version_mismatch"}
    metadata = artifact.get("metadata") if isinstance(artifact.get("metadata"), dict) else {}
    if (metadata.get("pipeline_code_sha256") != expected_pipeline_code_sha256
            or artifact.get("code_sha256") != expected_pipeline_code_sha256):
        return {"status": "not_confirmed", "reason": "candidate_model_pipeline_code_hash_mismatch"}
    trial_spec_sha256 = metadata.get("trial_spec_sha256")
    if not isinstance(trial_spec_sha256, str) or len(trial_spec_sha256) != 64:
        return {"status": "not_confirmed", "reason": "candidate_model_trial_spec_hash_missing"}
    if metadata.get("probability_status") != "uncalibrated" or metadata.get("calibration_status") not in {None, "unknown", "uncalibrated"}:
        return {"status": "not_confirmed", "reason": "candidate_model_calibration_contract_unrecognized"}
    try:
        direction_rule = validate_candidate_direction_rule(metadata.get("candidate_direction_rule"))
    except (TypeError, ValueError):
        return {"status": "not_confirmed", "reason": "candidate_model_direction_rule_missing_or_invalid"}
    if metadata.get("direction_threshold") != direction_rule["threshold"]:
        return {"status": "not_confirmed", "reason": "candidate_model_direction_rule_threshold_mismatch"}
    try:
        cutoff = _parse_time(anchor_at, "anchor_at")
        trained_through = _parse_time(artifact["trained_through"], "trained_through")
    except (ContractError, TypeError, ValueError):
        return {"status": "not_confirmed", "reason": "model_or_anchor_time_invalid"}
    if trained_through > cutoff:
        return {"status": "unavailable", "reason": "model_trained_after_forecast_anchor"}
    ledger_created = metadata.get("_kg_ledger_created_at")
    try:
        created_clock = _parse_time(ledger_created, "candidate_model_record_created_at")
    except (ContractError, TypeError, ValueError):
        return {"status": "not_confirmed", "reason": "candidate_model_ledger_time_unavailable"}
    if created_clock > cutoff:
        return {"status": "unavailable", "reason": "candidate_model_record_created_after_forecast_anchor"}
    if factor_evidence.get("eligible_for_model") is not True:
        return {"status": "not_confirmed", "reason": "p0_factor_input_not_model_eligible"}

    values = factor_evidence.get("values") if isinstance(factor_evidence.get("values"), dict) else {}
    availability = factor_evidence.get("availability") if isinstance(factor_evidence.get("availability"), dict) else {}
    weights = artifact.get("weights") if isinstance(artifact.get("weights"), dict) else {}
    preprocessor = metadata.get("feature_preprocessor")
    preprocessor_sha256 = metadata.get("feature_preprocessor_sha256")
    if (not isinstance(preprocessor, dict)
            or not isinstance(preprocessor_sha256, str)
            or preprocessor.get("preprocessor_sha256") != preprocessor_sha256):
        return {"status": "not_confirmed", "reason": "candidate_model_preprocessor_missing_or_hash_mismatch"}
    feature_ids = preprocessor.get("feature_ids")
    transformed_feature_ids = preprocessor.get("transformed_feature_ids")
    if (not isinstance(feature_ids, list) or not feature_ids
            or not isinstance(transformed_feature_ids, list) or not transformed_feature_ids):
        return {"status": "unavailable", "reason": "candidate_model_preprocessor_contract_invalid"}
    factor_ids = sorted(key for key in weights if key != "__intercept__")
    if not factor_ids:
        return {"status": "unavailable", "reason": "candidate_model_has_no_factor_weights"}
    if set(factor_ids) != set(transformed_feature_ids):
        return {"status": "not_confirmed", "reason": "candidate_model_preprocessor_feature_mismatch"}
    if "__intercept__" not in weights:
        return {
            "status": "unavailable", "reason": "candidate_model_intercept_missing",
            "probability": None, "direction": "unknown", "calibration_status": "unknown",
        }
    missing = [factor_id for factor_id in feature_ids
               if availability.get(factor_id) is not True or values.get(factor_id) is None]
    if missing:
        return {"status": "not_confirmed", "reason": "candidate_model_features_missing", "missing_factor_ids": missing}
    try:
        transformed_values = apply_feature_preprocessor(
            {feature_id: values[feature_id] for feature_id in feature_ids},
            preprocessor,
        )
        contributions = {
            factor_id: float(weights[factor_id]) * transformed_values[factor_id]
            for factor_id in factor_ids
        }
        intercept = float(weights["__intercept__"])
        raw_score = math.fsum([intercept, *contributions.values()])
    except ValueError as exc:
        return {"status": "unavailable", "reason": f"candidate_model_preprocessing_invalid:{exc}"}
    except (TypeError, OverflowError):
        return {"status": "unavailable", "reason": "candidate_model_numeric_input_invalid"}
    if not math.isfinite(raw_score) or any(not math.isfinite(value) for value in contributions.values()):
        return {"status": "unavailable", "reason": "candidate_model_score_nonfinite"}
    if raw_score > direction_rule["threshold"]:
        direction = "up"
    elif raw_score < direction_rule["threshold"]:
        direction = "down"
    else:
        direction = "abstain"
    return {
        "status": "candidate_score_only",
        "model_snapshot_id": artifact["weight_snapshot_id"],
        "model_payload_sha256": sha256_json(artifact),
        "method_version": artifact["method_version"],
        "target_version": metadata.get("target_version", "unknown"),
        "feature_preprocessor_sha256": preprocessor_sha256,
        "trained_through": artifact["trained_through"],
        "raw_score": raw_score,
        "direction_rule": direction_rule,
        "factor_contributions": contributions,
        "probability": None,
        "direction": direction,
        "calibration_status": "unknown",
        "reason": "candidate_direction_from_preregistered_raw_logit_rule_uncalibrated_not_official",
    }


def build_c1_candidates(b1_snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Build the registered C1 variants from an existing B1 forecast."""
    anchor = b1_snapshot.get("anchor") if isinstance(b1_snapshot.get("anchor"), dict) else {}
    anchor_price = anchor.get("price")
    variants = [
        {
            "method_id": "C1",
            "method_version": "c1-log-shrink-v1",
            "variant_id": f"c1-log-shrink-v1:{value:g}",
            "lambda": value,
        }
        for value in C1_LAMBDAS
    ]
    if b1_snapshot.get("data_status") != "available" or isinstance(anchor_price, bool) or not isinstance(anchor_price, (int, float)) or not math.isfinite(float(anchor_price)) or anchor_price <= 0:
        return [{**variant, "status": "unavailable", "reason": "B1_baseline_unavailable", "horizons": []} for variant in variants]
    source_horizons = b1_snapshot.get("horizon_results")
    if not isinstance(source_horizons, list):
        source_horizons = []
    output = []
    for variant in variants:
        shrinkage = variant["lambda"]
        horizons = []
        for item in source_horizons:
            horizon = item.get("horizon_sessions") if isinstance(item, dict) else None
            raw_return = item.get("point_return") if isinstance(item, dict) else None
            if isinstance(raw_return, bool) or not isinstance(raw_return, (int, float)) or not math.isfinite(float(raw_return)) or raw_return <= -1:
                horizons.append({"horizon_sessions": horizon,
                                 "status": "unavailable", "reason": "B1_return_out_of_log_domain",
                                 "point_return": None, "point_price": None})
                continue
            try:
                value = math.expm1(shrinkage * math.log1p(float(raw_return)))
                price = float(anchor_price) * (1.0 + value)
            except (OverflowError, ValueError):
                horizons.append({"horizon_sessions": horizon, "status": "unavailable",
                                 "reason": "C1_numeric_range_exceeded", "point_return": None,
                                 "point_price": None})
                continue
            if not math.isfinite(value) or not math.isfinite(price) or not isinstance(horizon, int) or isinstance(horizon, bool) or horizon <= 0:
                horizons.append({"horizon_sessions": horizon, "status": "unavailable",
                                 "reason": "C1_output_or_horizon_invalid", "point_return": None,
                                 "point_price": None})
                continue
            horizons.append({
                "horizon_sessions": horizon,
                "target_date": item.get("target_date"),
                "target_resolution": item.get("target_resolution", "unconfirmed"),
                "status": "available",
                "point_return": value,
                "point_price": price,
                "interval": None,
                "calibration_status": "unknown",
            })
        complete = (
            len(horizons) == 3
            and all(row["status"] == "available" for row in horizons)
            and {row["horizon_sessions"] for row in horizons} == {1, 2, 3}
        )
        output.append({
            **variant,
            "status": "available" if complete else "unavailable",
            "reason": None if complete else "C1_requires_three_distinct_horizons",
            "horizons": horizons,
        })
    return output


def build_daily_research_candidates(
    input_snapshot: Any, *, request_id: str, generated_at: str,
    anchor_at: str | None = None,
    calendar_ref: dict[str, Any] | None = None,
    candidate_model: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble B0/B1/C1 and optional uncalibrated model diagnostics.

    The caller must supply a previously frozen P1 snapshot. This helper does
    no network access, training, calibration, persistence or recommendation.
    """
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 200:
        return {"status": "unavailable", "reason": "request_id_invalid", "formal_chain_touched": False}
    if not isinstance(generated_at, str):
        return {"status": "unavailable", "reason": "generated_at_required", "formal_chain_touched": False}
    if not isinstance(input_snapshot, dict):
        return {"status": "unavailable", "reason": "input_snapshot_invalid", "formal_chain_touched": False}
    code = input_snapshot.get("code")
    contract = input_snapshot.get("input_contract") if isinstance(input_snapshot.get("input_contract"), dict) else {}
    input_ref = {
        key: contract.get(key)
        for key in (
            "schema_version", "input_hash", "source", "price_adjustment",
            "price_adjustment_evidence", "price_adjustment_evidence_ref",
            "last_bar_at", "data_as_of",
        )
    }
    market_input_ref = input_snapshot.get("market_input_ref")
    if isinstance(market_input_ref, dict):
        input_ref["market_input_ref"] = dict(market_input_ref)
    anchor_at = anchor_at or input_snapshot.get("analysis_as_of") or input_snapshot.get("anchor_date")
    try:
        anchor_clock = _parse_time(anchor_at, "forecast_anchor")
        generated_clock = _parse_time(generated_at, "forecast_generated_at")
        cutoff_value = contract.get("data_as_of")
        if isinstance(cutoff_value, str) and len(cutoff_value) == 10:
            cutoff_day = date.fromisoformat(cutoff_value)
            anchor_day = anchor_clock.astimezone(ZoneInfo("Asia/Shanghai")).date()
            candidate_contract = input_snapshot.get("candidate") if isinstance(input_snapshot.get("candidate"), dict) else {}
            if cutoff_day > anchor_day or (cutoff_day == anchor_day and candidate_contract.get("provisional") is not False):
                raise ValueError("date_only_cutoff_cannot_prove_closed_anchor_session")
            cutoff_clock = anchor_clock
        else:
            cutoff_clock = _parse_time(cutoff_value, "input_data_as_of") if isinstance(cutoff_value, str) else anchor_clock
        if not all(hasattr(value, "tzinfo") for value in (anchor_clock, generated_clock, cutoff_clock)):
            raise ValueError("instant_precision_required")
        if cutoff_clock > anchor_clock or generated_clock < anchor_clock:
            raise ValueError("forecast_input_or_generated_time_out_of_order")
    except (ContractError, TypeError, ValueError):
        return {
            "status": "unavailable", "reason": "forecast_anchor_or_generated_time_invalid",
            "formal_chain_touched": False, "effect_status": "not_confirmed",
        }
    implementation = _pipeline_code_manifest()
    if implementation.get("status") != "complete":
        return {
            "status": "unavailable", "reason": "pipeline_code_manifest_incomplete",
            "implementation_manifest": implementation,
            "formal_chain_touched": False, "effect_status": "not_confirmed",
        }
    p0 = _p0_evidence(input_snapshot)
    forecaster = DailyForecastService()
    baselines = {}
    for method_id in ("zero-return-b0-v1", "legacy-drift-b1-v1"):
        suffix = hashlib.sha256(method_id.encode("utf-8")).hexdigest()[:12]
        try:
            baselines[method_id] = forecaster.predict(
                input_snapshot, {"model_id": method_id}, generated_at=generated_at,
                request_id=f"{request_id}:{suffix}", calendar_ref=calendar_ref,
            )
        except Exception as exc:
            baselines[method_id] = {
                "status": "unavailable", "data_status": "unavailable",
                "reason_codes": [f"{method_id}_failed:{type(exc).__name__}"],
                "point_prediction": None, "probability": None,
            }
    b1 = baselines["legacy-drift-b1-v1"]
    return {
        "status": "candidate_only" if all(item.get("data_status") == "available" for item in baselines.values()) else "unavailable",
        "pipeline_version": PIPELINE_VERSION,
        "instrument_code": code if isinstance(code, str) else None,
        "anchor_at": anchor_at,
        # Persist the exact P1 source-evidence link alongside the candidate
        # outputs; the immutable snapshot's candidate hash binds this object.
        "input_ref": input_ref,
        "market_input_ref": dict(market_input_ref) if isinstance(market_input_ref, dict) else None,
        "implementation_manifest": implementation,
        "factor_evidence": p0,
        "baselines": baselines,
        "C1_candidates": build_c1_candidates(b1),
        "factor_model_score": _candidate_model_score(
            candidate_model, p0, anchor_at=anchor_at,
            expected_pipeline_code_sha256=implementation["pipeline_code_sha256"],
        ) if isinstance(anchor_at, str) else {"status": "not_confirmed", "reason": "anchor_missing"},
        "effect_status": "not_confirmed",
        "formal_chain_touched": False,
        "limitations": [
            "B0/B1 are comparison baselines, not independent candidate performance evidence",
            "C1 lambdas are listed predeclared candidates; this output does not select a winner",
            "factor-model raw score and direction are uncalibrated research-only outputs; probability remains null and neither is an official forecast",
            "intervals remain unknown unless a separately reviewed calibration artifact is supplied",
        ],
    }
