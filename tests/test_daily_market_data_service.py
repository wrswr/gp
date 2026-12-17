import sqlite3

import pandas as pd
import pytest
from data_store import connection, data_coverage_repo, daily_market_data_service as service
from data_store.schema import _MIGRATIONS, migrate

CONTRACT={'provider':'sina_daily_kline','adjustment_mode':'raw',
          'basis_reference_status':'known','basis_reference':'unadjusted'}

@pytest.fixture
def local(monkeypatch,tmp_path):
    path = tmp_path / 'daily.sqlite'
    monkeypatch.setattr(connection, 'db_path', lambda: path)
    monkeypatch.setattr(connection, 'readonly_db_path', lambda: path)
    connection.reset_for_testing()
    monkeypatch.setattr('data_store.ohlcv_fetch.ensure_daily_with_meta',
                        lambda *a, **kw: pytest.fail('unexpected online daily refresh'))
    monkeypatch.setattr(service, 'fetch_source_daily',
                        lambda *a, **kw: pytest.fail('unexpected provider fetch'))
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
    read_local = service._local
    local_reads = []

    def counted_local_read(*args, **kwargs):
        local_reads.append(args)
        return read_local(*args, **kwargs)

    monkeypatch.setattr(service, '_local', counted_local_read)
    frame,meta=service.get_daily('600036','20261109','20261112',allow_fetch=False,required_adjustment_mode='raw')
    assert len(local_reads) == 1
    assert len(frame)==4
    assert meta['cache_status']=='hit'
    assert meta['online_observed'] is False

def test_only_missing_session_is_requested_and_merged_without_second_read(local,monkeypatch):
    save(['09','11','12'])
    calls=[]
    def fetch(code,start,end,**kw):
        calls.append((start,end))
        return pd.DataFrame([{'timestamps':'2026-11-10 00:00:00','open':10,'high':11,'low':9,
            'close':10,'volume':100,'amount':None}]), {'source':'sina','adjustment_contract':CONTRACT,
            'received_at':'2026-11-12T08:30:00Z'}
    monkeypatch.setattr(service,'fetch_source_daily',fetch)
    read_local = service._local
    local_reads = []

    def counted_local_read(*args, **kwargs):
        local_reads.append(args)
        return read_local(*args, **kwargs)

    monkeypatch.setattr(service, '_local', counted_local_read)
    frame,meta=service.get_daily('600036','20261109','20261112',purpose='historical_research',required_adjustment_mode='raw')
    assert calls==[('20261110','20261110')]
    assert len(local_reads) == 1
    assert len(frame)==4
    assert meta['cache_status']=='gaps_filled'
    assert frame['timestamps'].astype(str).tolist() == [
        '2026-11-09 00:00:00', '2026-11-10 00:00:00',
        '2026-11-11 00:00:00', '2026-11-12 00:00:00',
    ]
    assert service.get_daily('600036','20261109','20261112',allow_fetch=False,required_adjustment_mode='raw')[1]['cache_status']=='hit'
    assert len(calls)==1


def test_observation_daily_lookup_uses_stock_code_index(local):
    data_coverage_repo._ensure_tables()
    query = '''SELECT o.ts AS timestamps,o.open,o.high,o.low,o.close,o.volume,o.amount
               FROM ohlcv_observation_bar o
               JOIN ohlcv_observation_batch b ON b.batch_id=o.batch_id
               WHERE b.code=? AND b.frequency='1d' AND b.fetch_status='success'
                 AND b.adjustment_contract_id=? AND o.ts>=? AND o.ts<=?
               ORDER BY b.received_at,b.batch_id'''
    plan = connection.get_conn().execute(
        'EXPLAIN QUERY PLAN ' + query,
        ('600036', 'contract-id', '2026-11-09', '2026-11-12 23:59:59'),
    ).fetchall()
    details = [str(row[3]) for row in plan]
    assert any(
        'SEARCH b USING COVERING INDEX idx_ohlcv_observation_batch_code_recent' in row
        or 'SEARCH b USING INDEX idx_ohlcv_observation_batch_code_recent' in row
        for row in details
    ), details
    assert not any('SCAN b' in row for row in details), details


