"""Read-only per-stock monthly return replay for the fixed 51-stock research cohort."""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
import pandas as pd

from scripts.portfolio51_family_ablation import END, panel
from scripts.research_portfolio_audit import COLS, ROOT, enrich, scores, tails


def _simulate_one(code, bars, signal_indices, start, end, days, cost=0.002):
    cash = 1.0
    lots = []
    nav = {}
    selected = filled = blocked = missed_busy = delayed_days = stale_days = 0
    trade_returns = []
    signal_set = set(signal_indices)
    last_nav = 1.0

    for i in range(start, end + 1):
        # A signal from the previous close enters at today's open.
        if i - 1 in signal_set:
            selected += 1
            op = bars[code][i, 0]
            prev_close = bars[code][i - 1, 1]
            if len(lots) >= 5:
                missed_busy += 1
            elif not (np.isfinite(op) and op > 0 and np.isfinite(prev_close) and prev_close > 0):
                blocked += 1
            elif op / prev_close >= 1.095:
                blocked += 1
            elif cash > 1e-12:
                budget = min(cash, last_nav * 0.20)
                cash -= budget
                lots.append({
                    'qty': budget / op, 'basis': budget, 'entry': i,
                    'last': op, 'due': i + 4,
                })
                filled += 1
            else:
                missed_busy += 1

        remaining = []
        for lot in lots:
            close = bars[code][i, 1]
            prev_close = bars[code][i - 1, 1] if i > 0 else np.nan
            if np.isfinite(close) and close > 0:
                lot['last'] = close
            else:
                stale_days += 1

            can_exit = (
                i >= lot['due'] and np.isfinite(close) and close > 0
                and np.isfinite(prev_close) and prev_close > 0
                and close / prev_close > 0.905
            )
            if can_exit:
                net_proceeds = lot['qty'] * close - lot['basis'] * cost
                cash += net_proceeds
                trade_returns.append(net_proceeds / lot['basis'] - 1.0)
            else:
                if i >= lot['due']:
                    delayed_days += 1
                remaining.append(lot)
        lots = remaining
        last_nav = cash + sum(lot['qty'] * lot['last'] for lot in lots)
        nav[i] = last_nav

    return {
        'nav': nav, 'selected': selected, 'filled': filled, 'blocked': blocked,
        'missed_busy': missed_busy, 'delayed_days': delayed_days,
        'stale_days': stale_days, 'open_lots': len(lots),
        'closed': len(trade_returns),
        'trade_hit': (sum(x > 0 for x in trade_returns) / len(trade_returns)
                      if trade_returns else None),
        'cumulative': last_nav - 1.0,
        'monthlyized': last_nav ** (21.0 / max(1, end - start)) - 1.0,
    }


