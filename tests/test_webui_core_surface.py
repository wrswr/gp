"""Surface-level regression tests for the helpers/singletons exposed by
webui.core after the Flask removal migration.

These tests guard the public surface (constants, singletons, helper
functions) that Robyn routes import from webui.core.
"""

import importlib
import sys

import pytest


EXPECTED_CONSTANTS = {
    "PROJECT_ROOT",
    "USER_ROOT",
    "RESULTS_DIR",
    "REPORT_DIRS",
    "PRIMARY_OPPORTUNITY_REPORT_RE",
    "AVAILABLE_MODELS",
    "MODEL_AVAILABLE",
    "DESKTOP_PAGES",
}

EXPECTED_SINGLETONS = {
    "CONFIGURATION_SERVICE",
    "JOB_STORE",
    "JOB_SERVICE",
    "ANALYSIS_JOB_PARSER",
    "STOCK_KLINE_SERVICE",
    "MARKET_INTELLIGENCE_SERVICE",
    "PATTERN_SEARCH_SERVICE",
    "STOCK_SUITE_SERVICE",
    "TRADING_CLIENT_SERVICE",
}

EXPECTED_FUNCTIONS = {
    "_json_safe",
    "_load_report_history",
    "_load_latest_opportunities",
    "_load_batch_summary",
    "_stock_context_payload",
    "_load_local_pit_bars_for_short_term",
    "_module_health",
    "_get_job_snapshot",
    "_run_pattern_refresh_job",
    "start_command_center_recompute",
    "_run_batch_analysis_job",
    "_model_runtime_context",
    "_set_loaded_model",
    "get_server_config",
    "start_market_monitor",
    "resolve_desktop_page",
    "load_data_files",
    "load_data_file",
}


@pytest.fixture()
def clean_webui_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    sys.modules.pop("webui.core", None)
    yield
    sys.modules.pop("webui.core", None)


def test_webui_core_exposes_required_surface(clean_webui_env):
    module = importlib.import_module("webui.core")
    for name in sorted(EXPECTED_CONSTANTS | EXPECTED_SINGLETONS | EXPECTED_FUNCTIONS):
        assert hasattr(module, name), f"webui.core missing attribute: {name}"


def test_market_cloud_requested_eod_date_never_falls_back_to_live_dashboard(clean_webui_env, monkeypatch):
    core = importlib.import_module("webui.core")
    requested = "20261211"
    calls = []

    class Market:
        def fetch_market_cloud_stocks(self, **kwargs):
            calls.append(kwargs)
            return [{"code": "600460", "trade_date": "20261211", "source": "tushare_market_cloud"}]

    monkeypatch.setattr(core, "MARKET_INTELLIGENCE_SERVICE", Market())
    monkeypatch.setattr(core, "_build_market_dashboard", lambda **kwargs: pytest.fail("EOD lookup fell back to live dashboard"))

    payload = core._market_cloud_payload(limit=6000, force_refresh=True, trade_date=requested)

    assert payload["trade_date"] == requested
    assert payload["source"] == "tushare_market_cloud"
    assert payload["stocks"][0]["trade_date"] == requested
    assert calls == [{"limit": 6000, "force_refresh": True, "trade_date": requested}]


@pytest.mark.parametrize("response,expected_error", [
    ([], "provider_returned_no_rows"),
    ([{"code": "600460", "trade_date": "20261210", "source": "tushare_market_cloud"}], "provider_trade_date_mismatch"),
])
def test_market_cloud_eod_empty_or_wrong_date_is_fail_closed(
        clean_webui_env, monkeypatch, response, expected_error):
    core = importlib.import_module("webui.core")

    class Market:
        def fetch_market_cloud_stocks(self, **kwargs):
            return response

    monkeypatch.setattr(core, "MARKET_INTELLIGENCE_SERVICE", Market())
    monkeypatch.setattr(core, "_build_market_dashboard", lambda **kwargs: pytest.fail("EOD lookup fell back to live dashboard"))

    payload = core._market_cloud_payload(limit=6000, trade_date="20261211")

    assert payload["stocks"] == []
    assert payload["error"] == expected_error
    assert payload["requested_trade_date"] == "20261211"


