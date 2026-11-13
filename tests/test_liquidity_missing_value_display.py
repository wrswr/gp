import pandas as pd

from analysis.opportunity_scorer import OpportunityScorer


def _scorer():
    return OpportunityScorer.__new__(OpportunityScorer)


def test_zero_placeholders_are_not_reported_as_twenty_day_liquidity():
    bars = pd.DataFrame({
        'timestamps': pd.date_range('2026-10-01', periods=20, freq='B'),
        'open': [10.0] * 20,
        'high': [10.2] * 20,
        'low': [9.8] * 20,
        'close': [10.0] * 20,
        'volume': [1000.0] * 20,
        'amount': [0.0] * 20,
        'turnover_rate': [0.0] * 20,
    })

    _, details = _scorer()._score_liquidity('600036', bars, {})

    assert details['data_status'] == 'unavailable'
    assert details['avg_amount_20d_wan'] is None
    assert details['avg_turnover_20d'] is None
    assert len(details['data_quality_warnings']) == 2


def test_missing_turnover_is_null_even_when_amount_is_available():
    bars = pd.DataFrame({
        'timestamps': pd.date_range('2026-10-01', periods=20, freq='B'),
        'open': [10.0] * 20,
        'high': [10.2] * 20,
        'low': [9.8] * 20,
        'close': [10.0] * 20,
        'volume': [1000.0] * 20,
        'amount': [2_000_000.0] * 20,
    })

    _, details = _scorer()._score_liquidity('600036', bars, {})

    assert details['data_status'] == 'partial'
    assert details['avg_amount_20d_wan'] == 200.0
    assert details['avg_turnover_20d'] is None
