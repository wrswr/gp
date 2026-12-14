"""Versioned, explicitly frozen mapping into the existing review score."""
from __future__ import annotations

import math
import hashlib
import json
from typing import Any


def validate_score_mapping(value: Any) -> dict:
    fields = {"rule_id", "version", "baseline_score_contract", "slope", "center", "max_abs_delta"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("formal_score_mapping_schema_invalid")
    if value["rule_id"] != "bounded_logit_delta_v1":
        raise ValueError("formal_score_mapping_rule_unsupported")
    for key in ("version", "baseline_score_contract"):
        if not isinstance(value[key], str) or not value[key].strip():
            raise ValueError("formal_score_mapping_version_required")
    for key in ("slope", "center", "max_abs_delta"):
        if isinstance(value[key], bool) or not isinstance(value[key], (int, float)) or not math.isfinite(value[key]):
            raise ValueError("formal_score_mapping_number_invalid")
    if value["slope"] <= 0 or not 0 < value["max_abs_delta"] <= 100:
        raise ValueError("formal_score_mapping_bounds_invalid")
    return dict(value)


def apply_released_factor(assessment: dict, archive: dict, release: dict, *, code: str) -> dict:
    """Apply only an approved exact model's archived output; no default coefficients."""
    result = dict(assessment)
    context = dict(release)
    context["formal_scoring_applied"] = False
    result["formal_factor_release"] = context
    if release.get("status") != "ready":
        return result
    try:
        rule = validate_score_mapping(release.get("score_mapping"))
        if assessment.get("score_contract_version") != rule["baseline_score_contract"]:
            raise ValueError("formal_score_contract_mismatch")
        baseline = assessment.get("score")
        if (assessment.get("score_status") != "full" or isinstance(baseline, bool)
                or not isinstance(baseline, (int, float)) or not math.isfinite(baseline) or not 0 <= baseline <= 100):
            raise ValueError("formal_baseline_score_unavailable")
        if archive.get("status") != "saved" or archive.get("output_status") not in {"up", "down", "abstain"}:
            raise ValueError("formal_candidate_archive_unverified")
        if not code or archive.get("code") != code:
            raise ValueError("formal_candidate_security_mismatch")
        score = archive.get("factor_model_score")
        if (not isinstance(score, dict) or score.get("status") != "candidate_score_only"
                or score.get("model_snapshot_id") != release.get("model_snapshot_id")
                or not release.get("model_payload_sha256")
                or score.get("model_ledger_payload_sha256") != release["model_payload_sha256"]):
            raise ValueError("formal_candidate_model_binding_mismatch")
        if score.get("direction_rule", {}).get("threshold") != rule["center"]:
            raise ValueError("formal_candidate_direction_rule_mismatch")
        raw = score.get("raw_score")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            raise ValueError("formal_candidate_score_nonfinite")
        delta = rule["slope"] * (raw - rule["center"])
        if not math.isfinite(delta):
            raise ValueError("formal_score_delta_nonfinite")
        delta = max(-rule["max_abs_delta"], min(rule["max_abs_delta"], delta))
        adjusted = max(0.0, min(100.0, baseline + delta))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        context.update(status="blocked", reason=str(exc), display_note="获批因子本次未应用，原因 " + str(exc))
        return result
    result["score"] = adjusted
    identity = {"baseline_cohort": assessment.get("comparable_cohort_id"),
                "release_revision": release.get("revision"), "model_snapshot_id": release.get("model_snapshot_id"),
                "score_mapping": rule}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    result["comparable_cohort_id"] = digest
    result["score_contract_version"] = rule["baseline_score_contract"] + "+approved-factor:" + digest

    context.update(formal_scoring_applied=True, baseline_score=baseline,
                   applied_delta=adjusted - baseline, adjusted_score=adjusted,
                   forecast_snapshot_id=archive.get("snapshot_id"),
                   forecast_payload_sha256=archive.get("payload_sha256"),
                   display_note="本次研判已应用获批因子版本，保留原分和修正记录。")
    return result
