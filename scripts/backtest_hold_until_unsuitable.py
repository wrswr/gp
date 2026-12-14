"""Realistic daily portfolio backtest: Hold-Until-Unsuitable vs Mechanical 3-Day Rotation.

Evaluates 60 verified BaoStock QFQ stocks (~486 trading days, strictly split into `dev`
and `holdout_60d`) with 10 equal-weight slots, strict T+1 execution at next-day open,
one-word limit-up buy skip, one-word limit-down sell deferral, and 25bps / 40bps costs.
"""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.chip_distribution import compute_chip_distribution
from analysis.factors.daily_structure import compute_daily_structure_factors
from analysis.price_action_assessment import assess_daily_price_action
from scripts.run_v2_empirical_experiments import (
    _clamp,
    _compute_rsi14,
    _load_verified_qfq_series,
    _rank,
)


def _precompute_daily_panel(series: dict[str, list[dict[str, Any]]]) -> tuple[list[str], dict[str, dict[str, dict[str, Any]]]]:
    """Precompute strictly causal T-day signals & T+1 execution prices per (date, code)."""
    date_counts: dict[str, int] = defaultdict(int)
    code_date_idx: dict[str, dict[str, int]] = {}
    for code, bars in series.items():
        code_date_idx[code] = {b["date"]: idx for idx, b in enumerate(bars)}
        for idx in range(65, len(bars)):
            date_counts[bars[idx]["date"]] += 1

    dates = sorted(d for d, cnt in date_counts.items() if cnt >= 40)
    panel: dict[str, dict[str, dict[str, Any]]] = {}

    for d in dates:
        day_map: dict[str, dict[str, Any]] = {}
        for code, bars in series.items():
            idx = code_date_idx[code].get(d)
            if idx is None or idx < 65:
                continue
            sl = bars[: idx + 1]
            closes = [b["close"] for b in sl]
            vols = [b["volume"] for b in sl]
            c = closes[-1]
            o = sl[-1]["open"]
            h = sl[-1]["high"]
            l = sl[-1]["low"]
            v = vols[-1]
            prev_c = closes[-2]
            if c <= 0 or o <= 0 or prev_c <= 0:
                continue

            # Limit flags on day d (for T+1 open execution when d is the execution day)
            open_ret = o / prev_c - 1.0
            is_one_word = abs(h - l) <= max(1e-4 * c, 1e-6)
            cannot_buy_open = (v <= 0) or (is_one_word and open_ret >= 0.095)
            cannot_sell_open = (v <= 0) or (is_one_word and open_ret <= -0.095)

            # M1.0 3-factor raw inputs (strictly <= d)
            mom_20_5 = closes[-6] / closes[-21] - 1.0
            ma20 = sum(closes[-20:]) / 20.0
            rets_20 = [closes[k] / closes[k - 1] - 1.0 for k in range(len(closes) - 20, len(closes))]
            m_r = sum(rets_20) / 20.0
            vol_20d = math.sqrt(sum((r - m_r) ** 2 for r in rets_20) / 19.0)
            vol_ratio = (sum(vols[-5:]) / 5.0) / max(sum(vols[-20:]) / 20.0, 1e-6)

            # Risk & deduped fade (strictly <= d)
            chg_3d = (c / closes[-4] - 1.0) * 100.0
            chg_5d = (c / closes[-6] - 1.0) * 100.0
            rsi = _compute_rsi14(closes)
            streak = 0
            for k in range(len(closes) - 1, 0, -1):
                if closes[k] > closes[k - 1]:
                    streak += 1
                else:
                    break
            chase = (40 if chg_3d >= 12 else 20 if chg_3d >= 7 else 0) + (30 if chg_5d >= 15 else 15 if chg_5d >= 10 else 0) + (25 if rsi >= 75 else 0)
            pa = assess_daily_price_action(sl[-20:])
            pa_flags = (pa.get("flags") or {}) if isinstance(pa, dict) else {}
            pa_metrics = (pa.get("metrics") or {}) if isinstance(pa, dict) else {}
            pa_adj = float(pa.get("risk_adjustment") or 0.0) if isinstance(pa, dict) else 0.0
            repeated_gap = int(pa_metrics.get("gap_up_fade_3d") or 0) >= 2
            price_fade = bool(pa_flags.get("upper_shadow_fade") or pa_flags.get("gap_up_fade") or pa_flags.get("wide_swing"))
            struct = compute_daily_structure_factors(sl[-65:])
            svals = (struct.get("values") or {}) if isinstance(struct, dict) else {}
            struct_fade = (svals.get("resistance_low_vol_stall") is True) or (svals.get("top_structure_state") == "structure_confirmed")
            is_hot = chg_3d >= 10.0 or chg_5d >= 15.0 or chase >= 70.0 or streak >= 3 or rsi >= 75.0
            fade_blocked = repeated_gap or (is_hot and (int(price_fade) + int(struct_fade)) >= 2)

            risk = 30.0
            if rsi >= 80:
                risk += 30.0
            elif rsi >= 70:
                risk += 15.0
            if chase >= 80:
                risk += 20.0
            elif chase >= 50:
                risk += 10.0
            if chg_3d >= 20:
                risk += 15.0
            elif chg_3d >= 12:
                risk += 8.0
            if streak >= 2:
                risk += 10.0
            if fade_blocked:
                risk += 18.0
            risk += min(15.0, pa_adj + (5.0 if struct_fade else 0.0))
            risk = _clamp(risk, 0.0, 100.0)

            day_map[code] = {
                "open": o,
                "close": c,
                "ma20": ma20,
                "below_ma20": c < ma20,
                "cannot_buy_open": cannot_buy_open,
                "cannot_sell_open": cannot_sell_open,
                "mom_20_5": mom_20_5,
                "neg_vol_20d": -vol_20d,
                "vol_ratio": vol_ratio,
                "risk_score": risk,
                "fade_blocked": fade_blocked,
            }

        # Compute cross-sectional M1.0 3-factor rank percentile
        codes = list(day_map.keys())
        n_c = len(codes)
        if n_c >= 20:
            for col in ("mom_20_5", "neg_vol_20d", "vol_ratio"):
                rk = _rank([day_map[c][col] for c in codes])
                for c, rv in zip(codes, rk):
                    day_map[c][f"z_{col}"] = 2.0 * ((rv - 0.5) / n_c) - 1.0
            for c in codes:
                day_map[c]["m1_3f"] = (
                    day_map[c]["z_mom_20_5"] + day_map[c]["z_neg_vol_20d"] + day_map[c]["z_vol_ratio"]
                ) / 3.0
            srk = _rank([day_map[c]["m1_3f"] for c in codes])
            for c, rv in zip(codes, srk):
                day_map[c]["rank_pct"] = 100.0 * (rv - 0.5) / n_c
            panel[d] = day_map

    valid_dates = sorted(panel.keys())
    return valid_dates, panel


