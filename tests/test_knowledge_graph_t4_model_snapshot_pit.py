"""T4 regression tests for model-ledger integrity and forecast-anchor isolation."""
from __future__ import annotations

import hashlib
from json import JSONDecodeError
import shutil
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from research.knowledge_graph.contracts import sha256_json, trial_spec_digest, validate_record
from research.knowledge_graph.factor_model import (
    _observation_transform_matches_definition,
    _trial_preprocessing_contract_blockers,
)
from research.knowledge_graph.feature_preprocessing import (
    apply_feature_preprocessor,
    fit_feature_preprocessor,
    validate_feature_preprocessing_specs,
)
from research.knowledge_graph.forecast import _candidate_model_score
from research.knowledge_graph.service import (
    KnowledgeGraphResearchService,
    _load_factor_observation_refs,
    _latest_ledger_rows_asof,
)
from research.knowledge_graph.pipeline_manifest import pipeline_code_manifest
from research.knowledge_graph.store import KnowledgeGraphStore, StorageBoundaryError
from research.knowledge_graph.view import render_research_index


WORKING_ROOT = Path(__file__).resolve().parents[1]
KG_ROOT = WORKING_ROOT / "lab_tmp" / "knowledge_graph" / "t4-model-snapshot-tests"


def test_candidate_factor_transform_must_match_known_frozen_definition_version():
    definition = {"calculation": {"version": "numeric-log1p-v1"}}

    assert _observation_transform_matches_definition(
        {"transform_version": "numeric-log1p-v1"}, definition,
    ) is True
    assert _observation_transform_matches_definition(
        {"transform_version": "numeric-identity-v1"}, definition,
    ) is False
    assert _observation_transform_matches_definition(
        {"transform_version": "unknown"}, {"calculation": {"version": "unknown"}},
    ) is False
    assert _observation_transform_matches_definition(
        {"transform_version": "numeric-log1p-v1"}, {"calculation": {}},
    ) is False


def test_candidate_fit_accepts_only_versioned_preprocessing_rules_it_applies():
    spec = {
        "feature_ids": ["factor-a"],
        "transform_spec": {"version": "factor-transform-v1", "operator": "factor_definition_calculation"},
        "missing_spec": {"version": "missing-v1", "policy": "preserve_observation_availability"},
        "normalization_spec": {"version": "normalization-v1", "operator": "none"},
        "interaction_spec": {"version": "interaction-v1", "operator": "none", "terms": []},
    }
    definition = {
        "factor_id": "factor-a",
        "missing_policy": {"default": "unknown", "zero_only_with_complete_source_coverage": True},
        "normalization": {"operator": "none", "version": "none-v1"},
        "interaction_terms": [],
    }

    assert _trial_preprocessing_contract_blockers(spec, {"factor-a": definition}) == []

    normalized_spec = {
        **spec,
        "normalization_spec": {
            "version": "zscore-v1", "operator": "zscore_train_population_v1",
            "ddof": 0, "zero_variance": "unit_scale",
        },
    }
    assert _trial_preprocessing_contract_blockers(normalized_spec, {"factor-a": definition}) == []

    interaction_spec = {
        **spec,
        "feature_ids": ["factor-a", "factor-b"],
        "interaction_spec": {
            "version": "pairwise-v1", "operator": "pairwise_product_v1",
            "terms": [{"left": "factor-a", "right": "factor-b"}],
        },
    }
    two_definitions = {
        "factor-a": definition,
        "factor-b": {**definition, "factor_id": "factor-b"},
    }
    assert _trial_preprocessing_contract_blockers(interaction_spec, two_definitions) == []
    unsupported = {**normalized_spec, "normalization_spec": {"version": "zscore-v1", "operator": "zscore"}}
    assert any(
        item.startswith("feature_preprocessing_spec_unsupported:")
        for item in _trial_preprocessing_contract_blockers(unsupported, {"factor-a": definition})
    )
    with pytest.raises(ValueError, match="interaction_terms_must_be_canonical_order"):
        validate_feature_preprocessing_specs(
            ["factor-a", "factor-b", "factor-c"],
            {"version": "normalization-v1", "operator": "none"},
            {
                "version": "pairwise-v1", "operator": "pairwise_product_v1",
                "terms": [
                    {"left": "factor-a", "right": "factor-b"},
                    {"left": "factor-b", "right": "factor-c"},
                    {"left": "factor-a", "right": "factor-c"},
                ],
            },
        )


def test_preprocessor_fits_population_zscore_and_pairwise_product_for_train_rows():
    transformed, artifact = fit_feature_preprocessor(
        ["factor-a", "factor-b"],
        [[1.0, 3.0], [3.0, 7.0]],
        normalization_spec={
            "version": "zscore-v1", "operator": "zscore_train_population_v1",
            "ddof": 0, "zero_variance": "unit_scale",
        },
        interaction_spec={
            "version": "pairwise-v1", "operator": "pairwise_product_v1",
            "terms": [{"left": "factor-a", "right": "factor-b"}],
        },
    )

    assert transformed == [[-1.0, -1.0, 1.0], [1.0, 1.0, 1.0]]
    assert artifact["normalization"]["means"] == {"factor-a": 2.0, "factor-b": 5.0}
    assert artifact["normalization"]["scales"] == {"factor-a": 1.0, "factor-b": 2.0}
    assert artifact["normalization"]["fit_row_count"] == 2
    assert apply_feature_preprocessor({"factor-a": 3.0, "factor-b": 7.0}, artifact) == {
        "factor-a": 1.0,
        "factor-b": 1.0,
        artifact["transformed_feature_ids"][2]: 1.0,
    }


def test_preprocessor_zero_variance_uses_frozen_unit_scale_and_rejects_tampering():
    _rows, artifact = fit_feature_preprocessor(
        ["constant"],
        [[4.0], [4.0]],
        normalization_spec={
            "version": "zscore-v1", "operator": "zscore_train_population_v1",
            "ddof": 0, "zero_variance": "unit_scale",
        },
        interaction_spec={"version": "none-v1", "operator": "none", "terms": []},
    )

    assert artifact["normalization"]["scales"] == {"constant": 1.0}
    assert apply_feature_preprocessor({"constant": 9.0}, artifact) == {"constant": 5.0}
    tampered = {**artifact, "normalization": {**artifact["normalization"], "means": {"constant": 0.0}}}
    with pytest.raises(ValueError, match="preprocessor_hash_invalid"):
        apply_feature_preprocessor({"constant": 9.0}, tampered)


def test_candidate_forecast_score_reuses_fitted_preprocessor_artifact():
    _rows, preprocessor = fit_feature_preprocessor(
        ["factor-a", "factor-b"],
        [[1.0, 3.0], [3.0, 7.0]],
        normalization_spec={
            "version": "zscore-v1", "operator": "zscore_train_population_v1",
            "ddof": 0, "zero_variance": "unit_scale",
        },
        interaction_spec={
            "version": "pairwise-v1", "operator": "pairwise_product_v1",
            "terms": [{"left": "factor-a", "right": "factor-b"}],
        },
    )
    interaction_id = preprocessor["transformed_feature_ids"][2]
    now = datetime.now(timezone.utc)
    anchor = (now + timedelta(days=1)).isoformat()
    payload = _model_payload(now)
    payload["weights"] = {
        "factor-a": 1.0, "factor-b": 1.0, interaction_id: 2.0, "__intercept__": 0.0,
    }
    payload["metadata"].update({
        "feature_preprocessor": preprocessor,
        "feature_preprocessor_sha256": preprocessor["preprocessor_sha256"],
        "_kg_ledger_created_at": now.isoformat(),
    })

    scored = _candidate_model_score(
        payload,
        {
            "factor_version": "factor-set-v1",
            "eligible_for_model": True,
            "values": {"factor-a": 3.0, "factor-b": 7.0},
            "availability": {"factor-a": True, "factor-b": True},
        },
        anchor_at=anchor,
        expected_pipeline_code_sha256="a" * 64,
    )

    assert scored["status"] == "candidate_score_only"
    assert scored["raw_score"] == 4.0
    assert scored["feature_preprocessor_sha256"] == preprocessor["preprocessor_sha256"]
    assert scored["direction"] == "up"
    assert scored["direction_rule"] == payload["metadata"]["candidate_direction_rule"]
    assert scored["probability"] is None

    payload["metadata"]["candidate_direction_rule"]["threshold"] = 4.0
    payload["metadata"]["direction_threshold"] = 4.0
    tied = _candidate_model_score(
        payload,
        {"factor_version": "factor-set-v1", "eligible_for_model": True,
         "values": {"factor-a": 3.0, "factor-b": 7.0},
         "availability": {"factor-a": True, "factor-b": True}},
        anchor_at=anchor,
        expected_pipeline_code_sha256="a" * 64,
    )
    assert tied["direction"] == "abstain"
    assert tied["probability"] is None

    missing_preprocessor = {**payload, "metadata": dict(payload["metadata"])}
    missing_preprocessor["metadata"].pop("feature_preprocessor")
    assert _candidate_model_score(
        missing_preprocessor,
        {
            "factor_version": "factor-set-v1", "eligible_for_model": True,
            "values": {"factor-a": 3.0, "factor-b": 7.0},
            "availability": {"factor-a": True, "factor-b": True},
        },
        anchor_at=anchor,
        expected_pipeline_code_sha256="a" * 64,
    )["reason"] == "candidate_model_preprocessor_missing_or_hash_mismatch"


