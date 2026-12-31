"""Reproducible walk-forward test of the home-page 3-day price scenario.

Only historical OHLCV is downloaded from Baidu Finance. The forecast and charts
are calculated locally from a strict as-of cutoff; the following three closes
are read only after the forecast has been frozen, for scoring.
"""
from __future__ import annotations

import csv
import json
import math
import random
import statistics
import time
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

from pathlib import Path

import matplotlib.pyplot as plt
import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "acceptance" / "2026-10-16-three-day-backtest"
START = "20160101"
SEED = 20261016
N_TESTS = 10
WINDOW = 6  # 3 as-of sessions + 3 realized outcome sessions
STOCKS = {
    "600105": "永鼎股份", "600519": "贵州茅台", "600036": "招商银行",
    "600030": "中信证券", "600276": "恒瑞医药", "600900": "长江电力",
    "601318": "中国平安", "601888": "中国中免", "601899": "紫金矿业",
    "601012": "隆基绿能", "601166": "兴业银行", "000001": "平安银行",
    "000333": "美的集团", "000651": "格力电器", "000725": "京东方A",
    "002415": "海康威视", "002594": "比亚迪", "300059": "东方财富",
    "300124": "汇川技术", "300014": "亿纬锂能",
}
URL = ("https://sp0.baidu.com/5LMDcjW6BwF3otqbppnN2DJv/"
       "finance.pae.baidu.com/selfselect/getstockquotation")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/vnd.finance-web.v1+json",
    "Referer": "https://finance.baidu.com/stock/ab-600105",
    "Origin": "https://finance.baidu.com",
}


def fetch_daily(code: str) -> tuple[list[dict], int]:
    params = {
        "all": "1", "isIndex": "false", "isBk": "false", "isBlock": "false",
        "isFutures": "false", "isStock": "true", "newFormat": "1",
        "group": "quotation_kline_ab", "finClientType": "pc", "code": code,
        "start_time": START, "ktype": "1",
    }
    response = requests.get(URL, params=params, headers=HEADERS, timeout=30)
    response.raise_for_status()
    payload = response.json()
    md = (payload.get("Result") or {}).get("newMarketData") or {}
    keys = md.get("keys") or []
    if not keys or not md.get("marketData"):
        raise ValueError(f"Baidu returned no daily bars: {payload!r}")
    records = []
    invalid_bars = 0
    for line in md["marketData"].split(";"):
        values = line.split(",")
        if len(values) != len(keys):
            continue
        item = dict(zip(keys, values))
        try:
            record = {
                "date": item["time"], "open": float(item["open"]),
                "close": float(item["close"]), "high": float(item["high"]),
                "low": float(item["low"]), "volume": float(item["volume"]),
            }
            if record["close"] > 0 and record["open"] > 0 and record["high"] > 0 and record["low"] > 0:
                records.append(record)
            else:
                invalid_bars += 1
        except (KeyError, TypeError, ValueError):
            invalid_bars += 1
            continue
    return sorted(records, key=lambda r: r["date"]), invalid_bars


def predict(closes: list[float]) -> dict:
    """Mirror renderThreeDayScenario's local drift/volatility calculation."""
    returns = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    if len(returns) < 20:
        raise ValueError("Need 20 prior daily returns")
    mean5 = statistics.fmean(returns[-5:])
    mean20 = statistics.fmean(returns[-20:])
    recent20 = returns[-20:]
    daily_vol = statistics.stdev(recent20)
    if not math.isfinite(daily_vol) or daily_vol <= 0:
        raise ValueError("Invalid daily volatility")
    mean = (mean5 + mean20) / 2
    drift = max(-daily_vol * 0.5, min(daily_vol * 0.5, mean))
    latest = closes[-1]
    mid = [latest * math.exp(drift * step) for step in range(4)]
    upper = [latest * math.exp(drift * step + daily_vol * math.sqrt(step)) for step in range(4)]
    lower = [latest * math.exp(drift * step - daily_vol * math.sqrt(step)) for step in range(4)]
    return {
        "mid": mid, "upper": upper, "lower": lower, "daily_vol": daily_vol,
        "drift": drift, "forecast_pct": (mid[3] / latest - 1) * 100,
    }


