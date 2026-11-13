import pandas as pd
import pytest
from data_store import connection, data_coverage_repo, daily_market_data_service as service

CONTRACT={'provider':'sina_daily_kline','adjustment_mode':'raw',
          'basis_reference_status':'known','basis_reference':'unadjusted'}

@pytest.fixture
def local(monkeypatch,tmp_path):
    monkeypatch.setenv('KRONOS_SQLITE_PATH',str(tmp_path/'daily.sqlite'))
    connection.reset_for_testing()
    monkeypatch.setattr('data_store.source_rights_gate.require_source_rights',lambda *a,**kw:None)
    monkeypatch.setattr('data_store.ohlcv_fetch._daily_calendar_days',lambda *a: (['20261109','20261110','20261111','20261112'],True))
    yield
    connection.reset_for_testing()

def save(days):
    frame=pd.DataFrame([{'timestamps':f'2026-11-{day} 00:00:00','open':10,'high':11,
                         'low':9,'close':10,'volume':100,'amount':None} for day in days])
    data_coverage_repo.record_observation_and_merge(code='600036',frequency='1d',source='sina',
        adjustment_contract=CONTRACT,requested_start='20261109',requested_end='20261112',
        received_at='2026-11-12T08:30:00Z',frame=frame)

def test_complete_verified_cache_makes_no_network_call(local,monkeypatch):
    save(['09','10','11','12'])
    monkeypatch.setattr(service,'fetch_source_daily',lambda *a,**kw: pytest.fail('unexpected provider request'))
    frame,meta=service.get_daily('600036','20261109','20261112')
    assert len(frame)==4
    assert meta['cache_status']=='hit'
    assert meta['online_observed'] is False

def test_only_missing_session_is_requested_then_second_read_hits(local,monkeypatch):
    save(['09','11','12'])
    calls=[]
    def fetch(code,start,end,**kw):
        calls.append((start,end))
        return pd.DataFrame([{'timestamps':'2026-11-10 00:00:00','open':10,'high':11,'low':9,
            'close':10,'volume':100,'amount':None}]), {'source':'sina','adjustment_contract':CONTRACT,
            'received_at':'2026-11-12T08:30:00Z'}
    monkeypatch.setattr(service,'fetch_source_daily',fetch)
    frame,meta=service.get_daily('600036','20261109','20261112')
    assert calls==[('20261110','20261110')]
    assert len(frame)==4
    assert meta['cache_status']=='gaps_filled'
    assert service.get_daily('600036','20261109','20261112')[1]['cache_status']=='hit'
    assert len(calls)==1

def test_rights_denial_blocks_cache_reuse(local,monkeypatch):
    save(['09','10','11','12'])
    def deny(*a,**kw): raise PermissionError('denied')
    monkeypatch.setattr('data_store.source_rights_gate.require_source_rights',deny)
    with pytest.raises(PermissionError): service.get_daily('600036','20261109','20261112')

def test_eod_publication_is_visible_to_daily_service(local,monkeypatch):
    rows=[{'ts_code':'600036.SH','trade_date':f'202611{day}','timestamps':f'2026-11-{day} 00:00:00',
           'open':10,'high':11,'low':9,'close':10,'volume':100,'amount':None,'source_id':'sina',
           'provider_received_at':'2026-11-12T08:30:00Z','adjustment_contract':CONTRACT}
          for day in ['09','10','11','12']]
    assert service.publish_eod_rows(rows)['written_rows']==4
    assert service.get_daily('600036','20261109','20261112',allow_fetch=False)[1]['cache_status']=='hit'

def test_readonly_missing_range_does_not_fetch(local,monkeypatch):
    save(['09','12'])
    monkeypatch.setattr(service,'fetch_source_daily',lambda *a,**kw: pytest.fail('unexpected network'))
    from data_store.ohlcv_fetch import DailyRangeUnavailableError
    with pytest.raises(DailyRangeUnavailableError): service.get_daily('600036','20261109','20261112',allow_fetch=False)


def test_unknown_legacy_basis_uses_isolated_raw_observations(local):
    from data_store import ohlcv_repo
    legacy=pd.DataFrame([{'timestamps':'2026-11-09 00:00:00','open':2,'high':3,'low':1,'close':2,'volume':5,'amount':None}])
    # Insert legacy row without canonical-basis evidence.
    connection.get_conn().execute("INSERT INTO ohlcv(code,frequency,ts,open,high,low,close,volume) VALUES ('600036','1d','2026-11-09 00:00:00',2,3,1,2,5)")
    for day in ['09','10','11','12']:
        frame=pd.DataFrame([{'timestamps':f'2026-11-{day} 00:00:00','open':10,'high':11,'low':9,'close':10,'volume':100,'amount':None}])
        data_coverage_repo.record_observation_only(code='600036',frequency='1d',source='sina',adjustment_contract=CONTRACT,
            requested_start='202611'+day,requested_end='202611'+day,received_at='2026-11-12T08:30:00Z',frame=frame)
    frame,meta=service.get_daily('600036','20261109','20261112',allow_fetch=False)
    assert len(frame)==4
    assert frame['close'].tolist()==[10]*4
    assert meta['adjustment_contract']['_cache_storage']=='immutable_observation'
    assert ohlcv_repo.load_dataframe('600036','1d')['close'].tolist()==[2]


def test_incompatible_gap_response_does_not_mix_price_series(local,monkeypatch):
    save(['09','11','12'])
    def fetch(*a,**kw):
        assert kw['source_order']==('sina',)
        return pd.DataFrame([{'timestamps':'2026-11-10 00:00:00','open':2,'high':3,'low':1,'close':2,'volume':100}]), {
            'source':'eastmoney','adjustment_contract':{'provider':'eastmoney','adjustment_mode':'qfq','basis_reference_status':'unknown'}}
    monkeypatch.setattr(service,'fetch_source_daily',fetch)
    from data_store.ohlcv_fetch import DailyRangeUnavailableError
    with pytest.raises(DailyRangeUnavailableError,match='契约'):
        service.get_daily('600036','20261109','20261112')
    from data_store import ohlcv_repo
    assert len(ohlcv_repo.load_dataframe('600036','1d'))==3


def test_latest_security_status_preserves_explicit_suspension_evidence(local):
    connection.get_conn().execute(
        'CREATE TABLE security_daily_status(code TEXT,trade_date TEXT,source TEXT,status TEXT,received_at TEXT)'
    )
    connection.get_conn().execute(
        "INSERT INTO security_daily_status VALUES ('002129','2026-11-12','baostock','0','2026-11-13T02:40:56Z')"
    )
    assert service.get_latest_security_status('002129') == {
        'status': 'suspended', 'status_code': '0', 'trade_date': '2026-11-12',
        'source': 'baostock', 'received_at': '2026-11-13T02:40:56Z',
    }


def test_missing_security_status_stays_unknown(local):
    assert service.get_latest_security_status('002129') is None
