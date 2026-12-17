"""Isolated, no provider requests. Exercise the paired producer and consumer."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from data_store import local_market_scan as scan, market_scan_master as master
from data_store.connection import get_conn
from scripts.eod_collector_scheduler import _retry_time


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 16, 9, tzinfo=timezone.utc).astimezone(tz)


@pytest.fixture
def batch(monkeypatch, tmp_path):
    monkeypatch.setenv('KRONOS_SQLITE_PATH', str(tmp_path / 'scan.sqlite'))
    monkeypatch.setattr(master, 'datetime', Clock)
    import datetime as dt
    monkeypatch.setattr(scan, 'dt', SimpleNamespace(datetime=Clock, timezone=dt.timezone))
    def query(api, params, fields, cap):
        assert params == {'exchange': '', 'list_status': 'L'}
        return [dict(ts_code=code, exchange=exchange, name=name, list_status='L', list_date='20200101')
                for code, exchange, name in [('600460.SH','SSE','Silan'), ('002617.SZ','SZSE','Test'),
                                              ('600171.SH','SSE','*ST测试')]], {'sha256':'a'*64}
    monkeypatch.setattr(master, '_query', query)
    rows = [dict(ts_code=code, trade_date='20261216', open=1, high=2, low=1, close=2,
                 pct_chg=1, source_id='tushare', source_contract_id='daily-v1',
                 adjustment_contract={'adjustment_mode':'raw','basis_reference_status':'known',
                                      'basis_reference':'unadjusted'},
                 provider_received_at='2026-12-16T08:50:00+00:00')
            for code in ('600460.SH','002617.SZ')]
    return dict(rows=rows, source_id='tushare', source_contract_id='daily-v1',
                status='success',permission_status='verified')


def test_roundtrip_and_pit(batch):
    result = scan.publish_market_scan('20261216', batch)
    assert result['status'] == 'published'
    assert scan.read_local_market_scan_snapshot('20261216', '2026-12-16T08:59:59Z')['stocks'] == []
    found = scan.read_local_market_scan_snapshot('20261216', result['frozen_at'])
    assert [r['name'] for r in found['stocks']] == ['Silan', 'Test']
    assert found['universe_coverage']['pair_id'] == result['pair_id']
    get_conn().execute("UPDATE market_scan_freezes SET quote_blob=x'00'")
    assert not scan.read_local_market_scan_snapshot('20261216', result['frozen_at'])['stocks']


@pytest.mark.parametrize('suspended', [True, False])
def test_missing_quote_requires_independent_status(batch, monkeypatch, suspended):
    batch['rows'].pop()
    def statuses(codes, start, end):
        assert codes == ['002617'] and start == end == '2026-12-16'
        return {'per_stock': {'002617': dict(status='empty', skipped_suspended=int(suspended),
                skipped_invalid=0, received_at='2026-12-16T08:59:00Z', source='baostock', contract_version='v1')}}
    monkeypatch.setattr('data_store.turnover_history_adapter.fetch_baostock_turnover_history_batch', statuses)
    result = scan.publish_market_scan('20261216', batch)
    assert result['missing'] == ([] if suspended else ['002617.SZ'])
    assert result['status'] == ('published' if suspended else 'coverage_mismatch')


def test_last_retry(monkeypatch):
    monkeypatch.setenv('EOD_RETRY_DELAY_SECONDS','900')
    monkeypatch.setenv('EOD_TIMEZONE','Asia/Shanghai')
    fixture = {'status':'ready','auxiliary_datasets':{'review_qfq_fallback':{'stocks':{
        '600460':{'status':'qfq_source_unavailable','attempts':[
            {'source':'baostock','status':'anchor_not_verified_as_traded_non_st'}]}}}}}
    start = Clock.now(timezone.utc)
    assert _retry_time(fixture,start,1) == '2026-12-16T12:30:00+00:00'
    assert _retry_time(fixture,start,2) == '2026-12-16T09:15:00+00:00'
    fixture['forward_ledger'] = {'retryable':True}
    assert _retry_time(fixture,start,1) == '2026-12-16T09:15:00+00:00'