def _model_payload(now: datetime) -> dict:
    trained_through = (now - timedelta(hours=3)).astimezone(timezone.utc).isoformat()
    return {
        "schema_version": 1,
        "revision": 1,
        "weight_snapshot_id": "t4-model-" + uuid.uuid4().hex,
        "factor_set_version": "factor-set-v1",
        "method_version": "logistic_l2_full_batch_v1",
        "trained_through": trained_through,
        "created_at": now.astimezone(timezone.utc).isoformat(),
        "weights": {"factor-a": 0.25, "__intercept__": -0.1},
        "sample_count": 20,
        "training_input_sha256": sha256_json(["training-input"]),
        "code_sha256": "a" * 64,
        "status": "trial",
        "metadata": {
            "trial_version_id": "t4-trial",
            "trial_spec_sha256": "b" * 64,
            "pipeline_code_sha256": "a" * 64,
            "target_version": "next_3_valid_stock_bars_v1",
            "probability_status": "uncalibrated",
            "calibration_status": "unknown",
            "candidate_direction_rule": {
                "rule_id": "raw_logit_threshold_v1", "version": "t4-v1",
                "threshold": 0.0, "tie_policy": "abstain",
            },
            "direction_threshold": 0.0,
        },
    }


def _frozen_trial_payload(now: datetime) -> dict:
    frozen_at = (now - timedelta(hours=4)).astimezone(timezone.utc).isoformat()
    fit_cutoff = (now - timedelta(hours=3)).astimezone(timezone.utc).isoformat()
    preregistration = {
        "protocol_id": "t4-test-protocol", "protocol_version": "v1",
        "registered_at": frozen_at,
        "evaluation_start": (now - timedelta(hours=2)).astimezone(timezone.utc).isoformat(),
        "evaluation_end": (now + timedelta(days=1)).astimezone(timezone.utc).isoformat(),
        "evaluation_anchors": [(now - timedelta(hours=1)).astimezone(timezone.utc).isoformat()],
        "diagnostic_only_ranges": [],
        "source_lock_sha256": "d" * 64, "embedding_model_sha256": "e" * 64,
        "index_snapshot_sha256": "f" * 64, "candidate_code_sha256": "a" * 64,
        "method_versions": {key: f"{key}-v1" for key in ("B0", "B1", "B2", "candidate")},
        "label_version": "next_3_valid_stock_bars_v1",
        "universe_policy": {
            "sample_size": 1000, "selection": "sha256_rank_asof",
            "shortfall": "fail_no_top_up",
        },
        "coverage_floors": {"full_slot": 0.1, "mature_label": 0.1},
        "maximum_reverse_rate_upper_bound": 0.1,
        "candidate_direction_rule": {
            "rule_id": "raw_logit_threshold_v1", "version": "t4-v1",
            "threshold": 0.0, "tie_policy": "abstain",
        },
        "abstention_policy": {"version": "abstention-v1", "rules": ["record_only"]},
        "statistical_method": {
            "method_id": "t4-test-method", "version": "v1",
            "review_status": "pending_review",
        },
    }
    payload = {
        "schema_version": 1, "revision": 1,
        "trial_version_id": "t4-trial", "trial_id": "t4-trial", "trial_version": 1,
        "status": "frozen", "target_version": "next_3_valid_stock_bars_v1",
        "feature_set_version": "features-v1", "feature_ids": ["factor-a"],
        "factor_versions": {"factor-a": "v1"}, "factor_set_version": "factor-set-v1",
        "pipeline_code_sha256": "a" * 64,
        "fit_data_cutoff": fit_cutoff,
        "transform_spec": {"version": "transform-v1"},
        "missing_spec": {"version": "missing-v1"},
        "normalization_spec": {"version": "normalization-v1"},
        "interaction_spec": {"version": "interaction-v1"},
        "training_config": {"method": "logistic_l2_full_batch_v1"},
        "baseline_ids": ["B0"], "evaluation_protocol_id": "protocol-v1",
        "random_seed": 17, "frozen_at": frozen_at, "spec_sha256": "0" * 64,
        "metadata": {"preregistration": preregistration},
    }
    payload["spec_sha256"] = trial_spec_digest(payload)
    return payload


def _frozen_trial_payload_for_cutoff(trial_id: str, cutoff: datetime) -> dict:
    """Build a complete frozen preregistration whose fit cutoff is exact."""
    spec = _frozen_trial_payload(cutoff + timedelta(hours=3))
    spec["trial_version_id"] = trial_id
    spec["trial_id"] = trial_id
    spec["spec_sha256"] = trial_spec_digest(spec)
    return spec


def _install_trial_ledger_clock_readback(store, created_at: str) -> None:
    """Give the model-loader test a trial row that predates its fit cutoff."""
    original_get_record = store.get_record

    def get_record(record_type: str, record_id: str):
        row = original_get_record(record_type, record_id)
        if record_type == "trial_spec" and row is not None:
            row = {**row, "created_at": created_at}
        return row

    store.get_record = get_record


@pytest.fixture
def research_store():
    root = KG_ROOT / uuid.uuid4().hex
    try:
        yield KnowledgeGraphStore(root)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_candidate_model_load_requires_valid_ledger_and_returns_exact_proof(research_store):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    anchor = (now + timedelta(days=1)).isoformat()
    payload = _model_payload(now)
    trial = _frozen_trial_payload(now)
    payload["metadata"]["trial_spec_sha256"] = trial["spec_sha256"]
    store.append("trial_spec", trial, pit_anchor_at=anchor)
    _install_trial_ledger_clock_readback(
        store, (now - timedelta(hours=4)).astimezone(timezone.utc).isoformat(),
    )
    store.append("factor_weight_snapshot", payload, pit_anchor_at=anchor)

    model, reason = service._load_candidate_model_snapshot(
        payload["weight_snapshot_id"], anchor_at=anchor,
    )

    assert reason is None
    assert model["weight_snapshot_id"] == payload["weight_snapshot_id"]
    assert model["metadata"]["_kg_ledger_payload_sha256"] == sha256_json(payload)
    assert model["metadata"]["_kg_ledger_created_at"]


def test_candidate_model_load_rejects_frozen_trial_hash_mismatch(research_store):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    anchor = (now + timedelta(days=1)).isoformat()
    trial = _frozen_trial_payload(now)
    store.append("trial_spec", trial, pit_anchor_at=anchor)
    payload = _model_payload(now)
    payload["metadata"]["trial_spec_sha256"] = "c" * 64
    store.append("factor_weight_snapshot", payload, pit_anchor_at=anchor)

    model, reason = service._load_candidate_model_snapshot(
        payload["weight_snapshot_id"], anchor_at=anchor,
    )

    assert model is None
    assert reason == "candidate_model_trial_spec_binding_mismatch"


@pytest.mark.parametrize("binding_field", ["factor_set_version", "target_version"])
def test_candidate_model_load_rejects_trial_feature_or_target_mismatch(research_store, binding_field):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    anchor = (now + timedelta(days=1)).isoformat()
    trial = _frozen_trial_payload(now)
    payload = _model_payload(now)
    payload["metadata"]["trial_spec_sha256"] = trial["spec_sha256"]
    if binding_field == "factor_set_version":
        payload["factor_set_version"] = "different-factor-set"
    else:
        payload["metadata"]["target_version"] = "different-target"
    store.append("trial_spec", trial, pit_anchor_at=anchor)
    store.append("factor_weight_snapshot", payload, pit_anchor_at=anchor)

    model, reason = service._load_candidate_model_snapshot(
        payload["weight_snapshot_id"], anchor_at=anchor,
    )

    assert model is None
    assert reason == "candidate_model_trial_spec_binding_mismatch"


def test_candidate_model_load_rejects_training_cutoff_different_from_frozen_trial(research_store):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    anchor = (now + timedelta(days=1)).isoformat()
    trial = _frozen_trial_payload(now)
    store.append("trial_spec", trial, pit_anchor_at=anchor)
    payload = _model_payload(now)
    payload["metadata"]["trial_spec_sha256"] = trial["spec_sha256"]
    payload["trained_through"] = (now - timedelta(hours=2)).isoformat()
    store.append("factor_weight_snapshot", payload, pit_anchor_at=anchor)

    model, reason = service._load_candidate_model_snapshot(
        payload["weight_snapshot_id"], anchor_at=anchor,
    )

    assert model is None
    assert reason == "candidate_model_trial_cutoff_mismatch"


def test_candidate_model_load_rejects_trial_registered_after_training_cutoff(research_store):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    anchor = (now + timedelta(days=1)).isoformat()
    trial = _frozen_trial_payload(now)
    payload = _model_payload(now)
    payload["metadata"]["trial_spec_sha256"] = trial["spec_sha256"]
    # The payload and ledger both exist before the forecast anchor, but the
    # trial row is appended now, after this model's three-hour-old fit cutoff.
    store.append("trial_spec", trial, pit_anchor_at=anchor)
    store.append("factor_weight_snapshot", payload, pit_anchor_at=anchor)

    model, reason = service._load_candidate_model_snapshot(
        payload["weight_snapshot_id"], anchor_at=anchor,
    )

    assert model is None
    assert reason == (
        "candidate_model_trial_spec_not_available_asof_training_cutoff:"
        "record_created_after_anchor"
    )


def test_candidate_model_load_rejects_trial_without_valid_preregistration(research_store):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    anchor = (now + timedelta(days=1)).isoformat()
    trial = _frozen_trial_payload(now)
    trial["metadata"] = {"preregistration": {"protocol_id": "incomplete"}}
    trial["spec_sha256"] = trial_spec_digest(trial)
    payload = _model_payload(now)
    payload["metadata"]["trial_spec_sha256"] = trial["spec_sha256"]
    store.append("trial_spec", trial, pit_anchor_at=anchor)
    store.append("factor_weight_snapshot", payload, pit_anchor_at=anchor)

    model, reason = service._load_candidate_model_snapshot(
        payload["weight_snapshot_id"], anchor_at=anchor,
    )

    assert model is None
    assert reason == "candidate_model_trial_spec_preregistration_invalid"


@pytest.mark.parametrize("read_error", [
    sqlite3.OperationalError("private database path"),
    PermissionError("private storage path"),
    StorageBoundaryError("private boundary path"),
    JSONDecodeError("invalid stored ledger JSON", "{", 0),
])
def test_candidate_model_snapshot_read_errors_fail_closed_without_details(read_error):
    class ReadFailStore:
        def get_record(self, *_args, **_kwargs):
            raise read_error

    service = object.__new__(KnowledgeGraphResearchService)
    service.store = ReadFailStore()
    model, reason = service._load_candidate_model_snapshot(
        "model", anchor_at="2026-10-01T00:00:00Z",
    )
    assert model is None
    assert reason == "candidate_model_snapshot_read_failed"
    assert str(read_error) not in reason


