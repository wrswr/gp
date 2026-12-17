"""Bounded reserve chain: BaoStock raw -> TuShare token raw -> jvQuant token raw.

All calls retain source rights checks. No token is printed or placed in argv.
TuShare uses daily (raw), avoiding pro_bar/qfq's extra adjustment queries.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd

RESERVE_SOURCES=('baostock','tushare','jvquant')
RAW={'adjustment_mode':'raw','basis_reference_status':'known','basis_reference':'unadjusted'}
_TUSHARE_DAILY_CACHE = {}
_TUSHARE_DAILY_CACHE_LOCK = threading.Lock()
_BAOSTOCK_STATUS_WRITE_LOCK = threading.Lock()


class _BaostockWorkerFailure(RuntimeError):
    """Safe provider failure code; deliberately excludes SDK error messages."""

    def __init__(self, code: str):
        self.safe_code = str(code or "baostock_worker_failed")[:80]
        super().__init__(self.safe_code)


def _budget(source,limit=20):
    from webui.services.paths import user_root
    base=Path(os.environ.get('KRONOS_USER_DIR') or user_root())
    # Honor account config for quota accounting too.
    from data_store.source_access_settings import settings_path
    cfg=settings_path()
    base=cfg.parent.parent if cfg else base
    path=base/'config/reserve_source_usage.sqlite'
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=5)) as c, c:
        c.execute('CREATE TABLE IF NOT EXISTS usage(day TEXT,source TEXT,n INTEGER,PRIMARY KEY(day,source))')
        c.execute('BEGIN IMMEDIATE')
        day=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
        row=c.execute('SELECT n FROM usage WHERE day=? AND source=?',(day,source)).fetchone()
        if row and row[0]>=limit: return False
        c.execute('INSERT INTO usage VALUES(?,?,1) ON CONFLICT(day,source) DO UPDATE SET n=n+1',(day,source))
    return True


def _baostock(code,start,end,adjustflag='3'):
    # SDK login/query has no reliable timeout. The entire child is killable.
    completed=subprocess.run([sys.executable,'-m','data_store.reserve_daily_sources',code,start,end,adjustflag],
        capture_output=True,text=True,timeout=20,check=False)
    lines=[line[9:] for line in completed.stdout.splitlines() if line.startswith('EOD_JSON:')]
    if completed.returncode or not lines: raise _BaostockWorkerFailure('baostock_worker_failed')
    payload=json.loads(lines[-1])
    if payload.get('error_code'):
        raise _BaostockWorkerFailure(payload['error_code'])
    if payload.get('error'):
        raise _BaostockWorkerFailure('baostock_worker_failed')
    return pd.DataFrame(payload['rows'])


def fetch_baostock_qfq(code, start, end):
    """Request front-adjusted bars for a verified after-close backfill."""
    from data_store.ohlcv_fetch import _canonicalize_daily_frame
    from data_store.source_rights_gate import require_source_rights

    source = "baostock"
    require_source_rights(source, "ohlcv", "current_review", frequency="1d")
    try:
        raw = _baostock(code, start, end, "2")
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        return pd.DataFrame(), {
            "source": source, "status": "request_error", "error_type": type(exc).__name__,
            "error_code": (exc.safe_code if isinstance(exc, _BaostockWorkerFailure)
                           else "baostock_worker_timeout"),
        }
    if raw.empty:
        return raw, {"source": source, "status": "empty"}
    if "adjustflag" not in raw or not raw["adjustflag"].eq("2").all():
        return pd.DataFrame(), {"source": source, "status": "unexpected_adjustment"}
    trading_statuses = {}
    if {"timestamps", "tradestatus"}.issubset(raw.columns):
        from data_store.connection import get_conn
        from datetime import datetime
        from zoneinfo import ZoneInfo

        received_at = datetime.now(ZoneInfo("UTC")).isoformat()
        conn = get_conn()
        status_records = [
            (str(row["timestamps"])[:10].replace("-", ""), str(row["tradestatus"]))
            for row in raw.to_dict(orient="records")
            if str(row.get("tradestatus", "")) in {"0", "1"}
        ]
        trading_statuses = dict(status_records)
        status_rows = [
            (code, day, source, status, received_at)
            for day, status in status_records
        ]
        # Serialize the status write for callers that may share this process;
        # BaoStock network sessions themselves must remain single-connection.
        with _BAOSTOCK_STATUS_WRITE_LOCK:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    """INSERT INTO security_daily_status(code,trade_date,source,status,received_at)
                       VALUES(?,?,?,?,?)
                       ON CONFLICT(code,trade_date,source) DO UPDATE SET
                           status=excluded.status,received_at=excluded.received_at""",
                    status_rows,
                )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
    anchor = raw.loc[raw["timestamps"].eq(end)]
    if len(anchor) != 1 or anchor.iloc[0]["isST"] != "0" or anchor.iloc[0]["tradestatus"] != "1":
        return pd.DataFrame(), {"source": source, "status": "anchor_not_verified_as_traded_non_st"}
    frame = _canonicalize_daily_frame(raw.loc[raw["tradestatus"].eq("1")], source=source)
    return frame, {
        "source": source, "status": "returned", "rows": len(frame), "adjustflag": "2",
        "received_at": datetime.now(ZoneInfo("UTC")).isoformat(),
        "trading_statuses": trading_statuses,
        "provider_status_row_count": len(trading_statuses),
        "provider_status_start": min(trading_statuses) if trading_statuses else None,
        "provider_status_end": max(trading_statuses) if trading_statuses else None,
    }


def _reserve_tushare_token():
    # Explicit reserve-path authorization is separate from the global switch
    # that disables ordinary background TuShare scans.
    from data_store.ohlcv_fetch import _tushare_token
    token=_tushare_token()
    if token: return token
    from scripts.stock_filter_utils import load_tushare_config
    cfg=load_tushare_config()
    return str(os.getenv('TUSHARE_TOKEN') or (cfg.get('tushare') or {}).get('token') or cfg.get('token') or '').strip()


def _tushare_daily_market_day(trade_date):
    """Fetch one completed Tushare daily market batch and share it across codes.

    The provider recommends date-based pulls for the full market. The EOD
    worker calls its per-code adapter, so this small process-local cache turns
    those calls into one provider request per trade date instead of thousands.
    """
    day = str(trade_date or '').strip().replace('-', '')[:8]
    if len(day) != 8 or not day.isdigit():
        return pd.DataFrame(), 'invalid_trade_date', {}
    cached = _TUSHARE_DAILY_CACHE.get(day)
    if cached is not None:
        return cached['frame'].copy(), cached['status'], dict(cached['metadata'])

    # Serialize cache misses so parallel stock workers cannot issue duplicate
    # full-market requests for the same date.
    with _TUSHARE_DAILY_CACHE_LOCK:
        cached = _TUSHARE_DAILY_CACHE.get(day)
        if cached is not None:
            return cached['frame'].copy(), cached['status'], dict(cached['metadata'])
        token = _reserve_tushare_token()
        if not token or token == 'your_tushare_token_here':
            return pd.DataFrame(), 'not_configured', {}
        from data_store.source_rights_gate import require_source_rights
        require_source_rights('tushare_pro', 'ohlcv', 'current_review', frequency='1d')
        if not _budget('tushare', int(os.getenv('EOD_TOKEN_DAILY_LIMIT', '20'))):
            return pd.DataFrame(), 'local_budget_exhausted', {}

        import hashlib
        import requests
        payload = {
            'api_name': 'daily', 'token': token,
            'params': {'trade_date': day},
            'fields': 'ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount',
        }
        try:
            with requests.Session() as session:
                response = session.post('https://api.tushare.pro', json=payload, timeout=(3, 10))
                response.raise_for_status()
                result = response.json()
                received_at = datetime.now(ZoneInfo('UTC')).isoformat()
        except Exception as exc:
            return pd.DataFrame(), 'request_error', {'error_type': type(exc).__name__}
        if str(result.get('code')) != '0':
            message = str(result.get('msg') or '')
            status = ('supplier_permission_denied'
                      if any(value in message.lower() for value in ('权限', '积分', 'permission'))
                      else 'supplier_rejected')
            return pd.DataFrame(), status, {'error_type': 'TushareProviderRejected'}

        data = result.get('data') or {}
        frame = pd.DataFrame(data.get('items') or [], columns=data.get('fields') or [])
        required = {'ts_code', 'trade_date', 'open', 'high', 'low', 'close', 'vol', 'amount'}
        if frame.empty:
            return pd.DataFrame(), 'empty', {'provider_rows': 0, 'trade_date': day}
        if not required.issubset(frame.columns):
            return pd.DataFrame(), 'invalid_payload', {
                'provider_rows': len(frame), 'missing_fields': sorted(required - set(frame.columns)),
            }
        if len(frame) >= 6000 or frame['ts_code'].astype(str).duplicated().any():
            return pd.DataFrame(), 'invalid_payload', {
                'provider_rows': len(frame), 'reason': 'possible_provider_truncation_or_duplicate_codes',
            }
        if not frame['trade_date'].astype(str).eq(day).all():
            return pd.DataFrame(), 'invalid_payload', {'provider_rows': len(frame), 'reason': 'trade_date_mismatch'}

        numeric = ['open', 'high', 'low', 'close', 'vol', 'amount']
        for field in numeric:
            frame[field] = pd.to_numeric(frame[field], errors='coerce')
        valid = frame[numeric].notna().all(axis=1)
        valid &= frame[numeric].ge(0).all(axis=1)
        valid &= (frame[['open', 'high', 'low', 'close']] > 0).all(axis=1)
        valid &= frame['high'].ge(frame[['open', 'close']].max(axis=1))
        valid &= frame['low'].le(frame[['open', 'close']].min(axis=1))
        valid &= frame['high'].ge(frame['low'])
        valid &= ~((frame['vol'] > 0) & (frame['amount'] <= 0))
        frame = frame.loc[valid].copy()
        frame['timestamps'] = pd.to_datetime(frame['trade_date'], format='%Y%m%d').dt.strftime('%Y-%m-%d 00:00:00')
        frame['volume'] = frame['vol'] * 100.0
        frame['amount'] = frame['amount'] * 1000.0
        frame = frame.rename(columns={'ts_code': 'provider_ts_code'})
        metadata = {
            'trade_date': day, 'provider': 'tushare_pro_daily',
            'endpoint': 'https://api.tushare.pro/daily', 'provider_rows': len(data.get('items') or []),
            'valid_rows': len(frame), 'excluded_invalid_rows': int(len(data.get('items') or []) - len(frame)),
            'received_at': received_at,
            'response_sha256': hashlib.sha256(response.content).hexdigest(),
            'adjustment_contract': {**RAW, 'provider': 'tushare_daily_raw',
                                    'parameters': {'trade_date': day, 'frequency': '1d'}},
        }
        _TUSHARE_DAILY_CACHE.clear()
        _TUSHARE_DAILY_CACHE[day] = {'frame': frame, 'status': 'returned', 'metadata': metadata}
        return frame.copy(), 'returned', dict(metadata)


def fetch_tushare_daily_market_batch(trade_date, *, purpose='current_review'):
    """Public adapter entry point for a single full-market Tushare daily batch."""
    from data_store.source_rights_gate import require_source_rights
    require_source_rights('tushare_pro', 'ohlcv', purpose, frequency='1d')
    frame, status, metadata = _tushare_daily_market_day(trade_date)
    return frame.rename(columns={'provider_ts_code': 'ts_code'}), {
        **metadata, 'status': status, 'source': 'tushare',
    }


def _tushare(code,start,end):
    token=_reserve_tushare_token()
    if not token or token=='your_tushare_token_here': return None,'not_configured'
    start_day = str(start).replace('-', '')[:8]
    end_day = str(end).replace('-', '')[:8]
    code_digits = ''.join(ch for ch in str(code).split('.', 1)[0] if ch.isdigit())
    if start_day == end_day:
        batch, batch_status, batch_meta = _tushare_daily_market_day(end_day)
        if batch_status != 'returned':
            return None, batch_status
        suffix = 'SH' if code_digits.startswith(('5', '6', '9')) else 'SZ'
        match = batch.loc[batch['provider_ts_code'].eq(f'{code_digits}.{suffix}')]
        if match.empty:
            return pd.DataFrame(), 'empty'
        row = match.iloc[0]
        frame = pd.DataFrame([{
            'timestamps': row['timestamps'], 'open': row['open'], 'high': row['high'],
            'low': row['low'], 'close': row['close'], 'pre_close': row.get('pre_close'),
            'change': row.get('change'), 'pct_chg': row.get('pct_chg'),
            'volume': row['volume'], 'amount': row['amount'],
        }])
        frame.attrs['provider_observation'] = {
            'provider': batch_meta.get('provider'), 'endpoint': batch_meta.get('endpoint'),
            'batch_trade_date': end_day, 'batch_returned_rows': batch_meta.get('valid_rows'),
            'response_sha256': batch_meta.get('response_sha256'),
            'provider_received_at': batch_meta.get('received_at'),
        }
        return frame, 'returned'
    if not _budget('tushare',int(os.getenv('EOD_TOKEN_DAILY_LIMIT','20'))): return None,'local_budget_exhausted'
    # requests' exception may contain credentials, so only report its type.
    import requests
    payload={'api_name':'daily','token':token,'params':{
        'ts_code':code+('.SH' if code.startswith('6') else '.SZ'),
        'start_date':start.replace('-',''),'end_date':end.replace('-','')},
        'fields':'ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount'}
    with requests.Session() as session:
        response=session.post('https://api.tushare.pro',json=payload,timeout=(3,8))
        response.raise_for_status()
        result=response.json()
    if str(result.get('code'))!='0':
        message=str(result.get('msg') or '')
        return None,('supplier_permission_denied' if any(v in message for v in ('权限','积分','permission'))
                     else 'supplier_rejected')
    data=result.get('data') or {}
    frame=pd.DataFrame(data.get('items') or [],columns=data.get('fields') or [])
    if frame.empty: return frame,'empty'
    frame=frame.rename(columns={'trade_date':'timestamps','vol':'volume'})
    frame['timestamps']=pd.to_datetime(frame['timestamps'],format='%Y%m%d').dt.strftime('%Y-%m-%d 00:00:00')
    frame['volume']=pd.to_numeric(frame['volume'],errors='coerce')*100
    frame['amount']=pd.to_numeric(frame['amount'],errors='coerce')*1000
    received_at=datetime.now(ZoneInfo('UTC')).isoformat()
    frame.attrs['provider_observation'] = {
        'provider': 'tushare_pro_daily',
        'provider_contract_version': 'tushare-pro-daily-range-v1',
        'endpoint': 'https://api.tushare.pro/daily',
        'response_sha256': hashlib.sha256(response.content).hexdigest(),
        'received_at': received_at,
        'trade_date_start': start_day, 'trade_date_end': end_day,
    }
    return frame,'returned'


def _jvquant(code):
    from data_store.source_access_settings import settings_path
    from webui.services.jvquant_fallback_service import JvQuantFallbackService
    cfg=settings_path()
    root=cfg.parent if cfg else Path(os.getenv('KRONOS_CONFIG_DIR','runtime/config'))
    service=JvQuantFallbackService(root)
    result=service.fallback(code,limit=500)
    if not result.get('available'): return None,result.get('status','unavailable')
    return pd.DataFrame(result['records']).rename(columns={'date':'timestamps'}),'returned'


def fetch_reserve_daily(source,code,start,end,*,purpose='current_review'):
    from data_store.source_rights_gate import require_source_rights
    from data_store.ohlcv_fetch import _canonicalize_daily_frame,_to_iso_date
    actual='tushare_pro' if source=='tushare' else source
    try:
        require_source_rights(actual,'ohlcv',purpose,frequency='1d')
    except PermissionError:
        return pd.DataFrame(),{'source':source,'status':'blocked_by_policy','rows':0}
    try:
        if source=='baostock': frame,status=_baostock(code,start,end),'returned'
        elif source=='tushare': frame,status=_tushare(code,start,end)
        elif source=='jvquant': frame,status=_jvquant(code)
        else: return pd.DataFrame(),{'source':source,'status':'unsupported'}
        if frame is None: return pd.DataFrame(),{'source':source,'status':status,'rows':0}
        extra=frame.copy()
        statuses={str(v.get('timestamps'))[:10]:str(v.get('tradestatus'))
                  for v in extra.to_dict(orient='records') if v.get('tradestatus') is not None}
        if statuses:
            from data_store.connection import get_conn
            conn=get_conn()
            conn.execute('CREATE TABLE IF NOT EXISTS security_daily_status(code TEXT,trade_date TEXT,source TEXT,status TEXT,received_at TEXT,PRIMARY KEY(code,trade_date,source))')
            conn.executemany('INSERT INTO security_daily_status VALUES(?,?,?,?,?) ON CONFLICT(code,trade_date,source) DO UPDATE SET status=excluded.status,received_at=excluded.received_at',
                [(code,d,source,v,datetime.now(ZoneInfo('UTC')).isoformat()) for d,v in statuses.items()])
        frame=_canonicalize_daily_frame(frame,source=source)
        st_by_date = {}
        if source == 'baostock' and 'isST' in extra:
            st_by_date = {str(row['timestamps'])[:10]: str(row['isST']).strip()
                          for row in extra.to_dict(orient='records')
                          if str(row['isST']).strip() in {'0', '1'}}
        # A vendor's suspended-session carry-forward row is status evidence,
        # not a newly traded price/volume observation. Never synthesize zeros.
        if statuses and not frame.empty:
            dates=pd.to_datetime(frame['timestamps']).dt.strftime('%Y-%m-%d')
            frame=frame.loc[~dates.map(lambda d:statuses.get(d)=='0')].copy()
        if statuses and frame.empty and all(v=='0' for v in statuses.values()):
            return frame,{'source':source,'status':'suspended','rows':0,'trading_statuses':statuses,
                          'st_by_date':st_by_date}

        if not frame.empty:
            stamp=pd.to_datetime(frame['timestamps']).dt.strftime('%Y-%m-%d')
            frame=frame.loc[(stamp>=_to_iso_date(start)) & (stamp<=_to_iso_date(end))].copy()
            # Preserve provider-supplied optional fields by date only.
            for field in ('pre_close','change','pct_chg'):
                if field in extra:
                    mapping=dict(zip(pd.to_datetime(extra['timestamps']).dt.strftime('%Y-%m-%d'),extra[field]))
                    frame[field]=pd.to_datetime(frame['timestamps']).dt.strftime('%Y-%m-%d').map(mapping)
        provider_observation = dict(getattr(extra, 'attrs', {}).get('provider_observation') or {})
        if source == 'tushare' and provider_observation:
            provider_observation['batch_cached'] = bool(provider_observation.get('batch_trade_date'))
        return frame,{'source':source,'status':'returned' if not frame.empty else 'empty',
                      'st_by_date':st_by_date,
                      'trading_statuses': {str(v.get('timestamps'))[:10]: str(v.get('tradestatus'))
                                           for v in extra.to_dict(orient='records') if v.get('tradestatus') is not None},
                      'rows':len(frame),'adjustment_contract':{**RAW,'provider':source+'_daily_raw'},
                      'provider_observation':provider_observation,
                      'received_at':datetime.now(ZoneInfo('UTC')).isoformat()}
    except Exception as exc:
        return pd.DataFrame(),{'source':source,'status':'request_error','error_type':type(exc).__name__,'rows':0}



def _worker(code,start,end,adjustflag='3'):
    import baostock as bs
    from contextlib import redirect_stdout
    import io
    out=io.StringIO()
    rows=[]
    with redirect_stdout(out):
        login=bs.login()
        login_code = str(getattr(login, 'error_code', '') or '')
        if login_code != '0':
            safe = login_code if login_code.isdigit() else 'unknown'
            raise _BaostockWorkerFailure(f'baostock_login_failed:{safe}')
        try:
            symbol=('sh.' if code.startswith('6') else 'sz.')+code
            query=bs.query_history_k_data_plus(symbol,
                'date,open,high,low,close,volume,amount,pctChg,preclose,tradestatus,isST,adjustflag',
                start_date=pd.Timestamp(start).strftime('%Y-%m-%d'),end_date=pd.Timestamp(end).strftime('%Y-%m-%d'),
                frequency='d',adjustflag=adjustflag)
            query_code = str(getattr(query, 'error_code', '') or '')
            if query_code != '0':
                safe = query_code if query_code.isdigit() else 'unknown'
                raise _BaostockWorkerFailure(f'baostock_query_failed:{safe}')
            while query.next(): rows.append(dict(zip(query.fields,query.get_row_data())))
        finally: bs.logout()
    frame=pd.DataFrame(rows).rename(columns={'date':'timestamps','pctChg':'pct_chg','preclose':'pre_close'})
    return frame.to_dict(orient='records')


if __name__=='__main__':
    try: result={'rows':_worker(*sys.argv[1:5])}
    except _BaostockWorkerFailure as e: result={'error_code':e.safe_code}
    except Exception as e: result={'error_code':f'baostock_worker_{type(e).__name__}'}
    print('EOD_JSON:'+json.dumps(result,ensure_ascii=True))
