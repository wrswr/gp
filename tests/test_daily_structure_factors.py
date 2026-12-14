"""Unit tests for candidate daily structure factors (daily-p1-structure-v1)."""
from __future__ import annotations

from datetime import date, timedelta

from analysis.factors.daily_structure import (
    DAILY_STRUCTURE_VERSION,
    compute_daily_structure_factors,
)
from analysis.factors.registry import DAILY_FACTOR_VERSION


def _make_bars(closes: list[float], volumes: list[float] | None = None, spreads: float = 0.02):
    start = date(2026, 1, 2)
    bars = []
    for idx, c in enumerate(closes):
        v = volumes[idx] if volumes is not None else 100000.0
        bars.append({
            "date": (start + timedelta(days=idx)).isoformat(),
            "open": round(c * (1.0 - spreads * 0.25), 4),
            "high": round(c * (1.0 + spreads), 4),
            "low": round(c * (1.0 - spreads), 4),
            "close": round(c, 4),
            "volume": v,
            "amount": round(c * v, 2),
        })
    return bars


def test_p0_frozen_version_untouched():
    assert DAILY_FACTOR_VERSION == "daily-p0-v1"
    assert DAILY_STRUCTURE_VERSION == "daily-p1-structure-v1"


def test_fail_closed_on_invalid_or_unsorted_records():
    assert compute_daily_structure_factors([])["overall_status"] == "unavailable"
    bars = _make_bars([10.0, 10.5, 11.0])
    bars[1]["close"] = -1.0
    assert compute_daily_structure_factors(bars)["overall_status"] == "unavailable"

    unsorted = _make_bars([10.0, 10.5, 11.0])
    unsorted[2]["date"] = unsorted[1]["date"]
    res = compute_daily_structure_factors(unsorted)
    assert res["overall_status"] == "unavailable"
    assert res["reason"] == "dates_not_strictly_ascending"


def test_tpo20_value_area_and_position_detection():
    # 19 bars oscillating around 10.0, then final bar breaks out above to 11.5
    closes = [10.0 + (0.05 if i % 2 == 0 else -0.05) for i in range(19)] + [11.5]
    bars = _make_bars(closes, spreads=0.01)
    res = compute_daily_structure_factors(bars)
    assert res["availability"]["tpo20"] is True
    assert res["availability"]["tpo60"] is False
    assert 9.8 <= res["values"]["tpo20_poc"] <= 10.2
    assert res["values"]["tpo20_position"] == "above_va"
    assert res["values"]["tpo20_dist_to_poc_pct"] > 10.0


def test_resistance_low_vol_stall_and_drop_volume_regime():
    # Prior 20 bars peak around 12.0; latest close is 11.95 (within -2%..+1%) with volume ratio 0.6 (< 0.85)
    closes = [10.0 + i * 0.1 for i in range(20)] + [11.95]
    vols = [100000.0] * 20 + [60000.0]
    bars = _make_bars(closes, volumes=vols, spreads=0.005)
    res = compute_daily_structure_factors(bars)
    assert res["availability"]["resistance_low_vol_stall"] is True
    assert res["values"]["resistance_low_vol_stall"] is True
    assert res["values"]["drop_volume_regime"] == "none"

    # Low-volume panic drop (-4% on 0.6x volume)
    closes_panic = [10.0] * 20 + [9.55]
    bars_panic = _make_bars(closes_panic, volumes=vols, spreads=0.005)
    res_panic = compute_daily_structure_factors(bars_panic)
    assert res_panic["values"]["drop_volume_regime"] == "low_vol_panic_drop"

    # High-volume distribution drop (-4% on 2.0x volume)
    vols_high = [100000.0] * 20 + [200000.0]
    bars_dist = _make_bars(closes_panic, volumes=vols_high, spreads=0.005)
    res_dist = compute_daily_structure_factors(bars_dist)
    assert res_dist["values"]["drop_volume_regime"] == "high_vol_distribution_drop"


def test_td_down_passivation_and_invalidation_state_machine():
    # Construct 60 bars:
    # 1) Sharp selloff down to 8.0 (creates deep negative DIF)
    # 2) Rebound to 10.5 (pulls DIF back up)
    # 3) Gradual 10-bar slide to 7.8 (creates TD D9 + lower price with higher DIF -> left_passivation)
    closes = (
        [12.0] * 15
        + [11.5, 10.8, 10.0, 9.2, 8.5, 8.0]
        + [8.6, 9.3, 9.8, 10.2, 10.5, 10.4, 10.2, 10.0, 9.8, 9.6]
        + [9.5, 9.3, 9.1, 8.9, 8.7, 8.5, 8.3, 8.1, 7.95, 7.85]
    )
    bars = _make_bars(closes, spreads=0.005)
    res = compute_daily_structure_factors(bars)
    assert res["availability"]["td_passivation"] is True
    assert res["values"]["td_down_count"] >= 9
    assert res["values"]["bottom_structure_state"] == "left_passivation"
    assert res["values"]["bottom_invalidation_price"] is not None

    # Now append a volume-backed strong bullish engulfing candle -> structure_confirmed
    bars_confirmed = list(bars)
    last_date = date.fromisoformat(bars[-1]["date"])
    bars_confirmed.append({
        "date": (last_date + timedelta(days=1)).isoformat(),
        "open": 7.82,
        "high": 8.30,
        "low": 7.80,
        "close": 8.25,
        "volume": 180000.0,
        "amount": 180000.0 * 8.25,
    })
    res_conf = compute_daily_structure_factors(bars_confirmed)
    assert res_conf["values"]["bottom_structure_state"] == "structure_confirmed"
