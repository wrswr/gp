import importlib
import json
import sys


def test_account_settings_routes_and_template(tmp_path, monkeypatch):
    for name, value in {"KRONOS_USER_DIR": str(tmp_path), "KRONOS_CONFIG_DIR": str(tmp_path / "config"),
                        "KRONOS_DATA_DIR": str(tmp_path / "data"), "KRONOS_DISABLE_PATTERN_AUTOREFRESH": "1",
                        "KRONOS_DISABLE_PAPER_EOD": "1", "KRONOS_DISABLE_QUANT_RADAR_AUTOSAVE": "1"}.items():
        monkeypatch.setenv(name, value)
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)
    module = importlib.import_module("webui.robyn_app")
    from robyn.testing import TestClient

    class Auth:
        def user_for_token(self, token):
            return {"id": "alice" if token == "A" * 54 else "bob", "username": "fixture"} if token in ("A" * 54, "B" * 54) else None

    monkeypatch.setattr(module, "_c6_auth_service", lambda: Auth())
    import webui.services.jvquant_fallback_service as fallback_module
    real_service = fallback_module.JvQuantFallbackService
    paid_calls = []
    def supplier(url, params):
        paid_calls.append((url, dict(params)))
        if "query/server" in url:
            return {"code": 0, "server": "https://fixture.example/sql"}
        return {"code": 0, "data": [{"date": "2026-11-02", "open": 10, "high": 12,
                                        "low": 9, "close": 11, "volume": 100, "amount": 1100}]}
    monkeypatch.setattr(fallback_module, "JvQuantFallbackService",
                        lambda root: real_service(root, request=supplier, endpoint_resolver=lambda s: s))
    class Kline:
        def get_payload(self, *args, **kwargs):
            return {"available": False, "records": []}, None
    monkeypatch.setattr(module.webui_core, "STOCK_KLINE_SERVICE", Kline())
    a, b = {"Authorization": "Bearer " + "A" * 54}, {"Authorization": "Bearer " + "B" * 54}
    secret = "fixture-not-a-real-token-123456"
    try:
        with TestClient(module.app) as client:
            assert client.get("/api/settings/jvquant").status_code == 401
            assert client.post("/api/settings/jvquant", json_data={"token": secret}).status_code == 401
            response = client.post("/api/settings/jvquant", headers=a, json_data={"token": secret, "single_stock_enabled": True})
            assert response.status_code == 200
            assert secret not in json.dumps(response.json())
            assert client.get("/api/settings/jvquant", headers=a).json()["settings"]["configured"]
            assert not client.get("/api/settings/jvquant", headers=b).json()["settings"]["configured"]
            assert client.post("/api/settings/jvquant", headers=a, json_data={"batch_enabled": True}).status_code == 400
            # Ordinary chart reads and unauthenticated opt-in never touch supplier.
            assert client.get("/api/stock-kline/600519").status_code == 200
            assert client.get("/api/stock-kline/600519?jvquant_fallback=1").status_code == 401
            assert paid_calls == []
            minute = client.get("/api/stock-kline/600519?period=5m&jvquant_fallback=1", headers=a)
            assert minute.status_code == 200
            assert minute.json()["data"]["jvquant_fallback_status"] == "unsupported_complete_minute_ohlcv"
            assert paid_calls == []
            daily = client.get("/api/stock-kline/600519?jvquant_fallback=1", headers=a)
            assert daily.status_code == 200
            assert daily.json()["data"]["source"] == "jvquant"
            assert len(paid_calls) == 2
            assert secret not in json.dumps(daily.json())
            assert client.get("/api/stock-kline/600519?jvquant_fallback=1", headers=a).status_code == 200
            assert len(paid_calls) == 2
            assert not client.get("/api/stock-kline/600519?jvquant_fallback=1", headers=b).json()["data"]["available"]
            assert len(paid_calls) == 2
            # Authenticated suite requests get a disposable orchestrator instead
            # of seeding the shared suite cache with account-specific data.
            import webui.services.stock_suite_service as suite_module
            constructed = []
            class PrivateSuite:
                def __init__(self):
                    constructed.append(self)
                def get_suite(self, code, **kwargs):
                    assert fallback_module.active_service() is not None
                    return {"success": True, "stock": {"code": code}}
            monkeypatch.setattr(suite_module, "StockSuiteService", PrivateSuite)
            monkeypatch.setattr(module.webui_core, "_online_quote_for_analysis", lambda code: ({"price": 11}, None))
            suite_response = client.get("/api/stock-analysis-suite/600519?jvquant_fallback=1", headers=a)
            assert suite_response.status_code == 200
            assert suite_response.json()["jvquant_fallback_policy"]["cache_scope"] == "request_local_suite"
            assert len(constructed) == 1
        assert json.loads((tmp_path / "accounts/alice/config/jvquant_config.json").read_text())["token"] == secret
        html = module.TEMPLATE_ENV.get_template("desktop.html").render(active_page="settings", page={}, pages={})
        assert 'id="jvquantSettingsForm"' in html
        assert 'lumo_jvquant_settings.js' in html
        assert secret not in html
    finally:
        sys.modules.pop("webui.robyn_app", None)
        sys.modules.pop("webui.core", None)
