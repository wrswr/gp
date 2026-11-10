"""Read/cache confirmation boundaries; all providers are offline fixtures."""
from datetime import datetime, timedelta, timezone
import importlib
import json
from pathlib import Path
import sys

import pytest

from data_store.source_access_settings import load_access_settings, save_access_settings, settings_path
from data_store.source_rights_gate import check_source_rights, DEFAULT_REGISTRY_PATH


@pytest.fixture
def registered(tmp_path):
    registry = json.loads(DEFAULT_REGISTRY_PATH.read_text(encoding="utf-8"))
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(registry), encoding="utf-8")
    config = tmp_path / "config"
    save_access_settings(config, {"mode": "owner_confirmed", "confirmed": True,
                                 "confirmed_sources": ["eastmoney", "tencent", "baostock"]},
                         environment="isolated-lab")
    return registry, path, config


def decision(registered, source="eastmoney", dataset="quote", frequency="realtime", purpose="current_review", **kwargs):
    _, registry, config = registered
    return check_source_rights(source, dataset, purpose, frequency=frequency,
                               registry_path=registry, access_policy_path=settings_path(config), **kwargs)


def rewrite(registered):
    registered[1].write_text(json.dumps(registered[0]), encoding="utf-8")


def test_owner_confirmation_allows_exact_registered_read_scope_without_fabricating_evidence(registered):
    before = registered[1].read_bytes()
    for source, dataset, frequency in [("eastmoney", "quote", "realtime"), ("tencent", "quote", "realtime"),
                                       ("baostock", "ohlcv", "1d")]:
        result = decision(registered, source, dataset, frequency)
        assert result.allowed and result.reason_code == "SOURCE_ACCESS_OWNER_CONFIRMED"
        assert result.evidence_ref.startswith("owner-confirmation:")
    assert registered[1].read_bytes() == before
    assert registered[0]["project_context"]["licensee_subject"] is None


def test_owner_confirmation_can_explicitly_allow_only_local_historical_research(tmp_path):
    registry = json.loads(DEFAULT_REGISTRY_PATH.read_text(encoding="utf-8"))
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    config = tmp_path / "config"
    save_access_settings(config, {"mode": "owner_confirmed", "confirmed": True,
                                 "confirmed_sources": ["baostock"],
                                 "purposes": ["historical_research"]},
                         environment="isolated-lab")
    policy_path = settings_path(config)
    allowed = check_source_rights("baostock", "ohlcv", "historical_research", frequency="1d",
                                  registry_path=registry_path, access_policy_path=policy_path)
    assert allowed.allowed and allowed.reason_code == "SOURCE_ACCESS_OWNER_CONFIRMED"
    assert not check_source_rights("sina", "ohlcv", "historical_research", frequency="1d",
                                   registry_path=registry_path, access_policy_path=policy_path).allowed
    assert not check_source_rights("baostock", "ohlcv", "current_review", frequency="1d",
                                   registry_path=registry_path, access_policy_path=policy_path).allowed
    assert not check_source_rights("baostock", "ohlcv", "historical_research", frequency="1d",
                                   operations=["model_training"], registry_path=registry_path,
                                   access_policy_path=policy_path).allowed


def test_owner_confirmation_defaults_never_include_historical_research(tmp_path):
    config = tmp_path / "config"
    saved = save_access_settings(config, {"mode": "owner_confirmed", "confirmed": True,
                                         "confirmed_sources": ["eastmoney"]},
                                 environment="isolated-lab")
    assert saved["purposes"] == ["display_history", "current_review"]
    assert "historical_research" not in load_access_settings(config_dir=config)["purposes"]


@pytest.mark.parametrize("target", ["source", "scope", "operation"])
def test_explicit_denial_always_wins(registered, target):
    source = registered[0]["sources"]["eastmoney"]
    scope = source["datasets"]["quote"]["frequencies"]["realtime"]["purposes"]["current_review"]
    if target == "source":
        source["rights_status"] = "denied"
    elif target == "scope":
        scope["rights_status"] = "denied"
    else:
        scope["permissions"]["local_storage"] = "denied"
    rewrite(registered)
    assert not decision(registered).allowed


def test_invalid_nested_status_never_grants_access(registered):
    registered[0]["sources"]["eastmoney"]["rights_status"] = "anything"
    rewrite(registered)
    assert decision(registered).reason_code == "SOURCE_RIGHTS_REGISTRY_INVALID"


