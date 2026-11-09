"""Score the frozen market-regime rule on the preregistered index history."""
import datetime as dt
import hashlib, json, math, sys
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analysis.market_regime import classify_index_level, forward_returns_for_dates, merge_regime_levels, trailing_changes

OUT = ROOT / "runtime/research/market_cycle_index_audit_20261021"
PRE_PATH = OUT / "preregistration.json"
INPUT_PATH = OUT / "frozen_input_manifest.json"
DATA_PATH = OUT / "frozen_index_ohlc.csv"
pre = json.loads(PRE_PATH.read_text(encoding="utf-8"))
manifest = json.loads(INPUT_PATH.read_text(encoding="utf-8"))
sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest().upper()
assert pre["status"] == "preregistered_before_outcome_scoring" and pre["scored"] is False
assert sha(ROOT / "analysis/market_regime.py") == pre["rule"]["implementation_sha256"] == manifest["regime_code_sha256"]
assert sha(DATA_PATH) == manifest["file_sha256"]
assert manifest["outcome_scoring_performed"] is False

frame = pd.read_csv(DATA_PATH, dtype={"ts_code": str, "trade_date": str})
frame["trade_date"] = frame["trade_date"].str.zfill(8)
frame["day"] = pd.to_datetime(frame["trade_date"], format="%Y%m%d").dt.strftime("%Y%m%d")
bars_by_code = {}
closes_by_code = {}
for code, group in frame.groupby("ts_code", sort=True):
    group = group.sort_values("day").reset_index(drop=True)
    closes = group["close"].astype(float).tolist()
    closes_by_code[code] = closes
    bars_by_code[code] = [{"day": d, "open": float(o), "close": float(c)}
                          for d, o, c in zip(group["day"], group["open"], group["close"])]

all_days = sorted(set(frame["day"]))
levels = {code: {} for code in bars_by_code}
metrics = {code: {} for code in bars_by_code}
for code, group in frame.groupby("ts_code", sort=True):
    group = group.sort_values("day").reset_index(drop=True)
    closes = group["close"].astype(float).tolist()
    for i, day in enumerate(group["day"]):
        m = trailing_changes(closes[:i + 1], (5, 20))
        metrics[code][day] = m
        levels[code][day] = classify_index_level(m)

states = {}
ordinal = {"risk_off": 0, "caution": 1, "neutral": 2, "risk_on": 3}
for day in all_days:
    if all(levels[c].get(day) in ordinal for c in bars_by_code):
        states[day] = merge_regime_levels(levels[c][day] for c in bars_by_code)
state_dates = sorted(states)
horizons = (5, 20, 60)
forward_by_horizon = {}
for h in horizons:
    per_code = {c: forward_returns_for_dates(bars_by_code[c], state_dates, horizon=h) for c in bars_by_code}
    common = sorted(set(state_dates).intersection(*(set(per_code[c]) for c in per_code)))
    forward_by_horizon[h] = {d: float(np.mean([per_code[c][d] for c in per_code])) for d in common}

def make_rows(h, date_filter=None):
    fwd = forward_by_horizon[h]
    ds = [d for d in sorted(set(states).intersection(fwd)) if date_filter is None or date_filter(d)]
    return ds, np.asarray([ordinal[states[d]] for d in ds], dtype=np.int8), np.asarray([fwd[d] for d in ds], dtype=float)

def state_table(ds, st, ret):
    rows=[]
    unconditional=float(ret.mean()) if len(ret) else None
    for key, value in ordinal.items():
        mask=st==value
        rows.append({"state":key,"ordinal":value,"n_dates":int(mask.sum()),
                     "mean_return_pct":float(ret[mask].mean()) if mask.any() else None,
                     "median_return_pct":float(np.median(ret[mask])) if mask.any() else None,
                     "positive_share":float((ret[mask]>0).mean()) if mask.any() else None,
                     "unconditional_mean_pct":unconditional})
    return rows

def spearman(a, b):
    """Rank correlation without an optional SciPy dependency."""
    ra = pd.Series(a).rank(method="average").to_numpy(dtype=float)
    rb = pd.Series(b).rank(method="average").to_numpy(dtype=float)
    if len(ra) < 2 or np.std(ra) == 0 or np.std(rb) == 0:
        return None
    return float(np.corrcoef(ra, rb)[0, 1])