def choose_starts(records: list[dict], code: str) -> list[int]:
    # Reserve 20 prior return bars; leave three bars after the anchor for scoring.
    candidates = list(range(20, len(records) - WINDOW + 1))
    rng = random.Random(SEED + int(code))
    rng.shuffle(candidates)
    selected: list[int] = []
    for index in candidates:
        if all(abs(index - other) >= WINDOW for other in selected):
            selected.append(index)
            if len(selected) == N_TESTS:
                break
    if len(selected) < N_TESTS:
        raise ValueError(f"Only {len(selected)} non-overlapping six-session windows")
    return sorted(selected)


def run() -> tuple[list[dict], dict[str, list[dict]], dict]:
    OUT.mkdir(parents=True, exist_ok=True)
    all_rows: list[dict] = []
    by_stock: dict[str, list[dict]] = {}
    coverage = {}
    for offset, (code, name) in enumerate(STOCKS.items()):
        records, invalid_bars = fetch_daily(code)
        if not records:
            raise ValueError(f"No daily records for {code}")
        starts = choose_starts(records, code)
        rows = []
        for run_no, start_idx in enumerate(starts, 1):
            anchor_idx = start_idx + 2
            window = records[start_idx:start_idx + WINDOW]
            asof_records = records[:anchor_idx + 1]
            forecast = predict([r["close"] for r in asof_records])
            anchor = window[2]
            actual_future = window[3:6]
            actual_pct = (actual_future[-1]["close"] / anchor["close"] - 1) * 100
            predicted_direction = "涨" if forecast["forecast_pct"] > 0 else "跌/不涨"
            actual_direction = "涨" if actual_pct > 0 else "跌/不涨"
            row = {
                "code": code, "name": name, "sample": run_no,
                "window_start": window[0]["date"], "window_end": window[-1]["date"],
                "actual_1_date": window[0]["date"], "actual_2_date": window[1]["date"],
                "anchor_date": anchor["date"], "forecast_1_date": actual_future[0]["date"],
                "forecast_2_date": actual_future[1]["date"], "forecast_3_date": actual_future[2]["date"],
                "anchor_close": anchor["close"], "actual_3d_close": actual_future[-1]["close"],
                "predicted_3d_mid_close": forecast["mid"][3],
                "actual_3d_return_pct": actual_pct,
                "predicted_3d_mid_return_pct": forecast["forecast_pct"],
                "predicted_direction": predicted_direction, "actual_direction": actual_direction,
                "direction_hit": predicted_direction == actual_direction,
                "midpoint_abs_error_pct": abs(forecast["forecast_pct"] - actual_pct),
                "actual_inside_scenario_band": forecast["lower"][3] <= actual_future[-1]["close"] <= forecast["upper"][3],
                "daily_vol_pct": forecast["daily_vol"] * 100,
                "actual_first3_closes": "|".join(f'{r["close"]:.4f}' for r in window[:3]),
                "forecast_mid_closes": "|".join(f'{forecast["mid"][i]:.4f}' for i in (1, 2, 3)),
                "actual_future_closes": "|".join(f'{r["close"]:.4f}' for r in actual_future),
            }
            rows.append(row)
            all_rows.append(row)
        by_stock[code] = rows
        coverage[code] = {"name": name, "bars": len(records), "excluded_invalid_bars": invalid_bars, "from": records[0]["date"], "to": records[-1]["date"]}
        print(f"{code} {name}: {len(records)} bars {records[0]['date']}..{records[-1]['date']}; 10 windows")
        if offset + 1 < len(STOCKS):
            time.sleep(0.25)
    return all_rows, by_stock, coverage


def summarize(rows: list[dict]) -> dict:
    hits = sum(r["direction_hit"] for r in rows)
    predicted_up = [r for r in rows if r["predicted_direction"] == "涨"]
    actual_up = sum(r["actual_direction"] == "涨" for r in rows)
    predicted_up_actual_up = sum(r["predicted_direction"] == "涨" and r["actual_direction"] == "涨" for r in rows)
    return {
        "samples": len(rows), "direction_hits": hits,
        "direction_accuracy_pct": hits / len(rows) * 100 if rows else None,
        "average_actual_3d_return_pct": statistics.fmean(r["actual_3d_return_pct"] for r in rows),
        "average_predicted_3d_return_pct": statistics.fmean(r["predicted_3d_mid_return_pct"] for r in rows),
        "median_absolute_error_pct": statistics.median(r["midpoint_abs_error_pct"] for r in rows),
        "scenario_band_coverage_pct": statistics.fmean(r["actual_inside_scenario_band"] for r in rows) * 100,
        "bullish_signal_count": len(predicted_up),
        "bullish_hit_rate_pct": (predicted_up_actual_up / len(predicted_up) * 100) if predicted_up else None,
        "actual_up_count": actual_up,
    }


