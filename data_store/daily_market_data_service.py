"""Daily research data service: verified local coverage first, free sources for gaps.

Provider adapters fetch; repositories persist; this service chooses reuse/fill.
It does not synthesize sessions, merge unknown adjustment bases, or handle news.
"""
from __future__ import annotations
import hashlib
import json
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd

FREE_SOURCES = ('sina', 'pingan_terminal', 'eastmoney')
ALL_SOURCES = (*FREE_SOURCES, 'baostock', 'tushare', 'jvquant')
_locks = [threading.Lock() for _ in range(64)]


class SecuritySuspendedError(RuntimeError):
    """Provider explicitly reports suspension; not a missing-price repair job."""


def get_latest_security_status(code):
    """Return the latest persisted security trading-status evidence, if known.

    This is a read-only lookup. A missing table/row remains unknown; it is never
    converted to tradable or suspended by inference.
    """
    import sqlite3
    normalized = str(code or '').strip().split('.')[0].zfill(6)
    if len(normalized) != 6 or not normalized.isdigit():
        return None
    try:
        from data_store.connection import get_conn
        row = get_conn().execute(
            '''SELECT trade_date,source,status,received_at
               FROM security_daily_status WHERE code=?
               ORDER BY trade_date DESC,received_at DESC LIMIT 1''',
            (normalized,),
        ).fetchone()
    except (sqlite3.OperationalError, sqlite3.DatabaseError):
        return None
    if not row:
        return None
    raw_status = str(row['status'] if isinstance(row, sqlite3.Row) else row[2]).strip()
    trade_date = row['trade_date'] if isinstance(row, sqlite3.Row) else row[0]
    source = row['source'] if isinstance(row, sqlite3.Row) else row[1]
    received_at = row['received_at'] if isinstance(row, sqlite3.Row) else row[3]
    label = {'0': 'suspended', '1': 'tradable'}.get(raw_status, 'unknown')
    return {
        'status': label,
        'status_code': raw_status,
        'trade_date': str(trade_date or ''),
        'source': str(source or 'unknown'),
        'received_at': str(received_at or ''),
    }


def _rights_source(source):
    return 'tushare_pro' if source == 'tushare' else source


def fetch_source_daily(code, start, end, **kwargs):
    from data_store.ohlcv_fetch import _fetch_daily_with_provenance
    kwargs['source_order'] = tuple(s for s in kwargs.get('source_order', ALL_SOURCES) if s in ALL_SOURCES)
    kwargs['require_policy'] = True
    return _fetch_daily_with_provenance(code, start, end, **kwargs)


def get_eod_batch(day, roster, **kwargs):
    from data_store.eod_market_data_adapter import fetch_eod_daily_batch
    return fetch_eod_daily_batch(day, roster, **kwargs)


def _local(code, start, end, purpose):
    from data_store.connection import get_conn
    from data_store import ohlcv_repo, ohlcv_fetch, data_coverage_repo
    data_coverage_repo._ensure_tables()
    from data_store.source_rights_gate import require_source_rights
    expected, known = ohlcv_fetch._daily_calendar_days(start, end)
    if not known:
        from data_store.official_calendar import ensure_official_calendar
        calendar = ensure_official_calendar(start,end)
        if calendar['status'] == 'ready':
            expected,known = ohlcv_fetch._daily_calendar_days(start,end)
        if not known:
            return None
    row = get_conn().execute('SELECT adjustment_contract_json FROM ohlcv_canonical_basis WHERE code=? AND frequency=?', (code,'1d')).fetchone()
    contract = json.loads(row[0]) if row else {}
    def known_raw(c):
        return (c.get('adjustment_mode')=='raw' and c.get('basis_reference_status')=='known'
                and c.get('basis_reference')=='unadjusted' and c.get('source') in ALL_SOURCES)
    if known_raw(contract):
        require_source_rights(_rights_source(contract['source']), 'ohlcv', purpose, frequency='1d')
        frame = ohlcv_repo.load_dataframe(code, '1d')
    else:
        # Legacy canonical data may have an unknown/different price basis.
        # Reuse only one independently proven raw observation contract.
        headers=get_conn().execute(
            '''SELECT adjustment_contract_json,adjustment_contract_id FROM ohlcv_observation_batch
               WHERE code=? AND frequency='1d' AND fetch_status='success'
                 AND observed_start<=? AND observed_end>=?
               ORDER BY received_at DESC,batch_id DESC''',(code,end+' 23:59:59',start)).fetchall()
        selected=next(((json.loads(h[0]),h[1]) for h in headers if known_raw(json.loads(h[0]))),None)
        if selected is None: return None
        contract,contract_id=selected
        require_source_rights(_rights_source(contract['source']), 'ohlcv', purpose, frequency='1d')
        records=get_conn().execute(
            '''SELECT o.ts AS timestamps,o.open,o.high,o.low,o.close,o.volume,o.amount
               FROM ohlcv_observation_bar o JOIN ohlcv_observation_batch b ON b.batch_id=o.batch_id
               WHERE b.code=? AND b.frequency='1d' AND b.fetch_status='success'
                 AND b.adjustment_contract_id=? AND o.ts>=? AND o.ts<=?
               ORDER BY b.received_at,b.batch_id''',(code,contract_id,start,end+' 23:59:59')).fetchall()
        frame=pd.DataFrame([dict(v) for v in records],columns=['timestamps','open','high','low','close','volume','amount'])
        frame=frame.drop_duplicates('timestamps',keep='last').sort_values('timestamps')
        contract['_cache_storage']='immutable_observation'

    if not frame.empty:
        stamps = pd.to_datetime(frame['timestamps'], errors='coerce')
        frame = frame.loc[(stamps >= pd.Timestamp(start)) & (stamps <= pd.Timestamp(end))].copy()
        valid = frame[['open','high','low','close','volume']].apply(pd.to_numeric, errors='coerce')
        import numpy as np
        mask = np.isfinite(valid).all(axis=1) & (valid[['open','high','low','close']] > 0).all(axis=1) & (valid['volume'] >= 0)
        mask &= (valid['low'] <= valid[['open','close']].min(axis=1)) & (valid['high'] >= valid[['open','close']].max(axis=1))
        frame = frame.loc[mask].copy()
    return frame, expected, contract


