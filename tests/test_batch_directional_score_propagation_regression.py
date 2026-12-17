"""Batch direction-frequency history must use the current formal assessment score."""
from types import SimpleNamespace
import sys

import pandas as pd
from tests.test_source_access_settings import app_module


def test_current_batch_drops_retired_score_and_historical_probability_columns(app_module, monkeypatch):
    core = app_module.webui_core
    job_updates = []
    saved_results = []

    from webui.services import daily_review_batch_service

    monkeypatch.setattr(
        daily_review_batch_service.DailyReviewBatchService, 'run',
        lambda self, **kwargs: {
            'manifest': {'cohort_id': kwargs['cohort_id'], 'manifest_sha256': 'd' * 64},
            'counts': {'requested': 1, 'completed': 1},
            'by_code': {
                '600460': {
                    'candidate_diagnostics': {
                        'knowledge_graph_archive': {'status': 'candidate_model_not_supplied'},
                    },
                },
            },
        },
    )
    monkeypatch.setattr(
        core, 'build_review_orchestration_service',
        lambda **kwargs: SimpleNamespace(
            repository=None, run_review=None, candidate_model_snapshot_id=None,
        ),
    )

    from webui.services import stock_push_service

    monkeypatch.setattr(stock_push_service, 'has_minimum_support', lambda evidence: True)
    monkeypatch.setattr(
        core.STOCK_PUSH_SERVICE, 'config',
        lambda: stock_push_service.DEFAULT_CONFIG.copy(),
    )

    frame = pd.DataFrame([{
        '股票代码': '600460', '股票名称': '士兰微',
        '综合评分': 60, '评级': 'A', '研判分(未校准)': 72,
        '部分研判分(可用分项)': 48, '部分研判有效权重(%)': 40,
        '5日上涨概率(历史)': 62.5, '5日下跌概率(历史)': 25.0,
        '5日平盘概率(历史)': 12.5, '过滤状态': '通过',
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
    monkeypatch.setattr(
        core, '_collect_target_day_identity_evidence',
        lambda codes, day: ({}, {
            'status': 'fixture_unavailable', 'adapter_status': 'fixture_unavailable',
            'reason': 'isolated regression; no adapter calls',
            'target_day': day, 'requested_count': len(codes), 'evidence_count': 0,
        }),
    )
    monkeypatch.setattr(
        core.WATCHLIST_SERVICE, 'quotes',
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('external quote call in offline test')),
    )

    import webui.services.market_seasonality_service as seasonality

    monkeypatch.setattr(seasonality, 'market_calendar_context', lambda **kwargs: {})

    core._run_batch_analysis_job(
        'direction-score-regression',
        {
            'max_concurrent': 1, 'collection_timeout': 1, 'scoring_timeout': 1,
            'stock_codes': ['600460'], 'stock_names': {'600460': '士兰微'},
            'data_types': [], 'filter_strategy': 'all',
            'skip_scoring': False, 'update_recommendations': False,
        },
    )

    assert job_updates[-1]['status'] == 'finished', job_updates[-1]
    assert len(saved_results) == 1
    saved_frame, saved_details = saved_results[0]
    retired_columns = {
        '综合评分', '评级', '研判分(未校准)', '部分研判分(可用分项)',
        '部分研判有效权重(%)', '5日上涨概率(历史)', '5日下跌概率(历史)',
        '5日平盘概率(历史)',
    }
    assert retired_columns.isdisjoint(saved_frame.columns)
    assert 'decision_assessments' not in saved_details
    assert saved_details['daily_reviews']['by_code']['600460']['candidate_diagnostics'][
        'knowledge_graph_archive'
    ]['status'] == 'candidate_model_not_supplied'

