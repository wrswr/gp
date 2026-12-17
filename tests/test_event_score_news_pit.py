from analysis import opportunity_scorer
from data_store import stock_related_news_repo


def test_public_news_adapter_records_provider_sentiment_as_audit_only():
    from data_store.public_news_adapter import (
        _local_direction_from_facts, _sentiment_audit_metadata,
    )

    facts = ("公司盈利未增长，但外部评级建议买入", "公告原文事实摘要")
    positive = _sentiment_audit_metadata("正面")
    negative = _sentiment_audit_metadata("负面")

    assert _local_direction_from_facts("600460", *facts) is None
    assert _local_direction_from_facts("600460", *facts) is None
    assert positive["sentiment_provenance"] == "direction_not_inferred_from_prose"
    assert negative["sentiment_provenance"] == "direction_not_inferred_from_prose"
    assert positive["provider_sentiment_raw"] == "正面"
    assert negative["provider_sentiment_raw"] == "负面"


def test_event_scoring_reads_only_news_versions_before_frozen_cutoff(monkeypatch):
    calls = []
    row = {
        "code": "600460", "content_hash": "event-v2", "tier": "direct",
        "title": "士兰微业绩增长公告", "source": "巨潮资讯",
        "url": "https://www.cninfo.com.cn/notices/1",
        "published_at": "2026-12-15", "relation_reason": "announcement:业绩",
        "sentiment": "neutral", "source_excerpt": "截止前已收到的正文",
        "source_excerpt_kind": "cninfo_pdf_text",
        "source_metadata_json": (
            '{"event_type":"announcement","event_category":"performance",'
            '"published_at_status":"reported",'
            '"metadata":{"body_status":"extracted",'
            '"raw_publication_time":"2026-12-15T09:30:00+08:00"}}'
        ),
        "available_at": "2026-12-15T02:00:00+00:00",
    }

    def read(code, *, received_at_cutoff=None):
        calls.append((code, received_at_cutoff))
        return {"items": [row], "fetched_at": row["available_at"], "pit_status": "available"}

    class Analyzer:
        company_name = "士兰微"

        def __init__(self, code, *, news_data, as_of=None, **kwargs):
            self.news_data = news_data

        def get_comprehensive_analysis(self, verbose=False):
            return {"summary": {
                "comprehensive_score": 0, "total_positive_events": 0,
                "total_negative_events": 0, "risk_level": "未知",
                "opportunity_level": "未知",
            }}

    monkeypatch.setattr(stock_related_news_repo, "latest_for_code", read)
    monkeypatch.setattr(opportunity_scorer, "EventAnalyzer", Analyzer)
    scorer = object.__new__(opportunity_scorer.OpportunityScorer)
    _, details = scorer._score_events(
        "600460", review_day="2026-12-15",
        received_at_cutoff="2026-12-15T10:00:00+08:00",
        news_data={"news": [{"title": "未经冻结输入的外部数据"}]},
    )
    assert calls == [("600460", "2026-12-15T10:00:00+08:00")]
    assert details["news_evidence"]["announcements"][0]["summary"] == "截止前已收到的正文"
    assert details["news_receipt_cutoff_at"] == "2026-12-15T10:00:00+08:00"


def test_event_scoring_without_receipt_cutoff_fails_closed_without_current_fallback(monkeypatch):
    monkeypatch.setattr(
        stock_related_news_repo, "latest_for_code",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("缺少接收截止时不得读当前新闻")
        ),
    )
    monkeypatch.setattr(
        opportunity_scorer, "NewsSentimentCollector",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("缺少接收截止时不得在线补当前新闻")
        ),
    )
    scorer = object.__new__(opportunity_scorer.OpportunityScorer)
    score, details = scorer._score_events(
        "600460", review_day="2026-12-15",
        news_data={"news": [{"title": "未带接收时点的缓存材料"}]},
    )
    assert score is None
    assert details["available"] is False
    assert details["error"] == "缺少新闻版本接收截止时间"


