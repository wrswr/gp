from analysis.review_context import build_review_context
from analysis.news_date_utils import extract_sina_article_date
from analysis.review_evidence import build_review_evidence


def _allow_news_rights_for_fixture(monkeypatch):
    from types import SimpleNamespace
    from data_store import source_rights_gate

    monkeypatch.setattr(
        source_rights_gate,
        "check_source_rights",
        lambda source_id, dataset, purpose, **kwargs: SimpleNamespace(
            allowed=True, reason_code="SOURCE_RIGHTS_APPROVED", source_id=source_id,
            dataset=dataset, frequency=kwargs.get("frequency"), purpose=purpose,
        ),
    )


def test_sina_numeric_article_ids_are_not_publication_dates():
    assert extract_sina_article_date(
        "https://cj.sina.cn/articles/view/1644983660/620c756c02001whz6"
    ) == ""
    assert extract_sina_article_date(
        "https://finance.sina.com.cn/stock/news/2026-10-14/doc-example.shtml"
    ) == "2026-10-14"
    assert extract_sina_article_date(
        "https://finance.sina.com.cn/stock/news/2026-19-50/doc-example.shtml"
    ) == ""


def test_missing_market_pulse_does_not_invent_regime():
    data = {"stock_code": "002617", "scores": {}, "details": {}}
    omitted = build_review_context(data)
    unknown = build_review_context(data, {"level": "unknown", "indices": []})
    assert omitted["market_regime"] == "unknown"
    assert unknown["market_regime"] == "unknown"
    assert omitted["market_regime_label"] == "未知"
    assert not omitted["market_cycle_detail"]
    supplied = build_review_context(data, {"level": "caution", "reasons": ["指数偏弱"]})
    assert supplied["market_regime"] == "caution"
    assert any(f["name"] == "市场周期偏谨慎" for f in supplied["risk_factors"])


def test_evidence_keeps_source_and_original_but_rejects_invalid_date():
    evidence = build_review_evidence("002617", collected={"related_news_snapshot": {"items": [{
        "code": "002617", "tier": "direct", "title": "002617 disclosure",
        "source": "fixture", "url": "https://example.test/a1",
        "published_at": "1644-98-36", "source_excerpt": "fixture original text",
        "relation_reason": "announcement:code",
    }]}}, as_of="2026-12-15")
    item = evidence["items"][0]
    assert item["date"] == "1644-98-36"
    assert item["source"] == "fixture"
    assert not item["counted"]
    assert item["exclusion_reasons"]


def test_news_facade_reuses_same_bundle_without_repeated_acquisition(monkeypatch):
    from analysis.news_sentiment_collector import NewsSentimentCollector
    calls = []
    def acquire(dataset, request):
        calls.append((dataset, request["code"]))
        return {"status": "ready", "captured_at": "2026-12-15T10:00:00+08:00",
                "records": [{"event_type": "announcement", "title": "002617 disclosure",
                             "source": "fixture", "published_at": "2026-12-15"}],
                "providers": [{"source_id": "fixture", "status": "ready"}]}
    monkeypatch.setattr("data_store.market_data_service.acquire_dataset", acquire)
    collector = NewsSentimentCollector("002617")
    first = collector.get_comprehensive_news()
    second = collector.get_comprehensive_news()
    assert calls == [("stock_related_news", "002617")]
    assert first["announcements"][0]["source"] == "fixture"
    assert second["acquisition_status"] == "ready"


def test_news_empty_and_source_failure_remain_distinct(monkeypatch):
    from analysis.news_sentiment_collector import NewsSentimentCollector
    for status in ("empty", "unavailable", "blocked_source_rights"):
        monkeypatch.setattr("data_store.market_data_service.acquire_dataset",
                            lambda *a, status=status, **k: {"status": status, "records": [],
                            "providers": [{"source_id": "fixture", "status": status}]})
        result = NewsSentimentCollector("002617").get_comprehensive_news()
        assert result["announcements"] == [] and result["news"] == []
        assert result["acquisition_status"] == status
        assert result["source_status"][0]["status"] == status


def test_evidence_does_not_count_unverified_or_missing_facts():
    evidence = build_review_evidence("002617", collected={"related_news_snapshot": {"items": [{
        "code": "002617", "tier": "direct", "title": "002617 unverified claim",
        "source": "fixture", "url": "https://example.test/a1",
        "published_at": "2026-12-15", "relation_reason": "code",
    }]}}, as_of="2026-12-15")
    assert evidence["valid_count"] == 0
    assert not evidence["recommendation_eligible"]
    assert not evidence["items"][0]["counted"]


def test_news_facade_preserves_blocked_provider_diagnostics(monkeypatch):
    from analysis.news_sentiment_collector import NewsSentimentCollector
    calls = []
    def blocked(*args, **kwargs):
        calls.append(args[0])
        return {"status": "blocked_source_rights", "records": [],
                "providers": [{"source_id": "fixture", "status": "blocked_source_rights"}]}
    monkeypatch.setattr("data_store.market_data_service.acquire_dataset", blocked)
    result = NewsSentimentCollector("002617").get_comprehensive_news()
    assert calls == ["stock_related_news"]
    assert result["acquisition_status"] == "blocked_source_rights"
    assert result["source_status"][0]["status"] == "blocked_source_rights"


def test_async_compatibility_facade_rejects_invalid_payload_and_preserves_valid_empty():
    from analysis.async_data_collector import AsyncDataCollector
    class Collector:
        def __init__(self, value):
            self.value = value
        def get_comprehensive_news(self, verbose=False):
            return self.value
    assert AsyncDataCollector._get_news_sentiment_sync(Collector({"news": []})) is None
    valid = {"news": [], "announcements": [], "acquisition_status": "empty"}
    assert AsyncDataCollector._get_news_sentiment_sync(Collector(valid)) == valid


def test_news_collector_empty_fallback_path_is_safe_when_console_is_not_utf8(monkeypatch):
    import sys
    from analysis.news_sentiment_collector import NewsSentimentCollector
    class NonUtf8Console:
        encoding = "gbk"
        def write(self, text):
            if any(ord(char) > 127 for char in text):
                raise UnicodeEncodeError("gbk", text, 0, 1, "fixture")
            return len(text)
        def flush(self):
            pass
    monkeypatch.setattr("data_store.market_data_service.acquire_dataset",
                        lambda *a, **k: {"status": "empty", "records": []})
    monkeypatch.setattr(sys, "stdout", NonUtf8Console())
    result = NewsSentimentCollector("002617").get_comprehensive_news(verbose=True)
    assert result["news"] == [] and result["announcements"] == []


def test_short_heat_does_not_invent_risk_baseline_when_signal_score_is_unknown(monkeypatch):
    from analysis import review_context

    monkeypatch.setattr(review_context, "assess_short_heat", lambda _data: {
        "level": "退潮高风险",
        "price_action_risk_adjustment": 15,
        "price_action_evidence": ["fixture-only high-open fade"],
        "heat_evidence": ["fixture-only heat"],
        "fade_evidence": [],
        "summary": "fixture-only short-heat result",
    })
    result = build_review_context({
        "stock_code": "600460",
        "scores": {},
        "details": {},
        "review_evidence": {"items": [], "minimum": 5},
    }, {"level": "unknown", "indices": []})

    assert result["risk"] is None
    # An absent risk baseline stays unknown even when heat evidence exists.
    assert result["risk_band"] == "未知"
    assert result["short_heat"]["level"] == "退潮高风险"
    assert all(f["contrib"] is None for f in result["risk_factors"]
               if f["name"] == "短线热度退潮高风险")
