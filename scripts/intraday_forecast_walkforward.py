from __future__ import annotations
import datetime as dt, json, math, statistics, sys, types, urllib.request
from collections import Counter
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from zoneinfo import ZoneInfo

ROOT=Path(r'E:\lumo-trade')
DAY='2026-10-19'
TZ=ZoneInfo('Asia/Shanghai')
manifest=json.loads((ROOT/'runtime/results/intraday_monitor_20261019_manifest.json').read_text(encoding='utf-8'))
stocks=manifest['stocks']
# Import the application's exact live forecast_snapshot implementation while stubbing
# unrelated UI/database modules (the replay itself needs no DB or UI dependencies).
webui=types.ModuleType('webui'); webui.__path__=[]
core=types.ModuleType('webui.core'); core.RESULTS_DIR=str(ROOT/'runtime/results')
services=types.ModuleType('webui.services'); services.__path__=[]
journal=types.ModuleType('webui.services.intraday_forecast_journal')
webui.core=core; webui.services=services; services.intraday_forecast_journal=journal
sys.modules.update({'webui':webui,'webui.core':core,'webui.services':services,'webui.services.intraday_forecast_journal':journal})
sys.path.insert(0,str(ROOT))
from scripts.intraday_forecast_monitor import forecast_snapshot, MODEL_VERSION

def parse(stamp):
    d=dt.datetime.fromisoformat(str(stamp).replace('T',' '))
    return d.replace(tzinfo=TZ) if d.tzinfo is None else d.astimezone(TZ)

def get_rows(code):
    symbol=('sh' if code.startswith('6') else 'sz')+code
    url=f'https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol={symbol}&scale=5&ma=no&datalen=500'
    req=urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0 (compatible; LumoBacktest/1.0)'})
    with urllib.request.urlopen(req,timeout=25) as resp: raw=json.loads(resp.read().decode('utf-8'))
    rows=[]
    for x in raw:
        rows.append({'date':x.get('day'),'open':float(x.get('open') or 0),'high':float(x.get('high') or 0),'low':float(x.get('low') or 0),'close':float(x.get('close') or 0),'volume':float(x.get('volume') or 0)})
    return rows

