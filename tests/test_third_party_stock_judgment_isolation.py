from pathlib import Path
from types import SimpleNamespace

import pytest


def test_stock_ai_brief_and_news_routes_block_before_outbound_call(monkeypatch):
    from analysis import ai_brief_service

    outbound = []

    def forbidden_urlopen(*args, **kwargs):
        outbound.append((args, kwargs))
        raise AssertionError("third-party judgment attempted an outbound request")

    monkeypatch.setattr(ai_brief_service.urllib.request, "urlopen", forbidden_urlopen)
    cases = [
        (ai_brief_service.generate_stock_ai_brief, ("600460",)),
        (ai_brief_service.classify_stock_news_events, ("600460",)),
        (ai_brief_service.generate_watchlist_daily_digest, (["600460"],)),
    ]
    for function, args in cases:
        with pytest.raises(ai_brief_service.StockResearchAIBlocked):
            function(*args, db_path=Path("unused.sqlite"), config_path=Path("unused.json"))
    assert outbound == []


def test_stock_suite_and_overlay_reject_third_party_judgment_without_call_or_cache(monkeypatch):
    from analysis.analysis_overlay.engine import build_overlay
    from analysis.stock_analysis_suite import StockAnalysisSuite
    from data_store import kv_repo
    from webui.services.stock_suite_service import StockSuiteService

    calls = []
    monkeypatch.setattr(kv_repo, "set_", lambda *args, **kwargs: calls.append(("cache-write", args, kwargs)))
    monkeypatch.setattr(kv_repo, "get", lambda *args, **kwargs: calls.append(("cache-read", args, kwargs)))

    service = StockSuiteService.__new__(StockSuiteService)
    for method_name in ("trigger_ai_interpretation", "start_ai_interpretation", "get_ai_interpretation"):
        result = getattr(service, method_name)("600460")
        assert result["status"] == "disabled"
        assert result["reason"] == "third_party_ai_judgment_disabled"

    suite = StockAnalysisSuite.__new__(StockAnalysisSuite)
    suite.get_full_payload = lambda code: (_ for _ in ()).throw(AssertionError("data fetch before AI block"))
    result = suite.trigger_ai_interpretation("600460")
    assert result["status"] == "disabled"
    overlay = suite.trigger_panel_overlay("600460", llm_caller=lambda prompt: calls.append(("llm", prompt)))
    assert overlay["success"] is False
    assert overlay["overlay"]["reason"] == "third_party_ai_judgment_disabled"

    historical = suite._collect_analysis_overlay("600460")
    assert historical["reviewed"] is False
    assert historical["data_status"] == "unavailable"
    assert historical["reason"].startswith("third_party_ai_judgment_disabled")

    overlay = build_overlay({}, {}, "deep", llm_caller=lambda prompt: calls.append(("overlay-llm", prompt)))
    assert overlay["reviewed"] is False
    assert overlay["reason"] == "third_party_ai_judgment_disabled"
    assert calls == []


def test_desktop_page_has_no_third_party_stock_judgment_buttons_or_fetches():
    source = Path("webui/static/lumo_desktop_app.js").read_text(encoding="utf-8")
    assert "/api/stock-analysis-suite/${encodeURIComponent(t)}/panel-overlay" not in source
    assert "/api/stock-analysis-suite/${encodeURIComponent(t)}/ai" not in source
    assert "suiteAiGenBtn" not in source
    assert "正在调用 DeepSeek" not in source
    assert "t?.ai_interpretation" not in source
    assert "第三方独立判断已停用" in source
