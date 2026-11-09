"""Candidate finite-sample bounds for preregistered direction trials.

This module is deliberately not an approval mechanism. Its block-independence
assumption requires independent statistical review before the result can be
used by the frozen trial gate.
"""
from __future__ import annotations

import math
import hashlib
from pathlib import Path
from typing import Any

from .contracts import sha256_json


METHOD_ID = "independent_anchor_block_hoeffding_ratio_ucb"
METHOD_VERSION = "1"
BLOCK_ANCHORS = 5
SLOTS_PER_ANCHOR = 1000
FAMILYWISE_ALPHA = 0.05
_RATE_KEYS = ("overall", "up", "down")


def method_manifest() -> dict[str, Any]:
    """Return the immutable policy whose digest is recorded with each result."""
    policy = {
        "method_id": METHOD_ID,
        "version": METHOD_VERSION,
        "familywise_alpha": FAMILYWISE_ALPHA,
        "simultaneous_rates": list(_RATE_KEYS),
        "bonferroni_components": 6,
        "block_anchors": BLOCK_ANCHORS,
        "slots_per_anchor": SLOTS_PER_ANCHOR,
        "normalization": "per_selected_slot_then_ratio_of_block_means",
        "within_block_dependence": "arbitrary_cross_sectional_and_temporal_dependence_allowed",
        "between_block_assumption": "independent_blocks_required_and_not_inferred_by_code",
        "zero_denominator": "upper_bound_1_not_estimable",
        "zero_event": "positive_hoeffding_radius_prevents_zero_upper_bound",
        "scope": "frozen_evaluation_blocks_only_no_claim_for_arbitrary_future_regimes",
    }
    return {**policy, "method_spec_sha256": sha256_json(policy)}


def _count(row: dict[str, Any], key: str) -> int:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"invalid_nonnegative_count:{key}")
    return value


