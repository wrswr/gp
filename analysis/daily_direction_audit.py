"""Fail-closed, slot-complete direction audit for archived daily forecasts.

The audit is intentionally separate from the existing scored-pair diagnostic.
It preserves every requested slot and distinguishes label maturity, forecast
availability, abstention, and a valid paired direction.  It never fetches
data, fills missing values, or changes a formal score/recommendation.
"""
from __future__ import annotations

from collections import Counter
from math import isfinite
from typing import Any, Iterable, Mapping


_DIRECTIONS = ("up", "down", "flat")
_KNOWN_LABEL_STATES = {"mature", "matured"}
_ABSTAIN_STATES = {"abstain", "abstained", "弃权"}
_UNAVAILABLE_STATES = {"unavailable", "missing", "error", "unknown", "not_confirmed"}


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _direction(value: Any, *, explicit: Any = None) -> str | None:
    if isinstance(explicit, str):
        token = explicit.strip().casefold()
        aliases = {
            "up": "up", "上涨": "up", "看涨": "up", "positive": "up",
            "down": "down", "下跌": "down", "看跌": "down", "negative": "down",
            "flat": "flat", "neutral": "flat", "横盘": "flat", "zero": "flat",
            "abstain": "abstain", "abstained": "abstain", "弃权": "abstain",
            "unknown": None, "unavailable": None, "missing": None,
        }
        if token in aliases:
            return aliases[token]
    number = _number(value)
    if number is None:
        return None
    if number > 0:
        return "up"
    if number < 0:
        return "down"
    return "flat"


def _state(row: Mapping[str, Any], *names: str, default: str) -> str:
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip():
            return str(value).strip().casefold()
    return default


def build_direction_audit(
    rows: Iterable[Mapping[str, Any]],
    *,
    requested_slots: int | None = None,
) -> dict[str, Any]:
    """Return a complete denominator audit from already archived slot rows.

    Accepted aliases keep the adapter usable with existing archive payloads:
    ``predicted_pp``/``predicted_return`` and ``actual_pp``/``actual_return``.
    A row with a mature label but no valid actual value is retained as
    ``mature_truth_unusable`` rather than being silently dropped.
    """
    raw_rows = list(rows)
    materialized = [row for row in raw_rows if isinstance(row, Mapping)]
    invalid_rows = len(raw_rows) - len(materialized)
    requested = len(raw_rows) if requested_slots is None else int(requested_slots)
    if requested < 0 or requested < len(raw_rows):
        raise ValueError("requested_slots_invalid")

    label_states: Counter[str] = Counter()
    forecast_states: Counter[str] = Counter()
    confusion = {actual: {predicted: 0 for predicted in _DIRECTIONS}
                 for actual in _DIRECTIONS}
    reverse = {"up_to_down": 0, "down_to_up": 0}
    counts: Counter[str] = Counter()
    seen_ids: set[str] = set()
    duplicate_slots = 0
    paired = 0
    mature_truth = 0
    mature_truth_unusable = 0
    if invalid_rows:
        counts["invalid_slot"] = invalid_rows

    for index, row in enumerate(materialized):
        slot_id = str(row.get("slot_id") or row.get("forecast_id") or index)
        if slot_id in seen_ids:
            duplicate_slots += 1
            counts["duplicate_slot"] += 1
        seen_ids.add(slot_id)

        label_state = _state(row, "label_state", "maturity_state", default="missing")
        forecast_state = _state(row, "forecast_state", "prediction_state", "status",
                                default="unknown")
        label_states[label_state] += 1
        forecast_states[forecast_state] += 1

        actual_value = row.get("actual_return", row.get("actual_pp", row.get("label_return")))
        predicted_value = row.get("predicted_return", row.get("predicted_pp", row.get("forecast_return")))
        actual = _direction(actual_value, explicit=row.get("actual_direction"))
        predicted = _direction(predicted_value, explicit=row.get("prediction_direction"))

        if label_state in _KNOWN_LABEL_STATES:
            if actual is None:
                mature_truth_unusable += 1
                counts["mature_truth_unusable"] += 1
            else:
                mature_truth += 1
        else:
            counts["label_unmatured" if label_state in {"pending", "immature", "unmatured"}
                   else "label_missing"] += 1

        if forecast_state in _ABSTAIN_STATES or predicted == "abstain":
            counts["forecast_abstain"] += 1
        elif forecast_state in _UNAVAILABLE_STATES or predicted is None:
            counts["forecast_unavailable"] += 1

        if label_state not in _KNOWN_LABEL_STATES or actual is None:
            continue
        if predicted not in _DIRECTIONS:
            continue
        paired += 1
        confusion[actual][predicted] += 1
        if actual in {"up", "down"} and predicted in {"up", "down"}:
            if actual != predicted:
                reverse["up_to_down" if predicted == "up" else "down_to_up"] += 1

    directional_pairs = sum(
        confusion[actual][predicted]
        for actual in ("up", "down")
        for predicted in ("up", "down")
    )
    reverse_n = reverse["up_to_down"] + reverse["down_to_up"]
    unknown_slots = max(requested - paired, 0)
    if requested < len(raw_rows):
        counts["requested_row_mismatch"] += requested - len(raw_rows)
    return {
        "schema_version": "lumo-daily-direction-audit-v1",
        "requested_slots": requested,
        "observed_rows": len(materialized),
        "invalid_slot_n": invalid_rows,
        "mature_truth_slots": mature_truth,
        "mature_truth_unusable_slots": mature_truth_unusable,
        "paired_direction_slots": paired,
        "unknown_slots": unknown_slots,
        "mature_truth_coverage": mature_truth / requested if requested else None,
        "paired_coverage": paired / requested if requested else None,
        "label_state_counts": dict(sorted(label_states.items())),
        "forecast_state_counts": dict(sorted(forecast_states.items())),
        "unpaired_reason_counts": dict(sorted(counts.items())),
        "confusion_actual_rows_predicted_columns": confusion,
        "directional_denominator": directional_pairs,
        "reverse_n": reverse_n,
        "reverse_rate": reverse_n / directional_pairs if directional_pairs else None,
        "reverse_side_counts": reverse,
        "duplicate_slot_n": duplicate_slots,
        "diagnostic_status": "descriptive_only",
        "effect_status": "not_confirmed",
    }


__all__ = ["build_direction_audit"]
