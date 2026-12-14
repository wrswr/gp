from analysis.decision_framework import build_decision_assessment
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


def test_missing_market_pulse_is_distinct_from_supplied_unknown_pulse():
    score_data = {"stock_code": "002617", "scores": {}, "details": {}}

    omitted = build_decision_assessment(score_data)
    omitted_market = omitted["components"]["market_cycle"]
    assert omitted_market["regime"] == "not_supplied"
    assert omitted_market["status"] == "not_supplied"
    assert omitted_market["label"] == "未传入市场环境"
    assert omitted["missing"]["market_cycle"] == ["未传入指数环境上下文"]

    supplied_unknown = build_decision_assessment(score_data, {"level": "unknown", "indices": []})
    unknown_market = supplied_unknown["components"]["market_cycle"]
    assert unknown_market["regime"] == "unknown"
    assert unknown_market["status"] == "unknown"
    assert unknown_market["label"] == "未知"
    assert supplied_unknown["missing"]["market_cycle"] == ["指数环境数据不可用或未分级"]

    source_error = build_decision_assessment(score_data, {
        "level": "unknown", "index_status": "source_error",
        "index_coverage": {"available": 0, "expected": 4},
        "degraded": {"index": True},
    })
    error_market = source_error["components"]["market_cycle"]
    assert error_market["status"] == "source_error"
    assert error_market["index_coverage"] == {"available": 0, "expected": 4}
    assert error_market["index_degraded"] is True


def test_evidence_bundle_retains_raw_publication_and_collection_provenance():
    evidence = build_review_evidence("002617", collected={"sentiment": {"news": [{
        "title": "002617 重大合同建设项目",
        "summary": "冻结摘要内容",
        "source": "新浪财经",
        "url": "https://finance.sina.com.cn/article/1",
        "publish_time": "1644-98-36",
        "provider": "sina-crawler",
        "collected_at": "2026-10-23T10:00:00+08:00",
    }]}})

    item = evidence["items"][0]
    assert item["published_raw"] == "1644-98-36"
    assert item["provider"] == "sina-crawler"
    assert item["collected_at"] == "2026-10-23T10:00:00+08:00"
    assert item["original_text"] == "冻结摘要内容"


def test_news_collection_uses_fresh_local_cache_without_online_call(monkeypatch):
    from datetime import datetime
    from analysis.async_data_collector import AsyncDataCollector
    from data_store import stock_related_news_repo

    _allow_news_rights_for_fixture(monkeypatch)

    cached_at = datetime.now().astimezone().isoformat(timespec="seconds")
    monkeypatch.setattr(stock_related_news_repo, "latest_for_code", lambda code: {
        "fetched_at": cached_at,
        "items": [{
            "tier": "direct", "category": "news", "title": "002617 缓存资讯",
            "source": "测试来源", "provider": "测试适配器",
            "url": "https://example.test/002617", "published_at": "2026-10-23",
            "summary": "缓存摘要", "sentiment": "正面", "fetched_at": cached_at,
        }],
    })

    class Collector:
        stock_code = "002617"

        def get_comprehensive_news(self, verbose=False):
            raise AssertionError("fresh cache must prevent a redundant online request")

    result = AsyncDataCollector._get_news_sentiment_sync(Collector())
    assert result["acquisition"]["status"] == "local_cache"
    assert result["news"][0]["title"] == "002617 缓存资讯"
    assert result["news"][0]["provider"] == "测试适配器"


