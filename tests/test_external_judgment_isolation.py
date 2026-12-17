"""Offline boundary audit. Roster copied from job 10249af1edac, not generated.

All injected judgments and fact records are synthetic. No external provider is called.
"""
import copy
import hashlib
import json
import socket
import sqlite3
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest


CODES = """601800 002466 601012 600703 000650 000538 000591 601865 600292
600744 003035 600171 600438 601375 600963 601066 000812 600199 600793
002647 600655 000158 002584 002177 000792 000155 002475 600031 002176
600418 600839 600460 600121 002312 600105 002865 002185 603803 002263
600310 601669 600699 601838 600559 600576 002891 605277 600596 002163
601600 600360""".split()
ROSTER_SHA = "6a3281fbbc1f23bdd3aec1ed64335e1625737c4137aaee2ac0cfa844f9ef81b4"
MARKER = "LEGACY_EXTERNAL_JUDGMENT_CANARY_8721"


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    root = tmp_path.resolve()
    for key, value in {
        "LUMO_OFFLINE_MODE": "1", "KRONOS_DISABLE_TORCH": "1",
        "KRONOS_USER_DIR": str(root / "user"), "KRONOS_SQLITE_PATH": str(root / "data.sqlite"),
        "KRONOS_DATA_DIR": str(root), "KRONOS_RESULTS_DIR": str(root / "results"),
        "LUMO_KG_RESEARCH_ROOT": str(root / "kg"),
        "LUMO_KG_RESEARCH_ALLOWED_ROOT": str(root),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("LUMO_KG_CANDIDATE_MODEL_SNAPSHOT_ID", raising=False)
    attempts = []

    def forbidden(kind):
        def call(*args, **kwargs):
            attempts.append(kind)
            raise AssertionError(f"forbidden offline operation: {kind}")
        return call

    connect = socket.socket.connect
    def guarded_connect(sock, address):
        # asyncio's Windows self-pipe can use loopback sockets.
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return connect(sock, address)
        return forbidden("socket.connect")()
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    connect_ex = socket.socket.connect_ex
    def guarded_connect_ex(sock, address):
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return connect_ex(sock, address)
        return forbidden("socket.connect_ex")()
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    getaddrinfo = socket.getaddrinfo
    def guarded_dns(host, *args, **kwargs):
        if host not in (None, "localhost", "127.0.0.1", "::1"):
            return forbidden("socket.getaddrinfo")()
        return getaddrinfo(host, *args, **kwargs)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_dns)
    import requests
    monkeypatch.setattr(requests.sessions.Session, "request", forbidden("requests"))
    import httpx
    monkeypatch.setattr(httpx.Client, "send", forbidden("httpx"))
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden("httpx_async"))
    original_sqlite = sqlite3.connect
    def guarded_sqlite(database, *args, **kwargs):
        name = str(database)
        if name != ":memory:":
            if name.startswith("file:"):
                name = unquote(urlsplit(name).path)
                if len(name) > 2 and name[0] == "/" and name[2] == ":":
                    name = name[1:]
            path = Path(name).resolve()
            if not path.is_relative_to(root):
                return forbidden("sqlite_outside_isolation")()
        return original_sqlite(database, *args, **kwargs)
    monkeypatch.setattr(sqlite3, "connect", guarded_sqlite)
    import webui.core as core
    monkeypatch.setattr(core, "RESULTS_DIR", root / "results")
    monkeypatch.setattr(core.WATCHLIST_SERVICE, "quotes", forbidden("watchlist.quotes"))
    from analysis.llm_service import LLMAnalyzer
    for method in ("interpret_stock_markdown", "analyze_stock", "analyze_stock_multi_model", "_call_provider_raw"):
        monkeypatch.setattr(LLMAnalyzer, method, forbidden("llm." + method))
    import data_store.market_data_service as market
    monkeypatch.setattr(market, "acquire_dataset", forbidden("market.acquire_dataset"))
    monkeypatch.setattr(core, "_update_job", lambda *a, **kw: None)
    monkeypatch.setattr(core, "_append_job_log", lambda *a, **kw: None)
    yield core, attempts
    assert not attempts, f"forbidden operations (including swallowed errors): {attempts}"


