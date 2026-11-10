from __future__ import annotations

from analysis.research.industry_breadth_observation import build_industry_breadth_definition
from analysis.research.paired_feature_assembler import assemble_research_feature_rows
from analysis.research.paired_trial_manifest import build_paired_sample_manifest
from research.knowledge_graph.contracts import sha256_json
from research.knowledge_graph.factor_observation import build_factor_observation


ANCHOR = "2026-10-01T15:00:00+08:00"
LABEL = "a" * 64


def _p0_definition():
    return {
        "schema_version": 1,
        "revision": 1,
        "factor_version_id": "return_3d:daily-p0-v1",
        "factor_id": "return_3d",
        "factor_version": "daily-p0-v1",
        "lifecycle_status": "research",
        "review_status": "pending",
        "definition": {"kind": "past_return", "research_only": True},
        "inputs": [{"kind": "daily_bar", "required": True}],
        "calculation": {"operator": "numeric_identity", "version": "numeric-identity-v1"},
        "missing_policy": {"default": "unknown", "zero_only_with_complete_source_coverage": True},
        "normalization": {"operator": "none", "version": "none-v1"},
        "interaction_terms": [],
        "source_refs": [{"source_id": "synthetic-provider"}],
        "code_sha256": "b" * 64,
        "knowledge_at": "2026-09-30T12:00:00+08:00",
        "time_precision": "instant",
    }


def _observation(definition, value: float):
    breadth = definition.get("factor_id") == "industry_breadth_3d"
    payload = build_factor_observation(
        definition,
        instrument_id="000001",
        anchor_at=ANCHOR,
        available_at=ANCHOR,
        raw_value=value,
        input_refs=[{"kind": "coverage_manifest" if breadth else "source_document", "sha256": "c" * 64}],
        source_coverage_complete=breadth,
    )
    return {
        "record_id": payload["observation_id"],
        "revision": payload["revision"],
        "payload_sha256": sha256_json(payload),
        "created_at": ANCHOR,
        "payload": payload,
    }


def _row(side: str, observations):
    return {
        "anchor_at": ANCHOR,
        "instrument_id": "000001",
        "target_version": "next_3_valid_stock_bars_v1",
        "label_status": "matured",
        "label_sha256": LABEL,
        "feature_available": True,
        "feature_input_sha256": ("d" if side == "m0" else "e") * 64,
        "row_sha256": ("f" if side == "m0" else "0") * 64,
        "factor_observations": observations,
    }


def _spec(feature_ids, factor_versions, manifest):
    return {
        "schema_version": 1,
        "revision": 1,
        "trial_version_id": "trial-" + ("m1" if "industry_breadth_3d" in feature_ids else "m0"),
        "trial_id": "paired-trial",
        "trial_version": 1,
        "status": "draft",
        "target_version": "next_3_valid_stock_bars_v1",
        "feature_set_version": "features-v1",
        "feature_ids": feature_ids,
        "factor_versions": factor_versions,
        "factor_set_version": "factors-v1",
        "pipeline_code_sha256": "9" * 64,
        "fit_data_cutoff": "2026-10-01T16:00:00+08:00",
        "transform_spec": {"version": "transform-v1"},
        "missing_spec": {"version": "missing-v1"},
        "normalization_spec": {"version": "normalization-v1"},
        "interaction_spec": {"version": "interaction-v1"},
        "training_config": {"method": "logistic_l2_full_batch_v1"},
        "baseline_ids": ["B0"],
        "evaluation_protocol_id": "paired-v1",
        "random_seed": 17,
        "frozen_at": None,
        "spec_sha256": "0" * 64,
        "metadata": {"common_manifest_sha256": manifest["manifest_sha256"]},
    }


def _manifest():
    return build_paired_sample_manifest(
        paired_experiment_id="paired-assembler-v1",
        label_version="next_3_valid_stock_bars_v1",
        m0_rows=[{"anchor_at": ANCHOR, "instrument_id": "000001", "target_version": "next_3_valid_stock_bars_v1", "label_status": "matured", "label_sha256": LABEL, "feature_available": True, "feature_input_sha256": "1" * 64, "row_sha256": "2" * 64}],
        m1_rows=[{"anchor_at": ANCHOR, "instrument_id": "000001", "target_version": "next_3_valid_stock_bars_v1", "label_status": "matured", "label_sha256": LABEL, "feature_available": True, "feature_input_sha256": "3" * 64, "row_sha256": "4" * 64}],
        shared_design={},
    )


def test_assembler_keeps_m0_and_m1_as_research_only_rows():
    manifest = _manifest()
    p0 = _p0_definition()
    breadth = build_industry_breadth_definition(code_sha256="5" * 64, knowledge_at="2026-09-30T12:00:00+08:00", source_refs=[{"source_id": "synthetic-provider"}])
    m0_spec = _spec(["return_3d"], {"return_3d": "daily-p0-v1"}, manifest)
    m1_spec = _spec(["return_3d", "industry_breadth_3d"], {"return_3d": "daily-p0-v1", "industry_breadth_3d": "industry-breadth-pit-v1"}, manifest)
    m0_row = _row("m0", [_observation(p0, 0.02)])
    m1_row = _row("m1", [_observation(p0, 0.02), _observation(breadth, 1.0)])

    result0 = assemble_research_feature_rows(trial_spec=m0_spec, manifest=manifest, source_rows=[m0_row], factor_definitions=[p0], side="m0")
    result1 = assemble_research_feature_rows(trial_spec=m1_spec, manifest=manifest, source_rows=[m1_row], factor_definitions=[p0, breadth], side="m1")

    assert result0["status"] == "ready"
    assert result1["status"] == "ready"
    assert result0["assembled_n"] == result1["assembled_n"] == 1
    assert result1["formal_chain_touched"] is False
    assert result1["raw_score_eligible"] is False


def test_missing_m1_breadth_observation_blocks_that_paired_sample():
    manifest = _manifest()
    p0 = _p0_definition()
    breadth = build_industry_breadth_definition(code_sha256="5" * 64, knowledge_at="2026-09-30T12:00:00+08:00", source_refs=[{"source_id": "synthetic-provider"}])
    m1_spec = _spec(["return_3d", "industry_breadth_3d"], {"return_3d": "daily-p0-v1", "industry_breadth_3d": "industry-breadth-pit-v1"}, manifest)
    result = assemble_research_feature_rows(
        trial_spec=m1_spec,
        manifest=manifest,
        source_rows=[_row("m1", [_observation(p0, 0.02)])],
        factor_definitions=[p0, breadth],
        side="m1",
    )

    assert result["status"] == "blocked"
    assert result["assembled_n"] == 0
    assert "feature_missing_or_duplicate:industry_breadth_3d" in result["exclusion_reasons"]


def test_tampered_observation_payload_hash_is_not_accepted():
    manifest = _manifest()
    p0 = _p0_definition()
    m0_spec = _spec(["return_3d"], {"return_3d": "daily-p0-v1"}, manifest)
    ledger = _observation(p0, 0.02)
    ledger["payload_sha256"] = "a" * 64
    result = assemble_research_feature_rows(
        trial_spec=m0_spec,
        manifest=manifest,
        source_rows=[_row("m0", [ledger])],
        factor_definitions=[p0],
        side="m0",
    )

    assert result["status"] == "blocked"
    assert "observation_ledger_identity_or_clock_invalid:return_3d" in result["exclusion_reasons"]
