"""Pre-registration and fail-closed gates for isolated forward trials."""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
import hashlib
import math
from typing import Any

from .contracts import ContractError, _parse_time, canonical_json, sha256_json, trial_spec_digest, validate_record


REQUIRED_BASELINES = {"B0", "B1", "B2"}
REQUIRED_COVERAGE_KEYS = {"full_slot", "mature_label"}
_CANDIDATE_METRIC_FIELDS = (
    "slot_count", "mature_label_slots", "nonzero_mature_label_slots", "flat_label_slots",
    "immature_label_slots", "unknown_label_slots", "missing_label_slots", "invalid_label_slots", "label_conflict_slots",
    "direction_calls", "direction_calls_on_mature_labels", "direction_calls_on_nonzero_mature_labels",
    "up_to_down", "down_to_up", "correct_up", "correct_down", "reverse_denominator",
    "reverse_rate", "full_slot_coverage", "mature_label_coverage",
)


def _aware(value: Any, field: str) -> datetime:
    parsed = _parse_time(value, field)
    if not isinstance(parsed, datetime):
        raise ValueError(f"{field}_must_be_timestamp")
    return parsed


def _ratio(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or not 0.0 <= float(value) <= 1.0:
        raise ValueError(f"{field}_must_be_between_zero_and_one")
    return float(value)


def validate_candidate_direction_rule(value: Any) -> dict[str, Any]:
    """Validate the explicit, versioned rule used only for candidate direction."""
    if not isinstance(value, dict) or set(value) != {"rule_id", "version", "threshold", "tie_policy"}:
        raise ValueError("candidate_direction_rule_schema_invalid")
    if value.get("rule_id") != "raw_logit_threshold_v1":
        raise ValueError("candidate_direction_rule_id_unsupported")
    version = value.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("candidate_direction_rule_version_required")
    threshold = value.get("threshold")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(float(threshold)):
        raise ValueError("candidate_direction_rule_threshold_must_be_finite")
    if value.get("tie_policy") != "abstain":
        raise ValueError("candidate_direction_rule_tie_policy_unsupported")
    return {
        "rule_id": "raw_logit_threshold_v1", "version": version.strip(),
        "threshold": float(threshold), "tie_policy": "abstain",
    }


def _candidate_metrics_binding(summary: Any) -> dict[str, Any] | None:
    """Canonical metrics that an independent signed result must attest to."""
    if not isinstance(summary, dict):
        return None
    methods = summary.get("methods")
    if not isinstance(methods, dict) or not isinstance(methods.get("candidate"), dict) or not isinstance(methods.get("B2"), dict):
        return None
    candidate = methods["candidate"]
    baseline = methods["B2"]
    binding: dict[str, Any] = {"candidate": {}, "B2_coverage": {}}
    for field in _CANDIDATE_METRIC_FIELDS:
        value = candidate.get(field)
        if field in {"reverse_rate", "full_slot_coverage", "mature_label_coverage"}:
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value))):
                return None
        elif isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        binding["candidate"][field] = value
    for field in ("full_slot_coverage", "mature_label_coverage"):
        value = baseline.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or not 0.0 <= float(value) <= 1.0:
            return None
        binding["B2_coverage"][field] = value

    slot_count = candidate["slot_count"]
    mature = candidate["mature_label_slots"]
    nonzero = candidate["nonzero_mature_label_slots"]
    direction_calls = candidate["direction_calls"]
    mature_calls = candidate["direction_calls_on_mature_labels"]
    nonzero_calls = candidate["direction_calls_on_nonzero_mature_labels"]
    reverse_denominator = candidate["reverse_denominator"]
    reversals = candidate["up_to_down"] + candidate["down_to_up"]
    scored = reversals + candidate["correct_up"] + candidate["correct_down"]
    if (slot_count != summary.get("slot_count") or not 0 <= nonzero <= mature <= slot_count
            or not 0 <= nonzero_calls <= mature_calls <= direction_calls <= slot_count
            or reverse_denominator != scored or reverse_denominator != nonzero_calls):
        return None
    label_counts = summary.get("label_counts")
    if not isinstance(label_counts, dict):
        return None
    expected_labels = {
        "mature_label_slots": mature,
        "nonzero_mature_label_slots": nonzero,
        "flat_label_slots": candidate["flat_label_slots"],
        "immature_label_slots": candidate["immature_label_slots"],
        "unknown_label_slots": candidate["unknown_label_slots"],
        "missing_label_slots": candidate["missing_label_slots"],
        "invalid_label_slots": candidate["invalid_label_slots"],
        "label_conflict_slots": candidate["label_conflict_slots"],
    }
    if any(label_counts.get(field, 0) != count for field, count in expected_labels.items()):
        return None
    if candidate["flat_label_slots"] + nonzero != mature:
        return None
    expected_full_coverage = direction_calls / slot_count if slot_count else 0.0
    expected_mature_coverage = mature_calls / mature if mature else None
    expected_reverse_rate = reversals / reverse_denominator if reverse_denominator else None
    for field, expected in (
        ("full_slot_coverage", expected_full_coverage),
        ("mature_label_coverage", expected_mature_coverage),
        ("reverse_rate", expected_reverse_rate),
    ):
        actual = candidate[field]
        if expected is None:
            if actual is not None:
                return None
        elif actual is None or not math.isclose(float(actual), expected, rel_tol=0.0, abs_tol=1e-12):
            return None
    return binding


