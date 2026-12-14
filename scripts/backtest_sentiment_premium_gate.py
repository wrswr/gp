"""Causal offline ablation for Sentiment Premium & Market Regime timing gates on M1.0 (3-factor).

Tests on verified BaoStock QFQ daily bars (60 stocks, ~486 trading days, non-overlapping
3-day execution stride O_{t+1} -> C_{t+3}, Mode A & Mode B limit rules, 25bps & 40bps):
  1. Per-regime breakdown: bull / neutral / bear (MA20 breadth + 5d equal-weight return)
  2. Yesterday-strong-stock (>= +5% on T-1) today-open & today-close sentiment premium
  3. Portfolio-level comparison (cash days = 0% return, never dropped) across `dev` vs `holdout_60d`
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

from scripts.run_v2_empirical_experiments import (
    _load_verified_qfq_series,
    _mean,
    _rank,
    _simulate_trade_3d,
)


def run_sentiment_premium_ablation(db_path: str = "/data/user/data/lumo_data.sqlite") -> dict[str, Any]:
    series = _load_verified_qfq_series(db_path, limit_stocks=60)
    code_date_idx = {
        code: {b["date"]: idx for idx, b in enumerate(bars)}
        for code, bars in series.items()
    }
    date_counts: dict[str, int] = defaultdict(int)
    for bars in series.values():
        for idx in range(25, len(bars) - 5):
            date_counts[bars[idx]["date"]] += 1

    all_dates = sorted(d for d, cnt in date_counts.items() if cnt >= 40)
    holdout_start = all_dates[-65] if len(all_dates) >= 70 else all_dates[-1]

    # Non-overlapping 3-day trading stride
    signal_dates = all_dates[::3]

    day_records: list[dict[str, Any]] = []
    for d in signal_dates:
        cross = []
        strong_open_prems: list[float] = []
        strong_close_prems: list[float] = []
        above_ma20 = 0
        ret_5d_list: list[float] = []

        for code, bars in series.items():
            idx = code_date_idx[code].get(d)
            if idx is None or idx < 22 or idx + 4 >= len(bars):
                continue

            # Yesterday strong-stock (>= +5% on T-1) today open/close sentiment premium (strictly <= T)
            prev_ret = bars[idx - 1]["close"] / bars[idx - 2]["close"] - 1.0
            if prev_ret >= 0.05:
                strong_open_prems.append(bars[idx]["open"] / bars[idx - 1]["close"] - 1.0)
                strong_close_prems.append(bars[idx]["close"] / bars[idx - 1]["close"] - 1.0)

            sl = bars[: idx + 1]
            closes = [b["close"] for b in sl]
            vols = [b["volume"] for b in sl]
            c = closes[-1]
            ma20 = sum(closes[-20:]) / 20.0
            if c > ma20:
                above_ma20 += 1
            ret_5d = c / closes[-6] - 1.0
            ret_5d_list.append(ret_5d)

            tr_a = _simulate_trade_3d(bars, idx, conservative_limit=False)
            if tr_a is None or not tr_a["filled"]:
                continue

            mom_20_5 = closes[-6] / closes[-21] - 1.0
            rets_20 = [closes[k] / closes[k - 1] - 1.0 for k in range(len(closes) - 20, len(closes))]
            m_r = sum(rets_20) / 20.0
            vol_20d = math.sqrt(sum((r - m_r) ** 2 for r in rets_20) / 19.0)
            vol_ratio = (sum(vols[-5:]) / 5.0) / max(sum(vols[-20:]) / 20.0, 1e-6)

            cross.append({
                "code": code,
                "mom_20_5": mom_20_5,
                "neg_vol_20d": -vol_20d,
                "vol_ratio": vol_ratio,
                **tr_a,
            })

        if len(cross) < 20:
            continue

        n_c = len(cross)
        breadth_pct = 100.0 * above_ma20 / max(len(ret_5d_list), 1)
        pool_ret_5d = _mean(ret_5d_list) or 0.0
        if breadth_pct >= 60.0 and pool_ret_5d >= 0.005:
            regime = "bull"
        elif breadth_pct <= 40.0 and pool_ret_5d <= -0.005:
            regime = "bear"
        else:
            regime = "neutral"

        for col in ("mom_20_5", "neg_vol_20d", "vol_ratio"):
            rk = _rank([r[col] for r in cross])
            for r, rv in zip(cross, rk):
                r[f"z_{col}"] = 2.0 * ((rv - 0.5) / n_c) - 1.0
        for r in cross:
            r["m1_3f"] = (r["z_mom_20_5"] + r["z_neg_vol_20d"] + r["z_vol_ratio"]) / 3.0

        top10 = sorted(cross, key=lambda r: r["m1_3f"], reverse=True)[:10]
        pool_y2 = _mean([r["y2_gross"] for r in cross]) or 0.0
        top10_y2 = _mean([r["y2_gross"] for r in top10]) or 0.0
        top10_y3_25 = _mean([r["y3_25bps"] for r in top10]) or 0.0
        top10_y3_40 = _mean([r["y3_40bps"] for r in top10]) or 0.0
        top10_mae = _mean([r["mae"] for r in top10]) or 0.0

        open_prem = _mean(strong_open_prems) if len(strong_open_prems) >= 1 else None
        close_prem = _mean(strong_close_prems) if len(strong_close_prems) >= 1 else None

        day_records.append({
            "date": d,
            "split": "holdout_60d" if d >= holdout_start else "dev",
            "regime": regime,
            "breadth_pct": round(breadth_pct, 1),
            "pool_ret_5d": pool_ret_5d,
            "strong_count": len(strong_open_prems),
            "strong_open_prem": open_prem,
            "strong_close_prem": close_prem,
            "pool_y2": pool_y2,
            "top10_y2": top10_y2,
            "top10_y3_25": top10_y3_25,
            "top10_y3_40": top10_y3_40,
            "top10_excess": top10_y2 - pool_y2,
            "top10_mae": top10_mae,
        })

    def _eval_strategy(days: list[dict[str, Any]], predicate) -> dict[str, Any]:
        if not days:
            return {"total_days": 0}
        active = [d for d in days if predicate(d)]
        # Portfolio-level equity curve (cash days = 0.0 return, never dropped)
        eq = 1.0
        peak = 1.0
        max_dd = 0.0
        port_rets = []
        for d in days:
            r = d["top10_y3_25"] if predicate(d) else 0.0
            port_rets.append(r)
            eq *= (1.0 + r)
            peak = max(peak, eq)
            max_dd = min(max_dd, eq / peak - 1.0)

        active_y2 = _mean([d["top10_y2"] for d in active]) if active else None
        active_y3_25 = _mean([d["top10_y3_25"] for d in active]) if active else None
        active_y3_40 = _mean([d["top10_y3_40"] for d in active]) if active else None
        active_ex = _mean([d["top10_excess"] for d in active]) if active else None
        active_mae = _mean([d["top10_mae"] for d in active]) if active else None
        win_rate = (sum(1 for d in active if d["top10_y3_25"] > 0) / len(active)) if active else None

        return {
            "total_days": len(days),
            "active_days": len(active),
            "exposure_pct": round(100.0 * len(active) / len(days), 1),
            "active_mean_y2_pct": round(active_y2 * 100.0, 3) if active_y2 is not None else None,
            "active_mean_y3_25bps_pct": round(active_y3_25 * 100.0, 3) if active_y3_25 is not None else None,
            "active_mean_y3_40bps_pct": round(active_y3_40 * 100.0, 3) if active_y3_40 is not None else None,
            "break_even_bps": round(active_y2 * 10000.0, 1) if active_y2 is not None else None,
            "active_pool_excess_pct": round(active_ex * 100.0, 3) if active_ex is not None else None,
            "active_win_rate_pct": round(win_rate * 100.0, 1) if win_rate is not None else None,
            "active_mean_mae_pct": round(active_mae * 100.0, 3) if active_mae is not None else None,
            "cum_net_25bps_pct": round((eq - 1.0) * 100.0, 2),
            "max_drawdown_pct": round(max_dd * 100.0, 2),
        }

    def _summarize_split(days: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "by_regime": {
                reg: _eval_strategy([d for d in days if d["regime"] == reg], lambda _: True)
                for reg in ("bull", "neutral", "bear")
            },
            "strategies": {
                "0_always_on_M1_3f": _eval_strategy(days, lambda _: True),
                "1_skip_bear_regime": _eval_strategy(days, lambda d: d["regime"] != "bear"),
                "2_breadth_ge_50": _eval_strategy(days, lambda d: d["breadth_pct"] >= 50.0),
                "3_strong_open_prem_pos": _eval_strategy(
                    days, lambda d: d["strong_open_prem"] is not None and d["strong_open_prem"] > 0.0
                ),
                "4_strong_close_prem_pos": _eval_strategy(
                    days, lambda d: d["strong_close_prem"] is not None and d["strong_close_prem"] > 0.0
                ),
                "5_contrarian_buy_bear_or_neg_prem": _eval_strategy(
                    days, lambda d: d["regime"] == "bear" or (d["strong_close_prem"] is not None and d["strong_close_prem"] < 0.0)
                ),
            },
        }

    return {
        "stock_count": len(series),
        "total_non_overlapping_dates": len(day_records),
        "holdout_start_date": holdout_start,
        "dev": _summarize_split([d for d in day_records if d["split"] == "dev"]),
        "holdout_60d": _summarize_split([d for d in day_records if d["split"] == "holdout_60d"]),
    }


if __name__ == "__main__":
    print(json.dumps(run_sentiment_premium_ablation(), ensure_ascii=False, indent=2))
