"""Frozen-config, research-only factor model fitting with full exclusions."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import math
from typing import Any, Iterable

from .contracts import (
    ContractError, forecast_snapshot_artifact_error, pit_availability, sha256_json, validate_record,
)
from .feature_preprocessing import fit_feature_preprocessor, validate_feature_preprocessing_specs
from .pipeline_manifest import pipeline_code_manifest
from .trial_protocol import validate_preregistration


def _sigmoid(value: float) -> float:
    if value >= 0:
        z = math.exp(-min(value, 709.0))
        return 1.0 / (1.0 + z)
    z = math.exp(max(value, -709.0))
    return z / (1.0 + z)


def _observation_transform_matches_definition(
    observation: dict[str, Any], definition: dict[str, Any],
) -> bool:
    """Require a known observation transform to match its frozen factor definition."""
    calculation = definition.get("calculation")
    expected = calculation.get("version") if isinstance(calculation, dict) else None
    return (
        isinstance(expected, str)
        and bool(expected.strip())
        and expected.strip().lower() != "unknown"
        and observation.get("transform_version") == expected
    )


def _trial_preprocessing_contract_blockers(
    spec: dict[str, Any], definitions: dict[str, dict[str, Any]],
) -> list[str]:
    """Accept only preprocessing rules implemented by this candidate fitter.

    Factor-definition-calculated observations retain their availability states.
    The frozen trial may additionally request the supported training-population
    z-score and explicit pairwise products; both are fitted once on eligible
    training rows and stored for identical forecast-time application.
    """
    blockers: list[str] = []
    transform_spec = spec.get("transform_spec")
    if (not isinstance(transform_spec, dict)
            or set(transform_spec) != {"version", "operator"}
            or not isinstance(transform_spec.get("version"), str)
            or not transform_spec["version"].strip()
            or transform_spec["version"].strip().lower() == "unknown"
            or transform_spec.get("operator") != "factor_definition_calculation"):
        blockers.append("transform_spec_unsupported")
    missing_spec = spec.get("missing_spec")
    if (not isinstance(missing_spec, dict)
            or set(missing_spec) != {"version", "policy"}
            or not isinstance(missing_spec.get("version"), str)
            or not missing_spec["version"].strip()
            or missing_spec["version"].strip().lower() == "unknown"
            or missing_spec.get("policy") != "preserve_observation_availability"):
        blockers.append("missing_spec_unsupported")
    try:
        validate_feature_preprocessing_specs(
            spec.get("feature_ids"), spec.get("normalization_spec"), spec.get("interaction_spec"),
        )
    except (TypeError, ValueError) as exc:
        blockers.append(f"feature_preprocessing_spec_unsupported:{str(exc)}")

    for factor_id in spec.get("feature_ids", []):
        definition = definitions.get(factor_id)
        if not isinstance(definition, dict):
            blockers.append("factor_preprocessing_definition_missing")
            continue
        missing = definition.get("missing_policy")
        if (not isinstance(missing, dict)
                or missing != {"default": "unknown", "zero_only_with_complete_source_coverage": True}):
            blockers.append("factor_missing_policy_unsupported")
        normalization = definition.get("normalization")
        if (not isinstance(normalization, dict)
                or set(normalization) != {"operator", "version"}
                or normalization.get("operator") != "none"
                or not isinstance(normalization.get("version"), str)
                or not normalization["version"].strip()
                or normalization["version"].strip().lower() == "unknown"):
            blockers.append("factor_normalization_unsupported")
        if definition.get("interaction_terms") != []:
            blockers.append("factor_interactions_unsupported")
    return sorted(set(blockers))


def fit_logistic_candidate(
    samples: Iterable[dict[str, Any]], *, trial_spec: dict[str, Any],
    factor_definitions: Iterable[dict[str, Any]], created_at: str,
) -> dict[str, Any]:
    """Fit a deterministic L2 logistic candidate from matured, PIT-clean rows.

    The factor calculation transform is tied to the reviewed factor version.
    Trial-level normalization is fitted only on eligible training rows and its
    artifact is reused by forecast scoring. Missing/conflicting inputs exclude
    a row; there is no implicit zero fill, learned threshold, calibration or
    direction call.
    """
    spec = validate_record("trial_spec", trial_spec)
    if spec["status"] != "frozen":
        raise ValueError("trial_spec_must_be_frozen_before_fit")
    if not pit_availability("trial_spec", spec, spec["fit_data_cutoff"])[0]:
        raise ValueError("trial_spec_not_frozen_by_its_training_cutoff")
    registration = validate_preregistration(
        spec.get("metadata"), frozen_at=spec.get("frozen_at"),
        fit_data_cutoff=spec.get("fit_data_cutoff"),
    )
    direction_rule = registration["candidate_direction_rule"]
    config = spec["training_config"]
    implementation = pipeline_code_manifest()
    if implementation.get("status") != "complete":
        return {
            "status": "not_confirmed", "reason": "pipeline_code_manifest_incomplete",
            "pipeline_manifest": implementation,
            "requested_samples": 0, "eligible_samples": 0, "model_snapshot": None,
        }
    pipeline_code_sha256 = implementation.get("pipeline_code_sha256")
    if spec.get("pipeline_code_sha256") != pipeline_code_sha256:
        return {
            "status": "not_confirmed", "reason": "frozen_trial_pipeline_code_hash_mismatch",
            "expected_pipeline_code_sha256": spec.get("pipeline_code_sha256"),
            "current_pipeline_code_sha256": pipeline_code_sha256,
            "requested_samples": 0, "eligible_samples": 0, "model_snapshot": None,
        }
    required_config = {"method", "minimum_samples", "learning_rate", "l2_lambda", "iterations"}
    if not required_config.issubset(config) or config.get("method") != "logistic_l2_full_batch_v1":
        raise ValueError("unsupported_or_incomplete_training_config")
    minimum_samples, iterations = config["minimum_samples"], config["iterations"]
    learning_rate, l2_lambda = config["learning_rate"], config["l2_lambda"]
    if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or minimum_samples < 2:
        raise ValueError("minimum_samples_must_be_at_least_two")
    if isinstance(iterations, bool) or not isinstance(iterations, int) or iterations < 1:
        raise ValueError("iterations_must_be_positive_integer")
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) for value in (learning_rate, l2_lambda)) or learning_rate <= 0 or l2_lambda < 0:
        raise ValueError("invalid_training_numeric_config")
    cutoff = spec["fit_data_cutoff"]
    try:
        cutoff_dt = datetime.fromisoformat(cutoff[:-1] + "+00:00" if cutoff.endswith("Z") else cutoff)
        created_dt = datetime.fromisoformat(created_at[:-1] + "+00:00" if created_at.endswith("Z") else created_at)
    except (AttributeError, ValueError):
        raise ValueError("invalid_training_timestamps")
    if cutoff_dt.tzinfo is None or created_dt.tzinfo is None or cutoff_dt > created_dt:
        raise ValueError("training_cutoff_must_be_aware_and_not_after_creation")

    definitions: dict[str, dict[str, Any]] = {}
    definition_denominator = 0
    definition_rejections: Counter[str] = Counter()
    for raw in factor_definitions:
        definition_denominator += 1
        if not isinstance(raw, dict) or not isinstance(raw.get("payload"), dict):
            definition_rejections["definition_ledger_reference_missing"] += 1
            continue
        try:
            definition = validate_record("factor_definition", raw["payload"])
        except (ContractError, TypeError):
            definition_rejections["invalid_definition"] += 1
            continue
        try:
            definition_created = datetime.fromisoformat(str(raw.get("created_at", "")).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            definition_rejections["definition_ledger_time_invalid"] += 1
            continue
        if (raw.get("record_id") != definition["factor_version_id"]
                or raw.get("revision") != definition["revision"]
                or raw.get("payload_sha256") != sha256_json(definition)
                or definition_created.tzinfo is None or definition_created > cutoff_dt):
            definition_rejections["definition_ledger_reference_or_cutoff_mismatch"] += 1
            continue
        if definition.get("review_status") != "approved" or definition["lifecycle_status"] != "trial":
            definition_rejections["factor_not_trial_approved"] += 1
            continue
        if definition["factor_version"] != spec["factor_versions"].get(definition["factor_id"]):
            definition_rejections["factor_version_not_in_frozen_spec"] += 1
            continue
        if not pit_availability("factor_definition", definition, cutoff)[0]:
            definition_rejections["factor_definition_not_available_by_cutoff"] += 1
            continue
        definitions[definition["factor_id"]] = definition
    missing_definitions = sorted(set(spec["feature_ids"]) - set(definitions))
    if missing_definitions:
        return {
            "status": "not_confirmed", "reason": "frozen_features_missing_approved_definitions",
            "missing_feature_ids": missing_definitions,
            "definition_denominator": definition_denominator,
            "definition_rejections": dict(sorted(definition_rejections.items())),
            "requested_samples": 0, "eligible_samples": 0,
        }
    preprocessing_blockers = _trial_preprocessing_contract_blockers(spec, definitions)

    rows: list[tuple[list[float], int, str]] = []
    row_exclusions: Counter[str] = Counter()
    requested = mature = directional = 0
    used_hashes: list[dict[str, str]] = []
    for sample in samples:
        requested += 1
        if not isinstance(sample, dict):
            row_exclusions["sample_not_object"] += 1
            continue
        assembly_exclusion = sample.get("assembly_exclusion_reason")
        if isinstance(assembly_exclusion, str) and assembly_exclusion:
            row_exclusions[assembly_exclusion] += 1
            continue
        label = sample.get("label_event")
        if not isinstance(label, dict):
            row_exclusions["label_missing"] += 1
            continue
        try:
            label = validate_record("label_event", label)
        except (ContractError, TypeError):
            row_exclusions["label_invalid"] += 1
            continue
        if label["status"] != "matured":
            row_exclusions[f"label_{label['status']}"] += 1
            continue
        if label["target_version"] != spec["target_version"] or not pit_availability("label_event", label, cutoff)[0]:
            row_exclusions["label_not_matured_by_cutoff"] += 1
            continue
        mature += 1
        if label["direction"] not in {"up", "down"}:
            row_exclusions[f"label_{label['direction']}"] += 1
            continue
        directional += 1
        if preprocessing_blockers:
            row_exclusions["feature_preprocessing_contract_unsupported"] += 1
            continue
        snapshot = sample.get("forecast_snapshot")
        if not isinstance(snapshot, dict):
            row_exclusions["forecast_snapshot_missing"] += 1
            continue
        try:
            snapshot_ledger_created = datetime.fromisoformat(str(sample.get("snapshot_record_created_at", "")).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            row_exclusions["snapshot_ledger_time_missing_or_invalid"] += 1
            continue
        if (snapshot_ledger_created.tzinfo is None or snapshot_ledger_created > cutoff_dt
                or sample.get("snapshot_record_payload_sha256") != sha256_json(snapshot)):
            row_exclusions["snapshot_not_in_ledger_by_cutoff_or_hash_mismatch"] += 1
            continue
        try:
            snapshot = validate_record("forecast_snapshot", snapshot)
        except (ContractError, TypeError):
            row_exclusions["forecast_snapshot_invalid"] += 1
            continue
        artifact_error = forecast_snapshot_artifact_error(snapshot)
        if artifact_error is not None:
            row_exclusions[artifact_error] += 1
            continue
        snapshot_refs = snapshot["metadata"]["input_refs"]
        if sample.get("snapshot_input_refs") != snapshot_refs:
            row_exclusions["sample_snapshot_refs_do_not_match_frozen_snapshot"] += 1
            continue
        if label["snapshot_id"] != snapshot["snapshot_id"] or label["target_version"] != snapshot["target_version"]:
            row_exclusions["label_snapshot_or_target_mismatch"] += 1
            continue
        if snapshot["instrument_id"] != sample.get("instrument_id") or snapshot["anchor_at"] != sample.get("anchor_at"):
            row_exclusions["snapshot_identity_or_anchor_mismatch"] += 1
            continue
        try:
            snapshot_created = datetime.fromisoformat(snapshot["created_at"].replace("Z", "+00:00"))
        except (AttributeError, ValueError):
            row_exclusions["snapshot_creation_time_invalid"] += 1
            continue
        if snapshot_created.tzinfo is None or snapshot_created > cutoff_dt:
            row_exclusions["snapshot_created_after_training_cutoff"] += 1
            continue
        if not pit_availability("forecast_snapshot", snapshot, cutoff)[0]:
            row_exclusions["snapshot_not_available_by_cutoff"] += 1
            continue
        try:
            label_created_dt = datetime.fromisoformat(str(sample.get("label_record_created_at", "")).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            row_exclusions["label_ledger_time_missing_or_invalid"] += 1
            continue
        if (label_created_dt.tzinfo is None or label_created_dt > cutoff_dt
                or sample.get("label_record_payload_sha256") != sha256_json(label)):
            row_exclusions["label_not_in_ledger_by_cutoff_or_hash_mismatch"] += 1
            continue
        anchor_at = sample.get("anchor_at")
        observation_rows = sample.get("factor_observations")
        if not isinstance(anchor_at, str) or not isinstance(observation_rows, list):
            row_exclusions["feature_input_missing"] += 1
            continue
        by_factor: dict[str, list[dict[str, Any]]] = {}
        invalid_observation = False
        frozen_refs = snapshot_refs
        if not isinstance(frozen_refs, list):
            row_exclusions["snapshot_input_refs_missing"] += 1
            continue
        if sample.get("factor_observation_refs_incomplete") is True:
            row_exclusions["factor_observation_refs_incomplete"] += 1
            continue
        frozen_observation_refs = [
            (ref.get("record_id"), ref.get("revision"), ref.get("payload_sha256"))
            for ref in frozen_refs
            if isinstance(ref, dict) and ref.get("record_type") == "factor_observation"
        ]
        for raw_obs in observation_rows:
            if not isinstance(raw_obs, dict) or not isinstance(raw_obs.get("payload"), dict):
                row_exclusions["observation_ledger_reference_missing"] += 1
                invalid_observation = True
                break
            try:
                observation = validate_record("factor_observation", raw_obs["payload"])
            except (ContractError, TypeError):
                row_exclusions["observation_invalid"] += 1
                invalid_observation = True
                break
            try:
                observation_created = datetime.fromisoformat(str(raw_obs.get("created_at", "")).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                row_exclusions["observation_ledger_time_invalid"] += 1
                invalid_observation = True
                break
            observation_ref = (raw_obs.get("record_id"), raw_obs.get("revision"), raw_obs.get("payload_sha256"))
            if (observation_ref not in frozen_observation_refs
                    or raw_obs.get("record_id") != observation["observation_id"]
                    or raw_obs.get("revision") != observation["revision"]
                    or raw_obs.get("payload_sha256") != sha256_json(observation)
                    or observation_created.tzinfo is None or observation_created > cutoff_dt):
                row_exclusions["observation_not_frozen_or_available_by_cutoff"] += 1
                invalid_observation = True
                break
            if observation["factor_id"] in spec["feature_ids"]:
                by_factor.setdefault(observation["factor_id"], []).append(observation)
        if invalid_observation:
            continue
        values: list[float] = []
        input_hashes: list[str] = []
        for factor_id in spec["feature_ids"]:
            observations = by_factor.get(factor_id, [])
            if len(observations) != 1:
                row_exclusions["feature_missing_or_duplicate"] += 1
                invalid_observation = True
                break
            observation = observations[0]
            definition = definitions[factor_id]
            if observation["factor_version"] != definition["factor_version"] or observation["factor_status"] not in {"trial", "approved"}:
                row_exclusions["feature_version_or_status_mismatch"] += 1
                invalid_observation = True
                break
            if not _observation_transform_matches_definition(observation, definition):
                row_exclusions["feature_transform_version_mismatch"] += 1
                invalid_observation = True
                break
            if observation["instrument_id"] != sample.get("instrument_id") or observation["anchor_at"] != anchor_at:
                row_exclusions["feature_identity_or_anchor_mismatch"] += 1
                invalid_observation = True
                break
            if observation["availability"] != "available" or not pit_availability("factor_observation", observation, anchor_at)[0]:
                row_exclusions["feature_unavailable_at_anchor"] += 1
                invalid_observation = True
                break
            values.append(float(observation["value"]))
            input_hashes.append(sha256_json(observation))
        if invalid_observation:
            continue
        y = 1 if label["direction"] == "up" else 0
        rows.append((values, y, str(sample.get("sample_id", f"row-{requested}"))))
        used_hashes.append({"sample_id": rows[-1][2], "features_sha256": sha256_json(input_hashes), "label_sha256": sha256_json(label)})

    positive = sum(y for _, y, _ in rows)
    negative = len(rows) - positive
    denominator = {
        "requested_samples": requested, "mature_labels": mature,
        "directional_mature_labels": directional, "eligible_training_rows": len(rows),
        "up_labels": positive, "down_labels": negative,
        "excluded": dict(sorted(row_exclusions.items())),
        "factor_definitions_requested": definition_denominator,
        "factor_definition_excluded": dict(sorted(definition_rejections.items())),
        "preprocessing_contract_blockers": preprocessing_blockers,
    }
    if preprocessing_blockers:
        return {
            "status": "not_confirmed",
            "reason": "trial_feature_preprocessing_contract_unsupported",
            "denominator": denominator, "model_snapshot": None,
        }
    if len(rows) < minimum_samples or positive == 0 or negative == 0:
        return {"status": "not_confirmed", "reason": "training_sample_or_class_support_insufficient", "denominator": denominator, "model_snapshot": None}

    try:
        transformed_rows, feature_preprocessor = fit_feature_preprocessor(
            spec["feature_ids"], [row[0] for row in rows],
            normalization_spec=spec["normalization_spec"],
            interaction_spec=spec["interaction_spec"],
        )
    except (TypeError, ValueError, OverflowError) as exc:
        denominator["excluded"]["feature_preprocessing_execution_failed"] = len(rows)
        denominator["eligible_training_rows"] = 0
        denominator["up_labels"] = 0
        denominator["down_labels"] = 0
        return {
            "status": "not_confirmed",
            "reason": f"feature_preprocessing_execution_failed:{type(exc).__name__}",
            "denominator": denominator, "model_snapshot": None,
        }
    rows = [
        (transformed_rows[index], label, sample_id)
        for index, (_raw, label, sample_id) in enumerate(rows)
    ]
    positive = sum(y for _, y, _ in rows)
    negative = len(rows) - positive

    model_feature_ids = feature_preprocessor["transformed_feature_ids"]
    feature_count = len(model_feature_ids)
    weights = [0.0] * feature_count
    intercept = 0.0
    n = float(len(rows))
    for _ in range(iterations):
        gradient = [0.0] * feature_count
        intercept_gradient = 0.0
        for x, y, _sample_id in rows:
            linear_score = intercept + sum(w * value for w, value in zip(weights, x))
            if not math.isfinite(linear_score):
                return {
                    "status": "not_confirmed",
                    "reason": "training_numeric_nonfinite",
                    "denominator": denominator,
                    "model_snapshot": None,
                }
            p = _sigmoid(linear_score)
            error = p - y
            intercept_gradient += error
            for index, value in enumerate(x):
                gradient[index] += error * value
        intercept -= float(learning_rate) * intercept_gradient / n
        for index in range(feature_count):
            gradient[index] = gradient[index] / n + float(l2_lambda) * weights[index]
            weights[index] -= float(learning_rate) * gradient[index]
        if not math.isfinite(intercept) or any(not math.isfinite(weight) for weight in weights):
            return {
                "status": "not_confirmed",
                "reason": "training_numeric_nonfinite",
                "denominator": denominator,
                "model_snapshot": None,
            }
    trained_through = cutoff_dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    model = {
        "schema_version": 1, "revision": 1,
        "weight_snapshot_id": sha256_json({"trial_version_id": spec["trial_version_id"], "trial_spec_sha256": spec["spec_sha256"], "pipeline_code_sha256": pipeline_code_sha256, "training_input_sha256": sha256_json(used_hashes), "preprocessor_sha256": feature_preprocessor["preprocessor_sha256"], "created_at": created_at}),
        "factor_set_version": spec["factor_set_version"], "method_version": "logistic_l2_full_batch_v2",
        "trained_through": trained_through, "created_at": created_at,
        "weights": {**{feature_id: weights[index] for index, feature_id in enumerate(model_feature_ids)}, "__intercept__": intercept},
        "sample_count": len(rows), "training_input_sha256": sha256_json(used_hashes),
        "code_sha256": pipeline_code_sha256, "status": "trial",
        "metadata": {
            "trial_version_id": spec["trial_version_id"],
            "trial_spec_sha256": spec["spec_sha256"],
            "pipeline_code_sha256": pipeline_code_sha256,
            "factor_definitions_sha256": sha256_json([definitions[key] for key in sorted(definitions)]),
            "feature_preprocessor": feature_preprocessor,
            "feature_preprocessor_sha256": feature_preprocessor["preprocessor_sha256"],
            "preprocessing_contract_sha256": sha256_json({
                "transform_spec": spec["transform_spec"],
                "missing_spec": spec["missing_spec"],
                "normalization_spec": spec["normalization_spec"],
                "interaction_spec": spec["interaction_spec"],
                "factor_preprocessing": {
                    key: {
                        "calculation": definitions[key]["calculation"],
                        "missing_policy": definitions[key]["missing_policy"],
                        "normalization": definitions[key]["normalization"],
                        "interaction_terms": definitions[key]["interaction_terms"],
                    }
                    for key in sorted(definitions)
                },
            }),
            "target_version": spec["target_version"],
            "calibration_status": "unknown", "probability_status": "uncalibrated",
            "candidate_direction_rule": direction_rule,
            "formal_score_mapping": registration.get("formal_score_mapping"),
            "direction_threshold": direction_rule["threshold"], "denominator": denominator,
        },
    }
    model = validate_record("factor_weight_snapshot", model)
    return {"status": "candidate", "reason": "research_only_uncalibrated_preregistered_direction_rule", "denominator": denominator, "model_snapshot": model}
