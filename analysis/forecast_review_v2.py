"""Versioned paired forecast review diagnostics; shadow only, never admission logic."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
import random
from typing import Any, Iterable, Mapping

SCHEMA_VERSION = "lumo-forecast-paired-review-v2"
NEUTRAL_BANDS_PP = (0.0, 0.5, 1.0, 1.5)
PRIMARY_SHADOW_BAND_PP = 1.5


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _classify(value: float, band_pp: float) -> str:
    if abs(value) <= band_pp:
        return "neutral"
    return "up" if value > 0 else "down"


def _canonical_sha(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _date_block_ci(rows: list[dict[str, Any]], band_pp: float, *, repetitions: int = 1000) -> dict[str, Any]:
    blocks: dict[str, list[float]] = {}
    for row in rows:
        momentum = _finite(row.get("momentum5_predicted_pp"))
        predicted = _finite(row.get("predicted_pp"))
        actual = _finite(row.get("actual_pp"))
        if momentum is None or predicted is None or actual is None:
            continue
        model_hit = _classify(predicted, band_pp) == _classify(actual, band_pp)
        baseline_hit = _classify(momentum, band_pp) == _classify(actual, band_pp)
        day = str(row.get("signal_date") or "unknown")
        blocks.setdefault(day, []).append(float(model_hit) - float(baseline_hit))
    if len(blocks) < 2:
        return {"status": "insufficient_date_blocks", "date_blocks": len(blocks), "ci95": None}
    seed = int(_canonical_sha(sorted((key, len(value)) for key, value in blocks.items()))[:16], 16)
    rng = random.Random(seed)
    dates = sorted(blocks)
    estimates: list[float] = []
    for _ in range(max(100, int(repetitions))):
        sampled = [dates[rng.randrange(len(dates))] for _ in dates]
        values = [value for day in sampled for value in blocks[day]]
        if values:
            estimates.append(sum(values) / len(values))
    estimates.sort()
    low_index = max(0, int(0.025 * (len(estimates) - 1)))
    high_index = min(len(estimates) - 1, int(0.975 * (len(estimates) - 1)))
    return {"status": "date_block_bootstrap_descriptive", "date_blocks": len(blocks),
            "repetitions": len(estimates), "ci95": [estimates[low_index], estimates[high_index]]}


def build_versioned_paired_review(
    rows: Iterable[Mapping[str, Any]],
    *,
    requested_denominator: int,
    neutral_bands_pp: tuple[float, ...] = NEUTRAL_BANDS_PP,
) -> dict[str, Any]:
    """Summarize only source-verified mature pairs and preserve every requested slot.

    Each input row is a previously validated archive slot with ``pair_status``
    equal to ``scored``, ``source_verified`` true, and predicted/actual return
    in percentage points. Missing or immature rows stay in the requested
    denominator. The optional 5-session momentum baseline is evaluated only
    on the exact subset carrying a frozen, same-snapshot momentum value.
    """
    raw = list(rows)
    requested = int(requested_denominator)
    if requested < len(raw) or requested < 0:
        raise ValueError("requested_denominator_invalid")
    bands = tuple(float(band) for band in neutral_bands_pp)
    if not bands or any(not math.isfinite(value) or value < 0 or value > 1.5 for value in bands):
        raise ValueError("neutral_band_must_be_within_zero_and_1_5pp")
    materialized = [dict(row) for row in raw if isinstance(row, Mapping)]
    reasons: Counter[str] = Counter()
    reasons["invalid_slot"] += len(raw) - len(materialized)
    key_counts: Counter[tuple[str, str, str]] = Counter()
    for index, row in enumerate(materialized):
        key_counts[(str(row.get("code") or ""), str(row.get("signal_date") or ""),
                    str(row.get("horizon") or index))] += 1
    valid: list[dict[str, Any]] = []
    momentum_unavailable: Counter[str] = Counter()
    for index, row in enumerate(materialized):
        key = (str(row.get("code") or ""), str(row.get("signal_date") or ""),
               str(row.get("horizon") or index))
        if key_counts[key] > 1:
            reasons["duplicate_pair_key"] += 1
            continue
        if row.get("pair_status") != "scored" or row.get("source_verified") is not True:
            reason = str(row.get("pair_reason") or row.get("label_state") or "pair_not_source_verified")
            reasons[reason] += 1
            continue
        predicted = _finite(row.get("predicted_pp"))
        actual = _finite(row.get("actual_pp"))
        if predicted is None or actual is None:
            reasons["paired_value_missing_or_invalid"] += 1
            continue
        momentum5 = _finite(row.get("momentum5_predicted_pp"))
        if momentum5 is None:
            momentum_unavailable[str(row.get("momentum5_status") or "momentum5_baseline_unavailable")] += 1
        valid.append({**row, "predicted_pp": predicted, "actual_pp": actual,
                      "momentum5_predicted_pp": momentum5})

    sensitivity: list[dict[str, Any]] = []
    for band in bands:
        confusion = {actual: {predicted: 0 for predicted in ("up", "down", "neutral")}
                     for actual in ("up", "down", "neutral")}
        predicted_counts: Counter[str] = Counter()
        actual_counts: Counter[str] = Counter()
        hits = 0
        directional_hits = directional_n = 0
        pure_directional_hits = pure_directional_n = 0
        flat_actual = flat_predicted = both_flat = one_side_flat = 0
        neutral_tp = predicted_neutral = actual_neutral = 0
        absolute_errors = []
        momentum_pairs = []
        for row in valid:
            predicted = _classify(row["predicted_pp"], band)
            actual = _classify(row["actual_pp"], band)
            confusion[actual][predicted] += 1
            predicted_counts[predicted] += 1
            actual_counts[actual] += 1
            hits += predicted == actual
            predicted_neutral += predicted == "neutral"
            actual_neutral += actual == "neutral"
            neutral_tp += predicted == "neutral" and actual == "neutral"
            if predicted != "neutral" and actual != "neutral":
                directional_n += 1
                directional_hits += predicted == actual
            raw_predicted = row["predicted_pp"]
            raw_actual = row["actual_pp"]
            flat_predicted += raw_predicted == 0
            flat_actual += raw_actual == 0
            both_flat += raw_predicted == 0 and raw_actual == 0
            one_side_flat += (raw_predicted == 0) != (raw_actual == 0)
            if raw_predicted != 0 and raw_actual != 0:
                pure_directional_n += 1
                pure_directional_hits += (raw_predicted > 0) == (raw_actual > 0)
            absolute_errors.append(abs(raw_predicted - raw_actual))
            momentum = row.get("momentum5_predicted_pp")
            if momentum is not None:
                momentum_class = _classify(momentum, band)
                momentum_pairs.append({
                    "row": row,
                    "model_hit": predicted == actual,
                    "momentum_hit": momentum_class == actual,
                    "pure_directional_pair": momentum != 0 and raw_actual != 0,
                    "momentum_pure_hit": (momentum > 0) == (raw_actual > 0),
                })
        common_n = len(momentum_pairs)
        model_common_hits = sum(item["model_hit"] for item in momentum_pairs)
        momentum_hits = sum(item["momentum_hit"] for item in momentum_pairs)
        wins = sum(item["model_hit"] and not item["momentum_hit"] for item in momentum_pairs)
        losses = sum(item["momentum_hit"] and not item["model_hit"] for item in momentum_pairs)
        ties = common_n - wins - losses
        baseline_ci_rows = [item["row"] for item in momentum_pairs]
        ci = _date_block_ci(baseline_ci_rows, band) if common_n else {
            "status": "no_common_momentum_pairs", "date_blocks": 0, "ci95": None,
        }
        sensitivity.append({
            "neutral_band_abs_pp": band,
            "valid_pair_denominator": len(valid),
            "coverage": len(valid) / requested if requested else None,
            "confusion_actual_rows_predicted_columns": confusion,
            "predicted_category_counts": {key: predicted_counts[key] for key in ("up", "down", "neutral")},
            "actual_category_counts": {key: actual_counts[key] for key in ("up", "down", "neutral")},
            "category_accuracy": hits / len(valid) if valid else None,
            "directional_denominator": directional_n,
            "directional_accuracy_non_neutral": directional_hits / directional_n if directional_n else None,
            "pure_directional_denominator": pure_directional_n,
            "pure_directional_hits": pure_directional_hits,
            "pure_directional_accuracy_nonzero_only": (
                pure_directional_hits / pure_directional_n if pure_directional_n else None
            ),
            "exact_flat_counts": {
                "predicted_flat": flat_predicted,
                "actual_flat": flat_actual,
                "both_flat": both_flat,
                "one_side_flat": one_side_flat,
            },
            "binary_50pct_reference_only": True,
            "neutral_precision": neutral_tp / predicted_neutral if predicted_neutral else None,
            "neutral_recall": neutral_tp / actual_neutral if actual_neutral else None,
            "neutral_actual_share_zero_change_baseline": actual_neutral / len(valid) if valid else None,
            "mae_pp": sum(absolute_errors) / len(absolute_errors) if absolute_errors else None,
            "momentum5_paired_denominator": common_n,
            "momentum5_paired_coverage": common_n / requested if requested else None,
            "model_category_hits_on_common_pairs": model_common_hits,
            "momentum5_category_hits_on_common_pairs": momentum_hits,
            "momentum5_pure_directional_denominator": sum(item["pure_directional_pair"] for item in momentum_pairs),
            "momentum5_pure_directional_hits": sum(
                item["momentum_pure_hit"] for item in momentum_pairs if item["pure_directional_pair"]
            ),
            "momentum5_pure_directional_accuracy_nonzero_only": (
                sum(item["momentum_pure_hit"] for item in momentum_pairs if item["pure_directional_pair"])
                / sum(item["pure_directional_pair"] for item in momentum_pairs)
                if any(item["pure_directional_pair"] for item in momentum_pairs) else None
            ),
            "model_wins_ties_losses": {"wins": wins, "ties": ties, "losses": losses},
            "paired_accuracy_difference_model_minus_momentum5": (
                model_common_hits / common_n - momentum_hits / common_n if common_n else None
            ),
            "paired_accuracy_difference_ci95_by_signal_date": ci,
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "diagnostic_status": "shadow_descriptive_only",
        "effect_status": "not_confirmed",
        "primary_shadow_neutral_band_abs_pp": PRIMARY_SHADOW_BAND_PP,
        "neutral_band_sensitivity": sensitivity,
        "requested_denominator": requested,
        "valid_pair_denominator": len(valid),
        "unpaired_reason_counts": dict(sorted((key, value) for key, value in reasons.items() if value)),
        "momentum5_unavailable_reason_counts": dict(sorted(momentum_unavailable.items())) ,
        "duplicate_pair_key_n": reasons["duplicate_pair_key"],
        "model_formula_or_admission_changed": False,
    }


__all__ = ["SCHEMA_VERSION", "NEUTRAL_BANDS_PP", "build_versioned_paired_review"]
