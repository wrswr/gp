import datetime as dt
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from analysis.opportunity_scorer import OpportunityScorer
from data_store import eod_control_state, turnover_history_adapter as adapter, turnover_history_repo as repo
from scripts import eod_collector_scheduler as scheduler


def test_per_stock_response_time_and_frozen_readback(tmp_path, monkeypatch):
    monkeypatch.setenv('KRONOS_SQLITE_PATH', str(tmp_path / 'turnover.sqlite'))
    monkeypatch.setattr(adapter, 'require_source_rights', lambda *a, **kw: None)
    monkeypatch.setattr(eod_control_state, 'read_priority_roster', lambda: [])
    monkeypatch.setattr(scheduler, '_completed_session_error', lambda *a: None)
    clock = {'time': None, 'reads': []}

    class Clock:
        @staticmethod
        def now(tz):
            assert clock['time'] is not None
            clock['reads'].append(clock['time'])
            return clock['time']

    class Cursor:
        error_code = '0'
        def __init__(self, code):
            self.code, self.done = code, False
        def next(self):
            if self.done:
                clock['time'] = dt.datetime.fromisoformat(
                    '2026-12-14T08:29:59+00:00' if self.code == 'sh.600460'
                    else '2026-12-14T08:30:00.000001+00:00')
                return False
            self.done = True
            return True
        def get_row_data(self):
            return ['2026-12-14', '2.5', '1', '0'] if self.code != 'sz.002617' else []

    class BaoStock:
        login = staticmethod(lambda: SimpleNamespace(error_code='0'))
        logout = staticmethod(lambda: None)
        query_history_k_data_plus = staticmethod(lambda code, *a, **kw: Cursor(code))

    monkeypatch.setitem(sys.modules, 'baostock', BaoStock)
    monkeypatch.setattr(adapter, 'datetime', Clock)
    result = scheduler._collect_eod_turnover_rate('20261214', [
        {'code': '600460'}, {'code': '600576'}, {'code': '002617'}])
    assert result['observed'] == 2 and len(result['missing']) == 1
    assert len(clock['reads']) == 3
    frozen = scheduler._turnover_at_cutoff(result, '2026-12-14T16:30:00+08:00')
    assert frozen['collection_observed'] == 2
    assert frozen['cutoff_usable_codes'] == ['600460']
    assert frozen['cutoff_rejected_by_code']['600576'] == 'turnover_received_after_cutoff'
    assert frozen['status'] == 'partial'
    assert repo.read_turnover_series('600576', '2026-12-14', '2026-12-14', source='baostock')
    assert not repo.read_turnover_series('600576', '2026-12-14', '2026-12-14', source='baostock',
                                         received_at_cutoff='2026-12-14T08:30:00Z')
    later = scheduler._turnover_at_cutoff(result, '2026-12-14T08:30:01Z')
    assert later['cutoff_usable_codes'] == ['600460', '600576']
    assert scheduler._turnover_at_cutoff(result, '2026-12-14T16:30:00')['observed'] == 0


def test_frozen_liquidity_requires_twenty_on_time_observations(tmp_path, monkeypatch):
    monkeypatch.setenv('KRONOS_SQLITE_PATH', str(tmp_path / 'turnover.sqlite'))
    monkeypatch.setattr(adapter, 'require_source_rights', lambda *a, **kw: None)
    dates = pd.bdate_range('2026-11-17', periods=20).strftime('%Y-%m-%d').tolist()
    rows = [dict(code='600460', trade_date=day, as_of=day, turnover_rate=2.5,
                 source='baostock', unit='pct', contract_version=adapter.CONTRACT_VERSION,
                 received_at='2026-12-15T08:30:00.000001Z' if i == 19 else '2026-12-14T08:00:00Z')
            for i, day in enumerate(dates)]
    repo.upsert_turnover_rows(rows)
    frame = pd.DataFrame({'timestamps': dates, 'amount': [2e8] * 20, 'volume': [1e6] * 20})
    scorer = OpportunityScorer.__new__(OpportunityScorer)
    _, partial = scorer._score_liquidity('600460', frame, {}, received_at_cutoff='2026-12-15T08:30:00Z')
    _, complete = scorer._score_liquidity('600460', frame, {}, received_at_cutoff='2026-12-15T08:30:01Z')
    assert partial['turnover_observation_count'] == 19
    assert partial['turnover_evidence_status'] == 'missing'
    assert complete['turnover_observation_count'] == 20
    assert complete['turnover_evidence_status'] == 'verified'