def test_market_cloud_invalid_requested_date_does_not_become_live_request(clean_webui_env, monkeypatch):
    core = importlib.import_module("webui.core")
    monkeypatch.setattr(core, "MARKET_INTELLIGENCE_SERVICE", pytest.fail)
    monkeypatch.setattr(core, "_build_market_dashboard", lambda **kwargs: pytest.fail("invalid date fell back to live dashboard"))

    payload = core._market_cloud_payload(trade_date="not-a-date")

    assert payload["stocks"] == []
    assert payload["error"] == "invalid_trade_date"


@pytest.mark.parametrize("response,expected_error", [
    ([{"code": "600460", "source": "tushare_market_cloud"}],
     "eod_rows_invalid_or_missing_date"),
    ([{"code": "600460", "trade_date": "20261211"},
      {"code": "600460", "trade_date": "20261211", "close": 22.0}],
     "eod_duplicate_code_conflict"),
    ([{"code": "600460", "trade_date": "20261211", "main_net_inflow": 10.0},
      {"code": "600460", "trade_date": "20261211", "main_net_inflow": 20.0}],
     "eod_duplicate_code_conflict"),
])
def test_market_cloud_eod_rejects_missing_date_or_conflicting_duplicate_code(
        clean_webui_env, monkeypatch, response, expected_error):
    core = importlib.import_module("webui.core")

    class Market:
        def fetch_market_cloud_stocks(self, **kwargs):
            return response

    monkeypatch.setattr(core, "MARKET_INTELLIGENCE_SERVICE", Market())
    payload = core._market_cloud_payload(trade_date="20261211")
    assert payload["stocks"] == []
    assert payload["error"] == expected_error


def test_market_cloud_eod_deduplicates_identical_rows_without_inflating_coverage(
        clean_webui_env, monkeypatch):
    core = importlib.import_module("webui.core")
    row = {"code": "600460", "trade_date": "20261211", "close": 22.0}

    class Market:
        def fetch_market_cloud_stocks(self, **kwargs):
            return [dict(row), dict(row)]

    monkeypatch.setattr(core, "MARKET_INTELLIGENCE_SERVICE", Market())
    payload = core._market_cloud_payload(trade_date="20261211")
    assert payload["error"] is None
    assert len(payload["stocks"]) == 1
    assert payload["row_validation"]["duplicate_rows"] == 1
    assert payload["row_validation"]["unique_rows"] == 1


def test_provider_minimum_row_count_does_not_claim_target_universe_coverage(clean_webui_env):
    core = importlib.import_module("webui.core")
    rows = [
        {"code": "600460", "name": "士兰微", "trade_date": "20261211"},
        {"code": "000001", "name": "平安银行", "trade_date": "20261211"},
    ]

    result = core._verify_market_snapshot_target_universe(rows, None, "2026-12-11")

    assert result["status"] == "not_connected"
    assert result["reason_code"] == "dated_target_roster_provider_not_connected"


@pytest.mark.parametrize("status,reason_code", [
    ("not_collected", "dated_target_roster_not_collected"),
    ("source_incomplete", "dated_target_roster_source_incomplete"),
    ("source_error", "dated_target_roster_source_error"),
])
def test_target_roster_availability_states_remain_distinct(clean_webui_env, status, reason_code):
    core = importlib.import_module("webui.core")
    result = core._verify_market_snapshot_target_universe(
        [], {"status": status}, "2026-12-11",
    )
    assert result["status"] == status
    assert result["reason_code"] == reason_code


def test_target_universe_coverage_compares_dated_verified_roster_exactly(clean_webui_env):
    core = importlib.import_module("webui.core")
    rows = [
        {"code": "600460", "name": "士兰微", "trade_date": "20261211"},
        {"code": "000001", "name": "平安银行", "trade_date": "20261211"},
    ]
    manifest = {
        "complete": True,
        "target_universe": "shenzhen_shanghai_mainboard_non_st",
        "trade_date": "20261211",
        "source": "verified-fixture",
        "source_version": "fixture-v1",
        "evidence_id": "fixture-evidence-20261211",
        "expected_roster": [
            {"ts_code": "600460.SH", "status": "verified_non_st", "identity_as_of": "20261211"},
            {"ts_code": "000001.SZ", "is_st": False, "identity_as_of": "20261211"},
        ],
    }

    complete = core._verify_market_snapshot_target_universe(rows, manifest, "2026-12-11")
    incomplete = core._verify_market_snapshot_target_universe(rows[:1], manifest, "2026-12-11")

    assert complete["status"] == "complete"
    assert complete["expected_n"] == complete["observed_n"] == 2
    assert incomplete["status"] == "incomplete"
    assert incomplete["missing_n"] == 1
    assert incomplete["missing_codes_sample"] == ["000001"]


