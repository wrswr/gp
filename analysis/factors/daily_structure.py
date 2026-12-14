"""Pure deterministic candidate structure factors (daily-p1-structure-v1).

Implements three objective, zero-pandas, PIT-safe technical structure mechanisms
isolated from the frozen P0 daily factor set (`daily-p0-v1`):
1. Market-Profile / TPO approximated Value Area & POC (20d / 60d) + dynamic support shift
2. TD Sequential (D9/U9) + MACD DIF divergence passivation state machine with hard invalidation
3. Prior-high low-volume stall & drop-volume regime classification

All outputs are deterministic numeric/categorical evidence for candidate research
and paired M0/M1 evaluation. Missing or malformed inputs fail closed to None/"unknown".
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from analysis.factors.daily import _date_key, _number, _positive, _records_hash

DAILY_STRUCTURE_SCHEMA_VERSION = "lumo-daily-structure-evidence-v1"
DAILY_STRUCTURE_VERSION = "daily-p1-structure-v1"

_TPO_BINS = 24
_TPO_VALUE_AREA_RATIO = 0.70


def _ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [values[0]]
    for val in values[1:]:
        out.append(alpha * val + (1.0 - alpha) * out[-1])
    return out


def _compute_tpo_window(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    num_bins: int = _TPO_BINS,
) -> dict[str, Any] | None:
    if not highs or len(highs) != len(lows) or len(highs) != len(closes):
        return None
    min_low = min(lows)
    max_high = max(highs)
    if not (math.isfinite(min_low) and math.isfinite(max_high) and min_low > 0):
        return None
    latest_close = closes[-1]
    if max_high <= min_low:
        return {
            "poc": round(latest_close, 4),
            "va_low": round(min_low, 4),
            "va_high": round(max_high, 4),
            "position": "in_value_area",
            "dist_to_poc_pct": 0.0,
            "dist_to_va_high_pct": 0.0,
            "dist_to_va_low_pct": 0.0,
        }

    step = (max_high - min_low) / num_bins
    counts = [0] * num_bins
    for lo, hi in zip(lows, highs):
        b_lo = max(0, min(num_bins - 1, int((lo - min_low) / step)))
        b_hi = max(0, min(num_bins - 1, int((hi - min_low) / step)))
        for b in range(b_lo, b_hi + 1):
            counts[b] += 1

    total_tpo = sum(counts)
    if total_tpo <= 0:
        return None

    mean_close = math.fsum(closes) / len(closes)
    max_count = max(counts)
    best_bins = [idx for idx, c in enumerate(counts) if c == max_count]
    poc_bin = min(
        best_bins,
        key=lambda idx: abs((min_low + (idx + 0.5) * step) - mean_close),
    )

    # Expand outward from POC bin until >= 70% of total TPO count is covered.
    va_lo_idx = poc_bin
    va_hi_idx = poc_bin
    covered = counts[poc_bin]
    target = total_tpo * _TPO_VALUE_AREA_RATIO
    while covered < target and (va_lo_idx > 0 or va_hi_idx < num_bins - 1):
        left_count = counts[va_lo_idx - 1] if va_lo_idx > 0 else -1
        right_count = counts[va_hi_idx + 1] if va_hi_idx < num_bins - 1 else -1
        if right_count > left_count:
            va_hi_idx += 1
            covered += counts[va_hi_idx]
        elif left_count > right_count:
            va_lo_idx -= 1
            covered += counts[va_lo_idx]
        else:
            if va_hi_idx < num_bins - 1:
                va_hi_idx += 1
                covered += counts[va_hi_idx]
            if covered < target and va_lo_idx > 0:
                va_lo_idx -= 1
                covered += counts[va_lo_idx]

    poc = min_low + (poc_bin + 0.5) * step
    va_low = min_low + va_lo_idx * step
    va_high = min_low + (va_hi_idx + 1) * step

    if latest_close > va_high:
        position = "above_va"
    elif latest_close < va_low:
        position = "below_va"
    else:
        position = "in_value_area"

    return {
        "poc": round(poc, 4),
        "va_low": round(va_low, 4),
        "va_high": round(va_high, 4),
        "position": position,
        "dist_to_poc_pct": round((latest_close / poc - 1.0) * 100.0, 4),
        "dist_to_va_high_pct": round((latest_close / va_high - 1.0) * 100.0, 4),
        "dist_to_va_low_pct": round((latest_close / va_low - 1.0) * 100.0, 4),
    }


def _compute_td_and_passivation(
    opens: list[float],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    volumes: list[float | None],
) -> dict[str, Any]:
    n = len(closes)
    td_down = [0] * n
    td_up = [0] * n
    for i in range(4, n):
        if closes[i] < closes[i - 4]:
            td_down[i] = td_down[i - 1] + 1
            td_up[i] = 0
        elif closes[i] > closes[i - 4]:
            td_up[i] = td_up[i - 1] + 1
            td_down[i] = 0

    ema12 = _ema_series(closes, 12)
    ema26 = _ema_series(closes, 26)
    dif = [a - b for a, b in zip(ema12, ema26)]

    # Latest 20-bar mean volume (excluding None / non-positive)
    vol_ratio_20: float | None = None
    if n >= 20 and volumes[-1] is not None and volumes[-1] > 0:
        prev_vols = [v for v in volumes[n - 20 : n - 1] if v is not None and v > 0]
        if len(prev_vols) == 19:
            mean_v = math.fsum(prev_vols) / len(prev_vols)
            if mean_v > 0:
                vol_ratio_20 = round(volumes[-1] / mean_v, 4)

    bottom_state = "none"
    bottom_invalidation: float | None = None
    top_state = "none"
    top_invalidation: float | None = None

    if n >= 35:
        lookback_start = max(26, n - 5)
        # Check bottom passivation (D9 + bullish DIF divergence) in last 5 bars
        d9_indices = [idx for idx in range(lookback_start, n) if td_down[idx] >= 9]
        if d9_indices:
            anchor = d9_indices[-1]
            prior_start = max(12, anchor - 25)
            prior_end = max(prior_start + 1, anchor - 5)
            prior_low_idx = min(range(prior_start, prior_end), key=lambda i: closes[i])
            recent_low_idx = min(range(max(prior_end, anchor - 4), anchor + 1), key=lambda i: closes[i])
            if closes[recent_low_idx] < closes[prior_low_idx] and dif[recent_low_idx] > dif[prior_low_idx]:
                inval_price = min(lows[recent_low_idx], closes[recent_low_idx])
                bottom_invalidation = round(inval_price, 4)
                # Did any bar after anchor break below invalidation price with DIF making new low?
                broken = any(
                    closes[j] < inval_price and dif[j] <= dif[prior_low_idx]
                    for j in range(anchor + 1, n)
                )
                if broken:
                    bottom_state = "passivation_broken"
                else:
                    # Right-side confirmation: strong volume-backed bullish engulfing/breakout
                    bullish_confirm = (
                        closes[-1] > opens[-1]
                        and closes[-1] > highs[-2]
                        and (vol_ratio_20 is not None and vol_ratio_20 >= 1.2)
                    )
                    bottom_state = "structure_confirmed" if bullish_confirm else "left_passivation"

        # Check top passivation (U9 + bearish DIF divergence) in last 5 bars
        u9_indices = [idx for idx in range(lookback_start, n) if td_up[idx] >= 9]
        if u9_indices:
            anchor = u9_indices[-1]
            prior_start = max(12, anchor - 25)
            prior_end = max(prior_start + 1, anchor - 5)
            prior_high_idx = max(range(prior_start, prior_end), key=lambda i: closes[i])
            recent_high_idx = max(range(max(prior_end, anchor - 4), anchor + 1), key=lambda i: closes[i])
            if closes[recent_high_idx] > closes[prior_high_idx] and dif[recent_high_idx] < dif[prior_high_idx]:
                inval_price = max(highs[recent_high_idx], closes[recent_high_idx])
                top_invalidation = round(inval_price, 4)
                broken = any(
                    closes[j] > inval_price and dif[j] >= dif[prior_high_idx]
                    for j in range(anchor + 1, n)
                )
                if broken:
                    top_state = "passivation_broken"
                else:
                    bearish_confirm = (
                        closes[-1] < opens[-1]
                        and closes[-1] < lows[-2]
                        and (vol_ratio_20 is not None and vol_ratio_20 >= 1.2)
                    )
                    top_state = "structure_confirmed" if bearish_confirm else "left_passivation"

    return {
        "td_down_count": td_down[-1],
        "td_up_count": td_up[-1],
        "macd_dif": round(dif[-1], 6) if n >= 26 else None,
        "bottom_structure_state": bottom_state,
        "bottom_invalidation_price": bottom_invalidation,
        "top_structure_state": top_state,
        "top_invalidation_price": top_invalidation,
        "volume_ratio_20": vol_ratio_20,
    }


def compute_daily_structure_factors(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute candidate daily structure factors without mutating input records."""
    if not isinstance(records, list) or not records:
        return {
            "schema_version": DAILY_STRUCTURE_SCHEMA_VERSION,
            "factor_version": DAILY_STRUCTURE_VERSION,
            "overall_status": "unavailable",
            "reason": "records_empty_or_invalid",
            "record_count": 0,
            "values": {},
            "availability": {},
        }

    dates: list[str] = []
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    volumes: list[float | None] = []

    for row in records:
        if not isinstance(row, dict):
            return {
                "schema_version": DAILY_STRUCTURE_SCHEMA_VERSION,
                "factor_version": DAILY_STRUCTURE_VERSION,
                "overall_status": "unavailable",
                "reason": "malformed_record_row",
                "record_count": len(records),
                "values": {},
                "availability": {},
            }
        d = _date_key(row.get("date") or row.get("timestamp") or row.get("datetime"))
        o = _positive(row.get("open"))
        h = _positive(row.get("high"))
        l = _positive(row.get("low"))
        c = _positive(row.get("close"))
        v_raw = _number(row.get("volume"))
        v = v_raw if v_raw is not None and v_raw >= 0 else None
        if d is None or o is None or h is None or l is None or c is None or h < l:
            return {
                "schema_version": DAILY_STRUCTURE_SCHEMA_VERSION,
                "factor_version": DAILY_STRUCTURE_VERSION,
                "overall_status": "unavailable",
                "reason": "ohlc_or_date_invalid",
                "record_count": len(records),
                "values": {},
                "availability": {},
            }
        if dates and d <= dates[-1]:
            return {
                "schema_version": DAILY_STRUCTURE_SCHEMA_VERSION,
                "factor_version": DAILY_STRUCTURE_VERSION,
                "overall_status": "unavailable",
                "reason": "dates_not_strictly_ascending",
                "record_count": len(records),
                "values": {},
                "availability": {},
            }
        dates.append(d)
        opens.append(o)
        highs.append(h)
        lows.append(l)
        closes.append(c)
        volumes.append(v)

    n = len(closes)
    values: dict[str, Any] = {}
    availability: dict[str, bool] = {}

    # 1) TPO 20d & 60d
    tpo20 = _compute_tpo_window(highs[-20:], lows[-20:], closes[-20:]) if n >= 20 else None
    availability["tpo20"] = tpo20 is not None
    if tpo20 is not None:
        for k, val in tpo20.items():
            values[f"tpo20_{k}"] = val
        if n >= 25:
            prev_tpo20 = _compute_tpo_window(highs[-25:-5], lows[-25:-5], closes[-25:-5])
            if prev_tpo20 and prev_tpo20["va_low"] > 0:
                values["tpo20_va_low_shift_5d_pct"] = round(
                    (tpo20["va_low"] / prev_tpo20["va_low"] - 1.0) * 100.0, 4
                )
            else:
                values["tpo20_va_low_shift_5d_pct"] = None
        else:
            values["tpo20_va_low_shift_5d_pct"] = None

    tpo60 = _compute_tpo_window(highs[-60:], lows[-60:], closes[-60:]) if n >= 60 else None
    availability["tpo60"] = tpo60 is not None
    if tpo60 is not None:
        for k, val in tpo60.items():
            values[f"tpo60_{k}"] = val

    # 2) TD9 + MACD DIF passivation state machine
    td_info = _compute_td_and_passivation(opens, highs, lows, closes, volumes)
    availability["td_passivation"] = n >= 35
    values.update(td_info)

    # 3) Prior-high low-volume stall & drop-volume regime
    vol_ratio_20 = td_info["volume_ratio_20"]
    if n >= 21 and vol_ratio_20 is not None:
        prior_high_20 = max(highs[-21:-1])
        dist_to_high20_pct = round((closes[-1] / prior_high_20 - 1.0) * 100.0, 4)
        stall = (-2.0 <= dist_to_high20_pct <= 1.0) and (vol_ratio_20 < 0.85)
        values["dist_to_high20_pct"] = dist_to_high20_pct
        values["resistance_low_vol_stall"] = stall
        availability["resistance_low_vol_stall"] = True
    else:
        values["dist_to_high20_pct"] = None
        values["resistance_low_vol_stall"] = None
        availability["resistance_low_vol_stall"] = False

    if n >= 2 and vol_ratio_20 is not None:
        ret_1d = closes[-1] / closes[-2] - 1.0
        if ret_1d <= -0.03:
            if vol_ratio_20 < 0.80:
                drop_regime = "low_vol_panic_drop"
            elif vol_ratio_20 > 1.50:
                drop_regime = "high_vol_distribution_drop"
            else:
                drop_regime = "normal_drop"
        else:
            drop_regime = "none"
        values["return_1d_pct"] = round(ret_1d * 100.0, 4)
        values["drop_volume_regime"] = drop_regime
        availability["drop_volume_regime"] = True
    else:
        values["return_1d_pct"] = None
        values["drop_volume_regime"] = "unknown"
        availability["drop_volume_regime"] = False

    overall_status = (
        "ready" if all(availability.values())
        else "partial" if any(availability.values())
        else "unavailable"
    )
    return {
        "schema_version": DAILY_STRUCTURE_SCHEMA_VERSION,
        "factor_version": DAILY_STRUCTURE_VERSION,
        "overall_status": overall_status,
        "record_count": n,
        "last_bar_at": dates[-1],
        "records_hash": _records_hash(records),
        "values": values,
        "availability": availability,
    }