def _simulate_portfolio(
    dates: list[str],
    panel: dict[str, dict[str, dict[str, Any]]],
    mode: str,
    round_trip_bps: float = 25.0,
    slots: int = 10,
) -> dict[str, Any]:
    """Daily mark-to-market portfolio simulation with strict T+1 open execution."""
    side_cost = (round_trip_bps / 2.0) / 10000.0
    cash = 1.0
    # holdings: code -> {"shares": float, "entry_day_idx": int}
    holdings: dict[str, dict[str, Any]] = {}
    pending_sells: set[str] = set()
    buy_trades = 0
    sell_trades = 0
    hold_days_list: list[int] = []
    equity_curve: list[float] = []

    for i, d in enumerate(dates):
        day_map = panel[d]

        # 1) Execute pending sells at today's open (unless one-word limit-down / zero-vol)
        for code in list(pending_sells):
            if code not in holdings:
                pending_sells.discard(code)
                continue
            info = day_map.get(code)
            if info is None or info["cannot_sell_open"]:
                continue  # Defer exit until next tradeable open
            proceeds = holdings[code]["shares"] * info["open"] * (1.0 - side_cost)
            cash += proceeds
            hold_days_list.append(i - holdings[code]["entry_day_idx"])
            del holdings[code]
            pending_sells.discard(code)
            sell_trades += 1

        # 2) Fill free slots at today's open using YESTERDAY's (T-1) signals!
        if i > 0:
            prev_map = panel[dates[i - 1]]
            free_slots = slots - len(holdings)
            if free_slots > 0 and cash > 1e-6:
                candidates = [
                    (code, info["m1_3f"])
                    for code, info in prev_map.items()
                    if code not in holdings
                    and not info["fade_blocked"]
                    and info["risk_score"] < 75.0
                ]
                candidates.sort(key=lambda x: x[1], reverse=True)
                target_alloc = cash / free_slots
                for code, _ in candidates:
                    if free_slots <= 0 or cash < 1e-6:
                        break
                    info_today = day_map.get(code)
                    if info_today is None or info_today["cannot_buy_open"]:
                        continue
                    spend = min(cash, target_alloc)
                    shares = (spend * (1.0 - side_cost)) / info_today["open"]
                    holdings[code] = {"shares": shares, "entry_day_idx": i}
                    cash -= spend
                    free_slots -= 1
                    buy_trades += 1

        # 3) Mark-to-market at today's close
        nav = cash
        for code, pos in holdings.items():
            info = day_map.get(code)
            if info is not None:
                pos["last_close"] = info["close"]
            nav += pos["shares"] * pos.get("last_close", 0.0)
        equity_curve.append(nav)

        # 4) After today's close, decide which holdings become "unsuitable" for tomorrow's open
        for code, pos in holdings.items():
            held_days = i - pos["entry_day_idx"]
            if held_days < 1:
                continue  # A-share T+1: cannot sell on same day bought (next open is already >= 1 day, keep >= 1 check clean)
            info = day_map.get(code)
            if info is None:
                continue
            should_sell = False
            if mode == "mech_3d":
                should_sell = held_days >= 3
            elif mode == "hold_rank50":
                should_sell = info["rank_pct"] < 50.0
            elif mode == "hold_risk_ma20":
                should_sell = info["fade_blocked"] or info["risk_score"] >= 75.0 or info["below_ma20"]
            elif mode == "hold_risk_or_rank50":
                should_sell = info["fade_blocked"] or info["risk_score"] >= 75.0 or info["rank_pct"] < 50.0
            elif mode == "hold_risk_or_rank30":
                should_sell = info["fade_blocked"] or info["risk_score"] >= 75.0 or info["rank_pct"] < 30.0
            if should_sell:
                pending_sells.add(code)

    # Metrics
    n_days = len(equity_curve)
    total_ret = equity_curve[-1] / equity_curve[0] - 1.0 if n_days >= 2 else 0.0
    ann_ret = (1.0 + total_ret) ** (242.0 / max(n_days, 1)) - 1.0 if (1.0 + total_ret) > 0 else -1.0
    peak = equity_curve[0]
    max_dd = 0.0
    for v in equity_curve:
        peak = max(peak, v)
        max_dd = min(max_dd, v / peak - 1.0)
    daily_rets = [equity_curve[k] / equity_curve[k - 1] - 1.0 for k in range(1, n_days)]
    mean_d = sum(daily_rets) / max(len(daily_rets), 1)
    std_d = math.sqrt(sum((r - mean_d) ** 2 for r in daily_rets) / max(len(daily_rets) - 1, 1))
    sharpe = (mean_d / std_d) * math.sqrt(242.0) if std_d > 1e-12 else 0.0
    ann_round_trips_per_slot = (sell_trades / slots) * (242.0 / max(n_days, 1))
    est_ann_cost_pct = ann_round_trips_per_slot * (round_trip_bps / 100.0)
    avg_hold = sum(hold_days_list) / len(hold_days_list) if hold_days_list else float(n_days)

    return {
        "days": n_days,
        "total_net_ret_pct": round(total_ret * 100.0, 2),
        "ann_net_ret_pct": round(ann_ret * 100.0, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "sharpe": round(sharpe, 2),
        "buy_trades": buy_trades,
        "sell_trades": sell_trades,
        "avg_hold_days": round(avg_hold, 1),
        "ann_rotations_per_slot": round(ann_round_trips_per_slot, 1),
        "est_ann_cost_pct": round(est_ann_cost_pct, 2),
    }


def _simulate_buy_hold_pool(dates: list[str], panel: dict[str, dict[str, dict[str, Any]]]) -> dict[str, Any]:
    """Equal-weight buy & hold benchmark across all stocks present on day 0."""
    first_map = panel[dates[0]]
    init_codes = list(first_map.keys())
    shares = {c: (1.0 / len(init_codes)) / first_map[c]["open"] for c in init_codes}
    last_p = {c: first_map[c]["close"] for c in init_codes}
    curve = []
    for d in dates:
        dm = panel[d]
        for c in init_codes:
            if c in dm:
                last_p[c] = dm[c]["close"]
        curve.append(sum(shares[c] * last_p[c] for c in init_codes))
    n = len(curve)
    tot = curve[-1] / curve[0] - 1.0
    ann = (1.0 + tot) ** (242.0 / max(n, 1)) - 1.0
    peak = curve[0]
    mdd = 0.0
    for v in curve:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1.0)
    return {
        "days": n,
        "total_net_ret_pct": round(tot * 100.0, 2),
        "ann_net_ret_pct": round(ann * 100.0, 2),
        "max_drawdown_pct": round(mdd * 100.0, 2),
    }