def get_daily(code, start, end, *, purpose='current_review', allow_fetch=True, total_timeout_seconds=45):
    from data_store import ohlcv_fetch, data_coverage_repo
    from data_store.kline_range_contract import validate_purpose
    purpose = validate_purpose(purpose)
    if total_timeout_seconds <= 0:
        raise ValueError('total_timeout_seconds must be positive')
    code = str(code).strip().split('.')[0].zfill(6)
    if len(code) != 6 or not code.isdigit():
        raise ValueError('invalid stock code')
    start = ohlcv_fetch._to_iso_date(start)
    end = ohlcv_fetch._to_iso_date(end)
    # EOD research uses completed sessions only; intraday quotes are separate.
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    latest = now.date() if now.hour >= 16 else (pd.Timestamp(now.date()) - pd.Timedelta(days=1)).date()
    end = min(end, latest.isoformat())
    if start > end:
        raise ohlcv_fetch.DailyRangeUnavailableError('所选区间尚无已完成日线，等待收盘后采集')
    if start == end:
        from data_store.connection import get_conn
        from data_store.source_rights_gate import require_source_rights
        import sqlite3
        try:
            status = get_conn().execute(
                'SELECT source,status FROM security_daily_status WHERE code=? AND trade_date=? ORDER BY received_at DESC LIMIT 1',
                (code,start)).fetchone()
        except sqlite3.OperationalError:
            status = None
        if status and status[1] == '0':
            require_source_rights(_rights_source(status[0]),'ohlcv',purpose,frequency='1d')
            raise SecuritySuspendedError(f'{code} {start}：{status[0]}返回停牌状态，不生成正常交易日行情')
    key = int(hashlib.sha256(f'{code}:{start}:{end}:{purpose}'.encode()).hexdigest(),16) % len(_locks)
    with _locks[key]:
        local = _local(code,start,end,purpose)
        if local is None:
            if not allow_fetch:
                expected, calendar_known = ohlcv_fetch._daily_calendar_days(start,end)
                reason = ('本地缺少匹配区间的已知未复权观测或规范缓存' if calendar_known
                          else '交易日历未覆盖请求区间或存在日历冲突')
                raise ohlcv_fetch.DailyRangeUnavailableError(reason)
            frame, metadata = ohlcv_fetch.ensure_daily_with_meta(code,start,end,purpose=purpose,
                total_timeout_seconds=total_timeout_seconds,source_order=ALL_SOURCES)
            # Promote only the exact persisted raw observations, never infer a
            # price basis from a DataFrame or from matching displayed prices.
            from data_store.connection import get_conn
            receipts=[]
            for batch_id in metadata.get('observation_batch_ids', []):
                row=get_conn().execute(
                    'SELECT source,adjustment_contract_json,received_at,provider_payload_json FROM ohlcv_observation_batch WHERE batch_id=? AND code=?',
                    (batch_id,code)).fetchone()
                if row:
                    contract=json.loads(row[1])
                    payload=json.loads(row[3])
                    rows=[{**item,'ts_code':code,'trade_date':str(item['timestamps'])[:10].replace('-',''),
                           'source_id':row[0],'adjustment_contract':contract,'provider_received_at':row[2]} for item in payload]
                    receipts.append(publish_eod_rows(rows))
            metadata['research_cache_publication']=receipts
            frame.attrs['market_data']=metadata
            return frame,metadata
        frame, expected, contract = local
        days = set(pd.to_datetime(frame['timestamps']).dt.strftime('%Y%m%d')) if not frame.empty else set()
        missing = [d for d in expected if d not in days]
        fetched = []
        deadline = time.monotonic() + total_timeout_seconds
        # Contiguous missing exchange sessions share a single range request.
        runs=[]
        for day in expected:
            if day not in missing: continue
            if runs and expected.index(day) == expected.index(runs[-1][-1])+1: runs[-1].append(day)
            else: runs.append([day])
        if runs and not allow_fetch:
            raise ohlcv_fetch.DailyRangeUnavailableError('缓存区间不完整，缺失交易日:'+','.join(missing))
        for run in runs:
            data, provenance = fetch_source_daily(code,run[0],run[-1],purpose=purpose,deadline_at=deadline,source_order=(contract['source'],))
            if data is None or data.empty: continue
            old_contract,old_status=data_coverage_repo._normalise_contract(contract['source'],contract)
            new_contract,new_status=data_coverage_repo._normalise_contract(provenance['source'],provenance['adjustment_contract'])
            if old_status!='known' or new_status!='known' or old_contract!=new_contract:
                raise ohlcv_fetch.DailyRangeUnavailableError('补取来源/复权契约与缓存不一致，未混入缓存')
            data_coverage_repo.record_observation_and_merge(code=code,frequency='1d',
                source=provenance['source'],adjustment_contract=provenance['adjustment_contract'],
                requested_start=run[0],requested_end=run[-1],received_at=provenance.get('received_at'),frame=data,
                merge_canonical=contract.get('_cache_storage')!='immutable_observation')
            fetched.append([run[0],run[-1]])
        frame, expected, contract = _local(code,start,end,purpose)
        days = set(pd.to_datetime(frame['timestamps']).dt.strftime('%Y%m%d')) if not frame.empty else set()
        missing = [d for d in expected if d not in days]
        if frame.empty or missing:
            raise ohlcv_fetch.DailyRangeUnavailableError('日线缺口未补齐:'+','.join(missing))
        metadata={'source':contract['source'],'purpose':purpose,'cache_status':'gaps_filled' if fetched else 'hit',
                  'fetched_ranges':fetched,'unresolved_ranges':[], 'coverage_status':'complete',
                  'data_as_of':str(frame['timestamps'].max()),'data_stale':False,
                  'adjustment_contract':contract,'online_observed':bool(fetched),
                  'freshness_policy':'completed_session_calendar','calendar_coverage_known':True}
        frame=frame.reset_index(drop=True)
        frame.attrs['market_data']=metadata
        return frame,metadata


