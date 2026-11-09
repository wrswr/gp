"""Score a preregistered fixed 200-session trend diagnostic (no tuning)."""
import datetime as dt, hashlib, json, math, sys
from pathlib import Path
import numpy as np, pandas as pd
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from analysis.market_regime import forward_returns_for_dates

OUT=ROOT/"runtime/research/market_cycle_index_audit_20261021"
PRE=OUT/"long_trend_addendum_preregistration.json"; DATA=OUT/"frozen_index_ohlc.csv"; MAN=OUT/"frozen_input_manifest.json"
pre=json.loads(PRE.read_text(encoding="utf-8")); manifest=json.loads(MAN.read_text(encoding="utf-8"))
sha=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest().upper()
assert pre["status"]=="preregistered_before_alternative_outcome_scoring" and pre["scored"] is False
assert sha(DATA)==pre["data"]["frozen_input_sha256"]==manifest["file_sha256"]
frame=pd.read_csv(DATA,dtype={"ts_code":str,"trade_date":str}); frame["day"]=frame["trade_date"].str.zfill(8)
bars={};bull_by_code={}
for code,g in frame.groupby("ts_code",sort=True):
    g=g.sort_values("day").reset_index(drop=True)
    close=g["close"].astype(float); sma=close.rolling(200,min_periods=200).mean()
    bull_by_code[code]=dict(zip(g["day"],(close>sma).where(sma.notna())))
    bars[code]=[{"day":d,"open":float(o),"close":float(c)} for d,o,c in zip(g["day"],g["open"],g["close"])]
days=sorted(set.intersection(*(set(x) for x in bull_by_code.values())))
states={}
for d in days:
    flags=[bull_by_code[c][d] for c in sorted(bull_by_code)]
    if any(pd.isna(x) for x in flags): continue
    n=sum(bool(x) for x in flags)
    states[d]="risk_on" if n==2 else "risk_off" if n==0 else "neutral"
ordmap={"risk_off":0,"neutral":1,"risk_on":2}
forward={}
for h in (5,20,60):
    per={c:forward_returns_for_dates(bars[c],sorted(states),horizon=h) for c in bars}
    common=sorted(set(states).intersection(*(set(per[c]) for c in per)))
    forward[h]={d:float(np.mean([per[c][d] for c in per])) for d in common}

def spearman(a,b):
    ra=pd.Series(a).rank(method="average").to_numpy(float); rb=pd.Series(b).rank(method="average").to_numpy(float)
    if len(ra)<2 or np.std(ra)==0 or np.std(rb)==0:return None
    return float(np.corrcoef(ra,rb)[0,1])
def rows(h,fn=None):
    ds=[d for d in sorted(set(states).intersection(forward[h])) if fn is None or fn(d)]
    st=np.asarray([ordmap[states[d]] for d in ds],np.int8); ret=np.asarray([forward[h][d] for d in ds],float)
    return ds,st,ret
def table(ds,st,ret):
    out=[]
    for name,value in ordmap.items():
        m=st==value
        out.append({"state":name,"n_dates":int(m.sum()),"mean_return_pct":float(ret[m].mean()) if m.any() else None,
                    "median_return_pct":float(np.median(ret[m])) if m.any() else None,"positive_share":float((ret[m]>0).mean()) if m.any() else None})
    return out
def bootstrap(st,ret,reps=20000,block=20,seed=20261021,batch=200):
    n=len(ret); nb=math.ceil(n/block); rng=np.random.default_rng(seed); est=[]; valid=0
    while valid<reps:
        b=min(batch,reps-valid); starts=rng.integers(0,n,(b,nb))
        idx=((starts[:,:,None]+np.arange(block)[None,None,:])%n).reshape(b,-1)[:,:n]
        ss=st[idx]; rr=ret[idx]; on=ss==ordmap["risk_on"]; off=ss==ordmap["risk_off"]
        nn=on.sum(1); no=off.sum(1); good=(nn>0)&(no>0)
        if good.any(): est.extend(((rr*on).sum(1)[good]/nn[good]-(rr*off).sum(1)[good]/no[good]).tolist());valid+=int(good.sum())
    a=np.asarray(est[:reps]);return np.quantile(a,[.025,.975]).tolist(),float(a.mean())