def test_target_universe_coverage_rejects_wrong_date_and_duplicate_roster(clean_webui_env):
    core = importlib.import_module("webui.core")
    manifest = {
        "complete": True,
        "target_universe": "shenzhen_shanghai_mainboard_non_st",
        "trade_date": "20261210",
        "source": "verified-fixture",
        "source_version": "fixture-v1",
        "evidence_sha256": "fixture-sha256",
        "expected_roster": [
            {"code": "600460", "status": "verified_non_st", "identity_as_of": "20261211"},
        ],
    }
    assert core._verify_market_snapshot_target_universe([], manifest, "2026-12-11")["status"] == "source_incomplete"

    manifest["trade_date"] = "20261211"
    manifest["expected_roster"].append(dict(manifest["expected_roster"][0]))
    result = core._verify_market_snapshot_target_universe([], manifest, "2026-12-11")
    assert result["status"] == "source_incomplete"
    assert result["reason_code"] == "dated_target_roster_row_unverified_or_duplicated"


def test_target_universe_coverage_rejects_mixed_snapshot_dates(clean_webui_env):
    core = importlib.import_module("webui.core")
    manifest = {
        "complete": True, "target_universe": "shenzhen_shanghai_mainboard_non_st",
        "trade_date": "20261211", "source": "fixture", "source_version": "v1",
        "evidence_id": "dated-roster-fixture",
        "expected_roster": [
            {"code": "600460", "status": "verified_non_st", "identity_as_of": "20261211"},
        ],
    }
    result = core._verify_market_snapshot_target_universe(
        [{"code": "600460", "name": "士兰微", "trade_date": "20261210"}],
        manifest,
        "2026-12-11",
    )
    assert result["status"] == "incomplete"
    assert result["reason_code"] == "snapshot_row_date_mismatch"


def test_market_cloud_payload_calls_real_target_roster_service(clean_webui_env, monkeypatch):
    """A dated payload reaches the real adapter-backed roster probe, not just a fixture manifest."""
    import requests
    from webui.services.market_intelligence import MarketIntelligenceService

    core = importlib.import_module("webui.core")
    service = MarketIntelligenceService()
    service.fetch_market_cloud_stocks = lambda **_kwargs: [
        {"code": "600460", "name": "士兰微", "trade_date": "20261211", "source": "fixture-eod"},
    ]
    monkeypatch.setattr(
        requests, "get",
        lambda *args, **kwargs: pytest.fail("historical roster probe must not use current identity endpoints"),
    )
    monkeypatch.setattr(
        requests, "post",
        lambda *args, **kwargs: pytest.fail("historical roster probe must not call a provider"),
    )
    monkeypatch.setattr(core, "MARKET_INTELLIGENCE_SERVICE", service)

    result = core._market_cloud_payload(trade_date="20261211")

    assert result["universe_coverage"]["status"] == "source_incomplete"
    assert result["universe_coverage"]["reason_code"] == "dated_target_roster_identity_not_supported"
    assert result["row_validation"]["unique_rows"] == 1


def test_stock_push_keeps_unverified_market_sample_out_of_recommendation_scan(
        clean_webui_env, monkeypatch):
    core = importlib.import_module("webui.core")
    import data_store.official_calendar as official_calendar
    from webui.services import stock_screener_service

    monkeypatch.setattr(core.JOB_SERVICE, "list_recent", lambda _limit: [])
    monkeypatch.setattr(core.WATCHLIST_SERVICE, "list_items", lambda: [
        {"code": "600460", "name": "士兰微"},
    ])
    monkeypatch.setattr(official_calendar, "latest_completed_session", lambda _now=None: "2026-12-11")
    market_rows = [
        {"code": f"{index:06d}", "name": f"Stock {index}", "trade_date": "20261211"}
        for index in range(2999)
    ] + [{"code": "600000", "name": "浦发银行", "trade_date": "20261211"}]
    import data_store.local_market_scan as local_scan
    monkeypatch.setattr(local_scan, "read_local_market_scan_snapshot", lambda *_args, **_kwargs: {
        "stocks": market_rows, "trade_date": "20261211", "source": "fixture-eod",
        "error": None, "row_validation": {"unique_rows": 3000},
        "universe_coverage": None,
    })
    monkeypatch.setattr(stock_screener_service, "screen", lambda *_args, **_kwargs: {
        "base_count": 3000,
        "stocks": [{"code": "600000", "name": "浦发银行", "main_net_wan": 100}],
    })
    monkeypatch.setattr(core.ANALYSIS_JOB_PARSER, "batch_params", lambda payload: (dict(payload), None))
    captured = {}

    def fake_start(job_type, params, _runner):
        captured["job_type"] = job_type
        captured["params"] = params
        return {"id": "fixture-job"}

    monkeypatch.setattr(core.JOB_SERVICE, "start", fake_start)
    monkeypatch.setattr(core.JOB_SERVICE, "get", lambda _job_id: {"id": "fixture-job"})

    result = core.start_stock_push_scan(manual=True)

    assert result["success"] is True
    assert captured["job_type"] == "stock_push_scan"
    params = captured["params"]
    assert params["market_scan"]["status"] == "coverage_unverified"
    assert params["market_scan"]["source_minimum_status"] == "met"
    assert params["market_scan"]["research_candidate_count"] == 1
    assert params["market_scan"]["candidate_count"] == 0
    assert params["scan_scope"] == "submitted_batch"
    assert params["market_expansion_codes"] == []
    assert params["stock_codes"] == ["600460"]


