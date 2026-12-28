from __future__ import annotations

from datetime import datetime, timezone
import json

import pytest

from analysis.forecast_shadow_experiment import (
    PROPOSAL_5_6_8_VERSION, PROPOSAL_VARIANTS, VARIANTS, VARIANT_DEFINITIONS,
    build_five_pillar_shadow_paired_review,
    persist_immutable_shadow_run,
    run_five_pillar_shadow_ablation,
)
from analysis.forecast_track_service import compute_composite_3d_forecast


def _bars():
    rows = []
    for index in range(25):
        close = 100.0 - index * 0.8
        day = (datetime(2026, 11, 1, tzinfo=timezone.utc).date()).fromordinal(
            datetime(2026, 11, 1, tzinfo=timezone.utc).date().toordinal() + index
        ).isoformat()
        rows.append({"date": day, "open": close, "high": close + 1.0,
                     "low": close - 1.0, "close": close, "volume": 1000.0})
    return rows


def test_default_and_explicit_current_shadow_variant_are_identical():
    bars = _bars()
    context = {"market_depressed": True, "catalyst_boost": 0.01,
               "external_boost": 0.005, "market_label": "test-fixture"}
    production = compute_composite_3d_forecast(bars, code="600460", research_ctx=context)
    explicit = compute_composite_3d_forecast(
        bars, code="600460", research_ctx=context, shadow_ablation_id="current",
    )
    assert production == explicit


def test_shadow_runner_executes_each_variant_on_same_input_and_does_not_claim_accuracy():
    report = run_five_pillar_shadow_ablation(
        code="600460", bars_upto_anchor=_bars(),
        research_context={"market_depressed": True, "catalyst_boost": 0.01,
                          "external_boost": 0.005},
        generated_at=datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc),
    )
    assert tuple(report["variants"]) == VARIANTS
    assert report["variants"]["current"]["targets"]
    assert report["paired_forecast_deltas_pp"]["current"] == {"1": 0.0, "2": 0.0, "3": 0.0}
    assert report["source_provenance_status"] == "unverified_source_batch_lineage"
    assert report["performance_metrics_status"] == "not_scored_no_source_verified_mature_outcomes"
    assert report["paired_outcome_denominator"] == 0
    assert report["production_forecast_or_admission_changed"] is False
    assert report["reproducibility_lineage"]["catalyst_prompt_sha256"] is None
    assert "lineage_unavailable" in report["reproducibility_lineage"]["status"]
    proposal = report["proposal_5_6_8_reference"]
    assert proposal["version"] == PROPOSAL_5_6_8_VERSION
    assert tuple(proposal["variants"]) == PROPOSAL_VARIANTS
    assert proposal["production_default_changed"] is False
    assert proposal["historical_forecasts_changed"] is False
    assert proposal["formal_admission_changed"] is False
    assert "0.5*(score*ATR)" in VARIANT_DEFINITIONS["remove_duplicate_ret5_keep_half_score_atr"]
    assert "系数改为 1.0" in VARIANT_DEFINITIONS["score_times_atr_no_ret5"]
    assert "保留 external_boost" in VARIANT_DEFINITIONS["remove_catalyst_keep_external"]
    assert "关闭低迷环境的单边压缩" in VARIANT_DEFINITIONS["disable_market_depression_compression"]


def test_shadow_input_validation_and_immutable_report_write(tmp_path):
    bars = _bars()
    bad = [*bars]
    bad[-1] = {**bad[-1], "date": bad[-2]["date"]}
    with pytest.raises(ValueError, match="shadow_bar_dates"):
        run_five_pillar_shadow_ablation(code="600460", bars_upto_anchor=bad)
    report = run_five_pillar_shadow_ablation(
        code="600460", bars_upto_anchor=bars,
        generated_at=datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc),
    )
    target = tmp_path / "shadow.json"
    assert persist_immutable_shadow_run(target, report)["status"] == "created"
    assert persist_immutable_shadow_run(target, report)["status"] == "idempotent"
    changed = {**report, "effect_status": "not_confirmed_changed"}
    assert persist_immutable_shadow_run(target, changed)["status"] == "conflict"
    assert json.loads(target.read_text(encoding="utf-8"))["effect_status"] == "not_confirmed"


def test_five_pillar_paired_outcomes_share_one_source_verified_denominator():
    rows = [
        {"pair_status": "scored", "sidecar_binding_verified": True,
         "shadow_input_source_verified": True, "source_verified": True, "actual_pp": 0.7,
         "predicted_pp_by_variant": {variant: 0.8 for variant in VARIANTS}},
        {"pair_status": "unscored", "sidecar_binding_verified": True,
         "source_verified": False, "pair_reason": "outcome_source_unverified"},
        {"pair_status": "pending", "sidecar_binding_verified": True,
         "source_verified": False, "pair_reason": "label_unmatured"},
    ]
    report = build_five_pillar_shadow_paired_review(rows, requested_denominator=3)
    assert report["status"] == "scored_source_verified_pairs"
    assert report["requested_denominator"] == 3
    assert report["valid_pair_denominator"] == 1
    assert report["unpaired_reason_counts"] == {
        "label_unmatured": 1, "outcome_source_unverified": 1,
    }
    assert report["variants_share_exact_denominator"] is True
    assert {row["paired_denominator"] for row in report["variant_metrics_same_pairs"].values()} == {1}
    assert report["variant_metrics_same_pairs"]["current"]["category_accuracy_1_5pp"] == 1.0


