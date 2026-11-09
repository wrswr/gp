"""Unrun isolated API cases for the bounded T2 extraction-quality audit."""
from __future__ import annotations

from flask import Flask
import hashlib
import uuid
from pathlib import Path

from research.knowledge_graph.api import create_blueprint
from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.store import KnowledgeGraphStore


def _client(*, allowed: object = True, authorizer=None):
    working_root = Path(__file__).resolve().parents[1]
    research_root = working_root / "lab_tmp" / "knowledge_graph" / "t2-extraction-quality-api" / uuid.uuid4().hex
    service = KnowledgeGraphResearchService(KnowledgeGraphStore(research_root))
    app = Flask(__name__)
    if authorizer is None:
        callback = lambda: allowed
    else:
        callback = authorizer
    app.register_blueprint(create_blueprint(service, authorize_request=callback))
    return app.test_client()


def _payload():
    doc_id = "synthetic-doc-1"
    digest = hashlib.sha256("某公司产品涨价".encode("utf-8")).hexdigest()
    return {
        "extraction_batch": {
            "requested": 1,
            "documents": [{
                "doc_id": doc_id, "content_sha256": digest, "status": "complete",
                "event_candidates": [{
                    "event_type": "price_change",
                    "evidence_refs": [{
                        "doc_id": doc_id, "content_sha256": digest,
                        "start_char": 3, "end_char": 5,
                    }],
                }],
            }],
        },
        "annotations": {
            "schema_version": 1, "annotation_set_version": "synthetic-gold-v1",
            "complete_documents": [{
                "schema_version": 1, "doc_id": doc_id, "content_sha256": digest,
                "review_status": "complete", "reviewer_ref": "self-reported-reviewer",
                "reviewed_at": "2026-11-08T09:00:00+08:00",
            }],
            "event_spans": [{
                "doc_id": doc_id, "content_sha256": digest, "event_type": "price_change",
                "start_char": 3, "end_char": 5,
            }],
        },
    }


def test_quality_audit_api_returns_metrics_without_persisting_or_echoing_source_text():
    response = _client().post(
        "/api/research/knowledge/extraction-quality/audit", json=_payload(),
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "evaluable_on_complete_annotation_subset"
    assert (body["tp"], body["fp"], body["fn"]) == (1, 0, 0)
    assert body["formal_chain_touched"] is False
    assert body["persisted"] is False
    assert "某公司产品涨价" not in response.get_data(as_text=True)


def test_quality_audit_api_returns_not_confirmed_when_no_complete_annotations_exist():
    payload = _payload()
    payload["annotations"]["complete_documents"] = []
    payload["annotations"]["event_spans"] = []

    response = _client().post(
        "/api/research/knowledge/extraction-quality/audit", json=payload,
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "not_confirmed"
    assert body["precision"] is None and body["recall"] is None
    assert body["persisted"] is False


def test_quality_audit_api_preserves_denominator_failure_as_unavailable():
    payload = _payload()
    payload["extraction_batch"]["requested"] = 2

    response = _client().post(
        "/api/research/knowledge/extraction-quality/audit", json=payload,
    )

    assert response.status_code == 400
    body = response.get_json()
    assert body["status"] == "unavailable"
    assert body["reason"] == "extraction_batch_denominator_invalid"
    assert body["formal_chain_touched"] is False
    assert body["persisted"] is False
    assert "precision" not in body and "recall" not in body


def test_quality_audit_api_does_not_match_candidate_to_a_different_source_hash():
    payload = _payload()
    payload["extraction_batch"]["documents"][0]["event_candidates"][0]["evidence_refs"][0]["content_sha256"] = "0" * 64

    response = _client().post(
        "/api/research/knowledge/extraction-quality/audit", json=payload,
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["requested_document_slots"] == 1
    assert body["invalid_candidate_count"] == 1
    assert (body["tp"], body["fp"], body["fn"]) == (0, 0, 1)
    assert body["annotation_identity_status"] == "self_reported_not_authenticated"


def test_quality_audit_api_rejects_unbounded_annotation_payloads():
    payload = _payload()
    payload["annotations"]["event_spans"] = [{}] * 50001

    response = _client().post(
        "/api/research/knowledge/extraction-quality/audit", json=payload,
    )

    assert response.status_code == 413
    assert response.get_json()["reason"] == "extraction_quality_audit_limit_exceeded"


def test_quality_audit_api_returns_bad_request_for_invalid_nested_array_type():
    payload = _payload()
    payload["annotations"]["event_spans"] = "not-an-array"

    response = _client().post(
        "/api/research/knowledge/extraction-quality/audit", json=payload,
    )

    assert response.status_code == 400
    body = response.get_json()
    assert body["reason"] == "extraction_quality_audit_contract_invalid"
    assert body["formal_chain_touched"] is False
    assert body["persisted"] is False


def test_quality_audit_api_requires_injected_research_authorizer():
    response = _client(allowed=False).post(
        "/api/research/knowledge/extraction-quality/audit", json=_payload(),
    )

    assert response.status_code == 403
    assert response.get_json()["reason"] == "research_authorization_required"


def test_quality_audit_api_fails_closed_on_truthy_non_boolean_authorization():
    response = _client(allowed="false").post(
        "/api/research/knowledge/extraction-quality/audit", json=_payload(),
    )

    assert response.status_code == 403
    body = response.get_json()
    assert body["reason"] == "research_authorization_required"
    assert "formal_chain_touched" not in body and "persisted" not in body


def test_quality_audit_api_sanitizes_authorizer_exception():
    def raise_with_sensitive_detail():
        raise RuntimeError("private auth backend detail")

    response = _client(authorizer=raise_with_sensitive_detail).post(
        "/api/research/knowledge/extraction-quality/audit", json=_payload(),
    )

    assert response.status_code == 403
    assert response.get_json() == {
        "status": "unavailable",
        "reason": "research_authorization_required",
    }
    assert "private auth backend detail" not in response.get_data(as_text=True)


def test_quality_audit_api_sanitizes_unexpected_summary_exception(monkeypatch):
    def raise_with_sensitive_detail(*_args, **_kwargs):
        raise RuntimeError("sensitive source text must not escape")

    monkeypatch.setattr(
        "research.knowledge_graph.extraction_quality.summarize_extraction_quality",
        raise_with_sensitive_detail,
    )
    response = _client().post(
        "/api/research/knowledge/extraction-quality/audit", json=_payload(),
    )

    assert response.status_code == 503
    body = response.get_json()
    assert body == {
        "status": "unavailable",
        "reason": "extraction_quality_audit_failed",
        "formal_chain_touched": False,
        "persisted": False,
    }
    assert "sensitive source text" not in response.get_data(as_text=True)
