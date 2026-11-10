"""Pure direction diagnostics for archived daily forecast comparisons.

This module only summarizes already validated ``(predicted_pp, actual_pp)``
pairs.  It does not fetch data, alter forecast identity, or turn descriptive
diagnostics into an acceptance/accuracy claim.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable, Mapping


_DIRECTIONS = ("up", "down", "flat")


def _direction(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "flat"
    if number > 0:
        return "up"
    if number < 0:
        return "down"
    return "flat"


def build_direction_diagnostics(
    pairs: Iterable[tuple[Any, Any]],
    *,
    requested_denominator: int,
    label_state_counts: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Build a three-class confusion/反向 summary from scored pairs only."""
    requested = int(requested_denominator)
    if requested < 0:
        raise ValueError("requested_denominator_invalid")
    confusion = {actual: {predicted: 0 for predicted in _DIRECTIONS}
                 for actual in _DIRECTIONS}
    predicted_counts: Counter[str] = Counter()
    actual_counts: Counter[str] = Counter()
    invalid_pairs = 0
    valid_pairs: list[tuple[str, str]] = []
    for pair in pairs:
        try:
            predicted, actual = pair
        except (TypeError, ValueError):
            invalid_pairs += 1
            continue
        try:
            float(predicted)
            float(actual)
        except (TypeError, ValueError):
            invalid_pairs += 1
            continue
        predicted_direction = _direction(predicted)
        actual_direction = _direction(actual)
        confusion[actual_direction][predicted_direction] += 1
        predicted_counts[predicted_direction] += 1
        actual_counts[actual_direction] += 1
        valid_pairs.append((predicted_direction, actual_direction))

    directional_pairs = [
        (predicted, actual)
        for predicted, actual in valid_pairs
        if predicted in {"up", "down"} and actual in {"up", "down"}
    ]
    reverse_pairs = [
        pair for pair in directional_pairs if pair[0] != pair[1]
    ]
    mature_n = sum(
        int(value) for key, value in (label_state_counts or {}).items()
        if key == "mature"
    )
    label_states = dict(sorted((label_state_counts or {}).items()))
    return {
        "requested_denominator": requested,
        "scored_denominator": len(valid_pairs),
        "invalid_pair_n": invalid_pairs,
        "scored_coverage": len(valid_pairs) / requested if requested else None,
        "mature_label_n": mature_n,
        "label_state_counts": label_states,
        "confusion_actual_rows_predicted_columns": confusion,
        "predicted_direction_counts": {key: predicted_counts[key] for key in _DIRECTIONS},
        "actual_direction_counts": {key: actual_counts[key] for key in _DIRECTIONS},
        "directional_denominator": len(directional_pairs),
        "reverse_n": len(reverse_pairs),
        "reverse_rate": (
            len(reverse_pairs) / len(directional_pairs)
            if directional_pairs else None
        ),
        "reverse_side_counts": {
            "predicted_up_actual_down": sum(
                predicted == "up" and actual == "down"
                for predicted, actual in reverse_pairs
            ),
            "predicted_down_actual_up": sum(
                predicted == "down" and actual == "up"
                for predicted, actual in reverse_pairs
            ),
        },
        "diagnostic_status": "descriptive_only",
        "effect_status": "not_confirmed",
    }


__all__ = ["build_direction_diagnostics"]
