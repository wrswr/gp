"""Honest In-Sample Diagnostic Evaluator (Pending Forward Falsification).

Implements Step 8 & Step 9 evidence standards:
  - Explicitly labeled as IN-SAMPLE DIAGNOSIS (NOT out-of-sample verified)
  - Ranks by dimensionless `direction_score` (Step 1: decoupled from ATR)
  - Reports NON-OVERLAPPING 3-day anchor Rank IC (eliminating overlap autocorrelation t-stat inflation)
  - Reports stratified hit-rate by direction/neutral, ATR terciles, empirical all-neutral baseline,
    and 5d-momentum baseline (no hardcoded 50% random baseline)
  - Reports Leave-5-Out robustness across the 36-stock watchlist
  - Explicitly discloses watchlist selection bias & lack of intraday limit-up/halt fill simulation.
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

from analysis.forecast_track_service import (
    FORMULA_VERSION_HASH,
    FORMULA_VERSION_ID,
    _load_daily_bars,
    compute_composite_3d_forecast,
)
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
        return {"periods": 0, "mean_ic": None, "icir": None, "t_stat": None, "pos_pct": None}
    n = len(ics)
    mean_ic = sum(ics) / n
    var = sum((x - mean_ic) ** 2 for x in ics) / max(1, n - 1)
    std = math.sqrt(var)
    icir = (mean_ic / std) if std > 1e-12 else 0.0
    t_stat = icir * math.sqrt(n)
    pos_pct = sum(1 for x in ics if x > 0) / n * 100.0
    return {
        "periods": n,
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
    *,
    exclude_codes: set[str] | None = None,
) -> dict[str, Any]:
    excl = exclude_codes or set()
    ic_t1_daily: list[float] = []
    ic_t3_nonoverlap: list[float] = []
    n_obs = 0
    model_mae_sum = 0.0
    zero_mae_sum = 0.0
    mom5_mae_sum = 0.0
    dir_hits = 0
    dir_denom = 0
    neu_hits = 0
    neu_denom = 0
    mom5_dir_hits = 0
    atr_by_dir: dict[str, list[float]] = {"偏强": [], "震荡": [], "偏弱": [], "高危回避": []}

    for d in dates:
        rows = [r for r in (records_by_date.get(d) or []) if r["code"] not in excl]
        if len(rows) < 10:
            continue
        scores = [r["score"] for r in rows]
        act_t1 = [r["act_t1"] for r in rows]
        ic1 = _spearman(scores, act_t1)
        if ic1 is not None:
            ic_t1_daily.append(ic1)
        for r in rows:
            atr_by_dir.setdefault(r["direction"], []).append(r["atr_pct"])
            if r["risk_blocked"]:
                continue
            n_obs += 1
            model_mae_sum += abs(r["pred_t1"] - r["act_t1"])
            zero_mae_sum += abs(r["act_t1"])
            mom5_mae_sum += abs(r["mom5_t1"] - r["act_t1"])
            actual_neutral = abs(r["act_t1"]) <= 0.010 + 1e-12
            sign = 1 if r["direction"] == "偏强" else (-1 if r["direction"] == "偏弱" else 0)
            if actual_neutral:
                neu_denom += 1
                if sign == 0:
                    neu_hits += 1
            else:
                dir_denom += 1
                if sign != 0 and ((r["act_t1"] > 0) == (sign > 0)):
                    dir_hits += 1
                if abs(r["mom5_t1"]) > 0.002 and ((r["act_t1"] > 0) == (r["mom5_t1"] > 0)):
                    mom5_dir_hits += 1

    # Non-overlapping 3-day cohorts (every 3rd trading day), ranked by dimensionless `score`
    port_0bp: list[float] = []
    port_30bp: list[float] = []
    bench_rets: list[float] = []
    for i in range(0, len(dates), 3):
        rows = [r for r in (records_by_date.get(dates[i]) or []) if r["code"] not in excl]
        if len(rows) < 10:
            continue
        ic3 = _spearman([r["score"] for r in rows], [r["act_t3_exec"] for r in rows])
        if ic3 is not None:
            ic_t3_nonoverlap.append(ic3)
        bench_r = sum(r["act_t3_exec"] for r in rows) / len(rows)
        bench_rets.append(bench_r)
        eligible = [r for r in rows if not r["risk_blocked"]]
        if len(eligible) < 5:
            eligible = rows
        top5 = sorted(eligible, key=lambda r: r["score"], reverse=True)[:5]
        gross_r = sum(r["act_t3_exec"] for r in top5) / len(top5)
        port_0bp.append(gross_r)
        port_30bp.append(gross_r - 0.0030)

    n_safe = max(1, n_obs)
    return {
        "date_range": f"{dates[0]} ~ {dates[-1]}" if dates else "",
        "trading_days": len(dates),
        "observations_excl_blocked": n_obs,
        "step1_atr_mean_pct_by_direction": {
            k: round(sum(v) / len(v) * 100.0, 2) if v else None
            for k, v in atr_by_dir.items()
        },
        "t1_mae_and_stratified_hit": {
            "model_mae_pct": round(model_mae_sum / n_safe * 100.0, 2),
            "zero_baseline_mae_pct": round(zero_mae_sum / n_safe * 100.0, 2),
            "mom5_baseline_mae_pct": round(mom5_mae_sum / n_safe * 100.0, 2),
            "directional_hit_pct": round(dir_hits / max(1, dir_denom) * 100.0, 1),
            "directional_denom": dir_denom,
            "mom5_directional_hit_pct": round(mom5_dir_hits / max(1, dir_denom) * 100.0, 1),
            "neutral_hit_pct": round(neu_hits / max(1, neu_denom) * 100.0, 1),
            "neutral_denom": neu_denom,
            "empirical_all_neutral_baseline_pct": round(neu_denom / n_safe * 100.0, 1),
        },
        "rank_ic_by_direction_score": {
            "t1_daily_close_to_close": _ic_stats(ic_t1_daily),
            "t3_non_overlapping_exec": _ic_stats(ic_t3_nonoverlap),
        },
        "non_overlapping_3d_top5_by_score": {
            "benchmark_ew": _tearsheet(bench_rets),
            "top5_0bp": _tearsheet(port_0bp),
            "top5_30bp": _tearsheet(port_30bp),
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
            trs = [
                max(hist[k]["high"] - hist[k]["low"], abs(hist[k]["high"] - hist[k - 1]["close"]), abs(hist[k]["low"] - hist[k - 1]["close"])) / max(hist[k - 1]["close"], 1e-6)
                for k in range(max(1, len(hist) - 14), len(hist))
            ]
            atr_pct = sum(trs) / max(1, len(trs))
            fc = compute_composite_3d_forecast(hist, code=code)
            d = hist[-1]["date"]
            records_by_date.setdefault(d, []).append({
                "code": code,
                "score": float(fc["direction_score"]),
                "pred_t1": fc["target_1d"] / c0 - 1.0,
                "direction": fc["direction"],
                "risk_blocked": fc["risk_gate"]["level"] == "blocked",
                "atr_pct": atr_pct,
                "act_t1": c1 / c0 - 1.0,
                "act_t3_exec": c3 / o1 - 1.0,
                "mom5_t1": (c0 / hist[-6]["close"] - 1.0) / 5.0,
            })

    valid_dates = sorted(d for d, rows in records_by_date.items() if len(rows) >= 20)
    mid = len(valid_dates) // 2

    # Leave-5-out robustness (drop 5 stocks per fold across 36 stocks)
    l5o_t3_ics: list[float] = []
    for k in range(0, min(25, len(wl)), 5):
        drop = set(wl[k:k + 5])
        sl = _eval_slice(valid_dates, records_by_date, exclude_codes=drop)
        ic_val = sl["rank_ic_by_direction_score"]["t3_non_overlapping_exec"]["mean_ic"]
        if ic_val is not None:
            l5o_t3_ics.append(ic_val)

    return {
        "evidence_status": "in_sample_diagnosis_pending_forward_falsification",
        "formula_version": f"{FORMULA_VERSION_ID}#{FORMULA_VERSION_HASH}",
        "disclosures": [
            "36只自选名单存在主观选择偏差，未做全市场5000只无偏抽样",
            "历史诊断未模拟一字涨跌停买不进/卖不出与停牌成交约束",
            "本输出仅作样本内诊断，不构成样本外验证或收益承诺；需前瞻冻结样本证伪",
        ],
        "watchlist_size": len(wl),
        "full_in_sample_diagnosis": _eval_slice(valid_dates, records_by_date),
        "chronological_h1": _eval_slice(valid_dates[:mid], records_by_date),
        "chronological_h2": _eval_slice(valid_dates[mid:], records_by_date),
        "leave_5_out_nonoverlap_t3_ic": {
            "folds": len(l5o_t3_ics),
            "min_ic": min(l5o_t3_ics) if l5o_t3_ics else None,
            "max_ic": max(l5o_t3_ics) if l5o_t3_ics else None,
            "mean_ic": round(sum(l5o_t3_ics) / len(l5o_t3_ics), 4) if l5o_t3_ics else None,
        },
    }


if __name__ == "__main__":
    print(json.dumps(run_evaluation(), ensure_ascii=False, indent=2))
