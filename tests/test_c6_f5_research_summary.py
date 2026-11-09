import hashlib
import importlib
import sys
from pathlib import Path

import pytest

from analysis.c6_research_summary import load_c6_research_summary


def test_summary_reader_returns_frozen_aggregate_and_denominators():
    root = Path(__file__).resolve().parents[1]
    payload = load_c6_research_summary(root)
    assert payload["effect_status"] == "not_confirmed"
    assert [item["sessions"] for item in payload["horizons"]] == [1, 2, 3]
    assert all(item["requested"] == item["scored"] == 2200 for item in payload["horizons"])
    assert payload["summary_sha256"] == hashlib.sha256(
        (Path(root) / "data_store" / "c6_f4_research_summary.json").read_bytes()
    ).hexdigest()


def test_summary_reader_fails_closed_on_artifact_tampering(tmp_path):
    source_root = Path(__file__).resolve().parents[1]
    artifact = source_root / "data_store" / "c6_f4_research_summary.json"
    target = tmp_path / "data_store" / artifact.name
    target.parent.mkdir()
    target.write_bytes(artifact.read_bytes() + b" ")
    with pytest.raises(ValueError, match="integrity_mismatch"):
        load_c6_research_summary(tmp_path)


@pytest.fixture
def robyn_module(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    monkeypatch.setenv("KRONOS_DISABLE_QUANT_RADAR_AUTOSAVE", "1")
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)
    module = importlib.import_module("webui.robyn_app")
    yield module
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)


def test_f5_routes_and_page_are_registered_without_live_model_calls(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    expected = {
        ("GET", "/research/c6"),
        ("GET", "/api/c6/research-summary"),
    }
    native = {(row["method"], row["route"]) for row in robyn_module.get_native_route_manifest()}
    assert expected <= native

    monkeypatch.setattr(robyn_module, "load_c6_research_summary", lambda root: {
        "schema": "lumo-c6-f4-research-summary-v1",
        "effect_status": "not_confirmed",
        "summary_sha256": "a" * 64,
        "source": {"dataset": "fixture", "qlib_version": "0.9.5", "confirmation_start": "2024-01-02",
                   "confirmation_end": "2024-01-31", "confirmation_sessions": 22,
                   "target": "C[t+h]/C[t]-1", "raw_evidence_sha256": "b" * 64},
        "horizons": [{"sessions": 1, "requested": 2200, "scored": 2200,
                      "direction_vs_cross_section_mean": 0.5, "mean_daily_rank_ic": 0.0,
                      "mae_z": 1.0, "zero_score_mae_z": 1.0}],
        "limitations": ["historical only"],
    })
    with TestClient(robyn_module.app) as client:
        page = client.get("/research/c6")
        assert page.status_code == 200
        assert "历史回放" in page.text
        assert "not_confirmed" in page.text
        response = client.get("/api/c6/research-summary")
    assert response.status_code == 200
    assert response.json()["effect_status"] == "not_confirmed"
    assert response.json()["horizons"][0]["requested"] == 2200


def test_f5_api_returns_unavailable_on_summary_integrity_failure(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    def fail(_root):
        raise ValueError("c6_research_summary_integrity_mismatch")

    monkeypatch.setattr(robyn_module, "load_c6_research_summary", fail)
    with TestClient(robyn_module.app) as client:
        response = client.get("/api/c6/research-summary")
    assert response.status_code == 503
    assert response.json()["success"] is False
    assert "integrity_mismatch" in response.json()["error"]


def test_f5_api_does_not_disclose_summary_filesystem_path(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    secret_path = r"E:\private\deployment\data_store\c6_f4_research_summary.json"

    def missing(_root):
        raise FileNotFoundError(2, "No such file or directory", secret_path)

    monkeypatch.setattr(robyn_module, "load_c6_research_summary", missing)
    with TestClient(robyn_module.app) as client:
        response = client.get("/api/c6/research-summary")

    assert response.status_code == 503
    assert response.json() == {
        "success": False,
        "error": "c6_research_summary_unavailable",
    }
    assert secret_path not in response.text


def test_f5_page_maps_summary_unavailable_to_safe_user_message():
    root = Path(__file__).resolve().parents[1]
    page = (root / "webui" / "templates" / "c6_research.html").read_text(encoding="utf-8")
    assert "c6_research_summary_unavailable" in page
    assert "研究摘要暂不可用；尚未展示未经核验的数据。" in page
    assert "摘要暂不可用：${error.message}" not in page


def test_f5_summary_is_packaged_but_local_research_data_is_excluded():
    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    ignore_rules = {
        line.strip()
        for line in (root / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }

    assert "COPY . /app" in dockerfile
    assert (root / "data_store" / "c6_f4_research_summary.json").is_file()
    assert {"lab_tmp/", "_t/", "tmp/", "cache/", ".venv-webui/"} <= ignore_rules
    assert "data_store/" not in ignore_rules
    assert "data_store/*.json" not in ignore_rules


def test_c6_page_localizes_limitations_and_keeps_results_scrollable_on_mobile():
    root = Path(__file__).resolve().parents[1]
    page = (root / "webui" / "templates" / "c6_research.html").read_text(encoding="utf-8")
    assert "Historical model replay, not a Lumo forecast archived at the historical decision cutoff." in page
    assert "历史模型回放，并非在历史决策时点归档的 Lumo 预测。" in page
    assert "role=\"region\" aria-label=\"历史回放结果表，可横向滚动\"" in page
    assert "table { min-width:620px" in page
    assert "#summaryHash { overflow-wrap:anywhere; word-break:break-all; }" in page
    assert "main { width:auto; max-width:100%; box-sizing:border-box; margin-top:12px; }" in page
    assert "header,.card,.table-wrap,.controls { box-sizing:border-box; min-width:0; max-width:100%; }" in page
    assert "header > * { min-width:0; max-width:100%; }" in page
    assert ".small,.meta,.status { overflow-wrap:anywhere; }" in page
