"""Offline scan accounting; all codes and evidence below are test fixtures."""
from webui.services.market_scan_accounting import (
    account_market_review, candidate_manifest_status, market_input_coverage, may_publish_market_scan,
)


def row(code, status='已生成评分', **extra):
    return {'股票代码': code, '研判处理状态': status, **extra}


def test_full_partial_failed_and_duplicate_results():
    full = account_market_review(['A', 'B'], ['B'], [row('A'), row('B', '已生成评分，未通过原筛选')], [])
    assert full['complete'] and full['candidate_scored_count'] == 1
    assert full['formal_qualified_count'] == 0
    partial = account_market_review(['A', 'B'], ['B'], [row('A'), row('B', '评分异常', 过滤状态='通过')], ['B'])
    assert not partial['complete'] and partial['formal_qualified_count'] == 0
    assert partial['unscored_reasons']['B'] == '评分异常'
    duplicate = account_market_review(['A', 'B'], ['B'], [row('A'), row('B'), row('B')], ['B'])
    assert not duplicate['complete'] and duplicate['scored_count'] == 1
    assert duplicate['unscored_reasons']['B'] == '重复结果，待核'
    assert account_market_review(['A'], ['B'], [row('A')], [])['complete'] is False


def test_independent_input_denominators_and_publish_barrier():
    checks = {'stocks': {
        'A': {'market_status': 'verified', 'identity_status': 'unverified'},
        'B': {'market_status': 'verified', 'identity_status': 'verified_non_st'},
    }}
    coverage = market_input_coverage(['A', 'B', 'C'], checks)
    assert coverage['target_count'] == 3 and coverage['qfq_verified_count'] == 2
    assert coverage['identity_verified_count'] == coverage['both_verified_count'] == 1
    assert coverage['unchecked_count'] == 1
    codes = ['600460', '600576']
    complete = account_market_review(codes, codes, [row(code) for code in codes], [])
    scan = {'status': 'complete', 'candidate_count': 2}
    assert not may_publish_market_scan(scan, complete, candidate_codes=codes, input_coverage=coverage)
    ready = market_input_coverage(codes, {'stocks': {
        code: {'market_status': 'verified', 'identity_status': 'verified_non_st'} for code in codes
    }})
    assert may_publish_market_scan(scan, complete, candidate_codes=codes, input_coverage=ready)
    for status in ('unavailable', 'coverage_unverified', 'incomplete', 'failed'):
        assert not may_publish_market_scan({**scan, 'status': status}, complete,
                                          candidate_codes=codes, input_coverage=ready)
    assert not may_publish_market_scan(scan, complete, candidate_codes=None, input_coverage=ready)
    assert not may_publish_market_scan(scan, complete, candidate_codes=codes,
        input_coverage=market_input_coverage(['B'], checks))
    assert may_publish_market_scan({}, complete)  # non-market review
    assert market_input_coverage(['A'], None) is None


def test_zero_candidates_is_not_source_failure_or_formal_selection():
    result = account_market_review(['A'], [], [row('A')], ['A'])
    assert result['complete'] and result['candidate_qualified_count'] == 0
    assert not account_market_review([], [], [], [])['complete']
    assert not may_publish_market_scan({'status': 'unavailable'}, result,
                                      candidate_codes=[],
                                      input_coverage=market_input_coverage([], {'stocks': {}}))


def test_truncated_duplicate_invalid_and_true_empty_candidate_manifests():
    scan = {'status': 'complete', 'candidate_count': 5}
    codes = ['600001', '600002', '600003', '600004', '600005']
    assert candidate_manifest_status(scan, codes) == 'verified'
    assert candidate_manifest_status(scan, []) == 'candidate_count_mismatch'
    assert candidate_manifest_status(scan, codes[:4]) == 'candidate_count_mismatch'
    assert candidate_manifest_status(scan, [*codes[:4], codes[0]]) == 'duplicate_candidate_code'
    assert candidate_manifest_status(scan, [*codes[:4], 'bad']) == 'invalid_candidate_code'
    partial = account_market_review(codes[:4], codes[:4], [row(code) for code in codes[:4]], [])
    partial_inputs = market_input_coverage(codes[:4], {'stocks': {
        code: {'market_status': 'verified', 'identity_status': 'verified_non_st'} for code in codes[:4]
    }})
    assert not may_publish_market_scan(scan, partial, candidate_codes=codes[:4], input_coverage=partial_inputs)
    assert candidate_manifest_status({'candidate_count': 0}, []) == 'verified'
    empty = account_market_review([], [], [], [])
    inputs = market_input_coverage([], {'stocks': {}})
    assert not may_publish_market_scan(scan, empty, candidate_codes=[], input_coverage=inputs)
    assert may_publish_market_scan({'status': 'complete', 'candidate_count': 0}, empty,
                                   candidate_codes=[], input_coverage=inputs)


def test_last_successful_market_snapshot_is_not_replaced_by_submitted_batch(tmp_path):
    from datetime import datetime
    from webui.services.stock_push_service import StockPushService

    service = StockPushService(tmp_path / 'config.json', tmp_path / 'state.json',
                               now_fn=lambda: datetime(2026, 12, 15, 16, 0))
    assert service.snapshot()['last_full_market_scan_id'] is None
    service.promote_assessed([], batch_id='market-1', force=True, replace_snapshot=True,
                             scan_scope='full_market', review_mode='batch')
    service.promote_assessed([], batch_id='manual-list-2', force=True, replace_snapshot=False,
                             scan_scope='submitted_batch', review_mode='batch')
    snapshot = service.snapshot()
    assert snapshot['last_full_market_scan_id'] == 'market-1'
    assert snapshot['last_full_market_scan_at'] == '2026-12-15 16:00:00'
    assert snapshot['scan_scope'] == 'submitted_batch'