def block_ratio_upper_bounds(
    blocks: list[dict[str, Any]], *, expected_anchor_ids: list[str],
) -> dict[str, Any]:
    """Compute simultaneous upper bounds for total/up/down reversal rates.

    `blocks` must be frozen before outcome inspection. Each block contains five
    consecutive preregistered anchor summaries. Anchor slots are normalized by
    their fixed slot count, then the ratio of mean error exposure to mean call
    exposure is bounded. Hoeffding bounds are applied separately to each
    bounded block-level numerator and denominator; Bonferroni allocates 0.05
    across these six one-sided bounds. No independence within a block is
    assumed. Independence between blocks is a substantive assumption and must
    be reviewed externally; the function cannot verify it.

    This is a candidate statistical artifact only. It does not approve a
    method, certify a trial, or imply predictive performance.
    """
    if not isinstance(blocks, list) or not blocks:
        raise ValueError("nonempty_preregistered_blocks_required")
    if not isinstance(expected_anchor_ids, list) or not expected_anchor_ids:
        raise ValueError("expected_anchor_schedule_required")
    if any(not isinstance(anchor, str) or not anchor for anchor in expected_anchor_ids):
        raise ValueError("invalid_expected_anchor_id")
    if len(expected_anchor_ids) != len(set(expected_anchor_ids)):
        raise ValueError("duplicate_expected_anchor_id")

    flat_ids: list[str] = []
    flattened: list[dict[str, Any]] = []
    block_rows: list[list[dict[str, Any]]] = []
    fixed_slot_count: int | None = None
    for block_index, block in enumerate(blocks):
        if not isinstance(block, dict) or not isinstance(block.get("block_id"), str) or not block["block_id"]:
            raise ValueError(f"invalid_block:{block_index}")
        rows = block.get("anchors")
        if not isinstance(rows, list) or len(rows) != BLOCK_ANCHORS:
            raise ValueError(f"block_must_have_exactly_{BLOCK_ANCHORS}_anchors:{block_index}")
        current_rows = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("anchor_id"), str) or not row["anchor_id"]:
                raise ValueError(f"invalid_anchor_row:{block_index}")
            anchor_id = row["anchor_id"]
            flat_ids.append(anchor_id)
            slot_count = _count(row, "slot_count")
            if slot_count != SLOTS_PER_ANCHOR:
                raise ValueError("anchor_slot_count_must_equal_frozen_1000")
            if fixed_slot_count is None:
                fixed_slot_count = slot_count
            elif slot_count != fixed_slot_count:
                raise ValueError("anchor_slot_count_must_be_constant")

            reverse = _count(row, "reverse_denominator")
            up_wrong = _count(row, "up_to_down")
            down_wrong = _count(row, "down_to_up")
            up_calls = _count(row, "correct_up") + up_wrong
            down_calls = _count(row, "correct_down") + down_wrong
            if (up_wrong + down_wrong > reverse or up_calls + down_calls != reverse
                    or up_calls + down_calls > slot_count):
                raise ValueError("direction_side_denominators_inconsistent")
            current_rows.append({
                "slot_count": slot_count,
                "overall_errors": up_wrong + down_wrong,
                "overall_calls": reverse,
                "up_errors": up_wrong,
                "up_calls": up_calls,
                "down_errors": down_wrong,
                "down_calls": down_calls,
            })
            flattened.append(row)
        block_rows.append(current_rows)

    if flat_ids != expected_anchor_ids:
        raise ValueError("block_anchor_schedule_mismatch")
    if len({block["block_id"] for block in blocks}) != len(blocks):
        raise ValueError("duplicate_block_id")

    block_capacity = BLOCK_ANCHORS * int(fixed_slot_count or 0)
    sample_count = len(block_rows)
    # Three rate claims, each requiring an upper numerator and lower
    # denominator: six simultaneous one-sided statements in total.
    tail_alpha = FAMILYWISE_ALPHA / 6.0
    radius = math.sqrt(math.log(1.0 / tail_alpha) / (2.0 * sample_count))
    totals = {key: {"errors": 0, "calls": 0, "block_error_exposure": [], "block_call_exposure": []} for key in _RATE_KEYS}
    for rows in block_rows:
        errors = {
            "overall": sum(row["overall_errors"] for row in rows),
            "up": sum(row["up_errors"] for row in rows),
            "down": sum(row["down_errors"] for row in rows),
        }
        calls = {
            "overall": sum(row["overall_calls"] for row in rows),
            "up": sum(row["up_calls"] for row in rows),
            "down": sum(row["down_calls"] for row in rows),
        }
        for key in _RATE_KEYS:
            if errors[key] > calls[key] or calls[key] > block_capacity:
                raise ValueError(f"block_counts_out_of_range:{key}")
            totals[key]["errors"] += errors[key]
            totals[key]["calls"] += calls[key]
            totals[key]["block_error_exposure"].append(errors[key] / block_capacity)
            totals[key]["block_call_exposure"].append(calls[key] / block_capacity)

    bounds = {}
    for key in _RATE_KEYS:
        aggregate = totals[key]
        mean_error = sum(aggregate["block_error_exposure"]) / sample_count
        mean_calls = sum(aggregate["block_call_exposure"]) / sample_count
        numerator_upper = min(1.0, mean_error + radius)
        denominator_lower = max(0.0, mean_calls - radius)
        upper = min(1.0, numerator_upper / denominator_lower) if denominator_lower > 0.0 else 1.0
        point = aggregate["errors"] / aggregate["calls"] if aggregate["calls"] else None
        bounds[key] = {
            "errors": aggregate["errors"],
            "calls": aggregate["calls"],
            "point_rate": point,
            "numerator_upper_exposure": numerator_upper,
            "denominator_lower_exposure": denominator_lower,
            "upper_bound": upper,
            "estimable": denominator_lower > 0.0,
            "zero_events": aggregate["errors"] == 0,
        }

    manifest = method_manifest()
    return {
        "status": "candidate_only_review_pending",
        "method_id": METHOD_ID,
        "method_version": METHOD_VERSION,
        "method_spec_sha256": manifest["method_spec_sha256"],
        "method_implementation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "familywise_alpha": FAMILYWISE_ALPHA,
        "familywise_confidence": 1.0 - FAMILYWISE_ALPHA,
        "bonferroni_one_sided_components": 6,
        "anchor_count": len(flat_ids),
        "block_count": sample_count,
        "anchors_per_block": BLOCK_ANCHORS,
        "slot_count_per_anchor": fixed_slot_count,
        "block_schedule_sha256": sha256_json([
            {"block_id": block["block_id"], "anchor_ids": [row["anchor_id"] for row in block["anchors"]]}
            for block in blocks
        ]),
        "anchor_schedule_sha256": sha256_json(flat_ids),
        "input_metrics_sha256": sha256_json(flattened),
        "hoeffding_radius": radius,
        "rates": bounds,
        "assumptions": {
            "between_blocks_independent": "required_pending_external_review",
            "within_blocks": "arbitrary_cross_sectional_and_temporal_dependence_allowed",
            "frozen_schedule_and_no_optional_stopping": True,
            "all_expected_anchors_and_slots_present": True,
            "generalization": "only_the_preregistered_block_process_not_arbitrary_future_market_regimes",
        },
        "review_status": "pending_review",
        "formal_acceptance_eligible": False,
    }