def run():
    frame = pd.DataFrame(panel())
    all_rows, bars, days = enrich(frame)
    g = all_rows.dropna(subset=COLS)
    g = g[g.groupby('date').code.transform('size') >= 30].copy()
    models = scores(g)
    start = int(g.i.min())
    end = int(g.i.max()) + 5
    month_ends = {}
    for m in sorted({days[i][:7] for i in range(start, end + 1)}):
        slots = [i for i in range(start, end + 1) if days[i][:7] == m]
        month_ends[m] = slots[-1]

    detail = {}
    for strategy in ('M0', 'M1'):
        _, top, _, _ = tails(g, models[strategy])
        selected = {
            code: group.i.astype(int).tolist()
            for code, group in top.groupby('code')
        }
        for code in sorted(g.code.unique()):
            result = _simulate_one(code, bars, selected.get(code, []), start, end, days)
            previous = 1.0
            monthly = {}
            for month, idx in month_ends.items():
                value = result['nav'].get(idx, previous)
                monthly[month] = value / previous - 1.0
                previous = value
            result['monthly'] = monthly
            result['mean_monthly'] = float(np.mean(list(monthly.values())))
            detail[(strategy, code)] = result

    months = list(month_ends)
    lines = [
        '# 51只股票逐股月收益模拟',
        '',
        f'行情回放范围 {days[start]} 至 {days[end]}，共有 209 个成熟信号日，最后一个信号日为 {days[end-5]}。股票池固定为 webui_jobs 任务 9860b4087b54 的 51 只股票，日线使用同一 BaoStock 前复权批次（锚定 {END}，成交量单位股，成交额单位元）。',
        '',
        '## 口径',
        '',
        'M0 为原六因子基线，M1 为基线加入 F2。每天仅在该股票进入当日横截面前10%时产生信号。单股独立账户初始净值为1，最多同时持有5笔，每次最多使用当时净值20%的资金。次日开盘买入，第五个交易日收盘尝试卖出。开盘涨幅≥9.5%时不买，卖出日跌幅≤9.5%时延后持有，20bp往返成本在平仓时扣除。没有信号的资金保留现金。',
        '',
        '月收益用每月最后一个交易日净值除以上月末净值计算。首月从回放起点起算，末月截至数据锚点。复合月化率按全段交易日收益折算为每21个交易日的等效几何收益。该指标是历史模拟值，不能视为未来月收益预期。采用前复权价格与9.5%涨跌停近似，不含整手、税费细项、冲击成本、历史ST/停牌校验。股票名单是既有51股回测队列，调整基准晚于多数历史信号时点，因此本报告是探索性回放，不能作为无前视偏差的样本外业绩。',
        '',
        '## 逐股汇总',
        '',
        '|代码|M0入选/成交|M0累计|M0月化|M0月均|M0成交胜率|M1入选/成交|M1累计|M1月化|M1月均|M1成交胜率|',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for code in sorted(g.code.unique()):
        a, b = detail[('M0', code)], detail[('M1', code)]
        def pct(x):
            return '—' if x is None else f'{x*100:.2f}%'
        lines.append(
            f'|{code}|{a["selected"]}/{a["filled"]}|{pct(a["cumulative"])}|'
            f'{pct(a["monthlyized"])}|{pct(a["mean_monthly"])}|{pct(a["trade_hit"])}|'
            f'{b["selected"]}/{b["filled"]}|{pct(b["cumulative"])}|'
            f'{pct(b["monthlyized"])}|{pct(b["mean_monthly"])}|{pct(b["trade_hit"])}|'
        )

    lines += [
        '',
        '## M1逐月收益率',
        '',
        '|代码|' + '|'.join(months) + '|',
        '|---|' + '|'.join('---:' for _ in months) + '|',
    ]
    for code in sorted(g.code.unique()):
        vals = [detail[('M1', code)]['monthly'][m] for m in months]
        lines.append(f'|{code}|' + '|'.join(f'{x*100:.2f}%' for x in vals) + '|')

    for strategy in ('M0', 'M1'):
        results = [detail[(strategy, code)] for code in sorted(g.code.unique())]
        monthlyized = np.array([r['monthlyized'] for r in results])
        cumulative = np.array([r['cumulative'] for r in results])
        lines += [
            '',
            f'## {strategy}整体概览',
            '',
            f'逐股独立账户月化率中位数 {np.median(monthlyized)*100:.2f}%，正月化率股票数 {(monthlyized>0).sum()}/51；累计收益中位数 {np.median(cumulative)*100:.2f}%，正累计收益股票数 {(cumulative>0).sum()}/51。',
        ]

    out = ROOT / 'docs/research/P0_51_per_stock_monthly_20261212.md'
    out.write_text('\n'.join(lines) + '\n', encoding='utf8')
    print(out)
    print('period', days[start], days[end], 'months', months)
    for strategy in ('M0', 'M1'):
        results = [detail[(strategy, code)] for code in sorted(g.code.unique())]
        vals = np.array([r['monthlyized'] for r in results])
        print(strategy, 'monthlyized median', float(np.median(vals)),
              'positive', int((vals > 0).sum()), 'trade count',
              sum(r['closed'] for r in results), 'fills', sum(r['filled'] for r in results))


if __name__ == '__main__':
    run()
