"""Exploratory cross-sectional factor study over cached A-share daily bars.

This is a research diagnostic, not a trading strategy. It evaluates simple
point-in-time daily features against 1- and 5-session forward returns, with a
fixed chronological holdout beginning 2026-07-01. It never changes production
scores or recommendations.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "runtime/data/lumo_data.sqlite"
DEFAULT_OUT = ROOT / "runtime/research/all_market_daily_patterns_20261020"
HOLDOUT_START = pd.Timestamp("2026-07-01")
FEATURES = (
    "return_1d", "momentum_5d", "momentum_20d", "vs_ma20",
    "distance_to_prior_high20", "relative_volume_5d_20d",
    "close_position", "volatility_20d",
)


def board_of(code: str) -> str:
    code = str(code).zfill(6)
    if code.startswith(("43", "83", "87", "92")):
        return "北交所"
    if code.startswith("68"):
        return "科创板"
    if code.startswith(("30", "31")):
        return "创业板"
    if code.startswith("6"):
        return "沪市主板"
    if code.startswith(("00", "001", "002", "003")):
        return "深市主板"
    return "其他/待识别"


def load_bars(db_path: Path) -> pd.DataFrame:
    connection = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=15.0)
    try:
        frame = pd.read_sql_query(
            "SELECT code, ts, open, high, low, close, volume, amount "
            "FROM ohlcv WHERE frequency='1d' ORDER BY code, ts",
            connection,
        )
    finally:
        connection.close()
    frame["date"] = pd.to_datetime(frame.pop("ts"), errors="coerce").dt.normalize()
    for column in ("open", "high", "low", "close", "volume", "amount"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["code", "date", "close"])
    frame = frame[(frame.close > 0) & (frame.high > 0) & (frame.low > 0)]
    frame = frame.sort_values(["code", "date"]).drop_duplicates(["code", "date"], keep="last")
    return frame.reset_index(drop=True)


def make_features(bars: pd.DataFrame) -> pd.DataFrame:
    grouped = bars.groupby("code", sort=False, group_keys=False)
    previous_close = grouped.close.shift(1)
    bars["return_1d"] = bars.close.div(previous_close).sub(1)
    bars["momentum_5d"] = bars.close.div(grouped.close.shift(5)).sub(1)
    bars["momentum_20d"] = bars.close.div(grouped.close.shift(20)).sub(1)
    bars["vs_ma20"] = bars.close.div(grouped.close.transform(lambda s: s.rolling(20, min_periods=20).mean())).sub(1)
    prior_high = grouped.high.shift(1).groupby(bars.code, sort=False).transform(
        lambda s: s.rolling(20, min_periods=20).max())
    bars["distance_to_prior_high20"] = bars.close.div(prior_high).sub(1)
    volume5 = grouped.volume.transform(lambda s: s.rolling(5, min_periods=5).mean())
    volume20 = grouped.volume.shift(5).groupby(bars.code, sort=False).transform(
        lambda s: s.rolling(20, min_periods=20).mean())
    bars["relative_volume_5d_20d"] = volume5.div(volume20.replace(0, np.nan))
    day_range = (bars.high - bars.low).replace(0, np.nan)
    bars["close_position"] = (bars.close - bars.low).div(day_range).clip(0, 1)
    bars["volatility_20d"] = bars.groupby("code", sort=False).return_1d.transform(
        lambda s: s.rolling(20, min_periods=20).std())
    for horizon in (1, 5):
        future_close = grouped.close.shift(-horizon)
        future_date = grouped.date.shift(-horizon)
        calendar_gap = (future_date - bars.date).dt.days
        bars[f"forward_{horizon}d"] = future_close.div(bars.close).sub(1).where(
            (calendar_gap >= horizon) & (calendar_gap <= (4 if horizon == 1 else 10)))
        bars[f"forward_{horizon}d_date"] = future_date
    bars["board"] = bars.code.map(board_of)
    return bars


def summarize_slice(frame: pd.DataFrame, horizon: int, by_board: bool = False) -> list[dict]:
    target = f"forward_{horizon}d"
    key_groups = frame.groupby(["board", "date"], sort=True) if by_board else frame.groupby("date", sort=True)
    daily: list[dict] = []
    for key, day in key_groups:
        day = day.dropna(subset=[target])
        if len(day) < (50 if by_board else 100):
            continue
        group = day.assign(_rank=day["_rank"])
        low = group[group._rank <= 0.20]
        high = group[group._rank >= 0.80]
        if len(low) < 10 or len(high) < 10:
            continue
        record = {
            "date": day.date.iloc[0],
            "top_n": len(high), "bottom_n": len(low),
            "top_mean": high[target].mean(), "top_positive": (high[target] > 0).mean(),
            "bottom_mean": low[target].mean(), "bottom_positive": (low[target] > 0).mean(),
            "all_mean": day[target].mean(),
            "spread": high[target].mean() - low[target].mean(),
        }
        if by_board:
            record["board"] = key[0]
        daily.append(record)
    return daily


def aggregate(daily: list[dict]) -> dict:
    if not daily:
        return {"days": 0, "top_mean_pct": None, "top_positive_rate_pct": None,
                "bottom_mean_pct": None, "all_mean_pct": None, "top_minus_bottom_pct": None,
                "spread_positive_days_pct": None, "median_daily_spread_pct": None,
                "top_stock_day_count": 0, "bottom_stock_day_count": 0}
    data = pd.DataFrame(daily)
    spreads = data.spread.to_numpy(dtype=float)
    ci_low = ci_high = None
    if len(spreads) >= 10:
        rng = np.random.default_rng(20261020)
        block = 5
        blocks = int(np.ceil(len(spreads) / block))
        starts = rng.integers(0, len(spreads), size=(2000, blocks))
        offsets = np.arange(block)
        indices = ((starts[:, :, None] + offsets[None, None, :]) % len(spreads)).reshape(2000, -1)[:, :len(spreads)]
        boot = spreads[indices].mean(axis=1) * 100
        ci_low, ci_high = [round(float(value), 4) for value in np.quantile(boot, [0.025, 0.975])]
    return {
        "days": int(len(data)),
        "top_mean_pct": round(float(data.top_mean.mean() * 100), 4),
        "top_positive_rate_pct": round(float(data.top_positive.mean() * 100), 2),
        "bottom_mean_pct": round(float(data.bottom_mean.mean() * 100), 4),
        "all_mean_pct": round(float(data.all_mean.mean() * 100), 4),
        "top_minus_bottom_pct": round(float(data.spread.mean() * 100), 4),
        "spread_positive_days_pct": round(float((data.spread > 0).mean() * 100), 2),
        "median_daily_spread_pct": round(float(data.spread.median() * 100), 4),
        "top_minus_bottom_block_bootstrap_95pct_pct": [ci_low, ci_high],
        "top_stock_day_count": int(data.top_n.sum()),
        "bottom_stock_day_count": int(data.bottom_n.sum()),
    }


def run(db_path: Path, output_dir: Path) -> Path:
    bars = make_features(load_bars(db_path))
    if bars.empty:
        raise RuntimeError("日线数据库没有可用股票记录")
    max_date = bars.date.max()
    # A fixed holdout, independent of current market outcomes.
    result = {
        "db_path": str(db_path),
        "date_range": [bars.date.min().date().isoformat(), max_date.date().isoformat()],
        "holdout_start": HOLDOUT_START.date().isoformat(),
        "stock_count": int(bars.code.nunique()),
        "row_count": int(len(bars)),
        "latest_day_stock_count": int(bars.loc[bars.date.eq(max_date), "code"].nunique()),
        "boards": {}, "factors": {}, "board_holdout": {},
        "limitations": [
            "本地日线库并非完整实时全市场名册；最新日线日期仅有少数证券记录。",
            "最新行情快照仅覆盖单一新浪源返回的证券，缺少科创板和北交所，并混有B股，不能称为全市场完整截面。",
            "北交所只有极少历史记录，不能代表北交所。",
            "退市股和历史证券名册覆盖未知，存在幸存者偏差。",
            "数据库没有逐行数据源/复权方式元数据；公司行动可能污染短期回报。",
            "本研究为日线横截面排序，不验证5分钟预测；未扣交易费用和滑点。",
            "多因子探索会产生多重比较偏差；结果用于找候选规律，不能直接用于生产推荐。",
        ],
    }
    result["boards"] = {
        name: {"stocks": int(group.code.nunique()), "rows": int(len(group)),
               "first_date": group.date.min().date().isoformat(), "last_date": group.date.max().date().isoformat()}
        for name, group in bars.groupby("board", sort=True)
    }
    snapshot_paths = sorted((output_dir / "snapshots").glob("market_snapshot_*.json"))
    if snapshot_paths:
        snapshot = json.loads(snapshot_paths[-1].read_text(encoding="utf-8"))
        result["latest_quote_snapshot"] = {
            "path": str(snapshot_paths[-1]),
            "captured_at": snapshot.get("captured_at"),
            "security_count": snapshot.get("security_count"),
            "board_counts": snapshot.get("board_counts", {}),
            "source_counts": snapshot.get("source_counts", {}),
            "breadth": snapshot.get("breadth", {}),
        }
    for horizon in (1, 5):
        valid = bars.dropna(subset=[f"forward_{horizon}d"]).copy()
        result["factors"][f"{horizon}d"] = {}
        for feature in FEATURES:
            valid["_rank"] = valid.groupby("date")[feature].rank(pct=True, method="average")
            record = {"exploration": {}, "holdout": {}}
            for period, mask in (
                ("exploration", valid.date < HOLDOUT_START),
                ("holdout", valid.date >= HOLDOUT_START),
            ):
                subset = valid.loc[mask]
                daily = summarize_slice(subset, horizon)
                # The exploration interval cannot use labels that mature after the holdout starts.
                if period == "exploration":
                    daily = [row for row in daily if row["date"] + pd.Timedelta(days=4 if horizon == 1 else 10) < HOLDOUT_START]
                record[period] = aggregate(daily)
            result["factors"][f"{horizon}d"][feature] = record
    # Board-stratified holdout diagnostics for the primary 5-day momentum and
    # close-position hypotheses; omit tiny strata from performance summaries.
    valid = bars.loc[bars.date >= HOLDOUT_START].dropna(subset=["forward_5d"]).copy()
    result["board_holdout"] = {}
    for feature in ("momentum_5d", "close_position"):
        valid["_rank"] = valid.groupby(["board", "date"])[feature].rank(pct=True, method="average")
        per_board = summarize_slice(valid, 5, by_board=True)
        result["board_holdout"][feature] = {
            board: aggregate([row for row in per_board if row.get("board") == board])
            for board in sorted({row["board"] for row in per_board})
        }
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "metrics.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    lines = [
        "# 本地A股跨板块日线规律筛查（2026-10-20）", "",
        f"- 本地数据：{result['date_range'][0]} 至 {result['date_range'][1]}；{result['stock_count']:,} 只股票、{result['row_count']:,} 条有效日线。",
        f"- 数据库最新日线日期的覆盖只有 {result['latest_day_stock_count']:,} 只；不能据此称为最新全市场收盘数据。固定留出期从 {result['holdout_start']} 开始。",
        "- 方法：按每个交易日的特征横截面分成顶部/底部20%，比较后续1、5个有效交易日收益。全部收益均为费前、样本内/探索性结果；5日留出期按交易日聚合，股票之间相关性未当作独立样本。", "",
        "## 覆盖情况", "", "| 市场类别 | 股票数 | 日线数 | 起始 | 最新 |", "|---|---:|---:|---|---|",
    ]
    for board, item in sorted(result["boards"].items()):
        lines.append(f"| {board} | {item['stocks']:,} | {item['rows']:,} | {item['first_date']} | {item['last_date']} |")
    if result.get("latest_quote_snapshot"):
        snap = result["latest_quote_snapshot"]
        breadth = snap.get("breadth") or {}
        lines.extend(["", f"收盘后报价快照于 {snap.get('captured_at')} 采集，覆盖 {snap.get('security_count') or 0:,} 条，来源 {snap.get('source_counts')}。快照广度：涨 {breadth.get('up')}、跌 {breadth.get('down')}、平 {breadth.get('flat')}；它缺科创板和北交所且含 B 股，单列作覆盖诊断，不混入日线规律回测。"])
    lines.extend(["", "北交所若样本过少，不计算该板块的顶部/底部表现；它不代表北交所有效或无效。", "",
                  "## 跨板块因子筛查", "", "顶部/底部为当日横截面分位组。收益是每个交易日等权平均后再对交易日平均；‘样本均值’仅指本地数据库当日有数据的证券。", ""])
    for horizon in (1, 5):
        lines.extend([f"### 后续 {horizon} 个交易日", "",
                      "| 因子 | 区间 | 日期数 | 顶部均值 | 顶部上涨日/股占比 | 底部均值 | 样本均值 | 顶底差 | 顶底差95%区间 | 顶底差为正的日期 |",
                      "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"])
        for feature, periods in result["factors"][f"{horizon}d"].items():
            for period in ("exploration", "holdout"):
                item = periods[period]
                def fmt(value): return "—" if value is None else f"{value:.3f}%"
                ci = item.get("top_minus_bottom_block_bootstrap_95pct_pct") or [None, None]
                ci_text = f"[{fmt(ci[0])}, {fmt(ci[1])}]" if ci[0] is not None else "—"
                lines.append(f"| {feature} | {period} | {item['days']} | {fmt(item['top_mean_pct'])} | {fmt(item['top_positive_rate_pct'])} | {fmt(item['bottom_mean_pct'])} | {fmt(item['all_mean_pct'])} | {fmt(item['top_minus_bottom_pct'])} | {ci_text} | {fmt(item['spread_positive_days_pct'])} |")
        lines.append("")
    lines.extend(["## 按板块留出期（5日）", "",
                  "| 因子 | 板块 | 日期数 | 顶部均值 | 顶底差 | 顶底差95%区间 | 顶底差为正日期 |",
                  "|---|---|---:|---:|---:|---:|---:|"])
    for feature, boards in result["board_holdout"].items():
        for board, item in boards.items():
            def fmt(value): return "—" if value is None else f"{value:.3f}%"
            ci = item.get("top_minus_bottom_block_bootstrap_95pct_pct") or [None, None]
            ci_text = f"[{fmt(ci[0])}, {fmt(ci[1])}]" if ci[0] is not None else "—"
            lines.append(f"| {feature} | {board} | {item['days']} | {fmt(item['top_mean_pct'])} | {fmt(item['top_minus_bottom_pct'])} | {ci_text} | {fmt(item['spread_positive_days_pct'])} |")
    lines.extend(["", "## 限制与解释", ""])
    lines.extend(f"- {item}" for item in result["limitations"])
    lines.extend(["- 留出期表现若未超过全市场均值，或顶底差在多数日期为负，就不把该因子当作有效规律。即使表现为正，也需跨更多年份、市场状态和独立股票组复验。",
                  "- 该报告不改生产研判规则，不生成股票推荐；下一步应把有稳定留出期增益的因子冻结后，做分层、成本和多重比较检验。", ""])
    report_path = output_dir / "report.md"
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    print(run(args.db, args.output_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
