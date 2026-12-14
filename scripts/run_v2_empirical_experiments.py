"""Lumo Trade v2.0 Empirical Ablation & Model Comparison Suite.

Runs 3 strictly causal, PIT-safe offline experiments on verified local QFQ daily bars
(baostock-qfq-reconciled-v1) without mutating any production database:
  - Exp 2: Risk score band monotonicity + Fade deduplication (old vs deduped)
  - Exp 3: Old CYQ vs Mass-Conserving CYQ on 3-day execution returns (O_{t+1} -> C_{t+3})
  - Exp 1: B0 vs M1.0 (3-factor & 6-factor) vs Kronos-mini (10-sample) on 30 frozen dates

All experiments report dev vs holdout_60d (last 60 trading days strictly untouched),
Mode A (one-word limit) vs Mode B (open/close limit) execution sensitivity,
25bps / 40bps net returns, BreakEvenCost, pool-excess return, and MAE/MFE.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.chip_distribution import compute_chip_distribution as compute_cyq_old
from analysis.factors.daily_structure import compute_daily_structure_factors
from analysis.price_action_assessment import assess_daily_price_action


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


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


def compute_cyq_conserving(
    bars: list[dict[str, Any]],
    window: int = 120,
    bin_count: int = 60,
) -> dict[str, Any]:
    """Mass-conserving CYQ: P_t(p) = (1 - d_t) * P_{t-1}(p) + d_t * Q_t(p), sum(P_t) = 1."""
    clean = [
        (float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), max(0.0, float(b["volume"])))
        for b in bars[-window:]
        if float(b["close"]) > 0 and float(b["high"]) >= float(b["low"]) > 0
    ]
    if len(clean) < 15:
        return {"available": False}

    def _run_slice(sl: list[tuple[float, float, float, float, float]]) -> dict[str, float] | None:
        c_min = min(b[2] for b in sl)
        c_max = max(b[1] for b in sl)
        span = max(c_max - c_min, 0.01)
        step = span / bin_count
        pos_vols = [b[4] for b in sl if b[4] > 0]
        if not pos_vols:
            return None
        avg_vol = sum(pos_vols) / len(pos_vols)
        dist = [0.0] * bin_count
        initialized = False

        for open_p, high, low, close, vol in sl:
            if vol <= 0:
                # Zero-volume day: no decay, no injection
                continue
            lo_idx = int(_clamp((low - c_min) / step, 0, bin_count - 1))
            hi_idx = int(_clamp((high - c_min) / step, 0, bin_count - 1))
            typical = (open_p + high + low + close) / 4.0
            mid_idx = int(_clamp((typical - c_min) / step, lo_idx, hi_idx))

            q = [0.0] * bin_count
            if lo_idx == hi_idx:
                q[lo_idx] = 1.0
            else:
                w_sum = 0.0
                weights = []
                for k in range(lo_idx, hi_idx + 1):
                    if k <= mid_idx:
                        w = (k - lo_idx + 1) / max(1, mid_idx - lo_idx + 1)
                    else:
                        w = (hi_idx - k + 1) / max(1, hi_idx - mid_idx + 1)
                    weights.append(w)
                    w_sum += w
                inv = 1.0 / max(w_sum, 1e-12)
                for off, w in enumerate(weights):
                    q[lo_idx + off] = w * inv

            if not initialized:
                dist = q
                initialized = True
            else:
                decay = _clamp(vol / max(avg_vol * 20.0, 1e-6), 0.015, 0.25)
                keep = 1.0 - decay
                for k in range(bin_count):
                    dist[k] = keep * dist[k] + decay * q[k]

        total = sum(dist)
        if total <= 0:
            return None
        latest_close = sl[-1][3]
        profit = 0.0
        max_val = -1.0
        peak_idx = 0
        for k in range(bin_count):
            center = c_min + (k + 0.5) * step
            val = dist[k] / total
            if center <= latest_close:
                profit += val
            if val > max_val:
                max_val = val
                peak_idx = k
        peak_price = c_min + (peak_idx + 0.5) * step
        return {"profit_ratio": profit, "peak_price": peak_price, "total_mass": total}

    cur = _run_slice(clean)
    if cur is None:
        return {"available": False}
    prev = _run_slice(clean[:-5]) if len(clean) >= 20 else None
    peak_shift_5d = None
    if prev and prev["peak_price"] > 0:
        peak_shift_5d = (cur["peak_price"] - prev["peak_price"]) / prev["peak_price"]
    fade_risk = bool(
        cur["profit_ratio"] >= 0.85
        and peak_shift_5d is not None
        and peak_shift_5d >= 0.05
    )
    return {
        "available": True,
        "profit_ratio": cur["profit_ratio"],
        "peak_price": cur["peak_price"],
        "peak_shift_5d": peak_shift_5d,
        "distribution_fade_risk": fade_risk,
    }


def _compute_rsi14(closes: list[float]) -> float:
    if len(closes) < 15:
        return 50.0
    gains = []
    losses = []
    for i in range(len(closes) - 14, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(0.0, d))
        losses.append(max(0.0, -d))
    ag = sum(gains) / 14.0
    al = sum(losses) / 14.0
    if al <= 1e-12:
        return 100.0 if ag > 0 else 50.0
    rs = ag / al
    return 100.0 - 100.0 / (1.0 + rs)


def _simulate_trade_3d(
    bars: list[dict[str, Any]],
    t_idx: int,
    conservative_limit: bool = False,
) -> dict[str, Any] | None:
    """Simulate T close signal -> T+1 open buy -> T+3 close sell (defer if limit-down/suspended)."""
    n = len(bars)
    if t_idx + 3 >= n:
        return None
    t_bar = bars[t_idx]
    entry_bar = bars[t_idx + 1]
    prev_close = t_bar["close"]
    if prev_close <= 0 or entry_bar["open"] <= 0:
        return None

    # Check buy fill on T+1
    if entry_bar["volume"] <= 0:
        return {"filled": False, "skip_reason": "entry_zero_volume"}
    open_ret = entry_bar["open"] / prev_close - 1.0
    is_one_word = abs(entry_bar["high"] - entry_bar["low"]) <= max(1e-4 * entry_bar["close"], 1e-6)
    if is_one_word and open_ret >= 0.095:
        return {"filled": False, "skip_reason": "entry_one_word_limit_up"}
    if conservative_limit and open_ret >= 0.095:
        return {"filled": False, "skip_reason": "entry_open_limit_up"}

    entry_price = entry_bar["open"]

    # Check exit on T+3 (or defer if limit-down / zero-volume, NEVER drop!)
    exit_idx = t_idx + 3
    exit_delay = 0
    while exit_idx < n:
        eb = bars[exit_idx]
        eb_prev = bars[exit_idx - 1]["close"]
        eb_ret = (eb["close"] / eb_prev - 1.0) if eb_prev > 0 else 0.0
        eb_one_word = abs(eb["high"] - eb["low"]) <= max(1e-4 * eb["close"], 1e-6)
        cannot_sell = (
            eb["volume"] <= 0
            or (eb_one_word and eb_ret <= -0.095)
            or (conservative_limit and eb_ret <= -0.095)
        )
        if not cannot_sell:
            break
        exit_idx += 1
        exit_delay += 1

    if exit_idx >= n:
        return None  # Still unresolved at end of dataset

    exit_price = bars[exit_idx]["close"]
    y1_close_3d = bars[t_idx + 3]["close"] / prev_close - 1.0
    y2_gross = exit_price / entry_price - 1.0
    lows = [bars[k]["low"] for k in range(t_idx + 1, exit_idx + 1)]
    highs = [bars[k]["high"] for k in range(t_idx + 1, exit_idx + 1)]
    mae = min(lows) / entry_price - 1.0
    mfe = max(highs) / entry_price - 1.0

    return {
        "filled": True,
        "y1_close_3d": y1_close_3d,
        "y2_gross": y2_gross,
        "y3_25bps": y2_gross - 0.0025,
        "y3_40bps": y2_gross - 0.0040,
        "mae": mae,
        "mfe": mfe,
        "exit_delay_days": exit_delay,
    }


def _load_verified_qfq_series(db_path: str, limit_stocks: int = 60) -> dict[str, list[dict[str, Any]]]:
    conn = sqlite3.connect(db_path)
    batch_rows = conn.execute(
        """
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
        LIMIT ?
        """,
        (limit_stocks,),
    ).fetchall()

    series_by_code: dict[str, list[dict[str, Any]]] = {}
    for code, batch_id in batch_rows:
        rows = conn.execute(
            "SELECT ts, open, high, low, close, volume FROM ohlcv_observation_bar WHERE batch_id=? ORDER BY ts",
            (batch_id,),
        ).fetchall()
        if len(rows) >= 260:
            series_by_code[code] = [
                {
                    "date": str(r[0])[:10],
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "volume": float(r[5]),
                }
                for r in rows
            ]
    conn.close()
    return series_by_code


def _summarize_trades(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"n": 0}
    y2 = [r["y2_gross"] for r in rows]
    y3_25 = [r["y3_25bps"] for r in rows]
    y3_40 = [r["y3_40bps"] for r in rows]
    ex = [r["pool_excess"] for r in rows if r.get("pool_excess") is not None]
    maes = [r["mae"] for r in rows]
    down_prob = sum(1 for v in y2 if v < 0) / len(y2)
    mean_y2 = _mean(y2) or 0.0
    return {
        "n": len(rows),
        "mean_y2_pct": round(mean_y2 * 100.0, 3),
        "mean_y3_25bps_pct": round((_mean(y3_25) or 0.0) * 100.0, 3),
        "mean_y3_40bps_pct": round((_mean(y3_40) or 0.0) * 100.0, 3),
        "break_even_bps": round(mean_y2 * 10000.0, 1),
        "pool_excess_pct": round((_mean(ex) or 0.0) * 100.0, 3) if ex else None,
        "down_prob_pct": round(down_prob * 100.0, 2),
        "mean_mae_pct": round((_mean(maes) or 0.0) * 100.0, 3),
        "delayed_exits": sum(1 for r in rows if r.get("exit_delay_days", 0) > 0),
    }


def run_exp2_and_exp3(series_by_code: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Exp 2 (Risk bands + Fade dedup) and Exp 3 (Old vs Conserving CYQ on 3d exec returns)."""
    all_dates = sorted({b["date"] for bars in series_by_code.values() for b in bars})
    # Reserve last 60 trading days (minus 5 tail bars for maturity) as strict holdout
    # Holdout start date = all_dates[-65]
    holdout_start = all_dates[-65] if len(all_dates) >= 70 else all_dates[-1]

    records_a: list[dict[str, Any]] = []
    records_b: list[dict[str, Any]] = []
    skipped_a = defaultdict(int)
    skipped_b = defaultdict(int)

    for code, bars in series_by_code.items():
        n = len(bars)
        # Stride 3 trading days so 3-day execution labels are non-overlapping
        for t in range(130, n - 5, 3):
            tr_a = _simulate_trade_3d(bars, t, conservative_limit=False)
            tr_b = _simulate_trade_3d(bars, t, conservative_limit=True)
            if tr_a is None:
                continue
            if not tr_a["filled"]:
                skipped_a[tr_a["skip_reason"]] += 1
                continue
            if tr_b is not None and not tr_b["filled"]:
                skipped_b[tr_b["skip_reason"]] += 1

            sl = bars[: t + 1]
            closes = [b["close"] for b in sl]
            vols = [b["volume"] for b in sl]
            c = closes[-1]
            chg_3d = (c / closes[-4] - 1.0) * 100.0
            chg_5d = (c / closes[-6] - 1.0) * 100.0
            rsi = _compute_rsi14(closes)

            streak = 0
            for k in range(len(closes) - 1, 0, -1):
                if closes[k] > closes[k - 1]:
                    streak += 1
                else:
                    break

            # Approximate chase score from 3d/5d/RSI
            chase = 0.0
            if chg_3d >= 12:
                chase += 40
            elif chg_3d >= 7:
                chase += 20
            if chg_5d >= 15:
                chase += 30
            elif chg_5d >= 10:
                chase += 15
            if rsi >= 75:
                chase += 25

            # Volume ratio 5/20 and 20
            v5 = sum(vols[-5:]) / 5.0
            v20 = sum(vols[-20:]) / 20.0
            vol_ratio_5_20 = v5 / max(v20, 1e-6)
            vol_ratio_20 = vols[-1] / max(sum(vols[-20:-1]) / 19.0, 1e-6)
            low_vol_stall_vol = (vol_ratio_20 < 0.85 and -1.0 <= (c / closes[-2] - 1.0) * 100.0 <= 2.5 and chg_5d >= 5.0)

            pa = assess_daily_price_action(sl[-20:])
            pa_flags = (pa.get("flags") or {}) if isinstance(pa, dict) else {}
            pa_metrics = (pa.get("metrics") or {}) if isinstance(pa, dict) else {}
            pa_adj = float(pa.get("risk_adjustment") or 0.0) if isinstance(pa, dict) else 0.0

            struct = compute_daily_structure_factors(sl[-65:])
            svals = struct.get("values") if isinstance(struct, dict) else {}
            resist_stall = svals.get("resistance_low_vol_stall") is True
            top_confirm = svals.get("top_structure_state") == "structure_confirmed"

            cyq_old = compute_cyq_old(sl[-125:])
            cyq_new = compute_cyq_conserving(sl[-125:])

            # Build short heat old vs deduped
            is_hot = (
                chg_3d >= 10.0
                or chg_5d >= 15.0
                or chase >= 70.0
                or streak >= 3
                or rsi >= 75.0
            )
            repeated_gap = int(pa_metrics.get("gap_up_fade_3d") or 0) >= 2
            price_fade = bool(
                pa_flags.get("upper_shadow_fade")
                or pa_flags.get("gap_up_fade")
                or pa_flags.get("wide_swing")
            )
            vol_fade = low_vol_stall_vol
            struct_fade = resist_stall or top_confirm
            chip_old_fade = bool(cyq_old.get("distribution_fade_risk"))
            chip_new_fade = bool(cyq_new.get("distribution_fade_risk"))

            old_groups = sum([price_fade, vol_fade, struct_fade, chip_old_fade])
            # Deduped: if vol_fade (缩量滞涨) AND resist_stall (前高缩量滞涨) both fire without top_confirm, count as 1
            dedup_struct_fade = top_confirm or (resist_stall and not vol_fade)
            dedup_groups = sum([price_fade, vol_fade, dedup_struct_fade, chip_old_fade])

            old_fade_block = repeated_gap or (is_hot and old_groups >= 2)
            dedup_fade_block = repeated_gap or (is_hot and dedup_groups >= 2)

            # Production rule risk score (0~100)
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
            if old_fade_block:
                risk += 18.0
            risk += min(15.0, pa_adj + (8.0 if chip_old_fade else 0.0) + (5.0 if struct_fade else 0.0))
            risk = _clamp(risk, 0.0, 100.0)

            split = "holdout_60d" if bars[t]["date"] >= holdout_start else "dev"
            base_rec = {
                "code": code,
                "date": bars[t]["date"],
                "split": split,
                "risk_score": risk,
                "old_fade_block": old_fade_block,
                "dedup_fade_block": dedup_fade_block,
                "cyq_old_fade": chip_old_fade,
                "cyq_new_fade": chip_new_fade,
                "cyq_old_profit": cyq_old.get("profit_ratio"),
                "cyq_new_profit": cyq_new.get("profit_ratio"),
                **tr_a,
            }
            records_a.append(base_rec)
            if tr_b is not None and tr_b["filled"]:
                records_b.append({**base_rec, **tr_b})

    # Attach same-day equal-weight pool excess return
    for dataset in (records_a, records_b):
        by_dt: dict[str, list[float]] = defaultdict(list)
        for r in dataset:
            by_dt[r["date"]].append(r["y2_gross"])
        dt_mean = {d: sum(v) / len(v) for d, v in by_dt.items() if v}
        for r in dataset:
            r["pool_excess"] = r["y2_gross"] - dt_mean[r["date"]]

    def _analyze_split(rows: list[dict[str, Any]]) -> dict[str, Any]:
        bands = {
            "<40 (低)": [r for r in rows if r["risk_score"] < 40],
            "40-54 (中低)": [r for r in rows if 40 <= r["risk_score"] < 55],
            "55-64 (中高)": [r for r in rows if 55 <= r["risk_score"] < 65],
            "65-79 (高)": [r for r in rows if 65 <= r["risk_score"] < 80],
            ">=80 (极高)": [r for r in rows if r["risk_score"] >= 80],
        }
        return {
            "all": _summarize_trades(rows),
            "risk_bands": {k: _summarize_trades(v) for k, v in bands.items()},
            "fade": {
                "old_blocked": _summarize_trades([r for r in rows if r["old_fade_block"]]),
                "dedup_blocked": _summarize_trades([r for r in rows if r["dedup_fade_block"]]),
                "rescued_by_dedup": _summarize_trades([r for r in rows if r["old_fade_block"] and not r["dedup_fade_block"]]),
                "old_kept": _summarize_trades([r for r in rows if not r["old_fade_block"]]),
                "dedup_kept": _summarize_trades([r for r in rows if not r["dedup_fade_block"]]),
            },
            "cyq_3d": {
                "old_cyq_fade_triggered": _summarize_trades([r for r in rows if r["cyq_old_fade"]]),
                "conserving_cyq_fade_triggered": _summarize_trades([r for r in rows if r["cyq_new_fade"]]),
                "not_triggered_conserving": _summarize_trades([r for r in rows if not r["cyq_new_fade"]]),
            },
        }

    return {
        "holdout_start_date": holdout_start,
        "skipped_mode_a": dict(skipped_a),
        "skipped_mode_b": dict(skipped_b),
        "mode_a": {
            "dev": _analyze_split([r for r in records_a if r["split"] == "dev"]),
            "holdout_60d": _analyze_split([r for r in records_a if r["split"] == "holdout_60d"]),
        },
        "mode_b_conservative_all": _analyze_split(records_b),
    }


