import pytest
import threading
from contextvars import ContextVar

from webui.services.stock_feedback_service import StockFeedbackService
from analysis.async_opportunity_scorer import AsyncOpportunityScorer
from analysis.opportunity_scorer import OpportunityScorer
from analysis.opportunity_scorer import _bounded_optional_feature


@pytest.mark.parametrize('value', [float('nan'), float('inf'), float('-inf'), None])
def test_missing_score_cannot_become_full_marks(tmp_path, value):
    service = StockFeedbackService(tmp_path / 'feedback.jsonl')
    result = service.decorate_stock({'code': '600036', 'decision_score': value})
    assert result['decision_score'] is None


def test_batch_collection_payload_reaches_scoring_without_refetch():
    scorer = AsyncOpportunityScorer.__new__(AsyncOpportunityScorer)
    news = {'news': [{'title': 'original', 'url': 'https://example.org/item'}]}
    scorer.collected_data = {'600036': {'comprehensive': {
        'fundamental_data': {}, 'sentiment_data': news}}}
    kwargs = scorer._collected_inputs('600036')
    assert kwargs['news_data'] == news
    assert kwargs['fundamental_data'] == {}
    assert scorer._collected_inputs('000001') == {}


def test_recent_local_direct_announcements_reach_event_scorer_without_future_rows(monkeypatch):
    from data_store import stock_related_news_repo
    from webui.services import capture_kline_service

    scorer = AsyncOpportunityScorer.__new__(AsyncOpportunityScorer)
    scorer.collected_data = {'600036': {'comprehensive': {
        'fundamental_data': {},
        'sentiment_data': {'news': [{'title': 'already collected'}]},
    }}}
    monkeypatch.setattr(
        capture_kline_service, '_expected_latest_eod_session',
        lambda now: '2026-11-27',
    )
    monkeypatch.setattr(stock_related_news_repo, 'latest_for_code', lambda code: {
        'items': [
            {
                'tier': 'direct', 'relation_reason': 'announcement:shareholder_capital',
                'title': '关于回购股份注销完成暨股份变动公告',
                'published_at': '2026-11-20', 'url': 'https://static.cninfo.com.cn/a.pdf',
                'source': '巨潮资讯网', 'source_excerpt': '官方原文' * 30,
                'source_excerpt_kind': 'cninfo_pdf_text',
                'source_metadata_json': '{"event_category":"shareholder_capital"}',
            },
            {
                'tier': 'direct', 'relation_reason': 'announcement:general',
                'title': '未来公告', 'published_at': '2026-11-28',
                'url': 'https://static.cninfo.com.cn/future.pdf',
            },
            {
                'tier': 'direct', 'relation_reason': 'announcement:general',
                'title': '过期公告', 'published_at': '2026-10-01',
                'url': 'https://static.cninfo.com.cn/old.pdf',
            },
            {
                'tier': 'board', 'relation_reason': 'news:general',
                'title': '板块新闻', 'published_at': '2026-11-25',
                'url': 'https://example.org/news',
            },
        ],
    })

    news_data = scorer._collected_inputs('600036')['news_data']
    assert news_data['news'] == [{'title': 'already collected'}]
    assert [item['title'] for item in news_data['announcements']] == [
        '关于回购股份注销完成暨股份变动公告'
    ]
    assert news_data['announcements'][0]['source_excerpt_kind'] == 'cninfo_pdf_text'


def test_explicit_missing_collection_does_not_trigger_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('duplicate collection')
    monkeypatch.setattr('analysis.opportunity_scorer.FundamentalDataCollector', forbidden)
    monkeypatch.setattr('analysis.opportunity_scorer.NewsSentimentCollector', forbidden)
    scorer = OpportunityScorer.__new__(OpportunityScorer)
    assert scorer._score_fundamental('600036', external_data={})[1]['available'] is False
    assert scorer._score_events('600036', news_data={})[1]['available'] is False


def test_slow_optional_feature_preserves_missing_status():
    released = threading.Event()
    try:
        _, detail = _bounded_optional_feature('test', lambda: released.wait(1), timeout=0.01)
        assert detail['status'] == 'timeout'
        assert detail['available'] is False
        assert detail['degraded'] is True
    finally:
        released.set()


def test_optional_worker_preserves_account_context():
    account = ContextVar('review_test_account', default='wrong')
    token = account.set('current-account')
    try:
        assert _bounded_optional_feature('context', lambda: account.get()) == 'current-account'
    finally:
        account.reset(token)
