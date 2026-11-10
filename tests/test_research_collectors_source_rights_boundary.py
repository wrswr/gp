"""Regression coverage for previously uncovered W0 research entry points.

These tests use mocked transports only; no provider request is made.
"""
from types import SimpleNamespace


def _decision(allowed=False, reason="SOURCE_RIGHTS_PENDING"):
    return SimpleNamespace(
        allowed=allowed, reason_code=reason, source_id="eastmoney",
        dataset="news", frequency="snapshot", purpose="current_review",
    )


def test_event_analyzer_blocks_unregistered_company_name_lookup(monkeypatch):
    from analysis import event_analyzer

    calls = []
    monkeypatch.setattr(event_analyzer, "check_source_rights", lambda **kwargs: _decision())
    monkeypatch.setattr(event_analyzer.requests, "get", lambda *a, **k: calls.append((a, k)))
    analyzer = event_analyzer.EventAnalyzer("000001")

    analyzer._load_company_name()

    assert analyzer.company_name is None
    assert analyzer.company_name_lookup_status == "blocked"
    assert calls == []


def test_event_analyzer_does_not_score_unverified_injected_news(monkeypatch):
    from analysis import event_analyzer

    monkeypatch.setattr(event_analyzer, "check_source_rights", lambda **kwargs: _decision())
    analyzer = event_analyzer.EventAnalyzer("000001", news_data={
        "announcements": [{"title": "公司重大合同签署"}],
        "news": [{"title": "公司获得重大合同", "source": "公司公告"}],
    })

    result = analyzer.get_comprehensive_analysis(verbose=False)

    assert result["availability"] == "blocked"
    assert result["reason_code"] == "NEWS_PROVENANCE_OR_RIGHTS_UNVERIFIED"
    assert result["summary"]["total_positive_events"] == 0
    assert result["summary"]["total_negative_events"] == 0


def test_professional_analyzer_does_not_use_estimated_fundamentals_when_blocked(monkeypatch):
    from analysis import professional_stock_analyzer

    calls = []
    monkeypatch.setattr(
        professional_stock_analyzer, "check_source_rights",
        lambda **kwargs: _decision(False, "SOURCE_RIGHTS_PENDING"),
    )
    analyzer = professional_stock_analyzer.ProfessionalStockAnalyzer()
    monkeypatch.setattr(analyzer.session, "get", lambda *a, **k: calls.append((a, k)))

    result = analyzer.fetch_real_financial_data("600519")

    assert result["availability"] == "blocked"
    assert result["pe_ttm"] is None
    assert result["pb"] is None
    assert calls == []


def test_professional_analyzer_returns_blocked_instead_of_neutral_recommendation(monkeypatch):
    from analysis import professional_stock_analyzer

    monkeypatch.setattr(
        professional_stock_analyzer, "check_source_rights",
        lambda **kwargs: _decision(False, "SOURCE_RIGHTS_PENDING"),
    )
    analyzer = professional_stock_analyzer.ProfessionalStockAnalyzer()

    result = analyzer.generate_professional_analysis(
        "000123", "", "", [],
    )

    assert result["availability"] == "blocked"
    assert result["blocked_inputs"]
    assert result["recommendation"]["action"] == "不可分析"
    assert result["recommendation"]["confidence"] is None


def test_optimized_discovery_preflights_all_sources_before_fanout(tmp_path, monkeypatch):
    from analysis import optimized_opportunity_discovery

    monkeypatch.setattr(
        optimized_opportunity_discovery, "check_source_rights",
        lambda **kwargs: _decision(False, "SOURCE_RIGHTS_PENDING"),
    )
    analyzer = optimized_opportunity_discovery.OptimizedOpportunityDiscovery(
        output_dir=str(tmp_path)
    )
    called = []
    monkeypatch.setattr(analyzer, "_collect_multi_source_data", lambda limit: called.append(limit))

    result = analyzer.discover_opportunities(generate_report=False)

    assert result["availability"] == "blocked"
    assert result["stats"]["total_requests"] == 0
    assert called == []


def test_optimized_discovery_session_checks_direct_provider_call(tmp_path, monkeypatch):
    from analysis import optimized_opportunity_discovery

    monkeypatch.setattr(
        optimized_opportunity_discovery, "check_source_rights",
        lambda **kwargs: _decision(False, "SOURCE_RIGHTS_PENDING"),
    )
    analyzer = optimized_opportunity_discovery.OptimizedOpportunityDiscovery(
        output_dir=str(tmp_path)
    )
    called = []
    monkeypatch.setattr(analyzer.session._session, "get", lambda *a, **k: called.append((a, k)))

    try:
        analyzer.session.get("https://so.eastmoney.com/web/s")
    except PermissionError as exc:
        assert str(exc) == "SOURCE_RIGHTS_PENDING"
    else:
        raise AssertionError("pending provider must be denied")
    assert called == []
