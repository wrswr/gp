"""Reproducible Walk-Forward Out-of-Sample (OOS) Alphalens + QuantStats evaluator.

Evaluates the production formula (`compute_composite_3d_forecast`) on the 36-stock
watchlist across:
  - Full Period
  - First Half (H1: chronological first 50% of trading dates)
  - Second Half (H2: strict chronological Out-of-Sample second 50% of trading dates)

Metrics reported with ZERO future leakage (every signal uses only bars <= anchor_date):
  1. Same-denominator point forecast MAE vs 0%-drift and 5d-momentum baselines
  2. Unified ±1.0% direction hit rate
  3. Daily cross-sectional Spearman Rank IC (Mean IC, ICIR, t-stat, % positive days)
     on executable forward returns (T+1 Open -> T+3 Close)
  4. Executable non-overlapping 3-day Top-5 portfolio tearsheet (CumRet, MaxDD,
     Annualized Sharpe, WinRate at 0bp / 30bp / 50bp) vs 36-stock Equal-Weight Benchmark.
"""
from __future__ import annotations

import json
import math
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.forecast_track_service import _load_daily_bars, compute_composite_3d_forecast
from data_store.connection import db_path


def _rank(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_r
        i = j + 1
    return ranks


def _spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 5:
        return None
    rx, ry = _rank(xs), _rank(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    vx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    vy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if vx < 1e-12 or vy < 1e-12:
        return 0.0
    return cov / (vx * vy)


def _ic_stats(ics: list[float]) -> dict[str, Any]:
    if not ics:
        return {"days": 0, "mean_ic": None, "icir": None, "t_stat": None, "pos_pct": None}
    n = len(ics)
    mean_ic = sum(ics) / n
    var = sum((x - mean_ic) ** 2 for x in ics) / max(1, n - 1)
    std = math.sqrt(var)
    icir = (mean_ic / std) if std > 1e-12 else 0.0
    t_stat = icir * math.sqrt(n)
    pos_pct = sum(1 for x in ics if x > 0) / n * 100.0
    return {
        "days": n,
        "mean_ic": round(mean_ic, 4),
        "icir": round(icir, 3),
        "t_stat": round(t_stat, 2),
        "pos_pct": round(pos_pct, 1),
    }


def _tearsheet(period_rets: list[float], periods_per_year: float = 242.0 / 3.0) -> dict[str, Any]:
    if not period_rets:
        return {"cohorts": 0, "cum_ret_pct": None, "max_dd_pct": None, "sharpe": None, "win_rate_pct": None}
    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in period_rets:
        eq *= 1.0 + r
        if eq > peak:
            peak = eq
        dd = eq / peak - 1.0
        if dd < max_dd:
            max_dd = dd
    n = len(period_rets)
    mean_r = sum(period_rets) / n
    var = sum((r - mean_r) ** 2 for r in period_rets) / max(1, n - 1)
    std = math.sqrt(var)
    sharpe = (mean_r / std * math.sqrt(periods_per_year)) if std > 1e-12 else 0.0
    win_rate = sum(1 for r in period_rets if r > 0) / n * 100.0
    return {
        "cohorts": n,
        "cum_ret_pct": round((eq - 1.0) * 100.0, 2),
        "max_dd_pct": round(max_dd * 100.0, 2),
        "sharpe": round(sharpe, 2),
        "win_rate_pct": round(win_rate, 1),
    }


def _eval_slice(
    dates: list[str],
    records_by_date: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    ic_t1_list: list[float] = []
    ic_t3_exec_list: list[float] = []
    n_obs = 0
    model_mae_sum = 0.0
    zero_mae_sum = 0.0
    mom5_mae_sum = 0.0
    unified_hits = 0

    for d in dates:
        rows = records_by_date.get(d) or []
        if len(rows) < 10:
            continue
        preds_t1 = [r["pred_t1"] for r in rows]
        act_t1 = [r["act_t1"] for r in rows]
        act_t3_exec = [r["act_t3_exec"] for r in rows]
        ic1 = _spearman(preds_t1, act_t1)
        ic3 = _spearman(preds_t1, act_t3_exec)
        if ic1 is not None:
            ic_t1_list.append(ic1)
        if ic3 is not None:
            ic_t3_exec_list.append(ic3)
        for r in rows:
            n_obs += 1
            model_mae_sum += abs(r["pred_t1"] - r["act_t1"])
            zero_mae_sum += abs(r["act_t1"])
            mom5_mae_sum += abs(r["mom5_t1"] - r["act_t1"])
            actual_neutral = abs(r["act_t1"]) <= 0.010 + 1e-12
            sign = 1 if r["direction"] == "偏强" else (-1 if r["direction"] in {"偏弱", "高危回避"} else 0)
            hit = actual_neutral if sign == 0 else ((not actual_neutral) and ((r["act_t1"] > 0) == (sign > 0)))
            if hit:
                unified_hits += 1

    # Non-overlapping 3-day cohorts (every 3rd trading day), executable T+1 Open -> T+3 Close
    port_0bp: list[float] = []
    port_30bp: list[float] = []
    port_50bp: list[float] = []
    bench_rets: list[float] = []
    for i in range(0, len(dates), 3):
        rows = records_by_date.get(dates[i]) or []
        if len(rows) < 10:
            continue
        bench_r = sum(r["act_t3_exec"] for r in rows) / len(rows)
        bench_rets.append(bench_r)
        eligible = [r for r in rows if not r["risk_blocked"]]
        if len(eligible) < 5:
            eligible = rows
        top5 = sorted(eligible, key=lambda r: r["pred_t1"], reverse=True)[:5]
        gross_r = sum(r["act_t3_exec"] for r in top5) / len(top5)
        port_0bp.append(gross_r)
        port_30bp.append(gross_r - 0.0030)
        port_50bp.append(gross_r - 0.0050)

    n_safe = max(1, n_obs)
    return {
        "date_range": f"{dates[0]} ~ {dates[-1]}" if dates else "",
        "trading_days": len(dates),
        "observations": n_obs,
        "t1_point_vs_baselines": {
            "model_mae_pct": round(model_mae_sum / n_safe * 100.0, 2),
            "zero_baseline_mae_pct": round(zero_mae_sum / n_safe * 100.0, 2),
            "mom5_baseline_mae_pct": round(mom5_mae_sum / n_safe * 100.0, 2),
            "unified_1pct_band_hit_rate_pct": round(unified_hits / n_safe * 100.0, 1),
        },
        "cross_sectional_ic": {
            "t1_close_to_close": _ic_stats(ic_t1_list),
            "t1_open_to_t3_close_exec": _ic_stats(ic_t3_exec_list),
        },
        "executable_3d_top5_tearsheet": {
            "benchmark_36_ew": _tearsheet(bench_rets),
            "top5_0bp": _tearsheet(port_0bp),
            "top5_30bp": _tearsheet(port_30bp),
            "top5_50bp": _tearsheet(port_50bp),
        },
    }


def run_evaluation(limit_bars: int = 240) -> dict[str, Any]:
    wl_path = Path("/data/user/config/watchlist.json")
    if not wl_path.is_file():
        wl_path = ROOT / "config" / "watchlist.json"
    raw = json.load(open(wl_path, encoding="utf-8"))
    items = raw.get("items", raw) if isinstance(raw, dict) else raw
    wl = [str(x["code"]).zfill(6) for x in items if isinstance(x, dict)]

    conn = sqlite3.connect(str(db_path()))
    conn.row_factory = sqlite3.Row
    bars_by_code: dict[str, list[dict[str, Any]]] = {}
    for code in wl:
        bars = _load_daily_bars(conn, code, limit=limit_bars)
        if len(bars) >= 35:
            bars_by_code[code] = bars
    conn.close()

    records_by_date: dict[str, list[dict[str, Any]]] = {}
    for code, bars in bars_by_code.items():
        for idx in range(25, len(bars) - 3):
            hist = bars[: idx + 1]
            c0 = hist[-1]["close"]
            o1 = bars[idx + 1]["open"]
            c1 = bars[idx + 1]["close"]
            c3 = bars[idx + 3]["close"]
            if c0 <= 0 or o1 <= 0 or c1 <= 0 or c3 <= 0:
                continue
            fc = compute_composite_3d_forecast(hist, code=code)
            d = hist[-1]["date"]
            records_by_date.setdefault(d, []).append({
                "code": code,
                "pred_t1": fc["target_1d"] / c0 - 1.0,
                "direction": fc["direction"],
                "risk_blocked": fc["risk_gate"]["level"] == "blocked",
                "act_t1": c1 / c0 - 1.0,
                "act_t3_exec": c3 / o1 - 1.0,
                "mom5_t1": (c0 / hist[-6]["close"] - 1.0) / 5.0,
            })

    valid_dates = sorted(d for d, rows in records_by_date.items() if len(rows) >= 20)
    mid = len(valid_dates) // 2
    h1_dates = valid_dates[:mid]
    h2_dates = valid_dates[mid:]

    return {
        "watchlist_size": len(wl),
        "stocks_with_bars": len(bars_by_code),
        "full_period": _eval_slice(valid_dates, records_by_date),
        "walk_forward_h1_first_half": _eval_slice(h1_dates, records_by_date),
        "walk_forward_h2_oos_second_half": _eval_slice(h2_dates, records_by_date),
    }


if __name__ == "__main__":
    out = run_evaluation()
    print(json.dumps(out, ensure_ascii=False, indent=2))
