"""Offline account-worker integration. All market inputs are synthetic fixtures."""
from datetime import datetime, timedelta
import math
import socket
import threading
import time

import pandas as pd
import pytest


@pytest.fixture
def worker_env(tmp_path, monkeypatch):
    # Set all roots before importing business modules. No production paths or network.
    root = tmp_path / 'accounts-test'
    root.mkdir()
    for key, value in {
        'KRONOS_USER_DIR': root, 'KRONOS_SQLITE_PATH': root / 'fixture.sqlite',
        'EOD_CONTROL_STATE_PATH': root / 'control.json',
        'EOD_OUTPUT_ROOT': root / 'snapshots',
        'EOD_REQUEST_LEDGER_PATH': root / 'requests.jsonl',
        'LUMO_EOD_PORTFOLIO_REVIEW': '1', 'KRONOS_OFFLINE_TEST_MODE': '1',
        'LUMO_OFFLINE_MODE': '1',
    }.items():
        monkeypatch.setenv(key, str(value))
    attempts = []
    def guarded(original):
        def connect(sock, address):
            # Windows asyncio uses a loopback socket pair for its event loop.
            if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
                return original(sock, address)
            attempts.append(str(address))
            raise AssertionError('external network forbidden in isolated worker test')
        return connect
    monkeypatch.setattr(socket.socket, 'connect', guarded(socket.socket.connect))
    monkeypatch.setattr(socket.socket, 'connect_ex', guarded(socket.socket.connect_ex))

    from webui import core
    from webui.services.auth_service import AuthService
    from webui.services import eod_portfolio_review as eod
    from webui.services.user_context import user_scope, current_user_id
    from data_store import eod_control_state

    # These proxies use the same account factories as the application.
    monkeypatch.setattr(core, 'USER_ROOT', root)
    from webui.services.watchlist_service import WatchlistService
    watch_default = WatchlistService(root / 'config' / 'watchlist.json', legacy_paths=[])
    from webui.services.job_store import JobStore
    from webui.services.background_jobs import BackgroundJobService
    store_default = JobStore(root / 'data' / 'webui_jobs.sqlite')
    watch = core._AccountServiceProxy('WATCHLIST_SERVICE', watch_default,
        lambda uid: core._build_account_service('WATCHLIST_SERVICE', uid))
    stores = core._AccountServiceProxy('JOB_STORE', store_default,
        lambda uid: core._build_account_service('JOB_STORE', uid))
    jobs = core._AccountServiceProxy('JOB_SERVICE', BackgroundJobService(store_default),
        lambda uid: BackgroundJobService(stores.for_user(uid)))
    monkeypatch.setattr(core, 'WATCHLIST_SERVICE', watch)
    monkeypatch.setattr(core, 'JOB_STORE', stores)
    monkeypatch.setattr(core, 'JOB_SERVICE', jobs)
    auth = AuthService(root)
    legacy, _ = auth.register('legacy_fixture', 'fixture-password-legacy')
    a, _ = auth.register('account_a', 'fixture-password-aaa')
    b, _ = auth.register('account_b', 'fixture-password-bbb')
    assert legacy['id'] == 'legacy'
    a, b = a['id'], b['id']
    for uid, codes in [('legacy', ['600171']), (a, ['600460', '002617']),
                       (b, ['600460', '600576'])]:
        with user_scope(uid, root):
            for code in codes:
                watch.add(code, 'fixture')
    eod_control_state.write_control(True)
    now = datetime.fromisoformat('2026-10-27T17:10:00+08:00')
    monkeypatch.setattr('data_store.official_calendar.latest_completed_session', lambda _: '2026-10-27')
    monkeypatch.setattr('data_store.official_calendar.prospective_target_session', lambda *a, **k: '2026-10-28')
    frozen = dict(status='ready', snapshot_status='ready', snapshot_id='a' * 64,
                  cutoff_at='2026-10-27T17:00:00+08:00', rows=[])
    monkeypatch.setattr('data_store.frozen_review_identity.read_frozen_review_identity', lambda *a: frozen)
    yield dict(root=root, core=core, eod=eod, scope=user_scope, current=current_user_id,
               watch=watch, stores=stores, jobs=jobs, a=a, b=b, now=now,
               attempts=attempts, control=eod_control_state, frozen=frozen)
    assert attempts == []


def wait_job(env, uid, job_id):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with env['scope'](uid, env['root']):
            job = env['jobs'].get(job_id)
        if job and job['status'] not in ('queued', 'running'):
            return job
        time.sleep(.03)
    pytest.fail('isolated worker did not finish')


