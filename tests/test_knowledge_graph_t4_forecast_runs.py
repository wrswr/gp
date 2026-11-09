"""T4 invocation-audit acceptance cases; pending the unified test run."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from json import JSONDecodeError
from pathlib import Path
import shutil
import sqlite3
import uuid

import pytest

from research.knowledge_graph.api import create_blueprint
from research.knowledge_graph.contracts import ContractError, forecast_snapshot_artifact_error, sha256_json, validate_record
from research.knowledge_graph.service import ForecastRunPersistenceError, KnowledgeGraphResearchService
from research.knowledge_graph.store import ImmutableConflict, KnowledgeGraphStore, RevisionError
from research.knowledge_graph.retrieval import to_retrieval_record


@pytest.fixture
def service():
    allowed = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph" / "t4-run-tests"
    root = allowed / uuid.uuid4().hex
    try:
        yield KnowledgeGraphResearchService(KnowledgeGraphStore(root))
    finally:
        # Only the unique test namespace may be removed by the unified runner.
        root.resolve().relative_to(allowed.resolve())
        if root.exists():
            shutil.rmtree(root)


@pytest.fixture
def request_data():
    return {
        "instrument_id": "SSE:600000",
        "anchor_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
        "target_version": "next_3_valid_stock_bars_v1",
        "input_refs": [], "feature_values": {}, "retrieval": None,
        "model_version": None, "factor_set_version": None,
        "input_status": "unknown", "input_reasons": ["fixture_data_missing"],
        "request_id": "fixed-request",
    }


def test_repeated_request_preserves_snapshot_and_records_each_invocation(service, request_data):
    first = service.create_research_snapshot(**request_data)
    second = service.create_research_snapshot(**request_data)
    assert first["snapshot"] == second["snapshot"]
    assert first["run_id"] != second["run_id"]
    assert [first["idempotent_replay"], second["idempotent_replay"]] == [False, True]
    assert [first["run"]["outcome"], second["run"]["outcome"]] == ["snapshot_created", "snapshot_reused"]
    assert service.store.count("forecast_snapshot") == 1
    assert service.store.count("forecast_run") == 2
    for result in (first, second):
        row = service.get_forecast_run(result["run_id"])
        assert KnowledgeGraphStore.record_ledger_integrity(row) == (True, "valid")
        assert row["payload"] == result["run"]
        assert row["payload"]["snapshot_payload_sha256"] == sha256_json(first["snapshot"])
        assert row["payload"]["snapshot_revision"] == 1
        assert row["payload"]["request_sha256"] == sha256_json("fixed-request")
        assert "request_id" not in row["payload"]
    changed = service.create_research_snapshot(**{**request_data, "feature_values": {"changed": None}})
    assert changed["snapshot"]["snapshot_id"] != first["snapshot"]["snapshot_id"]
    assert service.store.count("forecast_snapshot") == 2
    assert service.store.count("forecast_run") == 3


def test_run_is_append_only_and_cannot_be_revised(service, request_data):
    run = service.create_research_snapshot(**request_data)["run"]
    assert service.store.append("forecast_run", run)["status"] == "already_present"
    with pytest.raises(ImmutableConflict):
        service.store.append("forecast_run", {**run, "outcome": "snapshot_reused"})
    with pytest.raises(RevisionError):
        service.store.append("forecast_run", {**run, "revision": 2})
    assert service.store.count("forecast_run") == 1


def test_run_write_failure_does_not_report_success_or_destroy_snapshot(service, request_data, monkeypatch):
    original = service.store.append

    def fail_run(kind, payload, **kwargs):
        if kind == "forecast_run":
            raise sqlite3.OperationalError("private storage failure detail")
        return original(kind, payload, **kwargs)

    monkeypatch.setattr(service.store, "append", fail_run)
    with pytest.raises(ForecastRunPersistenceError, match="^forecast_run_persistence_failed$"):
        service.create_research_snapshot(**request_data)
    before = list(service.store.iter_records("forecast_snapshot"))
    assert len(before) == 1 and service.store.count("forecast_run") == 0
    monkeypatch.setattr(service.store, "append", original)
    retried = service.create_research_snapshot(**request_data)
    assert retried["idempotent_replay"] is True
    assert list(service.store.iter_records("forecast_snapshot")) == before
    assert service.store.count("forecast_run") == 1
    assert service.get_forecast_run(retried["run_id"])["payload"] == retried["run"]


@pytest.mark.parametrize("field", ["namespace_sha256", "snapshot_payload_sha256", "snapshot_id"])
def test_run_reader_checks_reference_even_if_outer_hash_matches(service, request_data, monkeypatch, field):
    result = service.create_research_snapshot(**request_data)
    row = deepcopy(service.get_forecast_run(result["run_id"]))
    row["payload"][field] = "missing-snapshot" if field == "snapshot_id" else "f" * 64
    row["payload_sha256"] = sha256_json(row["payload"])
    original = service.store.get_record

    def changed_record(kind, record_id, revision=None):
        return row if kind == "forecast_run" else original(kind, record_id, revision)

    monkeypatch.setattr(service.store, "get_record", changed_record)
    assert KnowledgeGraphStore.record_ledger_integrity(row) == (True, "valid")
    assert service.get_forecast_run(result["run_id"]) is None


@pytest.mark.parametrize(
    ("field", "value"),
    [("snapshot_revision", True), ("snapshot_revision", 2), ("namespace_sha256", "bad"),
     ("started_at", "2026-01-01"), ("created_at", "2020-01-01T00:00:00Z")],
)
def test_run_contract_rejects_bad_identity_or_clock(service, request_data, field, value):
    run = service.create_research_snapshot(**request_data)["run"]
    with pytest.raises(ContractError):
        validate_record("forecast_run", {**run, field: value})


def test_run_http_read_is_authenticated_and_replay_returns_distinct_receipts(service, request_data):
    from flask import Flask

    allowed = [True]
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(service, authorize_request=lambda: allowed[0]))
    client = app.test_client()
    one = client.post("/api/research/knowledge/forecast", json=request_data)
    two = client.post("/api/research/knowledge/forecast", json=request_data)
    assert one.status_code == two.status_code == 200
    first, second = one.get_json(), two.get_json()
    assert first["snapshot"] == second["snapshot"] and first["run_id"] != second["run_id"]
    route = "/api/research/knowledge/forecast-runs/" + second["run_id"]
    assert client.get(route).get_json()["payload"] == second["run"]
    assert client.get("/api/research/knowledge/forecast-runs/missing").status_code == 404
    allowed[0] = False
    assert client.get(route).status_code == 403
    assert service.store.count("forecast_run") == 2


@pytest.mark.parametrize("daily", [False, True])
def test_run_http_write_failure_is_503_and_hides_storage_details(service, request_data, monkeypatch, daily):
    from flask import Flask

    def failed_run(*_args, **_kwargs):
        raise ForecastRunPersistenceError("private failure with secrets")

    method = "create_daily_research_snapshot" if daily else "create_research_snapshot"
    monkeypatch.setattr(service, method, failed_run)
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(service, authorize_request=lambda: True))
    payload = dict(request_data)
    if daily:
        payload.update(input_snapshot={}, generated_at=request_data["anchor_at"])
    suffix = "/forecast/daily-candidate" if daily else "/forecast"
    response = app.test_client().post("/api/research/knowledge" + suffix, json=payload)
    assert response.status_code == 503
    assert response.get_json()["reason"] == "forecast_run_persistence_failed"
    assert "private" not in response.get_data(as_text=True)
    assert service.store.count("forecast_run") == 0


def test_daily_candidate_run_clock_covers_full_assembly(service, monkeypatch):
    clocks = iter((
        "2026-11-08T09:00:00Z",  # daily pipeline entry
        "2026-11-08T09:00:03Z",  # immutable snapshot assembly
        "2026-11-08T09:00:04Z",  # run receipt append
    ))
    monkeypatch.setattr(service, "_now", lambda: next(clocks))
    monkeypatch.setattr(service, "_verify_p1_bar_rows", lambda **_kwargs: ([], []))
    monkeypatch.setattr(service, "_validate_input_refs", lambda *_args: (True, []))
    monkeypatch.setattr(
        "research.knowledge_graph.service.build_time_window_summaries",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(
        "research.knowledge_graph.forecast.build_daily_research_candidates",
        lambda *_args, **_kwargs: {
            "status": "available", "factor_evidence": {}, "baselines": {},
            "overall_reason_codes": [],
        },
    )
    result = service.create_daily_research_snapshot(
        instrument_id="SSE:600000", anchor_at="2026-11-08T08:59:00Z",
        input_snapshot={"input_contract": {"data_status": "available", "reason_codes": []}},
        input_refs=[], request_id="daily-run-clock", generated_at="2026-11-08T09:00:00Z",
    )
    assert result["run"]["started_at"] == "2026-11-08T09:00:00Z"
    assert result["snapshot"]["created_at"] == "2026-11-08T09:00:03Z"
    assert result["run"]["created_at"] == "2026-11-08T09:00:04Z"
    assert result["run"]["started_at"] < result["snapshot"]["created_at"] < result["run"]["created_at"]

@pytest.mark.parametrize("fail_kind", ["forecast_run", "forecast_snapshot"])
def test_forecast_run_http_storage_read_error_is_503_redacted(service, request_data, monkeypatch, fail_kind):
    from flask import Flask

    result = service.create_research_snapshot(**request_data)
    original = service.store.get_record

    def failed_get(record_type, record_id, revision=None):
        if record_type == fail_kind:
            raise sqlite3.OperationalError("private database path or contents")
        return original(record_type, record_id, revision)

    monkeypatch.setattr(service.store, "get_record", failed_get)
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(service, authorize_request=lambda: True))
    response = app.test_client().get(
        "/api/research/knowledge/forecast-runs/" + result["run_id"]
    )
    assert response.status_code == 503
    assert response.get_json()["reason"] == "forecast_run_read_failed"
    assert "private database" not in response.get_data(as_text=True)


def test_forecast_run_corrupt_json_read_is_503_and_redacted(service, request_data, monkeypatch):
    from flask import Flask

    result = service.create_research_snapshot(**request_data)
    original = service.store.get_record

    def corrupt_run_read(record_type, record_id, revision=None):
        if record_type == "forecast_run":
            raise JSONDecodeError("private corrupt payload", "{secret", 1)
        return original(record_type, record_id, revision)

    monkeypatch.setattr(service.store, "get_record", corrupt_run_read)
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(service, authorize_request=lambda: True))
    response = app.test_client().get(
        "/api/research/knowledge/forecast-runs/" + result["run_id"]
    )

    assert response.status_code == 503
    assert response.get_json()["reason"] == "forecast_run_read_failed"
    assert "private corrupt payload" not in response.get_data(as_text=True)
    assert "secret" not in response.get_data(as_text=True)


@pytest.mark.parametrize("daily", [False, True], ids=["forecast", "daily-candidate"])
def test_snapshot_idempotency_corrupt_json_is_503_and_redacted(
    service, request_data, monkeypatch, daily,
):
    from flask import Flask

    original = service.store.get_record

    def corrupt_snapshot_read(record_type, record_id, revision=None):
        if record_type == "forecast_snapshot":
            raise JSONDecodeError("private corrupt snapshot", "{secret", 1)
        return original(record_type, record_id, revision)

    monkeypatch.setattr(service.store, "get_record", corrupt_snapshot_read)
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(service, authorize_request=lambda: True))
    if daily:
        payload = {
            "instrument_id": request_data["instrument_id"],
            "anchor_at": request_data["anchor_at"],
            "request_id": request_data["request_id"],
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "input_snapshot": {
                "code": "600000", "records": [],
                "input_contract": {"data_status": "unknown", "reason_codes": ["fixture_missing"]},
            },
            "input_refs": [],
        }
        route = "/api/research/knowledge/forecast/daily-candidate"
    else:
        payload = request_data
        route = "/api/research/knowledge/forecast"

    response = app.test_client().post(route, json=payload)

    assert response.status_code == 503
    assert response.get_json()["reason"] == "forecast_snapshot_read_failed"
    assert "private corrupt snapshot" not in response.get_data(as_text=True)
    assert "secret" not in response.get_data(as_text=True)


def test_snapshot_list_corrupt_json_is_503_without_partial_history(service, monkeypatch):
    from flask import Flask

    def corrupt_snapshot_iterator(record_type, **_filters):
        if record_type == "forecast_snapshot":
            yield from ()
            raise JSONDecodeError("private corrupt snapshot list", "{secret", 1)
        return iter(())

    monkeypatch.setattr(service.store, "iter_records", corrupt_snapshot_iterator)
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(service, authorize_request=lambda: True))
    response = app.test_client().get("/api/research/knowledge/")

    assert response.status_code == 503
    assert response.get_json()["reason"] == "forecast_snapshot_read_failed"
    assert "private corrupt snapshot list" not in response.get_data(as_text=True)
    assert "secret" not in response.get_data(as_text=True)

def _code_manifest(version):
    files = [{"path": "fixture.py", "sha256": "a" * 64}]
    return {
        "status": "complete",
        "pipeline_version": version,
        "pipeline_code_sha256": sha256_json({"version": version, "files": files}),
        "files": files,
        "expected_file_count": 1,
        "hashed_file_count": 1,
        "failures": {},
    }


def _retrieval_binding_fixture(service, *, instrument_id, anchor_at):
    result = {
        "instrument_id": instrument_id, "anchor_at": anchor_at,
        "index_versions": {"semantic": "semantic-v1", "shape": "shape-v1"},
        "semantic_candidates": [], "price_shape_candidates": [], "intersection": [],
        "counterexamples": [], "controls": [], "candidate_counts": {}, "filter_counts": {},
        "sampling_seed": 1, "query_sha256": "a" * 64, "status": "available",
    }
    payload = to_retrieval_record(result)
    stored = service.store.append("retrieval_run", payload, pit_anchor_at=anchor_at)
    ref = {
        "record_type": "retrieval_run", "record_id": stored["record_id"],
        "revision": stored["revision"], "payload_sha256": stored["payload_sha256"],
    }
    return result, payload, ref


def test_snapshot_binds_pipeline_code_and_code_change_changes_id(service, request_data, monkeypatch):
    first = service.create_research_snapshot(**request_data)
    snapshot = first["snapshot"]
    manifest = snapshot["metadata"]["pipeline_code_manifest"]
    assert snapshot["pipeline_code_sha256"] == manifest["pipeline_code_sha256"]
    assert snapshot["metadata"]["pipeline_code_manifest_sha256"] == sha256_json(manifest)
    assert forecast_snapshot_artifact_error(snapshot) is None

    replacement = _code_manifest("pipeline-v2")
    monkeypatch.setattr("research.knowledge_graph.service.pipeline_code_manifest", lambda: replacement)
    second = service.create_research_snapshot(**request_data)
    assert second["snapshot"]["pipeline_code_sha256"] == replacement["pipeline_code_sha256"]
    assert second["snapshot"]["snapshot_id"] != snapshot["snapshot_id"]
    assert second["idempotent_replay"] is False


def test_incomplete_pipeline_manifest_forces_unavailable_snapshot(service, request_data, monkeypatch):
    incomplete = {
        "status": "unavailable",
        "pipeline_version": "pipeline-v1",
        "pipeline_code_sha256": None,
        "files": [{"path": "present.py", "sha256": "b" * 64}],
        "expected_file_count": 2,
        "hashed_file_count": 1,
        "failures": {"missing.py": "pipeline_source_missing_or_outside_root"},
    }
    monkeypatch.setattr("research.knowledge_graph.service.pipeline_code_manifest", lambda: incomplete)
    result = service.create_research_snapshot(**request_data)
    snapshot = result["snapshot"]
    assert snapshot["output_status"] == "unavailable"
    assert snapshot["pipeline_code_sha256"] is None
    assert "pipeline_code_manifest_unavailable" in snapshot["reason_codes"]
    assert forecast_snapshot_artifact_error(snapshot) is None


def test_unavailable_pipeline_manifest_requires_complete_failure_denominator(service, request_data, monkeypatch):
    incomplete = {
        "status": "unavailable",
        "pipeline_version": "pipeline-v1",
        "pipeline_code_sha256": None,
        "files": [{"path": "present.py", "sha256": "a" * 64}],
        "expected_file_count": 2,
        "hashed_file_count": 1,
        "failures": {"missing.py": "pipeline_source_missing_or_outside_root"},
    }
    monkeypatch.setattr("research.knowledge_graph.service.pipeline_code_manifest", lambda: incomplete)
    snapshot = service.create_research_snapshot(**request_data)["snapshot"]
    assert forecast_snapshot_artifact_error(snapshot) is None

    malformed_manifests = []
    missing_failure = deepcopy(incomplete)
    missing_failure["failures"] = {}
    malformed_manifests.append(missing_failure)
    denominator_mismatch = deepcopy(incomplete)
    denominator_mismatch["expected_file_count"] = 3
    malformed_manifests.append(denominator_mismatch)
    overlapping_failure = deepcopy(incomplete)
    overlapping_failure["failures"] = {"present.py": "pipeline_source_missing_or_outside_root"}
    malformed_manifests.append(overlapping_failure)
    empty_failure_reason = deepcopy(incomplete)
    empty_failure_reason["failures"] = {"missing.py": " "}
    malformed_manifests.append(empty_failure_reason)

    for manifest in malformed_manifests:
        changed = deepcopy(snapshot)
        changed["metadata"]["pipeline_code_manifest"] = manifest
        changed["metadata"]["pipeline_code_manifest_sha256"] = sha256_json(manifest)
        assert forecast_snapshot_artifact_error(changed) == "snapshot_pipeline_code_manifest_invalid"


def test_retrieval_snapshot_requires_exact_point_in_time_ledger_reference(service, request_data):
    anchor = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    raw_result, stored_payload, ref = _retrieval_binding_fixture(
        service, instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    bound, reason = service._bind_retrieval_snapshot(
        raw_result, [ref], instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    assert reason is None
    assert bound == stored_payload


def test_research_snapshot_accepts_and_stores_verified_retrieval(service, request_data, monkeypatch):
    anchor = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    raw_result, stored_payload, ref = _retrieval_binding_fixture(
        service, instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    # The synthetic retrieval row is written now; pin snapshot creation to its
    # future anchor so the immutable snapshot clock remains valid.
    monkeypatch.setattr(service, "_now", lambda: anchor)
    request = deepcopy(request_data)
    request.update(
        anchor_at=anchor,
        input_refs=[*request_data["input_refs"], ref],
        input_status="available",
        input_reasons=[],
        retrieval=raw_result,
    )

    result = service.create_research_snapshot(**request)

    snapshot = result["snapshot"]
    assert "forecast_retrieval_reference_missing" not in snapshot["reason_codes"]
    assert "forecast_retrieval_reference_mismatch" not in snapshot["reason_codes"]
    assert snapshot["metadata"]["retrieval_snapshot"] == stored_payload
    assert service.get_snapshot(snapshot["snapshot_id"]) is not None


def test_snapshot_read_and_evaluation_reject_retrieval_content_not_bound_to_ref(service, request_data, monkeypatch):
    anchor = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    raw_result, _, ref = _retrieval_binding_fixture(
        service, instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    monkeypatch.setattr(service, "_now", lambda: anchor)
    request = deepcopy(request_data)
    request.update(
        anchor_at=anchor, input_refs=[ref], input_status="available",
        input_reasons=[], retrieval=raw_result,
    )
    original = service.create_research_snapshot(**request)["snapshot"]
    forged = deepcopy(original)
    forged["snapshot_id"] = uuid.uuid4().hex
    forged["metadata"]["retrieval_snapshot"]["semantic_candidates"] = [
        {"candidate_id": "not-in-retrieval-ledger"},
    ]
    forged["retrieval_sha256"] = sha256_json(forged["metadata"]["retrieval_snapshot"])
    forged = validate_record("forecast_snapshot", forged)
    stored = service.store.append("forecast_snapshot", forged, pit_anchor_at=anchor)

    assert service.get_snapshot(forged["snapshot_id"]) is None
    listed = service.list_snapshots(instrument_id=request_data["instrument_id"])
    invalid = next(row for row in listed if row["record_id"] == forged["snapshot_id"])
    assert invalid["integrity_status"] == "invalid"
    # Rehashing forged content does not repair its binding to the immutable
    # retrieval reference; the earlier reference check must reject it.
    assert invalid["integrity_reason"] == "forecast_retrieval_snapshot_content_mismatch"
    assert service._resolve_evaluation_snapshot(
        {"snapshot_id": forged["snapshot_id"], "revision": stored["revision"],
         "payload_sha256": stored["payload_sha256"]},
        instrument_id=request_data["instrument_id"], anchor_at=anchor,
        method_version=forged["model_version"], target_version=forged["target_version"],
    ) is None


@pytest.mark.parametrize(
    ("route", "record_key", "expected_reason"),
    [
        ("forecast", "snapshot", "forecast_snapshot_read_failed"),
        ("report", "snapshot", "forecast_snapshot_read_failed"),
        ("forecast-runs", "run", "forecast_run_read_failed"),
    ],
)
def test_snapshot_reference_read_failure_is_503_and_redacted(
    service, request_data, monkeypatch, route, record_key, expected_reason,
):
    from flask import Flask

    anchor = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    raw_result, _, ref = _retrieval_binding_fixture(
        service, instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    monkeypatch.setattr(service, "_now", lambda: anchor)
    request = deepcopy(request_data)
    request.update(
        anchor_at=anchor, input_refs=[ref], input_status="available",
        input_reasons=[], retrieval=raw_result,
    )
    result = service.create_research_snapshot(**request)
    original = service.store.get_record

    def failed_get(record_type, record_id, revision=None):
        if record_type == "retrieval_run":
            raise sqlite3.OperationalError("private retrieval database path")
        return original(record_type, record_id, revision)

    monkeypatch.setattr(service.store, "get_record", failed_get)
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(service, authorize_request=lambda: True))
    record_id = result["run_id"] if record_key == "run" else result["snapshot"]["snapshot_id"]
    response = app.test_client().get(
        f"/api/research/knowledge/{route}/" + record_id
    )
    assert response.status_code == 503
    assert response.get_json()["reason"] == expected_reason
    assert "private retrieval database path" not in response.get_data(as_text=True)


def test_retrieval_snapshot_rejects_unlinked_ambiguous_and_changed_claims(service, request_data):
    anchor = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    raw_result, _, ref = _retrieval_binding_fixture(
        service, instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    missing, missing_reason = service._bind_retrieval_snapshot(
        raw_result, [], instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    assert missing_reason == "forecast_retrieval_reference_missing"
    assert missing["status"] == "unavailable"
    ambiguous, ambiguous_reason = service._bind_retrieval_snapshot(
        raw_result, [ref, ref], instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    assert ambiguous_reason == "forecast_retrieval_reference_ambiguous"
    assert ambiguous["status"] == "unavailable"
    changed_result = deepcopy(raw_result)
    changed_result["semantic_candidates"] = [{"candidate_id": "not-in-ledger"}]
    changed, changed_reason = service._bind_retrieval_snapshot(
        changed_result, [ref], instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    assert changed_reason == "forecast_retrieval_reference_mismatch"
    assert changed["status"] == "unavailable"


def test_retrieval_snapshot_read_failure_fails_closed(service, request_data, monkeypatch):
    anchor = request_data["anchor_at"]
    raw_result, _, ref = _retrieval_binding_fixture(
        service, instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    original = service.store.get_record

    def broken_read(record_type, record_id, revision=None):
        if record_type == "retrieval_run":
            raise sqlite3.OperationalError("private retrieval storage path")
        return original(record_type, record_id, revision)

    monkeypatch.setattr(service.store, "get_record", broken_read)
    bound, reason = service._bind_retrieval_snapshot(
        raw_result, [ref], instrument_id=request_data["instrument_id"], anchor_at=anchor,
    )
    assert reason == "forecast_retrieval_snapshot_read_failed"
    assert bound == {"status": "unavailable", "reason": reason}
    assert "private retrieval storage path" not in str(bound)

    request = dict(request_data)
    request.update(anchor_at=anchor, input_refs=[ref], input_status="available", input_reasons=[], retrieval=raw_result)
    result = service.create_research_snapshot(**request)
    assert result["snapshot"]["output_status"] == "unavailable"
    assert "forecast_retrieval_snapshot_read_failed" in result["snapshot"]["reason_codes"]
    assert "input_reference_validation_read_failed" in result["snapshot"]["reason_codes"]


def test_forecast_snapshot_marks_unlinked_retrieval_claim_unavailable(service, request_data):
    request = dict(request_data)
    request["input_status"] = "available"
    request["input_reasons"] = []
    request["retrieval"] = {"status": "available", "hits": []}
    result = service.create_research_snapshot(**request)
    assert result["snapshot"]["output_status"] == "unavailable"
    assert "forecast_retrieval_reference_missing" in result["snapshot"]["reason_codes"]
    assert result["snapshot"]["direction"] == "unknown"
    assert service.get_snapshot(result["snapshot"]["snapshot_id"]) is not None


def test_snapshot_rejects_tampered_pipeline_manifest_even_if_outer_row_rehashed(service, request_data, monkeypatch):
    result = service.create_research_snapshot(**request_data)
    row = deepcopy(service.store.get_record("forecast_snapshot", result["snapshot"]["snapshot_id"]))
    row["payload"]["metadata"]["pipeline_code_manifest"]["files"][0]["sha256"] = "f" * 64
    row["payload_sha256"] = sha256_json(row["payload"])
    original = service.store.get_record

    def changed_record(kind, record_id, revision=None):
        return row if kind == "forecast_snapshot" else original(kind, record_id, revision)

    monkeypatch.setattr(service.store, "get_record", changed_record)
    assert service.get_snapshot(result["snapshot"]["snapshot_id"]) is None
