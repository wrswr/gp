"""Candidate slot and attempt persistence tests use a temporary research ledger."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from flask import Flask

from research.knowledge_graph.api import create_blueprint
from research.knowledge_graph.contracts import sha256_json, validate_record
from research.knowledge_graph.pipeline_manifest import pipeline_code_manifest
from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.store import KnowledgeGraphStore, ImmutableConflict


def _service(tmp_path, monkeypatch):
    store = KnowledgeGraphStore(tmp_path / "kg", allowed_root=tmp_path)
    service = KnowledgeGraphResearchService(store)
    fixed_now = datetime(2026, 11, 15, 9, tzinfo=timezone.utc).isoformat()
    monkeypatch.setattr(service, "_now", lambda: fixed_now)
    model_payload = validate_record("factor_weight_snapshot", {
        "schema_version": 1, "revision": 1, "weight_snapshot_id": "model-a",
        "factor_set_version": "factor-v1", "method_version": "logistic-candidate-v1",
        "trained_through": "2026-11-14T08:00:00Z", "created_at": "2026-11-15T08:00:00Z",
        "weights": {"factor-a": 0.1}, "sample_count": 10,
        "training_input_sha256": "e" * 64, "code_sha256": "a" * 64,
        "status": "candidate",
        "metadata": {"trial_version_id": "trial-a", "trial_spec_sha256": "b" * 64},
    })
    model_row = store.append("factor_weight_snapshot", model_payload)
    model = {
        "weight_snapshot_id": "model-a", "method_version": "logistic-candidate-v1",
        "code_sha256": "a" * 64,
        "metadata": {
            "trial_version_id": "trial-a", "trial_spec_sha256": "b" * 64,
            "_kg_ledger_created_at": "2026-11-15T08:00:00Z",
            "_kg_ledger_payload_sha256": model_row["payload_sha256"],
        },
    }
    monkeypatch.setattr(service, "_load_candidate_model_snapshot", lambda *args, **kwargs: (model, None))
    return service, store


def _result(store, direction: str):
    code_manifest = pipeline_code_manifest()
    candidate_forecasts = {"factor_model_score": {
        "status": "candidate_score_only", "direction": direction,
        "reason": "synthetic_rule", "probability": None,
    }}
    snapshot = {
        "schema_version": 1, "revision": 1, "snapshot_id": f"forecast-{direction}",
        "instrument_id": "SSE:600460", "anchor_at": "2026-11-14T07:00:00Z",
        "created_at": "2026-11-15T09:00:00Z", "target_version": "next_3_valid_stock_bars_v1",
        "input_sha256": sha256_json([]), "feature_sha256": sha256_json({}),
        "retrieval_sha256": sha256_json({}), "model_version": "candidate-v1",
        "factor_set_version": "factor-v1",
        "pipeline_code_sha256": code_manifest["pipeline_code_sha256"],
        "output_status": direction if direction in {"up", "down"} else "abstain",
        "direction": direction if direction in {"up", "down"} else "unknown",
        "calibration_status": "unknown",
        "reason_codes": ["synthetic_abstention"] if direction == "abstain" else [],
        "metadata": {
            "research_only": True, "formal_chain_touched": False,
            "input_refs": [], "feature_values": {}, "retrieval_snapshot": {},
            "candidate_forecasts": candidate_forecasts,
            "candidate_forecasts_sha256": sha256_json(candidate_forecasts),
            "pipeline_code_manifest": code_manifest,
            "pipeline_code_manifest_sha256": sha256_json(code_manifest),
        },
    }
    snapshot = validate_record("forecast_snapshot", snapshot)
    stored = store.append("forecast_snapshot", snapshot)
    return {
        "snapshot": snapshot,
        "stored": {"record_id": stored["record_id"], "revision": stored["revision"], "payload_sha256": stored["payload_sha256"]},
        "run_id": "run-a",
    }


def test_candidate_unit_is_stable_and_each_retry_appends_an_attempt(tmp_path, monkeypatch):
    service, store = _service(tmp_path, monkeypatch)
    results = iter((_result(store, "up"), _result(store, "abstain")))
    monkeypatch.setattr(service, "_create_daily_research_snapshot_impl", lambda **kwargs: next(results))
    request = {
        "instrument_id": "SSE:600460", "anchor_at": "2026-11-14T07:00:00Z",
        "input_snapshot": {}, "input_refs": [], "generated_at": "2026-11-15T09:00:00Z",
        "candidate_model_snapshot_id": "model-a", "cohort_id": "batch-a",
    }

    first = service.create_daily_research_snapshot(**request, request_id="attempt-1")
    second = service.create_daily_research_snapshot(
        **request, request_id="attempt-2", retry_of=first["candidate_attempt"]["attempt_id"],
    )

    assert first["candidate_unit"]["candidate_unit_id"] == second["candidate_unit"]["candidate_unit_id"]
    model_row = store.get_record("factor_weight_snapshot", "model-a")
    assert first["candidate_unit"]["candidate_model_payload_sha256"] == model_row["payload_sha256"]
    assert first["candidate_attempt"]["status"] == "produced"
    assert second["candidate_attempt"]["status"] == "abstained"
    persisted = service.get_candidate_unit(first["candidate_unit"]["candidate_unit_id"])
    assert persisted["current_status"] == "abstained"
    assert [attempt["retry_of"] for attempt in persisted["attempts"]] == [None, first["candidate_attempt"]["attempt_id"]]
    assert all(
        len(attempt["forecast_snapshot_payload_sha256"]) == 64
        for attempt in persisted["attempts"]
    )
    assert all(attempt["forecast_snapshot_id"] for attempt in persisted["attempts"])
    assert len(list(store.iter_records("candidate_unit"))) == 1
    assert len(list(store.iter_records("candidate_attempt"))) == 2


def test_candidate_run_exception_is_retained_as_run_failed(tmp_path, monkeypatch):
    service, store = _service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_create_daily_research_snapshot_impl", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("secret detail")))
    with pytest.raises(RuntimeError):
        service.create_daily_research_snapshot(
            instrument_id="SSE:600460", anchor_at="2026-11-14T07:00:00Z",
            input_snapshot={}, input_refs=[], request_id="failed-attempt",
            generated_at="2026-11-15T09:00:00Z", candidate_model_snapshot_id="model-a",
            cohort_id="batch-fail",
        )

    unit = next(row["payload"] for row in store.iter_records("candidate_unit"))
    persisted = service.get_candidate_unit(unit["candidate_unit_id"])
    assert persisted["current_status"] == "run_failed"
    assert persisted["attempts"][0]["reason_codes"] == ["candidate_run_failed:RuntimeError"]
    assert "secret detail" not in str(persisted)


def test_candidate_retry_must_reference_latest_attempt_and_records_protocol_error(tmp_path, monkeypatch):
    service, store = _service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_create_daily_research_snapshot_impl", lambda **kwargs: _result(store, "up"))
    request = {
        "instrument_id": "SSE:600460", "anchor_at": "2026-11-14T07:00:00Z",
        "input_snapshot": {}, "input_refs": [], "generated_at": "2026-11-15T09:00:00Z",
        "candidate_model_snapshot_id": "model-a", "cohort_id": "batch-retry",
    }
    first = service.create_daily_research_snapshot(**request, request_id="attempt-one")
    with pytest.raises(ValueError, match="candidate_retry_must_reference_latest_attempt"):
        service.create_daily_research_snapshot(**request, request_id="attempt-two")
    persisted = service.get_candidate_unit(first["candidate_unit"]["candidate_unit_id"])
    assert persisted["current_status"] == "protocol_broken"
    assert len(persisted["attempts"]) == 2
    assert persisted["attempts"][-1]["reason_codes"] == ["candidate_retry_must_reference_latest_attempt"]


def test_candidate_manifest_cannot_be_rewritten(tmp_path, monkeypatch):
    service, store = _service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_create_daily_research_snapshot_impl", lambda **kwargs: _result(store, "up"))
    result = service.create_daily_research_snapshot(
        instrument_id="SSE:600460", anchor_at="2026-11-14T07:00:00Z",
        input_snapshot={}, input_refs=[], request_id="immutable-attempt",
        generated_at="2026-11-15T09:00:00Z", candidate_model_snapshot_id="model-a",
    )
    manifest = result["candidate_unit"]
    tampered = {**manifest, "cohort_id": "different-cohort"}
    with pytest.raises((ImmutableConflict, ValueError)):
        store.append("candidate_unit", tampered, pit_anchor_at=manifest["anchor_at"])


def test_candidate_unit_read_api_is_authenticated_and_exposes_attempt_state(tmp_path, monkeypatch):
    service, _store = _service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_create_daily_research_snapshot_impl", lambda **kwargs: _result(_store, "up"))
    result = service.create_daily_research_snapshot(
        instrument_id="SSE:600460", anchor_at="2026-11-14T07:00:00Z",
        input_snapshot={}, input_refs=[], request_id="api-attempt",
        generated_at="2026-11-15T09:00:00Z", candidate_model_snapshot_id="model-a",
    )
    allowed = {"value": False}
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(service, authorize_request=lambda: allowed["value"]))
    client = app.test_client()
    path = f"/api/research/knowledge/candidate-units/{result['candidate_unit']['candidate_unit_id']}"

    assert client.get(path).status_code == 403
    allowed["value"] = True
    response = client.get(path)
    assert response.status_code == 200
    assert response.get_json()["current_status"] == "produced"
    assert response.get_json()["attempts"][0]["forecast_snapshot_payload_sha256"] == result["stored"]["payload_sha256"]
    assert client.get("/api/research/knowledge/candidate-units/not-a-hash").status_code == 400