@pytest.mark.parametrize("kwargs", [
    {"source": "sina", "dataset": "ohlcv", "frequency": "1d"},
    {"source": "unknown"}, {"dataset": "unknown"}, {"frequency": "1ms"},
    {"purpose": "historical_research"}, {"purpose": "prospective_validation"},
    {"operations": ["model_training"]}, {"operations": ["raw_redistribution"]},
    {"operations": ["external_sharing"]},
])
def test_confirmation_never_expands_to_unknown_unselected_or_sensitive_scopes(registered, kwargs):
    assert not decision(registered, **kwargs).allowed


def test_documented_mode_and_explicit_registry_replays_preserve_existing_gate(registered, monkeypatch):
    monkeypatch.setenv("KRONOS_CONFIG_DIR", str(registered[2]))
    # Explicit registry replays do not inherit runtime owner confirmations.
    replay = check_source_rights("eastmoney", "quote", "current_review", frequency="realtime", registry_path=registered[1])
    assert replay.reason_code == "SOURCE_RIGHTS_LICENSEE_UNSET"
    save_access_settings(registered[2], {"mode": "documented"}, environment="isolated-lab")
    assert decision(registered).reason_code == "SOURCE_RIGHTS_LICENSEE_UNSET"


def test_environment_mismatch_known_contract_mismatch_and_future_confirmation_are_blocked(registered):
    registered[0]["project_context"]["environment"] = "production"
    rewrite(registered)
    assert decision(registered).reason_code == "SOURCE_ACCESS_ENVIRONMENT_MISMATCH"
    registered[0]["project_context"]["environment"] = "isolated-lab"
    registered[0]["sources"]["eastmoney"]["source_contract_version"] = "known-v1"
    rewrite(registered)
    assert decision(registered, requested_source_contract_version="wrong-v2").reason_code == "SOURCE_RIGHTS_CONTRACT_VERSION_MISMATCH"
    policy = settings_path(registered[2])
    raw = json.loads(policy.read_text())
    raw["confirmed_at"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    policy.write_text(json.dumps(raw))
    assert decision(registered).reason_code == "SOURCE_RIGHTS_NOT_YET_EFFECTIVE"


def test_documented_scope_is_not_replaced_by_owner_confirmation(registered):
    scope = registered[0]["sources"]["eastmoney"]["datasets"]["quote"]["frequencies"]["realtime"]["purposes"]["current_review"]
    scope["rights_status"] = "approved"
    rewrite(registered)
    result = decision(registered)
    assert not result.allowed and result.reason_code != "SOURCE_ACCESS_OWNER_CONFIRMED"


def test_invalid_or_unacknowledged_configuration_does_not_grant_access(registered):
    original = settings_path(registered[2]).read_bytes()
    for payload in ({"mode": "anything"}, {"mode": "owner_confirmed", "confirmed_sources": ["eastmoney"]},
                    {"mode": "owner_confirmed", "confirmed": True, "confirmed_sources": ["unknown"]}):
        with pytest.raises(ValueError):
            save_access_settings(registered[2], payload, environment="isolated-lab")
    assert settings_path(registered[2]).read_bytes() == original
    settings_path(registered[2]).write_text('{"broken":')
    assert decision(registered).reason_code == "SOURCE_ACCESS_CONFIG_INVALID"


def test_confirmation_path_is_account_scoped(tmp_path, monkeypatch):
    from webui.services.user_context import user_scope
    monkeypatch.setenv("KRONOS_CONFIG_DIR", str(tmp_path / "shared"))
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "users"))
    with user_scope("account-a"):
        assert settings_path() == tmp_path / "users" / "accounts" / "account-a" / "config" / "source_access_settings.json"
        assert load_access_settings()["mode"] == "documented"
    with user_scope("account-a", tmp_path / "explicit-base"):
        assert settings_path() == tmp_path / "explicit-base" / "accounts" / "account-a" / "config" / "source_access_settings.json"