def test_five_pillar_review_does_not_score_unverified_local_outcomes():
    report = build_five_pillar_shadow_paired_review([{
        "pair_status": "unscored", "sidecar_binding_verified": True,
        "source_verified": False,
        "pair_reason": "outcome_source_batch_and_adjustment_contract_missing",
        "actual_pp": -0.7,
        "predicted_pp_by_variant": {variant: 0.8 for variant in VARIANTS},
    }], requested_denominator=1)
    assert report["status"] == "insufficient_evidence"
    assert report["valid_pair_denominator"] == 0
    assert report["unpaired_reason_counts"] == {
        "outcome_source_batch_and_adjustment_contract_missing": 1,
    }
    assert all(item["paired_denominator"] == 0
               for item in report["variant_metrics_same_pairs"].values())


@pytest.mark.parametrize("ascending", [False, True])
def test_proposal_5_6_reference_applies_both_formula_changes_and_keeps_external_only(ascending):
    bars = _bars()
    if ascending:
        bars = [{**row, "close": 80.0 + index * 0.8,
                 "open": 80.0 + index * 0.8, "high": 81.0 + index * 0.8,
                 "low": 79.0 + index * 0.8}
                for index, row in enumerate(bars)]
    context = {"market_depressed": True, "catalyst_boost": 0.02,
               "catalyst_label": "强利好", "external_boost": 0.01}
    production_default = compute_composite_3d_forecast(bars, "600460", context)
    production_explicit = compute_composite_3d_forecast(
        bars, "600460", context, shadow_ablation_id="current",
    )
    reference = compute_composite_3d_forecast(
        bars, "600460", context, shadow_ablation_id=PROPOSAL_VARIANTS[0],
    )
    assert production_default == production_explicit
    diagnostic = reference["shadow_reference"]
    assert diagnostic["raw_drift_before_market_compression"] != 0
    assert diagnostic["raw_drift_after_market_compression"] == pytest.approx(
        diagnostic["raw_drift_before_market_compression"] * 0.85,
    )
    assert diagnostic["catalyst_label"] == "强利好"
    assert diagnostic["catalyst_boost_applied"] == 0
    assert diagnostic["external_boost_applied"] == pytest.approx(0.01)
    expected_t1 = round(reference["anchor_close"] * (
        1 + diagnostic["raw_drift_after_market_compression"] + 0.01
    ), 2)
    assert reference["target_1d"] == expected_t1
    assert reference != production_default


def test_15pp_neutral_boundary_directional_and_momentum_use_same_denominator():
    scored = []
    predictions = {variant: -2.0 for variant in VARIANTS}
    scored.append({"pair_status": "scored", "sidecar_binding_verified": True,
                   "shadow_input_source_verified": True, "source_verified": True,
                   "actual_pp": 1.5, "momentum_5d_pp": 3.0,
                   "predicted_pp_by_variant": {variant: 1.5 for variant in VARIANTS}})
    scored.append({"pair_status": "scored", "sidecar_binding_verified": True,
                   "shadow_input_source_verified": True, "source_verified": True,
                   "actual_pp": (9.85 / 10.0 - 1.0) * 100.0, "momentum_5d_pp": -3.0,
                   "predicted_pp_by_variant": {variant: -1.5 for variant in VARIANTS}})
    scored.append({"pair_status": "scored", "sidecar_binding_verified": True,
                   "shadow_input_source_verified": True, "source_verified": True,
                   "actual_pp": 2.0, "momentum_5d_pp": 3.0,
                   "predicted_pp_by_variant": dict(predictions)})
    scored.append({"pair_status": "scored", "sidecar_binding_verified": True,
                   "shadow_input_source_verified": True, "source_verified": True,
                   "actual_pp": -2.0, "momentum_5d_pp": -3.0,
                   "predicted_pp_by_variant": {variant: -0.5 for variant in VARIANTS}})
    report = build_five_pillar_shadow_paired_review(scored, requested_denominator=4)
    metric = report["variant_metrics_same_pairs"]["current"]
    assert report["neutral_band_abs_pp"] == 1.5
    assert metric["neutral_hits"] == 2
    assert metric["neutral_denominator_actual_neutral"] == 2
    assert metric["neutral_hit_rate_pct"] == 100.0
    assert metric["directional_denominator_excluding_actual_neutral"] == 2
    assert metric["directional_hits_excluding_actual_neutral"] == 0
    assert metric["momentum_5d_baseline_denominator"] == 2
    assert metric["momentum_5d_baseline_hits"] == 2
    assert metric["random_baseline_theoretical_hit_rate_pct"] == 50.0


def test_missing_momentum_is_excluded_from_both_directional_comparisons():
    row = {"pair_status": "scored", "sidecar_binding_verified": True,
           "shadow_input_source_verified": True, "source_verified": True,
           "actual_pp": 2.0, "momentum_5d_pp": None,
           "predicted_pp_by_variant": {variant: 2.0 for variant in VARIANTS}}
    report = build_five_pillar_shadow_paired_review([row], requested_denominator=1)
    metric = report["variant_metrics_same_pairs"]["current"]
    assert metric["directional_population_excluding_actual_neutral"] == 1
    assert metric["directional_denominator_excluding_actual_neutral"] == 0
    assert metric["momentum_5d_baseline_denominator"] == 0
    assert metric["directional_hit_rate_excluding_actual_neutral_pct"] is None
    assert metric["momentum_5d_baseline_hit_rate_pct"] is None
    assert metric["momentum_5d_baseline_status"] == "incomplete_same_denominator_inputs"