def make_plot(by_stock: dict[str, list[dict]]) -> Path:
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    fig, axes = plt.subplots(5, 4, figsize=(18, 15))
    fig.suptitle("三日情景回测：20股 × 每股10个六交易日窗口（首个随机样本）\n实线：前三日实际收盘；蓝虚线：本地公式预测中线；灰线：后三日真实收盘（仅作事后评分）", fontsize=15)
    for ax, (code, name) in zip(axes.flat, by_stock.items()):
        row = by_stock[code][0]
        hist = [float(x) for x in row["actual_first3_closes"].split("|")]
        fc = [float(x) for x in row["forecast_mid_closes"].split("|")]
        actual = [float(x) for x in row["actual_future_closes"].split("|")]
        ax.plot([1, 2, 3], hist, color="#334155", marker="o", lw=1.8, label="实际前三日")
        ax.plot([3, 4, 5, 6], [hist[-1], *fc], color="#2563eb", marker="o", lw=1.8, ls="--", label="预测中线")
        ax.plot([3, 4, 5, 6], [hist[-1], *actual], color="#64748b", marker="x", lw=1.4, ls=":", label="真实后三日")
        hit = "命中" if row["direction_hit"] else "未中"
        ax.set_title(f"{code} · {hit}", fontsize=9, pad=4)
        ax.set_xticks(range(1, 7), ["实1", "实2", "锚点", "后1", "后2", "后3"], fontsize=7)
        ax.grid(alpha=.2)
        ax.tick_params(axis="y", labelsize=7)
    handles, labels = axes.flat[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=3, bbox_to_anchor=(0.5, 0.01))
    fig.tight_layout(rect=[0.01, 0.045, 0.99, 0.96])
    path = OUT / "20只股票六日窗口回测图.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