def test_candidate_model_trial_spec_corrupt_read_fails_closed_without_details(research_store, monkeypatch):
    service = KnowledgeGraphResearchService(research_store)
    now = datetime.now(timezone.utc)
    anchor = (now + timedelta(days=1)).isoformat()
    payload = _model_payload(now)
    research_store.append("factor_weight_snapshot", payload, pit_anchor_at=anchor)
    original_get_record = research_store.get_record

    def fail_trial_spec_read(record_type, record_id, revision=None):
        if record_type == "trial_spec":
            raise JSONDecodeError("invalid trial JSON", "{", 0)
        return original_get_record(record_type, record_id, revision)

    monkeypatch.setattr(research_store, "get_record", fail_trial_spec_read)

    model, reason = service._load_candidate_model_snapshot(
        payload["weight_snapshot_id"], anchor_at=anchor,
    )

    assert model is None
    assert reason == "candidate_model_trial_spec_read_failed"
    assert "invalid trial JSON" not in reason


def test_candidate_model_load_rejects_payload_hash_mismatch(research_store, monkeypatch):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    anchor = (now + timedelta(days=1)).isoformat()
    payload = _model_payload(now)
    store.append("factor_weight_snapshot", payload, pit_anchor_at=anchor)
    original_get_record = store.get_record

    def tampered_get_record(record_type, record_id, revision=None):
        row = original_get_record(record_type, record_id, revision)
        if row and record_type == "factor_weight_snapshot":
            row = dict(row)
            row["payload"] = dict(row["payload"])
            row["payload"]["weights"] = {"factor-a": 999.0, "__intercept__": -0.1}
        return row

    monkeypatch.setattr(store, "get_record", tampered_get_record)
    model, reason = service._load_candidate_model_snapshot(
        payload["weight_snapshot_id"], anchor_at=anchor,
    )

    assert model is None
    assert reason == "candidate_model_snapshot_ledger_invalid:ledger_payload_hash_mismatch"


def test_candidate_model_load_rejects_model_created_after_forecast_anchor(research_store):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    future_anchor = (now + timedelta(days=1)).isoformat()
    payload = _model_payload(now)
    store.append("factor_weight_snapshot", payload, pit_anchor_at=future_anchor)

    model, reason = service._load_candidate_model_snapshot(
        payload["weight_snapshot_id"], anchor_at=(now - timedelta(days=1)).isoformat(),
    )

    assert model is None
    assert reason == "candidate_model_snapshot_not_available_asof_anchor:record_created_after_anchor"


def test_candidate_fit_rejects_corrupt_frozen_trial_spec_ledger_before_training(research_store, monkeypatch):
    service = KnowledgeGraphResearchService(research_store)
    trial_id = "corrupt-trial-spec"
    row = {
        "record_type": "trial_spec",
        "record_id": trial_id,
        "revision": 1,
        "schema_version": 1,
        "payload": {},
        "payload_sha256": "0" * 64,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    monkeypatch.setattr(research_store, "get_record", lambda record_type, record_id, revision=None: row)

    result = service.fit_trial_candidate(trial_id)

    assert result["status"] == "not_confirmed"
    assert result["reason"].startswith("frozen_trial_spec_ledger_invalid:")


def test_candidate_fit_corrupt_trial_json_keeps_unknown_denominator(research_store, monkeypatch):
    service = KnowledgeGraphResearchService(research_store)

    def corrupt_trial_read(record_type, _record_id, revision=None):
        if record_type == "trial_spec":
            raise JSONDecodeError("private corrupt trial", "{secret", 1)
        return None

    monkeypatch.setattr(research_store, "get_record", corrupt_trial_read)
    result = service.fit_trial_candidate("damaged-trial")

    assert result["status"] == "not_confirmed"
    assert result["reason"] == "frozen_trial_spec_read_failed"
    assert result["requested_samples"] is None
    assert result["eligible_samples"] is None
    assert result["source_assembly"]["scan_status"] == "not_started"
    assert result["source_assembly"]["denominator_status"] == "unknown"
    assert "private corrupt trial" not in str(result)
    assert "secret" not in str(result)


@pytest.mark.parametrize(("preregistration_state", "expected_reason"), [
    ("incomplete", "frozen_trial_spec_preregistration_invalid"),
    ("code_mismatch", "frozen_trial_spec_preregistration_code_mismatch"),
])
def test_candidate_fit_rejects_invalid_preregistration_before_scanning_training_rows(
    research_store, monkeypatch, preregistration_state, expected_reason,
):
    service = KnowledgeGraphResearchService(research_store)
    now = datetime.now(timezone.utc)
    trial = _frozen_trial_payload(now)
    cutoff = now + timedelta(hours=2)
    trial["fit_data_cutoff"] = cutoff.isoformat()
    registration = trial["metadata"]["preregistration"]
    registration["evaluation_start"] = (cutoff + timedelta(hours=1)).isoformat()
    registration["evaluation_anchors"] = [(cutoff + timedelta(hours=2)).isoformat()]
    registration["evaluation_end"] = (cutoff + timedelta(hours=3)).isoformat()
    if preregistration_state == "incomplete":
        trial["metadata"] = {"preregistration": {"protocol_id": "incomplete"}}
    else:
        registration["candidate_code_sha256"] = "c" * 64
    trial["spec_sha256"] = trial_spec_digest(trial)
    research_store.append(
        "trial_spec", trial,
        pit_anchor_at=(cutoff + timedelta(hours=4)).isoformat(),
    )

    scanned = []

    def fail_if_training_scan_starts(*_args, **_kwargs):
        scanned.append(True)
        raise sqlite3.OperationalError("training scan must not start")

    monkeypatch.setattr(research_store, "iter_records", fail_if_training_scan_starts)
    result = service.fit_trial_candidate(trial["trial_version_id"])

    assert result["status"] == "not_confirmed"
    assert result["reason"] == expected_reason
    assert result["requested_samples"] == 0
    assert result["eligible_samples"] == 0
    assert scanned == []


def test_candidate_fit_rejection_preserves_complete_source_scan_and_unknown_fit_denominator(
    research_store, monkeypatch,
):
    service = KnowledgeGraphResearchService(research_store)
    now = datetime.now(timezone.utc)
    trial = _frozen_trial_payload(now)
    trial["training_config"] = {
        "method": "logistic_l2_full_batch_v1", "minimum_samples": 1,
        "learning_rate": 0.1, "l2_lambda": 0.01, "iterations": 2,
    }
    trial["spec_sha256"] = trial_spec_digest(trial)
    research_store.append(
        "trial_spec", trial,
        pit_anchor_at=(now + timedelta(days=1)).isoformat(),
    )
    _install_trial_ledger_clock_readback(
        research_store, (now - timedelta(hours=5)).astimezone(timezone.utc).isoformat(),
    )
    monkeypatch.setattr(
        "research.knowledge_graph.factor_model.pipeline_code_manifest",
        lambda: {"status": "complete", "pipeline_code_sha256": "a" * 64},
    )

    result = service.fit_trial_candidate(trial["trial_version_id"])

    assert result["status"] == "not_confirmed"
    assert result["reason"] == "candidate_fit_rejected:ValueError"
    assert result["requested_samples"] == 0
    assert result["eligible_samples"] is None
    assert result["denominator"]["requested_samples"] == 0
    assert result["denominator"]["eligible_training_rows"] is None
    assert result["denominator"]["fit_status"] == "rejected_before_row_validation"
    assert result["source_assembly"]["scan_status"] == "complete"
    assert result["source_assembly"]["denominator_status"] == "complete"
    assert result["source_assembly"]["model_fit_denominator_status"] == "partial_unknown"
    assert result["model_snapshot"] is None
    assert result["stored_model"] is None


def test_candidate_model_validation_failure_is_not_confirmed_and_not_persisted(
    research_store, monkeypatch,
):
    service = KnowledgeGraphResearchService(research_store)
    now = datetime.now(timezone.utc)
    trial = _frozen_trial_payload(now)
    research_store.append(
        "trial_spec", trial,
        pit_anchor_at=(now + timedelta(days=1)).isoformat(),
    )
    _install_trial_ledger_clock_readback(
        research_store, (now - timedelta(hours=5)).astimezone(timezone.utc).isoformat(),
    )
    monkeypatch.setattr(
        "research.knowledge_graph.service.fit_logistic_candidate",
        lambda *_args, **_kwargs: {
            "status": "candidate", "reason": "research_only",
            "requested_samples": 0, "eligible_samples": 0,
            "denominator": {"requested_samples": 0, "eligible_training_rows": 0},
            "model_snapshot": {"metadata": {}},
        },
    )
    original_validate_record = validate_record

    def reject_candidate_snapshot(record_type, payload):
        if record_type == "factor_weight_snapshot":
            raise ValueError("isolated invalid candidate snapshot")
        return original_validate_record(record_type, payload)

    monkeypatch.setattr("research.knowledge_graph.service.validate_record", reject_candidate_snapshot)

    result = service.fit_trial_candidate(trial["trial_version_id"])

    assert result["status"] == "not_confirmed"
    assert result["reason"] == "candidate_model_validation_failed:ValueError"
    assert result["denominator"]["requested_samples"] == 0
    assert result["denominator"]["eligible_training_rows"] == 0
    assert result["denominator"]["model_persistence_status"] == "rejected_before_persist"
    assert result["source_assembly"]["denominator_status"] == "complete"
    assert result["source_assembly"]["model_validation_failure_class"] == "ValueError"
    assert result["model_snapshot"] is None
    assert result["stored_model"] is None


@pytest.mark.parametrize("read_error", [
    sqlite3.OperationalError("private database path"),
    PermissionError("private storage path"),
])
def test_candidate_fit_trial_spec_read_failure_keeps_sample_denominator_unknown(read_error):
    class ReadFailStore:
        def get_record(self, *_args, **_kwargs):
            raise read_error

    service = object.__new__(KnowledgeGraphResearchService)
    service.store = ReadFailStore()
    result = service.fit_trial_candidate("trial")

    assert result["status"] == "not_confirmed"
    assert result["reason"] == "frozen_trial_spec_read_failed"
    assert result["requested_samples"] is None
    assert result["eligible_samples"] is None
    assert result["source_assembly"]["denominator_status"] == "unknown"
    assert result["source_assembly"]["failed_stage"] == "trial_spec"
    assert "private database path" not in str(result)


@pytest.mark.parametrize("read_error", [
    sqlite3.OperationalError("private database path"),
    PermissionError("private storage path"),
    StorageBoundaryError("private boundary path"),
])
def test_factor_observation_reference_storage_errors_remain_counted_exclusions(read_error):
    class ReadFailStore:
        def get_record(self, *_args, **_kwargs):
            raise read_error

    refs = [{"record_type": "factor_observation", "record_id": "obs", "revision": 1,
             "payload_sha256": "a" * 64}]
    rows, counts = _load_factor_observation_refs(
        ReadFailStore(), refs, anchor_at="2026-10-01T00:00:00Z",
        training_cutoff="2026-10-02T00:00:00Z",
    )
    assert rows == []
    assert counts["references_seen"] == 1
    assert counts["observation_ref_read_failed"] == 1


def test_candidate_fit_model_append_failure_returns_unconfirmed_with_denominator(monkeypatch):
    from research.knowledge_graph import service as svc
    from research.knowledge_graph.store import ImmutableConflict

    cutoff_at = datetime(2026, 10, 1, tzinfo=timezone.utc)
    spec = _frozen_trial_payload_for_cutoff("trial", cutoff_at)

    class AppendFailStore:
        def get_record(self, *_args, **_kwargs):
            return {"record_type": "trial_spec", "record_id": "trial", "payload": spec}

        def iter_records(self, *_args, **_kwargs):
            return iter(())

        def append(self, *_args, **_kwargs):
            raise ImmutableConflict("private collision detail")

    monkeypatch.setattr(svc.KnowledgeGraphStore, "record_ledger_integrity",
                        staticmethod(lambda row: (True, "valid")))
    monkeypatch.setattr(svc.KnowledgeGraphStore, "record_pit_availability",
                        staticmethod(lambda *args: (True, "available")))
    monkeypatch.setattr(svc, "validate_record", lambda kind, payload: payload)
    monkeypatch.setattr(svc, "_latest_ledger_rows_asof", lambda *args, **kwargs:
                        ({}, [], {"total": 0, "available": 0, "excluded": {}}))
    model = {"weight_snapshot_id": "candidate", "metadata": {"denominator": {}}}
    monkeypatch.setattr(svc, "fit_logistic_candidate", lambda *args, **kwargs: {
        "status": "candidate", "reason": "research_only", "model_snapshot": model,
        "denominator": {"requested_samples": 0, "eligible_training_rows": 0},
    })
    service = object.__new__(KnowledgeGraphResearchService)
    service.store = AppendFailStore()
    monkeypatch.setattr(service, "_now", lambda: "2026-10-02T00:00:00Z")

    result = service.fit_trial_candidate("trial")

    assert result["status"] == "not_confirmed"
    assert result["reason"] == "candidate_model_persistence_failed:ImmutableConflict"
    assert result["model_snapshot"] is None
    assert result["stored_model"] is None
    expected_candidate = {
        **model,
        "metadata": {
            **model["metadata"],
            "denominator": {"source_assembly": result["source_assembly"]},
        },
    }
    assert result["candidate_model_sha256"] == sha256_json(expected_candidate)
    assert result["denominator"]["requested_samples"] == 0
    assert result["denominator"]["source_assembly"]["denominator_status"] == "complete"
    assert "private collision detail" not in str(result)


def test_training_label_revision_selection_keeps_newer_immature_revision(monkeypatch):
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc)
    rows = [
        {
            "record_type": "label_event", "record_id": "label-a", "revision": 1,
            "created_at": "2026-10-29T00:00:00Z", "ledger_ok": True,
            "payload": {"label_id": "label-a", "revision": 1, "status": "matured", "matured_at": "2026-10-29T00:00:00Z"},
        },
        {
            "record_type": "label_event", "record_id": "label-a", "revision": 2,
            "created_at": "2026-10-30T00:00:00Z", "ledger_ok": True,
            "payload": {"label_id": "label-a", "revision": 2, "status": "immature", "matured_at": "2026-11-03T00:00:00Z"},
        },
    ]
    monkeypatch.setattr("research.knowledge_graph.service.validate_record", lambda _kind, payload: payload)
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_ledger_integrity",
        staticmethod(lambda row: (bool(row.get("ledger_ok")), "valid" if row.get("ledger_ok") else "ledger_payload_hash_mismatch")),
    )

    latest, unresolved, _scan = _latest_ledger_rows_asof(
        rows, cutoff, record_type="label_event", identity_field="label_id",
    )

    assert latest["label-a"]["revision"] == 2
    assert unresolved == []


