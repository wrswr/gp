import pandas as pd
import pytest
from data_store import reserve_daily_sources as reserve,eod_market_data_adapter as adapter

RAW={**reserve.RAW,'provider':'tushare_daily_raw'}

def test_unconfigured_token_skips_before_quota_or_transport(monkeypatch):
    monkeypatch.setattr('data_store.reserve_daily_sources._reserve_tushare_token',lambda:'')
    monkeypatch.setattr(reserve,'_budget',lambda *a:pytest.fail('must not consume quota'))
    frame,status=reserve._tushare('002129','20261112','20261112')
    assert frame is None and status=='not_configured'

def test_source_denial_skips_before_sdk(monkeypatch):
    def deny(*a,**kw): raise PermissionError('denied')
    monkeypatch.setattr('data_store.source_rights_gate.require_source_rights',deny)
    monkeypatch.setattr(reserve,'_baostock',lambda *a:pytest.fail('SDK must not run'))
    frame,meta=reserve.fetch_reserve_daily('baostock','002129','20261112','20261112')
    assert frame.empty and meta['status']=='blocked_by_policy'

def test_tushare_raw_daily_unit_mapping(monkeypatch):
    monkeypatch.setattr('data_store.reserve_daily_sources._reserve_tushare_token',lambda:'secret-test-token')
    monkeypatch.setattr(reserve,'_budget',lambda *a:True)
    class Response:
        def raise_for_status(self): pass
        def json(self): return {'code':0,'data':{'fields':['trade_date','open','high','low','close','vol','amount','pre_close','change','pct_chg'],
            'items':[['20261112',10,11,9,10.5,200,500,10,0.5,5]]}}
    class Session:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def post(self,url,**kw):
            assert url.startswith('https://')
            assert kw['json']['api_name']=='daily'
            assert 'adj' not in kw['json']['params']
            return Response()
    monkeypatch.setattr('requests.Session',Session)
    frame,status=reserve._tushare('002129','20261112','20261112')
    assert status=='returned'
    assert frame.iloc[0]['volume']==20000
    assert frame.iloc[0]['amount']==500000

def test_eod_exhausts_free_then_reserves_and_stops_when_complete(monkeypatch):
    monkeypatch.setattr(adapter.time,'sleep',lambda _:None)
    calls=[]
    def public(*a,**kw):
        calls.append(kw['source_order'][0])
        return pd.DataFrame(),{'source_attempts':[{'source':'sina','status':'empty_or_invalid','row_count':0}]}
    monkeypatch.setattr('data_store.daily_market_data_service.fetch_source_daily',public)
    def fallback(source,*a,**kw):
        calls.append(source)
        if source=='baostock': return pd.DataFrame(),{'source':source,'status':'empty'}
        assert source=='tushare'
        return pd.DataFrame([{'timestamps':'2026-11-12 00:00:00','open':10,'high':11,'low':9,'close':10,
            'volume':100,'amount':1000,'pct_chg':0,'pre_close':10,'change':0}]), {
            'source':source,'status':'returned','received_at':'2026-11-13T00:00:00Z','adjustment_contract':RAW}
    monkeypatch.setattr(reserve,'fetch_reserve_daily',fallback)
    result=adapter.fetch_eod_daily_batch('20261112',[{'ts_code':'002129.SZ'}],source_order=('sina',))
    assert calls==['sina','baostock','tushare']
    assert result['rows'][0]['source_id']=='tushare'
    assert result['status']=='success'

def test_failed_token_continues_to_jvquant(monkeypatch):
    monkeypatch.setattr(adapter.time,'sleep',lambda _:None)
    monkeypatch.setattr('data_store.daily_market_data_service.fetch_source_daily',lambda *a,**kw:(pd.DataFrame(),{'source_attempts':[]}))
    calls=[]
    def fallback(source,*a,**kw): calls.append(source);return pd.DataFrame(),{'source':source,'status':'not_configured'}
    monkeypatch.setattr(reserve,'fetch_reserve_daily',fallback)
    result=adapter.fetch_eod_daily_batch('20261112',[{'ts_code':'002129.SZ'}],source_order=('sina',))
    assert calls==['baostock','tushare','jvquant']
    assert len(result['source_details']['reserve_attempts'])==3
    assert result['rows']==[]

def test_same_basis_optional_fields_can_be_filled(monkeypatch):
    monkeypatch.setattr(adapter.time,'sleep',lambda _:None)
    raw={'timestamps':'2026-11-12 00:00:00','open':10,'high':11,'low':9,'close':10,'volume':100}
    monkeypatch.setattr('data_store.daily_market_data_service.fetch_source_daily',lambda *a,**kw:(pd.DataFrame([raw]),
        {'source':'sina','adjustment_contract':RAW,'source_attempts':[{'source':'sina','status':'returned','row_count':1}]}))
    def fallback(source,*a,**kw):
        return pd.DataFrame([{**raw,'amount':1000,'pre_close':10,'change':0,'pct_chg':0}]), {
            'source':source,'status':'returned','received_at':'2026-11-13T00:00:00Z','adjustment_contract':RAW}
    monkeypatch.setattr(reserve,'fetch_reserve_daily',fallback)
    result=adapter.fetch_eod_daily_batch('20261112',[{'ts_code':'600036.SH'}],source_order=('sina',))
    assert result['rows'][0]['source_id']=='sina'
    assert result['rows'][0]['amount']==1000
    assert result['rows'][0]['field_sources']['amount']=='baostock'


def test_suspended_row_is_status_evidence_not_normal_bar(monkeypatch,tmp_path):
    from data_store import connection
    monkeypatch.setenv('KRONOS_SQLITE_PATH',str(tmp_path/'status.sqlite'))
    connection.reset_for_testing()
    monkeypatch.setattr('data_store.source_rights_gate.require_source_rights',lambda *a,**kw:None)
    monkeypatch.setattr(reserve,'_baostock',lambda *a: pd.DataFrame([{
        'timestamps':'2026-11-12','open':'9.38','high':'9.38','low':'9.38','close':'9.38',
        'volume':'','amount':'','tradestatus':'0'}]))
    try:
        frame,meta=reserve.fetch_reserve_daily('baostock','002129','20261112','20261112')
        assert frame.empty
        assert meta['status']=='suspended'
        assert connection.get_conn().execute('SELECT status FROM security_daily_status').fetchone()[0]=='0'
        from data_store.daily_market_data_service import get_daily, SecuritySuspendedError
        with pytest.raises(SecuritySuspendedError):
            get_daily('002129','20261112','20261112',allow_fetch=False)
    finally: connection.reset_for_testing()
