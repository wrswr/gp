import base64
import importlib
import sys


def test_primary_app_serves_knowledge_workflow_on_its_own_routes(tmp_path, monkeypatch):
    for name, value in {"KRONOS_USER_DIR": str(tmp_path),
                        "KRONOS_CONFIG_DIR": str(tmp_path / "config"),
                        "KRONOS_DATA_DIR": str(tmp_path / "data"),
                        "KRONOS_DISABLE_TORCH": "1",
                        "KRONOS_DISABLE_QUANT_RADAR_AUTOSAVE": "1",
                        "LUMO_RESEARCH_TOKEN": "x" * 48}.items():
        monkeypatch.setenv(name, value)
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)
    module = importlib.import_module("webui.robyn_app")
    from robyn.testing import TestClient
    credential = base64.b64encode(("research:" + "x" * 48).encode()).decode()
    try:
        with TestClient(module.app) as client:
            denied = client.get("/api/research/knowledge/status")
            assert denied.status_code == 401
            response = client.get("/api/research/knowledge/status", headers={"Authorization": "Basic " + credential})
            assert response.status_code == 200
            assert response.json()["formal_chain_touched"] is False
            assert response.json()["integration_scope"] == "main_directory"
            assert response.json()["source_code_scope"] == "main_repository"
            assert response.json()["data_persistence_scope"] == "runtime_research_volume"
            page = client.get("/api/research/knowledge", headers={"Authorization": "Basic " + credential})
            assert page.status_code == 200
            invalid = client.post("/api/research/knowledge/calendar/import", headers={"Authorization": "Basic " + credential}, json_data={})
            assert invalid.status_code == 400
            desktop = client.get("/desktop").text
            assert 'href="/api/research/knowledge"' in desktop
            assert "127.0.0.1:7071" not in desktop
        assert not (tmp_path / "research/knowledge_graph/research.sqlite3").exists()
    finally:
        sys.modules.pop("webui.robyn_app", None)
        sys.modules.pop("webui.core", None)
