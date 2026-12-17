"""Synthetic independent quote/roster contracts; no production data or acquisition."""
import socket

import pytest

from data_store import local_market_scan as scan, official_calendar
from data_store.eod_snapshot import sha256_json

DAY = "20261110"
RECEIVED = "2026-11-10T07:59:00+00:00"
FROZEN = "2026-11-10T08:00:00+00:00"


def codes(n):
    return ([f"{600000 + i:06d}.SH" for i in range(1500)]
            + [f"{i + 1:06d}.SZ" for i in range(1500)])[:n]


def quotes(n=1, change=None):
    rows = [{"ts_code": code, "trade_date": DAY, "open": 10, "high": 11, "low": 9,
             "close": 10, "pct_chg": 0, "source_id": "fixture",
             "source_contract_id": "fixture-raw-v1", "provider_received_at": RECEIVED,
             "adjustment_contract": {"adjustment_mode": "raw", "basis_reference_status": "known",
                                     "basis_reference": "unadjusted"}} for code in codes(n)]
    if change:
        rows[0].update(change)
    m = {"status": "ready", "schema_version": "market-wide-raw-snapshot-v1",
         "scope": "shenzhen_shanghai_mainboard_traded", "session_status": "completed", "trade_date": DAY,
         "source_id": "fixture", "source_contract_id": "fixture-raw-v1",
         "permission_status": "verified", "received_at": RECEIVED, "frozen_at": FROZEN,
         "rows": rows, "rows_sha256": sha256_json(rows)}
    m["snapshot_id"] = scan.quote_snapshot_identity(m)
    return m


def roster(n=1):
    rows = [{"ts_code": code, "name": "测试股票", "status": "verified_non_st",
             "identity_as_of": DAY} for code in codes(n)]
    m = {"status": "ready", "complete": True, "target_universe": "shenzhen_shanghai_mainboard_non_st",
         "trade_date": DAY, "source": "independent-fixture", "source_version": "fixture-v1",
         "evidence_kind": "independent_exchange_roster", "received_at": RECEIVED,
         "frozen_at": RECEIVED, "evidence_sha256": "a" * 64, "identity_snapshot_id": "d" * 64,
         "expected_roster": rows, "roster_sha256": sha256_json(rows)}
    m["snapshot_id"] = scan.roster_snapshot_identity(m)
    return m


@pytest.fixture
def deny_outbound(monkeypatch):
    calls = []
    def denied(*args, **kwargs):
        calls.append("outbound")
        raise AssertionError("outbound forbidden")
    import requests
    import data_store.data_acquisition_adapter as acquisition
    original = socket.socket.connect
    def connect(sock, address):
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return original(sock, address)  # Windows asyncio wakeup
        return denied()
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(requests.sessions.Session, "request", denied)
    monkeypatch.setattr(acquisition, "acquire_dataset", denied)
    return calls


def test_no_market_wide_producer_is_not_selected_51_or_mutable_cache(deny_outbound):
    result = scan.read_local_market_scan_snapshot(DAY, FROZEN)
    assert result["error"] == "independent_local_market_wide_snapshot_not_published"
    assert result["universe_coverage"]["reason_code"] == "independent_local_target_roster_not_published"
    assert result["stocks"] == [] and not deny_outbound


@pytest.mark.parametrize("change", [
    {"provider_received_at": "2026-11-10T08:00:00.000001+00:00"},
    {"trade_date": "20261109"}, {"ts_code": "600000.SZ"},
    {"adjustment_contract": None}, {"high": 8},
])
def test_bad_quote_rejected(monkeypatch, deny_outbound, change):
    monkeypatch.setattr(scan, "read_local_market_wide_quotes", lambda *_: quotes(change=change))
    monkeypatch.setattr(scan, "read_local_target_roster", lambda *_: roster())
    result = scan.read_local_market_scan_snapshot(DAY, FROZEN)
    assert result["error"] and not result["stocks"] and not deny_outbound


@pytest.mark.parametrize("change", [
    {"received_at": "2026-11-10T08:00:00.000001+00:00"},
    {"trade_date": "20261109"}, {"evidence_kind": "quote_response"},
    {"roster_sha256": "0" * 64},
])
def test_roster_late_wrong_day_or_not_independent_rejected(monkeypatch, deny_outbound, change):
    monkeypatch.setattr(scan, "read_local_market_wide_quotes", lambda *_: quotes())
    changed = {**roster(), **change}
    changed["snapshot_id"] = scan.roster_snapshot_identity(changed)
    monkeypatch.setattr(scan, "read_local_target_roster", lambda *_: changed)
    result = scan.read_local_market_scan_snapshot(DAY, FROZEN)
    assert result["universe_coverage"]["status"] != "ready" and not deny_outbound


@pytest.mark.parametrize("change", [
    {"trade_date": "20261109"}, {"frozen_at": "2026-11-10T08:00:00.000001+00:00"},
    {"permission_status": "unknown"}, {"session_status": "provisional"},
    {"rows_sha256": "0" * 64},
])
def test_quote_manifest_contract_rejected(monkeypatch, deny_outbound, change):
    changed = {**quotes(), **change}
    changed["snapshot_id"] = scan.quote_snapshot_identity(changed)
    monkeypatch.setattr(scan, "read_local_market_wide_quotes", lambda *_: changed)
    result = scan.read_local_market_scan_snapshot(DAY, FROZEN)
    assert result["error"] and not result["stocks"] and not deny_outbound


