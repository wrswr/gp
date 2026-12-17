"""Causal CYQ-style volume-decayed chip profit distribution features.

Computes strictly point-in-time (causal) chip cost distribution metrics from
daily OHLCV bars up to the evaluation date (no look-ahead):
  - profit_ratio: fraction of estimated chips at or below latest close (0..1)
  - loss_ratio: fraction of estimated chips above latest close (0..1)
  - peak_price: price bin with highest estimated chip density (main cost peak)
  - avg_cost: volume-weighted average estimated chip cost
  - peak_deviation: (close - peak_price) / peak_price
  - peak_shift_5d: 5-session fractional shift of peak_price (chip migration speed)
  - overhead_10pct_ratio: trapped chip fraction within (close, close * 1.10]

Note: Estimated from daily OHLCV triangular volume distribution + volume-based
decay (not tick-level order reconstruction).
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _extract_bar(raw: Mapping[str, Any]) -> tuple[float, float, float, float, float] | None:
    try:
        high = float(raw.get("high"))
        low = float(raw.get("low"))
        close = float(raw.get("close"))
        open_p = float(raw.get("open", close))
        vol = float(raw.get("volume", 1.0))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(high) and math.isfinite(low) and math.isfinite(close)):
        return None
    if high <= 0 or low <= 0 or close <= 0:
        return None
    if not math.isfinite(open_p) or open_p <= 0:
        open_p = close
    if not math.isfinite(vol) or vol <= 0:
        vol = 1.0
    if high < low:
        high, low = low, high
    return (open_p, high, low, close, vol)


def _compute_single_window(
    bars: Sequence[tuple[float, float, float, float, float]],
    bin_count: int = 60,
    include_profile: bool = False,
) -> dict[str, Any] | None:
    """Mass-conserving causal CYQ: P_t(p) = (1 - d_t) * P_{t-1}(p) + d_t * Q_t(p), sum(P_t) = 1."""
    if len(bars) < 10:
        return None
    c_min = min(b[2] for b in bars)
    c_max = max(b[1] for b in bars)
    span = max(c_max - c_min, 0.01)
    step = span / bin_count
    pos_vols = [b[4] for b in bars if b[4] > 0]
    if not pos_vols:
        return None
    avg_vol = sum(pos_vols) / len(pos_vols)
    bins = [0.0] * bin_count
    initialized = False

    for open_p, high, low, close, vol in bars:
        if vol <= 0:
            # Zero-volume / suspended bar: no decay and no new chip injection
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
            weights: list[float] = []
            for k in range(lo_idx, hi_idx + 1):
                if k <= mid_idx:
                    w = (k - lo_idx + 1) / max(1, mid_idx - lo_idx + 1)
                else:
                    w = (hi_idx - k + 1) / max(1, hi_idx - mid_idx + 1)
                weights.append(w)
                w_sum += w
            inv = 1.0 / max(w_sum, 1e-12)
            for offset, w in enumerate(weights):
                q[lo_idx + offset] = w * inv

        if not initialized:
            bins = q
            initialized = True
        else:
            decay = _clamp(vol / max(avg_vol * 20.0, 1e-6), 0.015, 0.25)
            keep = 1.0 - decay
            for k in range(bin_count):
                bins[k] = keep * bins[k] + decay * q[k]

    total = sum(bins)
    if total <= 0:
        return None

    latest_close = bars[-1][3]
    profit = 0.0
    overhead_10 = 0.0
    weighted_sum = 0.0
    max_val = -1.0
    peak_idx = 0
    upper_10 = latest_close * 1.10

    for k in range(bin_count):
        center = c_min + (k + 0.5) * step
        val = bins[k]
        weighted_sum += val * center
        if center <= latest_close:
            profit += val
        elif center <= upper_10:
            overhead_10 += val
        if val > max_val:
            max_val = val
            peak_idx = k

    peak_price = c_min + (peak_idx + 0.5) * step
    avg_cost = weighted_sum / total
    profit_ratio = profit / total
    result = {
        "latest_close": latest_close,
        "profit_ratio": profit_ratio,
        "loss_ratio": max(0.0, 1.0 - profit_ratio),
        "peak_price": peak_price,
        "avg_cost": avg_cost,
        "peak_deviation": (latest_close - peak_price) / max(peak_price, 1e-6),
        "overhead_10pct_ratio": overhead_10 / total,
    }
    if include_profile:
        result["profile"] = [{"price": c_min + (k + 0.5) * step, "weight": v / total}
                             for k, v in enumerate(bins)]
    return result


def compute_chip_distribution(
    records: Sequence[Mapping[str, Any]],
    *,
    window: int = 120,
    bin_count: int = 60,
    include_profile: bool = False,
) -> dict[str, Any]:
    """Compute causal CYQ chip distribution features from daily OHLCV records."""
    parsed = [bar for item in (records or []) if isinstance(item, Mapping) for bar in (_extract_bar(item),) if bar is not None]
    if len(parsed) < 10:
        return {"available": False, "reason": "insufficient_bars"}

    recent = parsed[-window:]
    cur = _compute_single_window(recent, bin_count=bin_count, include_profile=include_profile)
    if cur is None:
        return {"available": False, "reason": "degenerate_distribution"}

    peak_shift_5d: float | None = None
    if len(parsed) >= 15:
        prior_slice = parsed[-(window + 5):-5] if len(parsed) > window + 5 else parsed[:-5]
        prior = _compute_single_window(prior_slice, bin_count=bin_count)
        if prior and prior["peak_price"] > 0:
            peak_shift_5d = (cur["peak_price"] - prior["peak_price"]) / prior["peak_price"]

    profit_pct = round(cur["profit_ratio"] * 100.0, 1)
    loss_pct = round(cur["loss_ratio"] * 100.0, 1)
    peak_dev_pct = round(cur["peak_deviation"] * 100.0, 2)
    peak_shift_pct = round(peak_shift_5d * 100.0, 2) if peak_shift_5d is not None else None
    overhead_pct = round(cur["overhead_10pct_ratio"] * 100.0, 1)

    # Structural regime tag (descriptive; distribution fade is only flagged when
    # high profit + rapid upward peak migration coincide)
    distribution_fade_risk = bool(
        cur["profit_ratio"] >= 0.85
        and peak_shift_5d is not None
        and peak_shift_5d >= 0.05
    )
    if distribution_fade_risk:
        regime = "高位筹码上移松动"
    elif cur["profit_ratio"] >= 0.65 and (peak_shift_5d is None or peak_shift_5d < 0.03) and cur["overhead_10pct_ratio"] <= 0.25:
        regime = "低位锁仓上方轻压"
    elif cur["overhead_10pct_ratio"] >= 0.35 or cur["loss_ratio"] >= 0.65:
        regime = "上方套牢压力偏重"
    else:
        regime = "筹码分布均衡"

    result = {
        "available": True,
        "bar_count": len(recent),
        "latest_close": round(cur["latest_close"], 4),
        "profit_ratio_pct": profit_pct,
        "loss_ratio_pct": loss_pct,
        "peak_price": round(cur["peak_price"], 4),
        "avg_cost": round(cur["avg_cost"], 4),
        "peak_deviation_pct": peak_dev_pct,
        "peak_shift_5d_pct": peak_shift_pct,
        "overhead_10pct_ratio_pct": overhead_pct,
        "distribution_fade_risk": distribution_fade_risk,
        "regime": regime,
        "basis": "基于近120根日线OHLCV量价衰减估算，非逐笔成交还原",
    }
    if include_profile:
        result["profile"] = cur["profile"]
    return result
