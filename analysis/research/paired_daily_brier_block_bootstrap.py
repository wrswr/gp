"""Exploratory date-block bootstrap for paired daily Brier differences.

The unit of resampling is a trading date, not an individual stock.  This
module returns an auditable exploratory artifact only; it never upgrades a
production gate or claims statistical confirmation without an external review
record.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
import random
import re
from typing import Any

from research.knowledge_graph.contracts import sha256_json


SCHEMA_VERSION = "paired-daily-brier-block-bootstrap-v1"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def _percentile(values: list[float], probability: float) -> float:
    if not values:
        raise ValueError("bootstrap_values_empty")
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def bootstrap_daily_brier_delta(
    daily_deltas: Iterable[Mapping[str, Any]],
    *,
    seed: int,
    block_days: int,
    replicates: int = 10_000,
    method_spec: Mapping[str, Any],
    independent_review: Mapping[str, Any] | None = None,
    mde: float | None = None,
) -> dict[str, Any]:
    """Return an exploratory date-block bootstrap report."""
    rows = [dict(item) for item in daily_deltas]
    reasons: list[str] = []
    if isinstance(seed, bool) or not isinstance(seed, int):
        reasons.append("seed_invalid")
    if isinstance(block_days, bool) or not isinstance(block_days, int) or block_days < 3:
        reasons.append("block_length_must_be_at_least_three_sessions")
    if isinstance(replicates, bool) or not isinstance(replicates, int) or replicates < 10_000:
        reasons.append("bootstrap_replicates_below_preregistered_minimum")
    spec = dict(method_spec) if isinstance(method_spec, Mapping) else {}
    if not isinstance(spec.get("method_id"), str) or not spec["method_id"].strip() or not isinstance(spec.get("version"), str) or not spec["version"].strip():
        reasons.append("method_version_missing")
    if spec.get("estimand") != "mean_daily_brier_m1_minus_m0":
        reasons.append("estimand_mismatch")
    normalized: list[dict[str, Any]] = []
    prior_date = None
    for row in rows:
        day = row.get("trade_date")
        delta = _finite(row.get("delta_brier"))
        paired_n = row.get("paired_n")
        if not isinstance(day, str) or not _DATE_RE.fullmatch(day):
            reasons.append("date_invalid")
            continue
        if prior_date is not None and day <= prior_date:
            reasons.append("dates_not_strictly_increasing")
        prior_date = day
        if delta is None:
            reasons.append("delta_nonfinite")
            continue
        if isinstance(paired_n, bool) or not isinstance(paired_n, int) or paired_n < 1:
            reasons.append("paired_denominator_invalid")
            continue
        normalized.append({"trade_date": day, "delta_brier": delta, "paired_n": paired_n})
    if len(normalized) < block_days:
        reasons.append("insufficient_independent_dates_for_block_length")
    if reasons:
        return {
            "schema_version": SCHEMA_VERSION,
            "status": "not_confirmed",
            "inference_status": "not_confirmed",
            "reason_codes": sorted(set(reasons)),
            "daily_date_n": len(normalized),
            "paired_row_n": sum(item["paired_n"] for item in normalized),
            "method_sha256": sha256_json(spec),
            "input_sha256": sha256_json(normalized),
            "report": None,
        }
    values = [item["delta_brier"] for item in normalized]
    observed = sum(values) / len(values)
    rng = random.Random(seed)
    n = len(values)
    start_max = n - block_days
    bootstrap_means: list[float] = []
    for _ in range(replicates):
        sample: list[float] = []
        while len(sample) < n:
            start = rng.randrange(start_max + 1)
            sample.extend(values[start:start + block_days])
        bootstrap_means.append(sum(sample[:n]) / n)
    ci = [_percentile(bootstrap_means, 0.025), _percentile(bootstrap_means, 0.975)]
    review = dict(independent_review) if isinstance(independent_review, Mapping) else None
    inference_status = "exploratory_only"
    if review is not None and review.get("status") != "approved":
        inference_status = "pending_review"
    report = {
        "schema_version": SCHEMA_VERSION,
        "status": "exploratory_only",
        "inference_status": inference_status,
        "estimand": "mean_daily_brier_m1_minus_m0",
        "observed_delta_brier": observed,
        "percentile_ci_95": ci,
        "daily_date_n": len(normalized),
        "independent_date_n": len(normalized),
        "paired_row_n": sum(item["paired_n"] for item in normalized),
        "block_days": block_days,
        "bootstrap_replicates": replicates,
        "seed": seed,
        "mde": mde if _finite(mde) is not None else None,
        "method_id": spec["method_id"],
        "method_version": spec["version"],
        "method_sha256": sha256_json(spec),
        "input_sha256": sha256_json(normalized),
        "daily_rows": normalized,
        "limitations": [
            "Exploratory only until independent statistical review is approved",
            "Date blocks, not stocks, are resampled; this is not a mature-label or business-effect decision",
            "No production score, recommendation, probability calibration or trading change",
        ],
    }
    report["report_sha256"] = sha256_json({key: value for key, value in report.items() if key != "report_sha256"})
    return {"schema_version": SCHEMA_VERSION, "status": "exploratory_only", "inference_status": inference_status, "report": report}


__all__ = ["SCHEMA_VERSION", "bootstrap_daily_brier_delta"]