def evaluate_report_block_bounds(
    report: dict[str, Any], *, trial_spec: dict[str, Any],
    blocks: list[dict[str, Any]], method_id: str = "candidate",
) -> dict[str, Any]:
    """Compute candidate bounds from a complete, hash-bound frozen report.

    `blocks` is the preregistered partition: each item is
    `{ "block_id": str, "anchor_ids": [ordered anchor timestamps] }`.
    This function verifies report/trial/roster/metric bindings, but leaves the
    substantive independence review and signed approval to a separate reviewer.
    """
    from .contracts import validate_record
    from .trial_protocol import _candidate_metrics_binding, validate_preregistration

    if not isinstance(report, dict) or not isinstance(report.get("summary"), dict):
        raise ValueError("paired_descriptive_report_required")
    spec = validate_record("trial_spec", trial_spec)
    if spec.get("status") != "frozen":
        raise ValueError("frozen_trial_spec_required")
    registration = validate_preregistration(
        spec.get("metadata"), frozen_at=spec["frozen_at"], fit_data_cutoff=spec["fit_data_cutoff"],
    )
    expected_anchor_ids = registration["evaluation_anchors"]
    if method_id != "candidate" or method_id not in registration["method_versions"]:
        raise ValueError("method_not_in_preregistered_versions")
    registered_method = registration["statistical_method"]
    actual_implementation_sha256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    if (registered_method.get("method_id") != METHOD_ID
            or registered_method.get("version") != METHOD_VERSION
            or registered_method.get("method_spec_sha256") != method_manifest()["method_spec_sha256"]
            or registered_method.get("implementation_sha256") != actual_implementation_sha256):
        raise ValueError("statistical_method_freeze_hash_mismatch")

    summary = report["summary"]
    if summary.get("status") != "descriptive_only":
        raise ValueError("paired_report_must_remain_descriptive")
    if summary.get("roster_count") != len(expected_anchor_ids) or summary.get("expected_roster_count") != len(expected_anchor_ids):
        raise ValueError("complete_preregistered_roster_schedule_required")
    if summary.get("slot_count") != len(expected_anchor_ids) * SLOTS_PER_ANCHOR:
        raise ValueError("complete_1000_slot_anchor_denominator_required")
    if not isinstance(blocks, list) or not blocks:
        raise ValueError("preregistered_block_schedule_required")

    per_anchor = summary.get("anchors")
    if not isinstance(per_anchor, dict) or set(per_anchor) != set(expected_anchor_ids):
        raise ValueError("per_anchor_metrics_do_not_match_frozen_schedule")
    metric_rows_by_anchor = {}
    for anchor_id in expected_anchor_ids:
        by_method = per_anchor[anchor_id]
        if not isinstance(by_method, dict) or not isinstance(by_method.get(method_id), dict):
            raise ValueError("preregistered_method_anchor_metrics_missing")
        metric = by_method[method_id]
        metric_rows_by_anchor[anchor_id] = {
            "anchor_id": anchor_id,
            "slot_count": metric.get("slot_count"),
            "reverse_denominator": metric.get("reverse_denominator"),
            "up_to_down": metric.get("up_to_down"),
            "down_to_up": metric.get("down_to_up"),
            "correct_up": metric.get("correct_up"),
            "correct_down": metric.get("correct_down"),
        }

    rows = []
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get("anchor_ids"), list):
            raise ValueError("invalid_preregistered_block_schedule")
        anchor_ids = block["anchor_ids"]
        if any(anchor_id not in metric_rows_by_anchor for anchor_id in anchor_ids):
            raise ValueError("block_anchor_outside_frozen_schedule")
        rows.append({"block_id": block.get("block_id"), "anchors": [metric_rows_by_anchor[key] for key in anchor_ids]})

    manifest = report.get("source_manifest")
    manifest_hash = report.get("source_manifest_sha256")
    rosters = manifest.get("rosters") if isinstance(manifest, dict) else None
    if (not isinstance(manifest_hash, str) or not isinstance(manifest, dict)
            or sha256_json(manifest) != manifest_hash or summary.get("source_manifest_sha256") != manifest_hash
            or not isinstance(rosters, list) or len(rosters) != len(expected_anchor_ids)):
        raise ValueError("source_manifest_binding_invalid")
    roster_anchors = [item.get("anchor_at") if isinstance(item, dict) else None for item in rosters]
    if (set(roster_anchors) != set(expected_anchor_ids)
            or sha256_json(rosters) != summary.get("source_lock_sha256")):
        raise ValueError("source_roster_schedule_binding_invalid")

    paired_rows = report.get("paired_rows")
    record = report.get("evaluation_record")
    if not isinstance(paired_rows, list) or not isinstance(record, dict):
        raise ValueError("evaluation_record_and_paired_rows_required")
    if (record.get("report_sha256") != sha256_json({"summary": summary, "paired_rows": paired_rows})
            or record.get("slot_count") != summary.get("slot_count")
            or record.get("slot_roster_sha256") != summary.get("source_lock_sha256")
            or record.get("trial_version_id") != spec.get("trial_version_id")
            or record.get("method_versions") != registration.get("method_versions")):
        raise ValueError("evaluation_report_trial_binding_invalid")
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    if metadata.get("historical_diagnostic") is True:
        raise ValueError("historical_diagnostic_cannot_generate_forward_inference")
    candidate_binding = _candidate_metrics_binding(summary)
    if candidate_binding is None:
        raise ValueError("candidate_metric_denominators_or_counts_inconsistent")
    candidate_global = candidate_binding["candidate"]
    aggregated = {}
    for field, expected in candidate_global.items():
        if isinstance(expected, int) and not isinstance(expected, bool):
            values = [per_anchor[anchor_id][method_id].get(field) for anchor_id in expected_anchor_ids]
            if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in values):
                raise ValueError(f"anchor_metric_count_invalid:{field}")
            aggregated[field] = sum(values)
            if aggregated[field] != expected:
                raise ValueError(f"anchor_metric_aggregation_mismatch:{field}")
    errors = aggregated["up_to_down"] + aggregated["down_to_up"]
    reverse_denominator = aggregated["reverse_denominator"]
    derived = {
        "reverse_rate": errors / reverse_denominator if reverse_denominator else None,
        "full_slot_coverage": aggregated["direction_calls"] / aggregated["slot_count"] if aggregated["slot_count"] else 0.0,
        "mature_label_coverage": (
            aggregated["direction_calls_on_mature_labels"] / aggregated["mature_label_slots"]
            if aggregated["mature_label_slots"] else None
        ),
    }
    for field, value in derived.items():
        expected = candidate_global[field]
        if value is None:
            if expected is not None:
                raise ValueError(f"anchor_metric_aggregation_mismatch:{field}")
        elif expected is None or not math.isclose(float(expected), value, rel_tol=0.0, abs_tol=1e-12):
            raise ValueError(f"anchor_metric_aggregation_mismatch:{field}")

    result = block_ratio_upper_bounds(rows, expected_anchor_ids=expected_anchor_ids)
    result.update({
        "trial_spec_sha256": spec["spec_sha256"],
        "evaluation_report_sha256": record["report_sha256"],
        "roster_sha256": summary["source_lock_sha256"],
        "method_id": registered_method["method_id"],
        "method_version": registered_method["version"],
        "candidate_metrics_sha256": sha256_json(candidate_binding),
        "direction_rate_upper_bounds": {key: result["rates"][key]["upper_bound"] for key in _RATE_KEYS},
        "reverse_rate_upper_bound": result["rates"]["overall"]["upper_bound"],
    })
    return result