def test_current_review_uses_best_single_source_stream_and_marks_unknown_basis(local,monkeypatch):
    full = pd.DataFrame([{
        'timestamps':f'2026-11-{day} 00:00:00','open':10,'high':11,'low':9,
        'close':10,'volume':100,'amount':None,
    } for day in ['09','10','11','12']])
    short = full.iloc[-2:].copy()
    unknown_contract = {
        'provider':'sina','source':'sina','adjustment_mode':'unknown',
        'basis_reference_status':'unknown','basis_reference':None,
        'parameters':{'format':'daily-v1'},
    }
    data_coverage_repo.record_observation_only(
        code='600036',frequency='1d',source='sina',adjustment_contract=unknown_contract,
        requested_start='20261109',requested_end='20261112',received_at='2026-11-12T09:00:00Z',frame=full,
    )
    data_coverage_repo.record_observation_only(
        code='600036',frequency='1d',source='pingan_terminal',adjustment_contract={
            'provider':'pingan-terminal-local','source':'pingan_terminal','adjustment_mode':'raw',
            'basis_reference_status':'known','basis_reference':'unadjusted',
            'parameters':{'format':'local-cache-v1'},
        },
        requested_start='20261111',requested_end='20261112',received_at='2026-11-12T10:00:00Z',frame=short,
    )
    monkeypatch.setattr(service,'fetch_source_daily',lambda *a,**kw: pytest.fail('unexpected provider fetch'))

    frame,meta=service.get_daily('600036','20261109','20261112',purpose='current_review',allow_fetch=False,required_adjustment_mode=None)

    assert len(frame)==4
    assert meta['source']=='sina'
    assert meta['adjustment_contract']['_basis_trust']=='unverified_basis_accepted_for_current_review'
    assert meta['adjustment_contract']['_cache_storage']=='immutable_observation'
    target_ref = meta['adjustment_contract']['_observation_ref_by_trade_date']['2026-11-12']
    assert target_ref['code'] == '600036'
    assert target_ref['source'] == 'sina'
    assert target_ref['trade_date'] == '2026-11-12'
    assert target_ref['batch_id']
    assert len(target_ref['payload_sha256']) == 64
    assert pd.Timestamp(target_ref['received_at']) == pd.Timestamp('2026-11-12T09:00:00Z')


def test_unknown_basis_observation_is_not_admitted_to_historical_research(local):
    frame=pd.DataFrame([{
        'timestamps':f'2026-11-{day} 00:00:00','open':10,'high':11,'low':9,
        'close':10,'volume':100,'amount':None,
    } for day in ['09','10','11','12']])
    data_coverage_repo.record_observation_only(
        code='600036',frequency='1d',source='sina',adjustment_contract={
            'provider':'sina','source':'sina','adjustment_mode':'unknown',
            'basis_reference_status':'unknown','basis_reference':None,
            'parameters':{'format':'daily-v1'},
        },
        requested_start='20261109',requested_end='20261112',received_at='2026-11-12T09:00:00Z',frame=frame,
    )
    from data_store.ohlcv_fetch import DailyRangeUnavailableError
    with pytest.raises(DailyRangeUnavailableError):
        service.get_daily('600036','20261109','20261112',purpose='historical_research',allow_fetch=False)


