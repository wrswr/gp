import importlib
import sys

import pytest


@pytest.fixture()
def robyn_module(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)
    module = importlib.import_module("webui.robyn_app")
    yield module
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)


def test_robyn_route_manifest_contains_native_routes(robyn_module):
    manifest = {
        (route["method"], route["route"])
        for route in robyn_module.get_route_manifest()
    }
    native_manifest = {
        (route["method"], route["route"])
        for route in robyn_module.get_native_route_manifest()
    }

    expected_native = {
        ("GET", "/"),
        ("GET", "/desktop"),
        ("GET", "/api/jobs"),
        ("GET", "/api/stock-kline/:stock_code"),
        ("GET", "/api/stock-context/:stock_code"),
        ("POST", "/api/opportunity-discovery/start"),
        ("POST", "/api/batch-analysis/start"),
        ("POST", "/api/pattern-search/match"),
        ("POST", "/api/pattern-search/refresh"),
        ("GET", "/api/trading-clients"),
        ("GET", "/api/snapshot"),
        ("GET", "/api/settings"),
        ("POST", "/api/settings/llm"),
        ("POST", "/api/settings/tushare"),
        ("POST", "/api/settings/data-sources"),
        ("GET", "/api/settings/source-access"),
        ("POST", "/api/settings/source-access"),
        ("GET", "/api/implementation-status"),
        ("POST", "/api/data/ensure"),
        ("GET", "/api/data/jobs/:job_id"),
        ("GET", "/api/portfolio/query-save-history"),
        ("GET", "/api/portfolio/query-save-history/:history_id/preview"),
        ("POST", "/api/portfolio/build"),
        ("GET", "/api/portfolio/jobs/:job_id"),
        ("GET", "/api/portfolio/:portfolio_id"),
        ("POST", "/api/portfolio/:portfolio_id/review"),
        ("POST", "/api/predict"),
        ("POST", "/api/load-model"),
    }
    assert expected_native <= manifest
    assert expected_native <= native_manifest
    assert manifest == native_manifest



def test_source_access_and_daily_source_preferences_are_wired_to_dev_ui(robyn_module):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        initial = client.get("/api/settings/source-access")
        settings = client.get("/api/settings")
        page = client.get("/desktop/settings")
        report_page = client.get('/desktop/reports')
        status_asset = client.get('/static/lumo_implementation_status.js')
        invalid = client.post(
            "/api/settings/source-access",
            json_data={"mode": "owner_confirmed", "confirmed": True, "confirmed_sources": ["not-registered"]},
        )
        saved = client.post(
            "/api/settings/source-access",
            json_data={
                "mode": "owner_confirmed",
                "confirmed": True,
                "confirmed_sources": ["baostock"],
                "purposes": ["historical_research"],
            },
        )
        priority = client.post(
            "/api/settings/data-sources",
            json_data={"daily_ohlcv_priority": ["baostock", "sina", "eastmoney", "tushare"]},
        )
        status = client.get("/api/implementation-status")

    assert initial.status_code == 200
    assert initial.headers.get("Cache-Control") == "no-store"
    assert initial.json()["mode"] == "documented"
    assert initial.json()["provider_credentials_verified"] is False
    assert settings.status_code == 200
    assert settings.headers.get("Cache-Control") == "no-store"
    assert settings.json()["data_sources"]["daily_ohlcv_priority"] == ["eastmoney", "sina", "baostock", "tushare"]
    assert invalid.status_code == 400
    assert saved.status_code == 200
    assert saved.json()["source_access"]["purposes"] == ["historical_research"]
    assert saved.json()["source_access"]["provider_credentials_verified"] is False
    assert priority.status_code == 200
    assert priority.json()["settings"]["data_sources"]["daily_ohlcv_priority"] == ["baostock", "sina", "eastmoney", "tushare"]
    assert status.status_code == 200
    assert b"sourceAccessForm" in page.content
    assert b"dataSourcePriorityForm" in page.content
    assert b"lumo_source_access_settings.js" in page.content
    assert report_page.status_code == 200
    assert b'W0' in report_page.content
    assert b'lumo_implementation_status.js' in report_page.content
    assert status_asset.status_code == 200
    assert b'implementationStatusBody' in status_asset.content


