import pandas as pd
from data_store import connection, data_coverage_repo, daily_market_data_service as service
from tests.test_daily_market_data_service import local, save, CONTRACT


def test_incomplete_canonical_reads_complete_observation_without_mixing_or_fetch(local,monkeypatch):
    save(['09','11','12'])
    full=pd.DataFrame([{'timestamps':f'2026-11-{day} 00:00:00','open':20,'high':21,
                       'low':19,'close':20,'volume':100,'amount':2000} for day in ['09','10','11','12']])
    receipt=data_coverage_repo.record_observation_only(
        code='600036',frequency='1d',source='sina',adjustment_contract=CONTRACT,
        requested_start='20261109',requested_end='20261112',received_at='2026-11-12T09:00:00Z',frame=full)
    monkeypatch.setattr(service,'fetch_source_daily',lambda *a,**kw: (_ for _ in ()).throw(AssertionError('unexpected fetch')))
    frame,meta=service.get_daily('600036','20261109','20261112',allow_fetch=False)
    assert frame['close'].tolist()==[20]*4
    assert meta['adjustment_contract']['_cache_storage']=='immutable_observation'
    assert meta['adjustment_contract']['_observation_batches']
    rows=connection.get_conn().execute("select close from ohlcv where code='600036' order by ts").fetchall()
    assert [row[0] for row in rows]==[10]*3


def test_local_cache_read_does_not_run_schema_ddl(local, monkeypatch):
    save(['09','10','11','12'])
    def forbid(*args, **kwargs):
        raise AssertionError('read path attempted schema initialization')
    monkeypatch.setattr(data_coverage_repo, '_ensure_tables', forbid)
    frame,expected,contract=service._local('600036','2026-11-09','2026-11-12','current_review')
    assert len(frame)==len(expected)==4


def test_absent_local_cache_read_does_not_create_database(local, monkeypatch, tmp_path):
    target=tmp_path/'missing.sqlite'
    monkeypatch.setenv('KRONOS_SQLITE_PATH',str(target))
    assert service._local('600036','2026-11-09','2026-11-12','current_review') is None
    assert not target.exists()


def test_readonly_resolver_keeps_active_account_ahead_of_shared_db(monkeypatch, tmp_path):
    monkeypatch.setenv('KRONOS_USER_DIR',str(tmp_path))
    monkeypatch.setenv('KRONOS_SQLITE_PATH',str(tmp_path/'shared.sqlite'))
    monkeypatch.setattr('webui.services.user_context.current_user_id',lambda:'account-a')
    assert connection.readonly_db_path()==tmp_path/'accounts'/'account-a'/'data'/'lumo_data.sqlite'
    monkeypatch.setattr('webui.services.user_context.current_user_id',lambda:'legacy')
    assert connection.readonly_db_path()==tmp_path/'shared.sqlite'


def test_missing_calendar_is_resolved_without_writing_during_cache_read(local,monkeypatch):
    save(['09','10','11','12'])
    connection.get_conn().execute('DELETE FROM trade_calendar')
    def forbid(*args,**kwargs):
        raise AssertionError('calendar write attempted during local cache read')
    monkeypatch.setattr('data_store.official_calendar.ensure_official_calendar',forbid)
    frame,expected,contract=service._local('600036','2026-11-09','2026-11-12','current_review')
    assert len(frame)==len(expected)==4
    assert connection.get_conn().execute('SELECT COUNT(*) FROM trade_calendar').fetchone()[0]==0
