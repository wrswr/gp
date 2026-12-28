import importlib
import sys
import datetime as dt
from zoneinfo import ZoneInfo

import pytest


@pytest.mark.parametrize("endpoint", [
    "/api/opportunity-discovery/start", "/api/command-center/recompute",
])
def test_retired_discovery_routes_fail_closed(robyn_module, monkeypatch, endpoint):
    from robyn.testing import TestClient
    import webui.core as core

    calls = []
    monkeypatch.setattr(core.JOB_SERVICE, "start", lambda *a, **kw: calls.append(a))
    with TestClient(robyn_module.app) as client:
        response = client.post(endpoint, json_data={})
    assert response.status_code == 410
    body = response.json()
    assert body["success"] is False and body["status"] == "unavailable"
    assert body["reason"] == "local_post_close_discovery_executor_unavailable"
    assert body["error"] and not calls


def test_data_integrity_repair_refresh_flags_bypass_market_caches(robyn_module, monkeypatch):
    from robyn.testing import TestClient
    import time

    intelligence_calls = []
    pulse_calls = []
    monkeypatch.setattr(
        robyn_module.webui_core.MARKET_INTELLIGENCE_SERVICE,
        "load",
        lambda force_refresh=False: intelligence_calls.append(force_refresh) or {"refreshed": force_refresh},
    )
    monkeypatch.setattr(
        robyn_module.webui_core.MARKET_INTELLIGENCE_SERVICE,
        "cached_snapshot",
        lambda: {"payload": {"refreshed": False}, "age_seconds": 0, "ttl_seconds": 180},
    )
    monkeypatch.setattr(
        robyn_module.webui_core.MARKET_PULSE_SERVICE,
        "payload",
        lambda as_of=None, force=False: pulse_calls.append((as_of, force)) or {"refreshed": force},
    )

    with TestClient(robyn_module.app) as client:
        assert client.get("/api/market/hotspots").json() == {"refreshed": False}
        refresh = client.get("/api/market/hotspots", query_params={"refresh": "1"})
        assert refresh.status_code == 202
        refresh_job = refresh.json()
        assert refresh_job["state"] in {"running", "completed"}
        assert refresh_job["job_id"]
        final_status = refresh_job
        for _ in range(100):
            status_response = client.get(
                "/api/market/hotspots/refresh-status",
                query_params={"job_id": refresh_job["job_id"]},
            )
            assert status_response.status_code == 200
            final_status = status_response.json()
            if final_status["state"] != "running":
                break
            time.sleep(0.01)
        assert final_status["state"] == "completed"
        assert client.get("/api/market-pulse", query_params={"refresh": "1"}).json() == {"refreshed": True}

    assert intelligence_calls == [True]
    assert pulse_calls == [(None, True)]


def test_daily_forecast_archive_evaluation_returns_one_active_read_only_job(robyn_module, monkeypatch):
    from robyn.testing import TestClient
    import webui.core as core

    calls = []

    def start(job_type, params, worker):
        calls.append((job_type, params, worker.__name__))
        return ({
            "id": "archive-review-job", "status": "running",
            "progress": {"phase": "validating_archive", "completed": 25, "total": 2160},
            "result": None, "error": None,
        }, len(calls) == 1)

    monkeypatch.setattr(core.JOB_SERVICE, "start_active_idempotent", start)
    with TestClient(robyn_module.app) as client:
        first = client.get("/api/daily-forecast/evaluation")
        second = client.get("/api/daily-forecast/evaluation")

    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"] == "archive-review-job"
    assert first.json()["progress"]["total"] == 2160
    assert second.json()["already_running"] is True
    assert all(item[0] == "daily_forecast_archive_evaluation" for item in calls)
    assert len(calls) == 2


def test_daily_forecast_archive_evaluation_worker_uses_finished_terminal_and_reports_failure(robyn_module, monkeypatch, tmp_path):
    import data_store.daily_forecast_repo as repo_module
    core = robyn_module.webui_core
    import webui.services.daily_forecast_evaluation_service as evaluation
    import webui.services.paths as paths
    app_module = robyn_module

    updates = []
    monkeypatch.setattr(core.JOB_SERVICE, "update", lambda job_id, **kwargs: updates.append((job_id, kwargs)))
    monkeypatch.setattr(paths, "results_dir", lambda: tmp_path)
    monkeypatch.setattr(repo_module, "DailyForecastRepository", lambda root: ("repo", root))
    monkeypatch.setattr(evaluation, "evaluate_account_archive", lambda _repo, **kwargs: {
        "archive_scope": {"total_validated_forecasts": 3, "evaluated_forecasts": 3},
        "models": [],
    })

    app_module._run_daily_forecast_archive_evaluation("evaluation-ok", {"limit": 1000})

    assert updates[-1][0] == "evaluation-ok"
    assert updates[-1][1]["status"] == "finished"
    assert updates[-1][1]["result"]["archive_scope"]["total_validated_forecasts"] == 3
    assert updates[-1][1]["progress"]["phase"] == "completed"