def test_roster_provenance():
    assert len(CODES) == len(set(CODES)) == 51
    assert hashlib.sha256("\n".join(CODES).encode()).hexdigest() == ROSTER_SHA
    assert {"600460", "600576"} <= set(CODES)


@pytest.mark.parametrize("codes", [["600460"], ["600576"], CODES], ids=["600460", "600576", "job51"])
def test_real_batch_entry_local_only(isolated, monkeypatch, codes):
    core, attempts = isolated
    updates = []
    monkeypatch.setattr(core, "_update_job", lambda *a, **kw: updates.append(kw))
    monkeypatch.setattr(core.JOB_SERVICE, "get", lambda *a: {"type": "batch_analysis"})
    params = {"stock_codes": list(codes), "stock_names": {}, "data_types": ["comprehensive"],
              "filter_strategy": "balanced", "skip_scoring": False, "max_concurrent": 2,
              "collection_timeout": 10, "scoring_timeout": 30,
              "update_recommendations": False, "save_prediction_history": False}
    core._run_batch_analysis_job("offline-isolation-fixture", params)
    terminal = updates[-1]
    assert terminal["status"] == "finished", terminal
    stocks = terminal["result"]["stocks"]
    assert {s["code"] for s in stocks} == set(codes)
    assert len(stocks) == len(codes)
    # Replay the exact same local result with legacy fields injected. No
    # rescoring, rewriting or live source is permitted on presentation reads.
    job = {"id": "offline-fixture", "type": "batch_analysis", "params": {},
           "result": copy.deepcopy(terminal["result"])}
    poisoned = copy.deepcopy(job)
    for stock in poisoned["result"]["stocks"]:
        stock["llm_analysis"] = {"summary": MARKER}
        stock["llm_predicted_kline"] = {"direction": MARKER}
    monkeypatch.setattr(core.JOB_SERVICE, "snapshot", lambda *a, **kw: copy.deepcopy(job))
    baseline = core._get_job_snapshot("offline-fixture")
    monkeypatch.setattr(core.JOB_SERVICE, "snapshot", lambda *a, **kw: copy.deepcopy(poisoned))
    assert core._get_job_snapshot("offline-fixture") == baseline
    assert MARKER not in json.dumps(baseline, ensure_ascii=False, default=str)
    if len(codes) == 51:
        rows = [{"code": s["code"], "processing": s.get("processing_status"),
                 "risk": s.get("risk"), "eligible": (s.get("admission") or {}).get("eligible"),
                 "forecast": (s.get("daily_forecast") or {}).get("data_status"),
                 "candidate": (s.get("candidate_diagnostics") or {}).get("status")}
                for s in baseline["result"]["stocks"]]
        print("AUDIT_JSON=" + json.dumps(rows, ensure_ascii=True, default=str))
    assert not attempts


def test_blocked_direction_and_report_cache(isolated):
    core, _ = isolated
    from analysis import ai_brief_service as brief
    from scripts.opportunity_report_generator import OpportunityReportGenerator
    from scripts.html_report_generator import LumoHTMLReportGenerator
    for code in ("600460", "600576"):
        for call in (lambda: brief.generate_stock_ai_brief(code, force=True),
                     lambda: brief.classify_stock_news_events(code, force=True),
                     lambda: brief.generate_watchlist_daily_digest([code], force=True)):
            with pytest.raises(brief.StockResearchAIBlocked):
                call()
    poisoned = {"code": "600460", "name": "本地事实", "llm_analysis": {"summary": MARKER},
                "llm_predicted_kline": {"direction": MARKER}, "ai_brief": MARKER}
    before = copy.deepcopy(poisoned)
    report = object.__new__(OpportunityReportGenerator)
    assert MARKER not in report._build_ai_brief_for_table(poisoned)
    assert MARKER not in report._build_ai_analysis_for_card(poisoned)
    assert MARKER not in report._generate_llm_analysis_section([poisoned])
    html = object.__new__(LumoHTMLReportGenerator)
    assert MARKER not in html._generate_llm_analysis_section(poisoned["llm_analysis"], poisoned["llm_predicted_kline"])
    assert poisoned == before


