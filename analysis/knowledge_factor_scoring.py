"""Dynamic knowledge-graph score correction.

This module is deliberately independent of the legacy scorer's hard-coded
factor list.  A caller supplies the factor observations available for the
current anchor and, optionally, an immutable weight snapshot.  Missing,
future, conflicting, or unverified observations are retained in the audit
result but contribute zero points.

The correction is a bounded delta to an existing score.  It is not a
probability and it does not replace the baseline technical/fundamental
scorer.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Mapping, Sequence


SCHEMA_VERSION = "knowledge-score-correction-v1"
_ACTIVE_STATUSES = frozenset({"approved", "online"})
_TRIAL_STATUS = "trial"
_DIRECTIONS = {"up": 1.0, "positive": 1.0, "bullish": 1.0,
               "down": -1.0, "negative": -1.0, "bearish": -1.0,
               "flat": 0.0, "neutral": 0.0, "unknown": 0.0}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _number(value: Any, *, default: float | None = None) -> float | None:
    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _direction(value: Any) -> float | None:
    number = _number(value)
    if number is not None:
        if number > 0:
            return 1.0
        if number < 0:
            return -1.0
        return 0.0
    key = str(value or "").strip().lower()
    return _DIRECTIONS.get(key)


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _recency_multiplier(observation: Mapping[str, Any], anchor: datetime | None) -> tuple[float, str | None]:
    available = _time(observation.get("available_at") or observation.get("knowledge_at"))
    if anchor is not None and available is not None and available > anchor:
        return 0.0, "available_after_anchor"
    valid_to = _time(observation.get("valid_to"))
    if anchor is not None and valid_to is not None and anchor > valid_to:
        return 0.0, "factor_expired"
    if anchor is None or available is None:
        return 1.0, None
    age_days = max(0.0, (anchor - available).total_seconds() / 86400.0)
    half_life = _clamp(_number(observation.get("half_life_days"), default=45.0) or 45.0, 1.0, 3650.0)
    return math.exp(-math.log(2.0) * age_days / half_life), None


def _weight_map(snapshot: Mapping[str, Any] | None) -> tuple[dict[str, float], dict[str, Mapping[str, Any]]]:
    if not isinstance(snapshot, Mapping):
        return {}, {}
    raw = snapshot.get("weights") if isinstance(snapshot.get("weights"), Mapping) else snapshot
    weights = {}
    for key, value in raw.items():
        numeric = _number(value)
        if numeric is not None and numeric > 0:
            weights[str(key)] = numeric
    performance = snapshot.get("performance") if isinstance(snapshot.get("performance"), Mapping) else {}
    return weights, {str(key): value for key, value in performance.items() if isinstance(value, Mapping)}


def compute_knowledge_correction(
    observations: Sequence[Mapping[str, Any]] | None,
    *,
    weight_snapshot: Mapping[str, Any] | None = None,
    anchor_at: str | datetime | None = None,
    max_total_delta: float = 15.0,
    max_factor_delta: float = 6.0,
    allow_trial: bool = False,
) -> dict[str, Any]:
    """Compute a bounded, auditable correction from dynamic observations.

    Observations are accepted by factor id, not by a fixed category list.  A
    factor must be available, PIT-valid, active/approved (or explicitly trial
    enabled), and carry a finite confidence.  The weight snapshot is optional;
    when absent, observation-level weights are normalized for this request.
    """
    rows = observations if isinstance(observations, Sequence) and not isinstance(observations, (str, bytes)) else []
    anchor = _time(anchor_at) if isinstance(anchor_at, str) else (
        anchor_at.astimezone(timezone.utc) if isinstance(anchor_at, datetime) and anchor_at.tzinfo else anchor_at
    )
    snapshot_weights, performance = _weight_map(weight_snapshot)
    accepted: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, Mapping):
            excluded.append({"reason": "observation_not_object"})
            continue
        factor_id = str(raw.get("factor_id") or raw.get("id") or "").strip()
        if not factor_id:
            excluded.append({"reason": "factor_id_missing"})
            continue
        availability = str(raw.get("availability") or raw.get("data_status") or "unknown").strip().lower()
        if availability != "available":
            excluded.append({"factor_id": factor_id, "reason": f"availability_{availability}"})
            continue
        if raw.get("pit_valid") is not True:
            excluded.append({"factor_id": factor_id, "reason": "pit_not_verified"})
            continue
        status = str(raw.get("factor_status") or raw.get("status") or "unknown").strip().lower()
        if status not in _ACTIVE_STATUSES and not (allow_trial and status == _TRIAL_STATUS):
            excluded.append({"factor_id": factor_id, "reason": f"factor_status_{status}"})
            continue
        direction = _direction(raw.get("direction"))
        confidence = _number(raw.get("confidence"))
        strength = _number(raw.get("strength"), default=1.0)
        if direction is None or confidence is None or strength is None:
            excluded.append({"factor_id": factor_id, "reason": "direction_strength_confidence_invalid"})
            continue
        recency, recency_reason = _recency_multiplier(raw, anchor)
        if recency_reason:
            excluded.append({"factor_id": factor_id, "reason": recency_reason})
            continue
        base_weight = snapshot_weights.get(factor_id, _number(raw.get("weight") or raw.get("prior_weight"), default=1.0) or 1.0)
        perf = performance.get(factor_id) or raw.get("performance")
        performance_multiplier = 1.0
        if isinstance(perf, Mapping):
            edge = _number(perf.get("edge"))
            hit_rate = _number(perf.get("hit_rate"))
            if edge is not None:
                performance_multiplier = _clamp(1.0 + 0.5 * _clamp(edge, -1.0, 1.0), 0.5, 1.5)
            elif hit_rate is not None:
                performance_multiplier = _clamp(0.5 + _clamp(hit_rate, 0.0, 1.0), 0.5, 1.5)
        source_confidence = _clamp(_number(raw.get("source_confidence"), default=1.0) or 1.0, 0.0, 1.0)
        accepted.append({
            "factor_id": factor_id,
            "factor_type": str(raw.get("factor_type") or raw.get("category") or "unknown"),
            "direction": direction,
            "confidence": _clamp(confidence, 0.0, 1.0),
            "strength": _clamp(strength, 0.0, 1.0),
            "source_confidence": source_confidence,
            "recency_multiplier": recency,
            "performance_multiplier": performance_multiplier,
            "weight": max(0.0, float(base_weight)),
            "conflict_group": str(raw.get("conflict_group") or raw.get("conflict_group_id") or factor_id),
        })

    if not accepted:
        return {
            "schema_version": SCHEMA_VERSION, "status": "no_eligible_factors", "delta": 0.0,
            "observed_count": len(rows), "eligible_count": 0,
            "unknown_count": len(excluded), "conflict_count": 0,
            "factor_contributions": [], "excluded": excluded,
        }

    weight_sum = sum(item["weight"] for item in accepted) or float(len(accepted))
    for item in accepted:
        item["raw_contribution"] = (
            item["direction"] * item["confidence"] * item["strength"]
            * item["source_confidence"] * item["recency_multiplier"]
            * item["performance_multiplier"] * item["weight"] / weight_sum
        )

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in accepted:
        grouped.setdefault(item["conflict_group"], []).append(item)
    conflict_count = 0
    for group in grouped.values():
        signs = {1 if item["raw_contribution"] > 0 else -1 for item in group if item["raw_contribution"] != 0}
        group_delta = sum(item["raw_contribution"] for item in group)
        if len(signs) > 1:
            conflict_count += 1
            positive = sum(item["raw_contribution"] for item in group if item["raw_contribution"] > 0)
            negative = abs(sum(item["raw_contribution"] for item in group if item["raw_contribution"] < 0))
            conflict_ratio = min(positive, negative) / max(positive, negative, 1e-12)
            group_delta *= 1.0 - 0.5 * conflict_ratio
        per_item = group_delta / len(group)
        for item in group:
            item["delta"] = _clamp(per_item * max_total_delta, -max_factor_delta, max_factor_delta)

    delta = _clamp(sum(item["delta"] for item in accepted), -max_total_delta, max_total_delta)
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "applied" if delta else "neutral",
        "delta": round(delta, 4),
        "observed_count": len(rows), "eligible_count": len(accepted),
        "unknown_count": len(excluded), "conflict_count": conflict_count,
        "factor_contributions": [
            {key: (round(value, 6) if isinstance(value, float) else value)
             for key, value in item.items() if key != "raw_contribution"}
            for item in accepted
        ],
        "excluded": excluded,
    }


def update_weight_snapshot(
    snapshot: Mapping[str, Any] | None,
    matured_outcomes: Sequence[Mapping[str, Any]] | None,
    *,
    prior_strength: float = 8.0,
) -> dict[str, Any]:
    """Create a new candidate weight snapshot from matured, point-in-time outcomes.

    The input snapshot is never mutated.  Flat/immature/missing outcomes are
    excluded.  A caller may persist the returned snapshot as a new immutable
    factor-weight record after its own trial gate.
    """
    base_weights, old_performance = _weight_map(snapshot)
    rows = matured_outcomes if isinstance(matured_outcomes, Sequence) else []
    stats: dict[str, dict[str, float]] = {}
    for row in rows:
        if not isinstance(row, Mapping) or str(row.get("status") or "").lower() != "matured":
            continue
        factor_id = str(row.get("factor_id") or "").strip()
        predicted = _direction(row.get("predicted_direction"))
        actual = _direction(row.get("actual_direction"))
        if not factor_id or predicted in (None, 0.0) or actual in (None, 0.0):
            continue
        item = stats.setdefault(factor_id, {"samples": 0.0, "hits": 0.0})
        item["samples"] += 1.0
        item["hits"] += 1.0 if predicted == actual else 0.0
    weights = dict(base_weights)
    for factor_id, item in stats.items():
        base = weights.get(factor_id, 1.0)
        hit_rate = (item["hits"] + prior_strength * 0.5) / (item["samples"] + prior_strength)
        weights[factor_id] = base * _clamp(0.5 + hit_rate, 0.5, 1.5)
    total = sum(value for value in weights.values() if value > 0) or 1.0
    weights = {key: round(value / total, 8) for key, value in weights.items() if value > 0}
    performance = dict(old_performance)
    for factor_id, item in stats.items():
        performance[factor_id] = {
            "samples": int(item["samples"]),
            "hits": int(item["hits"]),
            "hit_rate": round(item["hits"] / item["samples"], 6) if item["samples"] else None,
        }
    return {
        "schema_version": "knowledge-factor-weight-candidate-v1",
        "status": "candidate",
        "weights": weights,
        "performance": performance,
        "updated_factor_count": len(stats),
        "matured_outcome_count": sum(int(item["samples"]) for item in stats.values()),
    }


__all__ = ["SCHEMA_VERSION", "compute_knowledge_correction", "update_weight_snapshot"]
