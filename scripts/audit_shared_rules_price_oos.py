"""Fixed, point-in-time audit of price-derived shared scoring rules.

This is a read-only research audit, not a strategy backtest. It evaluates the
current RULESET price/RSI thresholds without searching for replacement cutoffs.
The holdout date was fixed in the research plan; no production scores change.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "runtime/data/lumo_data.sqlite"
OUT = ROOT / "runtime/research/shared_rules_price_oos_20261020"
HOLDOUT_START = pd.Timestamp("2026-07-01")
ROUND_TRIP_COST = 0.003  # sensitivity only: hypothetical 30 bp, not broker-specific


def board(code: str) -> str:
    code = str(code).zfill(6)
    if code.startswith(("43", "83", "87", "92")): return "北交所"
    if code.startswith("68"): return "科创板"
    if code.startswith(("30", "31")): return "创业板"
    if code.startswith("6"): return "沪市主板"
    if code.startswith(("00", "001", "002", "003")): return "深市主板"
    return "其他/待识别"


def load() -> pd.DataFrame:
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=15.0)
    try:
        df = pd.read_sql_query(
            "SELECT code, ts, open, high, low, close, volume FROM ohlcv "
            "WHERE frequency='1d' ORDER BY code, ts", con)
    finally:
        con.close()
    df["date"] = pd.to_datetime(df.pop("ts"), errors="coerce").dt.normalize()
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["code", "date", "close", "high", "low"])
    df = df[(df.close > 0) & (df.high > 0) & (df.low > 0)]
    df = df.sort_values(["code", "date"]).drop_duplicates(["code", "date"], keep="last").copy()
    g = df.groupby("code", sort=False)
    prev = g.close.shift(1)
    df["day_change"] = df.close.div(prev).sub(1) * 100
    df["change_3d"] = df.close.div(g.close.shift(3)).sub(1) * 100
    df["change_5d"] = df.close.div(g.close.shift(5)).sub(1) * 100
    delta = g.close.diff()
    gain = delta.clip(lower=0).groupby(df.code, sort=False).transform(lambda x: x.rolling(14, min_periods=14).mean())
    loss = (-delta.clip(upper=0)).groupby(df.code, sort=False).transform(lambda x: x.rolling(14, min_periods=14).mean())
    # Match production TechnicalAnalysis.calculate_rsi exactly (SMA gains/losses;
    # flat windows stay NaN, one-sided gains become 100 through division by zero).
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = gain.div(loss)
        df["rsi14"] = 100 - 100 / (1 + rs)
    for h in (1, 5):
        future = g.close.shift(-h)
        future_date = g.date.shift(-h)
        gap = (future_date - df.date).dt.days
        df[f"fwd_{h}d"] = (future.div(df.close).sub(1)).where(gap.between(h, 4 if h == 1 else 10))
    df["board"] = df.code.map(board)
    # Focus on the Shanghai/Shenzhen main boards used by the primary recommendation flow.
    return df[df.board.isin(["沪市主板", "深市主板"])].reset_index(drop=True)


def make_rules(df: pd.DataFrame) -> dict[str, pd.Series]:
    r, d, c3, c5 = df.rsi14, df.day_change, df.change_3d, df.change_5d
    return {
        "RSI>=85 (-25)": r.ge(85),
        "RSI 80-85 (-15)": r.ge(80) & r.lt(85),
        "RSI 40-50 (+4)": r.ge(40) & r.le(50),
        "RSI<35 (+5)": r.lt(35),
        "当日涨幅>=20 (-25)": d.ge(20),
        "当日涨幅7-9.5 (-3)": d.ge(7) & d.lt(9.5),
        "当日涨幅5-7 (-5)": d.ge(5) & d.lt(7),
        "3日涨幅>=18 (-15)": c3.ge(18),
        "3日涨幅12-18 (-12)": c3.ge(12) & c3.lt(18),
        "5日涨幅>25 (-25)": c5.gt(25),
        "5日涨幅20-25 (-10)": c5.gt(20) & c5.le(25),
        "RSI>80且3日涨>10 (-10)": r.gt(80) & c3.gt(10),
        "5日涨>15且RSI>72 (-10)": c5.gt(15) & r.gt(72),
    }


def block_ci(values: np.ndarray, seed: int) -> list[float | None]:
    values = values[np.isfinite(values)]
    if len(values) < 20: return [None, None]
    rng = np.random.default_rng(seed)
    block = 5
    nblocks = int(np.ceil(len(values) / block))
    starts = rng.integers(0, len(values), size=(4000, nblocks))
    idx = ((starts[:, :, None] + np.arange(block)) % len(values)).reshape(4000, -1)[:, :len(values)]
    samples = values[idx].mean(axis=1) * 100
    return [round(float(x), 4) for x in np.quantile(samples, [.025, .975])]


def assess(df: pd.DataFrame, mask: pd.Series, horizon: int, seed: int) -> dict:
    y = f"fwd_{horizon}d"
    work = df[["date", y]].copy()
    work["hit"] = mask.to_numpy()
    work = work.dropna(subset=[y])
    work["hit"] = work.hit.astype(bool)
    if work.empty or not work.hit.any():
        return {"n": 0, "dates": 0, "hit_mean_pct": None,
                "hit_positive_pct": None, "hypothetical_net_after_30bp_pct": None,
                "daily_paired_control_mean_diff_pct": None,
                "paired_diff_block_bootstrap_95pct_pct": [None, None],
                "paired_diff_positive_days_pct": None}
    daily = work.groupby("date").apply(
        lambda day: pd.Series({
            "hit_mean": day.loc[day.hit, y].mean() if day.hit.any() else np.nan,
            "control_mean": day.loc[~day.hit, y].mean() if (~day.hit).any() else np.nan,
            "hit_positive": (day.loc[day.hit, y] > 0).mean() if day.hit.any() else np.nan,
            "hit_n": int(day.hit.sum()),
        }), include_groups=False)
    paired = (daily.hit_mean - daily.control_mean).dropna().to_numpy()
    vals = work.loc[work.hit, y].to_numpy()
    return {
        "n": int(len(vals)), "dates": int(work.loc[work.hit, "date"].nunique()),
        "hit_mean_pct": round(float(np.mean(vals) * 100), 4),
        "hit_positive_pct": round(float((vals > 0).mean() * 100), 2),
        "hypothetical_net_after_30bp_pct": round(float((np.mean(vals) - ROUND_TRIP_COST) * 100), 4),
        "daily_paired_control_mean_diff_pct": round(float(np.mean(paired) * 100), 4) if len(paired) else None,
        "paired_diff_block_bootstrap_95pct_pct": block_ci(paired, seed),
        "paired_diff_positive_days_pct": round(float((paired > 0).mean() * 100), 2) if len(paired) else None,
        "note": "按日期等权比较触发组与同日非触发组；收益为收盘买入/收盘退出的理论 close-to-close，不含真实成交约束。",
    }


def main() -> None:
    df = load()
    rules = make_rules(df)
    output = {
        "database": str(DB), "boards": ["沪市主板", "深市主板"],
        "sample": {"start": str(df.date.min().date()), "end": str(df.date.max().date()),
                   "rows": int(len(df)), "codes": int(df.code.nunique()),
                   "holdout_start": str(HOLDOUT_START.date())},
        "cost_sensitivity_round_trip_pct": ROUND_TRIP_COST * 100,
        "rules": {},
        "limitations": [
            "2026-07-01起固定留出窗口已被本项目其他分析查看；此处虽保留holdout分段便于复现，但它仅是已查看诊断，绝非盲测或确认性证据。",
            "本地名册存在幸存者偏差、历史成分和退市股缺失，且数据库缺复权/来源元数据。",
            "RSI使用收盘价14日简单均值版本；若生产 RSI 的窗口/初始化不同，结果不是完全同口径。",
            "仅测价格派生阈值；追高分、quant_score、sector_score、模型票数、资金流、期指、新闻和政策规则没有相应的点时历史特征，未以代理变量替代。",
            "每个交易日等权配对，日期块Bootstrap仅作不确定度提示；共用证券相关性、涨跌停、停牌、T+1、交易成本和可成交性没有完整建模。",
            "这不是经过预注册的投资策略回测，也不根据本次结果调阈值；留出从2026-07-01起。",
        ],
    }
    for i, (name, mask) in enumerate(rules.items()):
        available = df["rsi14"].notna() if "RSI" in name else df["day_change"].notna()
        mask = mask.fillna(False) & available
        periods = {}
        for p, selector in [("all", pd.Series(True, index=df.index)),
                            ("exploration", df.date < HOLDOUT_START),
                            ("holdout", df.date >= HOLDOUT_START)]:
            part_mask = mask & selector
            periods[p] = {str(h): assess(df.loc[selector].reset_index(drop=True),
                                         part_mask.loc[selector].reset_index(drop=True), h, 20261020 + i * 17 + h)
                          for h in (1, 5)}
        output["rules"][name] = {"trigger_rate_pct": round(float(mask.mean() * 100), 4), "periods": periods}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "metrics.json").write_text(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    lines = ["# 沪深主板共享规则的价格特征留出审计（2026-10-20）", "",
             f"样本 {output['sample']['start']}—{output['sample']['end']}；{output['sample']['codes']:,} 只代码 / {output['sample']['rows']:,} 条日线；固定留出起点 {HOLDOUT_START.date()}。此分析只核验可从日线重建的阈值，不改生产模型。", "",
             "**盲测状态：已查看，仅作诊断。** 本窗口与项目此前的全市场因子研究重叠；即使这里显示名为 holdout 的行，也不得视为新独立样本外或用于调参后宣称通过。", "",
             "触发组减同日未触发组的日期配对等权差；区间为5日日期块Bootstrap 95%区间。30bp仅为统一成本敏感性示例，不是经纪商报价。正的触发组均值不等于阈值有增量预测力。", "",
             "|规则|区间|触发数|日期|触发均值|上涨率|减同日控制|95%区间|正差日期|扣30bp触发均值|", "|---|---|---:|---:|---:|---:|---:|---|---:|---:|"]
    for name, entry in output["rules"].items():
        for period in ("exploration", "holdout"):
            for h in (1, 5):
                x = entry["periods"][period][str(h)]
                ci = x["paired_diff_block_bootstrap_95pct_pct"]
                fmt = lambda v: "—" if v is None else f"{v:.3f}%"
                cit = "—" if ci[0] is None else f"[{fmt(ci[0])}, {fmt(ci[1])}]"
                lines.append(f"|{name}|{period} {h}日|{x['n']}|{x['dates']}|{fmt(x.get('hit_mean_pct'))}|{fmt(x.get('hit_positive_pct'))}|{fmt(x.get('daily_paired_control_mean_diff_pct'))}|{cit}|{fmt(x.get('paired_diff_positive_days_pct'))}|{fmt(x.get('hypothetical_net_after_30bp_pct'))}|")
    lines += ["", "## 限制", ""] + [f"- {x}" for x in output["limitations"]]
    (OUT / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(OUT / "report.md")


if __name__ == "__main__":
    main()