def test_direct_routes_and_legacy_cli_are_blocked(isolated, monkeypatch):
    from types import SimpleNamespace
    core, _ = isolated
    import webui.robyn_app as app
    from scripts.run_opportunity_discovery import OpportunityDiscovery
    monkeypatch.setattr(app, "_request_json", lambda *a: {"code": "600576", "force": True})
    monkeypatch.setattr(app, "_json_response", lambda body, **kw: (body, kw.get("status_code", 200)))
    monkeypatch.setattr(core.WATCHLIST_SERVICE, "list_items", lambda: [{"code": "600576"}])
    routes = (app.post_ai_brief_analyze_api, app.post_ai_news_events_api,
              app.get_ai_watchlist_digest_api, app.post_ai_watchlist_digest_refresh_api)
    request = SimpleNamespace(headers={}, ip_addr="127.0.0.1")
    for route in routes:
        body, status = route(request)
        assert status == 410 and body["reason"] == "third_party_ai_judgment_disabled"
    class ForbiddenAnalyzer:
        def __getattr__(self, name):
            raise AssertionError("legacy CLI accessed analyzer")
    assert OpportunityDiscovery._process_single_llm_task(None, ForbiddenAnalyzer(), {"stock_code": "600576"}) is False
    root = Path(__file__).resolve().parents[1]
    template = (root / "webui/templates/stock_analysis_home.html").read_text(encoding="utf-8")
    assert "/api/ai-brief/" not in template
    assert "/api/quick-review-llm" not in template  # no automatic formatting request


def test_formatter_route_uses_only_completed_server_snapshot(isolated, monkeypatch):
    from types import SimpleNamespace
    core, _ = isolated
    import webui.robyn_app as app
    stock = {"code": "600460", "name": "士兰微", "risk": 42}
    body = {"job_id": "fixture", "code": "600460", "stock": {**stock, "risk": MARKER}}
    monkeypatch.setattr(app, "_request_json", lambda *a: body)
    monkeypatch.setattr(app, "_json_response", lambda data, **kw: (data, kw.get("status_code", 200)))
    job = {"type": "batch_analysis", "status": "finished", "result": {"stocks": [stock]}}
    monkeypatch.setattr(core, "_get_job_snapshot", lambda *a: copy.deepcopy(job))
    calls = []
    monkeypatch.setattr(app.QUICK_REVIEW_LLM_SERVICE, "start", lambda value, **kw: calls.append(value) or {"ok": True})
    request = SimpleNamespace(headers={}, ip_addr="127.0.0.1")
    assert app.start_quick_review_llm(request) == ({"ok": True}, 200)
    assert calls == [stock]
    body.pop("job_id")
    assert app.start_quick_review_llm(request)[1] == 400
    body["job_id"] = "fixture"
    job["status"] = "running"
    assert app.start_quick_review_llm(request)[1] == 404
    job["status"] = "finished"
    job["result"]["stocks"].append(copy.deepcopy(stock))
    assert app.start_quick_review_llm(request)[1] == 400
    assert len(calls) == 1


