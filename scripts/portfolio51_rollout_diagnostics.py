"""Research-only rollout diagnostics for the fixed 51-stock experiment.

Reads the existing local SQLite stores in read-only mode. It does not write
database rows, change model admission, or claim point-in-time validation.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict

import numpy as np
import pandas as pd

from scripts.portfolio51_family_ablation import END, ROOT, db, panel
from scripts.research_portfolio_audit import COLS, enrich, scores

OUT = ROOT / "docs/research/P0_51_rollout_diagnostics_20261212.md"
HORIZONS = (5, 10, 20)
COST = 0.002  # Existing research convention: 20bp round-trip proxy.


def _field_rank(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    return frame.groupby("date")[columns].rank(pct=True)


def _top(frame: pd.DataFrame, score: pd.Series, date: str) -> pd.DataFrame:
    x = frame.loc[(frame.date == date) & score.notna()].copy()
    if x.empty:
        return x
    x["_score"] = score.loc[x.index]
    k = int(math.ceil(len(x) * 0.1))
    return x.loc[x._score.rank(method="min", ascending=False) <= k]


def _daily_portfolios(g: pd.DataFrame, variants: dict[str, pd.Series], value: str):
    rows, selected = [], {}
    for model, score in variants.items():
        for date in sorted(g.date.unique()):
            top = _top(g, score, date)
            selected[(model, date)] = top
            vals = pd.to_numeric(top[value], errors="coerce")
            # Do not silently shrink a portfolio when a label is unavailable.
            complete = len(top) > 0 and vals.notna().all()
            rows.append({"model": model, "date": date, "n": len(top),
                         "value": float(vals.mean()) if complete else np.nan,
                         "label_complete": bool(complete)})
    return pd.DataFrame(rows), selected


def _trim_summary(delta: pd.Series) -> list[tuple[str, int, float]]:
    x = delta.dropna().sort_values()
    n = len(x)
    k = max(1, int(math.ceil(n * 0.05))) if n else 0
    cases = [
        ("全日期", x),
        ("剔除最好5%日期", x.iloc[:max(0, n-k)]),
        ("剔除最差5%日期", x.iloc[min(n, k):]),
        ("两端各剔除5%", x.iloc[min(n, k):max(min(n, k), n-k)]),
    ]
    return [(name, len(s), float(s.mean() * 10000) if len(s) else float("nan"))
            for name, s in cases]


def _block_interval(values: pd.Series, block: int, seed: int, draws: int = 5000):
    """Circular moving-block interval on the original signal-date grid."""
    a = pd.to_numeric(values, errors="coerce").to_numpy(dtype=float) * 10000
    n = len(a)
    if n == 0 or np.isfinite(a).sum() < 10:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    nblocks = int(math.ceil(n / block))
    starts = rng.integers(0, n, size=(draws, nblocks))
    offsets = np.arange(block)
    ix = ((starts[:, :, None] + offsets[None, None, :]) % n).reshape(draws, -1)[:, :n]
    means = np.nanmean(a[ix], axis=1)
    return tuple(float(x) for x in np.nanquantile(means, [0.005, 0.995]))


def _label_rows(g: pd.DataFrame, calendar: list[str], market: dict,
                bar_by_batch: dict, horizon: int) -> pd.DataFrame:
    date_i = {d: i for i, d in enumerate(calendar)}
    records = []
    for r in g.itertuples(index=False):
        t = date_i.get(r.date)
        if t is None or t + horizon >= len(calendar):
            continue
        future_dates = calendar[t+1:t+horizon+1]
        rows = bar_by_batch.get(r.batch, {})
        future = [rows.get(d) for d in future_dates]
        idx_rows = [market.get(d) for d in future_dates]
        # Require a complete daily path with positive volume; a missing bar is
        # left unknown because local data cannot distinguish suspension from a
        # source gap. This still does not prove fillability at the limits.
        valid = (all(x is not None for x in future + idx_rows)
                 and all(x["open"] > 0 and x["close"] > 0 and x["volume"] > 0
                         for x in future)
                 and all(x["open"] > 0 and x["close"] > 0 for x in idx_rows))
        if not valid:
            continue
        gross = future[-1]["close"] / future[0]["open"] - 1.0
        net_proxy = gross - COST
        bench = idx_rows[-1]["close"] / idx_rows[0]["open"] - 1.0
        beta = getattr(r, "beta_60_market", np.nan)
        residual = net_proxy - beta * bench if np.isfinite(beta) else np.nan
        records.append({"date": r.date, "code": r.code, "batch": r.batch,
                        "horizon": horizon, "gross": gross,
                        "net_proxy": net_proxy, "market_return": bench,
                        "beta": beta, "resid_net_proxy": residual})
    return pd.DataFrame(records)


def _industry_exposure(selected: dict, model: str, dates: list[str], sector_by_code: dict):
    counts = Counter()
    total = 0
    for date in dates:
        for r in selected.get((model, date), pd.DataFrame()).itertuples(index=False):
            code = str(r.code)[-6:]
            sector = sector_by_code.get(code, "未知/未映射")
            counts[sector] += 1
            total += 1
    weights = {k: v / total for k, v in counts.items()} if total else {}
    hhi = sum(v * v for v in weights.values()) if weights else np.nan
    top = sorted(weights.items(), key=lambda x: (-x[1], x[0]))[:5]
    return total, hhi, top, len([k for k in counts if k != "未知/未映射"])


def main():
    frame = pd.DataFrame(panel())
    all_rows, _, days = enrich(frame)
    g = all_rows.dropna(subset=COLS).copy()
    g = g[g.groupby("date").code.transform("size") >= 30].copy()
    variants = scores(g)
    # Only the requested variants are used here. Historical TPO/F3 results are
    # not an active filter and are not tuned by this script.
    selected_variants = {k: variants[k] for k in ("M0", "M1", "M6", "M7")}
    resid_daily, selected_resid = _daily_portfolios(g, selected_variants, "y")
    net_daily, selected_net = _daily_portfolios(g, selected_variants, "net5")
    p_resid = resid_daily.pivot(index="date", columns="model", values="value")
    p_net = net_daily.pivot(index="date", columns="model", values="value")
    pair = (p_resid.M1 - p_resid.M0).dropna()
    pair_net = (p_net.M1 - p_net.M0).dropna()

    # Pick-frequency and leave-one-selected-name-out sensitivity. No reranking
    # after removing a name: this measures realized portfolio concentration,
    # not a new optimized strategy.
    pick_counts = Counter()
    chosen_dates = sorted(set(p_resid.index) & set(p_net.index))
    for date in chosen_dates:
        for r in selected_resid.get(("M1", date), pd.DataFrame()).itertuples(index=False):
            pick_counts[str(r.code)] += 1
    total_slots = sum(pick_counts.values())
    pick_rows = []
    for code, n in pick_counts.most_common():
        mask = g.code.eq(code)
        rows = g.loc[mask]
        pick_rows.append((code, n, 100*n/total_slots if total_slots else 0,
                          float(rows.y.mean()*10000) if rows.y.notna().any() else np.nan))

    loo = []
    for code in sorted(g.code.unique()):
        a, b = [], []
        for date in chosen_dates:
            m0 = selected_resid.get(("M0", date), pd.DataFrame())
            m1 = selected_resid.get(("M1", date), pd.DataFrame())
            m0 = m0[m0.code != code]
            m1 = m1[m1.code != code]
            if not len(m0) or not len(m1) or m0.y.isna().any() or m1.y.isna().any():
                continue
            a.append(float(m0.y.mean()))
            b.append(float(m1.y.mean()))
        if a:
            loo.append((code, len(a), (np.mean(b)-np.mean(a))*10000))

    # Low-vol style exposure: M6 is F1/F2 equal weight; M7 adds the existing
    # low-vol/liquidity/fade filters. Use matching complete dates only.
    low_dates = sorted(set(p_resid.M6.dropna().index) & set(p_resid.M7.dropna().index))
    with db("lumo_data.sqlite") as con:
        con.row_factory = __import__("sqlite3").Row
        map_row = con.execute("select max(snapshot_date) from pingan_industry_mapping_snapshot where snapshot_date<=?", (END,)).fetchone()
        map_date = map_row[0] if map_row else None
        sector_by_code = {}
        if map_date:
            sector_by_code = {str(r[0]).zfill(6): r[1] for r in con.execute(
                "select code,industry from pingan_industry_mapping_snapshot where snapshot_date=?", (map_date,))}
        cal_dates = [pd.to_datetime(str(r[0])).strftime("%Y-%m-%d") for r in con.execute(
            "select cal_date from trade_calendar where is_open=1 and cal_date between '20250101' and ? order by cal_date", (END.replace('-', ''),))]
        market = {}
        for r in con.execute("select substr(trade_date,1,4)||'-'||substr(trade_date,5,2)||'-'||substr(trade_date,7,2),open,close from market_daily where ts_code='000300.SH' and trade_date between '20250101' and ?", (END.replace('-', ''),)):
            market[r[0]] = {"open": r[1], "close": r[2]}
        batches = set(g.batch)
        bar_by_batch = {}
        for batch in batches:
            bar_by_batch[batch] = {}
            for r in con.execute("select substr(ts,1,10),open,close,volume from ohlcv_observation_bar where batch_id=?", (batch,)):
                vals = [r[1], r[2], r[3]]
                if all(v is not None and np.isfinite(float(v)) for v in vals):
                    bar_by_batch[batch][r[0]] = {"open": float(r[1]), "close": float(r[2]), "volume": float(r[3])}

    exposures = {}
    for model in ("M6", "M7"):
        picks = pd.concat([selected_resid.get((model,d), pd.DataFrame()) for d in low_dates], ignore_index=True)
        if picks.empty:
            exposures[model] = {}
            continue
        total, hhi, top_industries, mapped_groups = _industry_exposure(selected_resid, model, low_dates, sector_by_code)
        exposures[model] = {
            "dates": len(low_dates), "slots": total,
            "beta_mean": float(picks.beta_60_market.mean()),
            "beta_median": float(picks.beta_60_market.median()),
            "atr_median": float(picks.atr14_ratio.median()),
            "vol20_median": float(picks.log_volatility20.median()),
            "industry_hhi": hhi, "industry_groups": mapped_groups,
            "industry_top": top_industries,
        }

    # Fixed exchange-session labels. Every horizon is independent; incomplete
    # paths stay missing, and phase cohorts are spaced exactly H market sessions
    # apart to avoid treating overlapping labels as independent.
    horizon_records = {h: _label_rows(g, cal_dates, market, bar_by_batch, h) for h in HORIZONS}
    label_by_h = {h: x.set_index(["date", "code"]) for h, x in horizon_records.items()}
    horizon_summary = {}
    for h in HORIZONS:
        lab = label_by_h[h]
        temp = g.copy()
        for col in ("gross", "net_proxy", "resid_net_proxy"):
            temp[col] = [lab.loc[(r.date,r.code),col] if (r.date,r.code) in lab.index else np.nan
                         for r in temp.itertuples(index=False)]
        v = scores(temp)
        daily = {}
        for model in ("M0", "M1"):
            per = []
            for date in sorted(temp.date.unique()):
                top = _top(temp, v[model], date)
                vals = top["resid_net_proxy"]
                gross = top["gross"]
                net = top["net_proxy"]
                complete = len(top)>0 and vals.notna().all()
                per.append({"date":date,"model":model,"n":len(top),
                            "gross":float(gross.mean()) if complete else np.nan,
                            "net":float(net.mean()) if complete else np.nan,
                            "resid":float(vals.mean()) if complete else np.nan})
            daily[model] = pd.DataFrame(per).set_index("date")
        common = sorted(set(daily["M0"].index) & set(daily["M1"].index)
                        & set(daily["M0"].dropna(subset=["resid"]).index)
                        & set(daily["M1"].dropna(subset=["resid"]).index))
        phase = []
        for model in ("M0", "M1"):
            pvals = []
            for offset in range(h):
                dates = [d for d in common if int(g.loc[g.date.eq(d),"i"].iloc[0]) % h == offset]
                vals = daily[model].loc[dates,"resid"].dropna()
                if len(vals):
                    pvals.append(float(vals.mean()*10000))
            phase.append((model,pvals))
        phase_delta = []
        phase_detail = []
        for offset in range(h):
            dates = [d for d in common if int(g.loc[g.date.eq(d),"i"].iloc[0]) % h == offset]
            a,b = daily["M0"].loc[dates,"resid"],daily["M1"].loc[dates,"resid"]
            d=(b-a).dropna()
            if len(d):
                phase_delta.append(float(d.mean()*10000))
                phase_detail.append((offset, len(d), float(d.mean()*10000)))
        date_i = {d:i for i,d in enumerate(cal_dates)}
        potential_rows = sum(1 for r in g.itertuples(index=False)
                             if r.date in date_i and date_i[r.date]+h < len(cal_dates))
        horizon_summary[h] = {"daily":daily,"common":common,"phase":phase,
                              "phase_delta":phase_delta,"phase_detail":phase_detail,
                              "labels":horizon_records[h],"potential_rows":potential_rows}

    lines = [
        "# 51股策略落地第一步：F3/TPO、M1/F2稳健性与固定期限标签",
        "",
        "运行时间：2026-12-12。范围为现有任务固定51股，不改正式模型准入、不写正式账本、不写SQLite。",
        "",
        "## 1. F3/TPO硬过滤状态",
        "",
        "研究回测代码 `scripts/research_portfolio_audit.py` 已关闭 M8/M9 的 TPO / 日线成交量分布硬过滤生成开关；历史报告仅留档，不再据此调参。原因是日线 OHLC 把成交量均摊到价位只是代理，不能等同逐笔/分钟 Volume Profile。生产证据合同本身仍为 `formal_f3_acceptance=not_accepted`，本次没有改生产准入。",
        "",
        "旧分层实验中，M8相对M7为 -71.1bp，M9相对M7为 -63.4bp；固定槽位敏感性分别 -64.0bp、-52.2bp，区间跨零但点估计方向一致为负。它们只支持暂停硬过滤，不证明 F3 永远无效。",
        "",
        "## 2. M1/F2集中度检查",
        "",
        f"样本 {len(pair)} 个配对信号日；复算 M1-M0 的五日净残差差为 {pair.mean()*10000:.1f}bp（净收益差 {pair_net.mean()*10000:.1f}bp）。M1将六个基础因子权重从各1/6稀释为各1/7，再加入F2的1/7，因此这不是纯粹的F2边际效应。两组均按每次固定减20bp，配对差中固定成本基本抵消，不能据此证明执行成本优势。日频标签重叠，不能把天数当独立样本。",
        "",
        "|敏感性|日期数|M1-M0净残差差（bp/日）|",
        "|---|---:|---:|",
    ]
    lines += [f"|{n}|{k}|{v:.1f}|" for n,k,v in _trim_summary(pair)]
    lines += [
        "",
        "### 个股集中度",
        "",
        "|M1入选频次前五|入选槽位|槽位占比|该股全部有效日净残差均值(bp，仅描述)|",
        "|---|---:|---:|---:|",
    ]
    lines += [f"|{c}|{n}|{pct:.1f}%|{ret:.1f}|" for c,n,pct,ret in pick_rows[:5]]
    if loo:
        loo_sorted=sorted(loo,key=lambda x:x[2])
        lines += ["", f"不重排、只从M0/M1已选组合中分别剔除单只股票后，M1-M0残差差的最低/最高值分别为 {loo_sorted[0][2]:.1f}bp（{loo_sorted[0][0]}）/ {loo_sorted[-1][2]:.1f}bp（{loo_sorted[-1][0]}）；这是组合贡献敏感性，不是重新优化策略的 leave-one-stock-out。"]
    lines += [
        "",
        "### 低波过滤前后风格暴露（M6 → M7）",
        "",
        "M6为F1/F2各半；M7在原实验定义上增加20日成交额、高开低走红线及ATR/波动率最高十分位过滤。行业标签只能用本地最近的平安映射快照（下表日期），属于静态描述，不能当作信号日PIT行业暴露。Beta为信号日历史60日对沪深300估计值。",
        "",
        f"行业映射快照：{map_date or '无'}。",
        "",
        "|策略|共同日期|入选槽位|Beta均值/中位数|ATR14中位数|log波动20中位数|行业HHI|映射行业数|主要行业占比|",
        "|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for model,e in exposures.items():
        if not e: continue
        inds=", ".join(f"{k} {v:.1%}" for k,v in e["industry_top"])
        lines.append(f"|{model}|{e['dates']}|{e['slots']}|{e['beta_mean']:.3f}/{e['beta_median']:.3f}|{e['atr_median']:.4f}|{e['vol20_median']:.4f}|{e['industry_hhi']:.3f}|{e['industry_groups']}|{inds}|")
    lines += [
        "",
        "## 3. 固定5/10/20市场交易日标签",
        "",
        "每个信号日t的固定期限为交易日历中的t+1开盘至t+H收盘；股票路径要求H根日线均存在且成交量为正，否则标缺，不将停牌与数据源缺失混为一谈。参考收益为未扣成本价格收益；扣费代理按既有研究口径统一减往返20bp。超额残差另减历史60日Beta×同期沪深300区间收益。`net_proxy` 不是成交回报：没有逐日ST/停牌/涨跌停队列、盘口滑点与真实成交回报，不能声称可成交。",
        "",
        "|期限|有资格形成标签的股票日|完整路径股票日|缺个股/指数bar、零量或状态未知股票日|完整路径信号日|M0/M1完整Top组共同日|",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for h in HORIZONS:
        z=horizon_summary[h]
        lines.append(f"|{h}|{z['potential_rows']}|{len(z['labels'])}|{max(0,z['potential_rows']-len(z['labels']))}|{z['labels'].date.nunique()}|{len(z['common'])}|")
    lines += [
        "",
        "缺少任一个股或基准日线、成交量为零或状态未知，只记为路径不完整；本地数据不能区分真实停牌、供应商漏数或零量状态。因此完整标签结果是条件于未来路径完整的描述，不等于决策时点可交易样本。",
        "",
        "为处理重叠标签，每个期限同时报告按信号日期全样本的描述结果，以及按市场交易日序号模H分成的H个非重叠阶段；各阶段不把重叠标签当独立观测，阶段差异取值范围仅作稳定性检查。没有用这些标签拟合模型。",
        "",
        "以下主表各期限使用各自全部可用信号日；不同期限覆盖窗长不同，不能只凭该表横比。",
        "",
        "|期限|模型|标签完整的共同信号日|Top10%参考收益%|Top10%扣费代理%|Top10%净超额残差代理%|非重叠阶段净残差均值范围(bp)|",
        "|---:|---|---:|---:|---:|---:|---:|",
    ]
    for h in HORIZONS:
        z=horizon_summary[h]
        for model in ("M0","M1"):
            d=z["daily"][model].loc[z["common"]]
            complete=d.dropna(subset=["resid"])
            phases=dict(z["phase"])[model]
            rng=f"{min(phases):.1f} 至 {max(phases):.1f}" if phases else "—"
            if len(complete):
                lines.append(f"|{h}|{model}|{len(complete)}|{complete.gross.mean()*100:.3f}|{complete.net.mean()*100:.3f}|{complete.resid.mean()*100:.3f}|{rng}|")
            else:
                lines.append(f"|{h}|{model}|0|—|—|—|—|")
        delta=z["phase_delta"]
        d0=z["daily"]["M0"].loc[z["common"],"resid"]
        d1=z["daily"]["M1"].loc[z["common"],"resid"]
        pdiff=(d1-d0).dropna()
        lines.append(f"|{h}|M1−M0差|{len(pdiff)}|—|—|{pdiff.mean()*100:.3f}|{(min(delta) if delta else float('nan')):.1f} 至 {(max(delta) if delta else float('nan')):.1f}|")
    common_all=sorted(set.intersection(*(set(horizon_summary[h]["common"]) for h in HORIZONS)))
    lines += [
        "",
        f"### 三种期限共同日期对照（{len(common_all)}个信号日）",
        "",
        "同一组信号日期、同一模型各自固定入选股票和权重；但该共同窗仍条件于未来三种期限都存在完整路径，不是无条件的策略样本。区块区间在原始信号日网格上抽样，并保留缺标签日期。",
        "",
        "|期限|M0净残差代理%|M1净残差代理%|M1−M0均值(bp)|差值中位数(bp)|正差日比例|99%区间：10/20/40日块(bp)|共同完整日数|",
        "|---:|---:|---:|---:|---:|---:|---|---:|",
    ]
    for h in HORIZONS:
        d0=horizon_summary[h]["daily"]["M0"].loc[common_all]
        d1=horizon_summary[h]["daily"]["M1"].loc[common_all]
        valid=d0.resid.notna() & d1.resid.notna()
        diff=d1.loc[valid,"resid"]-d0.loc[valid,"resid"]
        full_grid=pd.Series(np.nan,index=sorted(g.date.unique()),dtype=float)
        full_grid.loc[diff.index]=diff
        cis=[_block_interval(full_grid,L,1212+h+L) for L in (10,20,40)]
        ci_text="; ".join(f"{L}: {lo:.1f}至{hi:.1f}" for L,(lo,hi) in zip((10,20,40),cis))
        pos=100*(diff>0).mean() if len(diff) else np.nan
        med=diff.median()*10000 if len(diff) else np.nan
        delta=diff.mean()*10000 if len(diff) else np.nan
        lines.append(f"|{h}|{d0.loc[valid,'resid'].mean()*100:.3f}|{d1.loc[valid,'resid'].mean()*100:.3f}|{delta:.1f}|{med:.1f}|{pos:.1f}%|{ci_text}|{int(valid.sum())}|")
    lines += [
        "",
        "### 非重叠相位全量点估计（敏感性诊断，不是置信区间）",
        "",
        "|期限|交易日相位: 完整日数/均值差(bp)|",
        "|---:|---|",
    ]
    for h in HORIZONS:
        details="；".join(f"{phase}: {n}/{v:.1f}" for phase,n,v in horizon_summary[h]["phase_detail"])
        lines.append(f"|{h}|{details}|")
    lines += ["", "M1−M0各期限相位范围及块长敏感性需合并解读；相位内仍有市场自相关，不同相位之间也不是独立样本。"]
    lines += [
        "",
        "## 4. 判读与推进",
        "",
        "M1在回顾性样本的相对点估计为正，但同窗5/10/20日99%日期块区间均跨零；差值中位数均为0，正差日比例仅约29%–33%，均值很可能受右尾日期影响。剔除最好的5%日期后原五日差从37.9bp降至6.4bp；这只是事后敏感性，不是确认集。当前不能称F2已证明有效或研判准确率已提升。",
        "",
        "低波过滤后所选组合Beta均值从1.118降到0.938，且行业组成有变化；这说明过滤显著改了市场风格，不能把风险/收益变化直接归因于低波规则。行业映射只有2026-12-04快照，不足以做历史行业中性结论。",
        "",
        "标签重叠的处理：H个模相位内不重叠，只能做起始相位敏感性诊断；不应把相位极差当置信区间。主推断应保留全日期逐日配对差，使用连续日期块bootstrap；当前报告以20日块为主、10/40日作敏感性。未来若切开发/测试边界，只purge跨界或未成熟标签；延期退出则按实际退出/成熟时点处理。",
        "",
        "181日共同窗仍是按未来完整路径筛出的条件样本；缺bar无法区分停牌、数据缺口或零量。固定20bp成本对M0/M1配对差基本抵消，且不包含换手、滑点、涨跌停与未成交，绝对净残差也不是可成交回报。不同期限的bp均值不能直接代表资金效率；若比较真实持有策略，需用同资金约束和持有分仓模拟。",
        "",
        "最低后续路线：冻结现有M0/M1及标签，不在这批已看过的数据上继续调权重/窗口；每日保存PIT股票池、QFQ公司行动锚、信号与来源快照，并记录停牌/涨跌停/意向成交和真实成本。将未来5日配对差预注册为主检验，10/20日及低波暴露为次要检验；连续积累独立前瞻日期，20日块区间下界未大于零时保持‘证据不足’。",
        "",
    ]
    lines += [
        "",
        "## 数据限制与判读",
        "",
        f"股票池沿用历史任务 {len(g.code.unique())} 只固定名单；信号日 {g.date.min()} 至 {g.date.max()}。本实验12/10同锚样本为51只；已有容量审计中12/11同口径可用32只，11/27历史同锚宽覆盖不能替代近期连续快照，因此目前无法用本地连续数据完成300–500股扩池。BaoStock QFQ批次统一锚定2026-12-10，晚于大部分历史信号日；名单亦为事后固定，历史行业快照为" + str(map_date) + "。所以所有结果是回顾性研究，存在复权版本前视、股票池选择偏差及行业PIT缺口，不是严格OOS，也不进入生产准入。",
        "",
        "复现：`python -m scripts.portfolio51_rollout_diagnostics`。输入数据库以只读 URI 打开，报告写入本文件。",
    ]
    OUT.write_text("\n".join(lines)+"\n", encoding="utf-8")
    print(OUT)
    print(f"paired_days={len(pair)} M1_minus_M0_resid_bp={pair.mean()*10000:.2f} net_bp={pair_net.mean()*10000:.2f}")
    print(f"common_horizon_dates={len(common_all)} map_snapshot={map_date}")
    for h in HORIZONS:
        z=horizon_summary[h]
        print("horizon",h,"common",len(z['common']),"phase_delta_bp",[round(x,1) for x in z['phase_delta']])


if __name__ == "__main__":
    main()
