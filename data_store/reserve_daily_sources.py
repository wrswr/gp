"""Bounded reserve chain: BaoStock raw -> TuShare token raw -> jvQuant token raw.

All calls retain source rights checks. No token is printed or placed in argv.
TuShare uses daily (raw), avoiding pro_bar/qfq's extra adjustment queries.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd

RESERVE_SOURCES=('baostock','tushare','jvquant')
RAW={'adjustment_mode':'raw','basis_reference_status':'known','basis_reference':'unadjusted'}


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


def _baostock(code,start,end):
    # SDK login/query has no reliable timeout. The entire child is killable.
    completed=subprocess.run([sys.executable,'-m','data_store.reserve_daily_sources',code,start,end],
        capture_output=True,text=True,timeout=20,check=False)
    lines=[line[9:] for line in completed.stdout.splitlines() if line.startswith('EOD_JSON:')]
    if completed.returncode or not lines: raise RuntimeError('baostock_worker_failed')
    payload=json.loads(lines[-1])
    if payload.get('error'): raise RuntimeError(payload['error'])
    return pd.DataFrame(payload['rows'])


def _reserve_tushare_token():
    # Explicit reserve-path authorization is separate from the global switch
    # that disables ordinary background TuShare scans.
    from data_store.ohlcv_fetch import _tushare_token
    token=_tushare_token()
    if token: return token
    from scripts.stock_filter_utils import load_tushare_config
    cfg=load_tushare_config()
    return str(os.getenv('TUSHARE_TOKEN') or (cfg.get('tushare') or {}).get('token') or cfg.get('token') or '').strip()


def _tushare(code,start,end):
    token=_reserve_tushare_token()
    if not token or token=='your_tushare_token_here': return None,'not_configured'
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
        # A vendor's suspended-session carry-forward row is status evidence,
        # not a newly traded price/volume observation. Never synthesize zeros.
        if statuses and not frame.empty:
            dates=pd.to_datetime(frame['timestamps']).dt.strftime('%Y-%m-%d')
            frame=frame.loc[~dates.map(lambda d:statuses.get(d)=='0')].copy()
        if statuses and frame.empty and all(v=='0' for v in statuses.values()):
            return frame,{'source':source,'status':'suspended','rows':0,'trading_statuses':statuses}

        if not frame.empty:
            stamp=pd.to_datetime(frame['timestamps']).dt.strftime('%Y-%m-%d')
            frame=frame.loc[(stamp>=_to_iso_date(start)) & (stamp<=_to_iso_date(end))].copy()
            # Preserve provider-supplied optional fields by date only.
            for field in ('pre_close','change','pct_chg'):
                if field in extra:
                    mapping=dict(zip(pd.to_datetime(extra['timestamps']).dt.strftime('%Y-%m-%d'),extra[field]))
                    frame[field]=pd.to_datetime(frame['timestamps']).dt.strftime('%Y-%m-%d').map(mapping)
        return frame,{'source':source,'status':'returned' if not frame.empty else 'empty',
                      'trading_statuses': {str(v.get('timestamps'))[:10]: str(v.get('tradestatus'))
                                           for v in extra.to_dict(orient='records') if v.get('tradestatus') is not None},
                      'rows':len(frame),'adjustment_contract':{**RAW,'provider':source+'_daily_raw'},
                      'received_at':datetime.now(ZoneInfo('UTC')).isoformat()}
    except Exception as exc:
        return pd.DataFrame(),{'source':source,'status':'request_error','error_type':type(exc).__name__,'rows':0}


def _worker(code,start,end):
    import baostock as bs
    from contextlib import redirect_stdout
    import io
    out=io.StringIO()
    rows=[]
    with redirect_stdout(out):
        login=bs.login()
        if str(login.error_code)!='0': raise RuntimeError('baostock_login_failed')
        try:
            symbol=('sh.' if code.startswith('6') else 'sz.')+code
            query=bs.query_history_k_data_plus(symbol,
                'date,open,high,low,close,volume,amount,pctChg,preclose,tradestatus,isST',
                start_date=pd.Timestamp(start).strftime('%Y-%m-%d'),end_date=pd.Timestamp(end).strftime('%Y-%m-%d'),
                frequency='d',adjustflag='3')
            if str(query.error_code)!='0': raise RuntimeError('baostock_query_failed')
            while query.next(): rows.append(dict(zip(query.fields,query.get_row_data())))
        finally: bs.logout()
    frame=pd.DataFrame(rows).rename(columns={'date':'timestamps','pctChg':'pct_chg','preclose':'pre_close'})
    return frame.to_dict(orient='records')


if __name__=='__main__':
    try: result={'rows':_worker(*sys.argv[1:4])}
    except Exception as e: result={'error':type(e).__name__}
    print('EOD_JSON:'+json.dumps(result,ensure_ascii=True))