def test_training_label_corrupt_latest_revision_shadows_older_valid_revision(monkeypatch):
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc)
    rows = [
        {
            "record_type": "label_event", "record_id": "label-a", "revision": 1,
            "created_at": "2026-10-29T00:00:00Z", "ledger_ok": True,
            "payload": {"label_id": "label-a", "revision": 1, "status": "matured", "matured_at": "2026-10-29T00:00:00Z"},
        },
        {
            "record_type": "label_event", "record_id": "label-a", "revision": 2,
            "created_at": "2026-10-30T00:00:00Z", "ledger_ok": False,
            "payload": {"label_id": "label-a", "revision": 2, "status": "matured", "matured_at": "2026-10-30T00:00:00Z"},
        },
    ]
    monkeypatch.setattr("research.knowledge_graph.service.validate_record", lambda _kind, payload: payload)
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_ledger_integrity",
        staticmethod(lambda row: (bool(row.get("ledger_ok")), "valid" if row.get("ledger_ok") else "ledger_payload_hash_mismatch")),
    )

    latest, unresolved, scan = _latest_ledger_rows_asof(
        rows, cutoff, record_type="label_event", identity_field="label_id",
    )

    assert "label-a" not in latest
    assert unresolved == [{"assembly_exclusion_reason": "label_event_latest_revision_integrity_unverified"}]
    assert scan["identities_shadowed_by_invalid_revision"] == 1


def test_training_label_corrupt_older_revision_does_not_shadow_newer_valid_revision(monkeypatch):
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc)
    rows = [
        {
            "record_type": "label_event", "record_id": "label-a", "revision": 1,
            "created_at": "2026-10-29T00:00:00Z", "ledger_ok": False,
            "payload": {"label_id": "label-a", "revision": 1, "status": "matured", "matured_at": "2026-10-29T00:00:00Z"},
        },
        {
            "record_type": "label_event", "record_id": "label-a", "revision": 2,
            "created_at": "2026-10-30T00:00:00Z", "ledger_ok": True,
            "payload": {"label_id": "label-a", "revision": 2, "status": "matured", "matured_at": "2026-10-30T00:00:00Z"},
        },
    ]
    monkeypatch.setattr("research.knowledge_graph.service.validate_record", lambda _kind, payload: payload)
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_ledger_integrity",
        staticmethod(lambda row: (bool(row.get("ledger_ok")), "valid" if row.get("ledger_ok") else "ledger_payload_hash_mismatch")),
    )

    latest, unresolved, scan = _latest_ledger_rows_asof(
        rows, cutoff, record_type="label_event", identity_field="label_id",
    )

    assert latest["label-a"]["revision"] == 2
    assert unresolved == []
    assert scan["ledger_integrity_excluded"] == {"ledger_payload_hash_mismatch": 1}


def test_training_snapshot_selection_keeps_newer_payload_unavailable_at_cutoff(monkeypatch):
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc)
    rows = [
        {
            "record_type": "forecast_snapshot", "record_id": "snapshot-a", "revision": 1,
            "created_at": "2026-10-29T00:00:00Z", "ledger_ok": True,
            "payload": {"snapshot_id": "snapshot-a", "revision": 1, "created_at": "2026-10-29T00:00:00Z"},
        },
        {
            "record_type": "forecast_snapshot", "record_id": "snapshot-a", "revision": 2,
            "created_at": "2026-10-30T00:00:00Z", "ledger_ok": True,
            "payload": {"snapshot_id": "snapshot-a", "revision": 2, "created_at": "2026-11-02T00:00:00Z"},
        },
    ]
    monkeypatch.setattr("research.knowledge_graph.service.validate_record", lambda _kind, payload: payload)
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_ledger_integrity",
        staticmethod(lambda row: (bool(row.get("ledger_ok")), "valid" if row.get("ledger_ok") else "ledger_payload_hash_mismatch")),
    )

    latest, unresolved, _scan = _latest_ledger_rows_asof(
        rows, cutoff, record_type="forecast_snapshot", identity_field="snapshot_id",
    )

    assert latest["snapshot-a"]["revision"] == 2
    assert unresolved == []


