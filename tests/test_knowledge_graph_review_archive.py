"""Review archive integration keeps unavailable outcomes and exact inputs."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from research.knowledge_graph.contracts import sha256_json
from webui.services.knowledge_graph_review_archive_service import (
    _candidate_factor_evidence_receipt,
    _retrieval_summary,
    _unavailable_retrieval_summary,
    archive_review_candidates,
)


def test_review_archive_distinguishes_absent_and_malformed_candidate_evidence():
    assert _candidate_factor_evidence_receipt({"metadata": {}}) == (
        None, {"status": "not_present", "reason": "candidate_factor_evidence_not_recorded"},
    )
    assert _candidate_factor_evidence_receipt({"metadata": {"candidate_factor_evidence": None}}) == (
        None, {"status": "not_present", "reason": "candidate_factor_evidence_not_recorded"},
    )
    assert _candidate_factor_evidence_receipt({"metadata": {"candidate_factor_evidence": "bad-shape"}}) == (
        None, {"status": "unavailable", "reason": "candidate_factor_evidence_shape_invalid"},
    )
    evidence = {"instrument_id": "instrument-001", "status": "unknown"}
    valid_snapshot = {"instrument_id": "instrument-001", "metadata": {
        "candidate_factor_evidence": evidence,
        "candidate_factor_evidence_sha256": sha256_json(evidence),
    }, "candidate_factor_evidence_readback": {
        "status": "captured_validated",
        "reason": "candidate_factor_evidence_validated_at_capture",
    }}
    assert _candidate_factor_evidence_receipt(valid_snapshot) == (
        evidence,
        {"status": "captured_validated", "reason": "candidate_factor_evidence_validated_at_capture"},
    )
    verified_snapshot = {**valid_snapshot, "candidate_factor_evidence_readback": {
        "status": "verified", "reason": "candidate_factor_evidence_hash_and_pit_verified",
    }}
    assert _candidate_factor_evidence_receipt(verified_snapshot) == (
        evidence,
        {"status": "verified", "reason": "candidate_factor_evidence_hash_and_pit_verified"},
    )
    missing_readback_snapshot = {"instrument_id": "instrument-001", "metadata": {
        "candidate_factor_evidence": evidence,
        "candidate_factor_evidence_sha256": sha256_json(evidence),
    }}
    assert _candidate_factor_evidence_receipt(missing_readback_snapshot) == (
        evidence, {"status": "unavailable", "reason": "verification_not_returned"},
    )
    malformed_readback_snapshot = {**missing_readback_snapshot,
                                   "candidate_factor_evidence_readback": {"status": "verified"}}
    assert _candidate_factor_evidence_receipt(malformed_readback_snapshot) == (
        evidence, {"status": "unavailable", "reason": "verification_not_returned"},
    )
    invalid_hash_snapshot = {"instrument_id": "instrument-001", "metadata": {
        "candidate_factor_evidence": evidence,
        "candidate_factor_evidence_sha256": "0" * 64,
    }}
    assert _candidate_factor_evidence_receipt(invalid_hash_snapshot)[1] == {
        "status": "unavailable", "reason": "candidate_factor_evidence_hash_or_binding_invalid",
    }


def test_retrieval_summary_preserves_full_denominators_and_separates_fusion_count():
    denominators = {
        "backend_calls": {"semantic": 1, "shape": 1},
        "raw_hits": {"semantic": 12, "shape": 7},
        "structurally_valid_hits": {"semantic": 9, "shape": 5},
        "over_limit_hits": {"semantic": 2, "shape": 1},
        "eligible_counts": {"semantic": 7, "shape": 4, "unique": 9},
    }
    summary = _retrieval_summary({
        "anchor_at": "2026-11-18T09:00:00Z",
        "metadata": {
            "denominators": denominators,
            "fused_candidates": [{}, {}],
        },
    }, snapshot_anchor_at="2026-11-18T09:00:01Z")

    assert summary["denominators"] == denominators
    assert summary["raw_hits"] == denominators["raw_hits"]
    assert summary["structurally_valid_hits"] == denominators["structurally_valid_hits"]
    assert summary["over_limit_hits"] == denominators["over_limit_hits"]
    assert summary["eligible_counts"] == denominators["eligible_counts"]
    assert summary["fused_candidate_count"] == 2
    assert "eligible_case_count" not in summary


def test_unavailable_retrieval_denominators_remain_unknown():
    summary = _unavailable_retrieval_summary(
        query_anchor_at="2026-11-18T09:00:00Z",
        reason="synthetic_unavailable",
        requested_counts={"semantic": 1, "shape": 0},
    )

    assert summary["denominators"]["backend_calls"] == {"semantic": 1, "shape": 0}
    assert summary["denominators"]["raw_hits"] is None
    assert summary["denominators"]["structurally_valid_hits"] is None
    assert summary["denominators"]["over_limit_hits"] is None
    assert summary["denominators"]["eligible_counts"] is None
    assert summary["fused_candidate_count"] is None


def test_review_archive_missing_token_is_explicit_without_opening_store(tmp_path):
    with patch("webui.services.knowledge_graph_application_service._application") as app:
        result = archive_review_candidates(
            user_root=tmp_path, token="", input_snapshot={}, request_id="fixture",
            generated_at="2026-11-15T10:00:00+00:00", calendar_ref=None,
            candidate_model_snapshot_id=None, batch_context=None,
        )
        app.assert_not_called()
    assert result == {"status":"unavailable", "reason":"candidate_archive_token_unavailable"}


def test_review_archive_real_api_persists_unavailable_denominator(tmp_path):
    from webui.services.knowledge_graph_application_service import _application
    from research.knowledge_graph.contracts import sha256_json
    token = "synthetic-test-token-" * 3
    app = _application(str(tmp_path.resolve()), token, True)
    service = app.extensions["lumo_knowledge_graph_service"]
    now = datetime.now(timezone.utc)
    instrument = {"schema_version":1, "revision":1, "instrument_id":"SSE:600000",
                  "code":"600000", "exchange":"SSE", "name":"synthetic",
                  "valid_from":"2020-01-01", "knowledge_at":"2020-01-01T00:00:00Z",
                  "knowledge_precision":"instant", "listing_date":"2000-01-01",
                  "state":"active", "source_id":"synthetic-catalog"}
    service.store.append("instrument", instrument, pit_anchor_at=now.isoformat())
    query_anchor = datetime.now(timezone.utc).isoformat()
    result = archive_review_candidates(
        user_root=tmp_path, token=token,
        input_snapshot={"code":"600000", "exchange":"SSE", "records":[],
                        "input_contract":{"data_status":"unavailable"}},
        request_id="synthetic-review", generated_at=query_anchor,
        calendar_ref=None, candidate_model_snapshot_id=None, batch_context=None,
    )
    assert result["status"] == "saved", result
    assert result["output_status"] == "unavailable"
    assert result["candidate_factor_evidence_readback"] == {
        "status": "captured_validated",
        "reason": "candidate_factor_evidence_validated_at_capture",
    }
    row = service.store.get_record("forecast_snapshot", result["snapshot_id"])
    assert row["payload_sha256"] == result["payload_sha256"] == sha256_json(row["payload"])
    assert row["payload"]["metadata"]["request_id"] == "synthetic-review"
    retrieval = row["payload"]["metadata"]["retrieval_snapshot"]
    retrieval_refs = [ref for ref in row["payload"]["metadata"]["input_refs"]
                      if ref.get("record_type") == "retrieval_run"]
    assert len(retrieval_refs) == 1
    assert retrieval["anchor_at"] == query_anchor
    assert row["payload"]["anchor_at"] > retrieval["anchor_at"]
    assert service.get_snapshot(result["snapshot_id"]) is not None
    assert result["retrieval"]["query_anchor_at"] == query_anchor
    assert result["retrieval"]["snapshot_anchor_at"] == row["payload"]["anchor_at"]
    assert service.store.count("forecast_run") == 1
    assert service.store.count("retrieval_run") == 1


def test_orchestrator_archives_exact_admitted_input_and_saves_receipt_in_report():
    from tests.test_review_orchestration_service import _service, _payload, _request
    payload = _payload()
    service = _service(lambda *args, **kwargs: (payload, None))
    calls = []
    receipt = {"status":"saved", "snapshot_id":"a" * 64, "payload_sha256":"b" * 64}
    def archive(**kwargs):
        calls.append(kwargs)
        return receipt
    service.candidate_archiver = archive
    result = service.analyze(_request())
    assert len(calls) == 1
    assert calls[0]["input_snapshot"]["records"] == payload["records"]
    assert calls[0]["input_snapshot"]["input_contract"] == payload["input_contract"]
    assert calls[0]["request_id"] == result["request_id"]
    assert calls[0]["generated_at"] == result["generated_at"]
    assert result["candidate_diagnostics"]["knowledge_graph_archive"] == receipt


def test_orchestrator_archive_failure_keeps_existing_forecast_and_explicit_status():
    from tests.test_review_orchestration_service import _service, _payload, _request
    service = _service(lambda *args, **kwargs: (_payload(), None))
    def fail(**kwargs):
        raise OSError("synthetic disk failure")
    service.candidate_archiver = fail
    result = service.analyze(_request())
    assert result["success"] is True
    assert result["candidate_diagnostics"]["knowledge_graph_archive"] == {
        "status":"failed", "reason":"candidate_archive_failed"}