ds,st,ret=rows(20); counts={x["state"]:x["n_dates"] for x in table(ds,st,ret)}
diff=float(ret[st==2].mean()-ret[st==0].mean()) if counts["risk_on"] and counts["risk_off"] else None
ci,bootmean=bootstrap(st,ret) if diff is not None else ([None,None],None)
corr=spearman(st,ret)
adequate=(len(ds)>=1000 and counts["risk_on"]>=30 and counts["risk_off"]>=30)
supported=bool(adequate and diff is not None and diff>0 and ci[0] is not None and ci[0]>0 and corr is not None and corr>0)
slices={"2016-2020":lambda d:"20160101"<=d<="20201231","2021-2023":lambda d:"20210101"<=d<="20231231",
        "2024-2025":lambda d:"20240101"<=d<="20251231","2026_recent_diagnostic":lambda d:"20260101"<=d<="20261020"}
periods={}
for name,fn in slices.items():
    d,s,r=rows(20,fn); tab=table(d,s,r)
    periods[name]={"n_dates":len(d),"state_summary":tab,
                   "risk_on_minus_risk_off_pct":float(r[s==2].mean()-r[s==0].mean()) if (s==2).any() and (s==0).any() else None,
                   "spearman":spearman(s,r)}
secondary={}
for h in (5,60):
    d,s,r=rows(h);secondary[str(h)]={"n_dates":len(d),"state_summary":table(d,s,r),
        "risk_on_minus_risk_off_pct":float(r[s==2].mean()-r[s==0].mean()) if (s==2).any() and (s==0).any() else None,
        "spearman":spearman(s,r)}
daily=[{"trade_date":d,"state":states[d],"state_ordinal":ordmap[states[d]],"forward_return_20s_equal_index_pct":forward[20][d]} for d in ds]
pd.DataFrame(daily).to_csv(OUT/"long_trend_daily_scored.csv",index=False,lineterminator="\n")
res={"study_id":pre["study_id"],"scored_at":dt.datetime.now().astimezone().isoformat(timespec="seconds"),
 "preregistration_sha256":sha(PRE),"input_sha256":sha(DATA),"n_dates":len(ds),"state_counts":counts,
 "unconditional_mean_return_pct":float(ret.mean()) if len(ret) else None,"state_summary":table(ds,st,ret),
 "risk_on_minus_risk_off_pct":diff,"risk_on_minus_risk_off_ci95_pct":ci,"bootstrap_mean_pct":bootmean,
 "spearman":corr,"minimum_adequacy_passed":adequate,"directional_support_per_exploratory_rule":supported,
 "chronological_slices":periods,"secondary_horizons":secondary,"production_logic_changed":False,
 "interpretation":"Post-hoc exploratory alternative on the same already-reviewed historical data; no confirmatory or release claim."}
(OUT/"long_trend_score.json").write_text(json.dumps(res,ensure_ascii=False,indent=2),encoding="utf-8")
pre=dict(pre);pre["scored"]=True;pre["scored_at"]=res["scored_at"]
PRE.write_text(json.dumps(pre,ensure_ascii=False,indent=2),encoding="utf-8")
fmt=lambda x:"n/a" if x is None else f"{x:+.3f}%"
lines=["# 固定 200 日趋势状态替代诊断","","**定位：后验探索。** 这是在看到原 5/20 日规则结果后登记的一个替代参照，并使用相同历史日期；不能作为确认性证据或发布验收。","",
 f"- 有效信号日：{len(ds)}；状态计数：{counts}",f"- 20 日目标全样本平均：{fmt(res['unconditional_mean_return_pct'])}",
 "","| 状态 | 日期数 | 平均前瞻收益 | 中位收益 | 正收益比例 |","|---|---:|---:|---:|---:|"]
for r in res["state_summary"]:
    lines.append(f"| {r['state']} | {r['n_dates']} | {fmt(r['mean_return_pct'])} | {fmt(r['median_return_pct'])} | {r['positive_share']:.1%} |" if r['mean_return_pct'] is not None else f"| {r['state']} | 0 | n/a | n/a | n/a |")
lines += ["",f"- risk_on − risk_off：{fmt(diff)}；95% 区块区间 [{fmt(ci[0])}, {fmt(ci[1])}]",f"- 状态序号与收益 Spearman：{corr:+.4f}" if corr is not None else "- Spearman：n/a",
          f"- 样本充分={adequate}；预注册的探索性方向信号={supported}。","","按年段及辅助 5/60 日指标见 `long_trend_score.json`。均线规则并不识别周期转折日，且本结果使用历史上已研究过的市场数据；不能据此修改生产仓位或宣称收益。","\n"]
(OUT/"long_trend_report.md").write_text("\n".join(lines),encoding="utf-8")
print(json.dumps({"n_dates":len(ds),"counts":counts,"mean":res["unconditional_mean_return_pct"],"diff":diff,"ci95":ci,"spearman":corr,"adequate":adequate,"supported":supported,"output":str(OUT)},ensure_ascii=False,indent=2))