def test_training_snapshot_corrupt_latest_revision_shadows_older_valid_snapshot(monkeypatch):
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc)
    rows = [
        {
            "record_type": "forecast_snapshot", "record_id": "snapshot-a", "revision": 1,
            "created_at": "2026-10-29T00:00:00Z", "ledger_ok": True,
            "payload": {"snapshot_id": "snapshot-a", "revision": 1, "created_at": "2026-10-29T00:00:00Z"},
        },
        {
            "record_type": "forecast_snapshot", "record_id": "snapshot-a", "revision": 2,
            "created_at": "2026-10-30T00:00:00Z", "ledger_ok": False,
            "payload": {"snapshot_id": "snapshot-a", "revision": 2, "created_at": "2026-10-30T00:00:00Z"},
        },
    ]
    monkeypatch.setattr("research.knowledge_graph.service.validate_record", lambda _kind, payload: payload)
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_ledger_integrity",
        staticmethod(lambda row: (bool(row.get("ledger_ok")), "valid" if row.get("ledger_ok") else "ledger_payload_hash_mismatch")),
    )

    latest, unresolved, scan = _latest_ledger_rows_asof(
        rows, cutoff, record_type="forecast_snapshot", identity_field="snapshot_id",
    )

    assert "snapshot-a" not in latest
    assert unresolved == [{"assembly_exclusion_reason": "forecast_snapshot_latest_revision_integrity_unverified"}]
    assert scan["identities_shadowed_by_invalid_revision"] == 1


def test_training_snapshot_corrupt_older_revision_does_not_shadow_newer_valid_snapshot(monkeypatch):
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc)
    rows = [
        {
            "record_type": "forecast_snapshot", "record_id": "snapshot-a", "revision": 1,
            "created_at": "2026-10-29T00:00:00Z", "ledger_ok": False,
            "payload": {"snapshot_id": "snapshot-a", "revision": 1, "created_at": "2026-10-29T00:00:00Z"},
        },
        {
            "record_type": "forecast_snapshot", "record_id": "snapshot-a", "revision": 2,
            "created_at": "2026-10-30T00:00:00Z", "ledger_ok": True,
            "payload": {"snapshot_id": "snapshot-a", "revision": 2, "created_at": "2026-10-30T00:00:00Z"},
        },
    ]
    monkeypatch.setattr("research.knowledge_graph.service.validate_record", lambda _kind, payload: payload)
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_ledger_integrity",
        staticmethod(lambda row: (bool(row.get("ledger_ok")), "valid" if row.get("ledger_ok") else "ledger_payload_hash_mismatch")),
    )

    latest, unresolved, _scan = _latest_ledger_rows_asof(
        rows, cutoff, record_type="forecast_snapshot", identity_field="snapshot_id",
    )

    assert latest["snapshot-a"]["revision"] == 2
    assert unresolved == []


def test_training_snapshot_selection_rejects_wrong_ledger_record_type(monkeypatch):
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc)
    rows = [{
        "record_type": "label_event", "record_id": "snapshot-a", "revision": 1,
        "created_at": "2026-10-29T00:00:00Z", "ledger_ok": True,
        "payload": {"snapshot_id": "snapshot-a", "revision": 1, "created_at": "2026-10-29T00:00:00Z"},
    }]
    monkeypatch.setattr("research.knowledge_graph.service.validate_record", lambda _kind, payload: payload)
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_ledger_integrity",
        staticmethod(lambda _row: (True, "valid")),
    )

    latest, unresolved, scan = _latest_ledger_rows_asof(
        rows, cutoff, record_type="forecast_snapshot", identity_field="snapshot_id",
    )

    assert latest == {}
    assert unresolved == [{"assembly_exclusion_reason": "forecast_snapshot_latest_revision_integrity_unverified"}]
    assert scan["ledger_integrity_excluded"] == {"ledger_record_type_mismatch": 1}


def test_missing_candidate_model_still_persists_immutable_research_snapshot(research_store):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    anchor = (now - timedelta(minutes=1)).isoformat()
    result = service.create_daily_research_snapshot(
        instrument_id="SSE:600000",
        anchor_at=anchor,
        input_snapshot={
            "code": "600000",
            "analysis_as_of": anchor,
            "records": [],
            "input_contract": {"data_status": "unknown", "reason_codes": ["fixture_empty"]},
        },
        input_refs=[],
        request_id="t4-missing-model-" + uuid.uuid4().hex,
        generated_at=now.isoformat(),
        candidate_model_snapshot_id="missing-model-id",
    )

    assert result["snapshot"]["output_status"] == "unavailable"
    assert result["snapshot"]["metadata"]["formal_chain_touched"] is False
    assert result["snapshot"]["metadata"]["candidate_forecasts"]["factor_model_score"]["reason"] == "candidate_model_snapshot_not_found"
    stored = store.get_record("forecast_snapshot", result["snapshot"]["snapshot_id"])
    assert stored is not None
    assert KnowledgeGraphStore.record_ledger_integrity(stored) == (True, "valid")


@pytest.mark.parametrize("model_available", [True, False])
def test_daily_candidate_snapshot_binds_loaded_model_identity_or_marks_request_only(
    research_store, monkeypatch, model_available,
):
    service = KnowledgeGraphResearchService(research_store)
    now = datetime.now(timezone.utc)
    anchor = (now - timedelta(minutes=1)).isoformat()
    model = _model_payload(now)
    model["metadata"].update({
        "_kg_ledger_created_at": (now - timedelta(hours=2)).isoformat(),
        "_kg_ledger_payload_sha256": "d" * 64,
    })
    requested_model_id = model["weight_snapshot_id"]
    monkeypatch.setattr(service, "_now", lambda: now.isoformat())
    monkeypatch.setattr(service, "_verify_p1_bar_rows", lambda **_kwargs: ([], []))
    monkeypatch.setattr(service, "_validate_input_refs", lambda *_args, **_kwargs: (True, []))
    monkeypatch.setattr(
        "research.knowledge_graph.service.build_time_window_summaries",
        lambda *_args, **_kwargs: {"_source_input_refs": []},
    )
    if model_available:
        monkeypatch.setattr(
            service, "_load_candidate_model_snapshot",
            lambda *_args, **_kwargs: (model, None),
        )
    else:
        monkeypatch.setattr(
            service, "_load_candidate_model_snapshot",
            lambda *_args, **_kwargs: (None, "candidate_model_snapshot_read_failed"),
        )
    monkeypatch.setattr(
        "research.knowledge_graph.forecast.build_daily_research_candidates",
        lambda *_args, **_kwargs: {
            "status": "candidate_only", "factor_evidence": {"overall_reason_codes": []},
            "baselines": {},
            "factor_model_score": {"status": "not_confirmed", "reason": "candidate_model_features_missing"},
            "overall_reason_codes": [],
        },
    )
    captured = {}

    def capture_snapshot(**kwargs):
        captured.update(kwargs)
        return {"snapshot": {"snapshot_id": "captured"}}

    monkeypatch.setattr(service, "create_research_snapshot", capture_snapshot)
    service.create_daily_research_snapshot(
        instrument_id="SSE:600000", anchor_at=anchor,
        input_snapshot={"code": "600000", "input_contract": {"data_status": "available"}},
        input_refs=[], request_id="t4-model-provenance", generated_at=now.isoformat(),
        candidate_model_snapshot_id=requested_model_id,
    )

    score = captured["candidate_forecasts"]["factor_model_score"]
    if model_available:
        assert score["model_snapshot_id"] == requested_model_id
        assert score["model_ledger_payload_sha256"] == "d" * 64
        assert score["model_trial_version_id"] == "t4-trial"
        assert score["model_trial_spec_sha256"] == "b" * 64
        assert score["model_factor_set_version"] == "factor-set-v1"
        assert score["model_target_version"] == "next_3_valid_stock_bars_v1"
    else:
        assert score["requested_model_snapshot_id"] == requested_model_id
        assert "model_snapshot_id" not in score
        assert "model_ledger_payload_sha256" not in score


@pytest.mark.parametrize(
    "read_error",
    [
        sqlite3.OperationalError("database read interrupted"),
        JSONDecodeError("invalid stored JSON", "{", 0),
    ],
    ids=["sqlite-read-error", "corrupt-ledger-json"],
)
def test_daily_candidate_snapshot_keeps_read_failure_as_unavailable(
    research_store, monkeypatch, read_error,
):
    service = KnowledgeGraphResearchService(research_store)
    now = datetime.now(timezone.utc)
    anchor = (now - timedelta(minutes=1)).isoformat()

    def fail_bar_scan(record_type, **_filters):
        if record_type == "bar":
            raise read_error
        return iter(())

    monkeypatch.setattr(research_store, "iter_records", fail_bar_scan)
    monkeypatch.setattr(service, "_validate_input_refs", lambda *_args, **_kwargs: (True, []))
    monkeypatch.setattr(
        "research.knowledge_graph.service.build_time_window_summaries",
        lambda *_args, **_kwargs: {"_source_input_refs": []},
    )
    monkeypatch.setattr(
        "research.knowledge_graph.forecast.build_daily_research_candidates",
        lambda *_args, **_kwargs: {
            "status": "unavailable",
            "factor_evidence": {"overall_reason_codes": ["p1_bar_ledger_read_failed"]},
            "baselines": {},
            "factor_model_score": {
                "status": "unavailable", "direction": "unknown",
                "probability": None,
            },
            "overall_reason_codes": ["p1_bar_ledger_read_failed"],
        },
    )

    result = service.create_daily_research_snapshot(
        instrument_id="SSE:600000", anchor_at=anchor,
        input_snapshot={
            "code": "600000", "records": [{"date": "2026-11-06"}],
            "input_contract": {
                "data_status": "available", "source_id": "fixture-source",
                "price_basis": "raw",
            },
        },
        input_refs=[], request_id="t4-p1-read-failure-" + uuid.uuid4().hex,
        generated_at=now.isoformat(),
    )

    snapshot = result["snapshot"]
    assert snapshot["output_status"] == "unavailable"
    assert snapshot["direction"] == "unknown"
    assert "p1_bar_ledger_read_failed" in snapshot["reason_codes"]
    assert snapshot["metadata"]["candidate_forecasts"]["status"] == "unavailable"
    stored = research_store.get_record("forecast_snapshot", snapshot["snapshot_id"])
    assert stored is not None
    assert KnowledgeGraphStore.record_ledger_integrity(stored) == (True, "valid")