def test_efinance_qfq_observation_is_reused_only_for_current_review(local, monkeypatch):
    frame = pd.DataFrame([{
        'timestamps': f'2026-11-{day} 00:00:00', 'open': 10, 'high': 11,
        'low': 9, 'close': 10, 'volume': 100, 'amount': 1000,
    } for day in ['09', '10', '11', '12']])
    contract = {
        'provider': 'eastmoney', 'source': 'efinance', 'adjustment_mode': 'qfq',
        'basis_reference_status': 'unknown', 'basis_reference': None,
        'parameters': {'klt': '101', 'fqt': '1', 'client': 'efinance'},
    }
    data_coverage_repo.record_observation_only(
        code='600036', frequency='1d', source='efinance', adjustment_contract=contract,
        requested_start='20261109', requested_end='20261112',
        received_at='2026-11-12T09:00:00Z', frame=frame,
    )
    monkeypatch.setattr(service, 'fetch_source_daily',
                        lambda *a, **kw: pytest.fail('efinance observation should be reused'))

    result, meta = service.get_daily(
        '600036', '20261109', '20261112', purpose='current_review',
        allow_fetch=False, required_adjustment_mode='qfq',
    )

    assert len(result) == 4
    assert meta['source'] == 'efinance'
    assert meta['adjustment_contract']['_cache_storage'] == 'immutable_observation'
    assert meta['adjustment_contract']['_basis_trust'] == 'unverified_basis_accepted_for_current_review'
    assert service._rights_source('efinance') == 'eastmoney'


def test_efinance_qfq_observation_is_not_admitted_to_historical_research(local):
    frame = pd.DataFrame([{
        'timestamps': f'2026-11-{day} 00:00:00', 'open': 10, 'high': 11,
        'low': 9, 'close': 10, 'volume': 100, 'amount': 1000,
    } for day in ['09', '10', '11', '12']])
    data_coverage_repo.record_observation_only(
        code='600036', frequency='1d', source='efinance', adjustment_contract={
            'provider': 'eastmoney', 'source': 'efinance', 'adjustment_mode': 'qfq',
            'basis_reference_status': 'unknown', 'basis_reference': None,
            'parameters': {'klt': '101', 'fqt': '1', 'client': 'efinance'},
        }, requested_start='20261109', requested_end='20261112',
        received_at='2026-11-12T09:00:00Z', frame=frame,
    )
    from data_store.ohlcv_fetch import DailyRangeUnavailableError

    with pytest.raises(DailyRangeUnavailableError):
        service.get_daily(
            '600036', '20261109', '20261112', purpose='historical_research',
            allow_fetch=False, required_adjustment_mode='qfq',
        )


def test_tencent_qfq_range_observation_is_reused_only_for_current_review(local, monkeypatch):
    frame = pd.DataFrame([{
        'timestamps': f'2026-11-{day} 00:00:00', 'open': 10, 'high': 11,
        'low': 9, 'close': 10, 'volume': 100, 'amount': None,
    } for day in ['09', '10', '11', '12']])
    contract = {
        'provider': 'tencent_ifzq_qfqday_range', 'source': 'tencent',
        'adjustment_mode': 'qfq', 'basis_reference_status': 'unknown',
        'basis_reference': None,
        'parameters': {
            'frequency': '1d', 'fq': 'qfq', 'range_limit': 600,
            'current_review_only': True,
        },
    }
    data_coverage_repo.record_observation_only(
        code='600036', frequency='1d', source='tencent', adjustment_contract=contract,
        requested_start='20261109', requested_end='20261112',
        received_at='2026-11-12T09:00:00Z', frame=frame,
    )
    monkeypatch.setattr(service, 'fetch_source_daily',
                        lambda *a, **kw: pytest.fail('Tencent range should be reused'))

    result, meta = service.get_daily(
        '600036', '20261109', '20261112', purpose='current_review',
        allow_fetch=False, required_adjustment_mode='qfq',
    )

    assert len(result) == 4
    assert result['amount'].isna().all()
    assert meta['source'] == 'tencent'
    assert meta['adjustment_contract']['_cache_storage'] == 'immutable_observation'
    assert meta['adjustment_contract']['_basis_trust'] == 'unverified_basis_accepted_for_current_review'