def publish_eod_rows(rows):
    """Publish raw EOD rows into the same provenance-aware research cache.

    A conflicting legacy price basis is reported, never overwritten.
    """
    from data_store import data_coverage_repo
    from data_store.source_rights_gate import require_source_rights
    result = {'written_rows':0, 'conflicts':[], 'errors':[]}
    for row in rows:
        code=str(row['ts_code']).split('.')[0]
        contract=row.get('adjustment_contract') or {}
        if (row.get('source_id') not in ALL_SOURCES or contract.get('adjustment_mode')!='raw'
                or contract.get('basis_reference_status')!='known' or contract.get('basis_reference')!='unadjusted'):
            continue
        try:
            require_source_rights(_rights_source(row['source_id']),'ohlcv','current_review',frequency='1d')
            data_coverage_repo.record_observation_and_merge(code=code, frequency='1d',source=row['source_id'],
                adjustment_contract=contract,requested_start=row['trade_date'],requested_end=row['trade_date'],
                received_at=row.get('provider_received_at'),frame=pd.DataFrame([row]))
            result['written_rows']+=1
        except data_coverage_repo.AdjustmentBasisConflictError:
            result['conflicts'].append(code)
        except Exception as exc:
            result['errors'].append({'code':code,'error_type':type(exc).__name__})
    return result