def test_idempotent_replay_rejects_tampered_stored_snapshot(research_store, monkeypatch):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    anchor = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    kwargs = {
        "instrument_id": "SSE:600000",
        "anchor_at": anchor,
        "target_version": "next_3_valid_stock_bars_v1",
        "input_refs": [],
        "feature_values": {"fixture": "unknown"},
        "retrieval": {"status": "unknown", "hits": []},
        "model_version": None,
        "factor_set_version": None,
        "input_status": "unknown",
        "input_reasons": ["fixture_unknown"],
        "request_id": "t4-replay-" + uuid.uuid4().hex,
    }
    first = service.create_research_snapshot(**kwargs)
    snapshot_id = first["snapshot"]["snapshot_id"]
    original_get_record = store.get_record

    def tampered_get_record(record_type, record_id, revision=None):
        row = original_get_record(record_type, record_id, revision)
        if row and record_type == "forecast_snapshot" and record_id == snapshot_id:
            row = dict(row)
            row["payload"] = dict(row["payload"])
            row["payload"]["reason_codes"] = ["tampered_after_write"]
        return row

    monkeypatch.setattr(store, "get_record", tampered_get_record)

    with pytest.raises(ValueError, match="research_snapshot_existing_ledger_invalid"):
        service.create_research_snapshot(**kwargs)


def test_snapshot_read_and_label_lookup_reject_corrupt_snapshot(research_store, monkeypatch):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    anchor = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    result = service.create_research_snapshot(
        instrument_id="SSE:600000",
        anchor_at=anchor,
        target_version="next_3_valid_stock_bars_v1",
        input_refs=[],
        feature_values={"fixture": "unknown"},
        retrieval=None,
        model_version=None,
        factor_set_version=None,
        input_status="unknown",
        input_reasons=["fixture_unknown"],
        request_id="t4-read-" + uuid.uuid4().hex,
    )
    snapshot_id = result["snapshot"]["snapshot_id"]
    assert service.get_snapshot(snapshot_id) is not None
    original_get_record = store.get_record

    def tampered_get_record(record_type, record_id, revision=None):
        row = original_get_record(record_type, record_id, revision)
        if row and record_type == "forecast_snapshot" and record_id == snapshot_id:
            row = dict(row)
            row["payload"] = dict(row["payload"])
            row["payload"]["reason_codes"] = ["tampered_after_write"]
        return row

    monkeypatch.setattr(store, "get_record", tampered_get_record)

    assert service.get_snapshot(snapshot_id) is None
    assert service.get_latest_label(snapshot_id) is None


def test_snapshot_ledger_row_validator_checks_revision_and_clock_without_rejecting_post_anchor_write(research_store):
    service = KnowledgeGraphResearchService(research_store)
    anchor = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    result = service.create_research_snapshot(
        instrument_id="SSE:600000",
        anchor_at=anchor,
        target_version="next_3_valid_stock_bars_v1",
        input_refs=[],
        feature_values={"fixture": "unknown"},
        retrieval=None,
        model_version=None,
        factor_set_version=None,
        input_status="unknown",
        input_reasons=["fixture_unknown"],
    )
    snapshot_id = result["snapshot"]["snapshot_id"]
    row = research_store.get_record("forecast_snapshot", snapshot_id)
    assert row is not None

    # Forecast outputs are written after their information anchor by design.
    recorded = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
    assert recorded > datetime.fromisoformat(row["payload"]["anchor_at"])
    assert service._forecast_snapshot_row_integrity(
        row, expected_snapshot_id=snapshot_id, expected_revision=1,
    ) == (True, "valid")

    wrong_revision = dict(row, revision=2)
    assert service._forecast_snapshot_row_integrity(
        wrong_revision, expected_snapshot_id=snapshot_id, expected_revision=1,
    )[0] is False
    assert service._forecast_snapshot_row_integrity(
        row, expected_snapshot_id=snapshot_id, expected_revision=True,
    )[0] is False
    invalid_clock = dict(row, created_at="not-a-timestamp")
    assert service._forecast_snapshot_row_integrity(
        invalid_clock, expected_snapshot_id=snapshot_id, expected_revision=1,
    )[0] is False


def test_snapshot_list_preserves_corrupt_row_as_sanitized_unavailable_slot(research_store, monkeypatch):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    anchor = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    result = service.create_research_snapshot(
        instrument_id="SSE:600000",
        anchor_at=anchor,
        target_version="next_3_valid_stock_bars_v1",
        input_refs=[],
        feature_values={"fixture": "unknown"},
        retrieval=None,
        model_version=None,
        factor_set_version=None,
        input_status="unknown",
        input_reasons=["fixture_unknown"],
    )
    snapshot_id = result["snapshot"]["snapshot_id"]
    original_iter_records = store.iter_records

    def tampered_iter_records(record_type=None, **kwargs):
        for row in original_iter_records(record_type, **kwargs):
            if record_type == "forecast_snapshot" and row.get("record_id") == snapshot_id:
                row = dict(row)
                row["payload"] = dict(row["payload"])
                row["payload"]["reason_codes"] = ["secret_untrusted_payload"]
            yield row

    monkeypatch.setattr(store, "iter_records", tampered_iter_records)
    listed = service.list_snapshots()

    assert len(listed) == 1
    assert listed[0]["integrity_status"] == "invalid"
    assert listed[0]["payload"]["instrument_id"] == "unknown"
    assert listed[0]["payload"]["reason_codes"] == ["snapshot_ledger_invalid"]
    page = render_research_index(listed)
    assert "账本校验失败，已拒绝展示" in page
    assert "secret_untrusted_payload" not in page
    assert f"/report/{snapshot_id}" not in page


def _factor_observation_lineage_fixture(
    *, source_first_seen_at="2026-11-07T07:50:00Z", license_scope="internal_research",
    include_source_ref=True, available_at="2026-11-07T07:55:00Z", corrupt_source_ref=False,
    permission_approved=True, source_created_at="2026-11-07T07:56:00Z",
    event_created_at="2026-11-07T07:56:00Z", event_payload_changes=None,
):
    anchor_at = "2026-11-08T08:00:00Z"
    training_cutoff = "2026-11-11T00:00:00Z"
    source = {
        "schema_version": 1, "revision": 1, "doc_id": "doc-a", "source_id": "source-a",
        "content_sha256": "d" * 64, "published_at": "2026-11-07T07:40:00Z",
        "first_seen_at": source_first_seen_at, "time_precision": "instant",
        "capture_status": "captured", "license_scope": license_scope,
        "metadata": {"research_permission_audit": [{
            "dataset": "company_documents", "approved_for_research": permission_approved,
            "reviewed_at": "2026-11-07T07:55:00Z", "reviewer_ref": "reviewer-a",
            "review_evidence_sha256": "d" * 64,
        }]},
    }
    event = {
        "schema_version": 1, "revision": 1, "event_id": "event-a", "event_type": "policy_support",
        "state": "announced", "subject_id": "600460", "occurred_at": "2026-11-07T07:30:00Z",
        "published_at": "2026-11-07T07:40:00Z", "first_seen_at": "2026-11-07T07:45:00Z",
        "time_precision": "instant", "value": "positive", "unit": None,
        "value_type": "categorical", "evidence_refs": [{
            "doc_id": "doc-a", "source_id": "source-a", "matched_text": "policy supports project",
            "content_sha256": "d" * 64,
            "matched_text_sha256": hashlib.sha256(b"policy supports project").hexdigest(),
            "start_char": 0, "end_char": len("policy supports project"),
        }],
        "extractor_version": "extract-v1", "review_status": "candidate",
    }
    event.update(event_payload_changes or {})
    input_refs = [{
        "record_type": "event", "record_id": "event-a", "revision": 1,
        "payload_sha256": sha256_json(event),
    }]
    if include_source_ref:
        input_refs.append({
            "record_type": "source_document", "record_id": "doc-a", "revision": 1,
            "payload_sha256": ("f" * 64) if corrupt_source_ref else sha256_json(source),
        })
    observation = {
        "schema_version": 1, "revision": 1, "observation_id": "observation-a",
        "factor_id": "factor-a", "factor_version": "factor-v1", "factor_status": "trial",
        "instrument_id": "600460", "anchor_at": anchor_at, "available_at": available_at,
        "value": 1.0, "unit": "score", "availability": "available", "input_refs": input_refs,
        "transform_version": "numeric-identity-v1",
    }
    def ledger_row(record_type, record_id, payload, created_at):
        return {
            "record_type": record_type, "record_id": record_id, "revision": payload["revision"],
            "schema_version": payload["schema_version"],
            "payload_sha256": sha256_json(payload), "created_at": created_at,
            "payload": payload,
        }
    rows = {
        ("source_document", "doc-a", 1): ledger_row("source_document", "doc-a", source, source_created_at),
        ("event", "event-a", 1): {
            **ledger_row("event", "event-a", event, event_created_at), "revision": 1,
        },
        ("factor_observation", "observation-a", 1): ledger_row(
            "factor_observation", "observation-a", observation, "2026-11-10T00:00:00Z",
        ),
    }
    return anchor_at, training_cutoff, rows


