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
