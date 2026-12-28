import json
from datetime import datetime
from types import SimpleNamespace
from webui.services.eod_portfolio_review import dispatch, receipts, SH
from webui.services.job_store import JobStore
from webui.services.background_jobs import BackgroundJobService
from webui.services.watchlist_service import WatchlistService
from data_store import eod_control_state as state


def test_dynamic_watchlist(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    monkeypatch.setenv("EOD_INCLUDE_WATCHLIST","1")
    monkeypatch.setenv("EOD_ROSTER_PATH", str(tmp_path / "expected.json"))
    state.roster_path().write_text('["600460.SH"]')
    watch = WatchlistService(tmp_path / "config/watchlist.json")
    watch.add("600460", "士兰微")
    watch.add("002617", "露笑科技")
    assert [r["ts_code"] for r in state.resolve_expected_roster("20261216")[0]] == ["600460.SH","002617.SZ"]
    watch.remove("002617")
    assert len(state.resolve_expected_roster("20261216")[0]) == 1
    assert json.loads(state.roster_path().read_text()) == ["600460.SH"]


def test_receipts_and_retry(tmp_path, monkeypatch):
    now = datetime(2026,12,16,17,tzinfo=SH)
    store = JobStore(tmp_path / "jobs.sqlite")
    jobs = BackgroundJobService(store, sanitizer=lambda x:x)
    monkeypatch.setattr(jobs,"_launch_worker",lambda *a:None)
    items = []
    core = SimpleNamespace(JOB_STORE=store, JOB_SERVICE=jobs,
        WATCHLIST_SERVICE=SimpleNamespace(list_items=lambda:items),
        ANALYSIS_JOB_PARSER=SimpleNamespace(batch_params=lambda p:(p,None)))
    def run():
        return dispatch(core, run=True, now=now)
    assert run()["total"] == 0
    items.extend([dict(code=c) for c in ["600460","002617","300001"]])
    assert not dispatch(core,run=True,now=now.replace(hour=14))["running"]
    monkeypatch.setattr("data_store.official_calendar.latest_completed_session",lambda t:"2026-12-16")
    monkeypatch.setattr("data_store.official_calendar.prospective_target_session",lambda *a, **kw:"2026-12-17")
    f=dict(status="ready",snapshot_status="blocked",snapshot_id="a"*64,rows=[],cutoff_at=now.isoformat())
    monkeypatch.setattr("data_store.frozen_review_identity.read_frozen_review_identity",lambda *a:f)
    assert not run()["running"]
    f.update(snapshot_status="ready")
    monkeypatch.setattr("webui.services.stock_push_service.normalize_security_identity_batch",lambda *a,**kw:({},{}))
    monkeypatch.setattr("webui.services.eod_portfolio_review._saved_forecasts",
                        lambda *a, **kw: ({}, {}))
    first=run()
    assert first["job_id"] == run()["job_id"]
    assert "300001" in first["skipped"]
    assert store.get(first["job_id"])["params"]["stock_codes"] == ["002617", "600460"]
    assert store.get(first["job_id"])["params"]["save_prediction_history"] is False
    r=receipts(["600460"],dict(zip(["600460"],[dict(code="600460",success=True,
        persistence={"status":"saved"},daily_forecast={"forecast_id":"id1"})])))
    store.update(first["job_id"],status="finished",result={"sample_receipts":r})
    monkeypatch.setattr("webui.services.eod_portfolio_review._saved_forecasts",
                        lambda *a, **kw: ({"600460": "id1"}, {"id1": "600460"}))
    f['snapshot_id'] = 'b'*64
    second=dispatch(core,run=True,automatic=True,now=now)
    assert second["saved"] == ["600460"]
    assert store.get(second["job_id"])["params"]["stock_codes"] == ["002617"]
    store.update(second["job_id"],status="failed",error="failed")
    assert not dispatch(core,run=True,automatic=True,now=now)["running"]
    assert run()["job_id"] != second["job_id"]


def test_standalone_forecast_does_not_complete_composite(tmp_path, monkeypatch):
    now = datetime(2026, 12, 16, 17, tzinfo=SH)
    store = JobStore(tmp_path / 'jobs.sqlite')
    jobs = BackgroundJobService(store)
    monkeypatch.setattr(jobs, '_launch_worker', lambda *a: None)
    calls = []
    monkeypatch.setattr('webui.services.eod_portfolio_review._saved_forecasts',
                        lambda *a, **kw: ({'600460': 'standalone'}, {'standalone': '600460'}))
    monkeypatch.setattr('analysis.forecast_track_service.saved_forecast_track_codes',
                        lambda *a, **kw: [])
    monkeypatch.setattr('data_store.official_calendar.latest_completed_session', lambda t: '2026-12-16')
    monkeypatch.setattr('data_store.official_calendar.prospective_target_session', lambda *a, **kw: '2026-12-17')
    def frozen(*args):
        calls.append(args)
        return dict(status='ready', snapshot_status='ready', snapshot_id='a'*64, cutoff_at=now.isoformat())
    monkeypatch.setattr('data_store.frozen_review_identity.read_frozen_review_identity', frozen)
    core = SimpleNamespace(JOB_STORE=store, JOB_SERVICE=jobs,
        WATCHLIST_SERVICE=SimpleNamespace(list_items=lambda: [dict(code='600460')]),
        ANALYSIS_JOB_PARSER=SimpleNamespace(batch_params=lambda p: (p, None)))
    status = dispatch(core, now=now)
    assert status['single_forecast_count'] == 1 and status['composite_count'] == 0
    assert status['track_forecast_count'] == 0
    assert status['track_forecast_status'] == 'available'
    assert not calls
    submitted = dispatch(core, run=True, now=now)
    assert submitted['running'] and len(calls) == 1
    assert dispatch(core, run=True, now=now)['job_id'] == submitted['job_id']


def test_saved_track_codes_are_read_separately_from_formal_forecast_archive(tmp_path, monkeypatch):
    import sqlite3
    from analysis.forecast_track_service import saved_forecast_track_codes

    database = tmp_path / 'lumo.sqlite'
    conn = sqlite3.connect(database)
    try:
        conn.execute('CREATE TABLE stock_forecast_tracks (code TEXT, anchor_date TEXT)')
        conn.executemany('INSERT INTO stock_forecast_tracks VALUES (?, ?)', [
            ('002617', '2026-12-22'),
            ('600460', '2026-12-22'),
            ('002617', '2026-12-23'),
        ])
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setenv('LUMO_DB_PATH', str(database))

    assert saved_forecast_track_codes(['002617.SZ', '600460'], '2026-12-22') == ['002617', '600460']
    assert saved_forecast_track_codes(['002617.SZ'], '2026-12-23') == ['002617']
    assert saved_forecast_track_codes(['600576'], '2026-12-22') == []


def test_running_watchlist_poll_reuses_archive_cache_until_batch_finishes(tmp_path, monkeypatch):
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services import eod_portfolio_review as review_module

    root = tmp_path / 'results'
    namespace = root / 'daily-forecast-v1'
    namespace.mkdir(parents=True)
    monkeypatch.setattr('webui.services.paths.results_dir', lambda: root)
    review_module._ARCHIVE_CACHE.clear()
    key = (str(root), ('600460',), '2026-12-23', '2026-12-24', None)
    cached = ({'600460': 'previously-verified'}, {'previously-verified': '600460'})
    review_module._ARCHIVE_CACHE[key] = (namespace.stat().st_mtime_ns, cached)
    (namespace / 'new-forecast-folder').mkdir()
    stat = namespace.stat()
    import os
    os.utime(namespace, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    calls = []

    def full_scan(_repository, _codes, _targets, **_kwargs):
        calls.append(True)
        return {'status': 'available', 'forecasts': [], 'verified_ids': {}}

    monkeypatch.setattr(DailyForecastRepository, 'target_forecasts_for_codes', full_scan)

    running = review_module._saved_forecasts(
        ['600460'], '2026-12-23', '2026-12-24', prefer_cached_during_write=True,
    )
    finished = review_module._saved_forecasts(
        ['600460'], '2026-12-23', '2026-12-24', prefer_cached_during_write=False,
    )

    assert running == cached
    assert finished == ({}, {})
    assert len(calls) == 1


def test_after_target_open_status_still_reports_archive_counts_without_submitting(tmp_path, monkeypatch):
    now = datetime(2026, 12, 23, 10, 0, tzinfo=SH)
    store = JobStore(tmp_path / 'jobs.sqlite')
    jobs = BackgroundJobService(store)
    monkeypatch.setattr(jobs, '_launch_worker', lambda *a: None)
    monkeypatch.setattr('data_store.official_calendar.latest_completed_session',
                        lambda _now: '2026-12-22')
    monkeypatch.setattr('data_store.official_calendar.prospective_target_session',
                        lambda *a, **kw: '2026-12-23')
    monkeypatch.setattr('webui.services.eod_portfolio_review._saved_forecasts',
                        lambda *a, **kw: ({}, {}))
    monkeypatch.setattr('analysis.forecast_track_service.saved_forecast_track_codes',
                        lambda *a, **kw: ['600460'])
    monkeypatch.setattr('data_store.frozen_review_identity.read_frozen_review_identity',
                        lambda *a: (_ for _ in ()).throw(AssertionError('late sample must not be submitted')))
    core = SimpleNamespace(JOB_STORE=store, JOB_SERVICE=jobs,
        WATCHLIST_SERVICE=SimpleNamespace(list_items=lambda: [dict(code='600460')]),
        ANALYSIS_JOB_PARSER=SimpleNamespace(batch_params=lambda p: (p, None)))

    status = dispatch(core, run=True, now=now)

    assert status['target_date'] == '2026-12-23'
    assert status['single_forecast_count'] == 0
    assert status['composite_count'] == 0
    assert status['track_forecast_count'] == 1
    assert status['pending'] == ['600460']
    assert status['message'] == '当日已开盘，不能补建当日预测样本'
    assert not store.watchlist_batches('20261222', jobs._scope_id())


def test_background_dispatch_requires_explicit_account_scope(tmp_path, monkeypatch):
    """Isolated account stores demonstrate the scheduler's current scope boundary."""
    import threading
    monkeypatch.setenv('KRONOS_USER_DIR', str(tmp_path))
    from webui import core as app_core
    from webui.services.user_context import user_scope

    monkeypatch.setenv('KRONOS_USER_DIR', str(tmp_path))
    monkeypatch.setattr(app_core, 'USER_ROOT', tmp_path)
    legacy_watch = WatchlistService(tmp_path / 'config/watchlist.json')
    legacy_watch.add('600460', 'legacy')
    legacy_store = JobStore(tmp_path / 'data/webui_jobs.sqlite')
    legacy_jobs = BackgroundJobService(legacy_store)
    watch = app_core._AccountServiceProxy('WATCHLIST_SERVICE', legacy_watch,
        lambda uid: app_core._build_account_service('WATCHLIST_SERVICE', uid))
    stores = app_core._AccountServiceProxy('JOB_STORE', legacy_store,
        lambda uid: app_core._build_account_service('JOB_STORE', uid))
    jobs = app_core._AccountServiceProxy('JOB_SERVICE', legacy_jobs,
        lambda uid: BackgroundJobService(stores.for_user(uid)))
    monkeypatch.setattr(BackgroundJobService, '_launch_worker', lambda *args: None)
    monkeypatch.setattr('webui.services.eod_portfolio_review._saved_forecasts',
                        lambda *a, **kw: ({}, {}))
    monkeypatch.setattr('data_store.official_calendar.latest_completed_session', lambda t: '2026-12-16')
    monkeypatch.setattr('data_store.official_calendar.prospective_target_session',
                        lambda *a, **kw: '2026-12-17')
    now = datetime(2026, 12, 16, 17, tzinfo=SH)
    monkeypatch.setattr('data_store.frozen_review_identity.read_frozen_review_identity',
                        lambda *a: dict(status='ready', snapshot_status='ready',
                                        snapshot_id='a'*64, cutoff_at=now.isoformat()))
    core = SimpleNamespace(USER_ROOT=tmp_path, WATCHLIST_SERVICE=watch, JOB_STORE=stores, JOB_SERVICE=jobs,
                           ANALYSIS_JOB_PARSER=SimpleNamespace(batch_params=lambda p: (p, None)))
    from webui.services.eod_portfolio_review import account_preference
    account_a, account_b = 'a'*32, 'b'*32
    for uid, code in [(account_a, '002617'), (account_b, '600576')]:
        account_preference(tmp_path, uid, enabled=True)
        with user_scope(uid, tmp_path):
            watch.list_items()  # initialize only the isolated account store
            watch.add(code, uid)
            result = dispatch(core, run=True, automatic=True, now=now)
            assert result['pending'] == [code]
            assert dispatch(core, run=True, automatic=True, now=now)['job_id'] == result['job_id']
            assert jobs.get(result['job_id'])['params']['stock_codes'] == [code]
    with user_scope(account_a, tmp_path):
        assert jobs.get(result['job_id']) is None  # account-b's job is not readable
    observed = []
    thread = threading.Thread(target=lambda: observed.append(dispatch(core, now=now)))
    thread.start()
    thread.join()
    assert observed[0]['pending'] == ['600460']  # no implicit account enrollment


def test_scheduled_dispatch_requires_account_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv('KRONOS_USER_DIR', str(tmp_path))
    from webui import core as app_core
    from webui.services.auth_service import AuthService
    from webui.services.eod_portfolio_review import account_preference, dispatch_enabled_accounts
    from webui.services.user_context import user_scope

    monkeypatch.setenv('KRONOS_USER_DIR', str(tmp_path))
    monkeypatch.setenv('LUMO_EOD_PORTFOLIO_REVIEW', '1')
    monkeypatch.setenv('EOD_CONTROL_STATE_PATH', str(tmp_path / 'control.json'))
    state.write_control(True)
    auth = AuthService(tmp_path)
    legacy, _ = auth.register('legacy_user', 'fixture-legacy-password')
    a, _ = auth.register('account_a', 'fixture-account-a-password')
    b, _ = auth.register('account_b', 'fixture-account-b-password')
    assert legacy['id'] == 'legacy'
    legacy_watch = WatchlistService(tmp_path / 'config/watchlist.json')
    legacy_watch.add('600460', 'legacy')
    legacy_store = JobStore(tmp_path / 'data/webui_jobs.sqlite')
    watch = app_core._AccountServiceProxy('WATCHLIST_SERVICE', legacy_watch,
        lambda uid: app_core._build_account_service('WATCHLIST_SERVICE', uid))
    stores = app_core._AccountServiceProxy('JOB_STORE', legacy_store,
        lambda uid: app_core._build_account_service('JOB_STORE', uid))
    jobs = app_core._AccountServiceProxy('JOB_SERVICE', BackgroundJobService(legacy_store),
        lambda uid: BackgroundJobService(stores.for_user(uid)))
    monkeypatch.setattr(BackgroundJobService, '_launch_worker', lambda *args: None)
    monkeypatch.setattr('webui.services.eod_portfolio_review._saved_forecasts', lambda *a, **kw: ({}, {}))
    monkeypatch.setattr('data_store.official_calendar.latest_completed_session', lambda t: '2026-12-16')
    monkeypatch.setattr('data_store.official_calendar.prospective_target_session',
                        lambda *a, **kw: '2026-12-17')
    now = datetime(2026, 12, 16, 17, tzinfo=SH)
    monkeypatch.setattr('data_store.frozen_review_identity.read_frozen_review_identity',
        lambda *a: dict(status='ready', snapshot_status='ready', snapshot_id='a'*64, cutoff_at=now.isoformat()))
    core = SimpleNamespace(USER_ROOT=tmp_path, WATCHLIST_SERVICE=watch, JOB_STORE=stores, JOB_SERVICE=jobs,
                           ANALYSIS_JOB_PARSER=SimpleNamespace(batch_params=lambda p: (p, None)))
    for user, code in [(a, '002617'), (b, '600576')]:
        with user_scope(user['id'], tmp_path):
            watch.add(code, 'fixture')
    assert dispatch_enabled_accounts(core, now=now) == []  # registration and watchlist imply no consent
    account_preference(tmp_path, a['id'], enabled=True)
    first = dispatch_enabled_accounts(core, now=now)
    assert [uid for uid, _ in first] == [a['id']]
    job_id = first[0][1]['job_id']
    with user_scope(a['id'], tmp_path):
        assert jobs.get(job_id)['params']['stock_codes'] == ['002617']
    with user_scope(b['id'], tmp_path):
        assert jobs.get(job_id) is None
    fresh_stores = app_core._AccountServiceProxy('JOB_STORE', JobStore(tmp_path / 'data/webui_jobs.sqlite'),
        lambda uid: app_core._build_account_service('JOB_STORE', uid))
    core.JOB_STORE = fresh_stores
    core.JOB_SERVICE = app_core._AccountServiceProxy('JOB_SERVICE', BackgroundJobService(fresh_stores.for_user('legacy')),
        lambda uid: BackgroundJobService(fresh_stores.for_user(uid)))
    assert dispatch_enabled_accounts(core, now=now)[0][1]['job_id'] == job_id  # fresh service instances
    account_preference(tmp_path, a['id'], enabled=False)
    assert dispatch_enabled_accounts(core, now=now) == []
    from webui.services.eod_portfolio_review import _run
    executed, updates = [], []
    core._run_batch_analysis_job = lambda *args: executed.append(args)
    core._update_job = lambda *args, **kw: updates.append(kw)
    with user_scope(a['id'], tmp_path):
        _run(core, job_id, {'_eod_review': {'automatic': True}})
    assert not executed and updates[-1]['error'] == '自动归档已停用'
    account_preference(tmp_path, b['id'], enabled=True)
    state.write_control(False)
    assert dispatch_enabled_accounts(core, now=now) == []
    state.write_control(True)
    account_preference(tmp_path, 'legacy', enabled=True)
    both = dict(dispatch_enabled_accounts(core, now=now))
    assert set(both) == {'legacy', b['id']}
    assert both['legacy']['pending'] == ['600460'] and both[b['id']]['pending'] == ['600576']


def test_unowned_legacy_dispatch_remains_separate(tmp_path, monkeypatch):
    from webui.services.eod_portfolio_review import dispatch_enabled_accounts
    from webui.services.user_context import current_user_id
    monkeypatch.setenv('KRONOS_USER_DIR', str(tmp_path))
    monkeypatch.setenv('LUMO_EOD_PORTFOLIO_REVIEW', '1')
    monkeypatch.setenv('EOD_CONTROL_STATE_PATH', str(tmp_path / 'control.json'))
    state.write_control(True)
    monkeypatch.setattr('webui.services.eod_portfolio_review.dispatch',
                        lambda core, **kw: {'scope': current_user_id()})
    assert dispatch_enabled_accounts(SimpleNamespace(USER_ROOT=tmp_path)) == [
        ('unowned_legacy', {'scope': None})]


def test_archive_diagnostics_separates_zero_return_baseline_and_same_day_eligibility(monkeypatch, tmp_path):
    from webui.services import eod_portfolio_review as review
    import data_store.daily_forecast_repo as repo_module

    target = "2026-12-28"
    class Repo:
        def __init__(self, _root):
            pass
        def target_forecasts_for_codes(self, codes, target_dates, **kwargs):
            assert codes == ["601838", "600292"]
            assert target_dates == [target]
            assert "model_id" not in kwargs
            assert kwargs["anchor_date"] == "2026-12-25"
            assert kwargs["require_same_day_generation"] is False
            return {"forecasts": [], "verified_models": {
                "b0-late": {"code": "601838", "target_date": target,
                    "model_id": "zero-return-b0-v1", "generated_at": "2026-12-27T11:29:00+08:00"},
                "b0-same-day": {"code": "600292", "target_date": target,
                    "model_id": "zero-return-b0-v1", "generated_at": "2026-12-25T08:01:00Z"},
                "other-same-day": {"code": "601838", "target_date": target,
                    "model_id": "separate-stock-model", "generated_at": "2026-12-25T08:02:00Z"},
            }}

    monkeypatch.setattr(repo_module, "DailyForecastRepository", Repo)
    monkeypatch.setattr("webui.services.paths.results_dir", lambda: tmp_path)
    result = review._forecast_archive_diagnostics(
        ["601838", "600292"], "2026-12-25", target, ["600292"],
    )
    assert result["status"] == "available"
    assert result["zero_return_baseline_saved_count"] == 2
    assert result["zero_return_baseline_same_day_eligible_count"] == 1
    assert result["zero_return_baseline_saved_but_not_same_day_eligible_count"] == 1
    assert result["zero_return_baseline_generated_on_other_day_count"] == 1
    assert result["other_single_forecast_saved_count"] == 1
    assert result["other_single_forecast_status"] == "available_target_scoped"