def test_real_worker_account_consent_and_reentry(worker_env, monkeypatch):
    env = worker_env
    eod, core, root = env['eod'], env['core'], env['root']
    a, b = env['a'], env['b']
    entered, release = threading.Event(), threading.Event()
    seen = []
    # Observe the real job entry. The real worker, account scope and core job run.
    original = core._run_batch_analysis_job
    def observe(job_id, params):
        seen.append((env['current'](), job_id, tuple(params['stock_codes'])))
        entered.set()
        assert release.wait(10)
        return original(job_id, params)
    monkeypatch.setattr(core, '_run_batch_analysis_job', observe)
    calls = []
    def blocked(codes, *args, **kwargs):
        calls.append((env['current'](), tuple(codes)))
        return dict(ready_count=0, blocked_count=len(codes), stocks={
            c: dict(status='blocked', reason='fixture_missing_qfq') for c in codes})
    monkeypatch.setattr('data_store.review_qfq_fallback.preflight_verified_qfq_for_review', blocked)
    assert eod.dispatch_enabled_accounts(core, now=env['now']) == []
    eod.account_preference(root, a, enabled=True)
    try:
        first = eod.dispatch_enabled_accounts(core, now=env['now'])
        assert entered.wait(10)
        assert [uid for uid, _ in first] == [a]
        jid = first[0][1]['job_id']
        assert eod.dispatch_enabled_accounts(core, now=env['now'])[0][1]['job_id'] == jid
        with env['scope'](b, root):
            assert env['jobs'].get(jid) is None
        assert len(seen) == 1
    finally:
        release.set()
    job = wait_job(env, a, jid)
    assert job['status'] == 'finished', job.get('error')
    assert job['result']['sample_receipts'] == {
        '002617': {'reason': 'fixture_missing_qfq'}, '600460': {'reason': 'fixture_missing_qfq'}}
    assert calls == [(a, ('002617', '600460'))]
    assert seen[0][0] == a
    eod.account_preference(root, a, enabled=False)
    eod.account_preference(root, b, enabled=True)
    second = eod.dispatch_enabled_accounts(core, now=env['now'])
    assert [uid for uid, _ in second] == [b]
    job_b = wait_job(env, b, second[0][1]['job_id'])
    assert job_b['status'] == 'finished', job_b.get('error')
    assert set(job_b['result']['sample_receipts']) == {'600460', '600576'}
    assert seen[-1][0] == b and len(seen) == 2
    assert env['stores'].for_user('legacy').watchlist_batches('20261027', 'legacy') == []
    eod.account_preference(root, 'legacy', enabled=True)
    both = dict(eod.dispatch_enabled_accounts(core, now=env['now']))
    legacy_job = wait_job(env, 'legacy', both['legacy']['job_id'])
    assert legacy_job['status'] == 'finished'
    assert set(legacy_job['result']['sample_receipts']) == {'600171'}
    assert seen[-1][0] == 'legacy'
    with env['scope'](a, root):
        assert env['jobs'].get(legacy_job['id']) is None
    env['control'].write_control(False)
    assert eod.dispatch_enabled_accounts(core, now=env['now']) == []
    # Polling never starts another worker or a QFQ preflight.
    with env['scope'](b, root):
        for _ in range(5):
            eod.dispatch(core, now=env['now'])
    assert len(calls) == 3 and len(seen) == 3


def test_disabled_queued_worker_is_not_executed(worker_env, monkeypatch):
    env = worker_env
    eod, core = env['eod'], env['core']
    entered, release = threading.Event(), threading.Event()
    original = eod._run
    executed = []
    def wait_before_run(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)
    monkeypatch.setattr(eod, '_run', wait_before_run)
    monkeypatch.setattr(core, '_run_batch_analysis_job', lambda *a: executed.append(a))
    eod.account_preference(env['root'], env['a'], enabled=True)
    try:
        result = eod.dispatch_enabled_accounts(core, now=env['now'])
        assert entered.wait(10)
        jid = result[0][1]['job_id']
        eod.account_preference(env['root'], env['a'], enabled=False)
    finally:
        release.set()
    job = wait_job(env, env['a'], jid)
    assert job['status'] == 'failed' and job['error'] == '自动归档已停用'
    assert executed == []