def test_invalid_and_revised_observations_do_not_rewrite_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv('KRONOS_SQLITE_PATH', str(tmp_path / 'turnover.sqlite'))
    row = dict(code='600460', trade_date='2026-12-14', as_of='2026-12-14', turnover_rate=2.5,
               source='baostock', unit='pct', contract_version=adapter.CONTRACT_VERSION,
               received_at='2026-12-14T08:00:00Z')
    assert repo.upsert_turnover_rows([row])['written'] == 1
    revised = {**row, 'turnover_rate': 3.0, 'received_at': '2026-12-14T09:00:00Z'}
    result = repo.upsert_turnover_rows([revised, {**row, 'received_at': '2026-12-14T08:00:00'}])
    assert result['status'] == 'conflict' and result['written'] == 0 and result['skipped'] == 1
    stored = repo.read_turnover_series('600460', '2026-12-14', '2026-12-14')[0]
    assert stored['turnover_rate'] == 2.5 and stored['received_at'] == row['received_at']
    for change in ({'turnover_rate': float('nan')}, {'received_at': None}, {'unit': 'ratio'}, {'code': '600576'}):
        assert repo.turnover_observation_error({**row, **change}, '600460', '2026-12-14', adapter.CONTRACT_VERSION)


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('existing', [False, True])
def test_eod_batch_conflict_never_becomes_usable(tmp_path, monkeypatch, reverse, existing):
    monkeypatch.setenv('KRONOS_SQLITE_PATH', str(tmp_path / 'turnover.sqlite'))
    monkeypatch.setattr(eod_control_state, 'read_priority_roster', lambda: [])
    monkeypatch.setattr(scheduler, '_completed_session_error', lambda *a: None)
    def row(code, rate):
        return dict(code=code, trade_date='2026-12-14', as_of='2026-12-14', turnover_rate=rate,
                    source='baostock', unit='pct', contract_version=adapter.CONTRACT_VERSION,
                    received_at='2026-12-14T08:00:00Z')
    original = row('600460', 1.0)
    candidates = [row('600460', 2.0), row('600460', 3.0)]
    if reverse:
        candidates.reverse()
    candidates.extend([row('600576', 2.5), row('600576', 2.5)])
    def fetch(*args, **kwargs):
        if existing:
            # Simulate a concurrent insert after EOD's initial read.
            repo.upsert_turnover_rows([original])
        return dict(status='ready', rows=candidates, per_stock={})
    monkeypatch.setattr(adapter, 'fetch_baostock_turnover_history_batch', fetch)
    result = scheduler._collect_eod_turnover_rate('20261214', [{'code': '600460'}, {'code': '600576'}])
    assert result['status'] == 'partial' and result['observed'] == 1
    assert result['provider_outcomes_by_code']['600460']['status'] == 'stored_conflict'
    assert result['persistence_result']['conflicts'][0]['code'] == '600460'
    frozen = scheduler._turnover_at_cutoff(result, '2026-12-14T08:30:00Z')
    assert frozen['cutoff_usable_codes'] == ['600576']
    assert '600460' not in frozen['observations_by_code']
    saved = repo.read_turnover_series('600460', '2026-12-14', '2026-12-14', source='baostock')
    assert ([r['turnover_rate'] for r in saved] == [1.0]) if existing else not saved
    assert len(repo.read_turnover_series('600576', '2026-12-14', '2026-12-14', source='baostock')) == 1


def test_eod_existing_conflict_not_hidden_by_readback(tmp_path, monkeypatch):
    monkeypatch.setenv('KRONOS_SQLITE_PATH', str(tmp_path / 'turnover.sqlite'))
    monkeypatch.setattr(eod_control_state, 'read_priority_roster', lambda: [])
    monkeypatch.setattr(scheduler, '_completed_session_error', lambda *a: None)
    row = dict(code='600460', trade_date='2026-12-14', as_of='2026-12-14', turnover_rate=2.5,
               source='baostock', unit='pct', contract_version=adapter.CONTRACT_VERSION,
               received_at='2026-12-14T08:00:00Z')
    def fetch(*args, **kwargs):
        repo.upsert_turnover_rows([row])
        return {'status': 'ready', 'rows': [{**row, 'turnover_rate': 3.0}], 'per_stock': {}}
    monkeypatch.setattr(adapter, 'fetch_baostock_turnover_history_batch', fetch)
    result = scheduler._collect_eod_turnover_rate('20261214', [{'code': '600460'}])
    assert result['observed'] == 0 and result['status'] != 'complete'
    assert result['persistence_result']['conflicts'][0]['reason'] == 'conflicting_existing_observation'
    assert not scheduler._turnover_at_cutoff(result, '2026-12-14T08:30:00Z')['cutoff_usable_codes']
    assert repo.read_turnover_series('600460', '2026-12-14', '2026-12-14')[0]['turnover_rate'] == 2.5
