from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from research.knowledge_graph import lab_app
from research.knowledge_graph.contracts import sha256_json
from research.knowledge_graph.retrieval import to_retrieval_record
from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.store import KnowledgeGraphStore


LAB_ROOT = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph"


@pytest.fixture
def isolated_research_root():
    with TemporaryDirectory(dir=LAB_ROOT, prefix="t7-doc-permission-e2e-") as tmp:
        yield Path(tmp)


def test_visible_document_revocation_blocks_snapshot_read_integrity(monkeypatch):
    with TemporaryDirectory(dir=LAB_ROOT, prefix="t7-doc-permission-") as tmp:
        store = KnowledgeGraphStore(tmp)
        service = KnowledgeGraphResearchService(store)
        old = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        doc = {"schema_version": 1, "revision": 1, "doc_id": "synthetic-doc", "source_id": "synthetic-source", "content_sha256": "a" * 64, "published_at": old, "first_seen_at": old, "time_precision": "instant", "capture_status": "captured", "license_scope": "internal_display"}
        store.append("source_document", doc)
        service.review_source_permission(doc["doc_id"], dataset="company_documents", approved_for_research=True, reviewer_ref="fixture", reason="synthetic", evidence_sha256=doc["content_sha256"])
        row = {"record_type": "forecast_snapshot", "payload": {"metadata": {"retrieval_snapshot": {"semantic_candidates": [{"semantic_evidence_hits": [{"display_allowed": True, "doc_id": doc["doc_id"], "source_id": doc["source_id"], "content_sha256": doc["content_sha256"]}]}]}}}}
        monkeypatch.setattr(KnowledgeGraphStore, "record_ledger_integrity", lambda _: (True, "valid"))
        monkeypatch.setattr("research.knowledge_graph.service.forecast_snapshot_artifact_error", lambda _: None)
        monkeypatch.setattr("research.knowledge_graph.service.snapshot_retrieval_binding_error", lambda *_: None)
        assert service._forecast_snapshot_row_integrity(row) == (True, "valid")
        current = store.get_record("source_document", doc["doc_id"])["payload"]
        restricted = dict(current, revision=current["revision"] + 1, license_scope="internal_research")
        store.append("source_document", restricted)
        assert service._forecast_snapshot_row_integrity(row) == (False, "forecast_document_current_display_unavailable")
        service.review_source_permission(doc["doc_id"], dataset="company_documents", approved_for_research=False, reviewer_ref="fixture", reason="synthetic revoke", evidence_sha256=doc["content_sha256"])
        assert service._forecast_snapshot_row_integrity(row) == (False, "forecast_document_current_permission_unverifiable")