def advance(anchor, minutes, day_rows):
    cursor=anchor
    day_records=[parse(x['date']) for x in day_rows if str(x.get('date') or '')[:10]==anchor.date().isoformat()]
    afternoon=[v for v in day_records if v.time()>=dt.time(13,0)]
    afternoon_start=min(afternoon).time() if afternoon else dt.time(13,0)
    for _ in range(minutes//5):
        if cursor.time()>=dt.time(15,0): return None
        if cursor.time()>=dt.time(11,30) and cursor.time()<dt.time(13,0):
            cursor=cursor.replace(hour=afternoon_start.hour,minute=afternoon_start.minute,second=0,microsecond=0); continue
        if cursor.time()==dt.time(11,30):
            cursor=cursor.replace(hour=afternoon_start.hour,minute=afternoon_start.minute,second=0,microsecond=0); continue
        cursor+=dt.timedelta(minutes=5)
        if cursor.time()>dt.time(15,0): return None
        if dt.time(11,30)<cursor.time()<dt.time(13,0):
            cursor=cursor.replace(hour=afternoon_start.hour,minute=afternoon_start.minute,second=0,microsecond=0)
    return cursor

fetched={}; errors={}
with ThreadPoolExecutor(max_workers=5) as pool:
    fs={pool.submit(get_rows,s['code']):s for s in stocks}
    for fut in as_completed(fs):
        item=fs[fut]
        try: fetched[item['code']]=fut.result()
        except Exception as e: errors[item['code']]=str(e)

snapshots=[]; bar_audit=[]
for stock in stocks:
    code=stock['code']; rows=sorted(fetched.get(code,[]),key=lambda x:str(x.get('date') or ''))
    day_rows=[x for x in rows if str(x.get('date') or '')[:10]==DAY and x['close']>0]
    bar_audit.append({'code':code,'name':stock['name'],'count':len(day_rows),'first':day_rows[0]['date'] if day_rows else None,'last':day_rows[-1]['date'] if day_rows else None,'error':errors.get(code)})
    day_rows.sort(key=lambda x:x['date'])
    for row in day_rows:
        bar_at=parse(row['date'])
        if not (dt.time(9,35)<=bar_at.time()<=dt.time(14,55)): continue
        now=bar_at+dt.timedelta(minutes=5)
        as_of_records=[x for x in rows if str(x.get('date') or '').replace('T',' ')[:19] <= row['date'][:19]]
        snap=forecast_snapshot(code,as_of_records,now)
        if not snap or snap.get('anchor_bar_at','')[:19]!=row['date'][:19]: continue
        confirmed=snap['direction'] not in ('方向未确认','unknown','')
        evaluation={}
        actual_map={str(x.get('date') or '').replace('T',' ')[:19]:x for x in day_rows}
        for h in (15,30,60):
            target=advance(bar_at,h,day_rows)
            key=str(h)
            if target is None:
                evaluation[key]={'status':'outside_same_day_session'}; continue
            target_key=target.strftime('%Y-%m-%d %H:%M:%S')
            actual=actual_map.get(target_key)
            if not actual or not confirmed:
                evaluation[key]={'status':'no_direction' if actual else 'missing_target','target_at':target_key}; continue
            actual_pct=(float(actual['close'])/float(snap['anchor_price'])-1)*100
            pred_pct=float(snap['predictions'][key]['change_pct'])
            pred_dir=1 if pred_pct>0 else -1 if pred_pct<0 else 0
            act_dir=1 if actual_pct>0 else -1 if actual_pct<0 else 0
            evaluation[key]={'status':'scored','target_at':target_key,'predicted_pct':pred_pct,'actual_pct':actual_pct,'error_pp':abs(pred_pct-actual_pct),'hit':pred_dir==act_dir}
        snapshots.append({'code':code,'name':stock['name'],'anchor_at':row['date'],'as_of':now.isoformat(timespec='seconds'),'anchor_price':snap['anchor_price'],'direction':snap['direction'],'predictions':snap['predictions'],'evaluation':evaluation})

summary={}
for h in (15,30,60):
    es=[s['evaluation'][str(h)] for s in snapshots]
    scored=[e for e in es if e['status']=='scored']
    actual_dirs=Counter(1 if e['actual_pct']>0 else -1 if e['actual_pct']<0 else 0 for e in scored)
    baseline=round(100*max(actual_dirs.values())/len(scored),2) if scored else None
    summary[str(h)]={'scored':len(scored),'hit':sum(e['hit'] for e in scored),'hit_rate_pct':round(100*sum(e['hit'] for e in scored)/len(scored),2) if scored else None,'majority_baseline_pct':baseline,'actual_direction_counts':dict(actual_dirs),'mae_pp':round(statistics.mean(e['error_pp'] for e in scored),4) if scored else None,'forecasts':len(snapshots),'confirmed':sum(s['direction']!='方向未确认' for s in snapshots),'no_direction_target_matured':sum(e['status']=='no_direction' for e in es),'outside':sum(e['status']=='outside_same_day_session' for e in es),'missing_target':sum(e['status']=='missing_target' for e in es)}

per_code=[]
for s in stocks:
    own=[x for x in snapshots if x['code']==s['code']]
    d={'code':s['code'],'name':s['name'],'snapshots':len(own),'confirmed':sum(x['direction']!='方向未确认' for x in own)}
    for h in (15,30,60):
        scored=[x['evaluation'][str(h)] for x in own if x['evaluation'][str(h)]['status']=='scored']
        d[str(h)]={'hit':sum(e['hit'] for e in scored),'scored':len(scored),'hit_rate_pct':round(100*sum(e['hit'] for e in scored)/len(scored),1) if scored else None,'mae_pp':round(statistics.mean(e['error_pp'] for e in scored),4) if scored else None}
    per_code.append(d)

out={'date':DAY,'model_version':MODEL_VERSION,'sample_seed':manifest['seed'],'sample':stocks,'bars':bar_audit,'bar_count_total':sum(x['count'] for x in bar_audit),'forecast_count':len(snapshots),'forecast_start':min((s['anchor_at'] for s in snapshots),default=None),'forecast_end':max((s['anchor_at'] for s in snapshots),default=None),'summary':summary,'per_stock':per_code,'snapshots':snapshots,'fetch_errors':errors}
raw_path=ROOT/'runtime/results/intraday_forecast_walkforward_20261019.json'
raw_path.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')

lines=['# 盘中五分钟预测回放验收报告（2026-10-19）','',f'- 模型：`{MODEL_VERSION}`（从项目当前 `scripts/intraday_forecast_monitor.py` 导入 `forecast_snapshot` 原实现）',f'- 样本：前序随机抽样的 {len(stocks)} 只沪深主板股票；随机种子 `{manifest["seed"]}`。',f'- 行情：Sina Finance 五分钟K线；本次取得 {sum(x["count"] for x in bar_audit)}/{len(stocks)*48} 条预期当日K线，覆盖 {sum(x["count"]==48 for x in bar_audit)}/{len(stocks)} 只股票。',f'- 回放：以每根K线完成时刻（标签时间+5分钟）生成预测；首根预测 `{out["forecast_start"]}`，末根锚点 `{out["forecast_end"]}`（其K线在15:00收完）。预测输入仅截至锚点的已完成K线；目标为 +15/+30/+60 个交易分钟，午休跳过。',f'- 纳入快照：{len(snapshots)}；方向已确认 {sum(s["direction"]!="方向未确认" for s in snapshots)}（覆盖率 {sum(s["direction"]!="方向未确认" for s in snapshots)/len(snapshots)*100:.2f}%）；方向未确认单独计数，不纳入方向胜率/误差。9:35至10:25因算法要求至少12根当日K线而无预测。','', '## 总体结果','','| 预测周期 | 有方向且目标已到的评分数 | 方向命中 | 命中率 | 多数方向基准 | 平均绝对误差（百分点） | 方向未确认但目标已到 | 超出当日时段 |','|---|---:|---:|---:|---:|---:|---:|---:|']
for h in ('15','30','60'):
    x=summary[h]; rate='—' if x['hit_rate_pct'] is None else f'{x["hit_rate_pct"]:.2f}%'; mae='—' if x['mae_pp'] is None else f'{x["mae_pp"]:.4f}'
    baseline='—' if x['majority_baseline_pct'] is None else f'{x["majority_baseline_pct"]:.2f}%'
    lines.append(f'| +{h}分钟 | {x["scored"]} | {x["hit"]} | {rate} | {baseline} | {mae} | {x["no_direction_target_matured"]} | {x["outside"]} |')
lines += ['', '## 逐股结果','','| # | 代码 | 名称 | 预测快照 | 确认方向 | +15m 命中/评分 | +30m 命中/评分 | +60m 命中/评分 |','|---:|---|---|---:|---:|---:|---:|---:|']
for i,x in enumerate(per_code,1):
    def hr(h): return f'{x[h]["hit"]}/{x[h]["scored"]}'
    lines.append(f'| {i} | {x["code"]} | {x["name"]} | {x["snapshots"]} | {x["confirmed"]} | {hr("15")} | {hr("30")} | {hr("60")} |')
lines += ['', '## 行情完整性','','| 代码 | 名称 | 当日K线数 | 首根 | 末根 | 获取错误 |','|---|---|---:|---|---|---|']
for x in bar_audit: lines.append(f'| {x["code"]} | {x["name"]} | {x["count"]} | {x["first"] or "—"} | {x["last"] or "—"} | {x["error"] or "—"} |')
lines += ['', '## 验收结论','',f'- **流程验收：** 行情成功 `{sum(x["count"]==48 for x in bar_audit)}/{len(stocks)}` 只；模型生成 `{len(snapshots)}` 个时点快照。',f'- **效果验收：** +15m 命中率 `{summary["15"]["hit_rate_pct"]}%` vs 多数方向基准 `{summary["15"]["majority_baseline_pct"]}%`（n={summary["15"]["scored"]}）；+30m `{summary["30"]["hit_rate_pct"]}%` vs `{summary["30"]["majority_baseline_pct"]}%`（n={summary["30"]["scored"]}）；+60m `{summary["60"]["hit_rate_pct"]}%` vs `{summary["60"]["majority_baseline_pct"]}%`（n={summary["60"]["scored"]}）。三档都低于简单多数方向基准，当前版本未通过预测效果验收；单日样本不能证明长期能力，也不应作为买卖点。', '- **时间边界：** 15:00 已收盘，无法在收盘后再产生可验证的盘中预测；因此最后一个可用预测锚点为14:55，其K线于15:00收完。+60分钟只对目标仍在当日交易时段内的快照计分；超出收盘的目标不跨夜计分。','- **数据限制：** Sina历史分钟行情回放不是当时实时保存的报价快照；仅用于算法的无未来数据回测。逐笔成交、盘口和真实盘中采集延迟没有纳入。','',f'- 逐条预测与评分明细：`{raw_path}`','']
report=ROOT/'docs/acceptance/intraday_forecast_walkforward_2026-10-19.md'
report.parent.mkdir(parents=True,exist_ok=True); report.write_text('\n'.join(lines),encoding='utf-8')
print(json.dumps({'report':str(report),'raw':str(raw_path),'bars':bar_audit,'forecast_count':len(snapshots),'summary':summary,'per_stock':per_code,'errors':errors},ensure_ascii=False,indent=2))

