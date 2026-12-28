from __future__ import annotations

import pytest

from analysis.forecast_review_v2 import build_versioned_paired_review


def _row(code, day, horizon, pred, actual, momentum=None, *, status="scored", verified=True):
    return {
        "code": code, "signal_date": day, "horizon": horizon,
        "predicted_pp": pred, "actual_pp": actual,
        "momentum5_predicted_pp": momentum,
        "pair_status": status, "source_verified": verified,
    }


def test_v2_review_preserves_requested_denominator_and_pairs_momentum_on_same_slots():
    rows = [
        _row("000001", "2026-12-01", 1, 1.0, 1.2, 2.0),
        _row("000002", "2026-12-01", 1, -2.0, 0.7, 1.0),
        _row("000003", "2026-12-02", 1, 0.2, -0.3),
        {"code": "000004", "signal_date": "2026-12-02", "horizon": 1,
         "pair_status": "pending", "source_verified": False,
         "pair_reason": "label_unmatured"},
    ]
    report = build_versioned_paired_review(rows, requested_denominator=4)
    assert report["schema_version"] == "lumo-forecast-paired-review-v2"
    assert report["diagnostic_status"] == "shadow_descriptive_only"
    assert report["requested_denominator"] == 4
    assert report["valid_pair_denominator"] == 3
    assert report["unpaired_reason_counts"] == {"label_unmatured": 1}
    band = next(item for item in report["neutral_band_sensitivity"]
                if item["neutral_band_abs_pp"] == 1.5)
    assert band["valid_pair_denominator"] == 3
    assert band["coverage"] == pytest.approx(0.75)
    assert band["momentum5_paired_denominator"] == 2
    assert band["model_category_hits_on_common_pairs"] == 1
    assert band["momentum5_category_hits_on_common_pairs"] == 1
    assert band["model_wins_ties_losses"] == {"wins": 1, "ties": 0, "losses": 1}
    assert band["directional_denominator"] == 0
    assert band["pure_directional_denominator"] == 3
    assert band["pure_directional_hits"] == 1
    assert band["pure_directional_accuracy_nonzero_only"] == pytest.approx(1 / 3)
    assert band["binary_50pct_reference_only"] is True
    assert band["directional_accuracy_non_neutral"] is None
    assert report["model_formula_or_admission_changed"] is False


def test_v2_rejects_duplicate_slots_and_neutral_band_above_shadow_contract():
    row = _row("000001", "2026-12-01", 1, 1.0, 1.2, 1.0)
    report = build_versioned_paired_review([row, row], requested_denominator=2)
    assert report["valid_pair_denominator"] == 0
    assert report["duplicate_pair_key_n"] == 2
    with pytest.raises(ValueError, match="neutral_band"):
        build_versioned_paired_review([row], requested_denominator=1,
                                      neutral_bands_pp=(0.0, 1.5001))


def test_v2_reports_exact_flat_counts_separate_from_nonzero_direction_pairs():
    rows = [
        _row("000001", "2026-12-01", 1, 0.0, 0.0),
        _row("000002", "2026-12-01", 1, 1.0, 0.0),
        _row("000003", "2026-12-02", 1, -1.0, 0.7),
    ]
    report = build_versioned_paired_review(rows, requested_denominator=3)
    band = next(item for item in report["neutral_band_sensitivity"]
                if item["neutral_band_abs_pp"] == 1.5)
    assert band["exact_flat_counts"] == {
        "predicted_flat": 1, "actual_flat": 2, "both_flat": 1, "one_side_flat": 1,
    }
    assert band["pure_directional_denominator"] == 1
    assert band["pure_directional_hits"] == 0
