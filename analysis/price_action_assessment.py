"""Explainable daily-bar checks for opening fades and wide, indecisive sessions.

This module only evaluates OHLCV facts. Daily bars cannot reveal the order of
intraday moves and none of these heuristics identify a trader or prove intent.
"""
from __future__ import annotations

import math
from typing import Any


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def assess_daily_price_action(frame: Any) -> dict:
    """Summarize recent daily OHLCV patterns without inferring intraday order.

    Rules are descriptive screening clues, not calibrated probabilities:
    - opening fade: gap-up >= 0.8%, close/open <= -0.5%, and close in the
      lower 45% of the day's range;
    - wide/indecisive: range >= max(2.5%, 1.6x prior-10-bar average) while the
      close-to-close move is within a capped small-change band.
    """
    empty = {
        "available": False,
        "latest": {},
        "counts": {"gap_up_fade_3d": 0, "wide_neutral_5d": 0},
        "signals": [],
        "basis": "需有连续日线开高低收数据；规则线索，未校准为未来涨跌概率。",
    }
    if frame is None or getattr(frame, "empty", True):
        return empty

    required = ("open", "high", "low", "close")
    columns = set(getattr(frame, "columns", ()))
    if not set(required).issubset(columns):
        return empty

    rows: list[dict[str, float | None]] = []
    try:
        tail = frame.tail(16)
        for _, row in tail.iterrows():
            values = {key: _finite(row.get(key)) for key in required}
            values["volume"] = _finite(row.get("volume")) if "volume" in columns else None
            if all(values[key] is not None and values[key] > 0 for key in required):
                rows.append(values)
    except Exception:
        return empty

    if len(rows) < 2:
        return empty

    ranges: list[float | None] = []
    volume_ratios: list[float | None] = []
    gap_fades: list[bool] = []
    wide_neutral: list[bool] = []
    metrics: list[dict[str, float | bool | None]] = []

    for index, current in enumerate(rows):
        if index == 0:
            ranges.append(None)
            volume_ratios.append(None)
            gap_fades.append(False)
            wide_neutral.append(False)
            metrics.append({})
            continue

        previous_close = float(rows[index - 1]["close"])
        opening = float(current["open"])
        high = float(current["high"])
        low = float(current["low"])
        close = float(current["close"])
        daily_range = max(high - low, close * 0.001)
        gap_pct = (opening / previous_close - 1.0) * 100.0
        close_open_pct = (close / opening - 1.0) * 100.0
        net_pct = (close / previous_close - 1.0) * 100.0
        amplitude_pct = (high - low) / previous_close * 100.0
        close_position = max(0.0, min(1.0, (close - low) / daily_range))
        upper_shadow = max(0.0, min(1.0, (high - max(opening, close)) / daily_range))
        gap_fill_pct = None
        if gap_pct > 0:
            gap_fill_pct = max(0.0, min(100.0, (opening - low) / max(opening - previous_close, 1e-9) * 100.0))

        ranges.append(amplitude_pct)
        previous_volumes = [float(item["volume"]) for item in rows[max(0, index - 10):index]
                            if item.get("volume") is not None and float(item["volume"]) > 0]
        current_volume = current.get("volume")
        vol_ratio = None
        if current_volume is not None and previous_volumes:
            average_volume = sum(previous_volumes) / len(previous_volumes)
            if average_volume > 0:
                vol_ratio = float(current_volume) / average_volume
        volume_ratios.append(vol_ratio)

        gap_fade = gap_pct >= 0.8 and close_open_pct <= -0.5 and close_position <= 0.45
        previous_ranges = [value for value in ranges[max(0, len(ranges) - 11):-1] if value is not None]
        average_range = sum(previous_ranges) / len(previous_ranges) if previous_ranges else None
        typical_limit = max(2.5, average_range * 1.6) if average_range is not None else 2.5
        small_net_limit = max(0.4, min(1.0, amplitude_pct * 0.18))
        wide_flat = amplitude_pct >= typical_limit and abs(net_pct) <= small_net_limit

        gap_fades.append(gap_fade)
        wide_neutral.append(wide_flat)
        metrics.append({
            "gap_pct": gap_pct,
            "close_open_pct": close_open_pct,
            "net_change_pct": net_pct,
            "amplitude_pct": amplitude_pct,
            "close_position": close_position,
            "upper_shadow_ratio": upper_shadow,
            "gap_fill_pct": gap_fill_pct,
            "volume_ratio": vol_ratio,
            "average_amplitude_pct": average_range,
            "high_open_fade": gap_fade,
            "wide_neutral": wide_flat,
        })

    latest = metrics[-1]
    recent_gap_fades = sum(gap_fades[-3:])
    recent_wide_neutral = sum(wide_neutral[-5:])
    signals: list[str] = []
    if latest.get("high_open_fade"):
        gap_fill = latest.get("gap_fill_pct")
        volume_ratio = latest.get("volume_ratio")
        detail = (
            f"高开低走线索：较前收高开 {latest['gap_pct']:.2f}%，收盘较开盘 {latest['close_open_pct']:.2f}%，"
            f"收盘位于日内区间 {latest['close_position']:.0%}"
        )
        if gap_fill is not None:
            detail += f"，缺口回补约 {gap_fill:.0f}%"
        if volume_ratio is not None:
            detail += f"，量比近期均量 {volume_ratio:.2f} 倍"
        signals.append(detail)
    if recent_gap_fades >= 2:
        signals.append(f"近3个交易日出现 {recent_gap_fades} 次高开低走，短线抛压线索重复出现")

    if latest.get("wide_neutral"):
        volume_ratio = latest.get("volume_ratio")
        detail = (
            f"高振幅、收盘方向不明：日内振幅 {latest['amplitude_pct']:.2f}%，"
            f"收盘较前收 {latest['net_change_pct']:+.2f}%"
        )
        if volume_ratio is not None:
            detail += f"，量比近期均量 {volume_ratio:.2f} 倍"
        signals.append(detail)
    if recent_wide_neutral >= 2:
        signals.append(f"近5个交易日出现 {recent_wide_neutral} 次高振幅窄涨跌，方向分歧/不确定性增加")

    return {
        "available": True,
        "latest": {key: round(value, 4) if isinstance(value, float) else value
                   for key, value in latest.items()},
        "counts": {
            "gap_up_fade_3d": int(recent_gap_fades),
            "wide_neutral_5d": int(recent_wide_neutral),
        },
        "signals": signals,
        "basis": "日线 OHLCV 规则线索；不能还原盘中先后顺序，不识别具体账户或主力意图，未校准为未来涨跌概率。",
    }