def validate_preregistration(metadata: Any, *, frozen_at: str, fit_data_cutoff: str) -> dict[str, Any]:
    """Validate the values that must be fixed before an OOS window is opened."""
    if not isinstance(metadata, dict) or not isinstance(metadata.get("preregistration"), dict):
        raise ValueError("preregistration_manifest_required")
    registration = dict(metadata["preregistration"])
    required = {
        "protocol_id", "protocol_version", "registered_at", "evaluation_start", "evaluation_end",
        "evaluation_anchors", "diagnostic_only_ranges", "source_lock_sha256", "embedding_model_sha256", "index_snapshot_sha256",
        "candidate_code_sha256", "method_versions", "label_version", "universe_policy", "coverage_floors",
        "maximum_reverse_rate_upper_bound", "abstention_policy", "statistical_method",
        "candidate_direction_rule",
    }
    missing = sorted(required - registration.keys())
    if missing:
        raise ValueError("preregistration_fields_missing:" + ",".join(missing))
    if not isinstance(registration["protocol_id"], str) or not registration["protocol_id"].strip():
        raise ValueError("protocol_id_required")
    if not isinstance(registration["protocol_version"], str) or not registration["protocol_version"].strip():
        raise ValueError("protocol_version_required")
    registered = _aware(registration["registered_at"], "registered_at")
    frozen = _aware(frozen_at, "frozen_at")
    cutoff = _aware(fit_data_cutoff, "fit_data_cutoff")
    start = _aware(registration["evaluation_start"], "evaluation_start")
    end = _aware(registration["evaluation_end"], "evaluation_end")
    if registered != frozen:
        raise ValueError("registration_time_must_equal_freeze_time")
    if not frozen <= cutoff < start <= end:
        raise ValueError("required_order_is_freeze_then_fit_cutoff_then_forward_evaluation")
    anchors = registration["evaluation_anchors"]
    if not isinstance(anchors, list) or not anchors:
        raise ValueError("forward_evaluation_anchor_schedule_required")
    parsed_anchors = [_aware(value, f"evaluation_anchors.{index}") for index, value in enumerate(anchors)]
    if parsed_anchors != sorted(set(parsed_anchors)):
        raise ValueError("evaluation_anchors_must_be_unique_and_chronological")
    if any(anchor < start or anchor > end for anchor in parsed_anchors):
        raise ValueError("evaluation_anchor_outside_preregistered_window")
    if registration["label_version"] != "next_3_valid_stock_bars_v1":
        raise ValueError("unsupported_label_version")
    registration["candidate_direction_rule"] = validate_candidate_direction_rule(registration["candidate_direction_rule"])
    if "formal_score_mapping" in registration:
        from analysis.formal_factor_mapping import validate_score_mapping
        registration["formal_score_mapping"] = validate_score_mapping(registration["formal_score_mapping"])
        if registration["formal_score_mapping"]["center"] != registration["candidate_direction_rule"]["threshold"]:
            raise ValueError("formal_score_mapping_direction_center_mismatch")
    for field in ("source_lock_sha256", "embedding_model_sha256", "index_snapshot_sha256", "candidate_code_sha256"):
        value = registration[field]
        if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
            raise ValueError(f"{field}_must_be_sha256")
    method_versions = registration["method_versions"]
    if (not isinstance(method_versions, dict)
            or set(method_versions) != {"B0", "B1", "B2", "candidate"}
            or any(not isinstance(version, str) or not version.strip() for version in method_versions.values())):
        raise ValueError("frozen_method_versions_must_bind_B0_B1_B2_and_candidate")
    universe = registration["universe_policy"]
    if not isinstance(universe, dict) or universe.get("sample_size") != 1000 or universe.get("selection") != "sha256_rank_asof" or universe.get("shortfall") != "fail_no_top_up":
        raise ValueError("universe_policy_must_preserve_frozen_1000_slot_rule")
    floors = registration["coverage_floors"]
    if not isinstance(floors, dict) or REQUIRED_COVERAGE_KEYS - floors.keys():
        raise ValueError("both_full_and_mature_coverage_floors_required")
    registration["coverage_floors"] = {key: _ratio(floors[key], f"coverage_floors.{key}") for key in sorted(REQUIRED_COVERAGE_KEYS)}
    registration["maximum_reverse_rate_upper_bound"] = _ratio(registration["maximum_reverse_rate_upper_bound"], "maximum_reverse_rate_upper_bound")
    abstention = registration["abstention_policy"]
    if not isinstance(abstention, dict) or not abstention.get("version") or not isinstance(abstention.get("rules"), list) or not abstention["rules"]:
        raise ValueError("versioned_abstention_rules_required")
    method = registration["statistical_method"]
    if not isinstance(method, dict) or not all(isinstance(method.get(field), str) and method[field] for field in ("method_id", "version", "review_status")):
        raise ValueError("versioned_statistical_method_required")
    if method["review_status"] not in {"pending_review", "approved", "rejected"}:
        raise ValueError("invalid_statistical_method_review_status")
    if method["review_status"] == "approved":
        for field in ("method_spec_sha256", "implementation_sha256", "review_evidence_sha256"):
            digest = method.get(field)
            if not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                raise ValueError(f"approved_statistical_method_requires_{field}")
        key_digest = method.get("review_public_key_sha256")
        if not isinstance(key_digest, str) or len(key_digest) != 64 or any(char not in "0123456789abcdef" for char in key_digest):
            raise ValueError("approved_statistical_method_requires_pinned_ed25519_key_hash")
    diagnostic_ranges = registration["diagnostic_only_ranges"]
    if not isinstance(diagnostic_ranges, list):
        raise ValueError("diagnostic_only_ranges_must_be_a_list")
    for index, item in enumerate(diagnostic_ranges):
        if not isinstance(item, dict) or not isinstance(item.get("start"), str) or not isinstance(item.get("end"), str):
            raise ValueError(f"diagnostic_range_{index}_invalid")
        range_start, range_end = _aware(item["start"], f"diagnostic_ranges.{index}.start"), _aware(item["end"], f"diagnostic_ranges.{index}.end")
        if range_start > range_end:
            raise ValueError(f"diagnostic_range_{index}_reversed")
        if max(start, range_start) <= min(end, range_end):
            raise ValueError("forward_evaluation_overlaps_diagnostic_only_range")
        if any(range_start <= anchor <= range_end for anchor in parsed_anchors):
            raise ValueError("forward_evaluation_anchor_overlaps_diagnostic_only_range")
    return registration