@pytest.mark.parametrize('manual,active_manual', [(True, False), (False, True)])
def test_stock_push_does_not_relabel_other_scan_as_own(clean_webui_env, monkeypatch, manual, active_manual):
    core = importlib.import_module('webui.core')
    active = {'id': 'other-job', 'type': 'stock_push_scan', 'status': 'running',
              'params': {'manual_scan': active_manual}}
    monkeypatch.setattr(core.JOB_SERVICE, 'list_recent', lambda _: [active])
    monkeypatch.setattr(core.JOB_SERVICE, 'start', lambda *a: pytest.fail('must not start another job'))
    result = core.start_stock_push_scan(manual=manual)
    assert not result['success'] and result['already_running']
    assert result['job']['id'] == 'other-job'


def test_review_result_projection_accepts_frozen_cutoff(clean_webui_env):
    core = importlib.import_module('webui.core')
    assert core._stocks_from_result_df(
        None, identity_evidence_by_code={}, market_observation_cutoff_at='2026-12-15T16:00:00+08:00',
    ) == ([], 0)


def test_verified_empty_market_screen_finishes_without_scoring(clean_webui_env, monkeypatch):
    core = importlib.import_module('webui.core')
    updates, pushes = [], []
    monkeypatch.setattr(core, '_update_job', lambda job_id, **fields: updates.append((job_id, fields)))
    monkeypatch.setattr(core.STOCK_PUSH_SERVICE, 'promote_assessed',
                        lambda rows, **kw: pushes.append((rows, kw)) or {'enabled': True})
    params = {'manual_scan': True, 'market_screen_codes': [],
              'market_scan': {'status': 'complete', 'candidate_count': 0,
                              'local_snapshot_id': 'synthetic-snapshot',
                              'local_roster_snapshot_id': 'synthetic-roster',
                              'local_identity_snapshot_id': 'synthetic-identity',
                              'observation_cutoff_at': '2026-12-15T16:00:00+08:00'}}
    core._run_empty_market_scan_job('empty', params)
    assert updates[-1][1]['status'] == 'finished'
    assert updates[-1][1]['result']['market_scan']['recommendation_snapshot_replaced']
    assert pushes[0][0] == [] and pushes[0][1]['replace_snapshot']
    core._run_empty_market_scan_job('bad', {**params, 'market_scan': {'status': 'incomplete'}})
    assert updates[-1][1]['status'] == 'failed' and len(pushes) == 1
    core._run_empty_market_scan_job('legacy', {**params, 'market_scan': {
        'status': 'complete', 'candidate_count': 0}})
    assert updates[-1][1]['status'] == 'failed' and len(pushes) == 1


def test_simultaneous_manual_and_scheduled_preparation_do_not_mix(clean_webui_env, monkeypatch):
    import threading
    core = importlib.import_module('webui.core')
    entered, release = threading.Event(), threading.Event()
    results = []

    def prepare(*, manual):
        entered.set()
        assert release.wait(5)
        return {'success': True, 'manual': manual}

    monkeypatch.setattr(core, '_start_stock_push_scan', prepare)
    worker = threading.Thread(target=lambda: results.append(core.start_stock_push_scan(manual=False)))
    worker.start()
    try:
        assert entered.wait(5)
        second = core.start_stock_push_scan(manual=True)
        assert not second['success'] and second['already_running']
    finally:
        release.set()
        worker.join(5)
    assert results == [{'success': True, 'manual': False}]