@pytest.fixture
def app_module(tmp_path, monkeypatch):
    for name, suffix in {"USER_DIR": "user", "CONFIG_DIR": "config", "DATA_DIR": "data", "RESULTS_DIR": "results",
                         "LOGS_DIR": "logs", "MODELS_DIR": "models", "SQLITE_PATH": "local.sqlite"}.items():
        monkeypatch.setenv("KRONOS_" + name, str(tmp_path / suffix))
    monkeypatch.setenv("KRONOS_DISABLE_TORCH", "1")
    monkeypatch.setenv("KRONOS_DISABLE_BACKGROUND_SERVICES", "1")
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    for name in ("webui.robyn_app", "webui.core"):
        sys.modules.pop(name, None)
    module = importlib.import_module("webui.robyn_app")
    yield module
    for name in ("webui.robyn_app", "webui.core"):
        sys.modules.pop(name, None)


def test_settings_api_persists_and_revokes_confirmation_and_renders_entry(app_module):
    from robyn.testing import TestClient
    with TestClient(app_module.app) as client:
        invalid = client.post("/api/settings/source-access", json_data={"mode": "owner_confirmed", "confirmed_sources": ["eastmoney"]})
        assert invalid.status_code == 400
        saved = client.post("/api/settings/source-access", json_data={"mode": "owner_confirmed", "confirmed": True,
                                                                      "confirmed_sources": ["eastmoney", "tencent"]})
        assert saved.status_code == 200
        state = saved.json()["source_access"]
        assert state["mode"] == "owner_confirmed" and state["licensee_subject"] == ""
        assert state["confirmed_by"] == "project_owner"
        assert client.get("/api/settings/source-access").json()["confirmation_id"] == state["confirmation_id"]
        package = next(item for item in client.get("/api/implementation-status").json()["work_packages"] if item["id"] == "W0")
        assert package["state"] == "owner_confirmed_read_access"
        assert package["operational"] == "configured_provider_unverified"
        assert b'sourceAccessForm' in client.get("/desktop/settings").content
        assert b'sourceAccessPurposes' in client.get("/desktop/settings").content
        research = client.post("/api/settings/source-access", json_data={"mode": "owner_confirmed", "confirmed": True,
                                                                  "confirmed_sources": ["baostock"],
                                                                  "purposes": ["historical_research"]})
        assert research.status_code == 200
        assert research.json()["source_access"]["purposes"] == ["historical_research"]
        assert client.post("/api/settings/source-access", json_data={"mode": "documented"}).json()["success"]
        assert client.get("/api/settings/source-access").json()["mode"] == "documented"


def test_local_gate_api_retains_reason_and_never_calls_quote_provider(app_module, monkeypatch):
    from robyn.testing import TestClient
    service = app_module.webui_core.WATCHLIST_SERVICE
    def forbidden(*_args, **_kwargs):
        raise AssertionError("provider must not be invoked when local access is blocked")
    monkeypatch.setattr(service, "quotes", forbidden)
    with TestClient(app_module.app) as client:
        body = client.get("/api/stock-analysis-suite/600000").json()
    assert body["state"] == "source_access_blocked"
    assert body["error_code"] == "SOURCE_ACCESS_BLOCKED" and body["analysis"] is None
    assert {row["reason_code"] for row in body["source_access"]} == {"SOURCE_RIGHTS_LICENSEE_UNSET"}


def test_owner_confirmation_advances_to_latest_online_observation_without_calendar(app_module, monkeypatch):
    from data_store import calendar_repo
    from robyn.testing import TestClient
    from types import SimpleNamespace
    monkeypatch.setattr(calendar_repo, "get_conn", lambda: pytest.fail("ordinary review must not require market calendar"))
    monkeypatch.setattr(app_module.webui_core.WATCHLIST_SERVICE, "quotes", lambda *_a, **_k: {
        "600000": {"price": 10, "quote_date": "2026-10-23", "source": "tencent"}})
    monkeypatch.setattr(app_module.webui_core, "STOCK_SUITE_SERVICE", SimpleNamespace(
        get_suite=lambda *_a, **_k: {"success": True, "stock": {"code": "600000"}}))
    with TestClient(app_module.app) as client:
        assert client.post("/api/settings/source-access", json_data={"mode": "owner_confirmed", "confirmed": True,
                                                                   "confirmed_sources": ["eastmoney", "tencent"]}).status_code == 200
        body = client.get("/api/stock-analysis-suite/600000").json()
    assert body["success"] is True
    assert body["market_data"]["quote_as_of"] == "2026-10-23"
    assert body["market_data"]["market_session_required"] is False
