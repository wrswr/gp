from __future__ import annotations
import concurrent.futures, datetime as dt, json, math, random, statistics, sys, types, urllib.request
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo
ROOT=Path(r'E:\lumo-trade'); DAY='2026-10-19'; TZ=ZoneInfo('Asia/Shanghai')
webui=types.ModuleType('webui'); webui.__path__=[]; core=types.ModuleType('webui.core'); core.RESULTS_DIR=str(ROOT/'runtime/results')
services=types.ModuleType('webui.services'); services.__path__=[]; journal=types.ModuleType('webui.services.intraday_forecast_journal')
webui.core=core; webui.services=services; services.intraday_forecast_journal=journal
sys.modules.update({'webui':webui,'webui.core':core,'webui.services':services,'webui.services.intraday_forecast_journal':journal})
sys.path.insert(0,str(ROOT)); import scripts.intraday_forecast_monitor as monitor
monitor.DIRECTIONAL_FORECAST_VALIDATED = True  # study the original v4 rule, before the safety gate
forecast_snapshot = monitor.forecast_snapshot
MODEL_VERSION = "five-minute-drift-v4"

def req_json(url):
 req=urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0 (compatible; LumoResearch/1.0)','Referer':'https://finance.sina.com.cn/'})
 with urllib.request.urlopen(req,timeout=25) as r:return json.loads(r.read().decode('utf-8','replace'))
def page(p):return req_json(f'https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData?page={p}&num=100&sort=code&asc=1&node=hs_a&symbol=&_s_r_a=page')
with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex: pages=list(ex.map(page,range(1,70)))
pool={}
for pg in pages:
 for x in pg or []:
  code=str(x.get('code') or '').zfill(6); name=str(x.get('name') or '')
  if code.startswith(('600','601','603','605','000','001','002','003')) and len(code)==6 and not any(t in name.upper() for t in ('ST','退','N*')):pool[code]={'code':code,'name':name}
candidates=list(pool.values());random.Random(202610190935).shuffle(candidates)
def get_data(stock):
 code=stock['code'];symbol=('sh' if code.startswith('6') else 'sz')+code
 try:
  raw=req_json(f'https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol={symbol}&scale=5&ma=no&datalen=500')
  rows=[{'date':x.get('day'),'open':float(x.get('open') or 0),'high':float(x.get('high') or 0),'low':float(x.get('low') or 0),'close':float(x.get('close') or 0),'volume':float(x.get('volume') or 0)} for x in raw]
  n=sum(str(r.get('date') or '')[:10]==DAY for r in rows)
  return {'stock':stock,'rows':rows} if n==48 else None
 except Exception:return None
with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
 futures=(ex.submit(get_data,x) for x in candidates[:700]); data=[]
 for f in concurrent.futures.as_completed(list(futures)):
  x=f.result()
  if x:data.append(x)
  if len(data)>=300:break
random.Random(20261019).shuffle(data); groups=[data[i*100:(i+1)*100] for i in range(3)]
cache_path=ROOT/'runtime/results/intraday_100x3_bars_20261019.json'
cache_path.write_text(json.dumps({'date':DAY,'universe_size':len(pool),'groups':groups},ensure_ascii=False,separators=(',',':')),encoding='utf-8')
def parse(v):
 x=dt.datetime.fromisoformat(str(v).replace('T',' '));return x.replace(tzinfo=TZ) if x.tzinfo is None else x.astimezone(TZ)
def reg(v):
 n=len(v);xm=(n-1)/2;ym=sum(v)/n;den=sum((i-xm)**2 for i in range(n));return sum((i-xm)*(x-ym) for i,x in enumerate(v))/den if den else 0