def run_exp1_models(
    series_by_code: dict[str, list[dict[str, Any]]],
    with_kronos: bool = False,
    kronos_dates: int = 30,
) -> dict[str, Any]:
    """Exp 1: B0 vs M1.0 (3f & 6f) vs Kronos-mini (10-sample) on frozen non-overlapping dates."""
    # Common dates with >= 245 bars of history for most stocks
    date_counts: dict[str, int] = defaultdict(int)
    code_date_idx: dict[str, dict[str, int]] = {}
    for code, bars in series_by_code.items():
        dmap = {b["date"]: idx for idx, b in enumerate(bars)}
        code_date_idx[code] = dmap
        for idx in range(245, len(bars) - 5):
            date_counts[bars[idx]["date"]] += 1

    eligible_dates = sorted(d for d, cnt in date_counts.items() if cnt >= min(20, max(10, len(series_by_code) - 5)))
    if len(eligible_dates) < 35:
        return {"error": f"insufficient_eligible_dates:{len(eligible_dates)}"}

    n_recent = max(4, kronos_dates // 3)
    n_hist = max(6, kronos_dates - n_recent)
    recent_pool = eligible_dates[-(n_recent * 3 + 5):]
    recent_dates = recent_pool[::3][-n_recent:]
    hist_pool = [d for d in eligible_dates if d < recent_dates[0]]
    if len(hist_pool) >= n_hist:
        step = max(3, len(hist_pool) // n_hist)
        hist_dates = hist_pool[::step][:n_hist]
    else:
        hist_dates = hist_pool[::3]
    frozen_dates = sorted(set(hist_dates + recent_dates))

    # Optional Kronos loader (direct, zero webui overhead)
    kronos_predictor = None
    if with_kronos:
        from model import Kronos, KronosTokenizer, KronosPredictor
        tok = KronosTokenizer.from_pretrained("/data/user/models/c6-pinned/Kronos-Tokenizer-2k")
        mod = Kronos.from_pretrained("/data/user/models/c6-pinned/Kronos-mini")
        kronos_predictor = KronosPredictor(mod, tok, device="cpu", max_context=512)

    t0 = time.perf_counter()
    day_results: list[dict[str, Any]] = []

    for d_i, d in enumerate(frozen_dates):
        bucket = "recent" if d in recent_dates else "hist"
        cross_rows = []
        k_items = []
        for code, bars in series_by_code.items():
            idx = code_date_idx[code].get(d)
            if idx is None or idx < 245 or idx + 4 >= len(bars):
                continue
            tr_a = _simulate_trade_3d(bars, idx, conservative_limit=False)
            if tr_a is None or not tr_a["filled"]:
                continue
            sl = bars[: idx + 1]
            closes = [b["close"] for b in sl]
            vols = [b["volume"] for b in sl]
            c = closes[-1]
            mom_20_5 = closes[-6] / closes[-21] - 1.0
            ret_5d = c / closes[-6] - 1.0
            ma20 = sum(closes[-20:]) / 20.0
            ma20_dist = c / ma20 - 1.0
            rets_20 = [closes[k] / closes[k - 1] - 1.0 for k in range(len(closes) - 20, len(closes))]
            m_r = sum(rets_20) / 20.0
            vol_20d = math.sqrt(sum((r - m_r) ** 2 for r in rets_20) / 19.0)
            vol_ratio = (sum(vols[-5:]) / 5.0) / max(sum(vols[-20:]) / 20.0, 1e-6)
            hi20 = max(b["high"] for b in sl[-20:])
            lo20 = min(b["low"] for b in sl[-20:])
            close_pos_20d = (c - lo20) / max(hi20 - lo20, 1e-6)

            row = {
                "code": code,
                "date": d,
                "bucket": bucket,
                "mom_20_5": mom_20_5,
                "ret_5d": ret_5d,
                "ma20_dist": ma20_dist,
                "neg_vol_20d": -vol_20d,
                "vol_ratio": vol_ratio,
                "close_pos_20d": close_pos_20d,
                **tr_a,
            }
            cross_rows.append(row)
            if kronos_predictor is not None:
                k_items.append((len(cross_rows) - 1, code, sl[-240:]))

        if kronos_predictor is not None and k_items:
            import pandas as pd
            import torch
            for k_i, (r_idx, code, bars_240) in enumerate(k_items):
                seed = int(hashlib.sha256(f"kronos-exp1:{code}:{d}".encode("utf-8")).hexdigest()[:8], 16)
                torch.manual_seed(seed)
                df = pd.DataFrame(bars_240)
                df["timestamps"] = pd.to_datetime(df["date"])
                x_df = df[["open", "high", "low", "close", "volume"]].copy()
                x_df["amount"] = x_df["close"] * x_df["volume"]
                x_ts = df["timestamps"]
                y_ts = pd.Series(pd.bdate_range(x_ts.iloc[-1] + pd.Timedelta(days=1), periods=3))
                pdf = kronos_predictor.predict(
                    df=x_df, x_timestamp=x_ts, y_timestamp=y_ts,
                    pred_len=3, T=0.6, top_p=0.9, sample_count=10, verbose=False,
                )
                if pdf is not None and len(pdf) >= 3:
                    c0 = float(bars_240[-1]["close"])
                    o1 = float(pdf["open"].iloc[0])
                    c3 = float(pdf["close"].iloc[2])
                    cross_rows[r_idx]["kronos_y1"] = c3 / c0 - 1.0
                    cross_rows[r_idx]["kronos_y2"] = c3 / o1 - 1.0 if o1 > 0 else 0.0
            print(f"[Kronos] {d_i+1}/{len(frozen_dates)} ({d}, n={len(k_items)}) done in {time.perf_counter()-t0:.1f}s", file=sys.stderr, flush=True)

        if len(cross_rows) < 20:
            continue

        # Cross-sectional rank Z-scores in [-1, 1]
        n_c = len(cross_rows)
        for col in ("mom_20_5", "ret_5d", "ma20_dist", "neg_vol_20d", "vol_ratio", "close_pos_20d"):
            rk = _rank([r[col] for r in cross_rows])
            for r, rv in zip(cross_rows, rk):
                r[f"z_{col}"] = 2.0 * ((rv - 0.5) / n_c) - 1.0

        pool_mean_y2 = sum(r["y2_gross"] for r in cross_rows) / n_c
        for r in cross_rows:
            r["pool_excess"] = r["y2_gross"] - pool_mean_y2
            # M1.0 3-factor: momentum (20_5) + low-vol + volume activity
            r["m1_3f"] = (r["z_mom_20_5"] + r["z_neg_vol_20d"] + r["z_vol_ratio"]) / 3.0
            # M1.0 6-factor
            r["m1_6f"] = (
                r["z_mom_20_5"] + r["z_ret_5d"] + r["z_ma20_dist"]
                + r["z_neg_vol_20d"] + r["z_vol_ratio"] + r["z_close_pos_20d"]
            ) / 6.0

        day_results.append({"date": d, "bucket": bucket, "rows": cross_rows})

    def _eval_subset(days: list[dict[str, Any]]) -> dict[str, Any]:
        all_rows = [r for d in days for r in d["rows"]]
        if not all_rows:
            return {"days": 0}
        b0_mae_y1 = _mean([abs(0.0 - r["y1_close_3d"]) for r in all_rows])
        b0_rmse_y1 = math.sqrt(_mean([(0.0 - r["y1_close_3d"]) ** 2 for r in all_rows]) or 0.0)

        out: dict[str, Any] = {
            "days": len(days),
            "total_samples": len(all_rows),
            "pool_equal_weight": _summarize_trades(all_rows),
            "B0": {
                "mae_y1_pct": round((b0_mae_y1 or 0.0) * 100.0, 3),
                "rmse_y1_pct": round(b0_rmse_y1 * 100.0, 3),
            },
        }
        for model_key, score_col in (("M1_3f", "m1_3f"), ("M1_6f", "m1_6f"), ("Kronos_y2", "kronos_y2"), ("Kronos_y1", "kronos_y1")):
            ics = []
            top10_rows = []
            bot10_rows = []
            pred_errs = []
            for d in days:
                valid = [r for r in d["rows"] if r.get(score_col) is not None]
                if len(valid) < 15:
                    continue
                ic = _spearman([r[score_col] for r in valid], [r["y2_gross"] for r in valid])
                if ic is not None:
                    ics.append(ic)
                ordered = sorted(valid, key=lambda r: r[score_col], reverse=True)
                top10_rows.extend(ordered[:10])
                bot10_rows.extend(ordered[-10:])
                if model_key.startswith("Kronos"):
                    target_col = "y1_close_3d" if model_key == "Kronos_y1" else "y2_gross"
                    pred_errs.extend([r[score_col] - r[target_col] for r in valid])
            if not top10_rows:
                continue
            entry: dict[str, Any] = {
                "mean_rank_ic": round(_mean(ics) or 0.0, 4) if ics else None,
                "ic_pos_rate_pct": round(100.0 * sum(1 for v in ics if v > 0) / len(ics), 1) if ics else None,
                "top10": _summarize_trades(top10_rows),
                "bot10": _summarize_trades(bot10_rows),
            }
            if pred_errs:
                entry["mae_pct"] = round((_mean([abs(e) for e in pred_errs]) or 0.0) * 100.0, 3)
                entry["rmse_pct"] = round(math.sqrt(_mean([e * e for e in pred_errs]) or 0.0) * 100.0, 3)
            out[model_key] = entry
        return out

    return {
        "frozen_date_count": len(frozen_dates),
        "hist_dates_range": [hist_dates[0], hist_dates[-1]] if hist_dates else [],
        "recent_dates_range": [recent_dates[0], recent_dates[-1]] if recent_dates else [],
        "elapsed_sec": round(time.perf_counter() - t0, 1),
        "all_dates": _eval_subset(day_results),
        "hist_dates": _eval_subset([d for d in day_results if d["bucket"] == "hist"]),
        "recent_dates": _eval_subset([d for d in day_results if d["bucket"] == "recent"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="/data/user/data/lumo_data.sqlite")
    parser.add_argument("--exp", choices=["all", "exp23", "exp1"], default="exp23")
    parser.add_argument("--with-kronos", action="store_true")
    parser.add_argument("--kronos-dates", type=int, default=10)
    parser.add_argument("--limit-stocks", type=int, default=60)
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    series = _load_verified_qfq_series(args.db, limit_stocks=args.limit_stocks)
    result: dict[str, Any] = {"stock_count": len(series)}
    if args.exp in ("all", "exp23"):
        result["exp2_and_exp3"] = run_exp2_and_exp3(series)
    if args.exp in ("all", "exp1"):
        result["exp1_models"] = run_exp1_models(
            series, with_kronos=args.with_kronos, kronos_dates=args.kronos_dates
        )

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
