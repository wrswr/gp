"""Serial historical BaoStock fetch for frozen 116-stock extension; network requires --execute."""
from __future__ import annotations
import argparse, datetime as dt, hashlib, json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT))
OUT=ROOT/'runtime/research/intraday_stock_extension_116_20261021'
def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest().upper()
def atomic(path,payload):
 tmp=path.with_suffix(path.suffix+'.tmp'); tmp.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8'); tmp.replace(path)
def main():
 ap=argparse.ArgumentParser(description='Fetch preregistered old 5m bars with one BaoStock session; no live quotes.')
 ap.add_argument('--execute',action='store_true',help='start or resume the serial historical download')
 args=ap.parse_args()
 if not args.execute: ap.print_help(); return 0
 regp=OUT/'preregistration.json'; up=OUT/'universe.json'; auditp=OUT/'download_session_audit.json'
 reg=json.loads(regp.read_text(encoding='utf-8')); universe=json.loads(up.read_text(encoding='utf-8')); audit=json.loads(auditp.read_text(encoding='utf-8'))
 reg_hash=sha(regp); uh=sha(up)
 if audit.get('initial_preregistration_sha256')!=reg_hash or audit.get('frozen_universe_sha256')!=uh: raise RuntimeError('Frozen protocol/universe hash mismatch')
 if len(universe)!=116 or reg['sample_selection']['analysis_codes']!=116: raise RuntimeError('Frozen 116-stock universe mismatch')
 if reg.get('live_market_quotes_used') is not False: raise RuntimeError('Historical-only guard failed')
 from scripts import backtest_intraday_universe_year as c
 import baostock as bs
 c.RUN_ID=reg['study_id']; c.RUN_DIR=OUT; c.START_DATE=reg['raw_start']; c.END_DATE=reg['raw_end']
 OUT.mkdir(parents=True,exist_ok=True); (OUT/'bars').mkdir(exist_ok=True)
 mp=OUT/'download_manifest.json'; old=json.loads(mp.read_text(encoding='utf-8')) if mp.exists() else {}
 results=old.get('results',{})
 if old and old.get('preregistration_sha256_at_start')!=reg_hash: raise RuntimeError('Manifest belongs to another protocol')
 if set(results)-{r['code'] for r in universe}: raise RuntimeError('Manifest contains codes outside frozen sample')
 audit['initial_download_started_at']=audit.get('initial_download_started_at') or dt.datetime.now().astimezone().isoformat(); atomic(auditp,audit)
 manifest={'run_id':reg['study_id'],'source':'BaoStock query_history_k_data_plus frequency=5 adjustflag=3','start_date':reg['raw_start'],'end_date':reg['raw_end'],'universe_definition':'Frozen parent sample minus four prior outcome-exposed pilot stocks; 56 SH + 60 SZ main-board codes','universe_count':116,'workers':1,'live_market_quotes_used':False,'preregistration_sha256_at_start':reg_hash,'frozen_universe_sha256':uh,'started_at':old.get('started_at',audit['initial_download_started_at']),'results':results}; atomic(mp,manifest)
 todo=[r for r in universe if not (results.get(r['code'],{}).get('status')=='ok' and (OUT/'bars'/f"{r['code'].replace('.','_')}.csv.gz").exists())]
 print(f"Serial historical collection: {len(todo)} pending / 116; {reg['raw_start']}..{reg['raw_end']}; live quotes=False; workers=1",flush=True); print(f"PREREG_SHA256={reg_hash}; UNIVERSE_SHA256={uh}",flush=True)
 if not todo: print('All registered files already collected.',flush=True); return 0
 c._configure_socket_timeout(); c._configure_page_size(); c._START_DATE=reg['raw_start']; c._END_DATE=reg['raw_end']
 with c._suppress_stdout(): login=bs.login()
 if login.error_code!='0': raise RuntimeError(f'BaoStock login failed: {login.error_code} {login.error_msg}')
 c._BS=bs
 try:
  for i,row in enumerate(todo,1):
   try: item=c._fetch_one(row)
   except Exception as e: item={'code':row['code'],'name':row.get('name',''),'status':'error','rows':0,'error':str(e)}
   results[row['code']]=item; manifest['results']=results; manifest['updated_at']=dt.datetime.now().astimezone().isoformat(); atomic(mp,manifest)
   if i%10==0 or i==len(todo): print(f"Batch progress {i}/{len(todo)}; total success {sum(v.get('status')=='ok' for v in results.values())}/116; last {row['code']} {item.get('status')} rows={item.get('rows',0)}",flush=True)
 finally:
  with c._suppress_stdout(): bs.logout()
 manifest['finished_at']=dt.datetime.now().astimezone().isoformat(); manifest['completed_count']=sum(v.get('status')=='ok' for v in results.values()); manifest['error_count']=116-manifest['completed_count']; manifest['total_bars']=sum(int(v.get('rows') or 0) for v in results.values() if v.get('status')=='ok'); atomic(mp,manifest)
 audit['last_fetch_finished_at']=manifest['finished_at']; audit['integrity_validated_codes']=manifest['completed_count']; audit['integrity_failures']=[{'code':k,'reason':v.get('error','missing/error')} for k,v in results.items() if v.get('status')!='ok']; atomic(auditp,audit)
 print(f"Finished: {manifest['completed_count']}/116; errors={manifest['error_count']}; bars={manifest['total_bars']:,}",flush=True)
 return 0 if manifest['completed_count']==116 else 2
if __name__=='__main__': raise SystemExit(main())
