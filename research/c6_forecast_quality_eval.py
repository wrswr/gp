"""Point-in-time-aware forecast quality metrics for frozen forecast snapshots.

This module evaluates already-recorded numeric forecasts against matching
matured labels. It does not generate forecasts, access a provider/database,
fit a model, or turn ranks into probabilities.
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Any, Mapping, Sequence


class ForecastEvaluationError(ValueError):
    pass


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ForecastEvaluationError(f"{name}_not_numeric")
    number = float(value)
    if not math.isfinite(number):
        raise ForecastEvaluationError(f"{name}_not_finite")
    return number


def _direction(value: float) -> int:
    return 1 if value > 0 else (-1 if value < 0 else 0)


def evaluate_frozen_run(run: Mapping[str, Any], horizons: Sequence[str] = ("15", "30", "60")) -> dict[str, Any]:
    """Recompute forecast errors without dropping requested snapshot rows.

    For each horizon, every input snapshot contributes to the denominator and
    is classified as scored or a named non-scored state. Numeric metrics use
    only rows explicitly marked ``scored`` with finite stored predicted and
    actual percentages. Percentages are measured in percentage points.
    """
    if not isinstance(run, Mapping):
        raise ForecastEvaluationError("run_not_object")
    snapshots = run.get("snapshots")
    sample = run.get("sample")
    if not isinstance(snapshots, list) or not isinstance(sample, list):
        raise ForecastEvaluationError("snapshots_or_sample_missing")
    if not snapshots:
        raise ForecastEvaluationError("snapshots_empty")
    model = run.get("model_version", run.get("model"))
    if not isinstance(model, str) or not model.strip():
        raise ForecastEvaluationError("model_version_missing")
    sample_codes = set()
    for item in sample:
        if not isinstance(item, Mapping) or not isinstance(item.get("code"), str) or not item["code"].strip():
            raise ForecastEvaluationError("sample_code_invalid")
        if item["code"] in sample_codes:
            raise ForecastEvaluationError("sample_code_duplicate")
        sample_codes.add(item["code"])
    if not sample_codes:
        raise ForecastEvaluationError("sample_empty")
    normalized_horizons = tuple(str(x) for x in horizons)
    if not normalized_horizons or len(set(normalized_horizons)) != len(normalized_horizons):
        raise ForecastEvaluationError("horizons_invalid")
    if any(not h.isdigit() or int(h) <= 0 for h in normalized_horizons):
        raise ForecastEvaluationError("horizons_invalid")

    seen: set[tuple[str, str]] = set()
    for index, snapshot in enumerate(snapshots):
        if not isinstance(snapshot, Mapping):
            raise ForecastEvaluationError(f"snapshot_{index}_invalid")
        code, anchor = snapshot.get("code"), snapshot.get("anchor_at")
        if not isinstance(code, str) or code not in sample_codes:
            raise ForecastEvaluationError(f"snapshot_{index}_outside_sample")
        if not isinstance(anchor, str) or not anchor.strip():
            raise ForecastEvaluationError(f"snapshot_{index}_anchor_missing")
        key = (code, anchor)
        if key in seen:
            raise ForecastEvaluationError("snapshot_key_duplicate")
        seen.add(key)
        evaluation = snapshot.get("evaluation")
        if not isinstance(evaluation, Mapping):
            raise ForecastEvaluationError(f"snapshot_{index}_evaluation_missing")

    requested_slots_raw = run.get("requested_slots")
    requested_slots: set[tuple[str, str]] | None = None
    if requested_slots_raw is not None:
        if not isinstance(requested_slots_raw, list) or not requested_slots_raw:
            raise ForecastEvaluationError("requested_slots_invalid")
        requested_slots = set()
        for index, item in enumerate(requested_slots_raw):
            if (not isinstance(item, Mapping) or
                    set(item) != {"code", "anchor_at"} or
                    not isinstance(item.get("code"), str) or
                    item["code"] not in sample_codes or
                    not isinstance(item.get("anchor_at"), str) or
                    not item["anchor_at"].strip()):
                raise ForecastEvaluationError(f"requested_slot_{index}_invalid")
            key = (item["code"], item["anchor_at"])
            if key in requested_slots:
                raise ForecastEvaluationError("requested_slot_key_duplicate")
            requested_slots.add(key)
        if not seen.issubset(requested_slots):
            raise ForecastEvaluationError("snapshot_outside_requested_slots")
        requested_denominator = len(requested_slots)
        missing_snapshot_count = len(requested_slots - seen)
    else:
        # Older evidence contains only observed snapshots, so its full
        # requested denominator cannot be reconstructed after omissions.
        requested_denominator = len(snapshots)
        missing_snapshot_count = None

    output: dict[str, Any] = {
        "schema_version": "lumo-c6-forecast-quality-eval-v1",
        # This evaluator only recomputes supplied snapshots and labels. It
        # does not authenticate their provenance or enforce the prospective
        # confirmation protocol, so its output must never imply acceptance.
        "status": "exploratory_metrics_only",
        "effect_status": "not_confirmed",
        "acceptance_status": "not_accepted",
        "claims_real_lumo_effect": False,
        "source_authenticity_verified": False,
        "confirmation_window_verified": False,
        "model_version": model.strip(),
        "date": run.get("date"),
        "sample_security_count": len(sample_codes),
        "requested_snapshot_denominator": requested_denominator,
        "provided_snapshot_count": len(snapshots),
        "missing_snapshot_count": missing_snapshot_count,
        "requested_slot_contract_status": (
            "caller_declared" if requested_slots is not None else "not_provided"
        ),
        "horizons": {},
        "accuracy_scope": "frozen_forecast_snapshot_quality_only",
    }
    for horizon in normalized_horizons:
        state_counts: Counter[str] = Counter()
        scored: list[tuple[float, float]] = []
        excluded_reason_counts: Counter[str] = Counter()
        if missing_snapshot_count:
            state_counts["forecast_snapshot_missing"] = missing_snapshot_count
            excluded_reason_counts["forecast_snapshot_missing"] = missing_snapshot_count
        for snapshot in snapshots:
            evaluation = snapshot["evaluation"].get(horizon)
            if not isinstance(evaluation, Mapping):
                state_counts["missing_horizon_record"] += 1
                excluded_reason_counts["missing_horizon_record"] += 1
                continue
            status = evaluation.get("status")
            if not isinstance(status, str) or not status.strip():
                state_counts["invalid_status"] += 1
                excluded_reason_counts["invalid_status"] += 1
                continue
            if status != "scored":
                state_counts[status] += 1
                excluded_reason_counts[status] += 1
                continue
            try:
                predicted = _finite_number(evaluation.get("predicted_pct"), "predicted_pct")
                actual = _finite_number(evaluation.get("actual_pct"), "actual_pct")
            except ForecastEvaluationError as exc:
                state_counts[str(exc)] += 1
                excluded_reason_counts[str(exc)] += 1
                continue
            scored.append((predicted, actual))
            state_counts["scored"] += 1

        if scored:
            errors = [predicted - actual for predicted, actual in scored]
            mae = math.fsum(abs(x) for x in errors) / len(errors)
            rmse = math.sqrt(math.fsum(x*x for x in errors) / len(errors))
            zero_errors = [actual for _, actual in scored]
            zero_mae = math.fsum(abs(x) for x in zero_errors) / len(zero_errors)
            zero_rmse = math.sqrt(math.fsum(x*x for x in zero_errors) / len(zero_errors))
            directional = [( _direction(predicted), _direction(actual)) for predicted, actual in scored
                            if _direction(predicted) != 0 and _direction(actual) != 0]
            directional_accuracy = (
                sum(predicted == actual for predicted, actual in directional) / len(directional)
                if directional else None
            )
        else:
            mae = rmse = zero_mae = zero_rmse = directional_accuracy = None
            directional = []
        output["horizons"][horizon] = {
            "requested_denominator": requested_denominator,
            "scored_denominator": len(scored),
            "coverage": len(scored) / requested_denominator,
            "state_counts": dict(sorted(state_counts.items())),
            "excluded_reason_counts": dict(sorted(excluded_reason_counts.items())),
            "mae_pp": mae,
            "rmse_pp": rmse,
            "zero_return_baseline_mae_pp": zero_mae,
            "zero_return_baseline_rmse_pp": zero_rmse,
            "directional_accuracy_nonzero_only": directional_accuracy,
            "directional_denominator": len(directional),
            "uncertainty_estimate": None,
            "uncertainty_note": "not estimated; requires multiple independent forecast dates",
        }
    return output
