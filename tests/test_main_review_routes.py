import importlib
import sys


def test_review_routes_execute_main_service_under_verified_account(tmp_path, monkeypatch):
    for key, value in {"KRONOS_USER_DIR": str(tmp_path),
                       "KRONOS_CONFIG_DIR": str(tmp_path / "config"),
                       "KRONOS_DATA_DIR": str(tmp_path / "data"),
                       "KRONOS_DISABLE_TORCH": "1", "KRONOS_DISABLE_QUANT_RADAR_AUTOSAVE": "1"}.items():
        monkeypatch.setenv(key, value)
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)
    module = importlib.import_module("webui.robyn_app")
    from robyn.testing import TestClient
    from webui.services.user_context import current_user_id
    class Auth:
        def user_for_token(self, token):
            return {"id": "alice", "username": "fixture"} if token == "A" * 54 else None
    calls = []
    class Provider:
        def get_payload(self, code, **kwargs):
            calls.append((current_user_id(), code, kwargs))
            return None, "synthetic_provider_outage"
    monkeypatch.setattr(module, "_c6_auth_service", lambda: Auth())
    monkeypatch.setattr(module.webui_core, "STOCK_KLINE_SERVICE", Provider())
    try:
        with TestClient(module.app) as client:
            request = {"code": "600000", "request_id": "main-review-1", "mode": "current"}
            assert client.post("/api/daily-forecast", json_data=request).status_code == 401
            assert calls == []
            response = client.post("/api/daily-forecast", json_data=request,
                                   headers={"Authorization": "Bearer " + "A" * 54})
            assert response.status_code == 409
            data = response.json()["data"]
            assert data["daily_forecast"] is None
            assert data["reason_codes"] == ["kline_fetch_failed"]
            assert "synthetic_provider_outage" not in response.text
            assert calls == [("alice", "600000", {"period": "daily", "limit": 500,
                              "force_refresh": True, "purpose": "current_review"})]
            assert not list(tmp_path.rglob("snapshot.json"))
            invalid = client.get("/api/daily-forecast/not-a-valid-id",
                                 headers={"Authorization": "Bearer " + "A" * 54})
            assert invalid.status_code == 400
    finally:
        sys.modules.pop("webui.robyn_app", None)
        sys.modules.pop("webui.core", None)