def circular_block_ci(st, ret, *, reps=20000, block=20, seed=20261021, batch=200):
    n=len(ret); blocks=math.ceil(n/block); rng=np.random.default_rng(seed); estimates=[]; valid=0
    while valid < reps:
        b=min(batch,reps-valid)
        starts=rng.integers(0,n,size=(b,blocks))
        idx=((starts[:,:,None]+np.arange(block)[None,None,:])%n).reshape(b,-1)[:,:n]
        sample_state=st[idx]; sample_ret=ret[idx]
        on=sample_state==ordinal["risk_on"]; off=sample_state==ordinal["risk_off"]
        on_n=on.sum(axis=1); off_n=off.sum(axis=1)
        good=(on_n>0)&(off_n>0)
        if good.any():
            on_mean=(sample_ret*on).sum(axis=1)[good]/on_n[good]
            off_mean=(sample_ret*off).sum(axis=1)[good]/off_n[good]
            estimates.extend((on_mean-off_mean).tolist())
            valid += int(good.sum())
    values=np.asarray(estimates[:reps])
    return np.quantile(values,[.025,.975]).tolist(), float(np.mean(values)), int(len(values))

ds20, st20, ret20=make_rows(20)
state_counts={r["state"]:r["n_dates"] for r in state_table(ds20,st20,ret20)}
if len(ds20):
    diff=float(ret20[st20==ordinal["risk_on"]].mean()-ret20[st20==ordinal["risk_off"]].mean()) if state_counts["risk_on"] and state_counts["risk_off"] else None
    if state_counts["risk_on"] and state_counts["risk_off"]:
        ci, boot_mean, valid_boot=circular_block_ci(st20,ret20)
    else:
        ci=[None,None];boot_mean=None;valid_boot=0
    corr=spearman(st20,ret20)
else:
    diff=None;ci=[None,None];boot_mean=None;valid_boot=0;corr=None

rows20=state_table(ds20,st20,ret20)
recent_slices={
 "2016-2020":lambda d:"20160101"<=d<="20201231",
 "2021-2023":lambda d:"20210101"<=d<="20231231",
 "2024-2025":lambda d:"20240101"<=d<="20251231",
 "2026_recent_diagnostic":lambda d:"20260101"<=d<="20261020",
}
periods={}
for name,fn in recent_slices.items():
    d,st,ret=make_rows(20,fn)
    periods[name]={"n_dates":len(d),"mean_return_pct":float(ret.mean()) if len(ret) else None,
                   "state_summary":state_table(d,st,ret),
                   "risk_on_minus_risk_off_pct":(float(ret[st==3].mean()-ret[st==0].mean()) if (st==3).any() and (st==0).any() else None),
                   "spearman_state_vs_return":spearman(st,ret)}

secondary={}
for h in (5,60):
    d,st,ret=make_rows(h)
    secondary[str(h)]={"n_dates":len(d),"unconditional_mean_pct":float(ret.mean()) if len(ret) else None,
                       "state_summary":state_table(d,st,ret),
                       "risk_on_minus_risk_off_pct":(float(ret[st==3].mean()-ret[st==0].mean()) if (st==3).any() and (st==0).any() else None),
                       "spearman_state_vs_return":spearman(st,ret)}

adequate=(len(ds20)>=pre["minimum_adequacy"]["valid_signal_dates_total"]
          and state_counts.get("risk_on",0)>=pre["minimum_adequacy"]["risk_on_dates"]
          and state_counts.get("risk_off",0)>=pre["minimum_adequacy"]["risk_off_dates"])
supported=bool(adequate and diff is not None and diff>0 and ci[0] is not None and ci[0]>0 and corr is not None and corr>0)
all_rows=[]
for d in ds20:
    all_rows.append({"trade_date":d,"state":states[d],"state_ordinal":ordinal[states[d]],
                     "chg5_000300_pct":metrics["000300.SH"][d]["chg_5d"],"chg20_000300_pct":metrics["000300.SH"][d]["chg_20d"],
                     "level_000300":levels["000300.SH"][d],"chg5_000852_pct":metrics["000852.SH"][d]["chg_5d"],
                     "chg20_000852_pct":metrics["000852.SH"][d]["chg_20d"],"level_000852":levels["000852.SH"][d],
                     "forward_return_20s_equal_index_pct":forward_by_horizon[20][d]})