def test_changed_frozen_input_rejects_queued_job(worker_env, monkeypatch):
    env = worker_env
    entered, release = threading.Event(), threading.Event()
    original = env['core']._run_batch_analysis_job
    def wait_before_core(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)
    monkeypatch.setattr(env['core'], '_run_batch_analysis_job', wait_before_core)
    env['eod'].account_preference(env['root'], env['a'], enabled=True)
    try:
        result = env['eod'].dispatch_enabled_accounts(env['core'], now=env['now'])
        assert entered.wait(10)
        env['frozen']['snapshot_id'] = 'b' * 64
    finally:
        release.set()
    job = wait_job(env, env['a'], result[0][1]['job_id'])
    assert job['status'] == 'failed' and job['error'] == 'eod_review_snapshot_mismatch'
    assert not job.get('result')


def test_partial_real_archive_and_retry(worker_env, monkeypatch):
    """Synthetic prices and score computation; real batch, forecast and archive stores."""
    env = worker_env
    core, eod, root = env['core'], env['eod'], env['root']
    from analysis.quant_contracts import build_kline_input_contract
    from analysis.async_opportunity_scorer import AsyncOpportunityScorer
    from data_store.data_coverage_repo import payload_sha256
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services.paths import results_dir
    from webui.services.user_context import current_user_id

    day = '2026-10-27'
    cutoff = env['frozen']['cutoff_at']
    days = []
    cursor = datetime.fromisoformat(day).date()
    while len(days) < 41:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    rows = []
    for i, d in enumerate(reversed(days)):
        close = 30 * math.exp(.001*i + .003*math.sin(i/2.5))
        rows.append(dict(date=d, open=close*.999, high=close*1.01,
                         low=close*.99, close=close, volume=1000+i))
    frame = pd.DataFrame(rows).rename(columns={'date': 'timestamps'})
    digest = payload_sha256(frame)
    def ref(code):
        return dict(code=code, source='synthetic_test_fixture', trade_date=day,
            adjustment_mode='qfq', basis_reference_status='known',
            basis_reference=f'front_adjusted_as_of_{day}', data_as_of=day,
            input_sha256=digest, observation_cutoff_at=cutoff,
            observation_batch_refs=[dict(code=code, source='synthetic_test_fixture',
                batch_id='fixture-' + code, payload_sha256='b'*64,
                received_at='2026-10-27T16:59:00+08:00')])
    def fetch(code, **kwargs):
        payload = dict(code=code, period='daily', purpose='current_review', source='synthetic_test_fixture',
            price_adjustment='qfq', adjustment_contract=dict(adjustment_mode='qfq',
            basis_reference=f'front_adjusted_as_of_{day}'), market_input_ref=ref(code), records=rows,
            request_at='2026-10-27T16:58:00+08:00', received_at='2026-10-27T16:59:00+08:00',
            data_as_of=day, available=True, data_stale=False, permission_state='allowed',
            provisional=False, range_fill_persisted=True, range_latest_refreshed=True,
            range_coverage=dict(timeline_trusted=True, complete=True, coverage_status='complete',
                                persisted=True, latest_refreshed=True, gap_status='complete'))
        payload['input_contract'] = build_kline_input_contract(payload, request_at=env['now'])
        return payload, None
    def calendar(*, exchange, anchor_date, generated_at, **kwargs):
        cursor = datetime.fromisoformat(anchor_date).date()
        sessions = [anchor_date]
        while len(sessions) < 9:
            cursor += timedelta(days=1)
            if cursor.weekday() < 5:
                sessions.append(cursor.isoformat())
        return dict(exchange=exchange, source='synthetic_fixture', version='fixture-v1',
                    as_of=generated_at.isoformat(), covered_from=anchor_date,
                    covered_through=sessions[-1], open_dates=sessions, complete=True)
    def score(self, code):
        return dict(total_score=50, rating='fixture', scores={}, market_data_provenance=ref(code))
    monkeypatch.setattr(AsyncOpportunityScorer, '_score_base_sync', score)
    original_factory = core.build_review_orchestration_service
    def factory():
        return original_factory(kline_fetcher=fetch, clock=lambda: env['now'],
                                calendar_supplier=calendar)
    monkeypatch.setattr(core, 'build_review_orchestration_service', factory)
    preflights, score_scopes = [], []
    archive_reads = []
    original_lookup = DailyForecastRepository.target_forecasts_for_codes
    def lookup(self, *args, **kwargs):
        archive_reads.append(str(self.root))
        return original_lookup(self, *args, **kwargs)
    monkeypatch.setattr(DailyForecastRepository, 'target_forecasts_for_codes', lookup)
    ready = {'600460'}
    def preflight(codes, *args, **kwargs):
        preflights.append((current_user_id(), tuple(codes)))
        return dict(ready_count=sum(c in ready for c in codes),
            blocked_count=sum(c not in ready for c in codes), stocks={c: dict(
                status='already_complete' if c in ready else 'blocked', reason='fixture_missing_qfq') for c in codes})
    monkeypatch.setattr('data_store.review_qfq_fallback.preflight_verified_qfq_for_review', preflight)
    def observed_score(self, code):
        score_scopes.append((current_user_id(), code, threading.current_thread().name))
        return score(self, code)
    monkeypatch.setattr(AsyncOpportunityScorer, '_score_base_sync', observed_score)
    eod.account_preference(root, env['a'], enabled=True)
    with env['scope'](env['a'], root):
        env['watch'].add('600171', 'fixture')
    ready.add('600171')
    first = eod.dispatch_enabled_accounts(core, now=env['now'])[0][1]
    job = wait_job(env, env['a'], first['job_id'])
    assert job['status'] == 'finished', job.get('error')
    receipt = job['result']['sample_receipts']
    assert receipt['600460'].get('id'), (receipt, job['result'].get('daily_review_error'), job['logs'])
    assert receipt['002617']['reason'] == 'fixture_missing_qfq'
    with env['scope'](env['a'], root):
        saved_root = results_dir()
        assert saved_root == root / 'accounts' / env['a'] / 'results'
        saved = DailyForecastRepository(saved_root).get_forecast(receipt['600460']['id'])
        assert saved['code'] == '600460'
        status = eod.dispatch(core, now=env['now'])
        assert status['single_forecast_count'] == status['composite_count'] == 2
        assert status['pending'] == ['002617']
        reads_after_warmup = len(archive_reads)
        assert reads_after_warmup == 2  # submission and post-commit refresh
        for _ in range(5):
            assert eod.dispatch(core, now=env['now'])['pending'] == ['002617']
        assert len(archive_reads) == reads_after_warmup
    with env['scope'](env['b'], root):
        assert not DailyForecastRepository(results_dir()).target_forecasts_for_codes(
            ['600460'], ['2026-10-28'], anchor_date=day)['forecasts']
    assert all(uid == env['a'] for uid, _, _ in score_scopes)
    assert {code for _, code, _ in score_scopes} == {'600460', '600171'}
    assert all(name != threading.current_thread().name for _, _, name in score_scopes)
    # An unchanged automatic snapshot is not resubmitted. An explicit retry only includes the failure.
    assert not eod.dispatch_enabled_accounts(core, now=env['now'])[0][1]['running']
    ready.add('002617')
    with env['scope'](env['a'], root):
        retry = eod.dispatch(core, run=True, now=env['now'])
    second = wait_job(env, env['a'], retry['job_id'])
    assert second['status'] == 'finished', second.get('error')
    assert set(second['result']['sample_receipts']) == {'002617'}
    assert second['result']['sample_receipts']['002617'].get('id')
    with env['scope'](env['a'], root):
        final = eod.dispatch(core, now=env['now'])
        assert final['composite_count'] == final['single_forecast_count'] == 3
        assert not final['pending']
        assert DailyForecastRepository(saved_root).get_forecast(receipt['600460']['id']) == saved
    assert preflights == [(env['a'], ('002617', '600171', '600460')), (env['a'], ('002617',))]
    # Recreate account services over the same isolated persisted stores.
    from webui.services.background_jobs import BackgroundJobService
    fresh_stores = core._AccountServiceProxy('JOB_STORE', env['stores'].for_user('legacy'),
        lambda uid: core._build_account_service('JOB_STORE', uid))
    fresh_jobs = core._AccountServiceProxy('JOB_SERVICE', BackgroundJobService(fresh_stores.for_user('legacy')),
        lambda uid: BackgroundJobService(fresh_stores.for_user(uid)))
    monkeypatch.setattr(core, 'JOB_STORE', fresh_stores)
    monkeypatch.setattr(core, 'JOB_SERVICE', fresh_jobs)
    eod._ARCHIVE_CACHE.clear()
    restored = eod.dispatch_enabled_accounts(core, now=env['now'])[0][1]
    assert restored['composite_count'] == restored['single_forecast_count'] == 3
    assert not restored['running'] and not restored['pending']
    assert len(preflights) == 2
