"""T6 frozen-trial protocol gates using synthetic-only inputs."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
import hashlib
from pathlib import Path

import pytest
import research.knowledge_graph.inference as inference_module

from research.knowledge_graph.contracts import sha256_json, trial_spec_digest
from research.knowledge_graph.evaluation import paired_direction_report, sample_asof_universe
from research.knowledge_graph.inference import evaluate_report_block_bounds, method_manifest
from research.knowledge_graph.trial_protocol import (
    evaluate_frozen_gate,
    freeze_trial_spec,
    validate_preregistration,
)


FROZEN_AT = "2025-12-01T09:00:00+08:00"
FIT_CUTOFF = "2025-12-31T23:59:59+08:00"
EVALUATION_START = "2026-01-01T00:00:00+08:00"
ANCHOR = "2026-01-05T09:00:00+08:00"
EVALUATION_END = "2026-01-31T23:59:59+08:00"
METHOD_VERSIONS = {"B0": "b0-v1", "B1": "b1-v1", "B2": "b2-v1", "candidate": "candidate-v1"}


def _preregistration() -> dict:
    return {
        "protocol_id": "synthetic-t6-protocol",
        "protocol_version": "1",
        "registered_at": FROZEN_AT,
        "evaluation_start": EVALUATION_START,
        "evaluation_end": EVALUATION_END,
        "evaluation_anchors": [ANCHOR],
        "diagnostic_only_ranges": [{"start": "2025-01-01T00:00:00+08:00", "end": "2025-11-30T23:59:59+08:00"}],
        "source_lock_sha256": "1" * 64,
        "embedding_model_sha256": "2" * 64,
        "index_snapshot_sha256": "3" * 64,
        "candidate_code_sha256": "4" * 64,
        "method_versions": dict(METHOD_VERSIONS),
        "label_version": "next_3_valid_stock_bars_v1",
        "universe_policy": {"sample_size": 1000, "selection": "sha256_rank_asof", "shortfall": "fail_no_top_up"},
        "coverage_floors": {"full_slot": 0.0, "mature_label": 0.0},
        "maximum_reverse_rate_upper_bound": 0.10,
        "candidate_direction_rule": {
            "rule_id": "raw_logit_threshold_v1", "version": "synthetic-v1",
            "threshold": 0.0, "tie_policy": "abstain",
        },
        "abstention_policy": {"version": "abstain-v1", "rules": ["explicit-unknown-only"]},
        "statistical_method": {"method_id": "independent-method-review", "version": "pending-v1", "review_status": "pending_review"},
    }


def _draft(*, preregistration: dict | None = None) -> dict:
    return {
        "schema_version": 1,
        "revision": 1,
        "trial_version_id": "synthetic-t6-trial-v1",
        "trial_id": "synthetic-t6-trial",
        "trial_version": 1,
        "status": "draft",
        "target_version": "next_3_valid_stock_bars_v1",
        "feature_set_version": "features-v1",
        "feature_ids": ["synthetic-factor"],
        "factor_versions": {"synthetic-factor": "factor-v1"},
        "factor_set_version": "factor-set-v1",
        "pipeline_code_sha256": "4" * 64,
        "fit_data_cutoff": FIT_CUTOFF,
        "transform_spec": {"version": "transform-v1"},
        "missing_spec": {"version": "missing-v1"},
        "normalization_spec": {"version": "normalization-v1"},
        "interaction_spec": {"version": "interaction-v1"},
        "training_config": {"model": "synthetic-only"},
        "baseline_ids": ["B0", "B1", "B2"],
        "evaluation_protocol_id": "synthetic-t6-protocol",
        "random_seed": 61009,
        "frozen_at": None,
        "spec_sha256": "0" * 64,
        "metadata": {"preregistration": deepcopy(preregistration or _preregistration())},
    }


def _synthetic_instrument(index: int, *, state: str = "active", knowledge_at: str = "2025-01-01T09:00:00+08:00") -> dict:
    return {
        "schema_version": 1,
        "revision": 1,
        "instrument_id": f"synthetic:SSE:{index:06d}",
        "code": f"{600000 + index:06d}",
        "exchange": "SSE",
        "name": f"Synthetic {index}",
        "valid_from": "2000-01-01",
        "knowledge_at": knowledge_at,
        "knowledge_precision": "instant",
        "state": state,
        "source_id": "synthetic-instrument-source",
        "metadata": {"security_type": "stock_a"},
    }


def _frozen_trial() -> dict:
    return freeze_trial_spec(_draft(), frozen_at=FROZEN_AT)


def _report(*, mature: bool) -> dict:
    slots = []
    for index in range(1000):
        slot_id = f"slot-{index:04d}"
        labels = []
        if mature:
            labels = [{
                "schema_version": 1,
                "revision": 1,
                "label_id": f"label-{index:04d}",
                "snapshot_id": f"{slot_id}-candidate",
                "target_version": "next_3_valid_stock_bars_v1",
                "bar_dates": ["2026-01-06", "2026-01-07", "2026-01-08"],
                "bar_sha256s": ["a" * 64, "b" * 64, "c" * 64],
                "actual_session_span": 3,
                "return_value": 0.0,
                "direction": "flat",
                "status": "matured",
                "matured_at": "2026-01-08T17:00:00+08:00",
            }]
        slots.append({
            "slot_id": slot_id,
            "instrument_id": f"synthetic:SSE:{index:06d}",
            "anchor_at": ANCHOR,
            "labels": labels,
            "label_source_snapshot_id": f"{slot_id}-candidate",
            "predictions": {},
        })

    roster = {"rosters": [{"roster_id": "synthetic-roster-1", "anchor_at": ANCHOR, "roster_sha256": "5" * 64}]}
    roster_lock = sha256_json(roster["rosters"])
    result = paired_direction_report(
        slots,
        method_ids=("B0", "B1", "B2", "candidate"),
        trial_version_id="synthetic-t6-trial-v1",
        method_versions=dict(METHOD_VERSIONS),
        sampling_seed=61009,
        source_lock_sha256=roster_lock,
    )
    result["summary"].update({
        "roster_count": 1,
        "expected_roster_count": 1,
        "source_manifest_sha256": sha256_json(roster),
    })
    result["evaluation_record"]["report_sha256"] = sha256_json({"summary": result["summary"], "paired_rows": result["paired_rows"]})
    result["source_manifest"] = roster
    result["source_manifest_sha256"] = sha256_json(roster)
    return result


def _multi_anchor_report(anchors: list[str]) -> dict:
    slots = []
    rosters = []
    for anchor_index, anchor_at in enumerate(anchors):
        anchor_day = date.fromisoformat(anchor_at[:10])
        bar_dates = [(anchor_day + timedelta(days=offset)).isoformat() for offset in (1, 2, 3)]
        roster_id = f"synthetic-roster-{anchor_index}"
        rosters.append({"roster_id": roster_id, "anchor_at": anchor_at, "roster_sha256": str(anchor_index + 1) * 64})
        for stock_index in range(1000):
            slot_id = f"slot-{anchor_index:02d}-{stock_index:04d}"
            snapshot_id = f"{slot_id}-candidate"
            slots.append({
                "slot_id": slot_id,
                "instrument_id": f"synthetic:SSE:{stock_index:06d}",
                "anchor_at": anchor_at,
                "labels": [{
                    "schema_version": 1,
                    "revision": 1,
                    "label_id": f"label-{anchor_index:02d}-{stock_index:04d}",
                    "snapshot_id": snapshot_id,
                    "target_version": "next_3_valid_stock_bars_v1",
                    "bar_dates": bar_dates,
                    "bar_sha256s": ["a" * 64, "b" * 64, "c" * 64],
                    "actual_session_span": 3,
                    "return_value": 0.0,
                    "direction": "flat",
                    "status": "matured",
                    "matured_at": f"{bar_dates[-1]}T17:00:00+08:00",
                }],
                "label_source_snapshot_id": snapshot_id,
                "predictions": {},
            })
    roster_manifest = {"rosters": rosters}
    source_lock = sha256_json(rosters)
    result = paired_direction_report(
        slots,
        method_ids=("B0", "B1", "B2", "candidate"),
        trial_version_id="synthetic-t6-trial-v1",
        method_versions=dict(METHOD_VERSIONS),
        sampling_seed=61009,
        source_lock_sha256=source_lock,
    )
    result["summary"].update({
        "roster_count": len(anchors),
        "expected_roster_count": len(anchors),
        "source_manifest_sha256": sha256_json(roster_manifest),
    })
    result["evaluation_record"]["report_sha256"] = sha256_json({"summary": result["summary"], "paired_rows": result["paired_rows"]})
    result["source_manifest"] = roster_manifest
    result["source_manifest_sha256"] = sha256_json(roster_manifest)
    return result


def test_asof_universe_sampling_is_repeatable_pit_filtered_and_hash_bound():
    universe = [_synthetic_instrument(index) for index in range(1003)]
    universe.extend([
        _synthetic_instrument(2000, state="delisted"),
        _synthetic_instrument(2001, knowledge_at="2026-01-01T01:00:00+08:00"),
    ])
    anchor_at = "2026-01-01T00:00:00+08:00"

    first = sample_asof_universe(universe, anchor_at=anchor_at, seed=61009, sample_size=1000)
    reordered = sample_asof_universe(list(reversed(universe)), anchor_at=anchor_at, seed=61009, sample_size=1000)

    assert first["status"] == "ready"
    assert first["selected_count"] == 1000
    assert first["eligible_pool_count"] == 1003
    assert first["selected_instrument_ids"] == reordered["selected_instrument_ids"]
    assert first["eligible_pool_sha256"] == reordered["eligible_pool_sha256"]
    assert first["roster_sha256"] == sha256_json(first["selected_instrument_ids"])
    assert "synthetic:SSE:002000" not in first["eligible_instrument_ids"]
    assert "synthetic:SSE:002001" not in first["eligible_instrument_ids"]
    assert first["excluded"]["not_active_at_anchor"] == 1
    assert first["excluded"]["knowledge_at_after_anchor"] == 1


def test_asof_universe_shortfall_fails_without_top_up():
    result = sample_asof_universe(
        [_synthetic_instrument(index) for index in range(999)],
        anchor_at="2026-01-01T00:00:00+08:00",
        seed=7,
        sample_size=1000,
    )

    assert result["status"] == "insufficient_universe"
    assert result["selected_count"] == 999
    assert result["requested_sample_size"] == 1000
    assert result["reason"] == "eligible_pool_below_requested_sample_size_no_top_up"


def test_preregistration_accepts_frozen_time_order_versions_and_pending_stats():
    registration = _preregistration()
    validated = validate_preregistration(
        {"preregistration": registration}, frozen_at=FROZEN_AT, fit_data_cutoff=FIT_CUTOFF,
    )

    assert validated["registered_at"] == FROZEN_AT
    assert validated["evaluation_anchors"] == [ANCHOR]
    assert validated["method_versions"] == METHOD_VERSIONS
    assert validated["statistical_method"]["review_status"] == "pending_review"


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        (lambda r: r.update(evaluation_anchors=[ANCHOR, ANCHOR]), "evaluation_anchors_must_be_unique_and_chronological"),
        (lambda r: r.update(evaluation_anchors=["2026-02-01T09:00:00+08:00"]), "evaluation_anchor_outside_preregistered_window"),
        (lambda r: r["universe_policy"].update(sample_size=999), "universe_policy_must_preserve_frozen_1000_slot_rule"),
        (lambda r: r["diagnostic_only_ranges"].append({"start": EVALUATION_START, "end": EVALUATION_END}), "forward_evaluation_overlaps_diagnostic_only_range"),
        (lambda r: r.update(candidate_code_sha256="not-a-hash"), "candidate_code_sha256_must_be_sha256"),
        (lambda r: r.update(candidate_direction_rule={"rule_id": "raw_logit_threshold_v1", "version": "v1", "threshold": float("nan"), "tie_policy": "abstain"}), "candidate_direction_rule_threshold_must_be_finite"),
    ],
)
def test_preregistration_rejects_schedule_or_protocol_tampering(mutate, error):
    registration = _preregistration()
    mutate(registration)

    with pytest.raises(ValueError, match=error):
        validate_preregistration({"preregistration": registration}, frozen_at=FROZEN_AT, fit_data_cutoff=FIT_CUTOFF)


def test_trial_freeze_binds_code_hash_and_canonical_spec_digest():
    frozen = _frozen_trial()

    assert frozen["status"] == "frozen"
    assert frozen["metadata"]["preregistration"]["registered_at"] == FROZEN_AT
    assert frozen["spec_sha256"] == trial_spec_digest(frozen)

    mismatched = _draft()
    mismatched["pipeline_code_sha256"] = "6" * 64
    with pytest.raises(ValueError, match="candidate_code_hash_must_match_frozen_pipeline_code_hash"):
        freeze_trial_spec(mismatched, frozen_at=FROZEN_AT)


@pytest.mark.parametrize("mature", [False, True])
def test_frozen_gate_never_passes_without_mature_nonzero_evaluation(mature):
    result = evaluate_frozen_gate(_frozen_trial(), _report(mature=mature))

    assert result["status"] == "not_confirmed"
    assert result["formal_recommendation_enabled"] is False
    assert "reviewed_inference_artifact_missing" in result["blockers"]
    assert "statistical_method_not_independently_reviewed" in result["blockers"]
    if not mature:
        assert "candidate_metric_denominators_or_counts_inconsistent" in result["blockers"]
        assert "mature_label_coverage_missing" in result["blockers"]
    else:
        assert "no_mature_nonzero_direction_evaluation" in result["blockers"]


def test_frozen_gate_requires_separate_overall_and_side_specific_bounds():
    result = evaluate_frozen_gate(
        _frozen_trial(), _report(mature=True), inference_artifact={"review_status": "pending"},
    )

    assert result["status"] == "not_confirmed"
    assert "direction_rate_upper_bounds_missing" in result["blockers"]
    assert result["formal_recommendation_enabled"] is False


def test_frozen_gate_requires_each_upper_bound_strictly_below_registered_limit():
    result = evaluate_frozen_gate(
        _frozen_trial(),
        _report(mature=True),
        inference_artifact={
            "review_status": "pending",
            "reverse_rate_upper_bound": 0.10,
            "direction_rate_upper_bounds": {"overall": 0.10, "up": 0.09, "down": 0.08},
        },
    )

    assert "overall_reverse_rate_upper_bound_not_below_registered_limit" in result["blockers"]


def test_inference_calculation_binds_frozen_trial_report_and_anchor_blocks():
    anchors = [f"2026-01-{day:02d}T09:00:00+08:00" for day in range(5, 10)]
    registration = _preregistration()
    registration["evaluation_anchors"] = anchors
    registration["statistical_method"].update({
        "method_id": "independent_anchor_block_hoeffding_ratio_ucb",
        "version": "1",
        "method_spec_sha256": method_manifest()["method_spec_sha256"],
        "implementation_sha256": hashlib.sha256(Path(inference_module.__file__).read_bytes()).hexdigest(),
    })
    spec = freeze_trial_spec(_draft(preregistration=registration), frozen_at=FROZEN_AT)
    report = _multi_anchor_report(anchors)

    result = evaluate_report_block_bounds(
        report,
        trial_spec=spec,
        blocks=[{"block_id": "synthetic-block-1", "anchor_ids": anchors}],
    )

    assert result["status"] == "candidate_only_review_pending"
    assert result["trial_spec_sha256"] == spec["spec_sha256"]
    assert result["evaluation_report_sha256"] == report["evaluation_record"]["report_sha256"]
    assert result["candidate_metrics_sha256"]
    assert result["direction_rate_upper_bounds"] == {"overall": 1.0, "up": 1.0, "down": 1.0}
    assert result["formal_acceptance_eligible"] is False


def test_inference_calculation_rejects_report_hash_mutation():
    anchors = [f"2026-01-{day:02d}T09:00:00+08:00" for day in range(5, 10)]
    registration = _preregistration()
    registration["evaluation_anchors"] = anchors
    registration["statistical_method"].update({
        "method_id": "independent_anchor_block_hoeffding_ratio_ucb",
        "version": "1",
        "method_spec_sha256": method_manifest()["method_spec_sha256"],
        "implementation_sha256": hashlib.sha256(Path(inference_module.__file__).read_bytes()).hexdigest(),
    })
    spec = freeze_trial_spec(_draft(preregistration=registration), frozen_at=FROZEN_AT)
    report = _multi_anchor_report(anchors)
    report["summary"]["methods"]["candidate"]["slot_count"] += 1

    with pytest.raises(ValueError, match="evaluation_report_trial_binding_invalid"):
        evaluate_report_block_bounds(
            report,
            trial_spec=spec,
            blocks=[{"block_id": "synthetic-block-1", "anchor_ids": anchors}],
        )


def test_inference_calculation_rejects_per_anchor_metrics_out_of_sync_with_global_totals():
    anchors = [f"2026-01-{day:02d}T09:00:00+08:00" for day in range(5, 10)]
    registration = _preregistration()
    registration["evaluation_anchors"] = anchors
    registration["statistical_method"].update({
        "method_id": "independent_anchor_block_hoeffding_ratio_ucb",
        "version": "1",
        "method_spec_sha256": method_manifest()["method_spec_sha256"],
        "implementation_sha256": hashlib.sha256(Path(inference_module.__file__).read_bytes()).hexdigest(),
    })
    spec = freeze_trial_spec(_draft(preregistration=registration), frozen_at=FROZEN_AT)
    report = _multi_anchor_report(anchors)
    report["summary"]["anchors"][anchors[0]]["candidate"]["slot_count"] -= 1
    report["evaluation_record"]["report_sha256"] = sha256_json({"summary": report["summary"], "paired_rows": report["paired_rows"]})

    with pytest.raises(ValueError, match="anchor_metric_aggregation_mismatch:slot_count"):
        evaluate_report_block_bounds(
            report,
            trial_spec=spec,
            blocks=[{"block_id": "synthetic-block-1", "anchor_ids": anchors}],
        )


def test_frozen_gate_without_trial_or_report_fails_closed():
    missing_trial = evaluate_frozen_gate(None, {})
    missing_report = evaluate_frozen_gate(_frozen_trial(), {})

    assert missing_trial["status"] == "not_confirmed"
    assert missing_trial["blockers"] == ["frozen_trial_spec_missing"]
    assert missing_report["status"] == "not_confirmed"
    assert "paired_descriptive_report_missing" in missing_report["blockers"]
    assert missing_report["formal_recommendation_enabled"] is False