def test_duplicate_quote_rejected(monkeypatch, deny_outbound):
    changed = quotes()
    changed["rows"].append(dict(changed["rows"][0]))
    changed["rows_sha256"] = sha256_json(changed["rows"])
    changed["snapshot_id"] = scan.quote_snapshot_identity(changed)
    monkeypatch.setattr(scan, "read_local_market_wide_quotes", lambda *_: changed)
    assert scan.read_local_market_scan_snapshot(DAY, FROZEN)["error"]
    assert not deny_outbound


def test_zero_change_is_preserved_in_screen(monkeypatch, deny_outbound):
    from webui.services.stock_screener_service import screen
    monkeypatch.setattr(scan, "read_local_market_wide_quotes", lambda *_: quotes())
    monkeypatch.setattr(scan, "read_local_target_roster", lambda *_: roster())
    data = scan.read_local_market_scan_snapshot(DAY, FROZEN)
    result = screen({"sort": "change_pct"}, market_rows_fn=lambda: data["stocks"],
                    flow_window_fn=lambda _: [], radar_rows_fn=lambda: [])
    assert result["stocks"][0]["change_pct"] == 0
    assert not deny_outbound


@pytest.mark.parametrize("manual", [True, False])
@pytest.mark.parametrize("roster_available", [True, False])
def test_real_scan_entry_uses_independent_local_inputs(
        monkeypatch, deny_outbound, manual, roster_available):
    import webui.core as core
    monkeypatch.setattr(scan, "read_local_market_wide_quotes", lambda *_: quotes(3000))
    if roster_available:
        monkeypatch.setattr(scan, "read_local_target_roster", lambda *_: roster(3000))
    monkeypatch.setattr(official_calendar, "latest_completed_session", lambda *_: "2026-11-10")
    monkeypatch.setattr(core.JOB_SERVICE, "list_recent", lambda *_: [])
    monkeypatch.setattr(core.WATCHLIST_SERVICE, "list_items", lambda: [{"code": "600460", "name": "测试股票"}])
    monkeypatch.setattr(core.ANALYSIS_JOB_PARSER, "batch_params", lambda p: (dict(p), None))
    def forbidden(*args, **kwargs):
        deny_outbound.append("cloud")
        raise AssertionError("online cloud forbidden")
    monkeypatch.setattr(core, "_market_cloud_payload", forbidden)
    captured = {}
    def start(kind, params, runner):
        captured.update(params)
        return {"id": "fixture"}
    monkeypatch.setattr(core.JOB_SERVICE, "start", start)
    monkeypatch.setattr(core.JOB_SERVICE, "get", lambda *_: {"id": "fixture"})
    assert core.start_stock_push_scan(manual=manual)["success"]
    state = captured["market_scan"]
    assert state["observation_cutoff_at"] == FROZEN
    assert state["local_snapshot_id"]
    assert state["status"] == ("complete" if roster_available else "coverage_unverified")
    assert bool(captured["market_screen_codes"]) is roster_available
    assert not deny_outbound


def test_real_threshold_rejects_51_even_with_roster(monkeypatch, deny_outbound):
    import webui.core as core
    monkeypatch.setattr(scan, "read_local_market_wide_quotes", lambda *_: quotes(51))
    monkeypatch.setattr(scan, "read_local_target_roster", lambda *_: roster(51))
    monkeypatch.setattr(official_calendar, "latest_completed_session", lambda *_: "2026-11-10")
    monkeypatch.setattr(core.JOB_SERVICE, "list_recent", lambda *_: [])
    monkeypatch.setattr(core.WATCHLIST_SERVICE, "list_items", lambda: [{"code": "600460", "name": "测试股票"}])
    monkeypatch.setattr(core.ANALYSIS_JOB_PARSER, "batch_params", lambda p: (dict(p), None))
    captured = {}
    monkeypatch.setattr(core.JOB_SERVICE, "start", lambda kind, params, runner: captured.update(params) or {"id": "fixture"})
    monkeypatch.setattr(core.JOB_SERVICE, "get", lambda *_: {"id": "fixture"})
    assert core.start_stock_push_scan()["success"]
    assert captured["market_scan"]["reason_code"] == "market_snapshot_coverage_below_threshold"
    assert captured["market_screen_codes"] == [] and not deny_outbound


def test_real_screener_route_blocks_without_roster(monkeypatch, deny_outbound, tmp_path):
    from robyn.testing import TestClient
    import webui.robyn_app as app
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    monkeypatch.setattr(scan, "read_local_market_wide_quotes", lambda *_: quotes(3000))
    monkeypatch.setattr(official_calendar, "latest_completed_session", lambda *_: "2026-11-10")
    class Auth:
        def user_for_token(self, token):
            return {"id": "fixture", "username": "fixture"}
    monkeypatch.setattr(app, "_C6_AUTH_SERVICE", Auth())
    with TestClient(app.app) as client:
        response = client.post("/api/screener/run",
                               json_data={"market": {"exclude_st": True}, "persist_candidate_query": True},
                               headers={"Authorization": "Bearer " + "A" * 54})
    assert response.status_code == 409, response.text
    assert response.json()["error"] == "target_universe_coverage_unverified"
    assert not deny_outbound