def test_document_permission_change_blocks_real_snapshot_api_and_ui_reads(monkeypatch, isolated_research_root):
    """Exercise snapshot creation and read routes against an actual isolated ledger."""
    root = isolated_research_root
    root.resolve().relative_to(LAB_ROOT.resolve())
    monkeypatch.setattr(lab_app, "KnowledgeGraphStore", lambda _configured: KnowledgeGraphStore(root))
    app = lab_app.create_isolated_lab_app(authorize_request=lambda: True)
    client = app.test_client()
    service = app.extensions["lumo_knowledge_graph_service"]
    instrument_id = "SSE:600001"
    now = datetime.now(timezone.utc)
    anchor = (now + timedelta(minutes=2)).isoformat()
    old = (now - timedelta(days=1)).isoformat()
    source_text = "synthetic archived company document for permission lifecycle"
    source_bytes = source_text.encode("utf-8")
    content_sha256 = hashlib.sha256(source_bytes).hexdigest()
    doc = {
        "schema_version": 1, "revision": 1, "doc_id": "synthetic-doc-e2e",
        "source_id": "synthetic-source-e2e", "content_sha256": content_sha256,
        "published_at": old, "first_seen_at": old, "time_precision": "instant",
        "capture_status": "captured", "license_scope": "internal_display",
        "raw_ref": service._persist_raw("company_documents/synthetic-doc-e2e", source_bytes, "txt"),
        "metadata": {"encoding": "utf-8", "instrument_id": instrument_id},
    }
    service.store.append("source_document", doc, pit_anchor_at=anchor)
    approved = service.review_source_permission(
        doc["doc_id"], dataset="company_documents", approved_for_research=True,
        reviewer_ref="synthetic-reviewer", reason="synthetic e2e permission",
        evidence_sha256=content_sha256,
    )
    assert approved["status"] == "appended"
    source_row = service.store.get_record("source_document", doc["doc_id"])
    source_payload = source_row["payload"]

    instrument = {
        "schema_version": 1, "revision": 1, "instrument_id": instrument_id,
        "code": "600001", "exchange": "SSE", "name": "synthetic company",
        "valid_from": "2020-01-01", "knowledge_at": old,
        "knowledge_precision": "instant", "state": "active",
        "source_id": "synthetic-instrument-source",
    }
    instrument_row = service.store.append("instrument", instrument, pit_anchor_at=anchor)

    indexed_at = now.isoformat()
    text_sha256 = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    embedding_model_version = "synthetic-embedding-v1"
    embedding_model_sha256 = "d" * 64
    namespace = "synthetic-e2e-index"
    chunk_index = 0
    point_basis_id = sha256_json({
        "doc_id": doc["doc_id"], "revision": source_payload["revision"],
        "chunk_index": chunk_index, "text_sha256": text_sha256,
        "model_version": embedding_model_version,
        "model_sha256": embedding_model_sha256, "namespace": namespace,
    })
    evidence = {
        "doc_id": doc["doc_id"], "source_id": doc["source_id"],
        "content_sha256": content_sha256,
        "source_payload_sha256": source_row["payload_sha256"],
        "char_start": 0, "char_end": len(source_text), "text": source_text,
        "text_sha256": text_sha256,
        "point_id": sha256_json({"point_basis_id": point_basis_id, "indexed_at": indexed_at}),
        "point_basis_id": point_basis_id, "point_sha256": "e" * 64,
        "embedding_model_version": embedding_model_version,
        "embedding_model_sha256": embedding_model_sha256,
        "namespace": namespace, "chunk_index": chunk_index,
        "indexed_at": indexed_at, "index_version": "semantic-v1",
        "display_allowed": True,
    }
    retrieval = {
        "instrument_id": instrument_id, "anchor_at": anchor,
        "index_versions": {"semantic": "semantic-v1", "shape": "shape-v1"},
        "semantic_candidates": [{"candidate_id": "synthetic-candidate", "matched_doc_ids": [doc["doc_id"]], "semantic_evidence_hits": [evidence]}],
        "price_shape_candidates": [], "intersection": [], "counterexamples": [], "controls": [],
        "candidate_counts": {"semantic": 1}, "filter_counts": {},
        "sampling_seed": 1, "query_sha256": "a" * 64, "status": "available",
    }
    retrieval_payload = to_retrieval_record(retrieval)
    retrieval_row = service.store.append("retrieval_run", retrieval_payload, pit_anchor_at=anchor)

    def ref(row):
        return {
            "record_type": row["record_type"], "record_id": row["record_id"],
            "revision": row["revision"], "payload_sha256": row["payload_sha256"],
        }

    # A future synthetic anchor keeps all fixture evidence PIT-valid. The API
    # creation clock is pinned to that anchor; read checks use the same captured
    # synthetic boundary while permission revisions are appended.
    original_now = service._now
    monkeypatch.setattr(service, "_now", lambda: anchor)
    created = client.post("/api/research/knowledge/forecast", json={
        "instrument_id": instrument_id, "anchor_at": anchor,
        "target_version": "next_3_valid_stock_bars_v1",
        "input_refs": [ref(instrument_row), ref(source_row), ref(retrieval_row)],
        "feature_values": {"synthetic": True}, "retrieval": retrieval,
        "model_version": None, "factor_set_version": None,
        "input_status": "available", "input_reasons": [],
        "request_id": "t7-doc-permission-e2e",
    })
    assert created.status_code == 200, created.get_data(as_text=True)
    snapshot = created.get_json()["snapshot"]
    snapshot_id = snapshot["snapshot_id"]
    assert snapshot["output_status"] == "abstain"
    assert snapshot["direction"] == "unknown"
    monkeypatch.setattr(service, "_now", original_now)

    snapshot_row_before = service.store.get_record("forecast_snapshot", snapshot_id)
    assert service._forecast_snapshot_row_integrity(snapshot_row_before) == (True, "valid")
    assert client.get(f"/api/research/knowledge/forecast/{snapshot_id}").status_code == 200
    initial_report = client.get(f"/api/research/knowledge/report/{snapshot_id}")
    assert initial_report.status_code == 200
    assert doc["doc_id"] in initial_report.get_data(as_text=True)

    # Tightening scope and then revoking research permission must make every
    # historical display hit unavailable at read time, without rewriting the
    # immutable forecast row or exposing its evidence on the list page.
    current_doc = service.store.get_record("source_document", doc["doc_id"])
    restricted = dict(current_doc["payload"], revision=current_doc["revision"] + 1, license_scope="internal_research")
    service.store.append("source_document", restricted, pit_anchor_at=anchor)
    assert client.get(f"/api/research/knowledge/forecast/{snapshot_id}").status_code == 404
    assert client.get(f"/api/research/knowledge/report/{snapshot_id}").status_code == 404

    latest_doc = service.store.get_record("source_document", doc["doc_id"])
    revoked = service.review_source_permission(
        doc["doc_id"], dataset="company_documents", approved_for_research=False,
        reviewer_ref="synthetic-reviewer", reason="synthetic e2e revoke",
        evidence_sha256=content_sha256,
    )
    assert revoked["status"] == "appended"
    assert client.get(f"/api/research/knowledge/forecast/{snapshot_id}").status_code == 404
    assert client.get(f"/api/research/knowledge/report/{snapshot_id}").status_code == 404
    index = client.get("/api/research/knowledge/")
    assert index.status_code == 200
    index_html = index.get_data(as_text=True)
    assert doc["doc_id"] not in index_html
    assert source_text not in index_html

    snapshot_row_after = service.store.get_record("forecast_snapshot", snapshot_id)
    assert snapshot_row_after == snapshot_row_before
    assert service.store.count("forecast_snapshot") == 1
    assert latest_doc["revision"] < service.store.get_record("source_document", doc["doc_id"])["revision"]