def test_news_cache_miss_fetches_online_persists_and_next_call_reuses(monkeypatch):
    from analysis.async_data_collector import AsyncDataCollector
    from data_store import stock_related_news_repo

    _allow_news_rights_for_fixture(monkeypatch)

    state = {"items": [], "fetched_at": None}
    writes = []

    def upsert(code, items, fetched_at):
        writes.append((code, items, fetched_at))
        state["fetched_at"] = fetched_at
        state["items"] = [dict(item, fetched_at=fetched_at) for item in items]
        return len(items)

    monkeypatch.setattr(stock_related_news_repo, "latest_for_code", lambda code: state)
    monkeypatch.setattr(stock_related_news_repo, "upsert_for_code", upsert)

    class Collector:
        stock_code = "002617"
        calls = 0

        def get_comprehensive_news(self, verbose=False):
            self.calls += 1
            return {
                "announcements": [{
                    "title": "002617 公告：项目合同正式签署", "source": "测试公告源",
                    "provider": "fixture-provider", "url": "https://example.test/a1",
                    "date": "2026-10-23", "summary": "公告摘要", "sentiment": "正面",
                }],
                "news": [{
                    "title": "全市场行情快讯", "source": "市场快讯", "scope": "market",
                    "url": "https://example.test/market",
                }],
            }

    collector = Collector()
    first = AsyncDataCollector._get_news_sentiment_sync(collector)
    second = AsyncDataCollector._get_news_sentiment_sync(collector)

    assert first["acquisition"]["source_status"] == "online_fetched"
    assert first["announcements"][0]["provider"] == "fixture-provider"
    assert len(writes) == 1
    assert writes[0][0] == "002617"
    assert [item["category"] for item in writes[0][1]] == ["announcement"]
    assert second["acquisition"]["status"] == "local_cache"
    assert second["announcements"][0]["summary"] == "公告摘要"
    assert collector.calls == 1


def test_online_empty_is_reported_and_stale_cache_is_not_marked_fresh(monkeypatch):
    from analysis.async_data_collector import AsyncDataCollector
    from data_store import stock_related_news_repo

    _allow_news_rights_for_fixture(monkeypatch)

    monkeypatch.setattr(stock_related_news_repo, "latest_for_code", lambda code: {
        "fetched_at": "2026-10-22T08:00:00+08:00",
        "items": [{
            "tier": "direct", "category": "news", "title": "002617 旧资讯",
            "source": "测试来源", "url": "https://example.test/old",
            "published_at": "2026-10-22", "summary": "旧摘要",
            "fetched_at": "2026-10-22T08:00:00+08:00",
        }],
    })
    monkeypatch.setattr(stock_related_news_repo, "upsert_for_code",
                        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("empty fetch must not write")))

    class Collector:
        stock_code = "002617"

        def get_comprehensive_news(self, verbose=False):
            return {"news": [], "announcements": []}

    result = AsyncDataCollector._get_news_sentiment_sync(Collector())
    assert result["acquisition"]["source_status"] == "online_empty"
    assert result["news"][0]["cache_status"] == "stale_cache_fallback"


def test_evidence_report_keeps_data_acquisition_status_visible():
    evidence = build_review_evidence("002617", collected={
        "comprehensive": {"sentiment_data": {
            "news": [], "announcements": [],
            "acquisition": {"status": "unavailable", "source_status": "online_empty",
                            "fetched_at": "2026-10-23T10:00:00+08:00"},
        }},
    })
    assert evidence["data_acquisition"]["status"] == "unavailable"
    assert evidence["data_acquisition"]["source_status"] == "online_empty"


def test_online_source_failures_are_distinguished_from_empty_results(monkeypatch):
    from analysis.async_data_collector import AsyncDataCollector
    from data_store import stock_related_news_repo

    _allow_news_rights_for_fixture(monkeypatch)

    monkeypatch.setattr(stock_related_news_repo, "latest_for_code",
                        lambda code: {"items": [], "fetched_at": None})

    class Collector:
        stock_code = "002617"
        last_news_attempts = [
            {"source": "sina", "status": "error", "error_type": "SSLError", "reason": "TLS连接失败"},
            {"source": "eastmoney_search", "status": "empty"},
        ]

        def get_comprehensive_news(self, verbose=False):
            return {"news": [], "announcements": []}

    result = AsyncDataCollector._get_news_sentiment_sync(Collector())
    assert result["acquisition"]["status"] == "unavailable"
    assert result["acquisition"]["source_status"] == "online_failed"
    assert result["acquisition"]["attempts"][0]["reason"] == "TLS连接失败"