def test_tencent_qfq_range_observation_is_not_admitted_to_historical_research(local):
    frame = pd.DataFrame([{
        'timestamps': f'2026-11-{day} 00:00:00', 'open': 10, 'high': 11,
        'low': 9, 'close': 10, 'volume': 100, 'amount': None,
    } for day in ['09', '10', '11', '12']])
    data_coverage_repo.record_observation_only(
        code='600036', frequency='1d', source='tencent', adjustment_contract={
            'provider': 'tencent_ifzq_qfqday_range', 'source': 'tencent',
            'adjustment_mode': 'qfq', 'basis_reference_status': 'unknown',
            'basis_reference': None,
            'parameters': {
                'frequency': '1d', 'fq': 'qfq', 'range_limit': 600,
                'current_review_only': True,
            },
        }, requested_start='20261109', requested_end='20261112',
        received_at='2026-11-12T09:00:00Z', frame=frame,
    )
    from data_store.ohlcv_fetch import DailyRangeUnavailableError

    with pytest.raises(DailyRangeUnavailableError):
        service.get_daily(
            '600036', '20261109', '20261112', purpose='historical_research',
            allow_fetch=False, required_adjustment_mode='qfq',
        )


def test_v34_migration_adds_observation_index_and_is_idempotent():
    conn = sqlite3.connect(':memory:')
    latest_version = _MIGRATIONS[-1][0]
    assert migrate(conn) == latest_version
    conn.execute('DELETE FROM schema_version WHERE version >= 34')
    conn.execute('''CREATE TABLE ohlcv_observation_batch(
        batch_id TEXT PRIMARY KEY, dataset TEXT NOT NULL, code TEXT NOT NULL,
        source TEXT NOT NULL, frequency TEXT NOT NULL,
        fetch_status TEXT NOT NULL, received_at TEXT NOT NULL,
        observed_end TEXT NOT NULL, adjustment_contract_json TEXT NOT NULL,
        adjustment_contract_id TEXT)''')
    conn.execute('''CREATE TABLE ohlcv_observation_bar(
        batch_id TEXT NOT NULL, ts TEXT NOT NULL, open REAL, high REAL, low REAL,
        close REAL, volume REAL, amount REAL, PRIMARY KEY(batch_id, ts))''')

    assert migrate(conn) == latest_version
    index_names = {row[1] for row in conn.execute('PRAGMA index_list(ohlcv_observation_batch)')}
    assert 'idx_ohlcv_observation_batch_code_recent' in index_names

    query = '''SELECT o.ts FROM ohlcv_observation_bar o
               JOIN ohlcv_observation_batch b ON b.batch_id=o.batch_id
               WHERE b.code=? AND b.frequency=? AND b.fetch_status=?
                 AND b.adjustment_contract_id=? AND o.ts>=? AND o.ts<=?
               ORDER BY b.received_at,b.batch_id'''
    plan = [str(row[3]) for row in conn.execute(
        'EXPLAIN QUERY PLAN ' + query,
        ('600460', '1d', 'success', 'contract-id', '2026-11-01', '2026-11-17'),
    )]
    assert any('SEARCH b USING COVERING INDEX idx_ohlcv_observation_batch_code_recent' in item
               or 'SEARCH b USING INDEX idx_ohlcv_observation_batch_code_recent' in item
               for item in plan), plan
    assert not any('SCAN b' in item for item in plan), plan
    assert migrate(conn) == latest_version
    assert sum(1 for row in conn.execute('PRAGMA index_list(ohlcv_observation_batch)')
               if row[1] == 'idx_ohlcv_observation_batch_code_recent') == 1
    conn.close()

def test_rights_denial_blocks_cache_reuse(local,monkeypatch):
    save(['09','10','11','12'])
    def deny(*a,**kw): raise PermissionError('denied')
    monkeypatch.setattr('data_store.source_rights_gate.require_source_rights',deny)
    with pytest.raises(PermissionError):
        service.get_daily('600036','20261109','20261112',allow_fetch=False,required_adjustment_mode='raw')

def test_eod_publication_is_visible_to_daily_service(local,monkeypatch):
    rows=[{'ts_code':'600036.SH','trade_date':f'202611{day}','timestamps':f'2026-11-{day} 00:00:00',
           'open':10,'high':11,'low':9,'close':10,'volume':100,'amount':None,'source_id':'sina',
           'provider_received_at':'2026-11-12T08:30:00Z','adjustment_contract':CONTRACT}
          for day in ['09','10','11','12']]
    assert service.publish_eod_rows(rows)['written_rows']==4
    assert service.get_daily('600036','20261109','20261112',allow_fetch=False,required_adjustment_mode='raw')[1]['cache_status']=='hit'

