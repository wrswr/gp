"""T7 isolated research app/API/UI integration using only synthetic inputs."""
from __future__ import annotations

from pathlib import Path
import shutil
import uuid

import pytest

from research.knowledge_graph import lab_app
from research.knowledge_graph.store import KnowledgeGraphStore
from research.knowledge_graph.view import render_research_index, render_snapshot_report


ALLOWED_ROOT = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph"


def _isolated_app(monkeypatch, root: Path, authorize_request):
    root.resolve().relative_to(ALLOWED_ROOT.resolve())
    monkeypatch.setattr(lab_app, "KnowledgeGraphStore", lambda _configured: KnowledgeGraphStore(root))
    return lab_app.create_isolated_lab_app(authorize_request=authorize_request)


def test_research_app_requires_host_authorizer_and_keeps_mount_opt_in(monkeypatch):
    with pytest.raises(ValueError, match="host_authenticator_required"):
        lab_app.create_isolated_lab_app(authorize_request=None)

    root = ALLOWED_ROOT / ("t7-routes-" + uuid.uuid4().hex)
    try:
        app = _isolated_app(monkeypatch, root, lambda: True)
        routes = {rule.rule for rule in app.url_map.iter_rules()}
        assert "/api/research/knowledge/" in routes
        assert all(route == "/static/<path:filename>" or route.startswith("/api/research/knowledge/") for route in routes)
    finally:
        root.resolve().relative_to(ALLOWED_ROOT.resolve())
        if root.exists():
            shutil.rmtree(root)


def test_isolated_app_auth_status_and_index_are_wired_to_lab_store(monkeypatch):
    root = ALLOWED_ROOT / ("t7-auth-" + uuid.uuid4().hex)
    allowed = [False]
    try:
        app = _isolated_app(monkeypatch, root, lambda: allowed[0])
        client = app.test_client()
        assert app.config["LUMO_RESEARCH_ONLY"] is True
        assert app.config["LUMO_FORMAL_CHAIN_TOUCHED"] is False
        assert client.get("/api/research/knowledge/status").status_code == 403
        assert client.get("/api/research/knowledge/").status_code == 403

        allowed[0] = True
        status = client.get("/api/research/knowledge/status")
        index = client.get("/api/research/knowledge/")
        assert status.status_code == 200
        assert status.get_json()["status"] == "research_isolated"
        assert status.get_json()["formal_chain_touched"] is False
        assert all(count == 0 for count in status.get_json()["records"].values())
        assert index.status_code == 200
        assert "Lumo 研究知识网" in index.get_data(as_text=True)
        assert "暂无研究快照" in index.get_data(as_text=True)
        assert app.extensions["lumo_knowledge_graph_service"].store.root == root.resolve()
    finally:
        root.resolve().relative_to(ALLOWED_ROOT.resolve())
        if root.exists():
            shutil.rmtree(root)


def test_authorizer_exception_fails_closed_without_exposing_exception(monkeypatch):
    root = ALLOWED_ROOT / ("t7-auth-exception-" + uuid.uuid4().hex)

    def broken_authorizer():
        raise RuntimeError("private auth internals")

    try:
        app = _isolated_app(monkeypatch, root, broken_authorizer)
        response = app.test_client().get("/api/research/knowledge/status")
        assert response.status_code == 403
        assert response.get_json() == {"reason": "research_authorization_required", "status": "unavailable"}
        assert "private auth internals" not in response.get_data(as_text=True)
    finally:
        root.resolve().relative_to(ALLOWED_ROOT.resolve())
        if root.exists():
            shutil.rmtree(root)


def test_unknown_forecast_flows_to_isolated_snapshot_index_and_report(monkeypatch):
    root = ALLOWED_ROOT / ("t7-report-" + uuid.uuid4().hex)
    try:
        app = _isolated_app(monkeypatch, root, lambda: True)
        client = app.test_client()
        payload = {
            "instrument_id": "<script>alert(1)</script>",
            "anchor_at": "2026-01-05T09:00:00+08:00",
            "target_version": "next_3_valid_stock_bars_v1",
            "input_refs": [],
            "feature_values": {"observed": None},
            "retrieval": None,
            "model_version": None,
            "factor_set_version": None,
            "input_status": "unknown",
            "input_reasons": ["synthetic_data_unavailable"],
            "request_id": "t7-synthetic-unknown",
        }

        created = client.post("/api/research/knowledge/forecast", json=payload)
        assert created.status_code == 200
        result = created.get_json()
        assert result["snapshot"]["output_status"] == "unavailable"
        assert result["snapshot"]["direction"] == "unknown"
        assert result["run_id"]

        index = client.get("/api/research/knowledge/")
        report = client.get("/api/research/knowledge/report/" + result["snapshot"]["snapshot_id"])
        assert index.status_code == report.status_code == 200
        index_html = index.get_data(as_text=True)
        report_html = report.get_data(as_text=True)
        assert "数据或运行条件不可用" in index_html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in index_html
        assert "<script>alert(1)</script>" not in index_html
        assert "数据或运行条件不可用" in report_html
        assert "synthetic_data_unavailable" in report_html
        assert "unknown=数据无法证实" in report_html
        assert "方向输出属于主目录研究链路" in report_html
    finally:
        root.resolve().relative_to(ALLOWED_ROOT.resolve())
        if root.exists():
            shutil.rmtree(root)


def test_renderers_escape_untrusted_snapshot_and_restricted_evidence():
    malicious = "<img src=x onerror=alert(1)>"
    index = render_research_index([{
        "payload": {"snapshot_id": malicious, "instrument_id": malicious,
                    "anchor_at": "unknown", "output_status": "unknown", "reason_codes": [malicious]},
    }])
    report = render_snapshot_report({
        "payload": {
            "snapshot_id": "synthetic-snapshot",
            "instrument_id": malicious,
            "anchor_at": "2026-01-05T09:00:00+08:00",
            "target_version": "next_3_valid_stock_bars_v1",
            "output_status": "unknown",
            "reason_codes": [malicious],
            "metadata": {
                "retrieval_snapshot": {"evidence_hits": [{
                    "display_allowed": False,
                    "doc_id": "restricted-doc",
                    "source_id": "synthetic-source",
                    "published_at": "unknown",
                    "first_seen_at": "unknown",
                    "content_sha256": "a" * 64,
                    "text": "private source excerpt",
                    "source_uri": "file:///private/path",
                }]},
            },
        },
    })

    for html in (index, report):
        assert malicious not in html
        assert "&lt;img" in html
    assert "private source excerpt" not in report
    assert "file:///private/path" not in report
    assert "该来源仅允许内部研究，不在页面展示原文。" in report