def main() -> None:
    rows, by_stock, coverage = run()
    summary = summarize(rows)
    for code, stock_rows in by_stock.items():
        coverage[code]["metrics"] = summarize(stock_rows)
    with (OUT / "200个回测样本.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (OUT / "metrics.json").write_text(json.dumps({"summary": summary, "stocks": coverage}, ensure_ascii=False, indent=2), encoding="utf-8")
    chart = make_plot(by_stock)
    table = "\n".join(
        f"| {code} | {entry['name']} | {entry['bars']} | {entry['from']}—{entry['to']} | {entry['metrics']['direction_hits']}/10 ({entry['metrics']['direction_accuracy_pct']:.0f}%) | {entry['metrics']['average_actual_3d_return_pct']:+.2f}% | {entry['metrics']['average_predicted_3d_return_pct']:+.2f}% |"
        for code, entry in coverage.items()
    )
    report = f'''# 三日走势历史回测报告

**生成时间：** {_cn_now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")}  
**行情来源：** 百度财经日线接口（页面由用户指定）；历史 OHLCV，仅用于实际行情和评分。预测值及图表均由本项目本地公式计算，未读取百度的预测、目标价或第三方走势图。  
**可复现设置：** 固定随机种子 `{SEED}`；20 只股票、每只 10 个样本，共 200 次；起始行情从 2016-01-01 起；每个样本为连续 6 个交易日，窗口互不重叠。前 3 个交易日构成预测输入展示，锚点为第 3 日收盘；后 3 个交易日作为事后实际结果。随机样本按各股票独立种子抽取。

## 测试范围和边界

本次回测的是首页“六日窗口”里的**日线情景中线算法**，不是 70/20/10 的完整信息面综合研判器。历史新闻、公告和情绪缺少可靠的 point-in-time 存档，无法诚实重建 2016 年每个预测时点当时可见的信息；因此它们没有被伪装成回测输入。该实验也不是投资建议或收益保证。

每个预测锚点只使用锚点当日及之前的数据。严格照当前实现：取最后 5 个收益率均值、最后 20 个收益率均值，两者取均值作为漂移；用最近 20 个日收益率的样本标准差作为波动；漂移限制在日波动的 ±0.5 倍；三日预测中线按 `收盘价 × exp(漂移 × 3)` 计算。后三日真实收盘只在预测冻结后用于评分。方向预测以中线三日变化 `>0%` 为涨，否则记为“跌/不涨”；这与界面“后三日达标（中线上涨）”一致。

## 汇总结果

- 有效样本：**{summary['samples']}**；方向命中 **{summary['direction_hits']}/{summary['samples']}（{summary['direction_accuracy_pct']:.1f}%）**。
- 实际后三日平均收益：**{summary['average_actual_3d_return_pct']:+.2f}%**；预测中线平均变化：**{summary['average_predicted_3d_return_pct']:+.2f}%**。
- 中线收益率绝对误差中位数：**{summary['median_absolute_error_pct']:.2f} 个百分点**。
- 实际第三日收盘落入当前情景上下界的比例：**{summary['scenario_band_coverage_pct']:.1f}%**。这是覆盖率回顾，不代表统计置信区间。
- 预测中线上涨样本：**{summary['bullish_signal_count']}**；这些样本实际上涨命中率：**{(summary['bullish_hit_rate_pct'] if summary['bullish_hit_rate_pct'] is not None else 0):.1f}%**。

百度返回的记录中，非正开盘/收盘/高低价无法作为真实价格使用，已剔除后再抽样。剔除数量：{', '.join(f"{code} {entry['name']} {entry['excluded_invalid_bars']} 根" for code, entry in coverage.items() if entry['excluded_invalid_bars']) or '0 根'}。相关股票的可用覆盖起始日期见下表；其样本虽仍从 2016 年以后抽取，但若某股 2016 年初数据被剔除，不会伪称覆盖完整。

## 按股票结果

| 代码 | 股票 | 日线根数 | 覆盖区间 | 方向命中 | 实际后三日平均收益 | 预测后三日平均变化 |
|---|---|---:|---|---:|---:|---:|
{table}

## 图表

下图每只股票展示第一个随机抽中的六日样本。蓝色虚线是项目按历史数据计算的三日情景中线；灰色点线是相同样本后三日实际收盘，仅为事后对照，不参与预测。

![20只股票六日窗口回测图](20只股票六日窗口回测图.png)

## 发现与待优化项

1. 这是漂移/波动外推，不是训练并校准过的方向预测模型；若界面把“中线为正”直接显示成“达标”，容易让人误解为命中率或完整研判通过。应把“达标”改成明确的情景条件，并单独展示历史方向命中率和样本量。
2. 中线几乎只跟随短期漂移符号，方向不确定性没有进入达标判定；需要增加“无明显方向/信号冲突”状态，避免小幅漂移也判为涨或跌。
3. 当前上下界按波动率外推，但覆盖率未必稳定；应按滚动时间切分做样本外校准，按波动状态/板块分别检查覆盖率，并在未校准前始终称为“情景范围”。
4. 价格序列采用百度接口原样收盘价。本轮尚未专门识别除权除息、长期停牌、上市初期等异常样本；下一轮应核验复权口径并标记剔除规则，避免公司行为造成虚假跳变。
5. 结果只检验价格方向和中线误差，不包含手续费、滑点、涨跌停可成交性，也不代表可交易收益。
6. 完整 70/20/10 研判的历史新闻情绪与政策信息未参与本轮；需要建立带发布时间的历史资讯快照后，才可做不泄漏未来信息的综合研判回测。

## 附件

- [`200个回测样本.csv`](200个回测样本.csv)：每次预测、实际收益、方向命中和中线误差。
- [`metrics.json`](metrics.json)：总体及分股票指标。
- 执行命令：`python scripts/three_day_baidu_backtest.py`
'''
    (OUT / "报告.md").write_text(report, encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"REPORT={OUT / '报告.md'}")
    print(f"CHART={chart}")


if __name__ == "__main__":
    main()
