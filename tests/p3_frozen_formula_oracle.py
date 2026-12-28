"""Independent Decimal reference reconstructed from the frozen P3 specification.

This is a test-only implementation. It is not recovered from the missing
``lab_tmp`` source and does not import or call the production forecaster.
References: ``INTEGRATION_P3_TASK_CARD_20261027.md`` lines 27–30 and
``P3_BASELINE_FORMULA_WORKER1_20261027.md`` §§2–4.
"""
from __future__ import annotations

from decimal import Decimal, localcontext
from typing import Any


def _decimal(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _mean(values: list[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / Decimal(len(values))


def b0(anchor_price: Any) -> dict[str, Any]:
    """Frozen zero-return baseline: each horizon carries the anchor close."""
    with localcontext() as ctx:
        ctx.prec = 50
        anchor = _decimal(anchor_price)
        return {
            "anchor_price": float(anchor),
            "horizons": [
                {"target_horizon": horizon, "point_return": 0.0,
                 "point_price": float(anchor)}
                for horizon in (1, 2, 3)
            ],
        }


def b1(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Legacy drift/range-band math from the frozen, pre-implementation spec."""
    with localcontext() as ctx:
        ctx.prec = 50
        closes = [_decimal(row["close"]) for row in records]
        if len(closes) < 11:
            raise ValueError("frozen B1 requires at least 11 closes")
        returns = [right / left - Decimal(1) for left, right in zip(closes, closes[1:])]
        recent5 = returns[-5:]
        recent20 = returns[-20:]
        mu = (_mean(recent5) + _mean(recent20)) / Decimal(2)

        variance_rows = returns[-20:]
        if len(variance_rows) < 2:
            raise ValueError("sample variance requires at least two returns")
        variance_mean = _mean(variance_rows)
        sample_variance = sum(
            ((value - variance_mean) ** 2 for value in variance_rows), Decimal(0),
        ) / Decimal(len(variance_rows) - 1)
        sigma_close = sample_variance.sqrt()
        half_sigma = sigma_close / Decimal(2)
        drift = max(-half_sigma, min(half_sigma, mu))

        range_terms = []
        for row in records[-20:]:
            high = _decimal(row["high"])
            low = _decimal(row["low"])
            if low > 0 and high >= low:
                ratio_log = (high / low).ln()
                range_terms.append((ratio_log ** 2) / (Decimal(4) * Decimal(2).ln()))
        sigma_range = (
            (sum(range_terms, Decimal(0)) / Decimal(len(range_terms))).sqrt()
            if len(range_terms) >= 5 else Decimal(0)
        )
        sigma_band = max(sigma_close, sigma_range)
        if sigma_band <= 0:
            raise ValueError("frozen B1 has no positive volatility band")

        horizons = []
        anchor = closes[-1]
        for horizon in (1, 2, 3):
            h = Decimal(horizon)
            point_price = anchor * (drift * h).exp()
            half_width = sigma_band * h.sqrt()
            lower = anchor * (drift * h - half_width).exp()
            upper = anchor * (drift * h + half_width).exp()
            horizons.append({
                "target_horizon": horizon,
                "drift": float(drift),
                "point_return": float(point_price / anchor - Decimal(1)),
                "point_price": float(point_price),
                "lower": float(lower),
                "upper": float(upper),
            })
        return {"anchor_price": float(anchor), "horizons": horizons}