def test_fact_formatting_is_local_and_cannot_change_decision(isolated):
    from webui.services.quick_review_llm_service import _make_facts, _validate_output, QuickReviewLLMService
    stock = {"code": "600460", "name": "士兰微", "risk": 65, "risk_band": "中",
             "admission": {"eligible": False, "label": "未通过"},
             "short_term_data_driven": {"action_summary": {"label": "观察"}},
             "evidence": {"as_of": "2026-12-14"}}
    before = copy.deepcopy(stock)
    facts = _make_facts(stock)
    fact = next(f for f in facts if f.get("kind") == "snapshot" and f.get("text"))
    claims, error = _validate_output({"items": [{"template_id": "fact_record", "fact_ids": [fact["id"]],
                                                "tag": "observation"}]}, facts)
    assert claims and error is None
    for bad in ({"items": [{"template_id": "fact_record", "fact_ids": ["F99"], "tag": "observation"}]},
                {"items": [{"template_id": "fact_record", "fact_ids": [fact["id"]],
                            "tag": "observation", "text": MARKER}]}):
        rejected, error = _validate_output(bad, facts)
        assert not rejected and error
    fallback = QuickReviewLLMService._local_fallback(facts, reason="invalid fixture")
    assert fallback["fallback"] and MARKER not in json.dumps(fallback, ensure_ascii=False)
    assert stock == before


def test_real_local_scoring_ignores_external_judgment_fields(isolated):
    # Synthetic prices exercise real technical calculations and risk context.
    # This is not evidence that either real stock had a tradable signal.
    import numpy as np
    import pandas as pd
    from analysis.opportunity_scorer import OpportunityScorer
    from analysis.review_context import build_review_context

    days = pd.bdate_range(end="2020-01-02", periods=260)
    close = np.linspace(10, 15, len(days)) + np.sin(np.arange(len(days)) / 5) * .15
    bars = pd.DataFrame({"timestamps": days, "date": days, "open": close * .999,
                         "high": close * 1.01, "low": close * .99, "close": close,
                         "volume": 1000000., "amount": 12000000.})
    kwargs = {"historical_data": bars, "local_snapshot_only": True, "allow_market_fetch": False,
              "market_observation_cutoff_at": "2020-01-02T09:00:00Z",
              "market_observation_trade_date": "2020-01-02"}
    scorer = OpportunityScorer()
    base = scorer.calculate_comprehensive_score("600460", **kwargs)
    dirty = scorer.calculate_comprehensive_score("600460", **kwargs,
        global_hot_news=[{"llm_analysis": MARKER, "direction": "up"}],
        news_data={"news": [{"title": MARKER, "sentiment": "positive"}]})
    for key in ("technical", "momentum", "volume_health", "quantitative", "events"):
        assert base["scores"].get(key) == dirty["scores"].get(key)
    assert base["scores"].get("technical") is not None
    context = build_review_context(base)
    other = build_review_context(dirty)
    for key in ("risk", "risk_band", "risk_factors", "short_heat"):
        assert context.get(key) == other.get(key)
    assert context.get("risk") is not None