# Compute every v4 snapshot and its prospective feature exactly once; threshold scans use the frozen observations.
observations=[]
for group_id,group in enumerate(groups,1):
 for item in group:
  stock=item['stock'];rows=sorted(item['rows'],key=lambda r:str(r.get('date') or ''));today=sorted([r for r in rows if str(r.get('date') or '')[:10]==DAY],key=lambda r:r['date']);daymap={r['date'][:19]:i for i,r in enumerate(today)}
  for row in today:
   anchor=parse(row['date'])
   if not(dt.time(9,35)<=anchor.time()<=dt.time(14,55)):continue
   known=[r for r in rows if str(r.get('date') or '').replace('T',' ')[:19]<=row['date'][:19]]
   snap=forecast_snapshot(stock['code'],known,anchor+dt.timedelta(minutes=5))
   if not snap or str(snap.get('anchor_bar_at') or '')[:19]!=row['date'][:19]:continue
   sess=[r for r in known if str(r.get('date') or '')[:10]==DAY and float(r.get('close') or 0)>0];cl=[float(r['close']) for r in sess[-24:]];logs=[math.log(v) for v in cl];rets=[math.log(cl[i]/cl[i-1]) for i in range(1,len(cl))];absr=sorted(abs(v) for v in rets);med=absr[len(absr)//2] if absr else 0;clip=[max(-3*med,min(3*med,v)) for v in rets] if med else rets;sig=statistics.stdev(clip) if len(clip)>1 else 0
   drift=max(-.002,min(.002,(reg(logs[-12:])*.35+reg(logs[-6:])*.65)*.8));snr=abs(drift)*math.sqrt(3)/sig if sig>1e-12 else 0
   ev={}
   for h,off in ((15,3),(30,6),(60,12)):
    ix=daymap[row['date'][:19]]+off
    if ix>=len(today):ev[str(h)]={'status':'outside'};continue
    actual=(today[ix]['close']/snap['anchor_price']-1)*100
    pred=float(snap['predictions'][str(h)]['change_pct'])
    ev[str(h)]={'status':'scorable','actual':actual,'pred':pred}
   observations.append({'group':group_id,'code':stock['code'],'name':stock['name'],'anchor':row['date'],'v4_confirmed':snap['direction']!='方向未确认','direction':snap['direction'],'snr15':snr,'evaluation':ev})

def stats(group_id,threshold):
 selected=[o for o in observations if o['group']==group_id and o['v4_confirmed'] and o['snr15']>=threshold]
 allobs=[o for o in observations if o['group']==group_id];result={'forecasts':len(allobs),'v4_signals':sum(o['v4_confirmed'] for o in allobs),'signals':len(selected),'coverage_pct':round(100*len(selected)/len(allobs),2) if allobs else None}
 for h in ('15','30','60'):
  scored=[o['evaluation'][h] for o in selected if o['evaluation'][h]['status']=='scorable'];dirs=Counter(1 if e['actual']>0 else -1 if e['actual']<0 else 0 for e in scored);hits=sum((1 if e['pred']>0 else -1 if e['pred']<0 else 0)==(1 if e['actual']>0 else -1 if e['actual']<0 else 0) for e in scored)
  result[h]={'n':len(scored),'hits':hits,'hit_pct':round(100*hits/len(scored),2) if scored else None,'majority_baseline_pct':round(100*max(dirs.values())/len(scored),2) if scored else None,'mae_pp':round(statistics.mean(abs(e['pred']-e['actual']) for e in scored),4) if scored else None,'zero_mae_pp':round(statistics.mean(abs(e['actual']) for e in scored),4) if scored else None}
 return result
thresholds=(0,.1,.2,.3,.4,.5,.65,.8,1.,1.25,1.5)
rounds=[]
for g in range(1,4):rounds.append({'round':g,'baseline':stats(g,0),'threshold_scan':[{'threshold':t,'stats':stats(g,t)} for t in thresholds]})
out={'date':DAY,'model':MODEL_VERSION,'universe_size':len(pool),'stocks_downloaded':len(data),'observations':len(observations),'groups':[[{'code':i['stock']['code'],'name':i['stock']['name']} for i in g] for g in groups],'rounds':rounds,'cache':str(cache_path)}
result_path=ROOT/'runtime/results/intraday_100x3_study_20261019.json';result_path.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({'universe':len(pool),'stocks':len(data),'observations':len(observations),'rounds':rounds,'result':str(result_path),'cache':str(cache_path)},ensure_ascii=False,indent=2))
