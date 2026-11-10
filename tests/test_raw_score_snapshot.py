from __future__ import annotations

from analysis.research.raw_score_snapshot import build_raw_score_candidate_snapshot
from research.knowledge_graph.contracts import forecast_snapshot_artifact_error, sha256_json


def _manifest():
    files = [{"path": "synthetic_pipeline.py", "sha256": "a" * 64}]
    manifest = {
        "status": "complete",
        "pipeline_version": "synthetic-pipeline-v1",
        "expected_file_count": 1,
        "hashed_file_count": 1,
        "failures": {},
        "files": files,
    }
    manifest["pipeline_code_sha256"] = sha256_json({"version": manifest["pipeline_version"], "files": files})
    return manifest


def _build(**overrides):
    kwargs = {
        "instrument_id": "000001",
        "anchor_at": "2026-10-01T15:00:00+08:00",
        "created_at": "2026-10-01T15:01:00+08:00",
        "target_version": "next_3_valid_stock_bars_v1",
        "model_version": "m1-candidate-v1",
        "factor_set_version": "m1-factors-v1",
        "candidate_model_snapshot_id": "model-snapshot-1",
        "raw_score": 0.42,
        "input_refs": [{"kind": "factor_observation", "sha256": "b" * 64}],
        "feature_values": {"return_3d": 0.02, "industry_breadth_3d": 0.5},
        "retrieval_snapshot": {"status": "not_requested"},
        "pipeline_manifest": _manifest(),
        "request_id": "paired-run-1",
    }
    kwargs.update(overrides)
    return build_raw_score_candidate_snapshot(**kwargs)


def test_candidate_snapshot_is_immutable_directionless_and_artifact_bound():
    result = _build()
    snapshot = result["snapshot"]

    assert result["status"] == "candidate_score_only"
    assert result["formal_chain_touched"] is False
    assert snapshot["output_status"] == "abstain"
    assert snapshot["direction"] == "unknown"
    assert snapshot["calibration_status"] == "uncalibrated"
    assert snapshot["metadata"]["raw_score"] == 0.42
    assert snapshot["metadata"]["probability"] is None
    assert forecast_snapshot_artifact_error(snapshot) is None


def test_same_request_reuses_exact_snapshot_identity():
    first = _build()
    second = _build()

    assert first["snapshot"]["snapshot_id"] == second["snapshot"]["snapshot_id"]
    assert first["snapshot_sha256"] == second["snapshot_sha256"]


def test_nonfinite_score_or_manifest_hash_cannot_create_candidate_snapshot():
    assert _build(raw_score=float("nan"))["status"] == "unavailable"
    broken = _manifest()
    broken["pipeline_code_sha256"] = "f" * 64
    result = _build(pipeline_manifest=broken)
    assert result["status"] == "unavailable"
    assert result["snapshot"] is None