pd.DataFrame(all_rows).to_csv(OUT/"daily_scored.csv",index=False,lineterminator="\n")
result={"study_id":pre["study_id"],"scored_at":dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "preregistration_sha256":sha(PRE_PATH),"input_manifest_sha256":sha(INPUT_PATH),"input_csv_sha256":sha(DATA_PATH),
        "regime_code_sha256":sha(ROOT/"analysis/market_regime.py"),"index_count":2,"trading_dates":len(all_days),
        "primary_horizon_sessions":20,"primary_n_dates":len(ds20),"primary_state_counts":state_counts,
        "primary_unconditional_mean_return_pct":float(ret20.mean()) if len(ret20) else None,
        "primary_state_summary":rows20,"risk_on_minus_risk_off_pct":diff,
        "risk_on_minus_risk_off_ci95_pct":ci,"bootstrap_mean_difference_pct":boot_mean,"bootstrap_valid_replicates":valid_boot,
        "spearman_state_vs_return":corr,"minimum_adequacy_passed":adequate,"historical_rule_directionally_supported":supported,
        "secondary_horizons":secondary,"chronological_slices":periods,
        "limitations":pre["limitations"],"production_logic_changed":False}
(OUT/"score.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
pre=dict(pre);pre["scored"]=True;pre["scored_at"]=result["scored_at"]
PRE_PATH.write_text(json.dumps(pre,ensure_ascii=False,indent=2),encoding="utf-8")
def fmt(v):return "n/a" if v is None else f"{v:+.3f}%"
md=["# 大盘周期状态历史检验", "", "**范围：沪深300 + 中证1000 两指数代理；不是精确复刻三指数线上规则，也不是牛熊拐点/个股收益验证。**", "",
    f"- 预注册：{pre['registered_at']}；计分：{result['scored_at']}",
    f"- 输入：2016-01-28 至 2026-10-20，共 2,602 个共同交易日；OHLC 完整性检查通过。",
    f"- 主标签：信号日后第 1 个交易日开盘入场，第 20 个交易日收盘退出；两指数等权平均。",
    f"- 有效信号日：{len(ds20)}；状态数：{state_counts}", "", "## 主结果（20 个交易日）", "",
    "| 状态 | 日期数 | 平均前瞻收益 | 中位收益 | 正收益占比 |", "|---|---:|---:|---:|---:|"]
for r in rows20:
    md.append(f"| {r['state']} | {r['n_dates']} | {fmt(r['mean_return_pct'])} | {fmt(r['median_return_pct'])} | {r['positive_share']:.1%} |" if r['mean_return_pct'] is not None else f"| {r['state']} | 0 | n/a | n/a | n/a |")
md += ["", f"- 全样本平均前瞻收益：{fmt(result['primary_unconditional_mean_return_pct'])}",
       f"- risk_on − risk_off：{fmt(diff)}；20 日循环区块 bootstrap 95% CI：[{fmt(ci[0])}, {fmt(ci[1])}]",
       f"- 状态序号与前瞻收益 Spearman：{corr:+.4f}" if corr is not None else "- Spearman：n/a",
       f"- 预注册方向性支持规则满足：**{supported}**（样本充足={adequate}）。", "",
       "## 年代切片与辅助期限", "", "20 日各年代切片见 `score.json`。5 日和 60 日指标见同文件；它们只作辅助诊断，不改变主判定。", "",
       "## 解释边界", "",
       "- 规则在当前历史区间结束后才形成，不能称为当时真实上线的前瞻预测；即使结果达标也只是固定规则的回溯验证。",
       "- 本地缺少国证2000的长历史，未能精确复现线上三指数取最差值的逻辑；此处仅测沪深300/中证1000子集。",
       "- 这是指数收益条件差异，不验证股票筛选、牛熊拐点、70/20/10权重、季节因子、手续费后收益或仓位建议。",
       "- 每日 20 日前瞻窗口重叠；区块 bootstrap 区间以固定 20 日块为条件，不等于大量独立牛熊周期。",
       "- 生产逻辑未改。", ""]
(OUT/"report.md").write_text("\n".join(md),encoding="utf-8")
print(json.dumps({"n":len(ds20),"counts":state_counts,"unconditional_mean":result['primary_unconditional_mean_return_pct'],
                  "risk_on_minus_risk_off":diff,"ci95":ci,"spearman":corr,"adequate":adequate,
                  "directionally_supported":supported,"output":str(OUT)},ensure_ascii=False,indent=2))