def test_job_and_prediction_history_do_not_replay_external_fields(isolated, monkeypatch):
    core, _ = isolated
    from tests.test_review_admission import candidate
    from webui.services.stock_push_service import assess_review_admission
    from webui.services.stock_review_presentation import review_display_copy

    # Synthetic positive control for the existing admission contract. It is not
    # evidence of a real candidate or of historical model validation.
    stock = candidate()
    stock["risk"] = 40
    stock["daily_forecast"] = {"model_ref": {"model_id": "zero-return-b0-v1"},
                               "horizon_results": [{"status": "produced"}]}
    stock["local_research"] = {"model": "Kronos", "status": "research_only"}
    original = {"id": "fixture", "type": "batch_analysis", "params": {},
                "result": {"stocks": [stock]}}
    poisoned = copy.deepcopy(original)
    target = poisoned["result"]["stocks"][0]
    for field in ("llm_analysis", "llm_predicted_kline", "ai_brief", "ai_news_events"):
        target[field] = {"summary": MARKER}
        target["daily_forecast"][field] = {"direction": MARKER}
        target["candidate_diagnostics"][field] = {"direction": MARKER}
    frozen = copy.deepcopy(poisoned)
    monkeypatch.setattr(core.JOB_SERVICE, "snapshot", lambda *a, **kw: copy.deepcopy(original))
    baseline = core._get_job_snapshot("fixture")
    monkeypatch.setattr(core.JOB_SERVICE, "snapshot", lambda *a, **kw: copy.deepcopy(poisoned))
    actual = core._get_job_snapshot("fixture")
    assert actual == baseline
    assert MARKER not in json.dumps(actual, ensure_ascii=False)
    assert actual["result"]["stocks"][0]["local_research"]["model"] == "Kronos"
    assert assess_review_admission(stock, review_mode="batch")["eligible"]
    assert assess_review_admission(review_display_copy(target), review_mode="batch") == assess_review_admission(stock, review_mode="batch")
    assert poisoned == frozen  # The stored historical object was not changed.

    import webui.robyn_app as app
    monkeypatch.setattr(app, "_json_response", lambda payload, **kw: payload)
    monkeypatch.setattr(app, "_path_param", lambda *a: "fixture")
    monkeypatch.setattr(core.PREDICTION_HISTORY_SERVICE, "get", lambda *a: copy.deepcopy(poisoned))
    monkeypatch.setattr(core.STOCK_FEEDBACK_SERVICE, "decorate_history", lambda rows: rows)
    response = app.get_prediction_history_detail(None, "fixture")
    assert MARKER not in json.dumps(response, ensure_ascii=False)
    assert response["item"]["result"]["stocks"][0]["risk"] == 40
    assert poisoned == frozen


@pytest.mark.parametrize("reply", ["valid", "invalid", "exception"])
def test_explicit_fact_formatter_validates_and_rechecks_cache(isolated, monkeypatch, reply):
    from webui.services.quick_review_llm_service import QuickReviewLLMService, _make_facts
    import analysis.llm_service as llm

    stock = {"code": "600576", "name": "祥源文旅", "risk": 40, "risk_band": "中",
             "admission": {"eligible": False, "label": "未通过"}}
    before = copy.deepcopy(stock)
    facts = _make_facts(stock)
    chosen = facts[0]["id"]
    calls = []
    class FakeAnalyzer:
        def interpret_stock_markdown(self, *a, **kw):
            calls.append("synthetic")
            if reply == "exception":
                raise RuntimeError(MARKER)
            item = {"template_id": "fact_record", "fact_ids": [chosen], "tag": "observation"}
            if reply == "invalid":
                item["text"] = MARKER
            return True, json.dumps({"items": [item]}), 1
    monkeypatch.setattr(llm, "LLMAnalyzer", FakeAnalyzer)
    service = QuickReviewLLMService()
    monkeypatch.setattr(service, "_model_name", lambda: "fixture")
    monkeypatch.setattr(service, "_json_mode_is_verified", lambda *a: False)
    service._jobs["fixture"] = {"job_id": "fixture", "status": "running", "model": "fixture",
        "facts": facts, "_facts_sha256": service._facts_digest(facts)}
    service._run("fixture", "synthetic prompt", facts, "fixture")
    public = service.get("fixture")
    assert calls == ["synthetic"]
    assert MARKER not in json.dumps(public, ensure_ascii=False)
    assert bool(public["result"].get("fallback")) == (reply != "valid")
    assert stock == before

    # A poisoned cached result is never replayed, even if its status is ready.
    service._jobs["fixture"]["result"] = {"claims": [{"text": MARKER}], "generated_at": MARKER,
                                           "token_usage": MARKER}
    assert MARKER not in json.dumps(service.get("fixture"), ensure_ascii=False)
    service._jobs["fixture"]["_validated_selection"] = {"items": [{"text": MARKER}]}
    assert MARKER not in json.dumps(service.get("fixture"), ensure_ascii=False)
    service._jobs["fixture"]["facts"] = [{"id": "F01", "text": MARKER}]
    assert service.get("fixture")["result"]["facts"] == []
