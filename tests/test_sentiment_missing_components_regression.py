from analysis.investor_sentiment import InvestorSentimentAnalyzer
import pytest


@pytest.mark.parametrize('source', [None, 'verified-test-source'])
def test_missing_source_metadata_does_not_crash_aggregate(monkeypatch, source):
    from data_store import market_data_service
    analyzer = InvestorSentimentAnalyzer.__new__(InvestorSentimentAnalyzer)
    analyzer.stock_code = '000725'
    monkeypatch.setattr(market_data_service, 'acquire_dataset', lambda *args, **kwargs: {
        'records': [], 'providers': [], 'status': 'unavailable',
    })
    monkeypatch.setattr(analyzer, 'get_overall_market_sentiment', lambda: {'data_source': source})
    monkeypatch.setattr(analyzer, 'get_sector_info_and_sentiment', lambda: {})
    monkeypatch.setattr(analyzer, 'get_capital_flow', lambda: analyzer._get_default_capital_flow())
    monkeypatch.setattr(analyzer, 'get_dragon_tiger_list', lambda **kw: analyzer._get_default_dragon_tiger())
    result = analyzer.get_comprehensive_sentiment(verbose=False, include_guba=False)
    assert result['sentiment_proxy']['data_status'] == 'unavailable'
    assert result['comprehensive_score'] is None
    assert result['guba_sentiment']['excluded'] is True


def test_resolved_sector_does_not_repeat_stock_lookup(monkeypatch):
    from analysis import sector_api
    def forbidden(*args, **kwargs):
        raise AssertionError('duplicate classification lookup')
    monkeypatch.setattr(sector_api, 'get_stock_sector_info', forbidden)
    result = sector_api.get_sector_sentiment('000725', sector_info={'sector_name': '未知'})
    assert result['data_source'] == 'default'
    assert result['sentiment_score'] is None
    assert result['change_pct'] is None
    assert result['available'] is False