def freeze_trial_spec(draft: dict[str, Any], *, frozen_at: str) -> dict[str, Any]:
    """Freeze a complete draft exactly once; any later change is a new version."""
    if not isinstance(draft, dict):
        raise ValueError("trial_draft_must_be_object")
    if draft.get("status") != "draft" or draft.get("frozen_at") is not None:
        raise ValueError("only_unfrozen_draft_can_be_frozen")
    candidate = dict(draft)
    candidate["status"] = "frozen"
    candidate["frozen_at"] = frozen_at
    metadata = candidate.get("metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("preregistration"), dict):
        metadata = dict(metadata)
        preregistration = dict(metadata["preregistration"])
        preregistration["registered_at"] = frozen_at
        metadata["preregistration"] = preregistration
        candidate["metadata"] = metadata
    validate_preregistration(candidate.get("metadata"), frozen_at=frozen_at, fit_data_cutoff=candidate.get("fit_data_cutoff"))
    if candidate.get("pipeline_code_sha256") != candidate["metadata"]["preregistration"]["candidate_code_sha256"]:
        raise ValueError("candidate_code_hash_must_match_frozen_pipeline_code_hash")
    candidate["spec_sha256"] = "0" * 64
    candidate["spec_sha256"] = trial_spec_digest(candidate)
    return validate_record("trial_spec", candidate)


def evaluate_frozen_gate(
    trial_spec: dict[str, Any] | None,
    report: dict[str, Any],
    *,
    inference_artifact: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return not_confirmed unless frozen design and reviewed inference agree.

    This gate never computes an inferential bound. It only accepts a separately
    reviewed, versioned inference artifact tied to the immutable trial and the
    exact roster/report hashes; descriptive report values alone cannot pass.
    """
    blockers = []
    if not isinstance(trial_spec, dict):
        return {"status": "not_confirmed", "blockers": ["frozen_trial_spec_missing"]}
    try:
        spec = validate_record("trial_spec", trial_spec)
        registration = validate_preregistration(spec.get("metadata"), frozen_at=spec["frozen_at"], fit_data_cutoff=spec["fit_data_cutoff"])
    except (ContractError, TypeError, ValueError) as exc:
        return {"status": "not_confirmed", "blockers": [f"trial_spec_invalid:{type(exc).__name__}"]}
    if spec["status"] != "frozen":
        blockers.append("trial_spec_not_frozen")
    if spec.get("pipeline_code_sha256") != registration["candidate_code_sha256"]:
        blockers.append("frozen_candidate_code_hash_mismatch")
    if not isinstance(report, dict) or not isinstance(report.get("summary"), dict):
        blockers.append("paired_descriptive_report_missing")
        summary = {}
    else:
        summary = report["summary"]
        if summary.get("status") != "descriptive_only":
            blockers.append("paired_report_status_not_descriptive")
        common_input_mismatches = summary.get("common_input_mismatches")
        if not isinstance(common_input_mismatches, list):
            blockers.append("common_market_input_audit_missing")
        elif common_input_mismatches:
            blockers.append("common_market_input_mismatch")
        evaluation_record = report.get("evaluation_record") if isinstance(report.get("evaluation_record"), dict) else {}
        evaluation_metadata = evaluation_record.get("metadata") if isinstance(evaluation_record.get("metadata"), dict) else {}
        if evaluation_metadata.get("historical_diagnostic") is True:
            blockers.append("historical_diagnostic_cannot_pass_frozen_gate")
        if summary.get("roster_count") != len(registration["evaluation_anchors"]):
            blockers.append("complete_preregistered_roster_schedule_missing")
        if summary.get("expected_roster_count") != len(registration["evaluation_anchors"]):
            blockers.append("evaluation_schedule_denominator_mismatch")
        evaluation_record = report.get("evaluation_record") if isinstance(report.get("evaluation_record"), dict) else {}
        if evaluation_record.get("method_versions") != registration["method_versions"]:
            blockers.append("evaluation_method_versions_differ_from_preregistration")
        manifest = report.get("source_manifest") if isinstance(report.get("source_manifest"), dict) else None
        manifest_hash = report.get("source_manifest_sha256")
        try:
            manifest_hash_valid = (manifest is not None and isinstance(manifest_hash, str)
                                   and sha256_json(manifest) == manifest_hash
                                   and summary.get("source_manifest_sha256") == manifest_hash)
        except (ContractError, TypeError, ValueError):
            manifest_hash_valid = False
        if not manifest_hash_valid:
            blockers.append("evaluation_source_manifest_hash_mismatch")
        else:
            trial_ref = manifest.get("trial")
            if (
                not isinstance(trial_ref, dict)
                or trial_ref.get("record_type") != "trial_spec"
                or trial_ref.get("record_id") != spec["trial_version_id"]
                or trial_ref.get("spec_sha256") != spec["spec_sha256"]
            ):
                blockers.append("evaluation_trial_manifest_binding_mismatch")
            rosters = manifest.get("rosters")
            if (not isinstance(rosters, list) or any(not isinstance(item, dict) for item in rosters)
                    or any(not isinstance(item.get("roster_id"), str) or not item.get("roster_id")
                           or not isinstance(item.get("roster_sha256"), str) or len(item["roster_sha256"]) != 64
                           or any(char not in "0123456789abcdef" for char in item["roster_sha256"])
                           or not isinstance(item.get("anchor_at"), str) for item in rosters)):
                blockers.append("evaluation_roster_manifest_invalid")
            else:
                roster_ids = [item.get("roster_id") for item in rosters]
                try:
                    roster_anchors = [_aware(item["anchor_at"], "roster_manifest.anchor_at") for item in rosters]
                    expected_anchors = [_aware(item, "evaluation_anchors") for item in registration["evaluation_anchors"]]
                    roster_binding_valid = (
                        len(roster_ids) == len(set(roster_ids))
                        and len(roster_anchors) == len(set(roster_anchors))
                        and set(roster_anchors) == set(expected_anchors)
                        and sha256_json(rosters) == summary.get("source_lock_sha256")
                        and len(rosters) == len(registration["evaluation_anchors"])
                    )
                except (ContractError, TypeError, ValueError):
                    roster_binding_valid = False
                if not roster_binding_valid:
                    blockers.append("evaluation_roster_lock_or_schedule_mismatch")
        paired_rows = report.get("paired_rows")
        report_record = report.get("evaluation_record") if isinstance(report.get("evaluation_record"), dict) else {}
        try:
            report_binding_valid = (
                isinstance(paired_rows, list)
                and report_record.get("report_sha256") == sha256_json({"summary": summary, "paired_rows": paired_rows})
                and report_record.get("slot_count") == summary.get("slot_count")
                and report_record.get("slot_roster_sha256") == summary.get("source_lock_sha256")
                and report_record.get("trial_version_id") == spec.get("trial_version_id")
            )
        except (ContractError, TypeError, ValueError):
            report_binding_valid = False
        if not report_binding_valid:
            blockers.append("evaluation_report_record_binding_mismatch")
        if (isinstance(summary.get("slot_count"), bool)
                or not isinstance(summary.get("slot_count"), int)
                or summary.get("slot_count") != len(registration["evaluation_anchors"]) * 1000):
            blockers.append("evaluation_slot_denominator_mismatch")
    metrics = summary.get("methods", {}) if isinstance(summary.get("methods"), dict) else {}
    candidate = metrics.get("candidate", {}) if isinstance(metrics.get("candidate"), dict) else {}
    baseline = metrics.get("B2", {}) if isinstance(metrics.get("B2"), dict) else {}
    candidate_binding = _candidate_metrics_binding(summary)
    if candidate_binding is None:
        blockers.append("candidate_metric_denominators_or_counts_inconsistent")
    else:
        if candidate["mature_label_slots"] == 0:
            blockers.append("no_mature_direction_labels")
        if candidate["nonzero_mature_label_slots"] == 0 or candidate["reverse_denominator"] == 0:
            blockers.append("no_mature_nonzero_direction_evaluation")

    if registration["statistical_method"]["review_status"] != "approved":
        blockers.append("statistical_method_not_independently_reviewed")
    if not isinstance(inference_artifact, dict):
        blockers.append("reviewed_inference_artifact_missing")
    else:
        artifact = inference_artifact
        if artifact.get("review_status") != "approved":
            blockers.append("inference_artifact_not_reviewed")
        reviewer = artifact.get("reviewer_ref")
        if not isinstance(reviewer, str) or not reviewer.strip():
            blockers.append("inference_artifact_reviewer_missing")
        evidence_hash = artifact.get("review_evidence_sha256")
        if not isinstance(evidence_hash, str) or len(evidence_hash) != 64 or any(char not in "0123456789abcdef" for char in evidence_hash):
            blockers.append("inference_artifact_review_evidence_missing")
        if not _verify_inference_artifact_signature(artifact, registration["statistical_method"].get("review_public_key_sha256")):
            blockers.append("inference_artifact_signature_invalid_or_key_unpinned")
        try:
            reviewed_at = _aware(artifact.get("reviewed_at"), "inference_artifact.reviewed_at")
            report_record = report.get("evaluation_record") if isinstance(report, dict) else None
            evaluated_at = _aware(report_record.get("created_at"), "evaluation_record.created_at") if isinstance(report_record, dict) else None
            if evaluated_at is None or reviewed_at < evaluated_at:
                blockers.append("inference_artifact_review_must_follow_evaluation")
        except (ContractError, TypeError, ValueError):
            blockers.append("inference_artifact_review_time_invalid")
        expected = {
            "trial_spec_sha256": spec["spec_sha256"],
            "roster_sha256": summary.get("source_lock_sha256"),
            "report_sha256": report.get("evaluation_record", {}).get("report_sha256") if isinstance(report.get("evaluation_record"), dict) else None,
            "method_id": registration["statistical_method"]["method_id"],
            "method_version": registration["statistical_method"]["version"],
            "method_spec_sha256": registration["statistical_method"].get("method_spec_sha256"),
            "method_implementation_sha256": registration["statistical_method"].get("implementation_sha256"),
        }
        if any(artifact.get(key) != value for key, value in expected.items()):
            blockers.append("inference_artifact_binding_mismatch")
        expected_metric_hash = sha256_json(candidate_binding) if candidate_binding is not None else None
        metric_hash = artifact.get("candidate_metrics_sha256")
        if (not isinstance(metric_hash, str) or len(metric_hash) != 64
                or any(char not in "0123456789abcdef" for char in metric_hash)
                or expected_metric_hash is None or metric_hash != expected_metric_hash):
            blockers.append("inference_artifact_candidate_metrics_binding_mismatch")
        if artifact.get("zero_event_validation") != "passed" or artifact.get("dependence_assumptions_reviewed") is not True:
            blockers.append("sparse_zero_or_dependence_validation_missing")
        bounds = artifact.get("direction_rate_upper_bounds")
        if not isinstance(bounds, dict) or {"overall", "up", "down"} - bounds.keys():
            blockers.append("direction_rate_upper_bounds_missing")
        else:
            for rate_name in ("overall", "up", "down"):
                bound = bounds.get(rate_name)
                if (isinstance(bound, bool) or not isinstance(bound, (int, float))
                        or not math.isfinite(float(bound)) or not 0.0 <= float(bound) <= 1.0):
                    blockers.append(f"{rate_name}_reverse_rate_upper_bound_invalid")
                elif float(bound) >= registration["maximum_reverse_rate_upper_bound"]:
                    blockers.append(f"{rate_name}_reverse_rate_upper_bound_not_below_registered_limit")
        # Keep the legacy field as an explicit compatibility check, but it
        # cannot substitute for the three separately registered rate claims.
        overall_bound = bounds.get("overall") if isinstance(bounds, dict) else None
        legacy_bound = artifact.get("reverse_rate_upper_bound")
        if (isinstance(legacy_bound, bool) or not isinstance(legacy_bound, (int, float))
                or not math.isfinite(float(legacy_bound)) or not 0.0 <= float(legacy_bound) <= 1.0):
            blockers.append("reverse_rate_upper_bound_missing")
        elif isinstance(overall_bound, (int, float)) and not isinstance(overall_bound, bool) and not math.isclose(
            float(legacy_bound), float(overall_bound), rel_tol=0.0, abs_tol=1e-12,
        ):
            blockers.append("overall_reverse_rate_upper_bound_alias_mismatch")
    for key, metric_key in (("full_slot", "full_slot_coverage"), ("mature_label", "mature_label_coverage")):
        cand_value, b2_value = candidate.get(metric_key), baseline.get(metric_key)
        if isinstance(cand_value, bool) or not isinstance(cand_value, (int, float)) or isinstance(b2_value, bool) or not isinstance(b2_value, (int, float)):
            blockers.append(f"{key}_coverage_missing")
            continue
        if cand_value < b2_value:
            blockers.append(f"{key}_coverage_below_B2")
        if cand_value < registration["coverage_floors"][key]:
            blockers.append(f"{key}_coverage_below_registered_floor")
    return {
        "status": "not_confirmed" if blockers else "candidate_passed_frozen_gate",
        "blockers": sorted(set(blockers)),
        "trial_version_id": spec["trial_version_id"],
        "trial_spec_sha256": spec["spec_sha256"],
        "formal_recommendation_enabled": False,
        "note": "A passing research gate still requires a separate product approval before integration into the formal chain.",
    }


def _verify_inference_artifact_signature(artifact: dict[str, Any], pinned_key_sha256: Any) -> bool:
    """Verify an Ed25519 attestation; absent dependency/key/signature fails closed."""
    if not isinstance(pinned_key_sha256, str) or len(pinned_key_sha256) != 64:
        return False
    public_key_pem = artifact.get("reviewer_public_key_pem")
    signature_b64 = artifact.get("reviewer_signature_base64")
    if not isinstance(public_key_pem, str) or not isinstance(signature_b64, str):
        return False
    key_bytes = public_key_pem.encode("ascii", errors="ignore")
    if hashlib.sha256(key_bytes).hexdigest() != pinned_key_sha256:
        return False
    try:
        signature = base64.b64decode(signature_b64, validate=True)
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        key = serialization.load_pem_public_key(key_bytes)
        if not isinstance(key, Ed25519PublicKey):
            return False
        body = {name: value for name, value in artifact.items() if name != "reviewer_signature_base64"}
        key.verify(signature, canonical_json(body).encode("utf-8"))
        return True
    except (ImportError, ValueError, TypeError, binascii.Error):
        return False
    except Exception:
        return False
