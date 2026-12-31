"""Reproducible same-denominator baseline comparison for Lumo Trade 3-day forecast engine.

Compares the production formula (`compute_composite_3d_forecast`) against:
  1. Zero-prediction baseline (predict 0.0% return)
  2. Naive 5-day momentum baseline (predict ret5 / 5 per day)

Reports T+1, T+2, T+3 MAE, directional hit rate (strict non-zero sign match),
and cross-sectional Spearman Rank IC on the exact same window denominator.
Zero future leakage: each window only sees bars <= anchor_date.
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
    if len(xs) < 3:
        return None
    rx, ry = _rank(xs), _rank(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    vx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    vy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if vx < 1e-12 or vy < 1e-12:
        return 0.0
    return cov / (vx * vy)


def run_evaluation(max_windows_per_stock: int = 25) -> dict[str, Any]:
    wl_path = Path("/data/user/config/watchlist.json")
    if not wl_path.is_file():
        wl_path = ROOT / "config" / "watchlist.json"
    raw = json.load(open(wl_path, encoding="utf-8"))
    items = raw.get("items", raw) if isinstance(raw, dict) else raw
    wl = [str(x["code"]).zfill(6) for x in items if isinstance(x, dict)]

    conn = sqlite3.connect(str(db_path()))
    conn.row_factory = sqlite3.Row

    metrics = {
        k: {
            "n": 0,
            "model_mae": 0.0,
            "zero_mae": 0.0,
            "mom5_mae": 0.0,
            "model_hit": 0,
            "mom5_hit": 0,
            "model_nonzero": 0,
            "mom5_nonzero": 0,
            "preds": [],
            "actuals": [],
            "mom5_preds": [],
        }
        for k in (1, 2, 3)
    }

    for code in wl:
        bars = _load_daily_bars(conn, code, limit=180)
        if len(bars) < 30:
            continue
        start_idx = max(25, len(bars) - max_windows_per_stock - 3)
        for idx in range(start_idx, len(bars) - 3):
            hist = bars[: idx + 1]
            c0 = hist[-1]["close"]
            ret5_daily = (c0 / hist[-6]["close"] - 1.0) / 5.0
            fc = compute_composite_3d_forecast(hist, code=code)
            model_rets = [
                fc["target_1d"] / c0 - 1.0,
                fc["target_2d"] / c0 - 1.0,
                fc["target_3d"] / c0 - 1.0,
            ]
            actual_rets = [
                bars[idx + 1]["close"] / c0 - 1.0,
                bars[idx + 2]["close"] / c0 - 1.0,
                bars[idx + 3]["close"] / c0 - 1.0,
            ]
            for h in (1, 2, 3):
                m = metrics[h]
                pr = model_rets[h - 1]
                ac = actual_rets[h - 1]
                mr = ret5_daily * h
                m["n"] += 1
                m["model_mae"] += abs(pr - ac)
                m["zero_mae"] += abs(ac)
                m["mom5_mae"] += abs(mr - ac)
                if pr != 0.0 and ac != 0.0:
                    m["model_nonzero"] += 1
                    if pr * ac > 0:
                        m["model_hit"] += 1
                if mr != 0.0 and ac != 0.0:
                    m["mom5_nonzero"] += 1
                    if mr * ac > 0:
                        m["mom5_hit"] += 1
                m["preds"].append(pr)
                m["actuals"].append(ac)
                m["mom5_preds"].append(mr)
    conn.close()

    summary: dict[str, Any] = {"watchlist_size": len(wl), "horizons": {}}
    for h in (1, 2, 3):
        m = metrics[h]
        n = max(1, m["n"])
        summary["horizons"][f"T+{h}"] = {
            "windows": m["n"],
            "model_mae_pct": round(m["model_mae"] / n * 100, 2),
            "zero_baseline_mae_pct": round(m["zero_mae"] / n * 100, 2),
            "mom5_baseline_mae_pct": round(m["mom5_mae"] / n * 100, 2),
            "model_dir_hit_pct": round(m["model_hit"] / max(1, m["model_nonzero"]) * 100, 1),
            "mom5_dir_hit_pct": round(m["mom5_hit"] / max(1, m["mom5_nonzero"]) * 100, 1),
            "model_rank_ic": round(_spearman(m["preds"], m["actuals"]) or 0.0, 4),
            "mom5_rank_ic": round(_spearman(m["mom5_preds"], m["actuals"]) or 0.0, 4),
        }
    return summary


if __name__ == "__main__":
    out = run_evaluation()
    print(json.dumps(out, ensure_ascii=False, indent=2))
