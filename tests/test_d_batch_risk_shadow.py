from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta

import pandas as pd
import pytest

from analysis import d_batch_risk_shadow as shadow


def _hash(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


def _bundle():
    rows = []
    batches = []
    days = ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-05", "2026-01-06"]
    sequence = 0
    for day_index, day in enumerate(days):
        for code_index in range(4):
            feature_id = f"feature-{sequence}"
            label_id = f"label-{sequence}"
            feature_hash = f"{sequence + 1:064x}"
            label_hash = f"{sequence + 100:064x}"
            batches.extend([
                {"batch_id": feature_id, "payload_sha256": feature_hash, "adjustment_mode": "qfq", "verified": True},
                {"batch_id": label_id, "payload_sha256": label_hash, "adjustment_mode": "qfq", "verified": True},
            ])
            signal_day = day
            if day == "2026-01-03":
                label_end = "2026-01-06"  # Must be isolated from the 01-05 holdout.
            else:
                label_end = "2026-01-03" if day_index < 3 else day
            outcome = None if code_index == 3 and day == "2026-01-06" else (code_index - 1.5) * 0.01
            row = {
                "code": f"00000{code_index + 1}", "signal_date": signal_day,
                "label_end_date": label_end, "source_batch_id": feature_id,
                "source_payload_sha256": feature_hash, "adjustment_mode": "qfq",
                "source_verified": True,
                "label_source_batch_id": label_id if outcome is not None else None,
                "label_source_payload_sha256": label_hash if outcome is not None else None,
                "benchmark_source_batch_id": label_id if outcome is not None else None,
                "benchmark_source_payload_sha256": label_hash if outcome is not None else None,
                "return_3d": outcome,
                "benchmark_return_3d": (outcome / 2.0) if outcome is not None else None,
                "baseline_eligible": True, "other_existing_gates_pass": True,
                "close_price": 2.5 if code_index == 0 else 10.0,
                "announcement_risk_180d": code_index == 1,
                "announcement_negated": False,
                "evidence_count": 3 if code_index == 2 else 6,
                "risk_label": True if code_index == 0 else None,
            }
            for factor_index, factor in enumerate(shadow.FACTOR_NAMES):
                row[factor] = code_index + factor_index * 0.01
            rows.append(row)
            sequence += 1
    manifest = {
        "input_cutoff_at": "2026-01-07T00:00:00Z",
        "source_batches": batches,
        "rows_sha256": _hash(rows),
    }
    return {"schema": shadow.INPUT_SCHEMA, "manifest": manifest, "rows": rows}


def test_temporal_split_excludes_training_labels_that_cross_holdout():
    report = shadow.run_shadow_experiment(_bundle(), holdout_start="2026-01-05")

    assert report["status"] == "shadow_only"
    assert report["training_label_windows_crossing_holdout_excluded"] == 4
    assert report["holdout_candidate_row_count"] == 8
    assert report["risk_rule_variants"]["relative_waterline"]["variant_diagnostics"]["status"] == "not_run_frozen_threshold_missing"
    assert report["risk_rule_variants"]["baseline"]["missing_return_label_count"] == 1
    assert report["risk_rule_variants"]["baseline"]["missing_risk_label_count"] == 6


def test_factor_family_is_hac_bh_adjusted_and_pruned_only_on_training():
    report = shadow.run_shadow_experiment(
        _bundle(), holdout_start="2026-01-05", relative_waterline_threshold=1.1,
    )
    metrics = report["factor_analysis"]["factor_metrics"]
    q_values = [metrics[name]["train_bh_q"] for name in shadow.FACTOR_NAMES]
    present = [value for value in q_values if value is not None]

    assert len(metrics) == 6
    assert all(0 <= value <= 1 for value in present)
    assert report["factor_analysis"]["selection_contract"]["train_abs_correlation_prune"] == 0.75
    assert report["factor_analysis"]["selection_contract"]["bh_q_max"] == 0.20


def _weight_regression_samples():
    train = []
    holdout = []
    start = date(2026, 1, 1)
    for index in range(12):
        signal = start + timedelta(days=index)
        x1 = float(index - 5.5)
        x2 = float((index * index + 3 * index) % 11 - 5)
        target = 0.01 + 0.002 * x1 - 0.004 * x2
        train.append({
            "signal_date": signal.isoformat(), "label_end_date": (signal + timedelta(days=2)).isoformat(),
            "ret_3d": x1, "ret_5d": x2, "return_3d": target,
        })
    for index, (x1, x2) in enumerate([(-2.0, 1.0), (-1.0, -2.0), (0.5, 2.5), (1.0, -1.0), (2.0, 0.5), (3.0, 2.0)]):
        signal = date(2026, 2, 1) + timedelta(days=index)
        target = 0.01 + 0.002 * x1 - 0.004 * x2
        holdout.append({
            "signal_date": signal.isoformat(), "label_end_date": (signal + timedelta(days=2)).isoformat(),
            "ret_3d": x1, "ret_5d": x2, "return_3d": target,
        })
    return train, holdout


def test_explicit_weight_regression_fits_training_only_and_reports_holdout_baselines():
    train, holdout = _weight_regression_samples()
    result = shadow._weight_regression_diagnostic(
        train, holdout, ["ret_3d", "ret_5d"], holdout_start=date(2026, 2, 1),
        input_cutoff_at="2026-02-10T16:00:00+08:00",
    )
    fitted = {row["feature"]: row for row in result["coefficients"]}

    assert result["status"] == "fit_diagnostic_unvalidated"
    assert result["evidence_status"] == "unvalidated_shadow_diagnostic"
    assert result["training_common_sample_count"] == 12
    assert result["holdout_common_sample_count"] == 6
    assert fitted["ret_3d"]["coefficient_per_original_feature_unit"] == pytest.approx(0.002)
    assert fitted["ret_5d"]["coefficient_per_original_feature_unit"] == pytest.approx(-0.004)
    assert result["holdout_metrics"]["mae"] == pytest.approx(0.0, abs=1e-12)
    assert result["baseline_metrics"]["zero_return"]["sample_count"] == 6
    assert result["baseline_metrics"]["training_mean_intercept_only"]["mae"] > 0
    assert result["validated_research_conclusion"] is False


def test_weight_regression_holdout_labels_do_not_change_training_coefficients():
    train, holdout = _weight_regression_samples()
    original = shadow._weight_regression_diagnostic(
        train, holdout, ["ret_3d", "ret_5d"], holdout_start=date(2026, 2, 1),
        input_cutoff_at="2026-02-10T16:00:00+08:00",
    )
    changed = [dict(row, return_3d=row["return_3d"] + (0.2 if i % 2 else -0.15))
               for i, row in enumerate(holdout)]
    revised = shadow._weight_regression_diagnostic(
        train, changed, ["ret_3d", "ret_5d"], holdout_start=date(2026, 2, 1),
        input_cutoff_at="2026-02-10T16:00:00+08:00",
    )

    assert original["coefficients"] == revised["coefficients"]
    assert original["holdout_metrics"] != revised["holdout_metrics"]


def test_weight_regression_excludes_missing_crossing_and_post_cutoff_labels_without_imputation():
    train, holdout = _weight_regression_samples()
    train.extend([
        {"signal_date": "2026-01-20", "label_end_date": None, "ret_3d": 1, "ret_5d": 2, "return_3d": 0.1},
        {"signal_date": "2026-01-21", "label_end_date": "2026-02-12", "ret_3d": 1, "ret_5d": 2, "return_3d": 0.1},
        {"signal_date": "2026-01-22", "label_end_date": "2026-01-25", "ret_3d": None, "ret_5d": 2, "return_3d": 0.1},
        {"signal_date": "2026-01-30", "label_end_date": "2026-02-02", "ret_3d": 1, "ret_5d": 2, "return_3d": 0.1},
    ])
    holdout.extend([
        {"signal_date": "2026-02-07", "label_end_date": "2026-02-12", "ret_3d": 1, "ret_5d": 2, "return_3d": 0.1},
        {"signal_date": "2026-02-08", "label_end_date": None, "ret_3d": 1, "ret_5d": 2, "return_3d": 0.1},
    ])
    result = shadow._weight_regression_diagnostic(
        train, holdout, ["ret_3d", "ret_5d"], holdout_start=date(2026, 2, 1),
        input_cutoff_at="2026-02-10T16:00:00+08:00",
    )

    assert result["training_common_sample_count"] == 12
    assert result["holdout_common_sample_count"] == 6
    assert result["exclusion_counts"]["missing_label_end_date"] == 2
    assert result["exclusion_counts"]["label_after_input_cutoff"] == 2
    assert result["exclusion_counts"]["missing_return_or_feature"] == 1
    assert result["exclusion_counts"]["label_window_crosses_holdout"] == 1


def test_weight_regression_blocks_cutoff_before_holdout_start():
    train, holdout = _weight_regression_samples()
    result = shadow._weight_regression_diagnostic(
        train, holdout, ["ret_3d", "ret_5d"], holdout_start=date(2026, 2, 1),
        input_cutoff_at="2026-01-31T23:00:00+08:00",
    )
    assert result["status"] == "blocked_input_cutoff_precedes_holdout_start"
    assert result["coefficients"] is None


def test_weight_regression_does_not_accept_same_day_label_before_market_close():
    train, _holdout = _weight_regression_samples()
    cutoff_day_row = {
        "signal_date": "2026-02-01", "label_end_date": "2026-02-10",
        "ret_3d": 1.0, "ret_5d": 2.0, "return_3d": 0.02,
    }
    before_close = shadow._weight_regression_diagnostic(
        train, [cutoff_day_row], ["ret_3d", "ret_5d"], holdout_start=date(2026, 2, 1),
        input_cutoff_at="2026-02-10T14:59:59+08:00",
    )
    at_close = shadow._weight_regression_diagnostic(
        train, [cutoff_day_row], ["ret_3d", "ret_5d"], holdout_start=date(2026, 2, 1),
        input_cutoff_at="2026-02-10T15:00:00+08:00",
    )

    assert before_close["status"] == "insufficient_holdout_common_samples"
    assert before_close["holdout_common_sample_count"] == 0
    assert before_close["exclusion_counts"]["label_after_input_cutoff"] == 1
    assert at_close["status"] == "fit_diagnostic_unvalidated"
    assert at_close["holdout_common_sample_count"] == 1


def test_weight_regression_returns_no_usable_fit_for_no_selection_small_or_singular_samples():
    train, holdout = _weight_regression_samples()
    common = {"holdout_start": date(2026, 2, 1), "input_cutoff_at": "2026-02-10T16:00:00+08:00"}
    assert shadow._weight_regression_diagnostic(train, holdout, [], **common)["status"] == "no_train_selected_features"
    assert shadow._weight_regression_diagnostic(train[:3], holdout, ["ret_3d", "ret_5d"], **common)["status"] == "insufficient_training_common_samples"
    singular = [dict(row, ret_5d=row["ret_3d"]) for row in train]
    assert shadow._weight_regression_diagnostic(singular, holdout, ["ret_3d", "ret_5d"], **common)["status"] == "singular_training_design"


def test_regression_diagnostic_is_opt_in_and_default_report_remains_unchanged():
    bundle = _bundle()
    ordinary = shadow.run_shadow_experiment(bundle, holdout_start="2026-01-05")
    requested = shadow.run_shadow_experiment(
        bundle, holdout_start="2026-01-05", include_weight_regression_diagnostic=True,
    )
    diagnostic = requested["factor_analysis"].pop("historical_weight_regression_diagnostic")

    assert requested == ordinary
    assert diagnostic["status"] in {"no_train_selected_features", "insufficient_training_common_samples", "fit_diagnostic_unvalidated"}


def test_zero_prediction_is_not_a_direction_hit_and_zero_actual_is_outside_direction_denominator():
    result = shadow._regression_metrics([0.0, 0.2, -0.1], [-0.3, 0.0, -0.2])

    assert result["sample_count"] == 3
    assert result["direction_sample_count"] == 1
    assert result["direction_hit_rate"] == 1.0
    zero_baseline = shadow._regression_metrics([0.0, 0.0], [-0.3, 0.0])
    assert zero_baseline["mae"] == pytest.approx(0.15)
    assert zero_baseline["direction_sample_count"] == 0
    assert zero_baseline["direction_hit_rate"] is None


def test_risk_output_discloses_announcement_window_and_uncovered_pledge_data():
    report = shadow.run_shadow_experiment(_bundle(), holdout_start="2026-01-05")
    announcement = report["risk_rule_variants"]["announcement_180d_negative_context"]

    assert announcement["variant_diagnostics"]["lookback_days"] == 180
    assert any("180天公告文本" in note and "pledge_stat" in note and "零风险" in note
               for note in report["limitations"])


def test_shadow_bundle_rejects_fake_or_mismatched_qfq_receipts():
    bundle = _bundle()
    bundle["rows"][0]["source_payload_sha256"] = "0" * 64
    bundle["manifest"]["rows_sha256"] = _hash(bundle["rows"])

    with pytest.raises(shadow.RiskShadowInputError, match="source_receipt_mismatch"):
        shadow.run_shadow_experiment(bundle, holdout_start="2026-01-05")


def test_bh_keeps_fixed_six_factor_family_when_some_factors_are_missing():
    adjusted = shadow._bh_adjust({
        name: value for name, value in zip(shadow.FACTOR_NAMES, [0.01, 0.04, None, None, None, None])
    })

    assert adjusted[shadow.FACTOR_NAMES[0]] == pytest.approx(0.06)
    assert adjusted[shadow.FACTOR_NAMES[1]] == pytest.approx(0.12)
    assert all(adjusted[name] is None for name in shadow.FACTOR_NAMES[2:])


def test_low_price_variant_is_recomputed_after_other_gates_and_keeps_unknowns():
    rows = [
        {"code": "1", "signal_date": "2026-01-05", "other_existing_gates_pass": True,
         "close_price": 1.49, "price_source_verified": True},
        {"code": "2", "signal_date": "2026-01-05", "other_existing_gates_pass": True,
         "close_price": 2.50, "price_source_verified": True,
         "financial_loss_flag": False, "financial_loss_source_verified": True,
         "liquidity_shortfall": False, "liquidity_source_verified": True},
        {"code": "3", "signal_date": "2026-01-05", "other_existing_gates_pass": True,
         "close_price": 2.50, "price_source_verified": True,
         "financial_loss_flag": True, "financial_loss_source_verified": True,
         "liquidity_shortfall": False, "liquidity_source_verified": True},
        {"code": "4", "signal_date": "2026-01-05", "other_existing_gates_pass": True,
         "close_price": 2.50, "price_source_verified": True,
         "financial_loss_flag": False, "financial_loss_source_verified": True,
         "liquidity_shortfall": True, "liquidity_source_verified": True},
        {"code": "5", "signal_date": "2026-01-05", "other_existing_gates_pass": True,
         "close_price": 2.50, "price_source_verified": True,
         "financial_loss_flag": None, "financial_loss_source_verified": False,
         "liquidity_shortfall": False, "liquidity_source_verified": True},
        {"code": "6", "signal_date": "2026-01-05", "other_existing_gates_pass": False,
         "close_price": 10, "price_source_verified": True},
        # A verified reject wins even if the other risk field is unavailable.
        {"code": "7", "signal_date": "2026-01-05", "other_existing_gates_pass": True,
         "close_price": 2.50, "price_source_verified": True,
         "financial_loss_flag": True, "financial_loss_source_verified": True,
         "liquidity_shortfall": None, "liquidity_source_verified": False},
        # A numeric zero is not verified evidence of a boolean negative.
        {"code": "8", "signal_date": "2026-01-05", "other_existing_gates_pass": True,
         "close_price": 2.50, "price_source_verified": True,
         "financial_loss_flag": 0, "financial_loss_source_verified": True,
         "liquidity_shortfall": False, "liquidity_source_verified": True},
    ]

    variants = shadow._variant_membership(rows, None)
    members, diagnostics = variants["price_under_3_yuan"]

    assert members == {("2", "2026-01-05")}
    assert diagnostics["rejected_below_1_5"] == 1
    assert diagnostics["rejected_low_price_loss_or_liquidity"] == 3
    assert diagnostics["unknown_price_or_risk_inputs"] == 2
    assert diagnostics["outside_studied_gate_other_rules_reject"] == 1


def test_relaxed_evidence_variant_ignores_news_count_but_requires_complete_core_inputs():
    core_complete = {
        "core_qfq_complete": True,
        "core_financial_complete": True,
        "core_liquidity_complete": True,
    }
    rows = [
        {**core_complete, "code": "1", "signal_date": "2026-01-05", "other_existing_gates_pass": True,
         "evidence_count": 2, "evidence_count_verified": True},
        {**core_complete, "code": "2", "signal_date": "2026-01-05", "other_existing_gates_pass": False,
         "evidence_count": 9, "evidence_count_verified": True},
        {**core_complete, "code": "3", "signal_date": "2026-01-05", "other_existing_gates_pass": True,
         "evidence_count": None, "evidence_count_verified": False},
        {"code": "4", "signal_date": "2026-01-05", "other_existing_gates_pass": True,
         "core_qfq_complete": True, "core_financial_complete": False,
         "core_liquidity_complete": True, "evidence_count": 2, "evidence_count_verified": True},
    ]

    members, diagnostics = shadow._variant_membership(rows, None)["remove_evidence_5_gate"]

    assert members == {("1", "2026-01-05"), ("3", "2026-01-05")}
    assert diagnostics["added_below_5"] == 1
    assert diagnostics["unknown_evidence_count"] == 1
    assert diagnostics["unknown_core_completeness"] == 1
    assert diagnostics["other_gate_not_pass"] == 1


def test_relative_waterline_requires_other_gates_and_point_in_time_60d_evidence():
    base = {
        "signal_date": "2026-01-05", "other_existing_gates_pass": True,
        "relative_waterline_ratio": 1.2, "relative_waterline_source_verified": True,
        "relative_waterline_window_days": 60, "relative_waterline_cutoff_date": "2026-01-05",
        "relative_waterline_observed_at": "2026-01-05T15:00:00+08:00",
        "relative_waterline_evidence_sha256": "a" * 64,
    }
    rows = [
        {**base, "code": "1"},
        {**base, "code": "2", "other_existing_gates_pass": False},
        {**base, "code": "3", "relative_waterline_observed_at": "2026-01-06T09:00:00+08:00"},
        {**base, "code": "4", "relative_waterline_window_days": 30},
        {**base, "code": "5", "relative_waterline_evidence_sha256": "not-a-hash"},
    ]

    members, diagnostics = shadow._variant_membership(rows, 1.1)["relative_waterline"]

    assert members == {("1", "2026-01-05")}
    assert diagnostics["unknown_relative_waterline"] == 3


def _announcement_row(text: str, published_at: str) -> dict:
    return {
        "code": "000001", "signal_date": "2026-12-24",
        "announcement_window_complete": True, "announcement_window_sha256": "b" * 64,
        "announcements": [{"text": text, "published_at": published_at, "received_at": published_at}],
    }


def test_announcement_variant_uses_180_day_window_risk_terms_and_explicit_negation():
    assert shadow._announcement_risk_state(
        _announcement_row("公司发布减持计划", "2026-12-20")
    )[0] == "risk"
    assert shadow._announcement_risk_state(
        _announcement_row("公司不存在减持计划", "2026-12-20")
    )[0] == "clear"
    # “未披露” is not a denial that the risk exists.
    assert shadow._announcement_risk_state(
        _announcement_row("公司未披露减持计划", "2026-12-20")
    )[0] == "risk"
    assert shadow._announcement_risk_state(
        _announcement_row("公司发布减持计划", "2026-05-01")
    )[0] == "clear"
    for term in ("纪律处分", "保留意见", "非标审计", "持续经营重大不确定性", "爆仓"):
        assert shadow._announcement_risk_state(
            _announcement_row(f"公司公告涉及{term}", "2026-12-20")
        )[0] == "risk", term
    assert shadow._announcement_risk_state(
        _announcement_row("公司审计为无保留意见", "2026-12-20")
    )[0] == "clear"


def test_announcement_variant_does_not_trust_external_boolean_and_unknown_window_stays_unknown():
    row = _announcement_row("公司发布减持计划", "2026-12-20")
    row["announcement_risk_180d"] = False
    assert shadow._announcement_risk_state(row)[0] == "risk"
    row["announcement_window_complete"] = False
    assert shadow._announcement_risk_state(row)[0] == "unknown"


def test_real_announcement_excerpts_respect_denial_scope_and_unknown_third_party_subject():
    # Real source excerpt supplied for 000591. The denial covers the coordinated
    # regulator/department/exchange list and must not be counted as issuer risk.
    denial = _announcement_row(
        "未受过中国证监会处罚及其他有关部门的处罚和证券交易所纪律处分",
        "2026-12-20",
    )
    assert shadow._announcement_risk_state(denial)[0] == "clear"

    # Real source excerpt supplied for 600171 identifies the accounting firm as
    # the actor. Without issuer identity in the excerpt, subject attribution is unknown.
    auditor = _announcement_row(
        "中兴华因执业行为受到证券交易所纪律处分3次",
        "2026-12-20",
    )
    assert shadow._announcement_risk_state(auditor)[0] == "unknown"

    # An explicit issuer subject remains a positive risk finding.
    issuer = _announcement_row("公司受到证券交易所纪律处分", "2026-12-20")
    assert shadow._announcement_risk_state(issuer)[0] == "risk"

    # A negated older clause cannot cancel a later affirmative issuer event.
    later_issuer_event = _announcement_row(
        "公司不存在减持计划。公司收到行政处罚。", "2026-12-20",
    )
    assert shadow._announcement_risk_state(later_issuer_event)[0] == "risk"

    # Mentioning the issuer while attributing discipline to its auditor is not
    # enough to assign the risk to the issuer.
    retained_auditor = _announcement_row(
        "本公司聘请的会计师事务所受到纪律处分。", "2026-12-20",
    )
    assert shadow._announcement_risk_state(retained_auditor)[0] == "unknown"


def test_shadow_outcomes_name_equal_cost_difference_and_report_both_net_minus_gross_benchmarks():
    rows = [
        {"code": "000001", "signal_date": "2026-01-05", "return_3d": 0.10,
         "benchmark_return_3d": 0.04, "primary_benchmark_return_3d": 0.05,
         "secondary_benchmark_return_3d": 0.02, "risk_label": True},
        {"code": "000002", "signal_date": "2026-01-05", "return_3d": 0.02,
         "benchmark_return_3d": 0.00, "primary_benchmark_return_3d": 0.01,
         "secondary_benchmark_return_3d": 0.03, "risk_label": True},
        {"code": "000003", "signal_date": "2026-01-05", "return_3d": None,
         "benchmark_return_3d": None, "primary_benchmark_return_3d": None,
         "secondary_benchmark_return_3d": None, "risk_label": None},
    ]
    selected = {("000001", "2026-01-05")}

    result = shadow._variant_outcomes(rows, selected, set(), None)

    assert result["mean_candidate_net_return_30bps"] == pytest.approx(0.097)
    assert result["mean_benchmark_net_return_30bps"] == pytest.approx(0.037)
    assert result["mean_equal_cost_difference_gross_equivalent"] == pytest.approx(0.06)
    assert "mean_net_excess_30bps" not in result
    assert result["mean_primary_net_minus_gross_benchmark_30bps"] == pytest.approx(0.047)
    assert result["mean_secondary_net_minus_gross_benchmark_30bps"] == pytest.approx(0.077)


def test_risk_positive_denominator_is_common_holdout_and_selected_count_is_numerator():
    rows = [
        {"code": "000001", "signal_date": "2026-01-05", "risk_label": True},
        {"code": "000002", "signal_date": "2026-01-05", "risk_label": True},
        {"code": "000003", "signal_date": "2026-01-05", "risk_label": False},
        {"code": "000004", "signal_date": "2026-01-05", "risk_label": None},
    ]

    one_hit = shadow._variant_outcomes(rows, {("000001", "2026-01-05")}, set(), None)
    no_hits = shadow._variant_outcomes(rows, set(), set(), None)
    zero_positive = shadow._variant_outcomes(
        [{"code": "000005", "signal_date": "2026-01-05", "risk_label": False}], set(), set(), None,
    )

    assert one_hit["risk_label_count"] == no_hits["risk_label_count"] == 2
    assert one_hit["selected_risk_positive_count"] == 1
    assert one_hit["risk_miss_count"] == 1
    assert one_hit["risk_positive_leak_through_rate"] == 0.5
    assert no_hits["selected_risk_positive_count"] == 0
    assert no_hits["risk_miss_count"] == 0
    assert no_hits["risk_positive_leak_through_rate"] == 0
    assert one_hit["missing_risk_label_count"] == no_hits["missing_risk_label_count"] == 1
    assert zero_positive["risk_label_count"] == 0
    assert zero_positive["risk_positive_leak_through_rate"] is None


def test_risk_rule_detection_uses_only_explicit_rule_rejections_and_common_holdout_denominator():
    rows = [
        # A risk-labelled candidate rejected by this rule is a detected positive.
        {"code": "000001", "signal_date": "2026-01-05", "risk_label": True,
         "other_existing_gates_pass": True, "close_price": 1.0,
         "price_source_verified": True},
        # A risk-labelled candidate that passes the rule leaks through if selected.
        {"code": "000002", "signal_date": "2026-01-05", "risk_label": True,
         "other_existing_gates_pass": True, "close_price": 10.0,
         "price_source_verified": True},
        # Unknown price evidence is not a detected risk.
        {"code": "000003", "signal_date": "2026-01-05", "risk_label": True,
         "other_existing_gates_pass": True, "close_price": None,
         "price_source_verified": False},
        # Rejection by a different existing gate is not credited to this rule.
        {"code": "000004", "signal_date": "2026-01-05", "risk_label": True,
         "other_existing_gates_pass": False, "close_price": 1.0,
         "price_source_verified": True},
        # A rule rejection with a known negative label is a false positive, not recall.
        {"code": "000005", "signal_date": "2026-01-05", "risk_label": False,
         "other_existing_gates_pass": True, "close_price": 1.0,
         "price_source_verified": True},
        # Missing ground truth is counted in coverage but not detection success.
        {"code": "000006", "signal_date": "2026-01-05", "risk_label": None,
         "other_existing_gates_pass": True, "close_price": 1.0,
         "price_source_verified": True},
    ]
    members, diagnostics = shadow._variant_membership(rows, None)["price_under_3_yuan"]
    result = shadow._variant_outcomes(
        rows, members, set(), diagnostics, variant_name="price_under_3_yuan",
    )

    assert members == {("000002", "2026-01-05")}
    assert result["risk_label_count"] == 4
    assert result["missing_risk_label_count"] == 1
    assert result["risk_miss_count"] == 1
    assert result["risk_positive_leak_through_rate"] == 0.25
    assert result["risk_rule_flagged_candidate_count"] == 3
    assert result["risk_rule_flagged_labelled_candidate_count"] == 2
    assert result["risk_rule_detected_risk_positive_count"] == 1
    assert result["risk_rule_detection_recall"] == 0.25
    assert result["selected_risk_positive_rate"] == 1.0


def test_other_rejection_or_unrun_shadow_does_not_claim_risk_detection():
    rows = [
        {"code": "000001", "signal_date": "2026-01-05", "risk_label": True,
         "other_existing_gates_pass": False, "close_price": 1.0,
         "price_source_verified": True},
        {"code": "000002", "signal_date": "2026-01-05", "risk_label": None,
         "other_existing_gates_pass": True, "close_price": None,
         "price_source_verified": False},
    ]
    result = shadow._variant_outcomes(
        rows, set(), set(), None, variant_name="price_under_3_yuan",
    )
    unrun = shadow._variant_outcomes(rows, set(), set(), None, variant_name="remove_evidence_5_gate")

    assert result["risk_rule_detected_risk_positive_count"] is None
    assert result["risk_rule_detection_status"] == "insufficient_verified_rule_state"
    assert result["risk_rule_evaluable_candidate_count"] == 0
    assert result["risk_rule_unknown_candidate_count"] == 1
    assert result["risk_rule_ineligible_candidate_count"] == 1
    assert result["risk_rule_detection_recall"] is None
    assert result["risk_positive_leak_through_rate"] is None
    assert unrun["risk_rule_detection_status"] == "not_applicable_no_risk_rule_state"
    assert unrun["risk_rule_detection_recall"] is None


def test_not_run_threshold_variant_keeps_every_derived_metric_unknown():
    rows = [
        {"code": "000001", "signal_date": "2026-01-05", "risk_label": True,
         "return_3d": 0.1, "benchmark_return_3d": 0.0},
        {"code": "000002", "signal_date": "2026-01-05", "risk_label": False,
         "return_3d": -0.1, "benchmark_return_3d": 0.0},
    ]
    members, diagnostics = shadow._variant_membership(rows, None)["relative_waterline"]
    result = shadow._variant_outcomes(
        rows, members, {("000001", "2026-01-05")}, diagnostics,
        variant_name="relative_waterline",
    )

    assert diagnostics["status"] == "not_run_frozen_threshold_missing"
    assert result["variant_status"] == "not_run"
    assert result["candidate_count"] is None
    assert result["risk_label_count"] == 1  # Holdout denominator remains observable.
    assert result["selected_risk_positive_count"] is None
    assert result["risk_miss_count"] is None
    assert result["risk_positive_leak_through_rate"] is None
    assert result["risk_rule_detection_status"] == "not_run_frozen_threshold_missing"
    assert result["risk_rule_detection_recall"] is None
    assert result["added_vs_baseline_count"] is None


def test_cli_receipt_verifier_reads_test_isolated_immutable_qfq_batch(tmp_path, monkeypatch):
    from data_store import connection, data_coverage_repo

    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "receipt.sqlite"))
    connection.reset_for_testing()
    frame = pd.DataFrame({
        "timestamps": ["2026-01-02 00:00:00"],
        "open": [9.9], "high": [10.2], "low": [9.8], "close": [10.1],
        "volume": [100.0], "amount": [1000.0],
    })
    batch_id = data_coverage_repo.record_observation_and_merge(
        code="000001", frequency="1d", source="eastmoney",
        adjustment_contract={
            "provider": "eastmoney", "adjustment_mode": "qfq", "parameters": {"fqt": "1"},
            "basis_reference_status": "known", "basis_reference": "2026-01-02",
        },
        requested_start="20260102", requested_end="20260102",
        received_at="2026-01-02T16:00:00+08:00", frame=frame,
    )
    metadata, _bars = data_coverage_repo.load_observation_batch(batch_id)
    row = {
        "code": "000001", "signal_date": "2026-01-02", "label_end_date": None,
        "source_batch_id": batch_id, "source_payload_sha256": metadata["payload_sha256"],
        "adjustment_mode": "qfq", "source_verified": True,
    }
    bundle = {
        "schema": shadow.INPUT_SCHEMA,
        "manifest": {
            "input_cutoff_at": "2026-01-02T16:01:00+08:00",
            "source_batches": [{
                "batch_id": batch_id, "payload_sha256": metadata["payload_sha256"],
                "adjustment_mode": "qfq", "verified": True, "code": "000001",
            }],
            "rows_sha256": _hash([row]),
        },
        "rows": [row],
    }
    try:
        result = shadow.verify_local_ohlcv_receipts(bundle)
    finally:
        connection.reset_for_testing()

    assert result["verified"] is True
    assert result["checked_batch_count"] == 1
