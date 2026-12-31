"""Causal 51-stock ablation backtest for CYQ chip distribution features.

Evaluates 5d / 10d / 20d forward returns on verified BaoStock QFQ daily bars
(baostock-qfq-reconciled-v1) with strictly causal rolling windows and purged
non-overlapping cross-sectional Rank IC + quintile spreads + fade-filter impact.
"""
from __future__ import annotations

import json
import math
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.chip_distribution import compute_chip_distribution


def _rank(values: list[float]) -> list[float]:
    indexed = sorted(enumerate(values), key=lambda x: x[1])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_r
        i = j + 1
    return ranks


def _spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 10:
        return None
    rx = _rank(xs)
    ry = _rank(ys)
    mx = sum(rx) / len(rx)
    my = sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx <= 0 or dy <= 0:
        return None
    return num / (dx * dy)


def run_ablation(db_path: str = "/data/user/data/lumo_data.sqlite") -> dict:
    conn = sqlite3.connect(db_path, timeout=15.0)
    # Pick latest verified baostock-qfq-reconciled-v1 batch per code (up to 60 stocks)
    batch_rows = conn.execute("""
        SELECT code, batch_id
        FROM (
            SELECT code, batch_id,
                   ROW_NUMBER() OVER (PARTITION BY code ORDER BY received_at DESC, batch_id DESC) AS rn
            FROM ohlcv_observation_batch
            WHERE frequency='1d'
              AND adjustment_contract_status='known'
              AND provider_contract_version='baostock-qfq-reconciled-v1'
              AND row_count >= 400
        )
        WHERE rn = 1
        ORDER BY code
        LIMIT 60
    """).fetchall()

    series_by_code: dict[str, list[dict]] = {}
    for code, batch_id in batch_rows:
        rows = conn.execute(
            "SELECT ts, open, high, low, close, volume FROM ohlcv_observation_bar WHERE batch_id=? ORDER BY ts",
            (batch_id,),
        ).fetchall()
        if len(rows) >= 200:
            series_by_code[code] = [
                {"date": str(r[0])[:10], "open": float(r[1]), "high": float(r[2]),
                 "low": float(r[3]), "close": float(r[4]), "volume": float(r[5])}
                for r in rows
            ]
    conn.close()

    # Sample every 5 trading days (purged stride for 5d; every 10d for 10d; every 20d for 20d)
    by_date: dict[str, list[dict]] = defaultdict(list)
    for code, bars in series_by_code.items():
        n = len(bars)
        # Start from index 130 so 120-bar window + 5d shift are always full
        for idx in range(130, n - 20, 5):
            chip = compute_chip_distribution(bars[:idx + 1], window=120, bin_count=60)
            if not chip.get("available"):
                continue
            c0 = bars[idx]["close"]
            by_date[bars[idx]["date"]].append({
                "code": code,
                "profit_ratio": chip["profit_ratio_pct"],
                "peak_dev": chip["peak_deviation_pct"],
                "peak_shift_5d": chip["peak_shift_5d_pct"] if chip["peak_shift_5d_pct"] is not None else 0.0,
                "overhead_10": chip["overhead_10pct_ratio_pct"],
                "fade_risk": bool(chip["distribution_fade_risk"]),
                "regime": chip["regime"],
                "ret_5d": (bars[idx + 5]["close"] / c0 - 1.0) * 100.0,
                "ret_10d": (bars[idx + 10]["close"] / c0 - 1.0) * 100.0,
                "ret_20d": (bars[idx + 20]["close"] / c0 - 1.0) * 100.0,
            })

    dates = sorted(d for d, items in by_date.items() if len(items) >= 20)
    summary = {"stock_count": len(series_by_code), "sample_dates": len(dates), "horizons": {}}
    features = ("profit_ratio", "peak_dev", "peak_shift_5d", "overhead_10")

    for horizon, key, stride in (("5d", "ret_5d", 1), ("10d", "ret_10d", 2), ("20d", "ret_20d", 4)):
        h_dates = dates[::stride]
        feat_stats = {}
        for feat in features:
            ics = []
            spreads = []
            for d in h_dates:
                items = by_date[d]
                xs = [it[feat] for it in items]
                ys = [it[key] for it in items]
                ic = _spearman(xs, ys)
                if ic is not None:
                    ics.append(ic)
                ordered = sorted(items, key=lambda it: it[feat])
                k = max(1, len(ordered) // 5)
                low_mean = sum(it[key] for it in ordered[:k]) / k
                high_mean = sum(it[key] for it in ordered[-k:]) / k
                spreads.append(high_mean - low_mean)
            mean_ic = sum(ics) / len(ics) if ics else 0.0
            std_ic = math.sqrt(sum((x - mean_ic) ** 2 for x in ics) / max(1, len(ics) - 1)) if len(ics) > 1 else 0.0
            t_ic = mean_ic / (std_ic / math.sqrt(len(ics))) if std_ic > 0 and ics else 0.0
            mean_spread = sum(spreads) / len(spreads) if spreads else 0.0
            feat_stats[feat] = {
                "dates": len(ics),
                "mean_rank_ic": round(mean_ic, 4),
                "t_stat": round(t_ic, 2),
                "top_minus_bottom_pct": round(mean_spread, 3),
            }

        # Evaluate distribution_fade_risk filter & regime buckets
        all_rows = [it for d in h_dates for it in by_date[d]]
        fade_rows = [it for it in all_rows if it["fade_risk"]]
        non_fade_rows = [it for it in all_rows if not it["fade_risk"]]
        regime_buckets = defaultdict(list)
        for it in all_rows:
            regime_buckets[it["regime"]].append(it[key])

        summary["horizons"][horizon] = {
            "features": feat_stats,
            "fade_risk_filter": {
                "fade_n": len(fade_rows),
                "fade_avg_ret_pct": round(sum(it[key] for it in fade_rows) / len(fade_rows), 3) if fade_rows else None,
                "non_fade_n": len(non_fade_rows),
                "non_fade_avg_ret_pct": round(sum(it[key] for it in non_fade_rows) / len(non_fade_rows), 3) if non_fade_rows else None,
            },
            "regimes": {
                reg: {"n": len(vals), "avg_ret_pct": round(sum(vals) / len(vals), 3)}
                for reg, vals in sorted(regime_buckets.items())
            },
        }
    return summary


if __name__ == "__main__":
    print(json.dumps(run_ablation(), ensure_ascii=False, indent=2))
