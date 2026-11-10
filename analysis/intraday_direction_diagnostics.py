"""Read-only directional diagnostics for persisted intraday review rows.

This module deliberately does not change the five-minute model or any formal
score.  It only summarizes already persisted review evidence, keeping pending,
missing and non-directional slots outside the directional denominator.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable


_DIRECTIONS = {"up", "down"}


def build_intraday_direction_diagnostics(
    rows: Iterable[dict[str, Any]],
    horizon: str,
) -> dict[str, Any]:
    """Return side-aware reverse-rate and complete denominator diagnostics."""
    requested = 0
    matured = 0
    directional = 0
    hit = 0
    miss = 0
    reverse = 0
    unknown = 0
    neutral_actual = 0
    by_reverse_side: Counter[str] = Counter()
    maturity: Counter[str] = Counter()

    for row in rows:
        requested += 1
        evaluation = row.get("evaluation") or {}
        if not isinstance(evaluation, dict):
            evaluation = {}
        horizon_eval = evaluation.get(str(horizon))
        if not isinstance(horizon_eval, dict):
            horizon_eval = {}
        maturity_state = str(horizon_eval.get("maturity_state") or horizon_eval.get("status") or "unknown")
        evaluation_status = str(horizon_eval.get("status") or maturity_state)
        maturity[maturity_state] += 1
        if maturity_state in {"scored", "matured", "direction_unconfirmed"}:
            matured += 1

        predictions = row.get("predictions")
        prediction = predictions.get(str(horizon)) if isinstance(predictions, dict) else None
        prediction = prediction if isinstance(prediction, dict) else {}
        predicted = str(prediction.get("direction") or row.get("direction") or "unknown").strip().lower()
        actual_change = horizon_eval.get("actual_change_pct")
        if evaluation_status != "scored" or actual_change is None:
            unknown += 1
            continue
        try:
            actual = float(actual_change)
            band = abs(float(prediction.get("neutral_band_pct") or 0.0))
        except (TypeError, ValueError):
            unknown += 1
            continue
        if not (actual == actual and predicted in _DIRECTIONS):
            unknown += 1
            continue
        actual_direction = "up" if actual > band else "down" if actual < -band else "neutral"
        if actual_direction == "neutral":
            neutral_actual += 1
            continue
        directional += 1
        direction_hit = horizon_eval.get("direction_hit")
        if direction_hit is True:
            hit += 1
        elif direction_hit is False:
            miss += 1
        if predicted in _DIRECTIONS and actual_direction in _DIRECTIONS and predicted != actual_direction:
            reverse += 1
            by_reverse_side[f"{predicted}_to_{actual_direction}"] += 1

    return {
        "metric_scope": "diagnostic_only",
        "horizon": str(horizon),
        "requested_slots": requested,
        "matured_slots": matured,
        "directional_scored": directional,
        "directional_hit": hit,
        "directional_miss": miss,
        "reverse_count": reverse,
        "reverse_rate": reverse / directional if directional else None,
        "coverage": directional / requested if requested else None,
        "matured_coverage": matured / requested if requested else None,
        "unknown_slots": unknown,
        "neutral_actual_slots": neutral_actual,
        "reverse_by_side": dict(sorted(by_reverse_side.items())),
        "maturity_counts": dict(sorted(maturity.items())),
        "note": "反向率只在已成熟且有明确预测方向的评分槽位上计算；缺失、未成熟、无方向和中性实际结果不补零。",
    }


__all__ = ["build_intraday_direction_diagnostics"]
