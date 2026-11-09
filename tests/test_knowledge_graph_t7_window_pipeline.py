from pathlib import Path
import shutil
import uuid
from datetime import datetime, timezone, timedelta
import pytest

from research.knowledge_graph import lab_app
from research.knowledge_graph.store import KnowledgeGraphStore


def test_empty_window_provenance_survives_real_snapshot_and_report(monkeypatch):
    allowed_root = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph"
    root = allowed_root / ("t7-window-pipeline-" + uuid.uuid4().hex)
    root.resolve().relative_to(allowed_root.resolve())
    try:
        monkeypatch.setattr(lab_app, "KnowledgeGraphStore", lambda _: KnowledgeGraphStore(root))
        client = lab_app.create_isolated_lab_app(authorize_request=lambda: True).test_client()
        response = client.post("/api/research/knowledge/forecast", json={
            "instrument_id": "600460", "anchor_at": "2026-01-05T09:00:00+08:00",
            "target_version": "next_3_valid_stock_bars_v1", "input_refs": [],
            "feature_values": {}, "retrieval": None, "model_version": None,
            "factor_set_version": None, "input_status": "unknown",
            "input_reasons": ["synthetic_data_unavailable"], "request_id": "t7-window-pipeline"})
        assert response.status_code == 200, response.get_json()
        snapshot = response.get_json()["snapshot"]
        windows = snapshot["metadata"]["time_windows"]
        assert set(windows) == {"long_term", "one_year", "twenty_trading_days"}
        assert all(windows[k]["status"] == "unknown" for k in windows)
        report = client.get("/api/research/knowledge/report/" + snapshot["snapshot_id"])
        assert report.status_code == 200
        html = report.get_data(as_text=True)
        assert all(label in html for label in ("上市以来背景", "近一年状态", "最近20个交易日"))
        assert "unknown_reasons" in html
    finally:
        if root.exists():
            shutil.rmtree(root)

@pytest.mark.parametrize("approved", [False, True])
def test_valid_bar_survives_snapshot_to_report(monkeypatch, approved):
    allowed_root = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph"
    root = allowed_root / ("t7-window-valid-" + uuid.uuid4().hex)
    try:
        monkeypatch.setattr(lab_app, "KnowledgeGraphStore", lambda _: KnowledgeGraphStore(root))
        app = lab_app.create_isolated_lab_app(authorize_request=lambda: True)
        store = app.extensions["lumo_knowledge_graph_service"].store
        store.append("instrument", {"schema_version": 1, "revision": 1, "instrument_id": "SSE:600000", "code": "600000", "exchange": "SSE", "name": "synthetic", "valid_from": "2020-01-01", "knowledge_at": "2020-01-01T00:00:00+00:00", "knowledge_precision": "instant", "state": "active", "source_id": "synthetic-test-source"})
        instrument = store.get_record("instrument", "SSE:600000")
        binding = {"record_type": "instrument", "record_id": "SSE:600000", "revision": 1, "payload_sha256": instrument["payload_sha256"]}
        master_permission = {}
        permission_ref = {}
        if approved:
            service = app.extensions["lumo_knowledge_graph_service"]
            old = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
            source = {"schema_version": 1, "revision": 1, "doc_id": "synthetic-permission-doc", "source_id": "synthetic-test-source", "content_sha256": "a" * 64, "published_at": old, "first_seen_at": old, "time_precision": "instant", "capture_status": "captured", "license_scope": "internal_research"}
            store.append("source_document", source)
            service.review_source_permission(source["doc_id"], dataset="daily_ohlcv", approved_for_research=True, reviewer_ref="fixture", reason="synthetic", evidence_sha256=source["content_sha256"])
            service.review_source_permission(source["doc_id"], dataset="instrument_master", approved_for_research=True, reviewer_ref="fixture", reason="synthetic", evidence_sha256=source["content_sha256"])
            master_permission = service._resolve_source_permission("synthetic-test-source", dataset="instrument_master", as_of=datetime.now(timezone.utc).isoformat())
            reviewed = store.get_record("source_document", source["doc_id"])
            permission_ref = {"source_doc_id": source["doc_id"], "dataset": "daily_ohlcv", "source_doc_payload_sha256": reviewed["payload_sha256"]}
        store.append("bar", {"schema_version": 1, "revision": 1, "bar_id": "SSE:600000:1d:2026-11-06", "code": "600000", "exchange": "SSE", "trade_date": "2026-11-06", "frequency": "1d", "open": 10.0, "high": 10.2, "low": 9.8, "close": 10.0, "volume": 1000, "amount": 10000, "trade_status": "traded", "source_id": "synthetic-test-source", "collected_at": datetime.now(timezone.utc).isoformat(), "price_basis": "raw", "adjustment_version": "none", "quality_status": "valid", "row_sha256": "b" * 64, "metadata": {"instrument_id": "SSE:600000", "source_permission_ref": permission_ref, "instrument_ref": binding, "instrument_source_permission_ref": master_permission}})
        client = app.test_client()
        response = client.post("/api/research/knowledge/forecast", json={"instrument_id": "SSE:600000", "anchor_at": datetime.now(timezone.utc).isoformat(), "target_version": "next_3_valid_stock_bars_v1", "input_refs": [], "feature_values": {}, "retrieval": None, "model_version": None, "factor_set_version": None, "input_status": "unknown", "input_reasons": ["synthetic"], "request_id": "t7-valid-window"})
        assert response.status_code == 200, response.get_json()
        snapshot = response.get_json()["snapshot"]
        window = snapshot["metadata"]["time_windows"]["long_term"]
        assert snapshot["output_status"] == "unavailable"
        html = client.get("/api/research/knowledge/report/" + snapshot["snapshot_id"]).get_data(as_text=True)
        if approved:
            assert window.get("source_ids") == ["synthetic-test-source"], snapshot["reason_codes"]
            assert window["start_date"] == "2026-11-06"
            assert "synthetic-test-source" in html
            service = app.extensions["lumo_knowledge_graph_service"]
            service.review_source_permission(source["doc_id"], dataset="daily_ohlcv", approved_for_research=False, reviewer_ref="fixture", reason="synthetic revocation", evidence_sha256=source["content_sha256"])
            revoked = client.get("/api/research/knowledge/report/" + snapshot["snapshot_id"])
            assert revoked.status_code == 404
            assert "synthetic-test-source" not in revoked.get_data(as_text=True)
            monkeypatch.setattr(service, "_validate_input_refs", lambda *args, **kwargs: (False, ["synthetic_revoked"]))
            denied = client.get("/api/research/knowledge/report/" + snapshot["snapshot_id"])
            assert denied.status_code == 404
            assert "synthetic-test-source" not in denied.get_data(as_text=True)
        else:
            assert window.get("source_ids", []) == []
            assert window.get("start_date") is None
            assert "synthetic-test-source" not in html
            assert "window_source_permission_or_reference_unverified" in html
    finally:
        if root.exists():
            shutil.rmtree(root)