"""Confirmatory paired, date-cluster inference for frozen daily Rank IC series.

This module handles only the statistical layer. It does not authenticate data,
prove point-in-time availability, or turn retrospective/synthetic input into a
real Lumo performance claim. Those evidence gates are enforced elsewhere.
"""
from __future__ import annotations

from datetime import date
import math
from typing import Mapping, Sequence

import numpy as np


HORIZONS = ("1", "2", "3")
MIN_CONFIRMATION_SESSIONS = 252
MIN_BOOTSTRAP_REPLICATES = 10_000
MAX_CONFIRMATION_SESSIONS = 5_000
MAX_BOOTSTRAP_REPLICATES = 1_000_000
_BATCH_SIZE = 512
_MAX_INDEX_ELEMENTS = 1_048_576


class ConfirmatoryStatisticsError(ValueError):
    """Invalid or mismatched frozen daily metric inputs."""


def holm_adjust_pvalues(p_values: Mapping[str, float]) -> dict[str, float]:
    """Return Holm step-down adjusted p-values, preserving input keys."""
    if not isinstance(p_values, Mapping) or not p_values:
        raise ConfirmatoryStatisticsError("p_values_invalid")
    clean: dict[str, float] = {}
    for key, value in p_values.items():
        if (not isinstance(key, str) or not key
                or isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value)) or not 0.0 <= float(value) <= 1.0):
            raise ConfirmatoryStatisticsError("p_value_invalid")
        clean[key] = float(value)
    ordered = sorted(clean, key=lambda key: (clean[key], key))
    adjusted: dict[str, float] = {}
    running = 0.0
    count = len(ordered)
    for rank, key in enumerate(ordered):
        running = max(running, (count - rank) * clean[key])
        adjusted[key] = min(1.0, running)
    return {key: adjusted[key] for key in clean}


def _validate_dates(expected_dates: Sequence[str]) -> tuple[str, ...]:
    if (not isinstance(expected_dates, Sequence)
            or isinstance(expected_dates, (str, bytes, bytearray))
            or not expected_dates):
        raise ConfirmatoryStatisticsError("expected_dates_invalid")
    dates: list[str] = []
    for value in expected_dates:
        if not isinstance(value, str):
            raise ConfirmatoryStatisticsError("expected_date_invalid")
        try:
            canonical = date.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise ConfirmatoryStatisticsError("expected_date_invalid") from exc
        if canonical != value:
            raise ConfirmatoryStatisticsError("expected_date_invalid")
        dates.append(value)
    if dates != sorted(set(dates)):
        raise ConfirmatoryStatisticsError("expected_dates_not_unique_sorted")
    return tuple(dates)


def _validate_daily_values(values: Mapping[str, float], expected: set[str], label: str) -> None:
    if not isinstance(values, Mapping):
        raise ConfirmatoryStatisticsError(f"{label}_daily_metrics_invalid")
    keys = set(values)
    if keys - expected:
        raise ConfirmatoryStatisticsError(f"{label}_contains_unrequested_date")
    for day, value in values.items():
        if (not isinstance(day, str) or isinstance(value, bool)
                or not isinstance(value, (int, float)) or not math.isfinite(float(value))
                or not -1.0 <= float(value) <= 1.0):
            raise ConfirmatoryStatisticsError(f"{label}_daily_rank_ic_invalid")


