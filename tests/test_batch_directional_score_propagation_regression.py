"""Batch direction-frequency history must use the current formal assessment score."""
from types import SimpleNamespace
import sys

import pandas as pd
import pytest

from tests.test_source_access_settings import app_module


@pytest.mark.parametrize(
    ('score_status', 'score', 'partial_score', 'expected_direction_score'),
    [
        ('full', 69, None, 72),
        ('partial', None, 48, None),
        ('unavailable', None, None, None),
    ],
)
def test_batch_direction_frequency_uses_only_full_post_release_assessment_score(
    app_module, monkeypatch, score_status, score, partial_score, expected_direction_score,
):
    core = app_module.webui_core
    job_updates = []
    saved_results = []
    direction_calls = []

    from tests.test_formal_factor_mapping import _inputs

    _, archive, release = _inputs()
    archive['code'] = '600460'

    from webui.services import formal_factor_release_service

    monkeypatch.setattr(
        formal_factor_release_service, 'resolve_daily_factor_release',
        lambda **kwargs: release if score_status == 'full' else {'status': 'baseline', 'revision': 5},
    )

    from webui.services import daily_review_batch_service

    monkeypatch.setattr(
        daily_review_batch_service.DailyReviewBatchService, 'run',
        lambda self, **kwargs: {
            'manifest': {'cohort_id': kwargs['cohort_id'], 'manifest_sha256': 'd' * 64},
            'counts': {},
            'by_code': {
                '600460': {
                    'candidate_diagnostics': {'knowledge_graph_archive': archive},
                },
            },
        },
    )
    monkeypatch.setattr(
        core, 'build_review_orchestration_service',
        lambda **kwargs: SimpleNamespace(
            repository=None, run_review=None, candidate_model_snapshot_id='model-a',
        ),
    )

    from data_store import connection, multi_day_decision_repo

    monkeypatch.setattr(connection, 'get_conn', lambda: None)
    monkeypatch.setattr(
        multi_day_decision_repo, 'save_decision_snapshot',
        lambda conn, **kwargs: 'snapshot-regression',
    )

    from webui.services import stock_push_service

    monkeypatch.setattr(stock_push_service, 'has_minimum_support', lambda evidence: True)
    monkeypatch.setattr(
        core.STOCK_PUSH_SERVICE, 'config',
        lambda: stock_push_service.DEFAULT_CONFIG.copy(),
    )

    source_row_score = 60
    frame = pd.DataFrame([{
        '股票代码': '600460', '股票名称': '士兰微',
        '综合评分': source_row_score, '过滤状态': '通过',
    }])
    details = {'passed': {'600460': {'marker': 'review-input'}}, 'failed': {}}

    class Processor:
        def __init__(self, **kwargs):
            pass

        def set_progress_callback(self, callback):
            pass

        async def process_batch(self, *args, **kwargs):
            return frame.copy(), details, None

        def save_results(self, result, result_details, **kwargs):
            saved_results.append((result.copy(), result_details))
            return None, None

    monkeypatch.setitem(
        sys.modules, 'analysis.batch_processor',
        SimpleNamespace(BatchProcessor=Processor),
    )
    monkeypatch.setattr(core, '_update_job', lambda _id, **kwargs: job_updates.append(kwargs))
    monkeypatch.setattr(core, '_append_job_log', lambda *args: None)
    monkeypatch.setattr(core.MARKET_PULSE_SERVICE, 'payload', lambda: {'level': 'unknown'})

    import webui.services.market_seasonality_service as seasonality

    monkeypatch.setattr(seasonality, 'market_calendar_context', lambda **kwargs: {})

    import analysis.decision_framework as decision_framework

    monkeypatch.setattr(
        decision_framework, 'build_decision_assessment',
        lambda data, pulse: {
            'score': score,
            'score_status': score_status,
            'score_contract_version': 'synthetic-score-v1',
            'partial_score': partial_score,
            'partial_score_weight_pct': 40 if partial_score is not None else None,
            'risk': 0,
            'coverage_pct': {
                'information_sentiment': 100 if score_status == 'full' else 50,
                'technical': 100 if score_status == 'full' else 50,
                'market_cycle': 100 if score_status == 'full' else 0,
            },
            'components': {}, 'risk_factors': [],
        },
    )

    monkeypatch.setattr(core.SCORING_HEALTH_SERVICE, '_load_frame', lambda: (pd.DataFrame(), 'test'))
    monkeypatch.setattr(core.SCORING_HEALTH_SERVICE, 'prepare_direction_history', lambda history: None)

    def capture_directional_forecast(code, effective_score, history):
        direction_calls.append((code, effective_score, history))
        if effective_score is None:
            return {
                'available': False, 'up_pct': None, 'down_pct': None, 'flat_pct': None,
                'direction_hit_pct': None, 'sample_count': 0, 'basis': '',
            }
        return {
            'available': True, 'up_pct': 62.5, 'down_pct': 25.0, 'flat_pct': 12.5,
            'direction_hit_pct': 62.5, 'sample_count': 40, 'basis': 'B级历史回测',
        }

    monkeypatch.setattr(
        core.SCORING_HEALTH_SERVICE, 'directional_forecast', capture_directional_forecast,
    )

    core._run_batch_analysis_job(
        'direction-score-regression',
        {
            'max_concurrent': 1, 'collection_timeout': 1, 'scoring_timeout': 1,
            'stock_codes': ['600460'], 'data_types': [], 'filter_strategy': 'all',
            'skip_scoring': False, 'update_recommendations': False,
        },
    )

    assert job_updates[-1]['status'] == 'finished', job_updates[-1]
    assert len(saved_results) == 1
    assert len(direction_calls) == 1
    assert direction_calls[0][0] == '600460'
    assert direction_calls[0][1] == expected_direction_score

    saved_frame, saved_details = saved_results[0]
    if score_status == 'full':
        assert saved_details['decision_assessments']['600460']['score'] == 72
        assert saved_frame.iloc[0]['研判分(未校准)'] == 72
        assert saved_frame.iloc[0]['5日上涨概率(历史)'] == 62.5
    else:
        assert saved_details['decision_assessments']['600460']['score'] is None
        assert pd.isna(saved_frame.iloc[0]['研判分(未校准)'])
        assert pd.isna(saved_frame.iloc[0]['5日上涨概率(历史)'])
        assert pd.isna(saved_frame.iloc[0]['5日下跌概率(历史)'])
        assert pd.isna(saved_frame.iloc[0]['5日平盘概率(历史)'])