def test_same_day_date_only_news_is_excluded_without_inventing_midnight(monkeypatch):
    row = {
        "code": "600460", "content_hash": "date-only", "tier": "direct",
        "title": "当日公告", "source": "巨潮资讯",
        "url": "https://www.cninfo.com.cn/notices/date-only",
        "published_at": "2026-12-15", "relation_reason": "announcement:业绩",
        "sentiment": "positive",
        "source_metadata_json": (
            '{"event_type":"announcement","event_category":"performance",'
            '"published_at_status":"reported","metadata":{}}'
        ),
        "available_at": "2026-12-15T01:00:00+00:00",
    }
    monkeypatch.setattr(
        stock_related_news_repo, "latest_for_code",
        lambda *_args, **_kwargs: {"items": [row], "pit_status": "available"},
    )
    scorer = object.__new__(opportunity_scorer.OpportunityScorer)
    score, details = scorer._score_events(
        "600460", review_day="2026-12-15",
        received_at_cutoff="2026-12-15T10:00:00+08:00",
    )
    assert score is None
    assert details["news_excluded_by_pit"]["same_day_publication_time_unknown"] == 1


def test_same_day_publication_timezone_is_compared_to_exact_frozen_instant(monkeypatch):
    row = {
        "code": "600460", "content_hash": "utc-after", "tier": "direct",
        "title": "跨时区发布时间", "source": "巨潮资讯",
        "url": "https://www.cninfo.com.cn/notices/utc-after",
        "published_at": "2026-12-15", "relation_reason": "announcement:业绩",
        "sentiment": "positive",
        "source_metadata_json": (
            '{"event_type":"announcement","event_category":"performance",'
            '"published_at_status":"reported",'
            '"metadata":{"raw_publication_time":"2026-12-15T02:30:00Z"}}'
        ),
        "available_at": "2026-12-15T02:00:00+00:00",
    }
    monkeypatch.setattr(
        stock_related_news_repo, "latest_for_code",
        lambda *_args, **_kwargs: {"items": [row], "pit_status": "available"},
    )
    scorer = object.__new__(opportunity_scorer.OpportunityScorer)
    score, details = scorer._score_events(
        "600460", review_day="2026-12-15",
        received_at_cutoff="2026-12-15T10:00:00+08:00",
    )
    assert score is None
    assert details["news_excluded_by_pit"]["published_after_freeze"] == 1


def test_publication_timestamp_crossing_utc_shanghai_day_boundary_uses_instant(monkeypatch):
    row = {
        "code": "600460", "content_hash": "utc-day-boundary", "tier": "direct",
        "title": "业绩增长公告", "source": "巨潮资讯",
        "url": "https://www.cninfo.com.cn/notices/utc-day-boundary",
        "published_at": "2026-12-14", "relation_reason": "announcement:业绩",
        "sentiment": "neutral",
        "source_metadata_json": (
            '{"event_type":"announcement","event_category":"performance",'
            '"published_at_status":"reported",'
            '"metadata":{"raw_publication_time":"2026-12-14T16:10:00Z"}}'
        ),
        "available_at": "2026-12-14T16:12:00+00:00",
    }

    class Analyzer:
        company_name = "士兰微"

        def __init__(self, code, *, news_data, as_of=None, **kwargs):
            self.news_data = news_data

        def get_comprehensive_analysis(self, verbose=False):
            return {"summary": {
                "comprehensive_score": 0, "total_positive_events": 0,
                "total_negative_events": 0, "risk_level": "未知",
                "opportunity_level": "未知",
            }}

    monkeypatch.setattr(
        stock_related_news_repo, "latest_for_code",
        lambda *_args, **_kwargs: {"items": [row], "pit_status": "available"},
    )
    monkeypatch.setattr(opportunity_scorer, "EventAnalyzer", Analyzer)
    scorer = object.__new__(opportunity_scorer.OpportunityScorer)
    _, details = scorer._score_events(
        "600460", review_day="2026-12-15",
        received_at_cutoff="2026-12-15T00:15:00+08:00",
    )
    assert details["news_input_record_count"] == 1
    assert details["news_evidence"]["announcements"][0]["date"] == "2026-12-14"


