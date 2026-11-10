"""Fail-closed W8 decision review for the paired research trial.

The result is a signed-research decision envelope only.  It never updates a
production registry, score, recommendation, probability, or trading route.
Missing evidence stays ``insufficient`` with explicit reasons and preserved
denominators.
"""
from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any

from research.knowledge_graph.contracts import sha256_json


SCHEMA_VERSION = "paired-research-decision-v1"
VALID_PROTOCOL = {"complete", "blocked_spec"}
VALID_DATA = {"ready", "partial", "blocked_data", "blocked_permission"}
VALID_SAMPLE = {"paired_complete", "immature", "blocked_sample"}
VALID_DESCRIPTIVE = {"available", "unavailable"}
VALID_INFERENCE = {"exploratory_only", "pending_review", "not_confirmed", "inference_ambiguous", "passed", "failed"}
VALID_BUSINESS = {"pending", "passed", "failed"}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def build_paired_decision_review(
    *,
    protocol_status: str,
    data_status: str,
    sample_status: str,
    descriptive_status: str,
    inference_status: str,
    business_status: str,
    requested_n: int,
    paired_n: int,
    mature_n: int,
    coverage: float | None,
    min_coverage: float,
    independent_review: Mapping[str, Any] | None = None,
    business_evidence: Mapping[str, Any] | None = None,
    model_increment: Mapping[str, Any] | None = None,
    market_state_breakdown: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a deterministic pass/fail/insufficient W8 research decision."""
    reasons: list[str] = []
    statuses = {
        "protocol_status": (protocol_status, VALID_PROTOCOL),
        "data_status": (data_status, VALID_DATA),
        "sample_status": (sample_status, VALID_SAMPLE),
        "descriptive_status": (descriptive_status, VALID_DESCRIPTIVE),
        "inference_status": (inference_status, VALID_INFERENCE),
        "business_status": (business_status, VALID_BUSINESS),
    }
    for field, (value, allowed) in statuses.items():
        if value not in allowed:
            reasons.append(f"{field}_invalid")
    counts = {"requested_n": requested_n, "paired_n": paired_n, "mature_n": mature_n}
    for field, value in counts.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            reasons.append(f"{field}_invalid")
    if (isinstance(requested_n, int) and not isinstance(requested_n, bool)
            and isinstance(paired_n, int) and not isinstance(paired_n, bool)
            and isinstance(mature_n, int) and not isinstance(mature_n, bool)):
        if paired_n > requested_n:
            reasons.append("paired_denominator_exceeds_requested")
        if mature_n > paired_n:
            reasons.append("mature_denominator_exceeds_paired")
    coverage_value = _number(coverage)
    min_coverage_value = _number(min_coverage)
    if coverage_value is None or not 0.0 <= coverage_value <= 1.0:
        reasons.append("coverage_invalid")
    if min_coverage_value is None or not 0.0 <= min_coverage_value <= 1.0:
        reasons.append("min_coverage_invalid")
    elif coverage_value is not None and coverage_value < min_coverage_value:
        reasons.append("coverage_below_preregistered_minimum")

    review = dict(independent_review) if isinstance(independent_review, Mapping) else {}
    business = dict(business_evidence) if isinstance(business_evidence, Mapping) else {}
    if review.get("status") != "approved":
        reasons.append("independent_statistical_review_missing")
    if not review.get("signature_ref"):
        reasons.append("decision_signature_missing")
    if not business.get("evidence_ref") or business.get("status") != "approved":
        reasons.append("business_effect_evidence_missing")
    if not isinstance(model_increment, Mapping):
        reasons.append("model_increment_missing")
    if not isinstance(market_state_breakdown, Mapping):
        reasons.append("market_state_breakdown_missing")
    if mature_n == 0:
        reasons.append("mature_label_denominator_zero")
    if data_status != "ready":
        reasons.append("data_not_ready")
    if sample_status != "paired_complete":
        reasons.append("paired_sample_not_complete")
    if descriptive_status != "available":
        reasons.append("descriptive_result_unavailable")
    if inference_status != "passed":
        reasons.append("inference_not_passed")
    if business_status != "passed":
        reasons.append("business_status_not_passed")

    hard_fail = any(
        reason in {"protocol_status_invalid", "data_status_invalid", "sample_status_invalid", "descriptive_status_invalid", "inference_status_invalid", "business_status_invalid", "coverage_invalid", "min_coverage_invalid", "paired_denominator_exceeds_requested", "mature_denominator_exceeds_paired"}
        for reason in reasons
    ) or protocol_status == "blocked_spec" or inference_status == "failed" or business_status == "failed"
    if hard_fail:
        decision = "fail"
    elif reasons:
        decision = "insufficient"
    else:
        decision = "pass"

    envelope = {
        "schema_version": SCHEMA_VERSION,
        "decision": decision,
        "protocol_status": protocol_status,
        "data_status": data_status,
        "sample_status": sample_status,
        "descriptive_status": descriptive_status,
        "inference_status": inference_status,
        "business_status": business_status,
        "counts": counts,
        "coverage": coverage_value,
        "min_coverage": min_coverage_value,
        "reason_codes": sorted(set(reasons)),
        "independent_review": review,
        "business_evidence": business,
        "model_increment": dict(model_increment) if isinstance(model_increment, Mapping) else None,
        "market_state_breakdown": dict(market_state_breakdown) if isinstance(market_state_breakdown, Mapping) else None,
        "production_status": "research_only",
        "production_update_allowed": False,
        "signed_research_decision": decision in {"pass", "fail"} and bool(review.get("signature_ref")),
    }
    envelope["decision_sha256"] = sha256_json(envelope)
    return envelope


__all__ = ["SCHEMA_VERSION", "build_paired_decision_review"]
