from __future__ import annotations

from analysis.research.paired_probability_evaluator import evaluate_paired_probability
from analysis.research.raw_score_snapshot import build_raw_score_candidate_snapshot
from research.knowledge_graph.contracts import sha256_json


ANCHOR = "2026-10-01T15:00:00+08:00"
ROSTER = "a" * 64


def _manifest():
    files = [{"path": "synthetic_pipeline.py", "sha256": "a" * 64}]
    result = {"status": "complete", "pipeline_version": "synthetic-v1", "expected_file_count": 1, "hashed_file_count": 1, "failures": {}, "files": files}
    result["pipeline_code_sha256"] = sha256_json({"version": result["pipeline_version"], "files": files})
    return result


def _snapshot(method: str, raw_score: float):
    result = build_raw_score_candidate_snapshot(
        instrument_id="000001", anchor_at=ANCHOR, created_at="2026-10-01T15:01:00+08:00",
        target_version="next_3_valid_stock_bars_v1", model_version=method,
        factor_set_version=method + "-factors", candidate_model_snapshot_id=method + "-model",
        raw_score=raw_score, input_refs=[{"kind": "factor_observation", "sha256": "b" * 64}],
        feature_values={"return_3d": 0.02}, retrieval_snapshot={"status": "not_requested"},
        pipeline_manifest=_manifest(), request_id="paired-eval-1",
    )
    snapshot = result["snapshot"]
    snapshot["metadata"]["universe_roster_sha256"] = ROSTER
    return {"record_id": snapshot["snapshot_id"], "revision": snapshot["revision"], "payload_sha256": sha256_json(snapshot), "payload": snapshot}


def _label(direction: str = "up", *, status: str = "matured"):
    snapshot_id = "label-source-1"
    payload = {
        "schema_version": 1, "revision": 1,
        "label_id": sha256_json({"snapshot_id": snapshot_id, "target_version": "next_3_valid_stock_bars_v1"}),
        "snapshot_id": snapshot_id, "target_version": "next_3_valid_stock_bars_v1",
        "bar_dates": ["2026-10-02", "2026-10-05", "2026-10-06"] if status == "matured" else [],
        "bar_sha256s": ["1" * 64, "2" * 64, "3" * 64] if status == "matured" else [],
        "actual_session_span": 3 if status == "matured" else 0,
        "return_value": 0.1 if status == "matured" else None,
        "direction": direction if status == "matured" else "unknown",
        "status": status,
        "matured_at": "2026-10-06T16:00:00+08:00" if status == "matured" else None,
        "missing_reason": None if status == "matured" else "synthetic_immature",
    }
    return {"record_id": payload["label_id"], "revision": 1, "payload_sha256": sha256_json(payload), "payload": payload}


def _row(m0, m1, label=None, *, roster=ROSTER):
    return {"slot_id": "slot-1", "instrument_id": "000001", "anchor_at": ANCHOR, "universe_roster_sha256": roster, "m0": m0, "m1": m1, "label": label or _label()}


def test_evaluator_computes_only_descriptive_paired_brier_and_keeps_probability_private():
    result = evaluate_paired_probability(
        paired_experiment_id="paired-eval-1", trial_version_id="trial-m1", target_version="next_3_valid_stock_bars_v1",
        rows=[_row(_snapshot("m0", -0.4), _snapshot("m1", 0.8))], sampling_seed=17,
        created_at="2026-10-06T17:00:00+08:00",
    )

    assert result["status"] == "descriptive_only"
    assert result["metrics"]["requested_slots"] == 1
    assert result["metrics"]["paired_scored_rows"] == 1
    assert result["metrics"]["delta_brier_m1_minus_m0"] < 0
    assert result["evaluation_record"]["metadata"]["probability_status"] == "uncalibrated_evaluation_only"
    assert result["paired_rows"][0]["p_eval_m0"] is not None


def test_roster_mismatch_or_immature_label_stays_out_of_pair_without_fill():
    result = evaluate_paired_probability(
        paired_experiment_id="paired-eval-1", trial_version_id="trial-m1", target_version="next_3_valid_stock_bars_v1",
        rows=[_row(_snapshot("m0", -0.4), _snapshot("m1", 0.8), _label(status="immature"), roster="b" * 64)],
        sampling_seed=17, created_at="2026-10-06T17:00:00+08:00",
    )

    assert result["status"] == "not_evaluable"
    assert result["metrics"]["paired_scored_rows"] == 0
    assert result["metrics"]["mature_labels"] == 0
    assert result["missing_by_reason"]["paired_roster_hash_mismatch"] == 1


def test_corrupt_snapshot_ledger_is_counted_and_not_partially_scored():
    m0 = _snapshot("m0", -0.4)
    m0["payload_sha256"] = "f" * 64
    result = evaluate_paired_probability(
        paired_experiment_id="paired-eval-1", trial_version_id="trial-m1", target_version="next_3_valid_stock_bars_v1",
        rows=[_row(m0, _snapshot("m1", 0.8))], sampling_seed=17,
        created_at="2026-10-06T17:00:00+08:00",
    )

    assert result["status"] == "not_evaluable"
    assert result["metrics"]["m0_feature_available"] == 0
    assert result["metrics"]["paired_scored_rows"] == 0
    assert result["missing_by_reason"]["m0_snapshot_ledger_hash_mismatch"] == 1