def test_concurrent_failure_is_shared_and_retries_after_cooldown(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from analysis import sector_api
    calls = []
    clock = [1000.0]
    monkeypatch.setattr(sector_api, '_SECTOR_LIST_CACHE', None)
    monkeypatch.setattr(sector_api, '_SECTOR_LIST_FAILURE_TIME', None)
    monkeypatch.setattr(sector_api.time, 'time', lambda: clock[0])
    monkeypatch.setattr(sector_api, '_load_all_sectors', lambda: calls.append(1) or [])
    with ThreadPoolExecutor(max_workers=5) as pool:
        assert list(pool.map(lambda _: sector_api._get_all_sectors(), range(10))) == [[]] * 10
    assert len(calls) == 1
    clock[0] += sector_api._SECTOR_LIST_FAILURE_TTL + 1
    assert sector_api._get_all_sectors() == []
    assert len(calls) == 2


def test_disabled_tushare_does_not_load_token(monkeypatch):
    from analysis import sector_api
    monkeypatch.setenv('TUSHARE_ENABLED', '0')
    def forbidden():
        raise AssertionError('paid provider unexpectedly accessed')
    monkeypatch.setattr(sector_api, '_load_tushare_token', forbidden)
    assert sector_api._get_tushare_pro() is None


@pytest.mark.parametrize('scope,available,cached_n', [('market', False, 0), ('sector', True, 1)])
def test_sector_cache_preserves_scope_and_accepts_real_zero(monkeypatch, scope, available, cached_n):
    from types import SimpleNamespace
    from analysis import investor_sentiment
    analyzer = InvestorSentimentAnalyzer.__new__(InvestorSentimentAnalyzer)
    analyzer.stock_code = '000725'
    cached = []
    analyzer.global_cache = SimpleNamespace(
        get=lambda *args: None, get_sector=lambda *args: None,
        set_sector=lambda *args: cached.append(args))
    monkeypatch.setattr(investor_sentiment, 'get_stock_sector_info_multi_source',
                        lambda code: {'success': True, 'sector_name': '显示面板'})
    monkeypatch.setattr(investor_sentiment, 'get_sector_sentiment_multi_source',
                        lambda code, **kw: {'sector_name': '显示面板', 'sentiment_score': 50,
                                           'change_pct': 0.0, 'turnover_rate': 0.0,
                                           'data_source': 'test', 'data_as_of': '2026-12-01',
                                           'available': available, 'data_scope': scope})
    result = analyzer.get_sector_info_and_sentiment()
    assert result['sector_sentiment']['available'] is available
    assert result['sector_sentiment']['data_scope'] == scope
    assert len(cached) == cached_n


def test_unavailable_sentiment_cannot_become_contrarian_opportunity(monkeypatch):
    from types import SimpleNamespace
    from analysis import opportunity_scorer
    monkeypatch.setattr(opportunity_scorer, 'InvestorSentimentAnalyzer',
                        lambda code: SimpleNamespace(get_comprehensive_sentiment=lambda **kw: {
                            'comprehensive_score': 50, 'sentiment_proxy': {'data_status': 'unavailable'}}))
    scorer = opportunity_scorer.OpportunityScorer.__new__(opportunity_scorer.OpportunityScorer)
    score, detail = scorer._score_investor_sentiment('000725')
    assert score is None
    assert detail['available'] is False
    assert detail['display_score'] is None
    assert detail['contrarian_score'] is None


@pytest.mark.parametrize('source,available', [('market_average', False), ('sector-feed', True)])
def test_market_proxy_cannot_fill_sector_coverage(monkeypatch, source, available):
    from types import SimpleNamespace
    from analysis import opportunity_scorer
    monkeypatch.setattr(opportunity_scorer, 'InvestorSentimentAnalyzer',
                        lambda code: SimpleNamespace(get_sector_info_and_sentiment=lambda: {
                            'sector_name': '显示面板', 'sector_sentiment': {
                                'sentiment_score': 50, 'change_pct': 0,
                                'data_source': source, 'data_scope': 'sector',
                                'available': True, 'data_as_of': '2026-12-01'}}))
    scorer = opportunity_scorer.OpportunityScorer.__new__(opportunity_scorer.OpportunityScorer)
    _, detail = scorer._score_sector_sentiment('000725')
    assert detail['available'] is available


@pytest.mark.parametrize('source,available', [('default', False), ('sector-feed', True)])
def test_page_sector_availability_matches_real_source(monkeypatch, source, available):
    import pandas as pd
    from webui import core
    monkeypatch.setattr(core, '_latest_stock_quote', lambda code: {})
    rows = pd.DataFrame([{'股票代码': '000725', '股票名称': '京东方', '综合评分': 50}])
    details = {'passed': {'000725': {'scores': {'sector': 50}, 'details': {'sector': {
        'sector_name': '显示器件', 'data_source': source, 'available': available,
        'data_as_of': '2026-12-01', 'change_pct': 0.0, 'turnover_rate': 0.0}}}}}
    stocks, _ = core._stocks_from_result_df(rows, details=details)
    assert stocks[0]['sector_context']['available'] is available



def test_missing_sector_change_stays_unavailable_but_real_zero_is_observed():
    from analysis import sector_api

    missing = sector_api._extract_sector_sentiment({'f8': None}, '电子')
    assert missing['available'] is False
    assert missing['sentiment_score'] is None
    assert missing['change_pct'] is None

    real_zero = sector_api._extract_sector_sentiment({'f3': 0.0}, '电子')
    assert real_zero['sentiment_score'] is None
    assert real_zero['change_pct'] == 0.0
    assert real_zero['available'] is False
    assert real_zero['reason'] == 'sector_quote_timestamp_missing'
    assert real_zero['data_scope'] == 'sector'

    missing_tushare = sector_api._build_sector_sentiment_from_ind_row('电子', {}, '20261201')
    assert missing_tushare['available'] is False
    assert missing_tushare['sentiment_score'] is None


def test_missing_sentiment_defaults_have_no_scores_or_zero_ratios():
    analyzer = InvestorSentimentAnalyzer.__new__(InvestorSentimentAnalyzer)
    assert analyzer._get_default_capital_flow()['main_inflow'] is None
    assert analyzer._get_default_capital_flow()['main_inflow_rate'] is None
    assert analyzer._get_default_overall_market_sentiment()['sentiment_score'] is None
    assert analyzer._get_default_sector_sentiment()['sentiment_score'] is None
    guba = analyzer._get_default_guba_sentiment()
    assert guba['sentiment_score'] is None
    assert guba['bullish_ratio'] is None
    assert guba['bearish_ratio'] is None
    assert guba['neutral_ratio'] is None


def test_insufficient_pattern_and_liquidity_inputs_do_not_return_scores():
    import pandas as pd
    from analysis.advanced_analysis import PatternDetector
    from analysis.opportunity_scorer import OpportunityScorer

    patterns = PatternDetector().detect_all(pd.DataFrame())
    assert patterns['score'] is None
    assert patterns['data_status'] == 'unavailable'

    scorer = OpportunityScorer.__new__(OpportunityScorer)
    liquidity_score, liquidity = scorer._score_liquidity('600460', None)
    assert liquidity_score is None
    assert liquidity['data_status'] == 'unavailable'


def test_volume_health_rejects_invalid_mean_volume_and_price_range():
    import pandas as pd
    from analysis.opportunity_scorer import OpportunityScorer

    scorer = OpportunityScorer.__new__(OpportunityScorer)
    all_zero = pd.DataFrame({'close': [10.0] * 6, 'volume': [0.0] * 6})
    score, detail = scorer._score_volume_health('600460', all_zero)
    assert score is None
    assert detail['status'] == 'unavailable'
    assert '量比' in detail['error']

    flat_prices = pd.DataFrame({'close': [10.0] * 6, 'volume': [100.0] * 6})
    score, detail = scorer._score_volume_health('600460', flat_prices)
    assert score is None
    assert detail['status'] == 'unavailable'
    assert '价格区间' in detail['error']