def main() -> None:
    series = _load_verified_qfq_series("/data/user/data/lumo_data.sqlite", limit_stocks=60)
    dates, panel = _precompute_daily_panel(series)
    dev_dates = dates[:-60]
    holdout_dates = dates[-60:]

    modes = [
        "mech_3d",
        "hold_rank50",
        "hold_risk_ma20",
        "hold_risk_or_rank50",
        "hold_risk_or_rank30",
    ]
    out = {
        "stock_count": len(series),
        "dev_range": [dev_dates[0], dev_dates[-1]],
        "holdout_range": [holdout_dates[0], holdout_dates[-1]],
        "dev_25bps": {
            "benchmark_60_buyhold": _simulate_buy_hold_pool(dev_dates, panel),
            **{m: _simulate_portfolio(dev_dates, panel, m, round_trip_bps=25.0) for m in modes},
        },
        "holdout_60d_25bps": {
            "benchmark_60_buyhold": _simulate_buy_hold_pool(holdout_dates, panel),
            **{m: _simulate_portfolio(holdout_dates, panel, m, round_trip_bps=25.0) for m in modes},
        },
        "dev_40bps_stress": {
            m: _simulate_portfolio(dev_dates, panel, m, round_trip_bps=40.0)
            for m in ("mech_3d", "hold_risk_or_rank30", "hold_risk_ma20")
        },
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