def test_eod_manual_run_reaps_child_and_returns_previous_status(robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    from threading import Event
    import subprocess
    import data_store.eod_control_state as control_state
    import data_store.official_calendar as calendar

    reaped = Event()
    class SlowChild:
        pid = 74123

        def wait(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("eod test child", timeout)
            reaped.set()
            return 0

    monkeypatch.setattr(robyn_module.eod_collection_control, "get_settings", lambda: {
        "enabled": True, "last_run_at": "2026-12-23T16:00:00+00:00",
    })
    monkeypatch.setattr(calendar, "latest_completed_session", lambda: "2026-12-23")
    monkeypatch.setattr(control_state, "status_path", lambda: tmp_path / "eod_status.json")
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: SlowChild())

    with TestClient(robyn_module.app) as client:
        response = client.post("/api/settings/eod-collector/run-now", json_data={})

    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "running"
    assert body["previous_last_run_at"] == "2026-12-23T16:00:00+00:00"
    assert reaped.wait(timeout=1)


def test_eod_run_status_endpoint_returns_compact_receipt(robyn_module, monkeypatch):
    from robyn.testing import TestClient
    monkeypatch.setattr(robyn_module.eod_collection_control, "get_settings", lambda: {
        "worker_state": "blocked_data", "last_attempt_trade_date": "20261223",
        "last_run_at": "2026-12-23T17:04:59+00:00", "last_result": "blocked_data",
        "last_error": None, "last_result_detail": {"large": "omitted"}, "stock_codes": ["000001"],
    })

    with TestClient(robyn_module.app) as client:
        response = client.get("/api/settings/eod-collector/run-status")

    assert response.status_code == 200
    assert response.json() == {
        "worker_state": "blocked_data", "last_attempt_trade_date": "20261223",
        "last_run_at": "2026-12-23T17:04:59+00:00", "last_result": "blocked_data",
        "last_error": None,
    }


def test_eod_run_status_reports_live_worker_lock(robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    from data_store.eod_run_lock import eod_run_lock
    import data_store.eod_control_state as control_state

    monkeypatch.setattr(robyn_module.eod_collection_control, "get_settings", lambda: {
        "worker_state": "blocked_data", "last_attempt_trade_date": "20261223",
        "last_run_at": "2026-12-23T17:04:59+00:00", "last_result": "blocked_data",
        "last_error": None,
    })
    monkeypatch.setattr(control_state, "status_path", lambda: tmp_path / "eod_status.json")

    with eod_run_lock(tmp_path / "eod_status.run.lock") as acquired:
        assert acquired
        with TestClient(robyn_module.app) as client:
            response = client.get("/api/settings/eod-collector/run-status")

    assert response.status_code == 200
    assert response.json()["worker_state"] == "running"
    assert response.json()["last_result"] == "blocked_data"


def test_eod_manual_run_does_not_spawn_when_worker_lock_is_busy(robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    from data_store.eod_run_lock import eod_run_lock
    import data_store.eod_control_state as control_state
    import data_store.official_calendar as calendar
    import subprocess

    monkeypatch.setattr(robyn_module.eod_collection_control, "get_settings", lambda: {"enabled": True})
    monkeypatch.setattr(calendar, "latest_completed_session", lambda: "2026-12-23")
    monkeypatch.setattr(control_state, "status_path", lambda: tmp_path / "eod_status.json")
    monkeypatch.setattr(
        subprocess, "Popen",
        lambda *args, **kwargs: pytest.fail("duplicate EOD child must not be spawned while the worker lock is held"),
    )

    with eod_run_lock(tmp_path / "eod_status.run.lock") as acquired:
        assert acquired
        with TestClient(robyn_module.app) as client:
            response = client.post("/api/settings/eod-collector/run-now", json_data={})

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["state"] == "running"
    assert "没有重复启动" in response.json()["message"]


def test_ui_action_trigger_api_persists_only_allowed_actions(robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    from webui.services.job_store import JobStore

    store = JobStore(tmp_path / "trigger-events.sqlite")
    monkeypatch.setattr(robyn_module.webui_core, "JOB_STORE", store)
    monkeypatch.setattr(robyn_module.webui_core.JOB_SERVICE, "_scope_id", lambda: "account-a")

    with TestClient(robyn_module.app) as client:
        recorded = client.post(
            "/api/ui-action-triggers/trigger",
            json_data={"action_key": "data_integrity", "target": "audit"},
        )
        listing = client.get("/api/ui-action-triggers")
        rejected = client.post(
            "/api/ui-action-triggers/trigger",
            json_data={"action_key": "unknown_script"},
        )

    assert recorded.status_code == 200
    event = recorded.json()["event"]
    assert event["action_key"] == "data_integrity"
    assert event["trigger_source"] == "button"
    assert listing.status_code == 200
    assert listing.json()["today"] == event["trigger_day"]
    assert any(row["id"] == event["id"] for row in listing.json()["events"])
    assert rejected.status_code == 400


def test_market_hotspots_cold_cache_returns_before_remote_refresh_finishes(robyn_module, monkeypatch):
    from robyn.testing import TestClient
    from threading import Event
    import time

    started = Event()
    release = Event()
    service = robyn_module.webui_core.MARKET_INTELLIGENCE_SERVICE
    monkeypatch.setattr(service, "cached_snapshot", lambda: {
        "payload": None, "age_seconds": None, "ttl_seconds": 180,
    })

    def slow_refresh(force_refresh=False):
        started.set()
        release.wait(timeout=3)
        return {"updated_at": "2026-12-23 22:00:00", "jinshi": ["ready"], "errors": {}}

    monkeypatch.setattr(service, "load", slow_refresh)
    with TestClient(robyn_module.app) as client:
        before = time.monotonic()
        response = client.get("/api/market/hotspots")
        elapsed = time.monotonic() - before
        body = response.json()
        assert response.status_code == 200
        assert elapsed < 1.0
        assert body["refresh_state"]["state"] == "running"
        assert body["jinshi"] == []
        assert started.wait(timeout=1)
        release.set()
        job_id = body["refresh_state"]["job_id"]
        for _ in range(100):
            result = client.get(
                "/api/market/hotspots/refresh-status", query_params={"job_id": job_id}
            ).json()
            if result["state"] != "running":
                break
            time.sleep(0.01)
        assert result["state"] == "completed"
        assert result["row_counts"]["jinshi"] == 1


@pytest.fixture()
def robyn_module(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)
    module = importlib.import_module("webui.robyn_app")
    yield module
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)


def test_customer_review_routes_use_local_scope_without_login(robyn_module, monkeypatch):
    from robyn.testing import TestClient
    from webui.services.user_context import current_user_id

    monkeypatch.setenv("KRONOS_OFFLINE_TEST_MODE", "1")
    started = []

    def start_active(job_type, params, runner):
        started.append((current_user_id(), job_type, params.get("stock_codes")))
        job = {"id": f"local-job-{len(started)}", "status": "queued", "type": job_type}
        return job, True

    monkeypatch.setattr(robyn_module.webui_core.JOB_SERVICE, "start_active_idempotent", start_active)
    monkeypatch.setattr(robyn_module.webui_core, "_get_job_snapshot",
                        lambda job_id: {"id": job_id, "status": "queued"})
    with TestClient(robyn_module.app) as client:
        one = client.post("/api/quick-review/start", json_data={
            "stock_codes": ["600460"], "data_types": ["comprehensive"],
            "max_concurrent": 1, "filter_strategy": "balanced", "skip_scoring": False,
            "user_id": "old-tenant-must-be-ignored",
        })
        batch = client.post("/api/batch-analysis/start", json_data={
            "stock_codes": ["600460", "600576"], "data_types": ["comprehensive"],
            "max_concurrent": 2, "filter_strategy": "balanced", "skip_scoring": False,
            "user_id": "old-tenant-must-be-ignored",
        })
        jobs = client.get("/api/jobs")
        removed_login = client.post("/api/c6/auth/login", json_data={
            "username": "old-user", "password": "old-password",
        })

    assert one.status_code == batch.status_code == 200
    assert jobs.status_code == 200
    assert removed_login.status_code == 404
    assert started == [
        ("legacy", "batch_analysis", ["600460"]),
        ("legacy", "batch_analysis", ["600460", "600576"]),
    ]

def test_eod_job_preflights_once(robyn_module, monkeypatch):
    core = robyn_module.webui_core
    cutoff = '2026-12-16T17:00:00+08:00'
    snapshot = 'a' * 64
    monkeypatch.setattr('data_store.official_calendar.latest_completed_session', lambda *a: '2026-12-16')
    monkeypatch.setattr('data_store.frozen_review_identity.read_frozen_review_identity',
                        lambda *a: dict(status='ready', snapshot_status='ready', snapshot_id=snapshot,
                                        cutoff_at=cutoff, rows=[]))
    calls = []
    def preflight(codes, day, **kwargs):
        calls.append((codes, day, kwargs['observation_cutoff_at']))
        return dict(status='unavailable', ready_count=0, blocked_count=len(codes),
                    stocks={c: dict(status='blocked', reason='missing') for c in codes})
    monkeypatch.setattr('data_store.review_qfq_fallback.preflight_verified_qfq_for_review', preflight)
    params = dict(stock_codes=['600460', '600576'], data_types=['comprehensive'],
                  filter_strategy='balanced', skip_scoring=False,
                  _eod_review=dict(codes=['600460', '600576'], day='20261216', snapshot=snapshot,
                                   cutoff=cutoff, scope_id='anonymous'))
    job = core.JOB_SERVICE.create('batch_analysis', params)
    core._run_batch_analysis_job(job['id'], params)
    assert len(calls) == 1 and calls[0][1:] == ('2026-12-16', cutoff)
    saved_job = core.JOB_SERVICE.get(job['id'])
    assert saved_job['status'] == 'finished', saved_job.get('error')
    result = saved_job['result']['sample_receipts']
    assert result == {'600460': {'reason': 'missing'}, '600576': {'reason': 'missing'}}


def test_watchlist_auto_archive_uses_local_default_without_login(robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    from webui.services.eod_portfolio_review import account_preference

    monkeypatch.setenv("KRONOS_OFFLINE_TEST_MODE", "1")
    monkeypatch.setenv("LUMO_EOD_PORTFOLIO_REVIEW", "1")
    monkeypatch.setenv("EOD_CONTROL_STATE_PATH", str(tmp_path / "control.json"))
    with TestClient(robyn_module.app) as client:
        initial = client.get("/api/watchlist/auto-archive")
        invalid = client.post("/api/watchlist/auto-archive", json_data={"enabled": "true"})
        saved = client.post("/api/watchlist/auto-archive", json_data={
            "enabled": True, "user_id": "old-account-must-be-ignored",
        })
        restored = client.get("/api/watchlist/auto-archive")

    assert initial.status_code == 200 and initial.json()["enabled"] is False
    assert invalid.status_code == 400
    assert saved.status_code == 200 and saved.json()["enabled"] is True
    assert restored.status_code == 200 and restored.json()["enabled"] is True
    assert account_preference(robyn_module.webui_core.USER_ROOT, "a" * 32)["enabled"] is False

def test_retired_manual_stock_push_scan_stays_disabled_without_login(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    calls = []
    monkeypatch.setattr(robyn_module.webui_core, "start_stock_push_scan",
                        lambda **kwargs: calls.append(kwargs) or {"success": True})
    with TestClient(robyn_module.app) as client:
        response = client.post("/api/push/scan-now", json_data={})

    assert response.status_code == 410
    assert response.json()["status"] == "disabled"
    assert response.json()["error"] == "全市场筛股功能已下线。"
    assert calls == []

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
        ("POST", "/api/push/scan-now"),
        ("POST", "/api/quick-review/start"),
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


def test_forward_ledger_manual_endpoint_uses_shared_frozen_writer_and_maturity_gate(robyn_module, monkeypatch, tmp_path):
    from data_store import eod_control_state
    from scripts import eod_collector_scheduler
    from analysis import forward_ledger
    from robyn.testing import TestClient

    calls = []
    frozen_detail = {
        "eod_status": "ready", "trade_date": "2026-12-14",
        "manifest": {"anchor_date": "20261214", "batch_cutoff_at": "2026-12-14T16:40:00+08:00"},
        "request_record": {"params": {"trade_date": "20261214", "st_checks": []}},
        "target_roster": [{"ts_code": "600460"}],
        "qfq_coverage": {"status": "complete", "frozen_cutoff_at": "2026-12-14T16:40:00+08:00"},
    }
    monkeypatch.setattr(eod_control_state, "read_worker_status", lambda: {
        "last_result": "ready", "last_attempt_trade_date": "20261214",
        "last_result_detail": frozen_detail,
    })
    monkeypatch.setattr(eod_collector_scheduler, "record_forward_ledger_from_eod_result",
                        lambda result, db_path=None: calls.append(("cohort", result, db_path)) or {"ok": False, "reason": "blocked_intraday"})
    monkeypatch.setattr(eod_collector_scheduler, "run_forward_ledger_maturity",
                        lambda db_path=None: calls.append(("maturity", db_path)) or {
                            "ok": False, "reason": "after_close_cutoff_not_reached",
                        })
    monkeypatch.setattr(forward_ledger, "get_ledger_summary", lambda _db: {"status": "read_only"})
    isolated_db = str(tmp_path / "isolated.sqlite")
    monkeypatch.setenv("KRONOS_SQLITE_PATH", isolated_db)
    monkeypatch.delenv("KRONOS_DATA_DIR", raising=False)
    monkeypatch.delenv("LUMO_DB_PATH", raising=False)

    with TestClient(robyn_module.app) as client:
        response = client.post("/api/forward-ledger/run")
    assert response.status_code == 200
    assert [call[0] for call in calls] == ["cohort", "maturity"]
    assert calls[0][1]["manifest"] is frozen_detail["manifest"]
    assert calls[0][1]["qfq_coverage"] is frozen_detail["qfq_coverage"]
    assert str(calls[0][2]) == isolated_db
    assert str(calls[1][1]) == isolated_db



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
    assert settings.json()["data_sources"]["daily_ohlcv_priority"] == ["tencent", "eastmoney", "sina", "baostock", "tushare"]
    assert invalid.status_code == 400
    assert saved.status_code == 200
    assert saved.json()["source_access"]["purposes"] == ["historical_research"]
    assert saved.json()["source_access"]["provider_credentials_verified"] is False
    assert priority.status_code == 200
    assert priority.json()["settings"]["data_sources"]["daily_ohlcv_priority"] == ["baostock", "sina", "eastmoney", "tushare", "tencent"]
    assert status.status_code == 200
    assert b"sourceAccessForm" in page.content
    assert b"dataSourcePriorityForm" in page.content
    assert b"lumo_source_access_settings.js" in page.content
    assert report_page.status_code == 200
    assert "\u5386\u53f2\u62a5\u544a".encode("utf-8") in report_page.content
    assert b'W0' not in report_page.content
    assert status_asset.status_code == 200
    assert b'implementationStatusBody' in status_asset.content


def test_data_ensure_route_rejects_invalid_request_without_network_work(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        invalid = client.post("/api/data/ensure", json_data={"dataset": "ohlcv", "frequency": "5m"})
        missing = client.get("/api/data/jobs/not-a-job")

    assert invalid.status_code == 422
    assert invalid.json()["reason_code"] == "provider_capability_unavailable"
    assert missing.status_code == 404
    assert missing.json()["reason_code"] == "job_not_found"

def test_portfolio_routes_use_local_legacy_scope_without_c5_login_or_old_tenant_reads(
        robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient

    auth_root = tmp_path / "missing-c5-auth-root"
    legacy_root = tmp_path / "legacy-data"
    history_dir = legacy_root / "data"
    history_dir.mkdir(parents=True)
    legacy_history_id = "a" * 32
    (history_dir / "prediction_history.json").write_text(
        '[{"id":"' + legacy_history_id + '","job_id":"local-job","created_at":"2026-12-24T15:00:00+08:00"}]',
        encoding="utf-8",
    )
    old_tenant = legacy_root / "accounts" / "alice" / "data"
    old_tenant.mkdir(parents=True)
    (old_tenant / "prediction_history.json").write_text(
        '[{"id":"' + "b" * 32 + '","job_id":"alice-private-job"}]', encoding="utf-8",
    )
    seen_scopes = []
    monkeypatch.setenv("C5_AUTH_ROOT", str(auth_root))
    monkeypatch.setenv("KRONOS_USER_DIR", str(legacy_root))
    original_root_ref = robyn_module._portfolio_readonly_tenant_root_ref

    def observed_root_ref(user_id, expected_identity=None):
        seen_scopes.append(user_id)
        return original_root_ref(user_id, expected_identity)

    monkeypatch.setattr(robyn_module, "_portfolio_readonly_tenant_root_ref", observed_root_ref)
    with TestClient(robyn_module.app) as client:
        response = client.get("/api/portfolio/query-save-history",
                              headers={"Authorization": "Bearer " + "A" * 54})
        selected_other_user = client.get(
            "/api/portfolio/query-save-history", query_params={"user_id": "alice"},
        )
        preview = client.get(
            "/api/portfolio/query-save-history/" + legacy_history_id + "/preview",
            query_params={"as_of": "2026-12-24T15:00:00.000000Z"},
        )
        build_override = client.post("/api/portfolio/build", json_data={"user_id": "alice"})
        missing_job = client.get("/api/portfolio/jobs/missing-local-job")
        missing_portfolio = client.get("/api/portfolio/missing-local-portfolio")
        review_override = client.post(
            "/api/portfolio/test-portfolio/review", json_data={"user_id": "alice"},
        )
        page = client.get("/desktop/screener")
        static_asset = client.get("/static/lumo_portfolio.js")

    assert response.status_code == 200
    assert [item["history_id"] for item in response.json()["items"]] == [legacy_history_id]
    assert selected_other_user.status_code == 400
    assert preview.status_code == 200 and preview.json()["history_id"] == legacy_history_id
    assert build_override.status_code == 400
    assert build_override.json()["reason_codes"] == ["request_identity_override_forbidden"]
    assert missing_job.status_code == 404
    assert missing_portfolio.status_code == 404
    assert review_override.status_code == 400
    assert review_override.json()["reason_codes"] == ["request_identity_override_forbidden"]
    assert not auth_root.exists()
    assert seen_scopes and set(seen_scopes) == {"legacy"}
    assert page.status_code == 200
    assert b"portfolioWorkbench" in page.content
    assert b"/static/lumo_portfolio.js" in page.content
    assert static_asset.status_code == 200
    assert b"portfolio-candidate-snapshot-v1" in static_asset.content
    assert b"getAccessToken" not in static_asset.content
    assert b"\xe7\x99\xbb\xe5\xbd\x95/\xe8\xae\xa4\xe8\xaf\x81\xe6\x9c\xaa\xe6\x8e\xa5\xe9\x80\x9a" not in static_asset.content


def test_portfolio_history_rejects_windows_junction_reparse_points(tmp_path):
    import os
    import subprocess
    import pytest

    from webui.services.portfolio_local_readers import (
        _SecureHistoryOpenError,
        _read_history_windows,
    )

    if os.name != "nt":
        pytest.skip("Windows reparse-point behavior")

    root = tmp_path / "legacy-root"
    outside = tmp_path / "outside-data"
    root.mkdir()
    outside.mkdir()
    (outside / "prediction_history.json").write_text("[]", encoding="utf-8")
    junction = root / "data"
    completed = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
        capture_output=True, text=True, check=False,
    )
    if completed.returncode != 0:
        pytest.skip("Windows junction creation unavailable")

    root_info = root.lstat()
    with pytest.raises(_SecureHistoryOpenError) as exc_info:
        _read_history_windows(root, (int(root_info.st_dev), int(root_info.st_ino)))

    assert exc_info.value.reason == "tenant_path_contains_symlink_or_reparse_point"


def test_portfolio_proxy_mode_requires_api_token_and_rejects_cross_origin(
        robyn_module, monkeypatch):
    from robyn.testing import TestClient

    monkeypatch.setenv("LUMO_TRUST_PROXY_MODE", "1")
    monkeypatch.setenv("LUMO_REMOTE_WRITE_TOKEN", "portfolio-remote-test-token")
    monkeypatch.delenv("LUMO_AUTH_REQUIRED", raising=False)
    with TestClient(robyn_module.app) as client:
        missing_token = client.post("/api/portfolio/build", json_data={})
        cross_origin = client.post(
            "/api/portfolio/build", json_data={},
            headers={
                "Authorization": "Bearer portfolio-remote-test-token",
                "Origin": "https://evil.example",
                "Host": "localhost",
            },
        )

    assert missing_token.status_code == 401
    assert missing_token.json()["error"] == "remote_write_auth_required"
    assert cross_origin.status_code == 403
    assert cross_origin.json()["error"] == "csrf_origin_rejected"


def test_auth_required_mode_protects_local_get_route_and_accepts_legacy_api_token(
        robyn_module, monkeypatch):
    from robyn.testing import TestClient

    monkeypatch.setenv("LUMO_AUTH_REQUIRED", "1")
    monkeypatch.delenv("LUMO_TRUST_PROXY_MODE", raising=False)
    monkeypatch.delenv("LUMO_REMOTE_WRITE_TOKEN", raising=False)
    monkeypatch.setenv("LUMO_API_TOKEN", "legacy-api-token")
    with TestClient(robyn_module.app) as client:
        denied = client.get("/api/jobs")
        allowed = client.get("/api/jobs", headers={"Authorization": "Bearer legacy-api-token"})

    assert denied.status_code == 401
    assert denied.json()["error"] == "remote_read_auth_required"
    assert allowed.status_code == 200
    assert "jobs" in allowed.json()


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
        "_online_quote_for_analysis",
        lambda code: ({
            "code": code, "name": "贵州茅台", "price": 1200.0,
            "change_pct": 0.5, "source": "eastmoney",
            "data_as_of": "2026-12-08T15:00:00+08:00",
            "received_at": "2026-12-08T07:00:01+00:00",
        }, None),
    )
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
    assert context_response.json()["quote"]["price"] == 1200.0
    assert context_response.json()["quote"]["source"] == "eastmoney"
    assert match_response.status_code == 400
    assert "curve 必须" in match_response.json()["error"]


def test_stock_context_keeps_missing_sources_explicit(robyn_module, monkeypatch):
    from robyn.testing import TestClient
    from data_store import sector_map_repo, stock_related_news_repo

    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda code: (None, "行情适配器没有返回可核验报价"),
    )
    monkeypatch.setattr(sector_map_repo, "build_map", lambda **kwargs: {})
    monkeypatch.setattr(
        stock_related_news_repo,
        "latest_for_code",
        lambda code: {"items": [], "fetched_at": None},
    )
    with TestClient(robyn_module.app) as client:
        response = client.get("/api/stock-context/600460")

    assert response.status_code == 200
    payload = response.json()
    assert payload["stock"]["code"] == "600460"
    assert payload["quote"]["available"] is False
    assert payload["quote"]["price"] is None
    assert payload["availability"]["quote"]["reason"] == "行情适配器没有返回可核验报价"
    assert payload["availability"]["sector"]["status"] == "no_local_mapping"
    assert payload["availability"]["news"]["status"] == "no_local_records"


def test_screener_query_persists_complete_matches_before_display_limit(
        robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    import webui.core as webui_core
    import data_store.official_calendar as official_calendar

    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "user-data"))
    monkeypatch.setattr(official_calendar, "latest_completed_session", lambda _now=None: "2026-11-03")
    market_rows = [
        {"code": f"{index:06d}", "name": f"Stock {index}", "trade_date": "20261103"}
        for index in range(3000)
    ]
    universe_coverage = {
        "complete": True,
        "target_universe": "shenzhen_shanghai_mainboard_non_st",
        "trade_date": "20261103",
        "source": "verified-test-roster",
        "source_version": "fixture-v1",
        "evidence_id": "fixture-eod-roster-20261103",
        "expected_roster": [
            {"code": f"{index:06d}", "status": "verified_non_st", "identity_as_of": "20261103"}
            for index in range(3000)
        ],
    }
    import data_store.local_market_scan as local_scan
    monkeypatch.setattr(local_scan, "read_local_market_scan_snapshot", lambda *_args, **_kwargs: {
        "stocks": market_rows, "trade_date": "20261103", "source": "fixture-eod",
        "error": None, "row_validation": {"unique_rows": 3000},
        "universe_coverage": universe_coverage,
    })

    def fake_screen(conditions, **kwargs):
        assert conditions == {"market": {"exclude_st": True}, "limit": 10, "sort": "change_pct"}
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
    with TestClient(robyn_module.app) as client:
        response = client.post(
            "/api/screener/run",
            json_data={"market": {"exclude_st": True}, "limit": 10,
                       "persist_candidate_query": True},
        )
        assert response.status_code == 200, response.text
        query_id = response.json()["candidate_snapshot"]["query_id"]
        listed = client.get("/api/c6/candidate-snapshots")
        restored = client.get(f"/api/c6/candidate-snapshots/{query_id}")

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
    assert saved["query"]["result_scope"] == "complete_point_in_time_target_universe_decisions"
    assert saved["query"]["result_metadata"]["returned_for_display"] == 10
    assert len(saved["members"]) == saved["denominator"]["requested"] == 120
    assert saved["query"]["result_metadata"]["decision_denominator_complete"] is True
    assert saved["query"]["result_metadata"]["point_in_time_status"] == "verified_target_universe_for_trade_date"
    assert sum(member["disposition"] == "included" for member in saved["members"]) == 42


def test_screener_does_not_persist_candidates_without_dated_target_roster(
        robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    import webui.core as webui_core
    import data_store.official_calendar as official_calendar

    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "user-data"))
    monkeypatch.setattr(official_calendar, "latest_completed_session", lambda _now=None: "2026-11-03")
    market_rows = [
        {"code": f"{index:06d}", "name": f"Stock {index}", "trade_date": "20261103"}
        for index in range(3000)
    ]
    import data_store.local_market_scan as local_scan
    monkeypatch.setattr(local_scan, "read_local_market_scan_snapshot", lambda *_args, **_kwargs: {
        "stocks": market_rows, "trade_date": "20261103", "source": "fixture-eod",
        "error": None, "row_validation": {"unique_rows": 3000},
    })
    screen_calls = []
    monkeypatch.setattr(
        robyn_module.stock_screener_service, "screen",
        lambda *args, **kwargs: screen_calls.append((args, kwargs)) or pytest.fail("incomplete target roster must stop persisted screening"),
    )

    with TestClient(robyn_module.app) as client:
        response = client.post(
            "/api/screener/run",
            json_data={"market": {"exclude_st": True}, "persist_candidate_query": True},
        )

    assert response.status_code == 409
    assert response.json()["error"] == "target_universe_coverage_unverified"
    assert response.json()["candidate_snapshot"]["status"] == "not_saved"
    assert screen_calls == []


def test_c6_candidate_snapshot_api_is_local_and_login_routes_are_removed(robyn_module):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        listed = client.get("/api/c6/candidate-snapshots")
        login = client.post("/api/c6/auth/login", json_data={"username": "x", "password": "y"})
        me = client.get("/api/c6/auth/me")
        logout = client.post("/api/c6/auth/logout")

    assert listed.status_code == 200
    assert login.status_code == me.status_code == logout.status_code == 404

def test_c6_candidate_snapshot_routes_use_only_local_scope(robyn_module):
    from robyn.testing import TestClient

    payload = {
        "query": {"source": "test-fixture", "filters": {}},
        "members": [{"symbol": "600000.SH", "disposition": "included"}],
        "user_id": "old-tenant-must-be-ignored",
    }
    with TestClient(robyn_module.app) as client:
        saved = client.post("/api/c6/candidate-snapshots", json_data=payload)
        assert saved.status_code == 201, saved.text
        query_id = saved.json()["snapshot"]["query_id"]
        local_list = client.get("/api/c6/candidate-snapshots")
        restored = client.get(f"/api/c6/candidate-snapshots/{query_id}")

    assert local_list.status_code == restored.status_code == 200
    assert [item["query_id"] for item in local_list.json()["items"]] == [query_id]
    assert restored.json()["snapshot"]["query_id"] == query_id

def test_c6_daily_forecast_evaluation_is_local_and_deduplicated(robyn_module, monkeypatch):
    from robyn.testing import TestClient
    from webui.services.user_context import current_user_id

    calls = []
    def start_active(job_type, params, runner):
        calls.append((current_user_id(), job_type, params))
        return ({"id": "evaluation-local-1", "status": "queued", "progress": {"phase": "queued"}},
                len(calls) == 1)

    monkeypatch.setattr(robyn_module.webui_core.JOB_SERVICE, "start_active_idempotent", start_active)
    with TestClient(robyn_module.app) as client:
        first = client.get("/api/daily-forecast/evaluation")
        repeated = client.get("/api/daily-forecast/evaluation")

    assert first.status_code == repeated.status_code == 202
    assert first.json()["job_id"] == repeated.json()["job_id"] == "evaluation-local-1"
    assert repeated.json()["already_running"] is True
    assert calls == [("legacy", "daily_forecast_archive_evaluation", {"limit": 1000}),
                     ("legacy", "daily_forecast_archive_evaluation", {"limit": 1000})]

def test_removed_c6_login_endpoints_are_not_registered(robyn_module):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        login = client.post("/api/c6/auth/login", json_data={"username": "alice", "password": "x"})
        me = client.get("/api/c6/auth/me")
        logout = client.post("/api/c6/auth/logout")

    assert login.status_code == me.status_code == logout.status_code == 404

def test_remote_write_requires_token_and_same_origin_without_c6_cookie_auth(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    monkeypatch.setenv("LUMO_TRUST_PROXY_MODE", "1")
    monkeypatch.setenv("LUMO_REMOTE_WRITE_TOKEN", "remote-write-secret")
    monkeypatch.setenv("LUMO_CORS_ALLOW_ORIGINS", "https://trade.example")
    origin = {"Origin": "https://trade.example", "Host": "internal-service:7070"}
    with TestClient(robyn_module.app) as client:
        no_token = client.post("/api/daily-forecast/preview", json_data={}, headers=origin)
        valid_token = client.post("/api/daily-forecast/preview", json_data={},
                                  headers={**origin, "Authorization": "Bearer remote-write-secret"})
        bad_origin = client.post("/api/daily-forecast/preview", json_data={}, headers={
            "Origin": "https://evil.example", "Host": "internal-service:7070",
            "Authorization": "Bearer remote-write-secret",
        })
        cookie_only = client.post("/api/daily-forecast/preview", json_data={}, headers={
            **origin, "Cookie": "lumo_c6_session=retired-cookie",
        })

    assert no_token.status_code == 401
    assert valid_token.status_code == 400  # outer token guard passed; empty preview is invalid
    assert bad_origin.status_code == 403
    assert cookie_only.status_code == 401

def test_remote_c6_login_is_removed_and_does_not_bypass_write_token(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    monkeypatch.setenv("LUMO_TRUST_PROXY_MODE", "1")
    monkeypatch.setenv("LUMO_REMOTE_WRITE_TOKEN", "remote-write-secret")
    with TestClient(robyn_module.app) as client:
        removed = client.post("/api/c6/auth/login", json_data={"username": "x", "password": "y"},
                              headers={"Origin": "https://trade.example"})
        remote_headers = {"Origin": "https://trade.example", "Host": "internal-service:7070"}
        monkeypatch.setenv("LUMO_CORS_ALLOW_ORIGINS", "https://trade.example")
        denied = client.post("/api/daily-forecast/preview", json_data={}, headers=remote_headers)
        allowed = client.post("/api/daily-forecast/preview", json_data={}, headers={
            **remote_headers, "Authorization": "Bearer remote-write-secret",
        })

    assert removed.status_code == 404
    assert denied.status_code == 401
    assert allowed.status_code == 400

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


def test_formal_daily_forecast_ignores_client_evidence_without_login(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    monkeypatch.setattr(robyn_module, "_C6_DAILY_EVIDENCE_RESOLVER", None)
    payload = {
        "code": "600000.SH", "requested_start": "2026-10-01",
        "requested_end": "2026-10-30", "model": "B1",
        "evidence": {"source_evidence_signature_verified": True,
                     "identity_context_verified": True, "input_freshness_verified": True},
        "records": [{"date": "2026-10-30", "close": 10}],
    }
    with TestClient(robyn_module.app) as client:
        response = client.post("/api/daily-forecast/run", json_data=payload)

    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"
    assert response.json()["persisted"] is False
    assert response.json()["forecast"] is None
    assert response.json()["reasons"] == ["trusted_daily_evidence_resolver_not_configured"]

def test_formal_daily_forecast_uses_server_resolver_and_ignores_requested_user(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    resolver_calls = []
    def resolver(**kwargs):
        resolver_calls.append(kwargs)
        return {"identity_context_verified": True,
                "source_contract_version": "fixture-unverified-v1"}

    monkeypatch.setattr(robyn_module, "_C6_DAILY_EVIDENCE_RESOLVER", resolver)
    with TestClient(robyn_module.app) as client:
        response = client.post("/api/daily-forecast/run", json_data={
            "code": "600000.SH", "requested_start": "2026-10-01",
            "requested_end": "2026-10-30", "model": "B1", "user_id": "old-user",
            "evidence": {"identity_context_verified": True,
                         "source_contract_version": "client-forged-v1",
                         "source_evidence_signature_verified": True},
            "records": [{"date": "2026-10-30", "close": 10}],
        })

    assert resolver_calls == [{
        "code": "600000.SH", "start": "2026-10-01", "end": "2026-10-30",
        "user_id": "legacy",
    }]
    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"
    assert response.json()["persisted"] is False
    assert response.json()["reasons"] == ["exact_persisted_range_missing"]

def test_formal_daily_forecast_maps_runtime_unavailable_to_503(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    monkeypatch.setattr(robyn_module, "_C6_DAILY_EVIDENCE_RESOLVER",
                        lambda **_kwargs: {"identity_context_verified": True})
    monkeypatch.setattr(robyn_module, "run_formal_daily_forecast", lambda **_kwargs: {
        "success": False, "status": "unavailable", "persisted": False,
        "forecast": None, "reasons": ["daily_storage_open_failed"],
    })
    with TestClient(robyn_module.app) as client:
        response = client.post("/api/daily-forecast/run", json_data={
            "code": "600000.SH", "requested_start": "2026-10-01",
            "requested_end": "2026-10-30", "model": "B1",
        })

    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"
    assert response.json()["reasons"] == ["daily_storage_open_failed"]

def test_formal_kronos_route_is_blocked_until_model_admission_without_login(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    formal_calls = []
    monkeypatch.setattr(robyn_module, "run_formal_daily_forecast",
                        lambda **kwargs: formal_calls.append(kwargs))
    with TestClient(robyn_module.app) as client:
        response = client.post("/api/daily-forecast/run", json_data={
            "code": "600000.SH", "requested_start": "2026-10-01",
            "requested_end": "2026-11-03", "model": "KRONOS",
            "model_ref": {"model_id": "client-forged", "weights_sha256": "0" * 64},
            "records": [{"date": "2026-11-03", "close": 999.0}],
        })

    assert response.status_code == 422
    assert response.json()["reasons"] == ["kronos_not_admitted_for_formal_forecast"]
    assert formal_calls == []

def test_c6_model_load_has_local_no_login_and_limits_profile(robyn_module, monkeypatch):
    from types import SimpleNamespace
    from robyn.testing import TestClient

    calls = []
    monkeypatch.setattr(robyn_module.webui_core, "_model_runtime_context", lambda: SimpleNamespace())
    monkeypatch.setattr(robyn_module, "load_c6_pinned_model_payload", lambda body, _ctx: (
        calls.append(body) or ({"success": True, "daily_archive_ready": True}, 200)
    ))
    with TestClient(robyn_module.app) as client:
        unsupported = client.post("/api/c6/model/load", json_data={"model_key": "kronos-base"})
        loaded = client.post("/api/c6/model/load", json_data={"model_key": "kronos-mini", "device": "cpu"})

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


def test_c6_research_page_exposes_read_only_daily_forecast_preview(robyn_module):
    from robyn.testing import TestClient

    with TestClient(robyn_module.app) as client:
        response = client.get("/research/c6")
    assert response.status_code == 200
    assert 'id="c6DailyForecastRun"' in response.text
    assert '<option value="KRONOS">Kronos' in response.text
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


def test_verified_target_outcome_route_uses_read_only_target_day_service(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    calls = []
    payload = {
        "available": True, "code": "601375", "purpose": "verified_target_outcome",
        "records": [{"date": "2026-12-15", "open": 3.57, "high": 3.61,
                     "low": 3.56, "close": 3.59}],
        "source_observation_refs": [{
            "code": "601375", "source": "tencent", "trade_date": "2026-12-15",
            "batch_id": "target-batch", "payload_sha256": "a" * 64,
            "received_at": "2026-12-15T16:40:25+08:00",
        }],
    }

    def fake_get_payload(code, **kwargs):
        calls.append((code, kwargs))
        return payload, None

    monkeypatch.setattr(robyn_module.webui_core, "_get_stock_kline_payload", fake_get_payload)
    with TestClient(robyn_module.app) as client:
        response = client.get("/api/stock-kline/601375", query_params={
            "purpose": "verified_target_outcome", "target_date": "2026-12-15",
        })

    assert response.status_code == 200
    assert response.json()["data"]["source_observation_refs"][0]["batch_id"] == "target-batch"
    assert calls == [("601375", {
        "period": "daily", "limit": 120, "enforce_research_universe": False,
        "as_of": None, "purpose": "verified_target_outcome",
        "target_date": "2026-12-15", "prefer_adjusted": False,
    })]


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


def test_watchlist_codes_endpoint_reads_local_items_without_quote_fetch(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    monkeypatch.setenv("LUMO_REQUIRE_LOGIN", "0")
    monkeypatch.setattr(robyn_module.webui_core.WATCHLIST_SERVICE, "list_items", lambda: [
        {"code": "600460", "name": "士兰微", "added_at": "2026-12-23T20:00:00", "pinned": True},
        {"code": "000001", "name": "平安银行", "added_at": "2026-12-23T20:01:00", "pinned": False},
    ])
    monkeypatch.setattr(
        robyn_module.webui_core.WATCHLIST_SERVICE, "list_with_quotes",
        lambda: pytest.fail("quick selection must not wait for remote quotes"),
    )

    with TestClient(robyn_module.app) as client:
        response = client.get("/api/watchlist/codes")

    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {"code": "600460", "name": "士兰微", "added_at": "2026-12-23T20:00:00", "pinned": True},
            {"code": "000001", "name": "平安银行", "added_at": "2026-12-23T20:01:00", "pinned": False},
        ],
        "count": 2,
        "quotes_requested": False,
    }


def test_watchlist_quick_endpoint_returns_batched_quote_fields(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    monkeypatch.setenv("LUMO_REQUIRE_LOGIN", "0")
    payload = {
        "items": [{
            "code": "600460", "name": "士兰微", "price": 28.45,
            "change_pct": 1.23, "quote_date": "2026-12-23", "source": "tencent",
        }],
        "count": 1,
        "quoted": True,
        "quoted_count": 1,
    }
    monkeypatch.setattr(
        robyn_module.webui_core.WATCHLIST_SERVICE,
        "list_with_quotes_quick",
        lambda: payload,
    )
    monkeypatch.setattr(
        robyn_module.webui_core.WATCHLIST_SERVICE,
        "list_with_quotes",
        lambda: pytest.fail("quick endpoint must skip sector-enriched list loading"),
    )

    with TestClient(robyn_module.app) as client:
        response = client.get("/api/watchlist/quick")

    assert response.status_code == 200
    assert response.json() == payload


def test_watchlist_quick_uses_local_scope_and_ignores_account_overrides(robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    from webui.services.user_context import current_user_id

    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "user-data"))
    calls = []
    def local_quick_quotes():
        user_id = current_user_id()
        calls.append(user_id)
        return {"items": [{"code": "600001", "name": "Local Watch"}], "count": 1}

    monkeypatch.setattr(robyn_module.webui_core.WATCHLIST_SERVICE,
                        "list_with_quotes_quick", local_quick_quotes)
    with TestClient(robyn_module.app) as client:
        plain = client.get("/api/watchlist/quick")
        override = client.get("/api/watchlist/quick", query_params={"user_id": "alice"}, headers={
            "Authorization": f"Bearer {'X' * 54}",
        })
        integrity = client.get("/api/diagnostics/data-integrity")
        triggers = client.get("/api/ui-action-triggers")

    assert plain.status_code == override.status_code == 200
    assert plain.json()["items"][0]["name"] == override.json()["items"][0]["name"] == "Local Watch"
    assert integrity.status_code == triggers.status_code == 200
    assert calls == ["legacy", "legacy"]

def test_single_quick_review_mode_is_server_owned_and_batch_stays_batch(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    started = []

    def fake_start(job_type, params, runner):
        started.append((job_type, dict(params)))
        return {"id": f"job-{len(started)}"}, True

    monkeypatch.setattr(robyn_module.webui_core.JOB_SERVICE, "start_active_idempotent", fake_start)
    monkeypatch.setattr(
        robyn_module.webui_core, "_get_job_snapshot",
        lambda job_id: {"id": job_id, "status": "queued"},
    )
    with TestClient(robyn_module.app) as client:
        batch = client.post("/api/batch-analysis/start", json_data={
            "stock_codes": ["600460"], "data_types": ["comprehensive"],
            "update_recommendations": True,
            "_admission_entrypoint": "single_quick_review",
        })
        single = client.post("/api/quick-review/start", json_data={
            "stock_codes": ["600460"], "data_types": ["comprehensive"],
            "_admission_entrypoint": "forged_by_client",
        })

    assert batch.status_code == 200
    assert single.status_code == 200
    assert started[0][0] == "batch_analysis"
    assert started[0][1]["_admission_entrypoint"] == "batch-analysis-v1"
    assert started[1][0] == "batch_analysis"
    assert started[1][1]["_admission_entrypoint"] == robyn_module.webui_core.SINGLE_REVIEW_ENTRYPOINT
    assert started[1][1]["update_recommendations"] is True
    assert robyn_module.webui_core.trusted_review_mode_for_job(
        started[0][0], started[0][1], job_id="job-1",
    ) == "batch"
    assert robyn_module.webui_core.trusted_review_mode_for_job(
        started[1][0], started[1][1], job_id="job-2",
    ) == "single"


def test_quick_review_reuses_same_active_job_across_parser_receipt_timestamps(
    robyn_module, monkeypatch, tmp_path,
):
    from threading import Event
    import time
    from robyn.testing import TestClient
    from webui.services.background_jobs import BackgroundJobService
    from webui.services.job_store import JobStore

    core = robyn_module.webui_core
    service = BackgroundJobService(JobStore(tmp_path / "jobs.sqlite"))
    monkeypatch.setattr(core, "JOB_STORE", service.store)
    monkeypatch.setattr(core, "JOB_SERVICE", service)
    release = Event()
    worker_calls = []

    def worker(job_id, params):
        worker_calls.append((job_id, params))
        release.wait(3)
        service.update(job_id, status="finished", result={"stocks": []})

    monkeypatch.setattr(core, "_run_batch_analysis_job", worker)
    payload = {"stock_codes": ["600292"], "data_types": ["comprehensive"]}
    with TestClient(robyn_module.app) as client:
        first = client.post("/api/quick-review/start", json_data=payload)
        time.sleep(0.01)
        second = client.post("/api/quick-review/start", json_data=payload)
        first_body, second_body = first.json(), second.json()
        assert first.status_code == second.status_code == 200
        assert first_body["job"]["id"] == second_body["job"]["id"]
        assert first_body["already_running"] is False
        assert second_body["already_running"] is True
        assert len(service.list_recent(limit=20)) == 1
        assert len(worker_calls) == 1
        assert worker_calls[0][1]["candidate_query_received_at"]

        release.set()
        for _ in range(100):
            if service.get(first_body["job"]["id"])["status"] == "finished":
                break
            time.sleep(0.01)
        third = client.post("/api/quick-review/start", json_data=payload)
        assert third.status_code == 200
        assert third.json()["already_running"] is False
        assert third.json()["job"]["id"] != first_body["job"]["id"]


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
    today = dt.datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()

    class _StubSvc:
        def get_suite(self, code, name="", **kwargs):
            captured.update(kwargs)
            return {
                "success": True,
                "stock": {"code": code, "name": name, "market": "XSHE", "sector": "—"},
                "risk_control": {
                    "available": True,
                    "price_basis": {"source": "realtime_quote", "current_price": 66.66},
                },
                "warnings": [],
            }

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _StubSvc())
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda _code: ({
            "price": 66.66,
            "quote_date": today,
            "provider_published_at": f"{today}T14:59:58+08:00",
            "source": "tencent",
        }, None),
    )

    client = TestClient(robyn_module.app)
    response = client.get("/api/stock-analysis-suite/000001?name=平安银行")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["stock"]["code"] == "000001"
    assert body["stock"]["name"] == "平安银行"
    assert captured["current_price"] == 66.66
    assert captured["force_refresh"] is False
    assert body["review_data_basis"]["quote_time_verified"] is True
    assert body["review_data_basis"]["same_day_online_quote_available"] is True
    assert body["review_data_basis"]["realtime_quote_available"] is False
    assert body["risk_control"]["price_basis"]["provider_published_at"] == f"{today}T14:59:58+08:00"
    assert body["risk_control"]["price_basis"]["same_day_quote"] is True
    assert body["risk_control"]["price_basis"]["realtime"] is False


def test_dated_quote_does_not_reprice_or_label_risk_as_intraday(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    yesterday = (
        dt.datetime.now(ZoneInfo("Asia/Shanghai")).date() - dt.timedelta(days=1)
    ).isoformat()
    captured = {}

    class _StubSvc:
        def get_suite(self, code, name="", **kwargs):
            captured.update(kwargs)
            return {
                "success": True,
                "stock": {"code": code, "name": name, "market": "XSHG", "sector": "—"},
                "daily_ohlcv_input": {
                    "as_of": yesterday,
                    "rows": 20,
                    "source": "tencent",
                    "adjustment_mode": "qfq",
                    "basis_reference_status": "known",
                    "adjustment_anchor_date": yesterday,
                    "coverage_status": "complete",
                },
                "risk_control": {
                    "available": True,
                    "price_basis": {
                        "source": "realtime_quote",
                        "current_price": kwargs.get("current_price") or 24.49,
                    },
                },
                "warnings": [],
            }

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _StubSvc())
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda _code: ({
            "price": 26.00,
            "quote_date": yesterday,
            "provider_published_at": f"{yesterday}T15:00:00+08:00",
            "source": "tencent",
        }, None),
    )

    with TestClient(robyn_module.app) as client:
        response = client.get("/api/stock-analysis-suite/600460")

    assert response.status_code == 200
    body = response.json()
    assert captured["current_price"] is None
    assert body["review_data_basis"]["status"] == "dated_online_quote"
    assert body["review_data_basis"]["same_day_online_quote_available"] is False
    assert body["review_data_basis"]["realtime_quote_available"] is False
    assert body["risk_control"]["price_basis"]["current_price"] == 24.49
    assert body["risk_control"]["price_basis"]["as_of"] == yesterday
    assert body["risk_control"]["price_basis"]["same_day_quote"] is False
    assert body["risk_control"]["price_basis"]["realtime"] is False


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


def test_robyn_stock_analysis_suite_ai_post_is_blocked_before_quote_or_service(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class _StubSvc:
        def trigger_ai_interpretation(self, code, name="", model_full_key=None, force_refresh=False):
            raise AssertionError("third-party judgment service must not be called")

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _StubSvc())
    monkeypatch.setattr(robyn_module.webui_core, "_online_quote_for_analysis",
                        lambda _code: (_ for _ in ()).throw(AssertionError("quote must not be requested")))

    with TestClient(robyn_module.app) as client:
        response = client.post(
            "/api/stock-analysis-suite/000001/ai",
            json_data={"name": "平安银行", "force_refresh": True, "model_full_key": "DeepSeek/v3"},
        )

    assert response.status_code == 410
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "disabled"
    assert body["reason"] == "third_party_ai_judgment_disabled"


def test_robyn_stock_analysis_suite_ai_block_does_not_depend_on_online_quote(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class _MustNotRun:
        def start_ai_interpretation(self, *args, **kwargs):
            raise AssertionError("AI analysis must not start without an online quote")

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _MustNotRun())
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda _code: (_ for _ in ()).throw(AssertionError("blocked endpoint must not request a quote")),
    )
    with TestClient(robyn_module.app) as client:
        response = client.post("/api/stock-analysis-suite/000001/ai", json_data={})

    assert response.status_code == 410
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "disabled"
    assert body["reason"] == "third_party_ai_judgment_disabled"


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


_PIT_PORTFOLIO_51_CODES = (
    "601800", "002466", "601012", "600703", "000650", "000538", "000591", "601865",
    "600292", "600744", "003035", "600171", "600438", "601375", "600963", "601066",
    "000812", "600199", "600793", "002647", "600655", "000158", "002584", "002177",
    "000792", "000155", "002475", "600031", "002176", "600418", "600839", "600460",
    "600121", "002312", "600105", "002865", "002185", "603803", "002263", "600310",
    "601669", "600699", "601838", "600559", "600576", "002891", "605277", "600596",
    "002163", "601600", "600360",
)


def test_robyn_stock_ai_get_and_panel_overlay_routes_are_blocked_before_quote(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    class _MustNotRun:
        def __getattr__(self, name):
            raise AssertionError(f"third-party judgment service called: {name}")

    monkeypatch.setattr(robyn_module.webui_core, "STOCK_SUITE_SERVICE", _MustNotRun())
    monkeypatch.setattr(robyn_module.webui_core, "_online_quote_for_analysis",
                        lambda _code: (_ for _ in ()).throw(AssertionError("quote must not be requested")))
    with TestClient(robyn_module.app) as client:
        get_responses = [client.get(f"/api/stock-analysis-suite/{code}/ai")
                         for code in _PIT_PORTFOLIO_51_CODES]
        overlay_response = client.post(
            "/api/stock-analysis-suite/600460/panel-overlay",
            json_data={"tier": "deep"},
        )

    assert len(_PIT_PORTFOLIO_51_CODES) == 51
    for response in (*get_responses, overlay_response):
        assert response.status_code == 410
        body = response.json()
        assert body["success"] is False
        assert body["status"] == "disabled"
        assert body["reason"] == "third_party_ai_judgment_disabled"


def test_robyn_ai_brief_routes_are_blocked_before_vendor_or_cache_use(robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    import sqlite3 as _sqlite3
    from types import SimpleNamespace
    from analysis import ai_brief_service
    import json as _json
    import urllib.request as _urllib_request

    class _Watchlist:
        def list_items(self):
            return [{"code": code} for code in _PIT_PORTFOLIO_51_CODES]

    cache_path = tmp_path / "ai-brief-cache-fixture.sqlite"
    cache = _sqlite3.connect(cache_path)
    try:
        cache.executescript(ai_brief_service._CACHE_SCHEMA_SQL)
        cache.execute("INSERT INTO ai_brief_cache VALUES(?,?,?,?,?)",
                      ("600460", "2026-12-14", "fixture", _json.dumps({"marker": "CACHED_600460"}), "2026-12-14T10:00:00+08:00"))
        cache.execute("INSERT INTO ai_news_events_cache VALUES(?,?,?,?,?)",
                      ("600576", "2026-12-14", "fixture", _json.dumps({"marker": "CACHED_600576"}), "2026-12-14T10:00:00+08:00"))
        cache.execute("INSERT INTO ai_daily_digest_cache VALUES(?,?,?,?)",
                      ("2026-12-14", "fixture", _json.dumps({"marker": "CACHED_DIGEST"}), "2026-12-14T10:00:00+08:00"))
        cache.commit()
    finally:
        cache.close()
    monkeypatch.setenv("LUMO_DB_PATH", str(cache_path))
    monkeypatch.setattr(ai_brief_service, "sqlite3", SimpleNamespace(
        connect=lambda *_args, **_kwargs: pytest.fail("disabled path must not read or write AI caches"),
    ))
    monkeypatch.setattr(_urllib_request, "urlopen",
                        lambda *_args, **_kwargs: pytest.fail("disabled path must not call AI provider"))
    monkeypatch.setattr(robyn_module.webui_core, "WATCHLIST_SERVICE", _Watchlist())
    with TestClient(robyn_module.app) as client:
        responses = []
        for code in _PIT_PORTFOLIO_51_CODES:
            responses.extend([
                client.post("/api/ai-brief/analyze", json_data={"code": code}),
                client.post("/api/ai-brief/news-events", json_data={"code": code}),
            ])
        responses.extend([
            client.get("/api/ai-brief/watchlist-digest"),
            client.post("/api/ai-brief/watchlist-digest/refresh", json_data={}),
        ])
        home = client.get("/")

    assert len(_PIT_PORTFOLIO_51_CODES) == 51
    assert b"/api/ai-brief/news-events" not in home.content
    assert b'id="aiBriefRunBtn"' not in home.content
    assert b'id="aiBriefRefreshBtn"' not in home.content
    for index, response in enumerate(responses):
        assert response.status_code == 410, f"blocked AI response {index}: {response.status_code} {response.text}"
        body = response.json()
        assert body["status"] == "disabled"
        assert body["reason"] == "third_party_ai_judgment_disabled"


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


def test_diagnostics_data_integrity_uses_saved_receipts_and_cached_pages_only(robyn_module, monkeypatch):
    """Project audit returns explainable coverage without triggering upstream providers."""
    from robyn.testing import TestClient
    import data_store.eod_control_state as eod_state
    from data_store import sync_log_repo
    import time

    monkeypatch.setattr(eod_state, "read_worker_status", lambda: {})
    monkeypatch.setattr(sync_log_repo, "summary_last_24h", lambda: {})
    monkeypatch.setitem(robyn_module._WATCHLIST_SAMPLE_AUDIT_CACHE, "legacy", (time.monotonic(), {
        "success": True, "day": "20261223", "target_date": "2026-12-24", "total": 1,
        "single_forecast_count": 1, "track_forecast_count": 1,
        "chart_sample_count": 1, "composite_count": 1, "reasons": {},
    }))
    for service in (robyn_module.webui_core.MARKET_INTELLIGENCE_SERVICE,
                    robyn_module.webui_core.MARKET_PULSE_SERVICE,
                    robyn_module.webui_core.OFFICIAL_POLICY_SERVICE):
        monkeypatch.setattr(service, "cached_snapshot", lambda: {"payload": None})

    with TestClient(robyn_module.app) as client:
        response = client.get("/api/diagnostics/data-integrity")

    assert response.status_code == 200
    assert response.headers.get("cache-control") == "no-store"
    body = response.json()
    assert body["success"] is True
    assert body["read_only"] is True
    assert body["summary"]["status_counts"]["complete"] >= 4
    assert any(item["id"] == "watchlist-formal" and item["state"] == "complete" for item in body["items"])
    assert any(item["state"] == "unverified" for item in body["items"])
    assert body["watchlist_status_pending"] is False


def test_data_integrity_audit_returns_fast_when_watchlist_receipt_is_not_cached(robyn_module, monkeypatch):
    from robyn.testing import TestClient
    import time
    from webui.services import eod_portfolio_review
    from data_store import sync_log_repo
    import data_store.eod_control_state as eod_state

    monkeypatch.setattr(eod_state, "read_worker_status", lambda: {})
    monkeypatch.setattr(sync_log_repo, "summary_last_24h", lambda: {})
    monkeypatch.setattr(eod_portfolio_review, "dispatch", lambda *_a, **_kw: pytest.fail("audit must not start a duplicate archive scan"))
    for service in (robyn_module.webui_core.MARKET_INTELLIGENCE_SERVICE,
                    robyn_module.webui_core.MARKET_PULSE_SERVICE,
                    robyn_module.webui_core.OFFICIAL_POLICY_SERVICE):
        monkeypatch.setattr(service, "cached_snapshot", lambda: {"payload": None})
    monkeypatch.setitem(robyn_module._WATCHLIST_SAMPLE_AUDIT_CACHE, "legacy", (time.monotonic() - 120, {}))

    with TestClient(robyn_module.app) as client:
        response = client.get("/api/diagnostics/data-integrity")

    assert response.status_code == 200
    body = response.json()
    assert body["watchlist_status_pending"] is True
    assert any(item["id"] == "watchlist-status" and item["state"] == "unverified" for item in body["items"])


def test_panel_overlay_endpoint_is_disabled_without_triggering_external_judgment(robyn_module, monkeypatch):
    """The retired overlay endpoint must not trigger or return third-party judgment."""
    from robyn.testing import TestClient

    monkeypatch.setattr(robyn_module.webui_core.STOCK_SUITE_SERVICE, "trigger_panel_overlay",
                        lambda *args, **kwargs: pytest.fail("disabled endpoint must not invoke overlay service"))
    monkeypatch.setattr(
        robyn_module.webui_core,
        "_online_quote_for_analysis",
        lambda *_args, **_kwargs: pytest.fail("disabled endpoint must not fetch a quote"),
    )

    with TestClient(robyn_module.app) as client:
        resp = client.post("/api/stock-analysis-suite/000001/panel-overlay",
                           json_data={"tier": "deep"})

    assert resp.status_code == 410
    body = resp.json()
    assert body["success"] is False
    assert body["status"] == "disabled"
    assert body["reason"] == "third_party_ai_judgment_disabled"
    assert body["overlay"] is None
    assert body["merged_panel"] is None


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

    assert calls == ["reconcile", "stock_push", "market", "pattern", "paper", "quant_radar", "sector"]


def test_stock_dashboard_can_skip_job_summaries_for_initial_page_load(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    core = robyn_module.webui_core
    summary_calls = []
    monkeypatch.setattr(
        core,
        "_build_market_dashboard",
        lambda force_market_refresh=False, intelligence_snapshot=None: {},
    )
    monkeypatch.setattr(core, "_load_latest_opportunities", lambda: {})
    monkeypatch.setattr(core, "_load_batch_summary", lambda: {})
    monkeypatch.setattr(core, "_load_report_history", lambda: [])
    monkeypatch.setattr(core, "_module_health", lambda: {})
    monkeypatch.setattr(core.CONFIGURATION_SERVICE, "settings_payload", lambda: {})
    monkeypatch.setattr(
        core,
        "_get_job_summary_snapshot",
        lambda: summary_calls.append(True) or [],
    )

    with TestClient(robyn_module.app) as client:
        response = client.get("/api/stock-dashboard", query_params={"include_jobs": "0"})

    assert response.status_code == 200
    assert response.json()["jobs"] is None
    assert summary_calls == []


def test_stock_dashboard_cold_market_cache_refreshes_in_background(robyn_module, monkeypatch):
    from robyn.testing import TestClient
    from threading import Event
    import time

    core = robyn_module.webui_core
    started = Event()
    release = Event()
    monkeypatch.setattr(robyn_module, "_MARKET_INTELLIGENCE_REPAIR_STATE", {})
    monkeypatch.setattr(core.MARKET_INTELLIGENCE_SERVICE, "cached_snapshot", lambda: {
        "payload": None, "age_seconds": None, "ttl_seconds": 180,
    })

    def slow_refresh(force_refresh=False):
        started.set()
        release.wait(timeout=3)
        return {"jinshi": [], "eastmoney": {"industry_boards": []}, "errors": {}}

    market_arguments = []
    monkeypatch.setattr(core.MARKET_INTELLIGENCE_SERVICE, "load", slow_refresh)
    monkeypatch.setattr(
        core,
        "_build_market_dashboard",
        lambda force_market_refresh=False, intelligence_snapshot=None: market_arguments.append(
            intelligence_snapshot
        ) or {"intelligence": intelligence_snapshot},
    )
    monkeypatch.setattr(core, "_load_latest_opportunities", lambda: {})
    monkeypatch.setattr(core, "_load_batch_summary", lambda: {})
    monkeypatch.setattr(core, "_load_report_history", lambda: [])
    monkeypatch.setattr(core, "_module_health", lambda: {})
    monkeypatch.setattr(core.CONFIGURATION_SERVICE, "settings_payload", lambda: {})
    monkeypatch.setattr(core, "_get_job_summary_snapshot", lambda: pytest.fail("job history must not block initial load"))

    with TestClient(robyn_module.app) as client:
        before = time.monotonic()
        response = client.get("/api/stock-dashboard", query_params={"include_jobs": "0"})
        elapsed = time.monotonic() - before
        body = response.json()
        assert response.status_code == 200
        assert elapsed < 1.0
        assert body["market"]["intelligence_refresh_state"]["state"] == "running"
        assert body["jobs"] is None
        assert started.wait(timeout=1)
        release.set()

    assert market_arguments and market_arguments[0]["jinshi"] == []


def test_formal_validation_status_route_uses_legacy_scope_and_read_only_db(robyn_module, monkeypatch, tmp_path):
    from robyn.testing import TestClient
    from analysis import formal_validation_ledger
    from data_store import connection

    calls = []
    db_path = tmp_path / "account.sqlite"
    monkeypatch.setattr(robyn_module, "request_peer_is_local", lambda _peer, **_kwargs: True)
    monkeypatch.setattr(connection, "readonly_db_path", lambda: db_path)
    monkeypatch.setattr(
        formal_validation_ledger, "get_status",
        lambda path, *, account_id: calls.append((path, account_id))
        or {"account_id": account_id, "registration_status": "not_registered"},
    )

    with TestClient(robyn_module.app) as client:
        response = client.get("/api/formal-validation/status")
    assert response.status_code == 200
    assert response.json()["account_id"] == "legacy"
    assert calls == [(db_path, "legacy")]
    assert not db_path.exists()