def _paired_bootstrap(differences: np.ndarray, *, seed: int,
                      replicates: int) -> dict[str, float | int | str]:
    n = len(differences)
    observed = float(differences.mean())
    rng = np.random.default_rng(seed)
    bootstrap_means = np.empty(replicates, dtype=np.float64)
    batch_size = max(1, min(_BATCH_SIZE, _MAX_INDEX_ELEMENTS // n))
    for start in range(0, replicates, batch_size):
        stop = min(start + batch_size, replicates)
        indices = rng.integers(0, n, size=(stop - start, n))
        bootstrap_means[start:stop] = differences[indices].mean(axis=1)
    low, high = np.quantile(bootstrap_means, [0.025, 0.975])
    # Center the paired date-level null bootstrap at zero. The alternative is
    # predeclared as candidate Rank IC greater than its same-date baseline.
    null_means = bootstrap_means - observed
    p_value = (1.0 + float(np.count_nonzero(null_means >= observed))) / (replicates + 1.0)
    return {
        "sessions": n,
        "mean_paired_rank_ic_difference": observed,
        "bootstrap_ci95": [float(low), float(high)],
        "one_sided_p_value": p_value,
        "alternative": "candidate_greater_than_baseline",
        "cluster": "trading_date_paired",
        "replicates": replicates,
        "seed": seed,
        "bootstrap_batch_size": batch_size,
    }


def evaluate_confirmatory_daily_rank_ic(
    expected_dates: Sequence[str],
    daily_metrics: Mapping[str, Mapping[str, Mapping[str, float]]],
    *,
    seed: int,
    replicates: int = MIN_BOOTSTRAP_REPLICATES,
) -> dict[str, object]:
    """Compare candidate and baseline Rank IC on exact paired sessions.

    ``daily_metrics`` must have ``{"1": {"candidate": {date: value},
    "baseline": {date: value}}, ...}`` for all three horizons. Missing sessions
    remain visible and suppress inference; fewer than 252 sessions also
    suppress inference. The bootstrap is batched to cap temporary index memory.
    The function always leaves the real-effect/acceptance gates open.
    """
    dates = _validate_dates(expected_dates)
    if len(dates) > MAX_CONFIRMATION_SESSIONS:
        raise ConfirmatoryStatisticsError("confirmation_session_limit_exceeded")
    expected = set(dates)
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ConfirmatoryStatisticsError("seed_invalid")
    if (isinstance(replicates, bool) or not isinstance(replicates, int)
            or replicates < MIN_BOOTSTRAP_REPLICATES):
        raise ConfirmatoryStatisticsError("bootstrap_replicates_below_minimum")
    if replicates > MAX_BOOTSTRAP_REPLICATES:
        raise ConfirmatoryStatisticsError("bootstrap_replicates_limit_exceeded")
    if (not isinstance(daily_metrics, Mapping)
            or set(daily_metrics) != set(HORIZONS)):
        raise ConfirmatoryStatisticsError("horizon_set_invalid")

    per_horizon: dict[str, dict[str, object]] = {}
    raw_p: dict[str, float] = {}
    clean_pairs: dict[str, tuple[Mapping[str, float], Mapping[str, float]]] = {}
    for horizon in HORIZONS:
        pair = daily_metrics[horizon]
        if not isinstance(pair, Mapping) or set(pair) != {"candidate", "baseline"}:
            raise ConfirmatoryStatisticsError("paired_metric_fields_invalid")
        candidate, baseline = pair["candidate"], pair["baseline"]
        _validate_daily_values(candidate, expected, f"h{horizon}_candidate")
        _validate_daily_values(baseline, expected, f"h{horizon}_baseline")
        missing_candidate = sorted(expected - set(candidate))
        missing_baseline = sorted(expected - set(baseline))
        missing_pairs = sorted(set(missing_candidate) | set(missing_baseline))
        common = sorted(expected - set(missing_pairs))
        if not missing_pairs:
            clean_pairs[horizon] = (candidate, baseline)
        summary: dict[str, object] = {
            "requested_sessions": len(dates),
            "paired_sessions": len(common),
            "missing_candidate_dates": missing_candidate,
            "missing_baseline_dates": missing_baseline,
            "statistics_status": "not_run",
        }
        if missing_pairs:
            summary["statistics_status"] = "incomplete_paired_session_denominator"
        elif len(dates) < MIN_CONFIRMATION_SESSIONS:
            summary["statistics_status"] = "insufficient_confirmation_sessions"
        per_horizon[horizon] = summary

    if len(dates) >= MIN_CONFIRMATION_SESSIONS and len(clean_pairs) == len(HORIZONS):
        for horizon in HORIZONS:
            candidate, baseline = clean_pairs[horizon]
            diff = np.fromiter(
                (float(candidate[day]) - float(baseline[day]) for day in dates),
                dtype=np.float64, count=len(dates),
            )
            if not np.isfinite(diff).all():
                raise ConfirmatoryStatisticsError("paired_difference_nonfinite")
            inference = _paired_bootstrap(
                diff, seed=seed + int(horizon), replicates=replicates,
            )
            per_horizon[horizon].update(inference)
            per_horizon[horizon]["statistics_status"] = "computed"
            raw_p[horizon] = float(inference["one_sided_p_value"])
    elif len(dates) >= MIN_CONFIRMATION_SESSIONS:
        for horizon in HORIZONS:
            if per_horizon[horizon]["statistics_status"] == "not_run":
                per_horizon[horizon]["statistics_status"] = "incomplete_confirmatory_family"

    adjusted = holm_adjust_pvalues(raw_p) if len(raw_p) == len(HORIZONS) else {}
    for horizon, p_value in adjusted.items():
        per_horizon[horizon]["holm_adjusted_p_value"] = p_value
        per_horizon[horizon]["holm_family_size"] = len(raw_p)
    return {
        "schema_version": "lumo-c6-f4-confirmatory-daily-rank-ic-v1",
        "status": "exploratory_statistics_only",
        "effect_status": "not_confirmed",
        "acceptance_status": "not_accepted",
        "claims_real_lumo_effect": False,
        "confirmation_window_minimum_sessions": MIN_CONFIRMATION_SESSIONS,
        "requested_sessions": len(dates),
        "bootstrap": {
            "method": "paired_trading_date_cluster_percentile_ci_and_centered_one_sided_p",
            "minimum_replicates": MIN_BOOTSTRAP_REPLICATES,
            "replicates": replicates,
            "seed": seed,
            "max_index_elements_per_batch": _MAX_INDEX_ELEMENTS,
        },
        "multiple_testing": "Holm step-down over horizons with complete paired inference",
        "models": per_horizon,
    }