def test_missing_news_sentiment_is_not_filled_with_verified_neutral(monkeypatch):
    row = {
        "code": "600460", "content_hash": "no-sentiment", "tier": "direct",
        "title": "无情绪字段公告", "source": "巨潮资讯",
        "url": "https://www.cninfo.com.cn/notices/no-sentiment",
        "published_at": "2026-12-15", "relation_reason": "announcement:业绩",
        "sentiment": None,
        "source_metadata_json": (
            '{"event_type":"announcement","event_category":"performance",'
            '"published_at_status":"reported",'
            '"metadata":{"raw_publication_time":"2026-12-15T09:30:00+08:00"}}'
        ),
        "available_at": "2026-12-15T01:40:00+00:00",
    }
    monkeypatch.setattr(
        stock_related_news_repo, "latest_for_code",
        lambda *_args, **_kwargs: {"items": [row], "pit_status": "available"},
    )
    scorer = object.__new__(opportunity_scorer.OpportunityScorer)
    score, details = scorer._score_events(
        "600460", review_day="2026-12-15",
        received_at_cutoff="2026-12-15T10:00:00+08:00",
    )
    assert score is None
    assert details["news_excluded_by_pit"]["sentiment_unverified"] == 1
    assert details["news_input_record_count"] == 1
    assert details["news_evidence"]["announcements"][0]["title"] == "无情绪字段公告"


def test_real_event_analyzer_does_not_score_text_or_provider_direction_labels(monkeypatch):
    from analysis.event_analyzer import EventAnalyzer
    from types import SimpleNamespace
    from analysis import event_analyzer as event_analyzer_module

    monkeypatch.setattr(
        event_analyzer_module, "check_source_rights",
        lambda *args, **kwargs: SimpleNamespace(allowed=True),
    )

    base_row = {
        "code": "600460", "content_hash": "same-facts", "tier": "direct",
        "title": "公司盈利未增长，但标题写着建议买入", "source": "巨潮资讯",
        "url": "https://www.cninfo.com.cn/notices/same-facts",
        "published_at": "2026-12-15", "relation_reason": "announcement:业绩",
        "source_excerpt": "同一份公告事实：盈利同比未增长；另有外部评级建议买入。",
        "source_metadata_json": (
            '{"event_type":"announcement","event_category":"performance",'
            '"published_at_status":"reported",'
            '"metadata":{"raw_publication_time":"2026-12-15T09:00:00+08:00"}}'
        ),
        "available_at": "2026-12-15T01:05:00+00:00",
    }
    scorer = object.__new__(opportunity_scorer.OpportunityScorer)
    scores = []
    details_by_provider = []
    for provider_label in ("正面", "负面"):
        row = {**base_row, "sentiment": provider_label}
        monkeypatch.setattr(
            stock_related_news_repo, "latest_for_code",
            lambda *_args, _row=row, **_kwargs: {"items": [_row], "pit_status": "available"},
        )
        score, details = scorer._score_events(
            "600460", review_day="2026-12-15",
            received_at_cutoff="2026-12-15T10:00:00+08:00",
        )
        scores.append(score)
        details_by_provider.append(details)

    # Use the production analyzer itself, offline, to ensure its strict mode
    # keeps the source facts visible but ignores text sentiment, recommendations,
    # and provider labels as directional evidence.
    strict_results = []
    for provider_label in ("正面", "负面"):
        analyzer = EventAnalyzer(
            "600460", news_data={
                "announcements": [{
                    "title": base_row["title"], "date": "2026-12-15",
                    "source": "巨潮资讯", "url": base_row["url"],
                    "summary": base_row["source_excerpt"],
                    "sentiment": provider_label,
                    "importance": "高",
                    "source_excerpt_kind": "cninfo_pdf_text",
                }],
                "news": [{
                    "title": base_row["title"], "date": "2026-12-15",
                    "source": "巨潮资讯", "url": base_row["url"],
                    "summary": base_row["source_excerpt"],
                    "sentiment": provider_label,
                }],
            },
            as_of="2026-12-15",
            directional_evidence_policy="verified_structured_only",
        )
        pos_ann, neg_ann = analyzer._extract_events_from_announcements(
            analyzer.news_data["announcements"]
        )
        pos_news, neg_news = analyzer._extract_events_from_news(analyzer.news_data["news"])
        strict_results.append((pos_ann, neg_ann, pos_news, neg_news, analyzer.ambiguous_events))

    assert scores == [None, None]
    assert [item["status"] for item in details_by_provider] == [
        "direction_unavailable", "direction_unavailable",
    ]
    assert details_by_provider[0]["news_evidence"] == details_by_provider[1]["news_evidence"]
    assert all(result[:4] == ([], [], [], []) for result in strict_results)
    assert strict_results[0][4] == strict_results[1][4]
    assert len(strict_results[0][4]) == 2
    assert all(item["verification_status"] == "direction_not_admitted" for item in strict_results[0][4])