def test_data_ensure_route_rejects_invalid_request_without_network_work(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class Auth:
        def user_for_token(self, token):
            return {"id": "alice", "username": "fixture"} if token == "A" * 54 else None

    monkeypatch.setattr(robyn_module, "_c6_auth_service", lambda: Auth())
    headers = {"Authorization": "Bearer " + "A" * 54}
    with TestClient(robyn_module.app) as client:
        invalid = client.post("/api/data/ensure", json_data={"dataset": "ohlcv", "frequency": "5m"}, headers=headers)
        missing = client.get("/api/data/jobs/not-a-job", headers=headers)

    assert invalid.status_code == 422
    assert invalid.json()["reason_code"] == "provider_capability_unavailable"
    assert missing.status_code == 404
    assert missing.json()["reason_code"] == "job_not_found"


def test_portfolio_routes_fail_closed_without_auth_store_and_render_research_panel(
        robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient

    auth_root = tmp_path / "missing-c5-auth-root"
    monkeypatch.setenv("C5_AUTH_ROOT", str(auth_root))
    with TestClient(robyn_module.app) as client:
        response = client.get("/api/portfolio/query-save-history")
        page = client.get("/desktop/screener")
        static_asset = client.get("/static/lumo_portfolio.js")

    assert response.status_code == 503
    assert response.json()["reason_codes"] == ["auth_store_unavailable"]
    assert not auth_root.exists()
    assert page.status_code == 200
    assert b"portfolioWorkbench" in page.content
    assert b"/static/lumo_portfolio.js" in page.content
    assert static_asset.status_code == 200
    assert b"portfolio-candidate-snapshot-v1" in static_asset.content


def test_watchlist_storage_error_is_not_a_successful_empty_response(robyn_module):
    from robyn.testing import TestClient

    service = robyn_module.webui_core.WATCHLIST_SERVICE
    service.store_path.write_text('{"items": [')
    original = service.store_path.read_bytes()
    with TestClient(robyn_module.app) as client:
        responses = [client.get("/api/watchlist"), client.get("/api/watchlist/alerts")]
        for action in ("add", "remove", "pin"):
            responses.append(client.post(f"/api/watchlist/{action}", json_data={"code": "600519"}))
    for response in responses:
        assert response.status_code == 503
        assert response.json()["error_code"] == "watchlist_storage_unavailable"
        assert "items" not in response.json()
    assert service.store_path.read_bytes() == original


def test_watchlist_api_recovers_saved_list_with_notice(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    service = robyn_module.webui_core.WATCHLIST_SERVICE
    monkeypatch.setattr(service, "quotes", lambda codes: {})
    monkeypatch.setattr(service, "_sector_info", lambda code: {})
    with TestClient(robyn_module.app) as client:
        assert client.post("/api/watchlist/add", json_data={"code": "600519", "name": "贵州茅台"}).status_code == 200
        assert client.post("/api/watchlist/pin", json_data={"code": "600519"}).status_code == 200
        service.store_path.write_text("damaged")
        response = client.get("/api/watchlist")
    assert response.status_code == 200
    assert response.json()["items"][0]["code"] == "600519"
    assert response.json()["items"][0]["pinned"] is True
    assert "备份恢复" in response.json()["storage_notice"]


def test_robyn_native_json_routes(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    monkeypatch.setattr(
        robyn_module.webui_core,
        "_get_stock_kline_payload",
        lambda code, period="daily", limit=120: (
            {
                "code": code,
                "name": "贵州茅台",
                "source": "test",
                "available": True,
                "records": [
                    {"date": "2026-01-01", "open": 1, "close": 1.2, "high": 1.3, "low": 0.9, "volume": 100},
                    {"date": "2026-01-02", "open": 1.2, "close": 1.1, "high": 1.4, "low": 1.0, "volume": 120},
                ],
            },
            None,
        ),
    )
    monkeypatch.setattr(
        robyn_module.webui_core.TRADING_CLIENT_SERVICE,
        "discover_clients",
        lambda refresh=False: {"platform": "test", "clients": [], "generated_at": "test"},
    )

    with TestClient(robyn_module.app) as client:
        jobs_response = client.get("/api/jobs")
        status_response = client.get("/api/model-status")
        models_response = client.get("/api/available-models")
        context_response = client.get("/api/stock-context/600519", query_params={"name": "贵州茅台"})
        match_response = client.post(
            "/api/pattern-search/match",
            json_data={"curve": [1, 2, 3]},
        )

    assert jobs_response.status_code == 200
    assert jobs_response.json() == {"jobs": []}
    assert status_response.status_code == 200
    assert "available" in status_response.json()
    assert models_response.status_code == 200
    assert "kronos-small" in models_response.json()["models"]
    assert context_response.status_code == 200
    assert context_response.json()["stock"]["code"] == "600519"
    assert match_response.status_code == 400
    assert "curve 必须" in match_response.json()["error"]


def test_screener_query_persists_complete_matches_before_display_limit(
        robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient

    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "user-data"))

    def fake_screen(conditions, **kwargs):
        assert conditions == {"market": {"exclude_st": True}, "limit": 10}
        assert kwargs["include_full_matches_for_snapshot"] is True
        matched = [{"code": f"{index:06d}", "name": f"Stock {index}"} for index in range(42)]
        members = ([{"symbol": row["code"], "disposition": "included", "row": row}
                    for row in matched]
                   + [{"symbol": f"{index:06d}", "disposition": "excluded",
                       "reason": "market_condition_not_met", "row": {"code": f"{index:06d}"}}
                      for index in range(42, 120)])
        return {
            "ok": True,
            "updated_at": "2026-11-03T10:00:00",
            "applied": ["market"],
            "base_count": 120,
            "total_matched": 42,
            "returned": 10,
            "stocks": members[:10],
            "dates": {"market": "2026-11-02"},
            "notes": [],
            "disclaimer": "test",
            "_c6_snapshot_members": members,
        }

    monkeypatch.setattr(robyn_module.stock_screener_service, "screen", fake_screen)
    class FakeC6Auth:
        def user_for_token(self, token):
            if token == "A" * 54:
                return {"id": "test-user", "username": "test"}
            return None

    monkeypatch.setattr(robyn_module, "_C6_AUTH_SERVICE", FakeC6Auth())
    with TestClient(robyn_module.app) as client:
        response = client.post(
            "/api/screener/run",
            json_data={"market": {"exclude_st": True}, "limit": 10,
                       "persist_candidate_query": True},
            headers={"Authorization": f"Bearer {'A' * 54}"},
        )
        query_id = response.json()["candidate_snapshot"]["query_id"]
        listed = client.get("/api/c6/candidate-snapshots",
                            headers={"Authorization": f"Bearer {'A' * 54}"})
        restored = client.get(f"/api/c6/candidate-snapshots/{query_id}",
                              headers={"Authorization": f"Bearer {'A' * 54}"})

    assert response.status_code == 200
    body = response.json()
    assert len(body["stocks"]) == 10
    assert body["candidate_snapshot"]["status"] == "saved"
    assert body["candidate_snapshot"]["denominator"] == {
        "requested": 120, "included": 42, "excluded": 78, "not_evaluated": 0,
    }
    assert body["candidate_snapshot"]["provenance_status"] == "caller_declared_unverified"
    assert "_c6_snapshot_members" not in body
    assert listed.status_code == 200
    assert [item["query_id"] for item in listed.json()["items"]] == [query_id]
    assert restored.status_code == 200
    saved = restored.json()["snapshot"]
    assert saved["snapshot_sha256"] == body["candidate_snapshot"]["snapshot_sha256"]
    assert saved["query"]["filters"] == {"market": {"exclude_st": True}, "limit": 10}
    assert saved["query"]["result_scope"] == "complete_base_universe_decisions"
    assert saved["query"]["result_metadata"]["returned_for_display"] == 10
    assert len(saved["members"]) == saved["denominator"]["requested"] == 120
    assert saved["query"]["result_metadata"]["decision_denominator_complete"] is True
    assert sum(member["disposition"] == "included" for member in saved["members"]) == 42


def test_c6_candidate_snapshot_api_requires_authenticated_session(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class FakeC6Auth:
        def user_for_token(self, token):
            return None

    monkeypatch.setattr(robyn_module, "_C6_AUTH_SERVICE", FakeC6Auth())
    with TestClient(robyn_module.app) as client:
        response = client.get("/api/c6/candidate-snapshots")
    assert response.status_code == 401
    assert response.json()["error"] == "authorization_required"


def test_c6_candidate_snapshot_routes_isolate_accounts(robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient

    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "user-data"))

    class FakeC6Auth:
        users = {
            "A" * 54: {"id": "user-a", "username": "alice"},
            "B" * 54: {"id": "user-b", "username": "bob"},
        }

        def user_for_token(self, token):
            return self.users.get(token)

    monkeypatch.setattr(robyn_module, "_C6_AUTH_SERVICE", FakeC6Auth())
    payload = {
        "query": {"source": "test-fixture", "filters": {}},
        "members": [{"symbol": "600000.SH", "disposition": "included"}],
    }
    with TestClient(robyn_module.app) as client:
        saved = client.post("/api/c6/candidate-snapshots", json_data=payload,
                            headers={"Authorization": f"Bearer {'A' * 54}"})
        assert saved.status_code == 201
        query_id = saved.json()["snapshot"]["query_id"]

        alice_list = client.get("/api/c6/candidate-snapshots",
                                headers={"Authorization": f"Bearer {'A' * 54}"})
        bob_list = client.get("/api/c6/candidate-snapshots",
                              headers={"Authorization": f"Bearer {'B' * 54}"})
        bob_get = client.get(f"/api/c6/candidate-snapshots/{query_id}",
                             headers={"Authorization": f"Bearer {'B' * 54}"})

    assert alice_list.status_code == 200
    assert [item["query_id"] for item in alice_list.json()["items"]] == [query_id]
    assert bob_list.status_code == 200 and bob_list.json()["items"] == []
    assert bob_get.status_code == 404


def test_c6_daily_forecast_evaluation_is_authenticated_and_account_scoped(robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    from data_store.daily_forecast_repo import DailyForecastRepository
    from tests.test_daily_forecast_repo import _snapshot as repository_snapshot

    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "user-data"))

    class FakeC6Auth:
        users = {
            "A" * 54: {"id": "user-a", "username": "alice"},
            "B" * 54: {"id": "user-b", "username": "bob"},
        }

        def user_for_token(self, token):
            return self.users.get(token)

    monkeypatch.setattr(robyn_module, "_C6_AUTH_SERVICE", FakeC6Auth())
    snapshot = repository_snapshot(
        request_id="api-test-1", generated_at="2026-11-03T09:00:00+08:00"
    )
    alice_repo = DailyForecastRepository(tmp_path / "user-data" / "accounts" / "user-a" / "data")
    alice_repo.create_snapshot(snapshot)

    with TestClient(robyn_module.app) as client:
        unauthenticated = client.get("/api/daily-forecast/evaluation")
        alice = client.get("/api/daily-forecast/evaluation",
                           headers={"Authorization": f"Bearer {'A' * 54}"})
        bob = client.get("/api/daily-forecast/evaluation",
                         headers={"Authorization": f"Bearer {'B' * 54}"})

    assert unauthenticated.status_code == 401
    assert alice.status_code == 200
    assert alice.json()["requested_forecast_denominator"] == 1
    assert alice.json()["models"][0]["horizons"]["1"]["label_state_counts"] == {"pending": 1}
    assert alice.json()["effect_status"] == "not_confirmed"
    assert alice.headers.get("cache-control") == "no-store"
    assert bob.status_code == 200 and bob.json()["requested_forecast_denominator"] == 0


def test_c6_auth_login_me_logout_flow(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class FakeC6Auth:
        logged_out = False

        def login(self, username, password):
            assert username == "alice" and password == "valid-password"
            return {"id": "user-a", "username": "alice"}, "A" * 54

        def user_for_token(self, token):
            return {"id": "user-a", "username": "alice"} if token == "A" * 54 else None

        def logout(self, token):
            assert token == "A" * 54
            self.logged_out = True

    auth = FakeC6Auth()
    monkeypatch.setattr(robyn_module, "_C6_AUTH_SERVICE", auth)
    with TestClient(robyn_module.app) as client:
        login = client.post("/api/c6/auth/login", json_data={
            "username": "alice", "password": "valid-password",
        })
        assert login.status_code == 200
        assert login.json()["access_token"] == "A" * 54
        me = client.get("/api/c6/auth/me", headers={"Authorization": f"Bearer {'A' * 54}"})
        assert me.status_code == 200 and me.json()["user"]["id"] == "user-a"
        logout = client.post("/api/c6/auth/logout", headers={"Authorization": f"Bearer {'A' * 54}"})
        assert logout.status_code == 200 and auth.logged_out


def test_daily_forecast_preview_is_unconfirmed_and_never_persisted(robyn_module):
    from robyn.testing import TestClient

    rows = []
    for index in range(25):
        close = 10.0 + index * 0.1
        rows.append({"date": f"2026-10-{index + 1:02d}", "open": close,
                     "high": close * 1.02, "low": close * 0.98, "close": close})
    with TestClient(robyn_module.app) as client:
        response = client.post("/api/daily-forecast/preview", json_data={
            "code": "600000.SH", "model": "B1",
            "kline_payload": {"period": "daily", "available": True,
                              "source": "test-fixture", "data_received_at": "2026-11-03T08:00:00Z",
                              "price_adjustment": "qfq", "records": rows},
        })

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["status"] == "not_confirmed"
    assert body["persisted"] is False
    assert body["forecast"]["target_contract"]["version"] == "close-session-return-v1"
    assert body["forecast"]["target_contract"]["target_resolution"] == "unconfirmed"
    assert body["forecast"]["target_contract"]["target_dates"] == [None, None, None]
    assert body["compatibility_status"] == "not_confirmed"
    assert len(body["forecast"]["horizon_results"]) == 3


def test_formal_daily_forecast_requires_auth_and_ignores_client_evidence(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class FakeC6Auth:
        def user_for_token(self, token):
            return {"id": "user-a", "username": "alice"} if token == "A" * 54 else None

    monkeypatch.setattr(robyn_module, "_C6_AUTH_SERVICE", FakeC6Auth())
    monkeypatch.setattr(robyn_module, "_C6_DAILY_EVIDENCE_RESOLVER", None)
    with TestClient(robyn_module.app) as client:
        unauthenticated = client.post("/api/daily-forecast/run", json_data={
            "code": "600000.SH", "requested_start": "2026-10-01",
            "requested_end": "2026-10-30", "model": "B1",
        })
        blocked = client.post("/api/daily-forecast/run", json_data={
            "code": "600000.SH", "requested_start": "2026-10-01",
            "requested_end": "2026-10-30", "model": "B1",
            "evidence": {"source_evidence_signature_verified": True,
                         "identity_context_verified": True,
                         "input_freshness_verified": True},
            "records": [{"date": "2026-10-30", "close": 10}],
        }, headers={"Authorization": f"Bearer {'A' * 54}"})

    assert unauthenticated.status_code == 401
    assert blocked.status_code == 503
    assert blocked.json()["status"] == "unavailable"
    assert blocked.json()["persisted"] is False
    assert blocked.json()["forecast"] is None
    assert blocked.json()["reasons"] == ["trusted_daily_evidence_resolver_not_configured"]


def test_formal_daily_forecast_uses_server_resolver_and_account_scope(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class FakeC6Auth:
        def user_for_token(self, token):
            return {"id": "user-a", "username": "alice"} if token == "A" * 54 else None

    resolver_calls = []

    def resolver(**kwargs):
        resolver_calls.append(kwargs)
        return {
            "identity_context_verified": True,
            "source_contract_version": "fixture-unverified-v1",
        }

    monkeypatch.setattr(robyn_module, "_C6_AUTH_SERVICE", FakeC6Auth())
    monkeypatch.setattr(robyn_module, "_C6_DAILY_EVIDENCE_RESOLVER", resolver)
    with TestClient(robyn_module.app) as client:
        response = client.post("/api/daily-forecast/run", json_data={
            "code": "600000.SH", "requested_start": "2026-10-01",
            "requested_end": "2026-10-30", "model": "B1",
            "user_id": "user-b",
            "evidence": {"identity_context_verified": True,
                         "source_contract_version": "client-forged-v1",
                         "source_evidence_signature_verified": True},
            "records": [{"date": "2026-10-30", "close": 10}],
        }, headers={"Authorization": f"Bearer {'A' * 54}"})

    assert resolver_calls == [{
        "code": "600000.SH", "start": "2026-10-01", "end": "2026-10-30",
        "user_id": "user-a",
    }]
    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"
    assert response.json()["persisted"] is False
    assert response.json()["reasons"] == ["exact_persisted_range_missing"]


def test_formal_daily_forecast_maps_runtime_unavailable_to_503(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class FakeC6Auth:
        def user_for_token(self, token):
            return {"id": "user-a", "username": "alice"} if token == "A" * 54 else None

    monkeypatch.setattr(robyn_module, "_C6_AUTH_SERVICE", FakeC6Auth())
    monkeypatch.setattr(robyn_module, "_C6_DAILY_EVIDENCE_RESOLVER",
                        lambda **_kwargs: {"identity_context_verified": True})
    monkeypatch.setattr(
        robyn_module,
        "run_formal_daily_forecast",
        lambda **_kwargs: {
            "success": False,
            "status": "unavailable",
            "persisted": False,
            "forecast": None,
            "reasons": ["daily_storage_open_failed"],
        },
    )
    with TestClient(robyn_module.app) as client:
        response = client.post(
            "/api/daily-forecast/run",
            json_data={"code": "600000.SH", "requested_start": "2026-10-01",
                       "requested_end": "2026-10-30", "model": "B1"},
            headers={"Authorization": f"Bearer {'A' * 54}"},
        )

    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"
    assert response.json()["reasons"] == ["daily_storage_open_failed"]


def test_formal_kronos_route_uses_only_loaded_server_model_identity(robyn_module, monkeypatch):
    from types import SimpleNamespace
    from robyn.testing import TestClient
    from webui.services import model_runtime

    class FakeC6Auth:
        def user_for_token(self, token):
            return {"id": "user-a", "username": "alice"} if token == "A" * 54 else None

    server_model_ref = {"model_id": "northwind9898/Kronos-small", "version": "content-pinned",
                        "model_version": "content-pinned", "weights_sha256": "b" * 64,
                        "tokenizer_sha256": "c" * 64, "context_length": 512}
    predictor = object()
    runtime_context = SimpleNamespace(
        get_loaded_model_descriptor=lambda: server_model_ref,
        get_predictor=lambda: predictor,
        pandas=object(),
    )
    monkeypatch.setattr(robyn_module, "_C6_AUTH_SERVICE", FakeC6Auth())
    monkeypatch.setattr(robyn_module, "_C6_DAILY_EVIDENCE_RESOLVER",
                        lambda **_kwargs: {"identity_context_verified": True})
    monkeypatch.setattr(robyn_module.webui_core, "_model_runtime_context", lambda: runtime_context)
    runner_calls = []

    def fake_kronos_runner(records, target_dates, *, predictor, pandas, model_ref):
        runner_calls.append((records, target_dates, predictor, pandas, model_ref))
        return ([{"close": 11.0}, {"close": 11.1}, {"close": 11.2}],
                {**server_model_ref, "prediction_parameters": {"pred_len": 3}})

    monkeypatch.setattr(model_runtime, "run_kronos_daily_bars", fake_kronos_runner)
    formal_calls = {}

    def fake_formal_service(**kwargs):
        formal_calls.update(kwargs)
        bars, descriptor = kwargs["kronos_runner"](
            [{"date": "2026-11-03", "close": 10.0}],
            ["2026-11-04", "2026-11-05", "2026-11-06"],
        )
        assert bars[0]["close"] == 11.0
        assert descriptor["weights_sha256"] == "b" * 64
        return {"success": True, "status": "forecast_generated_not_accuracy_confirmed",
                "forecast_accuracy_confirmed": False}

    monkeypatch.setattr(robyn_module, "run_formal_daily_forecast", fake_formal_service)
    with TestClient(robyn_module.app) as client:
        response = client.post("/api/daily-forecast/run", json_data={
            "code": "600000.SH", "requested_start": "2026-10-01",
            "requested_end": "2026-11-03", "model": "KRONOS",
            "model_ref": {"model_id": "client-forged", "weights_sha256": "0" * 64},
            "records": [{"date": "2026-11-03", "close": 999.0}],
        }, headers={"Authorization": f"Bearer {'A' * 54}"})

    assert response.status_code == 201
    assert formal_calls["model"] == "KRONOS"
    assert formal_calls["kronos_model_ref"] == server_model_ref
    assert runner_calls[0][2] is predictor
    assert runner_calls[0][3] is runtime_context.pandas


def test_c6_model_load_requires_auth_and_limits_profile(robyn_module, monkeypatch):
    from types import SimpleNamespace
    from robyn.testing import TestClient

    class FakeC6Auth:
        def user_for_token(self, token):
            return {"id": "user-a", "username": "alice"} if token == "A" * 54 else None

    calls = []
    monkeypatch.setattr(robyn_module, "_C6_AUTH_SERVICE", FakeC6Auth())
    monkeypatch.setattr(robyn_module.webui_core, "_model_runtime_context", lambda: SimpleNamespace())
    monkeypatch.setattr(robyn_module, "load_c6_pinned_model_payload", lambda body, _ctx: (
        calls.append(body) or ({"success": True, "daily_archive_ready": True}, 200)
    ))
    with TestClient(robyn_module.app) as client:
        unauthenticated = client.post("/api/c6/model/load", json_data={"model_key": "kronos-mini"})
        unsupported = client.post("/api/c6/model/load", json_data={"model_key": "kronos-base"},
                                  headers={"Authorization": f"Bearer {'A' * 54}"})
        loaded = client.post("/api/c6/model/load", json_data={"model_key": "kronos-mini", "device": "cpu"},
                             headers={"Authorization": f"Bearer {'A' * 54}"})

    assert unauthenticated.status_code == 401
    assert unsupported.status_code == 422
    assert loaded.status_code == 200
    assert loaded.json()["daily_archive_ready"] is True
    assert calls == [{"model_key": "kronos-mini", "device": "cpu"}]


def test_daily_forecast_preview_rejects_intraday_payload(robyn_module):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        response = client.post("/api/daily-forecast/preview", json_data={
            "code": "600000.SH",
            "kline_payload": {"period": "5m", "records": []},
        })
    assert response.status_code == 422
    assert response.json()["success"] is False


def test_stock_analysis_page_exposes_read_only_daily_forecast_preview(robyn_module):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        response = client.get("/")
    assert response.status_code == 200
    assert 'id="c6DailyForecastRun"' in response.text
    assert '<option value="KRONOS">Kronos（服务端就绪后可归档）</option>' in response.text
    assert 'id="c6DailyForecastResults"' in response.text
    assert 'id="c6DailyForecastEvaluate"' in response.text
    assert 'id="c6DailyForecastEvaluationStatus"' in response.text
    assert "/static/lumo_c6_daily_forecast.js" in response.text


def test_robyn_native_template_static_and_path_params(robyn_module):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        desktop_response = client.get("/desktop")
        missing_page_response = client.get("/desktop/missing")
        static_response = client.get("/static/lumo_desktop.css")
        bad_kline_response = client.get("/api/stock-kline/bad")
        bad_context_response = client.get("/api/stock-context/bad")
        missing_job_response = client.get("/api/jobs/missing")

    assert desktop_response.status_code == 200
    assert b"Lumo Trade" in desktop_response.content
    assert missing_page_response.status_code == 404
    assert static_response.status_code == 200
    assert b"app-shell" in static_response.content
    assert bad_kline_response.status_code == 400
    assert bad_kline_response.json() == {"error": "Invalid stock code"}
    assert bad_context_response.status_code == 400
    assert bad_context_response.json() == {"error": "Invalid stock code"}
    assert missing_job_response.status_code == 404
    assert missing_job_response.json() == {"error": "Job not found"}


def test_robyn_native_query_params(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    refresh_values = []

    def fake_discover_clients(refresh=False):
        refresh_values.append(refresh)
        return {"platform": "test", "clients": [], "generated_at": "test"}

    monkeypatch.setattr(
        robyn_module.webui_core.TRADING_CLIENT_SERVICE,
        "discover_clients",
        fake_discover_clients,
    )

    with TestClient(robyn_module.app) as client:
        stocks_response = client.get(
            "/api/pattern-search/stocks",
            query_params={"q": "", "limit": "2"},
        )
        trading_response = client.get(
            "/api/trading-clients",
            query_params={"refresh": "true"},
        )

    assert stocks_response.status_code == 200
    assert stocks_response.json() == {"stocks": [], "count": 0}
    assert trading_response.status_code == 200
    assert "clients" in trading_response.json()
    assert refresh_values == [True]


def test_robyn_stock_dashboard_refresh_query_forces_market_refresh(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    seen = []

    def fake_dashboard(force_market_refresh=False):
        seen.append(force_market_refresh)
        return {"intelligence": {"eastmoney": {"concept_boards": []}}}

    monkeypatch.setattr(robyn_module.webui_core, "_build_market_dashboard", fake_dashboard)
    monkeypatch.setattr(robyn_module.webui_core, "_load_latest_opportunities", lambda: {})
    monkeypatch.setattr(robyn_module.webui_core, "_load_batch_summary", lambda: {})
    monkeypatch.setattr(robyn_module.webui_core, "_load_report_history", lambda: [])
    monkeypatch.setattr(robyn_module.webui_core, "_module_health", lambda: {})
    monkeypatch.setattr(robyn_module.webui_core, "_get_job_snapshot", lambda: [])

    with TestClient(robyn_module.app) as client:
        normal_response = client.get("/api/stock-dashboard")
        refresh_response = client.get("/api/stock-dashboard", query_params={"refresh": "1"})

    assert normal_response.status_code == 200
    assert refresh_response.status_code == 200
    assert seen == [False, True]


def test_robyn_native_job_start_validation(robyn_module):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        bad_batch_response = client.post("/api/batch-analysis/start", json_data={})
        bad_trading_response = client.post("/api/trading-clients/open", json_data={})

    assert bad_batch_response.status_code == 400
    assert "stock code" in bad_batch_response.json()["error"]
    assert bad_trading_response.status_code == 400
    assert bad_trading_response.json() == {"success": False, "error": "参数不完整"}


def test_robyn_desktop_discovery_live_page(robyn_module):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        resp = client.get("/desktop/discovery_live")

    assert resp.status_code == 200
    assert b'id="dlvRoot"' in resp.content


def test_robyn_markdown_report_served_with_utf8_charset(robyn_module):
    """.md 报告必须带 charset=utf-8(曾以 octet-stream 直出导致中文乱码)。"""
    from robyn.testing import TestClient

    results_dir = robyn_module.webui_core.RESULTS_DIR
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "opportunity_top10_test.md").write_text("# 测试报告\n中文内容", encoding="utf-8")

    with TestClient(robyn_module.app) as client:
        resp = client.get("/analysis-reports/results/opportunity_top10_test.md")

    assert resp.status_code == 200
    ctype = "".join(resp.headers.get("content-type") or resp.headers.get("Content-Type") or "")
    assert "charset=utf-8" in ctype.lower(), ctype
    assert "测试报告" in resp.text


def test_robyn_native_settings_routes(robyn_module):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        settings_response = client.get("/api/settings")
        llm_response = client.post(
            "/api/settings/llm",
            json_data={"enabled_models": ["Provider/Model"], "api_keys": {"Provider": "sk-test"}},
        )
        tushare_response = client.post(
            "/api/settings/tushare",
            # 用真实形状的假 Token:占位值 12345678901234567890 会被
            # _looks_like_placeholder_token 判为未配置(configured=False),
            # 且历史上曾因环境泄漏被写进真实配置、清掉用户真 Token。
            json_data={"token": "f" * 40, "timeout": 45, "retry_count": 2},
        )

    assert settings_response.status_code == 200
    assert "llm" in settings_response.json()
    assert llm_response.status_code == 200
    assert llm_response.json()["success"] is True
    assert tushare_response.status_code == 200
    assert tushare_response.json()["settings"]["tushare"]["configured"] is True


def test_robyn_native_prediction_validation(robyn_module, tmp_path):
    from robyn.testing import TestClient

    data_file = tmp_path / "sample.csv"
    data_file.write_text(
        "timestamps,open,high,low,close,volume\n"
        "2026-01-01,1,2,0.5,1.5,100\n"
        "2026-01-02,1.5,2.5,1,2,120\n",
        encoding="utf-8",
    )

    with TestClient(robyn_module.app) as client:
        missing_path_response = client.post("/api/predict", json_data={})
        not_loaded_response = client.post(
            "/api/predict",
            json_data={"file_path": str(data_file), "lookback": 1, "pred_len": 1},
        )

    assert missing_path_response.status_code == 400
    assert missing_path_response.json() == {"error": "File path cannot be empty"}
    assert not_loaded_response.status_code == 400
    assert not_loaded_response.json() == {"error": "Kronos model not loaded, please load model first"}


def test_robyn_stock_analysis_suite_get(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    captured = {}

    class _StubSvc:
        def get_suite(self, code, name="", **kwargs):
            captured.update(kwargs)
            return {
                "success": True,
                "stock": {"code": code, "name": name, "market": "XSHE", "sector": "—"},
                "warnings": [],
            }

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _StubSvc())
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda _code: ({"price": 66.66, "quote_date": "2026-10-23", "source": "tencent"}, None),
    )

    client = TestClient(robyn_module.app)
    response = client.get("/api/stock-analysis-suite/000001?name=平安银行")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["stock"]["code"] == "000001"
    assert body["stock"]["name"] == "平安银行"
    assert captured["current_price"] == 66.66
    assert captured["force_refresh"] is True


def test_robyn_stock_analysis_suite_stops_without_online_quote(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class _MustNotRun:
        def get_suite(self, *args, **kwargs):
            raise AssertionError("analysis must not run without an online quote")

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _MustNotRun())
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda _code: (None, "在线行情源未返回该股票的当日行情，已停止本次研判。"),
    )
    with TestClient(robyn_module.app) as client:
        response = client.get("/api/stock-analysis-suite/000001")

    assert response.status_code == 503
    body = response.json()
    assert body["success"] is False
    assert body["state"] == "online_data_unavailable"
    assert body["analysis"] is None
    assert "已停止本次研判" in body["error"]


def test_robyn_stock_analysis_suite_capital_rankings_get(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class _StubSvc:
        def get_capital_rankings(self, code, **kwargs):
            return {
                "success": True,
                "capital_rankings": {
                    "code": code,
                    "days": kwargs.get("days"),
                    "start_date": kwargs.get("start_date"),
                    "end_date": kwargs.get("end_date"),
                },
            }

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _StubSvc())
    client = TestClient(robyn_module.app)
    response = client.get(
        "/api/stock-capital-rankings/000001"
        "?days=20&start_date=2026-06-01&end_date=2026-06-04"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["capital_rankings"] == {
        "code": "000001",
        "days": 20,
        "start_date": "2026-06-01",
        "end_date": "2026-06-04",
    }


def test_robyn_stock_analysis_suite_invalid_code(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class _ErrSvc:
        def get_suite(self, code, name="", **_kwargs):
            raise ValueError(f"invalid stock code: {code!r}")

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _ErrSvc())
    client = TestClient(robyn_module.app)
    response = client.get("/api/stock-analysis-suite/INVALID")
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert "invalid" in body["error"]


def test_robyn_stock_analysis_suite_ai_post_success(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    captured = {}

    class _StubSvc:
        def trigger_ai_interpretation(self, code, name="", model_full_key=None, force_refresh=False):
            captured["code"] = code
            captured["name"] = name
            captured["model_full_key"] = model_full_key
            captured["force_refresh"] = force_refresh
            return {
                "success": True,
                "status": "ready",
                "report": "## 1. 核心定性\n平安银行...",
                "token_usage": 3651,
                "generated_at": "2026-05-23T14:32:05",
                "cached_path": "reports/stock_suite/000001_20260523_143205.md",
            }

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _StubSvc())
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda _code: ({"price": 66.66, "quote_date": "2026-10-23", "source": "tencent"}, None),
    )

    with TestClient(robyn_module.app) as client:
        response = client.post(
            "/api/stock-analysis-suite/000001/ai",
            json_data={"name": "平安银行", "force_refresh": True, "model_full_key": "DeepSeek/v3"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["status"] == "ready"
    assert body["token_usage"] == 3651
    assert captured == {
        "code": "000001",
        "name": "平安银行",
        "model_full_key": "DeepSeek/v3",
        "force_refresh": True,
    }


def test_robyn_stock_analysis_suite_ai_stops_without_online_quote(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class _MustNotRun:
        def start_ai_interpretation(self, *args, **kwargs):
            raise AssertionError("AI analysis must not start without an online quote")

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _MustNotRun())
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda _code: (None, "在线行情源未返回该股票的当日行情，已停止本次研判。"),
    )
    with TestClient(robyn_module.app) as client:
        response = client.post("/api/stock-analysis-suite/000001/ai", json_data={})

    assert response.status_code == 503
    body = response.json()
    assert body["success"] is False
    assert body["report"] is None
    assert "数据不足" not in body["error"]


def test_robyn_stock_analysis_suite_ai_post_invalid_code(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class _ErrSvc:
        def trigger_ai_interpretation(self, code, name="", model_full_key=None, force_refresh=False):
            raise ValueError(f"invalid stock code: {code!r}")

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _ErrSvc())

    with TestClient(robyn_module.app) as client:
        response = client.post(
            "/api/stock-analysis-suite/INVALID/ai",
            json_data={},
        )

    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert "invalid" in body["error"]


def test_diagnostics_data_sources_returns_summary(robyn_module, tmp_path, monkeypatch):
    """/api/diagnostics/data-sources 返回最近 24h sync_log 摘要。"""
    from robyn.testing import TestClient

    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "diag.sqlite"))
    from data_store import connection, sync_log_repo

    connection.reset_for_testing()
    try:
        import datetime as _dt
        now = _dt.datetime.now()
        recent = (now - _dt.timedelta(hours=1)).isoformat(timespec="seconds")
        recent2 = (now - _dt.timedelta(hours=2)).isoformat(timespec="seconds")
        sync_log_repo.append("lhb", "000001.SZ", recent, "ok", rows=42)
        sync_log_repo.append("hsgt", "", recent2, "failed", error="429")

        with TestClient(robyn_module.app) as client:
            response = client.get("/api/diagnostics/data-sources")

        assert response.status_code == 200
        body = response.json()
        assert "lhb" in body
        assert body["lhb"]["ok"] == 1
        assert "hsgt" in body
        assert body["hsgt"]["failed"] == 1
    finally:
        connection.reset_for_testing()


def test_panel_overlay_endpoint_returns_overlay(robyn_module, monkeypatch):
    """POST /…/panel-overlay 返回 {success, overlay, merged_panel}。service 层 stub（经 robyn_module.webui_core）。"""
    from robyn.testing import TestClient

    fake = {
        "success": True,
        "overlay": {"reviewed": True, "tier": "deep", "data_status": "fresh",
                    "great_divide_override": {"punchline": "多头占优"}, "risks": ["x"],
                    "panel_insights": {}, "buy_zones": {"value": [], "growth": [],
                    "technical": [], "youzi": []}, "narrative_override": None,
                    "last_updated": "2026-05-30T14:00:00", "reason": None},
        "merged_panel": {"great_divide": {"punchline": "多头占优"}},
    }
    monkeypatch.setattr(robyn_module.webui_core.STOCK_SUITE_SERVICE, "trigger_panel_overlay",
                        lambda code, tier="deep", force_refresh=False: fake)
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda _code: ({"price": 1.0, "quote_date": "2026-10-23"}, None),
    )

    with TestClient(robyn_module.app) as client:
        resp = client.post("/api/stock-analysis-suite/000001/panel-overlay",
                           json_data={"tier": "deep"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["overlay"]["reviewed"] is True
    assert body["merged_panel"]["great_divide"]["punchline"] == "多头占优"


def test_panel_overlay_endpoint_bad_code_returns_400(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    def _raise(code, tier="deep", force_refresh=False):
        raise ValueError("bad code")

    monkeypatch.setattr(robyn_module.webui_core.STOCK_SUITE_SERVICE, "trigger_panel_overlay", _raise)
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda _code: ({"price": 1.0, "quote_date": "2026-10-23"}, None),
    )

    with TestClient(robyn_module.app) as client:
        resp = client.post("/api/stock-analysis-suite/zzz/panel-overlay", json_data={"tier": "deep"})

    assert resp.status_code == 400


def test_configure_server_defaults_to_concurrent_workers(robyn_module, monkeypatch):
    """workers=1时所有同步handler串行：一个8s的Sina K线请求会卡住整页导航。"""
    monkeypatch.delenv("ROBYN_WORKERS", raising=False)

    robyn_module.configure_server_from_env()

    assert robyn_module.app.config.workers >= 4
    assert robyn_module.app.config.processes == 1


def test_configure_server_respects_workers_env(robyn_module, monkeypatch):
    monkeypatch.setenv("ROBYN_WORKERS", "2")

    robyn_module.configure_server_from_env()

    assert robyn_module.app.config.workers == 2


def test_offline_test_mode_skips_network_and_background_startup(robyn_module, monkeypatch):
    monkeypatch.setenv("KRONOS_OFFLINE_TEST_MODE", "1")
    calls = []
    monkeypatch.setattr(robyn_module.webui_core, "mark_interrupted_jobs_on_boot",
                        lambda: calls.append("reconcile"))
    monkeypatch.setattr(robyn_module.license_service, "license_required",
                        lambda: (_ for _ in ()).throw(AssertionError("offline mode must not warm license")))
    monkeypatch.setattr(robyn_module.webui_core, "start_market_monitor",
                        lambda: calls.append("market"))
    monkeypatch.setattr(robyn_module.webui_core, "start_pattern_autorefresh",
                        lambda: calls.append("pattern"))
    monkeypatch.setattr(robyn_module.webui_core, "start_paper_eod",
                        lambda: calls.append("paper"))
    monkeypatch.setattr(robyn_module.webui_core, "start_stock_push_scheduler",
                        lambda: calls.append("stock_push"))
    monkeypatch.setattr(robyn_module.quant_radar_service, "start_autosave",
                        lambda: calls.append("quant_radar"))
    monkeypatch.setattr(robyn_module.webui_core, "start_sector_refresh",
                        lambda: calls.append("sector"))

    next(iter(robyn_module.app.event_handlers.values())).handler()

    assert calls == ["reconcile"]


def test_default_startup_preserves_background_services(robyn_module, monkeypatch):
    monkeypatch.delenv("KRONOS_OFFLINE_TEST_MODE", raising=False)
    calls = []
    monkeypatch.setattr(robyn_module.webui_core, "mark_interrupted_jobs_on_boot",
                        lambda: calls.append("reconcile"))
    monkeypatch.setattr(robyn_module.license_service, "license_required", lambda: False)
    monkeypatch.setattr(robyn_module.webui_core, "start_market_monitor",
                        lambda: calls.append("market"))
    monkeypatch.setattr(robyn_module.webui_core, "start_pattern_autorefresh",
                        lambda: calls.append("pattern"))
    monkeypatch.setattr(robyn_module.webui_core, "start_paper_eod",
                        lambda: calls.append("paper"))
    monkeypatch.setattr(robyn_module.webui_core, "start_stock_push_scheduler",
                        lambda: calls.append("stock_push"))
    monkeypatch.setattr(robyn_module.quant_radar_service, "start_autosave",
                        lambda: calls.append("quant_radar"))
    monkeypatch.setattr(robyn_module.webui_core, "start_sector_refresh",
                        lambda: calls.append("sector"))

    next(iter(robyn_module.app.event_handlers.values())).handler()

    assert calls == ["reconcile", "market", "pattern", "paper", "stock_push", "quant_radar", "sector"]
