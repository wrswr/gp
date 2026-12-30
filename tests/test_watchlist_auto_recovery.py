"""Offline checks for the automatic watchlist path. Never use live providers."""
import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
from datetime import datetime
import sqlite3
from webui.services import eod_portfolio_review as review
from webui.services.job_store import JobStore
from analysis import forecast_track_service as tracks
from scripts import eod_collector_scheduler as scheduler
from webui.services.capture_kline_service import StockKlineService


class TestRecovery(unittest.TestCase):
    def test_replay_only_verified_matching_eod_cutoff(self):
        base = '2026-12-28T09:53:06Z'
        stamp = '2026-12-28T11:51:01+00:00'
        now = datetime.fromisoformat('2026-12-29T10:20:00+08:00')
        plan = dict(snapshot='one', cutoff=base, review_cutoff=stamp, codes=['600596'])
        check = dict(trade_date='2026-12-28', observation_cutoff_at=stamp,
                     stocks={'600596': dict(status='already_complete')})
        job = dict(plan=plan, status='finished', result=dict(qfq_preflight=check))
        def replay():
            return review.verified_review_cutoff([job], 'one', base, '2026-12-28', ['600596'], now)
        self.assertEqual(replay(), stamp)
        for obj, key, value in [(plan,'snapshot','other'), (plan,'codes',[]),
                                (job,'status','failed'), (check,'stocks',{}),
                                (check,'observation_cutoff_at',base)]:
            with patch.dict(obj, {key:value}):
                self.assertEqual(replay(), base)
        for invalid in ['2026-12-28T16:00:00Z', '2026-12-28T08:00:00Z', 'invalid']:
            plan['review_cutoff'] = check['observation_cutoff_at'] = invalid
            self.assertEqual(replay(), base)

    def test_separate_observation(self):
        f = dict(snapshot_id='one', cutoff_at='2026-12-23T08:37:00Z')
        now = datetime.fromisoformat('2026-12-23T17:30:00+08:00')
        row = dict(end='20261223', complete=True, latest_batch_received_at='2026-12-23T09:07:00Z')
        q = dict(trade_date='2026-12-23', available_for_next_freeze_codes=['600460'],
                 next_freeze_window_coverage_by_code={'600460':row})
        detail = dict(manifest=dict(snapshot_id='one'), qfq_coverage=q)
        with patch('data_store.eod_control_state.read_worker_status',return_value=dict(last_result_detail=detail)):
            def cutoff():
                return review._refresh_cutoff(f, '2026-12-23', now, ['600460'])
            self.assertEqual(cutoff(), '2026-12-23T09:07:00+00:00')
            detail['manifest']['snapshot_id'] = 'other'
            self.assertEqual(cutoff(),f['cutoff_at'])
            detail['manifest']['snapshot_id'] = 'one'
            row['latest_batch_received_at'] = '2026-12-23T10:00:00Z'
            self.assertEqual(cutoff(), f['cutoff_at'])

    def test_partial_retry(self):
        q = dict(status='blocked',blocked_codes=['600460'])
        result = dict(status='ready',qfq_coverage=q)
        self.assertFalse(scheduler._pending_qfq_refresh(result))
        result['auxiliary_datasets']={'review_qfq_fallback':{'stocks':{
            '600460': {'attempts':[dict(status='rate_limited_cooldown')]}}}}
        self.assertTrue(scheduler._eod_retry_assessment(result)['retryable'])
        result.pop('auxiliary_datasets')
        q['available_for_next_freeze_codes']=['600031']
        self.assertTrue(scheduler._eod_retry_assessment(result)['retryable'])

    def test_scope_and_receipt(self):
        with TemporaryDirectory() as tmp:
            store=JobStore(Path(tmp)/'jobs.sqlite')
            job = dict(id='watch1', type='batch_analysis', scope_id='anonymous',
                       params={'_eod_review':dict(day='20261223',codes=['600460']),
                               'eod_review_key':'watch1'})
            for expected in (True,False):
                self.assertEqual(store.create_or_get_idempotent(job,key_name='eod_review_key',
                                 key_value='watch1')[1],expected)
            self.assertEqual(len(store.watchlist_batches('20261223','anonymous')),1)
            self.assertFalse(store.watchlist_batches('20261223','legacy'))
            self.assertNotEqual(review._preference_path(tmp,'legacy'),review._preference_path(tmp,'local_default'))

    def test_bars_and_wrong_anchor(self):
        c=sqlite3.connect(':memory:')
        c.row_factory=sqlite3.Row
        c.execute('create table market_daily(ts_code, trade_date, open, high, low, close, vol)')
        c.executemany("insert into market_daily values(?, ?, 1, 1, 1, 1, 1)", [
            ('600460.SH','20261222'), ('600460','20261222'),
            ('600460.SH','20261221'), ('600460.OTHER','20261220'),
            ('600461.SH','20261219'),
        ])
        self.assertEqual(len(tracks._load_daily_bars(c,'600460')),2)
        with patch.object(tracks,'_connect',return_value=c):
            self.assertFalse(tracks.get_stock_forecast_track('600460','2026-12-23')['success'])

    def test_chart_sample_archive_is_immutable_and_target_bound(self):
        c=sqlite3.connect(':memory:')
        c.row_factory=sqlite3.Row
        c.execute('''create table stock_forecast_tracks(
            code text, anchor_date text, created_at text, source text, direction text,
            anchor_close real, target_1d real, target_2d real, target_3d real,
            support_price real, resistance_price real, summary text)''')
        c.execute('''insert into stock_forecast_tracks values(
            '600460','2026-12-23','2026-12-23 17:40:15','composite_review','偏强',
            5.70,5.80,5.89,5.96,5.22,5.97,'unit test')''')
        now=datetime.fromisoformat('2026-12-23T18:00:00+08:00')
        with patch('data_store.official_calendar.latest_completed_session',return_value='2026-12-23'), \
             patch('data_store.official_calendar.prospective_target_session',return_value='2026-12-24'):
            saved=tracks._archive_chart_samples(c,['600460'],'2026-12-23','2026-12-24',now)
            self.assertEqual(saved,['600460'])
            c.execute("update stock_forecast_tracks set target_1d=9.99 where code='600460'")
            tracks._archive_chart_samples(c,['600460'],'2026-12-23','2026-12-24',now)
            row=c.execute('select * from watchlist_chart_samples_v1').fetchone()
        self.assertEqual(row['target_date'],'2026-12-24')
        self.assertEqual(row['target_1d'],5.80)
        self.assertEqual(row['direction'],'偏强')

    def test_frozen_kline_contract_hash_is_built(self):
        service=StockKlineService(Path('/tmp'))
        payload={'code':'600460','period':'daily','purpose':'current_review',
                 'records':[{'date':'2026-12-22','open':5.50,'high':5.60,'low':5.40,
                             'close':5.55,'volume':1000,'amount':5500},
                            {'date':'2026-12-23','open':5.55,'high':5.62,'low':5.50,
                             'close':5.58,'volume':1100,'amount':6100}],
                 'market_input_ref':{'code':'600460','trade_date':'2026-12-23'}}
        with patch.object(service,'_get_payload_impl',return_value=(payload,None)), \
             patch('analysis.quant_contracts.build_kline_input_contract',return_value={'schema_version':'test'}):
            result,error=service.get_payload(
                '600460',period='daily',limit=500,purpose='current_review',local_only=True,
                observation_cutoff_at='2026-12-23T09:56:15+00:00',expected_trade_date='2026-12-23')
        self.assertIsNone(error)
        self.assertEqual(result['input_contract'],{'schema_version':'test'})
        self.assertEqual(len(result['market_input_ref']['input_sha256']),64)


if __name__ == '__main__':
    unittest.main()
