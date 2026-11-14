"""Pending numerical-unit tests; mocked admission gates do not prove PIT acceptance."""
import math

import pytest

from research.knowledge_graph import factor_model as fm


@pytest.mark.parametrize("magnitude,rate,expected", [
    (1.0, 0.1, "candidate"),
    (1e308, 10.0, "not_confirmed"),  # coefficient update overflow
    (1e155, 1.0, "not_confirmed"),  # finite coefficient, overflowing next dot product
])
def test_fit_numerics_preserve_denominator_and_reject_invalid_model(monkeypatch, magnitude, rate, expected):
    stamp = "2026-10-01T00:00:00Z"
    code_hash = "a" * 64
    # Only the numerical solver is under test. Admission/schema gates have
    # separate integration tests; no database, network or real model is used.
    monkeypatch.setattr(fm, "validate_record", lambda kind, value: value)
    monkeypatch.setattr(fm, "pit_availability", lambda *args: (True, "available"))
    monkeypatch.setattr(fm, "validate_preregistration", lambda *args, **kwargs: {
        "candidate_direction_rule": {
            "rule_id": "raw_logit_threshold_v1", "version": "numeric-test-v1",
            "threshold": 0.0, "tie_policy": "abstain",
        },
    })
    monkeypatch.setattr(fm, "forecast_snapshot_artifact_error", lambda value: None)
    monkeypatch.setattr(fm, "_trial_preprocessing_contract_blockers", lambda *args: [])
    monkeypatch.setattr(fm, "pipeline_code_manifest", lambda: {
        "status": "complete", "pipeline_code_sha256": code_hash,
    })
    monkeypatch.setattr(fm, "fit_feature_preprocessor", lambda *args, **kwargs: (
        [[magnitude], [-magnitude]],
        {"transformed_feature_ids": ["f"], "preprocessor_sha256": "b" * 64},
    ))
    spec = {
        "status": "frozen", "fit_data_cutoff": stamp, "pipeline_code_sha256": code_hash,
        "frozen_at": stamp,
        "training_config": {"method": "logistic_l2_full_batch_v1", "minimum_samples": 2,
                            "learning_rate": rate, "l2_lambda": 0.0, "iterations": 2},
        "feature_ids": ["f"], "factor_versions": {"f": "v1"}, "target_version": "target",
        "trial_version_id": "trial", "spec_sha256": "c" * 64, "factor_set_version": "v1",
        "normalization_spec": {}, "interaction_spec": {}, "transform_spec": {}, "missing_spec": {},
    }
    definition = {
        "factor_version_id": "f-v1", "revision": 1, "factor_id": "f", "factor_version": "v1",
        "review_status": "approved", "lifecycle_status": "trial", "calculation": {"version": "v1"},
        "missing_policy": {}, "normalization": {}, "interaction_terms": [],
    }
    def row(payload, identity):
        return {"record_id": identity, "revision": 1, "payload": payload,
                "payload_sha256": fm.sha256_json(payload), "created_at": stamp}
    samples = []
    for i, direction in enumerate(("up", "down")):
        obs = {"observation_id": str(i), "revision": 1, "factor_id": "f", "factor_version": "v1",
               "factor_status": "trial", "transform_version": "v1", "instrument_id": "stock",
               "anchor_at": stamp, "availability": "available", "value": float(i)}
        obs_row = row(obs, str(i))
        refs = [{"record_type": "factor_observation", "record_id": str(i), "revision": 1,
                 "payload_sha256": obs_row["payload_sha256"]}]
        snapshot = {"snapshot_id": str(i), "target_version": "target", "instrument_id": "stock",
                    "anchor_at": stamp, "created_at": stamp, "metadata": {"input_refs": refs}}
        label = {"status": "matured", "direction": direction, "target_version": "target", "snapshot_id": str(i)}
        samples.append({"sample_id": str(i), "instrument_id": "stock", "anchor_at": stamp,
                        "label_event": label, "label_record_created_at": stamp,
                        "label_record_payload_sha256": fm.sha256_json(label),
                        "forecast_snapshot": snapshot, "snapshot_record_created_at": stamp,
                        "snapshot_record_payload_sha256": fm.sha256_json(snapshot),
                        "snapshot_input_refs": refs, "factor_observations": [obs_row]})
    result = fm.fit_logistic_candidate(samples, trial_spec=spec,
                                      factor_definitions=[row(definition, "f-v1")], created_at=stamp)
    assert result["status"] == expected
    denominator = result["denominator"]
    assert denominator["requested_samples"] == denominator["eligible_training_rows"] == 2
    assert denominator["up_labels"] == denominator["down_labels"] == 1
    assert denominator["excluded"] == {}
    if expected == "not_confirmed":
        assert result["reason"] == "training_numeric_nonfinite"
        assert result["model_snapshot"] is None
    else:
        model = result["model_snapshot"]
        assert all(math.isfinite(value) for value in model["weights"].values())
        assert model["metadata"]["calibration_status"] == "unknown"


def test_service_preserves_fit_failure_without_appending_model(monkeypatch):
    from research.knowledge_graph import service as svc

    from tests.test_knowledge_graph_t4_model_snapshot_pit import _frozen_trial_payload_for_cutoff
    from datetime import datetime, timezone

    spec = _frozen_trial_payload_for_cutoff("trial", datetime(2026, 10, 1, tzinfo=timezone.utc))

    class ReadOnlyStore:
        def get_record(self, *args):
            return {"record_type": "trial_spec", "record_id": "trial", "payload": spec}

        def iter_records(self, *args):
            return iter(())

        def append(self, *args):
            pytest.fail("failed numerical fit must not append a model")

    # Exercise result propagation/storage branching, not ledger admission.
    monkeypatch.setattr(svc.KnowledgeGraphStore, "record_ledger_integrity",
                        staticmethod(lambda row: (True, "valid")))
    monkeypatch.setattr(svc.KnowledgeGraphStore, "record_pit_availability",
                        staticmethod(lambda *args: (True, "available")))
    monkeypatch.setattr(svc, "validate_record", lambda kind, payload: payload)
    failure = {"status": "not_confirmed", "reason": "training_numeric_nonfinite",
               "model_snapshot": None, "denominator": {"requested_samples": 2,
               "eligible_training_rows": 2, "up_labels": 1, "down_labels": 1}}
    monkeypatch.setattr(svc, "fit_logistic_candidate", lambda *args, **kwargs: failure)
    service = object.__new__(svc.KnowledgeGraphResearchService)
    service.store = ReadOnlyStore()
    monkeypatch.setattr(service, "_now", lambda: "2026-10-02T00:00:00Z")
    result = service.fit_trial_candidate("trial")
    assert result["reason"] == "training_numeric_nonfinite"
    assert result["model_snapshot"] is None
    assert "stored_model" not in result
    assert result["denominator"]["requested_samples"] == 2
    assert result["denominator"]["source_assembly"] == result["source_assembly"]