def test_news_cache_is_not_read_when_any_legacy_source_is_pending(monkeypatch):
    from types import SimpleNamespace
    from analysis.async_data_collector import AsyncDataCollector
    from data_store import source_rights_gate, stock_related_news_repo

    seen = []
    monkeypatch.setattr(
        stock_related_news_repo, "latest_for_code",
        lambda code: seen.append(("cache", code)) or {
            "fetched_at": "2026-10-24T10:00:00+08:00",
            "items": [{"tier": "direct", "title": "must not be read"}],
        },
    )
    monkeypatch.setattr(
        source_rights_gate, "check_source_rights",
        lambda source_id, dataset, purpose, **kwargs: SimpleNamespace(
            allowed=(source_id != "sina"),
            reason_code=("SOURCE_RIGHTS_PENDING" if source_id == "sina"
                         else "SOURCE_RIGHTS_APPROVED"),
            source_id=source_id, dataset=dataset,
            frequency=kwargs.get("frequency"), purpose=purpose,
        ),
    )

    class Collector:
        stock_code = "002617"

        def get_comprehensive_news(self, verbose=False):
            raise AssertionError("pending rights must block the online collector")

    result = AsyncDataCollector._get_news_sentiment_sync(Collector())
    assert result["acquisition"]["status"] == "blocked"
    assert result["acquisition"]["reason_code"] == "SOURCE_RIGHTS_PENDING"
    assert result["news"] == []
    assert seen == []


def test_news_collector_empty_fallback_path_is_safe_when_console_is_not_utf8(monkeypatch):
    import sys
    from analysis.news_sentiment_collector import NewsSentimentCollector

    class NonUtf8Console:
        encoding = "gbk"

        def write(self, text):
            if any(ord(char) > 127 for char in text):
                raise UnicodeEncodeError("gbk", text, 0, 1, "fixture console")
            return len(text)

        def flush(self):
            return None

    collector = NewsSentimentCollector("002617")
    monkeypatch.setattr(collector, "get_latest_announcements", lambda limit=10: [])
    monkeypatch.setattr(collector, "get_latest_news", lambda limit=20: [])
    monkeypatch.setattr(collector, "get_research_reports", lambda limit=10: [])
    monkeypatch.setattr(collector, "get_hot_topics", lambda: [])
    monkeypatch.setattr(sys, "stdout", NonUtf8Console())

    result = collector.get_comprehensive_news(verbose=True)
    assert result["news"] == []
    assert result["announcements"] == []

def test_short_heat_does_not_invent_risk_baseline_when_signal_score_is_unknown(monkeypatch):
    from analysis import decision_framework

    monkeypatch.setattr(decision_framework, "assess_short_heat", lambda _data: {
        "level": "退潮高风险",
        "price_action_risk_adjustment": 15,
        "price_action_evidence": ["fixture-only high-open fade"],
        "heat_evidence": ["fixture-only heat"],
        "fade_evidence": [],
        "summary": "fixture-only short-heat result",
    })
    result = build_decision_assessment({
        "stock_code": "600460",
        "scores": {},
        "details": {},
        "review_evidence": {"items": [], "minimum": 5},
    }, {"level": "unknown", "indices": []})

    assert result["risk"] is None
    unscored = [
        factor for factor in result["risk_factors"]
        if factor["name"] in {"高开回落/高振幅盘面风险", "短线热度退潮高风险"}
    ]
    assert len(unscored) == 2
    assert all(factor["contrib"] is None for factor in unscored)
    assert all(factor["scoring_applied"] is False for factor in unscored)
    assert all("风险基线缺失" in factor["detail"] for factor in unscored)