def test_factor_observation_ref_loader_counts_missing_mismatch_and_read_failure():
    anchor_at, training_cutoff, lineage_rows = _factor_observation_lineage_fixture()

    class RefStore:
        def get_record(self, record_type, record_id, revision):
            if record_id == "missing":
                return None
            if record_id == "read-error":
                raise sqlite3.OperationalError("isolated read failure")
            if record_id == "mismatch":
                return {
                    "record_type": "factor_observation", "record_id": "other",
                    "revision": 1, "payload_sha256": "a" * 64,
                    "created_at": "2026-10-01T00:00:00Z", "payload": {},
                }
            return lineage_rows.get((record_type, record_id, revision))

        def iter_records(self, record_type, *, record_id=None):
            for (row_type, row_id, _revision), row in lineage_rows.items():
                if row_type == record_type and (record_id is None or row_id == record_id):
                    yield row

    refs = [
        None,
        {"record_type": "bar", "record_id": "not-an-observation", "revision": 1, "payload_sha256": "a" * 64},
        {"record_type": "factor_observation", "record_id": "missing", "revision": 1, "payload_sha256": "a" * 64},
        {"record_type": "factor_observation", "record_id": "mismatch", "revision": 1, "payload_sha256": "a" * 64},
        {"record_type": "factor_observation", "record_id": "read-error", "revision": 1, "payload_sha256": "a" * 64},
        {"record_type": "factor_observation", "record_id": "observation-a", "revision": 1,
         "payload_sha256": lineage_rows[("factor_observation", "observation-a", 1)]["payload_sha256"]},
        {"record_type": "factor_observation", "record_id": "invalid", "revision": True, "payload_sha256": "c" * 64},
    ]

    loaded, audit = _load_factor_observation_refs(
        RefStore(), refs, anchor_at=anchor_at,
        training_cutoff=datetime.fromisoformat(training_cutoff.replace("Z", "+00:00")),
    )

    assert len(loaded) == 1
    assert loaded[0]["record_id"] == "observation-a"
    assert audit == {
        "non_observation_refs": 1,
        "observation_ref_invalid": 1,
        "observation_ref_mismatch": 1,
        "observation_ref_missing": 1,
        "observation_ref_read_failed": 1,
        "observation_ref_resolved": 1,
        "observation_input_refs_seen": 2,
        "observation_input_refs_resolved": 2,
        "references_seen": 7,
        "reference_not_object": 1,
    }


@pytest.mark.parametrize(
    ("fixture_kwargs", "expected_reason"),
    [
        ({"source_first_seen_at": "2026-11-08T08:01:00Z"}, "observation_input_not_eligible_asof_anchor"),
        ({"license_scope": "unknown"}, "observation_input_not_eligible_asof_anchor"),
        ({"permission_approved": False}, "observation_source_permission_missing_or_unproven"),
        ({"source_created_at": "2026-11-10T00:00:00Z"}, "observation_source_permission_missing_or_unproven"),
        ({"include_source_ref": False}, "observation_event_source_unresolved"),
        ({"corrupt_source_ref": True}, "observation_input_ref_missing_or_mismatched"),
        ({"available_at": "2026-11-07T07:40:00Z"}, "observation_available_at_precedes_input"),
        ({"event_created_at": "2026-11-12T00:00:00Z"}, "observation_input_not_in_ledger_by_cutoff"),
        ({"event_created_at": "not-a-time"}, "observation_input_ledger_clock_invalid"),
        ({"event_payload_changes": {"event_id": "other-event"}}, "observation_input_ref_missing_or_mismatched"),
        ({"event_payload_changes": {"revision": 2}}, "observation_input_ref_missing_or_mismatched"),
        ({"event_payload_changes": {"subject_id": "000001"}}, "observation_event_subject_mismatch"),
        ({"event_payload_changes": {"evidence_refs": [{
            "doc_id": "unlinked-doc", "source_id": "source-a",
            "matched_text": "policy supports project", "content_sha256": "d" * 64,
            "matched_text_sha256": hashlib.sha256(b"policy supports project").hexdigest(),
            "start_char": 0, "end_char": len("policy supports project"),
        }]}}, "observation_event_source_unresolved"),
    ],
)
def test_factor_observation_training_refuses_unproven_or_ineligible_source_lineage(
    fixture_kwargs, expected_reason,
):
    anchor_at, training_cutoff, rows = _factor_observation_lineage_fixture(**fixture_kwargs)

    class LineageStore:
        def get_record(self, record_type, record_id, revision):
            return rows.get((record_type, record_id, revision))

        def iter_records(self, record_type, *, record_id=None):
            for (row_type, row_id, _revision), row in rows.items():
                if row_type == record_type and (record_id is None or row_id == record_id):
                    yield row

    observation = rows[("factor_observation", "observation-a", 1)]
    refs = [{
        "record_type": "factor_observation", "record_id": "observation-a", "revision": 1,
        "payload_sha256": observation["payload_sha256"],
    }]

    loaded, audit = _load_factor_observation_refs(
        LineageStore(), refs, anchor_at=anchor_at,
        training_cutoff=datetime.fromisoformat(training_cutoff.replace("Z", "+00:00")),
    )

    assert loaded == []
    assert audit[expected_reason] >= 1
    assert audit["observation_ref_input_ineligible"] == 1


@pytest.mark.parametrize(
    ("changed_evidence", "expected_reason"),
    [
        ("archive", "input_evidence_raw_archive_hash_mismatch"),
        ("newer_event", "input_factor_evidence_not_latest_asof_anchor"),
        ("late_event", "input_factor_lineage:observation_input_not_in_ledger_by_cutoff"),
    ],
)
def test_snapshot_creation_and_replay_gate_nested_factor_evidence(
    research_store, monkeypatch, changed_evidence, expected_reason,
):
    store = research_store
    service = KnowledgeGraphResearchService(store)
    anchor, _cutoff, rows = _factor_observation_lineage_fixture()
    known_at = "2026-11-07T07:56:00Z"
    content = b"Test evidence"
    digest = hashlib.sha256(content).hexdigest()
    raw_ref = service._persist_raw("source-a", content, "bin")
    source = rows[("source_document", "doc-a", 1)]
    source["payload"].update(raw_ref=raw_ref, content_sha256=digest)
    source["payload"]["metadata"]["research_permission_audit"][0]["review_evidence_sha256"] = digest
    source["payload_sha256"] = sha256_json(source["payload"])
    event = rows[("event", "event-a", 1)]
    event["payload"]["evidence_refs"] = [{
        "doc_id": "doc-a", "source_id": "source-a", "content_sha256": digest,
        "start_char": 0, "end_char": len(content), "matched_text": content.decode("ascii"),
        "matched_text_sha256": digest,
    }]
    event["payload_sha256"] = sha256_json(event["payload"])
    observation = rows[("factor_observation", "observation-a", 1)]
    observation["created_at"] = known_at
    observation["payload"]["input_refs"][0]["payload_sha256"] = event["payload_sha256"]
    observation["payload"]["input_refs"][1]["payload_sha256"] = source["payload_sha256"]
    observation["payload_sha256"] = sha256_json(observation["payload"])
    instrument = {
        "schema_version": 1, "revision": 1, "instrument_id": "600460", "code": "600460",
        "exchange": "SSE", "name": "Fixture", "valid_from": "2025-01-01",
        "knowledge_at": known_at, "knowledge_precision": "instant", "state": "active",
        "source_id": "source-a",
    }
    rows[("instrument", "600460", 1)] = {
        "record_type": "instrument", "record_id": "600460", "revision": 1, "schema_version": 1,
        "created_at": known_at, "payload_sha256": sha256_json(instrument), "payload": instrument,
    }
    get_record = store.get_record
    iter_records = store.iter_records

    def read_record(record_type, record_id, revision=None):
        key = (record_type, record_id, revision)
        return rows[key] if key in rows else get_record(record_type, record_id, revision)

    def scan_records(record_type=None, *, record_id=None, **filters):
        yield from iter_records(record_type, record_id=record_id, **filters)
        for (kind, identity, _revision), row in rows.items():
            if kind == record_type and (record_id is None or identity == record_id):
                yield row

    monkeypatch.setattr(store, "get_record", read_record)
    monkeypatch.setattr(store, "iter_records", scan_records)
    monkeypatch.setattr("research.knowledge_graph.service.build_time_window_summaries", lambda *args, **kwargs: {})
    refs = [
        {key: row[key] for key in ("record_type", "record_id", "revision", "payload_sha256")}
        for row in (rows[("instrument", "600460", 1)], observation)
    ]
    kwargs = {
        "instrument_id": "600460", "anchor_at": anchor, "target_version": "next_3_valid_stock_bars_v1",
        "input_refs": refs, "feature_values": {}, "retrieval": None, "model_version": None,
        "factor_set_version": "factor-v1", "input_status": "available",
        "candidate_forecasts": {"factor_model_score": {
            "status": "candidate_score_only", "direction": "up", "raw_score": 0.5,
            "direction_rule": {"rule_id": "raw_logit_threshold_v1", "version": "t4-v1",
                               "threshold": 0.0, "tie_policy": "abstain"},
            "probability": None, "calibration_status": "unknown",
            "model_snapshot_id": "model-t4", "model_payload_sha256": "a" * 64,
            "model_ledger_payload_sha256": "b" * 64,
            "model_trial_version_id": "trial-t4", "model_trial_spec_sha256": "c" * 64,
            "model_factor_set_version": "factor-v1",
            "model_target_version": "next_3_valid_stock_bars_v1",
            "model_code_sha256": pipeline_code_manifest()["pipeline_code_sha256"],
        }},
    }
    first = service.create_research_snapshot(**kwargs, request_id="factor-valid")
    assert first["snapshot"]["output_status"] == "up"
    assert first["snapshot"]["direction"] == "up"
    assert first["snapshot"]["metadata"]["formal_chain_touched"] is False
    assert first["snapshot"]["metadata"]["probability"] is None
    assert service.create_research_snapshot(**kwargs, request_id="factor-valid")["idempotent_replay"]

    missing_rule = {**kwargs, "candidate_forecasts": {"factor_model_score": {
        **kwargs["candidate_forecasts"]["factor_model_score"], "direction_rule": None,
    }}}
    no_rule = service.create_research_snapshot(**missing_rule, request_id="factor-no-rule")
    assert no_rule["snapshot"]["output_status"] == "abstain"
    assert "candidate_direction_missing_or_invalid" in no_rule["snapshot"]["reason_codes"]

    if changed_evidence == "archive":
        (store.root / raw_ref).write_bytes(b"Modified archive")
    elif changed_evidence == "newer_event":
        payload = {**event["payload"], "revision": 2}
        rows[("event", "event-a", 2)] = {
            **event, "revision": 2, "payload": payload, "payload_sha256": sha256_json(payload),
        }
    else:
        event["created_at"] = "2026-11-08T08:00:01Z"

    failed = service.create_research_snapshot(**kwargs, request_id="factor-invalid")
    assert failed["snapshot"]["output_status"] == "unavailable"
    assert expected_reason in failed["snapshot"]["reason_codes"]
    with pytest.raises(ValueError, match="research_snapshot_existing_inputs_unverifiable"):
        service.create_research_snapshot(**kwargs, request_id="factor-valid")
    assert store.get_record("forecast_snapshot", first["snapshot"]["snapshot_id"])["payload"] == first["snapshot"]