def test_readonly_missing_range_does_not_fetch(local,monkeypatch):
    save(['09','12'])
    monkeypatch.setattr(service,'fetch_source_daily',lambda *a,**kw: pytest.fail('unexpected network'))
    from data_store.ohlcv_fetch import DailyRangeUnavailableError
    with pytest.raises(DailyRangeUnavailableError):
        service.get_daily('600036','20261109','20261112',allow_fetch=False,required_adjustment_mode='raw')


def test_unknown_legacy_basis_uses_isolated_raw_observations(local):
    from data_store import ohlcv_repo
    legacy=pd.DataFrame([{'timestamps':'2026-11-09 00:00:00','open':2,'high':3,'low':1,'close':2,'volume':5,'amount':None}])
    # Insert legacy row without canonical-basis evidence.
    connection.get_conn().execute("INSERT INTO ohlcv(code,frequency,ts,open,high,low,close,volume) VALUES ('600036','1d','2026-11-09 00:00:00',2,3,1,2,5)")
    for day in ['09','10','11','12']:
        frame=pd.DataFrame([{'timestamps':f'2026-11-{day} 00:00:00','open':10,'high':11,'low':9,'close':10,'volume':100,'amount':None}])
        data_coverage_repo.record_observation_only(code='600036',frequency='1d',source='sina',adjustment_contract=CONTRACT,
            requested_start='202611'+day,requested_end='202611'+day,received_at='2026-11-12T08:30:00Z',frame=frame)
    frame,meta=service.get_daily('600036','20261109','20261112',allow_fetch=False,required_adjustment_mode='raw')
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
        service.get_daily('600036','20261109','20261112',purpose='historical_research',required_adjustment_mode='raw')
    from data_store import ohlcv_repo
    assert len(ohlcv_repo.load_dataframe('600036','1d'))==3


def test_conflicting_immutable_observations_do_not_return_latest_bar(local):
    from data_store.ohlcv_fetch import DailyRangeUnavailableError

    for received_at, close in [('2026-11-12T08:30:00Z', 10), ('2026-11-12T09:30:00Z', 11)]:
        frame = pd.DataFrame([
            {'timestamps': f'2026-11-{day} 00:00:00',
             'open': 10, 'high': 11, 'low': 9, 'close': close, 'volume': 100}
            for day in ['09', '10', '11', '12']
        ])
        data_coverage_repo.record_observation_only(
            code='600036', frequency='1d', source='sina', adjustment_contract=CONTRACT,
            requested_start='20261109', requested_end='20261112',
            received_at=received_at, frame=frame,
        )
        if close == 10:
            accepted, _ = service.get_daily(
                '600036', '20261109', '20261112',
                allow_fetch=False, required_adjustment_mode='raw',
            )
            assert accepted['close'].tolist() == [10] * 4
    with pytest.raises(DailyRangeUnavailableError):
        service.get_daily(
            '600036', '20261109', '20261112',
            allow_fetch=False, required_adjustment_mode='raw',
        )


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

def test_amount_supplement_local_candidate_read_uses_explicit_pit_cutoff(monkeypatch):
    from data_store import market_data_service

    cutoff = "2026-12-14T17:00:00+08:00"
    seen = {}
    def local_candidate(*args, **kwargs):
        seen.update(kwargs)
        return None
    monkeypatch.setattr("data_store.daily_market_data_service._local", local_candidate)
    rows, receipt = market_data_service.supplement_kline_amount(
        [{"timestamps": "2026-12-14 00:00:00", "open": 10, "high": 11,
          "low": 9, "close": 10, "volume": 100, "amount": None}],
        "600460", purpose="current_review", cutoff_at=cutoff,
    )
    assert rows[0]["amount"] is None
    assert receipt["status"] == "unavailable"
    assert seen["observation_cutoff_at"] == cutoff


