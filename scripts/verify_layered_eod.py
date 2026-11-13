"""Actual scheduler -> provider chain -> database -> business reader verification."""
import json
import os
from pathlib import Path
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

root=Path(os.environ['KRONOS_USER_DIR'])/'research/layered_eod_20261113'
root=root/time.strftime('%H%M%S')
root.mkdir(parents=True)
for key,name in [('EOD_CONTROL_STATE_PATH','control.json'),('EOD_ROSTER_PATH','roster.json'),
                 ('EOD_OUTPUT_ROOT','snapshots'),('EOD_REQUEST_LEDGER_PATH','requests.jsonl')]:
    os.environ[key]=str(root/name)
from data_store.eod_control_state import write_control,write_expected_roster
from scripts.eod_collector_scheduler import run_once
from data_store.daily_market_data_service import get_daily
from data_store.connection import get_conn,close_conn
codes=['600036.SH','000725.SZ','002129.SZ']
write_control(True)
write_expected_roster([{'ts_code':c,'status':'unknown'} for c in codes])
start=time.monotonic()
result=run_once('20261112')
print(json.dumps({'seconds':round(time.monotonic()-start,2),'status':result.get('status'),
                  'cache_write':result.get('cache_write'),'sources':result.get('source_details')},ensure_ascii=False),flush=True)
business=[]
for code in codes:
    try:
        frame,meta=get_daily(code,'20261112','20261112',allow_fetch=False)
        business.append({'code':code,'status':'hit','rows':len(frame),'cache':meta['cache_status']})
    except Exception as e:
        business.append({'code':code,'status':'unavailable','reason':str(e),'error_type':type(e).__name__})
report={'result':result,'business_reads':business}
(root/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
print(json.dumps({'business_reads':business,'report':str(root/'verification.json')},ensure_ascii=False),flush=True)
close_conn()
