from __future__ import annotations

from analysis.research.paired_trial_manifest import (
    build_paired_sample_manifest,
    validate_paired_trial_specs,
)


LABEL = "a" * 64


def _row(anchor: str, code: str, side: str, *, available: bool = True, label: str = LABEL):
    return {
        "anchor_at": anchor,
        "instrument_id": code,
        "target_version": "next_3_valid_stock_bars_v1",
        "label_status": "matured",
        "label_sha256": label,
        "feature_available": available,
        "feature_input_sha256": ("b" if side == "m0" else "c") * 64,
        "row_sha256": ("d" if side == "m0" else "e") * 64,
    }


def _manifest(m0, m1):
    return build_paired_sample_manifest(
        paired_experiment_id="m0-m1-20261111",
        label_version="next_3_valid_stock_bars_v1",
        m0_rows=m0,
        m1_rows=m1,
        shared_design={
            "fit_data_cutoff": "2026-10-01T00:00:00Z",
            "train_rowset_sha256": "1" * 64,
            "validation_roster_sha256": "2" * 64,
            "confirmation_roster_sha256": "3" * 64,
            "universe_roster_sha256": "4" * 64,
        },
    )


def test_common_manifest_is_deterministic_and_excludes_nonintersection():
    left = [_row("2026-10-01T08:00:00Z", "000001", "m0"), _row("2026-10-02T08:00:00Z", "000002", "m0")]
    right = [_row("2026-10-01T08:00:00Z", "000001", "m1"), _row("2026-10-03T08:00:00Z", "000003", "m1")]

    result = _manifest(left, right)
    again = _manifest(list(reversed(left)), list(reversed(right)))

    assert result["status"] == "partial"
    assert result["paired_n"] == 1
    assert result["excluded_n"] == 2
    assert result["exclusion_reasons"] == {"m0_row_missing": 1, "m1_row_missing": 1}
    assert result["common_rowset_sha256"] == again["common_rowset_sha256"]
    assert result["manifest_sha256"] == again["manifest_sha256"]


def test_label_or_feature_mismatch_never_enters_common_rows():
    left = [_row("2026-10-01T08:00:00Z", "000001", "m0")]
    right = [_row("2026-10-01T08:00:00Z", "000001", "m1", available=False, label="f" * 64)]

    result = _manifest(left, right)

    assert result["status"] == "blocked"
    assert result["paired_n"] == 0
    assert result["excluded_n"] == 2
    assert "label_hash_mismatch" in result["reason_codes"]
    assert "m1_feature_unavailable" in result["reason_codes"]


def _spec(feature_ids, factor_versions, metadata):
    return {
        "schema_version": 1,
        "revision": 1,
        "trial_version_id": "trial-" + ("m1" if "industry_breadth_3d" in feature_ids else "m0"),
        "trial_id": "paired-trial",
        "trial_version": 1,
        "status": "draft",
        "target_version": "next_3_valid_stock_bars_v1",
        "feature_set_version": "features-" + ("m1" if "industry_breadth_3d" in feature_ids else "m0"),
        "feature_ids": feature_ids,
        "factor_versions": factor_versions,
        "factor_set_version": "factors-v1",
        "pipeline_code_sha256": "9" * 64,
        "fit_data_cutoff": "2026-10-01T00:00:00Z",
        "transform_spec": {"version": "transform-v1"},
        "missing_spec": {"version": "missing-v1"},
        "normalization_spec": {"version": "normalization-v1"},
        "interaction_spec": {"version": "interaction-v1"},
        "training_config": {"method": "logistic_l2_full_batch_v1"},
        "baseline_ids": ["B0"],
        "evaluation_protocol_id": "paired-probability-v1",
        "random_seed": 17,
        "frozen_at": None,
        "spec_sha256": "0" * 64,
        "metadata": metadata,
    }


def test_m0_m1_specs_require_shared_design_and_only_m1_gets_breadth():
    manifest = _manifest([_row("2026-10-01T08:00:00Z", "000001", "m0")], [_row("2026-10-01T08:00:00Z", "000001", "m1")])
    common = {
        "paired_experiment_id": manifest["paired_experiment_id"],
        "common_manifest_sha256": manifest["manifest_sha256"],
        "fit_data_cutoff": "2026-10-01T00:00:00Z",
        "train_rowset_sha256": "1" * 64,
        "validation_roster_sha256": "2" * 64,
        "confirmation_roster_sha256": "3" * 64,
        "universe_roster_sha256": "4" * 64,
    }
    m0 = _spec(["return_3d"], {"return_3d": "daily-p0-v1"}, common)
    m1 = _spec(["return_3d", "industry_breadth_3d"], {"return_3d": "daily-p0-v1", "industry_breadth_3d": "industry-breadth-pit-v1"}, common)

    result = validate_paired_trial_specs(m0, m1, manifest=manifest)

    assert result["status"] == "ready"
    assert result["paired_n"] == 1


def test_missing_common_manifest_hash_blocks_trial_pair():
    manifest = _manifest([_row("2026-10-01T08:00:00Z", "000001", "m0")], [_row("2026-10-01T08:00:00Z", "000001", "m1")])
    common = {
        "paired_experiment_id": manifest["paired_experiment_id"],
        "fit_data_cutoff": "2026-10-01T00:00:00Z",
        "train_rowset_sha256": "1" * 64,
        "validation_roster_sha256": "2" * 64,
        "confirmation_roster_sha256": "3" * 64,
        "universe_roster_sha256": "4" * 64,
    }
    m0 = _spec(["return_3d"], {"return_3d": "daily-p0-v1"}, common)
    m1 = _spec(["return_3d", "industry_breadth_3d"], {"return_3d": "daily-p0-v1", "industry_breadth_3d": "industry-breadth-pit-v1"}, common)

    result = validate_paired_trial_specs(m0, m1, manifest=manifest)

    assert result["status"] == "blocked"
    assert "m0_common_manifest_hash_mismatch" in result["reason_codes"]
    assert "m1_common_manifest_hash_mismatch" in result["reason_codes"]


def test_m0_extra_feature_is_rejected_instead_of_becoming_a_new_baseline():
    manifest = _manifest([_row("2026-10-01T08:00:00Z", "000001", "m0")], [_row("2026-10-01T08:00:00Z", "000001", "m1")])
    common = {
        "paired_experiment_id": manifest["paired_experiment_id"],
        "common_manifest_sha256": manifest["manifest_sha256"],
        "fit_data_cutoff": "2026-10-01T00:00:00Z",
        "train_rowset_sha256": "1" * 64,
        "validation_roster_sha256": "2" * 64,
        "confirmation_roster_sha256": "3" * 64,
        "universe_roster_sha256": "4" * 64,
    }
    m0 = _spec(["return_3d", "return_5d"], {"return_3d": "daily-p0-v1", "return_5d": "daily-p0-v1"}, common)
    m1 = _spec(["return_3d", "industry_breadth_3d"], {"return_3d": "daily-p0-v1", "industry_breadth_3d": "industry-breadth-pit-v1"}, common)
    result = validate_paired_trial_specs(m0, m1, manifest=manifest)
    assert result["status"] == "blocked"
    assert "m0_baseline_must_be_single_return_3d" in result["reason_codes"]