def test_verified_qfq_target_observation_reads_exact_local_reference_only(local, monkeypatch):
    day = '2026-12-15'
    day_key = day.replace('-', '')
    connection.get_conn().execute(
        'INSERT INTO trade_calendar(cal_date,is_open) VALUES(?,1)', (day_key,)
    )
    contract = {
        'provider': 'tencent', 'source': 'tencent', 'adjustment_mode': 'qfq',
        'basis_reference_status': 'known', 'basis_reference': f'front_adjusted_as_of_{day}',
        'parameters': {
            'adjustment_anchor_date': day, 'included_completed_session': day,
            'verification': 'tencent-qfq-range-same-day-raw-anchor-v1',
            'fq': 'qfq', 'frequency': '1d', 'current_review_only': True,
            'raw_anchor_source_id': 'tushare', 'raw_anchor_price_match': True,
            'raw_anchor_trade_date': day, 'raw_anchor_batch_id': 'raw-anchor',
            'raw_anchor_payload_sha256': 'b' * 64,
            'provider_response_sha256': 'c' * 64,
            'volume_rounding_difference_shares': 0.0,
            'volume_source': 'tushare_daily_raw', 'amount_source': 'tushare_daily_raw',
            'raw_turnover_source_id': 'tushare', 'raw_turnover_row_count': 1,
            'raw_turnover_payload_sha256': 'd' * 64,
            'raw_turnover_observed_end': day,
        },
    }
    frame = pd.DataFrame([{
        'timestamps': f'{day} 00:00:00', 'open': 3.57, 'high': 3.61,
        'low': 3.56, 'close': 3.59, 'volume': 1_000, 'amount': 3_590,
    }])
    monkeypatch.setattr(
        'data_store.source_rights_gate.require_source_rights', lambda *_args, **_kwargs: None,
    )
    data_coverage_repo.record_observation_and_merge(
        code='601375', frequency='1d', source='tencent', adjustment_contract=contract,
        requested_start=day_key, requested_end=day_key,
        received_at='2026-12-15T16:40:25+08:00', frame=frame,
    )

    result = service.get_verified_qfq_target_observation(
        '601375', day, verification_at='2026-12-16T09:00:00+08:00',
    )

    assert result['available'] is True
    assert result['code'] == '601375'
    assert result['records'][0]['date'] == day
    assert result['source'] == 'tencent'
    assert result['source_observation_refs'][0]['trade_date'] == day
    assert result['source_observation_refs'][0]['batch_id']
    assert result['source_observation_refs'][0]['payload_sha256']
    assert result['source_observation_ref_by_trade_date'][day] == result['source_observation_refs'][0]
    assert result['adjustment_contract']['basis_reference'] == f'front_adjusted_as_of_{day}'


def test_verified_qfq_target_observation_rejects_post_cutoff_reference(local, monkeypatch):
    day = '2026-12-15'
    ref = {
        'code': '601375', 'source': 'tencent', 'trade_date': day,
        'batch_id': 'batch-1', 'payload_sha256': 'a' * 64,
        'received_at': '2026-12-16T09:00:00+08:00',
    }
    contract = {
        'source': 'tencent', 'provider': 'tencent', 'adjustment_mode': 'qfq',
        'basis_reference_status': 'known', 'basis_reference': f'front_adjusted_as_of_{day}',
        '_basis_trust': 'verified_qfq_contract',
        '_observation_ref_by_trade_date': {day: ref},
        'parameters': {'adjustment_anchor_date': day, 'included_completed_session': day},
    }
    frame = pd.DataFrame([{
        'timestamps': f'{day} 00:00:00', 'open': 3.57, 'high': 3.61,
        'low': 3.56, 'close': 3.59, 'volume': 1_000, 'amount': 3_590,
    }])
    monkeypatch.setattr(service, '_local', lambda *_args, **_kwargs: (
        frame, [day.replace('-', '')], contract, {},
    ))

    result = service.get_verified_qfq_target_observation(
        '601375', day, verification_at='2026-12-15T17:00:00+08:00',
    )

    assert result['available'] is False
    assert result['reason'] == 'target_observation_receipt_out_of_window'