def _evaluation_snapshot_fixture():
    anchor = "2026-11-08T07:00:00Z"
    refs = [{"record_type": "instrument", "record_id": "600460", "revision": 1, "payload_sha256": "a" * 64}]
    code_files = [{"path": "fixture.py", "sha256": "b" * 64}]
    code_version = "fixture-pipeline-v1"
    code_sha256 = sha256_json({"version": code_version, "files": code_files})
    code_manifest = {
        "status": "complete", "pipeline_version": code_version,
        "pipeline_code_sha256": code_sha256, "files": code_files,
        "expected_file_count": 1, "hashed_file_count": 1, "failures": {},
    }
    payload = {
        "schema_version": 1, "revision": 1, "snapshot_id": "snap-a", "instrument_id": "600460",
        "anchor_at": anchor, "created_at": "2026-11-08T07:01:00Z",
        "target_version": "next_3_valid_stock_bars_v1", "input_sha256": sha256_json(refs),
        "feature_sha256": sha256_json({}), "retrieval_sha256": sha256_json({}),
        "pipeline_code_sha256": code_sha256,
        "model_version": "baseline-v1", "factor_set_version": "unavailable",
        "output_status": "abstain", "direction": "unknown", "calibration_status": "unknown",
        "reason_codes": ["fixture_abstain"],
        "metadata": {
            "research_only": True, "formal_chain_touched": False, "input_refs": refs,
            "feature_values": {}, "retrieval_snapshot": {}, "candidate_forecasts": {},
            "candidate_forecasts_sha256": sha256_json({}),
            "pipeline_code_manifest": code_manifest,
            "pipeline_code_manifest_sha256": sha256_json(code_manifest),
        },
    }
    row = {
        "record_type": "forecast_snapshot", "record_id": "snap-a", "revision": 1,
        "schema_version": 1, "created_at": payload["created_at"], "payload": payload,
        "payload_sha256": sha256_json(payload),
    }
    reference = {"snapshot_id": "snap-a", "revision": 1, "payload_sha256": row["payload_sha256"]}
    slot = {
        "instrument_id": "600460", "anchor_at": anchor, "method_version": "baseline-v1",
        "target_version": "next_3_valid_stock_bars_v1",
    }
    return row, reference, slot, refs


def test_evaluation_rechecks_each_snapshot_reference_against_its_slot(research_store, monkeypatch):
    service = KnowledgeGraphResearchService(research_store)
    row, reference, slot, refs = _evaluation_snapshot_fixture()
    anchor = slot["anchor_at"]
    checked_evidence = []

    def resolve_refs(input_refs, anchor_at, instrument_id):
        checked_evidence.append((input_refs, anchor_at, instrument_id))
        return True, []

    monkeypatch.setattr(research_store, "get_record", lambda *args: row)
    monkeypatch.setattr(service, "_validate_input_refs", resolve_refs)

    assert service._resolve_evaluation_snapshot(reference, **slot) is row
    assert service._resolve_evaluation_snapshot({**reference, "payload_sha256": "f" * 64}, **slot) is None
    assert service._resolve_evaluation_snapshot({**reference, "revision": 2}, **slot) is None
    assert service._resolve_evaluation_snapshot(reference, **{**slot, "instrument_id": "000001"}) is None
    assert service._resolve_evaluation_snapshot(reference, **{**slot, "anchor_at": "2026-11-09T07:00:00Z"}) is None
    assert service._resolve_evaluation_snapshot(reference, **slot) is row
    assert checked_evidence == [(refs, anchor, "600460")] * 2


@pytest.mark.parametrize(
    ("recorded_at", "accepted"),
    [
        ("2026-11-08T07:01:00.000001Z", True),
        ("2026-11-08T23:59:59.999999+08:00", True),
        ("2026-11-08T16:00:00Z", False),
        ("2026-11-10T07:01:00Z", False),
        ("2026-11-08T07:00:59Z", False),
        ("2026-11-08T07:01:00", False),
    ],
)
def test_evaluation_requires_same_market_day_ledger_write_after_generation(
    research_store, monkeypatch, recorded_at, accepted,
):
    service = KnowledgeGraphResearchService(research_store)
    row, reference, slot, _refs = _evaluation_snapshot_fixture()
    row["created_at"] = recorded_at
    monkeypatch.setattr(research_store, "get_record", lambda *args: row)
    monkeypatch.setattr(service, "_validate_input_refs", lambda *args: (True, []))

    # The payload clock and hash are identical across all ledger-clock cases.
    actual = service._resolve_evaluation_snapshot(reference, **slot)
    assert actual is (row if accepted else None)


@pytest.mark.parametrize(
    ("field", "changed_value", "expected_reason"),
    [
        ("input_refs", [], "snapshot_input_content_hash_mismatch"),
        ("feature_values", {"factor": 42}, "snapshot_feature_content_hash_mismatch"),
        ("retrieval_snapshot", {"hits": ["unverified"]}, "snapshot_retrieval_content_hash_mismatch"),
        ("candidate_forecasts", {"direction": "up"}, "snapshot_candidate_content_hash_mismatch"),
        ("candidate_forecasts_sha256", None, "snapshot_candidate_content_hash_mismatch"),
    ],
)
def test_snapshot_consumers_reject_invalid_artifact_despite_valid_outer_hash(
    research_store, monkeypatch, field, changed_value, expected_reason,
):
    service = KnowledgeGraphResearchService(research_store)
    row, reference, slot, _refs = _evaluation_snapshot_fixture()
    row["payload"]["metadata"][field] = changed_value
    row["payload_sha256"] = sha256_json(row["payload"])
    reference["payload_sha256"] = row["payload_sha256"]
    scanned_types = []

    def scan_records(record_type, **_filters):
        scanned_types.append(record_type)
        if record_type == "forecast_snapshot":
            yield row

    monkeypatch.setattr(research_store, "get_record", lambda *args: row)
    monkeypatch.setattr(research_store, "iter_records", scan_records)
    monkeypatch.setattr(service, "_validate_input_refs", lambda *args: (True, []))

    assert KnowledgeGraphStore.record_ledger_integrity(row) == (True, "valid")
    assert service._resolve_evaluation_snapshot(reference, **slot) is None
    assert service.get_snapshot("snap-a") is None
    listed = service.list_snapshots()
    assert len(listed) == 1 and listed[0]["integrity_reason"] == expected_reason
    assert listed[0]["payload"]["instrument_id"] == "unknown"
    assert service.create_label("snap-a") == {
        "status": "unavailable", "reason": "forecast_snapshot_integrity_invalid",
        "integrity_reason": expected_reason,
    }
    assert service.case_loader("snap-a") is None
    assert scanned_types == ["forecast_snapshot"]


def test_candidate_fit_reports_unknown_denominator_when_source_scan_fails(research_store, monkeypatch):
    service = KnowledgeGraphResearchService(research_store)
    trial_id = "scan-failure-trial"
    cutoff_at = datetime.now(timezone.utc)
    trial = _frozen_trial_payload_for_cutoff(trial_id, cutoff_at)
    cutoff = trial["fit_data_cutoff"]
    stored_spec = {
        "record_type": "trial_spec", "record_id": trial_id, "revision": 1,
        "schema_version": 1, "payload_sha256": "a" * 64, "created_at": cutoff,
        "payload": trial,
    }
    monkeypatch.setattr(research_store, "get_record", lambda *_args, **_kwargs: stored_spec)
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_ledger_integrity",
        staticmethod(lambda _row: (True, "valid")),
    )
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_pit_availability",
        staticmethod(lambda _row, _anchor: (True, "available")),
    )
    monkeypatch.setattr("research.knowledge_graph.service.validate_record", lambda _kind, payload: payload)

    def fail_source_scan(_record_type):
        raise sqlite3.OperationalError("isolated scan failure")

    monkeypatch.setattr(research_store, "iter_records", fail_source_scan)

    result = service.fit_trial_candidate(trial_id)

    assert result["status"] == "not_confirmed"
    assert result["reason"] == "training_source_scan_failed:forecast_snapshots:OperationalError"
    assert result["requested_samples"] is None
    assert result["eligible_samples"] is None
    assert result["source_assembly"]["denominator_status"] == "unknown"
    assert result["source_assembly"]["failed_stage"] == "forecast_snapshots"


@pytest.mark.parametrize(("revision_clock", "old_revision_available"), [
    ("2026-10-31T00:00:00Z", False),
    ("unknown", False),
    ("2026-11-02T00:00:00Z", True),
])
def test_training_factor_definition_corrupt_revision_uses_ledger_identity(
    monkeypatch, revision_clock, old_revision_available,
):
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc)
    old = {
        "record_type": "factor_definition", "record_id": "factor-v1", "revision": 1,
        "created_at": "2026-10-30T00:00:00Z",
        "payload": {"factor_version_id": "factor-v1", "revision": 1},
    }
    corrupt = dict(old, revision=2, created_at=revision_clock, payload=None)
    monkeypatch.setattr("research.knowledge_graph.service.validate_record", lambda _kind, payload: payload)
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_ledger_integrity",
        staticmethod(lambda row: (row is old, "valid" if row is old else "invalid_payload")),
    )

    latest, unresolved, audit = _latest_ledger_rows_asof(
        [old, corrupt], cutoff, record_type="factor_definition", identity_field="factor_version_id",
    )

    assert latest == ({"factor-v1": old} if old_revision_available else {})
    assert len(unresolved) == (0 if old_revision_available else 1)
    assert audit["rows_seen"] == 2