def test_desktop_html_has_panel_tab():
    """本地面板使用实际加载的静态资源渲染。"""
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    html = (repo_root / "webui" / "templates" / "desktop.html").read_text(encoding="utf-8")
    assert 'data-suite-tab="panel"' in html
    assert 'data-suite-pane="panel"' in html
    assert 'id="suitePanePanel"' in html
    assert '/static/lumo_desktop_app.js' in html
    _run_desktop_panel_behavior("panel")


def test_desktop_html_has_panel_overlay_wiring():
    """第三方覆盖层保持停用。"""
    _run_desktop_panel_behavior("overlay")


def test_desktop_html_has_quality_gate_wiring():
    """缺失的本地指标标为不可用，覆盖层不得恢复。"""
    _run_desktop_panel_behavior("quality")


def _run_desktop_panel_behavior(case):
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for desktop rendering behavior tests")
    script = Path(__file__).with_name("desktop_panel_boundary.cjs")
    result = subprocess.run([node, str(script), case], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr or result.stdout


def test_desktop_html_has_market_cloud_sidebar_menu():
    """桌面左侧栏提供大盘云图焦点入口。"""
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    html = (repo_root / "webui" / "templates" / "desktop.html").read_text(encoding="utf-8")
    css = (repo_root / "webui" / "static" / "lumo_desktop.css").read_text(encoding="utf-8")
    js = (repo_root / "webui" / "static" / "lumo_market_cloud.js").read_text(encoding="utf-8")
    core_text = (repo_root / "webui" / "core.py").read_text(encoding="utf-8")

    assert 'class="market-cloud-menu' in html
    assert 'href="/desktop/market_cloud"' in html
    assert "{% if active_page == 'market_cloud' %}" in html
    assert "marketCloudRoot" in html
    assert "大盘云图" in html
    assert "market-cloud-points" in html
    assert "lumo_market_cloud.js" in html
    assert "'market_cloud':" in core_text
    assert "'title': '大盘云图'" in core_text
    assert "tushare_market_cloud" in js
    assert "TuShare全市场" in js
    assert 'sizeMode:"amount"' in js or 'sizeMode: "amount"' in js
    assert "面积按成交额" in js
    assert "mc-sector-panel" in js
    assert "panelPinned" in js
    assert "data-mc-close-panel" in js
    assert "data-sector-id" in js
    assert "mc-terminal-top" in js
    assert "mc-home-link" in js
    assert 'href="/desktop/features"' in js
    assert "返回主界面" in js
    assert "mcHeaderRefreshBtn" in js
    assert "刷新实时行情" in js
    assert "mcTradeDateInput" in js
    assert "mcDateSearchBtn" in js
    assert "mcLiveBtn" in js
    assert "date=" in js
    assert "mcBreadthBar" in js
    assert "上涨" in js
    assert "下跌" in js
    assert "平盘" in js
    assert "涨跌过滤" in js
    assert "data-filter" in js
    assert "data-range" in js
    assert "openMarketCloudStock" in js
    assert "openStockContext" in js
    assert "data-stock-code" in js
    assert "data-stock-name" in js
    assert "zoomSectorId" in js
    assert "mcZoomBackBtn" in js
    assert "返回全市场" in js
    assert "mc-zoom-back" in css
    assert "pointer-events: auto" in css
    assert "中证500" in js
    assert "sh000905" in core_text
    assert ".market-cloud-menu" in css
    assert ".app-shell.nav-collapsed .market-cloud-menu" in css
    assert 'body[data-page="market_cloud"] .sidebar' in css
    assert ".mc-terminal-bottom" in css
    assert ".mc-filter-bar" in css
    assert ".mc-date-bar" in css
    assert ".mc-breadth-bar" in css
    assert ".mc-home-link" in css
    assert ".mc-header-action" in css
    assert ".mc-sector-panel" in css
    assert ".mc-sector-panel.pinned" in css


def test_latest_stock_quote_preserves_missing_fields_and_source_time(clean_webui_env, monkeypatch):
    """缺失行情字段和源端时点必须保持未知，不能伪装成零或全局更新时间。"""
    core = importlib.import_module("webui.core")
    monkeypatch.setitem(core.market_state, "real_data_cache", {
        "sh600460": {
            "name": "士兰微", "price": "23.10", "change": None,
            "volume": None, "source": "tencent",
            "updated_at": "2026-12-06 09:00:00",
        },
    })
    monkeypatch.setitem(core.market_state, "stocks", [])
    monkeypatch.setitem(core.market_state, "last_update", 1796510917.0)

    quote = core._latest_stock_quote("600460")

    assert quote["available"] is True
    assert quote["price"] == 23.10
    assert quote["change_pct"] is None
    assert quote["volume"] is None
    assert quote["quote_time"] is None
    assert quote["updated_at"] is None
    assert quote["fetched_at"] is None
    assert quote["source"] == "tencent"


def test_latest_stock_quote_rejects_nonpositive_or_nonfinite_price(clean_webui_env, monkeypatch):
    core = importlib.import_module("webui.core")
    monkeypatch.setitem(core.market_state, "real_data_cache", {
        "sh600460": {
            "name": "士兰微", "price": "nan", "change": 0,
            "volume": 0, "source": "tencent",
        },
    })
    monkeypatch.setitem(core.market_state, "stocks", [])

    quote = core._latest_stock_quote("600460")

    assert quote["available"] is False
    assert quote["price"] is None


def test_short_term_loader_reads_verified_local_qfq_without_fetch(clean_webui_env, monkeypatch):
    import pandas as pd

    core = importlib.import_module("webui.core")
    observed = {}

    def fake_get_daily(code, start, end, **kwargs):
        observed.update({"code": code, "start": start, "end": end, **kwargs})
        return pd.DataFrame({
            "timestamps": pd.to_datetime(["2026-12-04", "2026-12-07", "2026-12-08"]),
            "open": [10.0, 10.1, 10.2], "high": [10.2, 10.3, 10.4],
            "low": [9.9, 10.0, 10.1], "close": [10.1, 10.2, 10.3],
            "volume": [1000, 1100, 1200], "amount": [10000, 11000, 12000],
        }), {
            "source": "tencent", "coverage_status": "complete",
            "missing_session_count": 0, "unresolved_ranges": [],
            "adjustment_contract": {
                "source": "tencent", "provider": "tencent_ifzq_qfqday_range",
                "adjustment_mode": "qfq", "basis_reference_status": "known",
                "basis_reference": "front_adjusted_as_of_2026-12-08",
                "_basis_trust": "verified_qfq_contract",
                "parameters": {
                    "adjustment_anchor_date": "2026-12-08",
                    "included_completed_session": "2026-12-08",
                    "verification": "tencent-qfq-range-same-day-raw-anchor-v1",
                },
            },
        }

    monkeypatch.setattr("data_store.market_data_service.get_daily", fake_get_daily)
    bars, source, status = core._load_local_pit_bars_for_short_term("600460", "2026-12-08")

    assert source == "tencent"
    assert status["status"] == "available"
    assert status["verified_contract"] is True
    assert status["data_as_of"] == "2026-12-08"
    assert len(bars) == 3
    assert bars[-1]["close"] == 10.3
    assert observed["allow_fetch"] is False
    assert observed["purpose"] == "current_review"
    assert observed["required_adjustment_mode"] == "qfq"


def test_short_term_loader_keeps_incomplete_qfq_history_unavailable(clean_webui_env, monkeypatch):
    import pandas as pd

    core = importlib.import_module("webui.core")
    monkeypatch.setattr("data_store.market_data_service.get_daily", lambda *a, **k: (
        pd.DataFrame({
            "timestamps": pd.to_datetime(["2026-12-04", "2026-12-07"]),
            "open": [10.0, 10.1], "high": [10.2, 10.3],
            "low": [9.9, 10.0], "close": [10.1, 10.2],
            "volume": [1000, 1100],
        }),
        {"source": "tencent", "coverage_status": "partial", "missing_session_count": 1,
         "adjustment_contract": {"source": "tencent", "adjustment_mode": "qfq",
          "basis_reference_status": "known", "basis_reference": "front_adjusted_as_of_2026-12-07",
          "_basis_trust": "verified_qfq_contract", "parameters": {
              "adjustment_anchor_date": "2026-12-07", "included_completed_session": "2026-12-07"}}},
    ))

    bars, source, status = core._load_local_pit_bars_for_short_term("600460", "2026-12-08")

    assert bars == []
    assert source == "tencent"
    assert status["reason_code"] == "qfq_history_incomplete_or_stale"
