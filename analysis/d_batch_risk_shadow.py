"""Offline, versioned D-batch factor and risk-rule shadow experiment.

This module is intentionally not imported by the production review path. It
requires a checksum-bound, QFQ source manifest; missing labels stay missing.
The CLI is `python -m analysis.d_batch_risk_shadow --input manifest.json
--output report.json --holdout-start YYYY-MM-DD`. The optional historical
weight fit is available only with `--weight-regression-diagnostic` and is an
unvalidated, offline shadow diagnostic.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from datetime import date, datetime, time as datetime_time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

FACTOR_NAMES = (
    "ret_3d", "ret_5d", "ma20_dist", "vol_ratio_5_20",
    "close_pos_20d", "atr14_ratio",
)
INPUT_SCHEMA = "d-risk-shadow-input-v1"
OUTPUT_SCHEMA = "d-risk-shadow-report-v2"
ROUND_TRIP_COST = 0.003


class RiskShadowInputError(ValueError):
    pass


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _day(value: Any, field: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise RiskShadowInputError(f"{field}_invalid") from exc


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _validate_bundle(bundle: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not isinstance(bundle, dict) or bundle.get("schema") != INPUT_SCHEMA:
        raise RiskShadowInputError("input_schema_invalid")
    manifest = bundle.get("manifest")
    rows = bundle.get("rows")
    if not isinstance(manifest, dict) or not isinstance(rows, list):
        raise RiskShadowInputError("manifest_or_rows_missing")
    if manifest.get("rows_sha256") != _sha(rows):
        raise RiskShadowInputError("rows_checksum_mismatch")
    batches = manifest.get("source_batches")
    if not isinstance(batches, list) or not batches:
        raise RiskShadowInputError("source_batches_missing")
    batch_map = {}
    for batch in batches:
        if not isinstance(batch, dict):
            raise RiskShadowInputError("source_batch_invalid")
        batch_id, digest = str(batch.get("batch_id") or ""), str(batch.get("payload_sha256") or "")
        if not batch_id or len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest.lower()):
            raise RiskShadowInputError("source_batch_reference_invalid")
        if batch.get("adjustment_mode") != "qfq" or batch.get("verified") is not True:
            raise RiskShadowInputError("source_batch_not_verified_qfq")
        batch_map[batch_id] = digest.lower()

    seen = set()
    normalized = []
    for index, raw in enumerate(rows):
        if not isinstance(raw, dict):
            raise RiskShadowInputError(f"row_{index}_invalid")
        code = str(raw.get("code") or "").strip()
        signal = _day(raw.get("signal_date"), f"row_{index}_signal_date")
        key = (code, signal.isoformat())
        if not code or key in seen:
            raise RiskShadowInputError(f"row_{index}_identity_missing_or_duplicate")
        seen.add(key)
        batch_id = str(raw.get("source_batch_id") or "")
        if batch_id not in batch_map or raw.get("source_payload_sha256") != batch_map[batch_id]:
            raise RiskShadowInputError(f"row_{index}_source_receipt_mismatch")
        if raw.get("adjustment_mode") != "qfq" or raw.get("source_verified") is not True:
            raise RiskShadowInputError(f"row_{index}_source_not_verified_qfq")
        for value_key, id_key, hash_key in (
            ("return_3d", "label_source_batch_id", "label_source_payload_sha256"),
            ("benchmark_return_3d", "benchmark_source_batch_id", "benchmark_source_payload_sha256"),
            ("primary_benchmark_return_3d", "primary_benchmark_source_batch_id", "primary_benchmark_source_payload_sha256"),
            ("secondary_benchmark_return_3d", "secondary_benchmark_source_batch_id", "secondary_benchmark_source_payload_sha256"),
        ):
            if _finite(raw.get(value_key)) is None:
                continue
            label_batch_id = str(raw.get(id_key) or "")
            if label_batch_id not in batch_map or raw.get(hash_key) != batch_map[label_batch_id]:
                raise RiskShadowInputError(f"row_{index}_{value_key}_label_receipt_mismatch")
        label_end = raw.get("label_end_date")
        if label_end is not None:
            label_day = _day(label_end, f"row_{index}_label_end_date")
            if label_day < signal:
                raise RiskShadowInputError(f"row_{index}_label_precedes_signal")
        normalized.append(dict(raw))
    cutoff = manifest.get("input_cutoff_at")
    try:
        parsed_cutoff = datetime.fromisoformat(str(cutoff).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise RiskShadowInputError("input_cutoff_at_invalid") from exc
    if parsed_cutoff.tzinfo is None or parsed_cutoff.utcoffset() is None:
        raise RiskShadowInputError("input_cutoff_timezone_missing")
    return manifest, normalized


def verify_local_ohlcv_receipts(bundle: dict[str, Any]) -> dict[str, Any]:
    """Verify every declared batch against this account's immutable local DB."""
    manifest, _ = _validate_bundle(bundle)
    from data_store import data_coverage_repo

    checked = []
    for ref in manifest["source_batches"]:
        try:
            metadata, bars = data_coverage_repo.load_observation_batch(str(ref["batch_id"]))
        except Exception as exc:  # noqa: BLE001 - report redacted, fail closed
            raise RiskShadowInputError("local_receipt_missing_or_unreadable") from exc
        contract_json = metadata.get("adjustment_contract_json")
        try:
            contract = json.loads(contract_json) if isinstance(contract_json, str) else {}
        except (TypeError, json.JSONDecodeError) as exc:
            raise RiskShadowInputError("local_receipt_adjustment_contract_invalid") from exc
        actual = {
            "batch_id": str(metadata.get("batch_id") or ""),
            "code": str(metadata.get("code") or "").zfill(6),
            "dataset": metadata.get("dataset"),
            "frequency": metadata.get("frequency"),
            "fetch_status": metadata.get("fetch_status"),
            "persist_status": metadata.get("persist_status"),
            "payload_sha256": metadata.get("payload_sha256"),
            "adjustment_mode": contract.get("adjustment_mode"),
            "observed_end": str(metadata.get("observed_end") or "")[:10],
        }
        if (actual["batch_id"] != str(ref["batch_id"])
                or actual["payload_sha256"] != str(ref["payload_sha256"]).lower()
                or actual["dataset"] != "ohlcv" or actual["frequency"] != "1d"
                or actual["fetch_status"] != "success" or actual["persist_status"] != "persisted"
                or actual["adjustment_mode"] != "qfq"
                or len(bars) != int(metadata.get("row_count") or -1)):
            raise RiskShadowInputError("local_receipt_content_or_qfq_contract_mismatch")
        if ref.get("code") is not None and str(ref["code"]).zfill(6) != actual["code"]:
            raise RiskShadowInputError("local_receipt_security_identity_mismatch")
        checked.append(actual)
    return {"verified": True, "checked_batch_count": len(checked), "batches": checked}


def _rank(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: (values[i], i))
    result = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start + 1
        while end < len(order) and values[order[end]] == values[order[start]]:
            end += 1
        average = (start + 1 + end) / 2.0
        for pos in range(start, end):
            result[order[pos]] = average
        start = end
    return result


def _corr(left: list[float], right: list[float]) -> float | None:
    if len(left) != len(right) or len(left) < 3:
        return None
    x, y = _rank(left), _rank(right)
    mx, my = sum(x) / len(x), sum(y) / len(y)
    xx = sum((v - mx) ** 2 for v in x)
    yy = sum((v - my) ** 2 for v in y)
    if xx <= 0 or yy <= 0:
        return 0.0
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(xx * yy)


def _beta_continued_fraction(a: float, b: float, x: float) -> float:
    max_iter, epsilon, floor = 250, 3e-14, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < floor:
        d = floor
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < floor:
            d = floor
        c = 1.0 + aa / c
        if abs(c) < floor:
            c = floor
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < floor:
            d = floor
        c = 1.0 + aa / c
        if abs(c) < floor:
            c = floor
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < epsilon:
            return h
    raise ArithmeticError("incomplete_beta_no_convergence")


def _regularized_beta(x: float, a: float, b: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    factor = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                      + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return factor * _beta_continued_fraction(a, b, x) / a
    return 1.0 - factor * _beta_continued_fraction(b, a, 1.0 - x) / b


def _student_t_two_sided(t_stat: float, degrees_of_freedom: int) -> float | None:
    if degrees_of_freedom <= 0:
        return None
    x = degrees_of_freedom / (degrees_of_freedom + t_stat * t_stat)
    try:
        return min(1.0, max(0.0, _regularized_beta(x, degrees_of_freedom / 2.0, 0.5)))
    except (ArithmeticError, OverflowError, ValueError):
        return None


def _hac_mean(values: list[float], lag: int = 3) -> tuple[float | None, float | None, float | None]:
    n = len(values)
    if not n:
        return None, None, None
    mean = sum(values) / n
    centered = [value - mean for value in values]
    long_run_variance = sum(value * value for value in centered) / n
    for k in range(1, min(lag, n - 1) + 1):
        gamma = sum(centered[i] * centered[i - k] for i in range(k, n)) / n
        weight = 1.0 - k / (lag + 1.0)
        long_run_variance += 2.0 * weight * gamma
    if not math.isfinite(long_run_variance) or long_run_variance < 0:
        return mean, None, None
    se = math.sqrt(long_run_variance / n)
    if se <= 1e-12:
        t_stat = 0.0 if abs(mean) <= 1e-12 else None
    else:
        t_stat = mean / se
    return mean, t_stat, _student_t_two_sided(t_stat, n - 1) if t_stat is not None else None


def _daily_ics(rows: list[dict[str, Any]], factor: str) -> list[float]:
    by_day: dict[str, list[tuple[float, float]]] = {}
    for row in rows:
        factor_value = _finite(row.get(factor))
        outcome = _finite(row.get("return_3d"))
        if factor_value is not None and outcome is not None:
            by_day.setdefault(str(row["signal_date"]), []).append((factor_value, outcome))
    values = []
    for day in sorted(by_day):
        pairs = by_day[day]
        if len(pairs) < 3:
            continue
        corr = _corr([p[0] for p in pairs], [p[1] for p in pairs])
        if corr is not None:
            values.append(corr)
    return values


def _bh_adjust(p_values: dict[str, float | None]) -> dict[str, float | None]:
    valid = sorted(((p, name) for name, p in p_values.items() if p is not None), key=lambda item: (item[0], item[1]))
    # The preregistered family is always the six named factors. Missing factors
    # remain unknown and do not silently reduce the correction denominator.
    m = len(FACTOR_NAMES)
    adjusted: dict[str, float | None] = {name: None for name in p_values}
    running = 1.0
    for index in range(len(valid) - 1, -1, -1):
        p, name = valid[index]
        rank = index + 1
        running = min(running, p * m / rank)
        adjusted[name] = min(1.0, max(0.0, running))
    return adjusted


def _regression_metrics(predicted: list[float], actual: list[float]) -> dict[str, Any]:
    if not predicted or len(predicted) != len(actual):
        return {"sample_count": 0, "mae": None, "rmse": None, "direction_hit_rate": None,
                "direction_sample_count": 0}
    errors = [prediction - outcome for prediction, outcome in zip(predicted, actual)]
    directional = [
        (prediction > 0.0) == (outcome > 0.0)
        for prediction, outcome in zip(predicted, actual)
        if abs(prediction) > 1e-12 and abs(outcome) > 1e-12
    ]
    return {
        "sample_count": len(actual),
        "mae": sum(abs(value) for value in errors) / len(errors),
        "rmse": math.sqrt(sum(value * value for value in errors) / len(errors)),
        "direction_hit_rate": sum(directional) / len(directional) if directional else None,
        "direction_sample_count": len(directional),
    }


def _weight_regression_diagnostic(
    train_rows: list[dict[str, Any]],
    holdout_rows: list[dict[str, Any]],
    selected_features: list[str],
    *,
    holdout_start: date,
    input_cutoff_at: str,
) -> dict[str, Any]:
    """Fit selected factors on matured, complete training rows only.

    The operation is descriptive research. Selection is supplied by the
    existing training-only HAC/BH/correlation path and no parameter is
    selected against holdout labels.
    """
    try:
        cutoff = datetime.fromisoformat(str(input_cutoff_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        cutoff_day = None
    else:
        cutoff_local = (cutoff.astimezone(ZoneInfo("Asia/Shanghai"))
                        if cutoff.tzinfo is not None and cutoff.utcoffset() is not None else None)
        cutoff_day = cutoff_local.date() if cutoff_local is not None else None
    if cutoff_day is None:
        return {"status": "blocked_input_cutoff_invalid", "coefficients": None, "holdout_metrics": None}

    feature_names = list(dict.fromkeys(selected_features))
    if any(name not in FACTOR_NAMES for name in feature_names):
        return {"status": "blocked_selected_feature_invalid", "coefficients": None, "holdout_metrics": None}
    if not feature_names:
        return {"status": "no_train_selected_features", "coefficients": None, "holdout_metrics": None,
                "training_common_sample_count": 0, "holdout_common_sample_count": 0}

    exclusions = {"missing_label_end_date": 0, "label_after_input_cutoff": 0,
                  "label_window_crosses_holdout": 0, "missing_return_or_feature": 0}

    def common(rows: list[dict[str, Any]], *, training: bool) -> list[tuple[dict[str, Any], list[float], float]]:
        accepted = []
        for row in rows:
            label_end_raw = row.get("label_end_date")
            if label_end_raw is None or str(label_end_raw).strip() == "":
                exclusions["missing_label_end_date"] += 1
                continue
            try:
                signal_day = _day(row.get("signal_date"), "weight_regression_signal_date")
                label_end = _day(label_end_raw, "weight_regression_label_end_date")
            except RiskShadowInputError:
                exclusions["missing_label_end_date"] += 1
                continue
            if (label_end < signal_day or signal_day > cutoff_day or label_end > cutoff_day
                    or (label_end == cutoff_day and cutoff_local.time() < datetime_time(15, 0))):
                exclusions["label_after_input_cutoff"] += 1
                continue
            if training:
                if signal_day >= holdout_start or label_end >= holdout_start:
                    exclusions["label_window_crosses_holdout"] += 1
                    continue
            elif signal_day < holdout_start:
                continue
            outcome = _finite(row.get("return_3d"))
            values = [_finite(row.get(name)) for name in feature_names]
            if outcome is None or any(value is None for value in values):
                exclusions["missing_return_or_feature"] += 1
                continue
            accepted.append((row, [float(value) for value in values], outcome))
        return accepted

    training = common(train_rows, training=True)
    evaluation = common(holdout_rows, training=False)
    training_n, evaluation_n = len(training), len(evaluation)
    minimum_training_n = len(feature_names) + 2  # intercept + factors + residual degree of freedom
    base = {
        "selected_features": feature_names,
        "training_candidate_count": len(train_rows),
        "holdout_candidate_count": len(holdout_rows),
        "training_common_sample_count": training_n,
        "holdout_common_sample_count": evaluation_n,
        "minimum_training_rows_for_estimability": minimum_training_n,
        "exclusion_counts": exclusions,
        "input_cutoff_at": str(input_cutoff_at),
        "input_cutoff_calendar_day_shanghai": cutoff_day.isoformat(),
        "training_standardization": "population_mean_and_sd_computed_on_training_common_samples_only",
        "holdout_labels_used_for_fitting_or_selection": False,
        "evidence_status": "unvalidated_shadow_diagnostic",
        "validated_research_conclusion": False,
        "source_receipts_require_local_verification": True,
    }
    if cutoff_day < holdout_start:
        return {**base, "status": "blocked_input_cutoff_precedes_holdout_start", "coefficients": None,
                "holdout_metrics": None, "baseline_metrics": None}
    if training_n < minimum_training_n:
        return {**base, "status": "insufficient_training_common_samples", "coefficients": None,
                "holdout_metrics": None, "baseline_metrics": None}
    if evaluation_n < 1:
        return {**base, "status": "insufficient_holdout_common_samples", "coefficients": None,
                "holdout_metrics": None, "baseline_metrics": None}

    import numpy as np

    train_matrix = np.asarray([sample[1] for sample in training], dtype=float)
    target_array = np.asarray([sample[2] for sample in training], dtype=float)
    means_array = train_matrix.mean(axis=0)
    standard_deviations_array = train_matrix.std(axis=0, ddof=0)
    if (not np.isfinite(means_array).all() or not np.isfinite(standard_deviations_array).all()
            or (standard_deviations_array <= 1e-12).any()):
        return {**base, "status": "singular_training_design", "coefficients": None,
                "holdout_metrics": None, "baseline_metrics": None}

    standardized_matrix = (train_matrix - means_array) / standard_deviations_array
    design = np.column_stack((np.ones(training_n, dtype=float), standardized_matrix))
    standardized_parameters_array, _residuals, rank, _singular_values = np.linalg.lstsq(
        design, target_array, rcond=None,
    )
    if int(rank) != len(feature_names) + 1 or not np.isfinite(standardized_parameters_array).all():
        return {**base, "status": "singular_training_design", "coefficients": None,
                "holdout_metrics": None, "baseline_metrics": None}

    means = means_array.tolist()
    standard_deviations = standard_deviations_array.tolist()
    standardized_parameters = standardized_parameters_array.tolist()
    target = target_array.tolist()

    original_slopes = [standardized_parameters[index + 1] / standard_deviations[index]
                       for index in range(len(feature_names))]
    original_intercept = standardized_parameters[0] - sum(
        slope * mean for slope, mean in zip(original_slopes, means)
    )
    coefficients = [{
        "feature": name,
        "training_mean_original_units": means[index],
        "training_population_sd_original_units": standard_deviations[index],
        "coefficient_per_training_standard_deviation": standardized_parameters[index + 1],
        "coefficient_per_original_feature_unit": original_slopes[index],
    } for index, name in enumerate(feature_names)]
    coefficients.insert(0, {
        "feature": "intercept",
        "coefficient_standardized_feature_space": standardized_parameters[0],
        "coefficient_original_feature_space": original_intercept,
    })

    holdout_actual = [sample[2] for sample in evaluation]
    holdout_predictions = []
    for _row, values, _outcome in evaluation:
        prediction = standardized_parameters[0] + sum(
            standardized_parameters[index + 1] * (values[index] - means[index]) / standard_deviations[index]
            for index in range(len(feature_names))
        )
        holdout_predictions.append(prediction)
    training_mean_baseline = sum(target) / training_n
    zero_baseline = [0.0] * evaluation_n
    mean_baseline = [training_mean_baseline] * evaluation_n
    return {
        **base,
        "status": "fit_diagnostic_unvalidated",
        "target": "return_3d",
        "fit_method": "training_only_numpy_lstsq_standardized_ols_with_intercept",
        "coefficients": coefficients,
        "holdout_metrics": _regression_metrics(holdout_predictions, holdout_actual),
        "baseline_metrics": {
            "zero_return": _regression_metrics(zero_baseline, holdout_actual),
            "training_mean_intercept_only": _regression_metrics(mean_baseline, holdout_actual),
        },
        "limitations": [
            "Descriptive historical regression only; coefficients are not validated production weights.",
            "No missing features or labels were imputed.",
            "Holdout labels are used only for the reported out-of-time metrics.",
            "Independent eligible sample and preregistration are still required before any decision use.",
        ],
    }


def _factor_results(train_rows: list[dict[str, Any]], holdout_rows: list[dict[str, Any]]) -> dict[str, Any]:
    metrics = {}
    p_values = {}
    train_daily = {}
    for factor in FACTOR_NAMES:
        daily = _daily_ics(train_rows, factor)
        train_daily[factor] = daily
        ic, t_stat, p_value = _hac_mean(daily, lag=3)
        metrics[factor] = {
            "train_daily_ic_mean": ic,
            "train_hac_t_two_sided": t_stat,
            "train_p_two_sided_student_t": p_value,
            "train_sessions": len(daily),
            "train_rows_with_label_and_factor": sum(
                _finite(row.get(factor)) is not None and _finite(row.get("return_3d")) is not None
                for row in train_rows
            ),
        }
        p_values[factor] = p_value
    q_values = _bh_adjust(p_values)
    for factor in FACTOR_NAMES:
        metrics[factor]["train_bh_q"] = q_values[factor]

    factor_pairs = {}
    eligible = []
    for factor in FACTOR_NAMES:
        item = metrics[factor]
        if (item["train_bh_q"] is not None and item["train_hac_t_two_sided"] is not None
                and item["train_daily_ic_mean"] is not None
                and item["train_bh_q"] <= 0.20
                and abs(item["train_hac_t_two_sided"]) >= 1.65
                and abs(item["train_daily_ic_mean"]) >= 0.05):
            eligible.append(factor)
    eligible.sort(key=lambda name: (-abs(metrics[name]["train_hac_t_two_sided"]), name))
    kept = []
    pruned = []
    for factor in eligible:
        conflict = None
        for prior in kept:
            left, right = [], []
            for row in train_rows:
                a, b = _finite(row.get(factor)), _finite(row.get(prior))
                if a is not None and b is not None:
                    left.append(a); right.append(b)
            corr = _corr(left, right)
            factor_pairs[f"{factor}:{prior}"] = corr
            if corr is not None and abs(corr) > 0.75:
                conflict = prior
                break
        if conflict is None:
            kept.append(factor)
        else:
            pruned.append({"factor": factor, "kept_factor": conflict, "reason": "train_abs_correlation_over_0.75"})

    for factor in kept:
        daily = _daily_ics(holdout_rows, factor)
        ic, t_stat, p_value = _hac_mean(daily, lag=3)
        metrics[factor]["holdout_daily_ic_mean"] = ic
        metrics[factor]["holdout_hac_t_two_sided"] = t_stat
        metrics[factor]["holdout_sessions"] = len(daily)
        metrics[factor]["holdout_p_two_sided_student_t"] = p_value
    return {
        "factor_metrics": metrics,
        "train_only_correlation_checks": factor_pairs,
        "train_selected_for_holdout": kept,
        "train_pruned": pruned,
        "selection_contract": {
            "family": list(FACTOR_NAMES), "hac_lag_signal_sessions": 3,
            "bh_q_max": 0.20, "abs_t_min": 1.65, "abs_ic_min": 0.05,
            "train_abs_correlation_prune": 0.75,
        },
    }


_RISK_TERMS = (
    "减持", "质押", "平仓", "退市", "立案", "处罚", "诉讼", "冻结", "违约",
    "纪律处分", "保留意见", "非标审计", "持续经营重大不确定性", "爆仓",
    "亏损", "逾期", "违规", "风险警示", "资金链", "债务重组",
)
_NEGATION_PREFIXES = (
    "不存在", "未发生", "未涉及", "不涉及", "否认", "已解除", "已撤销",
    "已撤回", "取消", "终止", "不再", "无需", "没有", "无",
)
_NEGATION_SUFFIXES = (
    "不存在", "未发生", "已解除", "已撤销", "已撤回", "已取消", "已终止", "不再",
)


def _term_is_negated(sentence: str, index: int, term: str) -> bool:
    before = sentence[max(0, index - 14):index]
    after = sentence[index + len(term):index + len(term) + 14]
    # Only explicit denial/status phrases count. Generic “未/不” is intentionally
    # excluded so “未披露减持计划” cannot be misreported as a clean announcement.
    direct_negation = any(
        re.search(re.escape(prefix) + r"[^，,。；;]{0,5}$", before)
        for prefix in _NEGATION_PREFIXES
    ) or any(
        re.match(r"^[^，,。；;]{0,5}" + re.escape(suffix), after) for suffix in _NEGATION_SUFFIXES
    )
    if direct_negation:
        return True

    # “未受过 A 处罚及 B 处罚和交易所纪律处分” applies to the coordinated
    # list in that clause. Stop the scope at punctuation or a contrast marker so
    # a later positive disclosure is not swallowed by the earlier denial.
    scope_before = sentence[max(0, index - 100):index]
    negation = re.search(r"(?:从未受过|未受过)", scope_before)
    if negation is not None:
        tail = scope_before[negation.end():]
        if len(tail) <= 80 and not re.search(r"[，,。；;]|但是|然而|不过|但", tail):
            return True
    return False


def _announcement_subject_is_issuer(sentence: str, row: dict[str, Any]) -> bool:
    # A discipline finding against a retained accounting firm is not an issuer
    # finding, even though the announcement sentence mentions “本公司”. Keep it
    # unknown unless a separate sentence directly attributes the event to issuer.
    if re.search(
        r"(?:本公司|公司)聘请的会计师事务所[^。！？；]*?(?:受到|遭受|被)",
        sentence,
    ):
        return False
    issuer_name = row.get("issuer_name")
    if isinstance(issuer_name, str) and issuer_name.strip() and issuer_name.strip() in sentence:
        return True
    return re.search(r"本公司|发行人|上市公司|公司", sentence) is not None


def _announcement_risk_state(row: dict[str, Any]) -> tuple[str, dict[str, int]]:
    """Classify verified announcement text available by this signal date."""
    if (row.get("announcement_window_complete") is not True
            or not isinstance(row.get("announcement_window_sha256"), str)
            or len(row["announcement_window_sha256"]) != 64):
        return "unknown", {"incomplete_180d_window": 1}
    announcements = row.get("announcements")
    if not isinstance(announcements, list):
        return "unknown", {"announcement_rows_missing": 1}
    signal_day = _day(row.get("signal_date"), "signal_date")
    observed = 0
    risk_hits = 0
    negated_hits = 0
    unknown_subject_hits = 0
    invalid = 0
    for item in announcements:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            invalid += 1
            continue
        try:
            published = _day(item.get("published_at"), "announcement_published_at")
        except RiskShadowInputError:
            invalid += 1
            continue
        if published > signal_day or (signal_day - published).days > 180:
            continue
        received_at = item.get("received_at")
        try:
            received_day = _day(received_at, "announcement_received_at")
        except RiskShadowInputError:
            invalid += 1
            continue
        if received_day > signal_day:
            continue
        observed += 1
        text = item["text"]
        sentences = [part for part in re.split(r"[。！？；\n]", text) if part]
        for sentence in sentences:
            issuer_subject = _announcement_subject_is_issuer(sentence, row)
            for term in _RISK_TERMS:
                start = 0
                while True:
                    index = sentence.find(term, start)
                    if index < 0:
                        break
                    if _term_is_negated(sentence, index, term):
                        negated_hits += 1
                    elif issuer_subject:
                        risk_hits += 1
                    else:
                        unknown_subject_hits += 1
                    start = index + len(term)
    if risk_hits:
        return "risk", {"risk_term_hits": risk_hits, "negated_risk_hits": negated_hits, "in_window_items": observed}
    if unknown_subject_hits:
        return "unknown", {
            "unknown_subject_risk_term_hits": unknown_subject_hits,
            "risk_term_hits": risk_hits,
            "negated_risk_hits": negated_hits,
            "in_window_items": observed,
        }
    if invalid:
        return "unknown", {"invalid_announcement_rows": invalid, "risk_term_hits": risk_hits, "negated_risk_hits": negated_hits}
    return "clear", {"risk_term_hits": risk_hits, "negated_risk_hits": negated_hits, "in_window_items": observed}


def _price_rule_state(row: dict[str, Any]) -> tuple[str, str]:
    if row.get("other_existing_gates_pass") is not True:
        return "not_candidate", "other_existing_gate_not_pass"
    price = _finite(row.get("close_price"))
    if price is None or row.get("price_source_verified") is not True:
        return "unknown", "price_missing_or_unverified"
    if price < 1.5:
        return "reject", "price_below_1_5"
    if price < 3.0:
        loss = row.get("financial_loss_flag") if row.get("financial_loss_source_verified") is True else None
        liquidity = row.get("liquidity_shortfall") if row.get("liquidity_source_verified") is True else None
        if loss is True or liquidity is True:
            return "reject", "low_price_and_loss_or_liquidity_shortfall"
        if loss is not False or liquidity is not False:
            return "unknown", "low_price_loss_or_liquidity_input_unknown"
        return "warning", "low_price_warning_only"
    return "pass", "price_at_least_3"


def _variant_membership(rows: list[dict[str, Any]], relative_waterline_threshold: float | None) -> dict[str, tuple[set[tuple[str, str]], dict[str, Any] | None]]:
    baseline = { (str(r["code"]), str(r["signal_date"])) for r in rows if r.get("baseline_eligible") is True }
    variants: dict[str, tuple[set[tuple[str, str]], dict[str, Any] | None]] = {"baseline": (baseline, None)}

    price_members = set()
    price_counts = {"rejected_below_1_5": 0, "rejected_low_price_loss_or_liquidity": 0,
                    "warning_low_price": 0, "unknown_price_or_risk_inputs": 0,
                    "outside_studied_gate_other_rules_reject": 0}
    for row in rows:
        key = (str(row["code"]), str(row["signal_date"]))
        state, reason = _price_rule_state(row)
        if state == "not_candidate":
            price_counts["outside_studied_gate_other_rules_reject"] += 1
        elif state == "reject":
            if reason == "price_below_1_5":
                price_counts["rejected_below_1_5"] += 1
            else:
                price_counts["rejected_low_price_loss_or_liquidity"] += 1
        elif state == "unknown":
            price_counts["unknown_price_or_risk_inputs"] += 1
        else:
            price_members.add(key)
            if state == "warning":
                price_counts["warning_low_price"] += 1
    variants["price_under_3_yuan"] = (price_members, price_counts)

    announcement = set()
    announcement_unknown = 0
    announcement_risk = 0
    announcement_clear = 0
    for row in rows:
        key = (str(row["code"]), str(row["signal_date"]))
        if row.get("other_existing_gates_pass") is not True:
            continue
        state, _detail = _announcement_risk_state(row)
        if state == "risk":
            announcement_risk += 1
        elif state == "clear":
            announcement.add(key)
            announcement_clear += 1
        else:
            announcement_unknown += 1
    variants["announcement_180d_negative_context"] = (
        announcement, {"unknown_announcement_context": announcement_unknown,
                       "confirmed_non_negated_risk": announcement_risk,
                       "confirmed_clear": announcement_clear,
                       "lookback_days": 180},
    )

    evidence_relaxed: set[tuple[str, str]] = set()
    evidence_count_unknown = 0
    core_completeness_unknown = 0
    evidence_added_below_5 = 0
    other_gate_not_pass = 0
    for row in rows:
        if row.get("other_existing_gates_pass") is not True:
            other_gate_not_pass += 1
            continue
        # Removing the news-count screen does not waive the verified core
        # inputs. Missing core completeness remains unknown and cannot pass.
        if any(row.get(field) is not True for field in (
            "core_qfq_complete", "core_financial_complete", "core_liquidity_complete",
        )):
            core_completeness_unknown += 1
            continue
        evidence_relaxed.add((str(row["code"]), str(row["signal_date"])))
        evidence_count = _finite(row.get("evidence_count"))
        if row.get("evidence_count_verified") is not True or evidence_count is None:
            evidence_count_unknown += 1
        elif evidence_count < 5:
            evidence_added_below_5 += 1
    variants["remove_evidence_5_gate"] = (evidence_relaxed, {
        "added_below_5": evidence_added_below_5,
        "unknown_evidence_count": evidence_count_unknown,
        "unknown_core_completeness": core_completeness_unknown,
        "other_gate_not_pass": other_gate_not_pass,
        "news_count_is_not_membership_gate": True,
    })

    if relative_waterline_threshold is None:
        variants["relative_waterline"] = (set(), {"status": "not_run_frozen_threshold_missing"})
    else:
        relative = set()
        unknown = 0
        for row in rows:
            if row.get("other_existing_gates_pass") is not True:
                continue
            ratio = _finite(row.get("relative_waterline_ratio"))
            observed_at = row.get("relative_waterline_observed_at")
            observed_day = None
            if observed_at is not None:
                try:
                    observed_day = _day(str(observed_at)[:10], "relative_waterline_observed_at")
                except RiskShadowInputError:
                    observed_day = None
            evidence_hash = str(row.get("relative_waterline_evidence_sha256") or "")
            evidence_ok = (
                row.get("relative_waterline_source_verified") is True
                and row.get("relative_waterline_window_days") == 60
                and str(row.get("relative_waterline_cutoff_date") or "") == str(row.get("signal_date") or "")
                and observed_day is not None
                and observed_day <= _day(row.get("signal_date"), "signal_date")
                and len(evidence_hash) == 64
                and all(char in "0123456789abcdef" for char in evidence_hash.lower())
                and ratio is not None
            )
            if not evidence_ok:
                unknown += 1
            elif ratio >= relative_waterline_threshold:
                relative.add((str(row["code"]), str(row["signal_date"])))
        variants["relative_waterline"] = (relative, {
            "unknown_relative_waterline": unknown,
            "frozen_threshold": relative_waterline_threshold,
        })
    return variants


def _variant_outcomes(rows: list[dict[str, Any]], members: set[tuple[str, str]],
                      baseline: set[tuple[str, str]], extra: dict[str, Any] | None,
                      *, variant_name: str = "baseline") -> dict[str, Any]:
    if isinstance(extra, dict) and str(extra.get("status") or "") == "not_run_frozen_threshold_missing":
        # An unrun variant has no measured candidate set. Returning zeros here
        # would turn "not evaluated" into a false perfect result.
        return {
            "variant_status": "not_run",
            "candidate_count": None,
            "labeled_return_and_benchmark_count": None,
            "missing_return_label_count": None,
            "missing_benchmark_label_count": None,
            "mean_candidate_net_return_30bps": None,
            "mean_benchmark_net_return_30bps": None,
            "mean_equal_cost_difference_gross_equivalent": None,
            "risk_label_count": sum(
                type(row.get("risk_label")) is bool and row.get("risk_label") is True
                for row in rows
            ),
            "selected_risk_positive_count": None,
            "risk_miss_count": None,
            "risk_positive_leak_through_rate": None,
            "selected_risk_labelled_candidate_count": None,
            "selected_risk_positive_rate": None,
            "risk_rule_detection_status": "not_run_frozen_threshold_missing",
            "risk_rule_applicable_candidate_count": None,
            "risk_rule_evaluable_candidate_count": None,
            "risk_rule_unknown_candidate_count": None,
            "risk_rule_state_coverage": None,
            "risk_rule_ineligible_candidate_count": None,
            "risk_rule_flagged_candidate_count": None,
            "risk_rule_flagged_labelled_candidate_count": None,
            "risk_rule_detected_risk_positive_count": None,
            "risk_rule_detection_recall": None,
            "holdout_risk_labelled_candidate_count": sum(
                type(row.get("risk_label")) is bool for row in rows
            ),
            "missing_risk_label_count": sum(type(row.get("risk_label")) is not bool for row in rows),
            "added_vs_baseline_count": None,
            "removed_vs_baseline_count": None,
            "same_sample_overlap_count": None,
            "variant_diagnostics": extra,
            "cost_contract": {
                "round_trip_bps": 30,
                "applied_equally_to_candidate_and_benchmark": True,
                "no_metric_selected_as_primary_without_preregistration": True,
            },
        }
    by_key = {(str(row["code"]), str(row["signal_date"])): row for row in rows}
    selected = [by_key[key] for key in sorted(members) if key in by_key]
    labelled = []
    missing_labels = 0
    missing_benchmark = 0
    primary_net_minus_gross = []
    secondary_net_minus_gross = []
    for row in selected:
        value = _finite(row.get("return_3d"))
        benchmark = _finite(row.get("benchmark_return_3d"))
        primary_benchmark = _finite(row.get("primary_benchmark_return_3d"))
        secondary_benchmark = _finite(row.get("secondary_benchmark_return_3d"))
        if value is None:
            missing_labels += 1
        if benchmark is None:
            missing_benchmark += 1
        if value is not None and benchmark is not None:
            labelled.append((value - ROUND_TRIP_COST, benchmark - ROUND_TRIP_COST))
        if value is not None and primary_benchmark is not None:
            primary_net_minus_gross.append(value - ROUND_TRIP_COST - primary_benchmark)
        if value is not None and secondary_benchmark is not None:
            secondary_net_minus_gross.append(value - ROUND_TRIP_COST - secondary_benchmark)
    model_net = sum(a for a, _ in labelled) / len(labelled) if labelled else None
    benchmark_net = sum(b for _, b in labelled) / len(labelled) if labelled else None
    holdout_risk_positives = {
        (str(row["code"]), str(row["signal_date"])) for row in rows
        if type(row.get("risk_label")) is bool and row.get("risk_label") is True
    }
    holdout_risk_labelled = sum(type(row.get("risk_label")) is bool for row in rows)
    selected_risk_positives = len(holdout_risk_positives & members)
    missing_risk = len(rows) - holdout_risk_labelled
    selected_labelled = sum(
        type(by_key[key].get("risk_label")) is bool for key in members if key in by_key
    )
    if variant_name == "price_under_3_yuan":
        rule_states = {
            (str(row["code"]), str(row["signal_date"])): _price_rule_state(row)[0]
            for row in rows
        }
        rule_ineligible = sum(state == "not_candidate" for state in rule_states.values())
        rule_unknown = sum(state == "unknown" for state in rule_states.values())
        rule_evaluable = sum(state in {"reject", "pass", "warning"} for state in rule_states.values())
        rule_flagged = {
            key for key, state in rule_states.items() if state == "reject"
        }
    elif variant_name == "announcement_180d_negative_context":
        rule_states = {
            (str(row["code"]), str(row["signal_date"])): (
                _announcement_risk_state(row)[0]
                if row.get("other_existing_gates_pass") is True else "not_candidate"
            )
            for row in rows
        }
        rule_ineligible = sum(state == "not_candidate" for state in rule_states.values())
        rule_unknown = sum(state == "unknown" for state in rule_states.values())
        rule_evaluable = sum(state in {"risk", "clear"} for state in rule_states.values())
        rule_flagged = {
            key for key, state in rule_states.items() if state == "risk"
        }
    else:
        rule_flagged = set()
        rule_unknown = None
        rule_evaluable = None
        rule_ineligible = None
    if variant_name in {"price_under_3_yuan", "announcement_180d_negative_context"}:
        rule_applicable = rule_evaluable + rule_unknown
        rule_state_coverage = rule_evaluable / rule_applicable if rule_applicable else None
        detection_status = (
            "measurable_from_verified_rule_state" if rule_evaluable > 0
            else "insufficient_verified_rule_state"
        )
    else:
        detection_status = "not_applicable_no_risk_rule_state"
        rule_applicable = None
        rule_state_coverage = None
    detected_risk_positives = len(rule_flagged & holdout_risk_positives)
    flagged_with_labels = sum(
        key in by_key and type(by_key[key].get("risk_label")) is bool for key in rule_flagged
    )
    selected_risk_positive_rate = (
        selected_risk_positives / selected_labelled if selected_labelled else None
    )
    leak_through_rate = (
        selected_risk_positives / len(holdout_risk_positives)
        if holdout_risk_positives else None
    )
    if (variant_name in {"price_under_3_yuan", "announcement_180d_negative_context"}
            and rule_evaluable == 0):
        leak_through_rate = None
        risk_miss_count = None
        detected_risk_positives = None
        detection_status = "insufficient_verified_rule_state"
        variant_status = "insufficient_verified_rule_state"
    else:
        risk_miss_count = selected_risk_positives
        variant_status = "evaluated"
    detection_recall = (
        detected_risk_positives / len(holdout_risk_positives)
        if (detected_risk_positives is not None and holdout_risk_positives
            and detection_status.startswith("measurable")) else None
    )
    return {
        "variant_status": variant_status,
        "candidate_count": len(members),
        "labeled_return_and_benchmark_count": len(labelled),
        "missing_return_label_count": missing_labels,
        "missing_benchmark_label_count": missing_benchmark,
        "mean_candidate_net_return_30bps": model_net,
        "mean_benchmark_net_return_30bps": benchmark_net,
        "mean_equal_cost_difference_gross_equivalent": model_net - benchmark_net if model_net is not None and benchmark_net is not None else None,
        "equal_cost_difference_note": "strategy_net_minus_benchmark_net; both subtract 30bp, so the costs cancel and this equals gross return difference",
        "primary_net_minus_gross_benchmark_30bps_count": len(primary_net_minus_gross),
        "mean_primary_net_minus_gross_benchmark_30bps": sum(primary_net_minus_gross) / len(primary_net_minus_gross) if primary_net_minus_gross else None,
        "secondary_net_minus_gross_benchmark_30bps_count": len(secondary_net_minus_gross),
        "mean_secondary_net_minus_gross_benchmark_30bps": sum(secondary_net_minus_gross) / len(secondary_net_minus_gross) if secondary_net_minus_gross else None,
        "risk_label_count": len(holdout_risk_positives),
        "selected_risk_positive_count": selected_risk_positives,
        # A miss/leak is a known-risk candidate that the variant still selected.
        "risk_miss_count": risk_miss_count,
        "risk_positive_leak_through_rate": leak_through_rate,
        "selected_risk_labelled_candidate_count": selected_labelled,
        "selected_risk_positive_rate": selected_risk_positive_rate,
        "risk_rule_detection_status": detection_status,
        "risk_rule_applicable_candidate_count": rule_applicable,
        "risk_rule_evaluable_candidate_count": rule_evaluable,
        "risk_rule_unknown_candidate_count": rule_unknown,
        "risk_rule_state_coverage": rule_state_coverage,
        "risk_rule_ineligible_candidate_count": rule_ineligible,
        "risk_rule_flagged_candidate_count": len(rule_flagged),
        "risk_rule_flagged_labelled_candidate_count": flagged_with_labels,
        "risk_rule_detected_risk_positive_count": detected_risk_positives,
        "risk_rule_detection_recall": detection_recall,
        "holdout_risk_labelled_candidate_count": holdout_risk_labelled,
        "missing_risk_label_count": missing_risk,
        "added_vs_baseline_count": len(members - baseline),
        "removed_vs_baseline_count": len(baseline - members),
        "same_sample_overlap_count": len(members & baseline),
        "variant_diagnostics": extra or {},
        "cost_contract": {
            "round_trip_bps": 30,
            "applied_equally_to_candidate_and_benchmark": True,
            "separate_net_minus_gross_metrics": [
                "mean_primary_net_minus_gross_benchmark_30bps",
                "mean_secondary_net_minus_gross_benchmark_30bps",
            ],
            "no_metric_selected_as_primary_without_preregistration": True,
        },
    }


def run_shadow_experiment(
    bundle: dict[str, Any], *, holdout_start: str,
    relative_waterline_threshold: float | None = None,
    include_weight_regression_diagnostic: bool = False,
) -> dict[str, Any]:
    manifest, rows = _validate_bundle(bundle)
    holdout_day = _day(holdout_start, "holdout_start")
    train = []
    holdout = []
    crossing_label_window_count = 0
    for row in rows:
        signal_day = _day(row["signal_date"], "signal_date")
        label_end_value = row.get("label_end_date")
        if signal_day < holdout_day:
            label_end = _day(label_end_value, "label_end_date") if label_end_value is not None else None
            if label_end is None or label_end >= holdout_day:
                crossing_label_window_count += 1
            else:
                train.append(row)
        else:
            holdout.append(row)
    factor_analysis = _factor_results(train, holdout)
    if include_weight_regression_diagnostic:
        factor_analysis["historical_weight_regression_diagnostic"] = _weight_regression_diagnostic(
            train, holdout, factor_analysis["train_selected_for_holdout"],
            holdout_start=holdout_day, input_cutoff_at=str(manifest["input_cutoff_at"]),
        )
    variants = _variant_membership(holdout, relative_waterline_threshold)
    baseline = variants["baseline"][0]
    risk_rules = {
        name: _variant_outcomes(holdout, members, baseline, extra, variant_name=name)
        for name, (members, extra) in variants.items()
    }
    return {
        "schema": OUTPUT_SCHEMA,
        "status": "shadow_only",
        "source_manifest_sha256": _sha(manifest),
        "rows_sha256": manifest["rows_sha256"],
        "source_batch_count": len(manifest["source_batches"]),
        "candidate_row_count": len(rows),
        "train_candidate_row_count": len(train),
        "holdout_candidate_row_count": len(holdout),
        "holdout_start": holdout_day.isoformat(),
        "training_label_windows_crossing_holdout_excluded": crossing_label_window_count,
        "factor_analysis": factor_analysis,
        "risk_rule_variants": risk_rules,
        "limitations": [
            "This report is not connected to production scoring or admission.",
            "Source-batch checksums bind this bundle; callers must independently verify each batch against the local immutable receipt repository.",
            "A candidate with missing labels or incomplete risk coverage is not treated as a negative or clean observation.",
            "公告风险规则仅覆盖信号日可见的180天公告文本，未纳入结构化pledge_stat、pledge_detail或stk_holdertrade；这些数据缺失不可解释为零质押、零减持或零风险。",
            "The 30 bps value is a fixed round-trip cost proxy, not account-specific execution cost.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Checksum-bound JSON input bundle")
    parser.add_argument("--output", required=True, help="Write-only shadow report JSON path")
    parser.add_argument("--holdout-start", required=True, help="First out-of-time signal date (YYYY-MM-DD)")
    parser.add_argument("--relative-waterline-threshold", type=float)
    parser.add_argument(
        "--weight-regression-diagnostic", action="store_true",
        help="Add an explicitly requested, unvalidated training-only OLS weight diagnostic",
    )
    args = parser.parse_args(argv)
    try:
        bundle = json.loads(Path(args.input).read_text(encoding="utf-8"))
        receipt_check = verify_local_ohlcv_receipts(bundle)
        report = run_shadow_experiment(
            bundle, holdout_start=args.holdout_start,
            relative_waterline_threshold=args.relative_waterline_threshold,
            include_weight_regression_diagnostic=args.weight_regression_diagnostic,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, RiskShadowInputError) as exc:
        parser.exit(2, f"shadow experiment blocked: {type(exc).__name__}: {exc}\n")
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    report["local_receipt_verification"] = receipt_check
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "rows_sha256": report["rows_sha256"], "output": str(target)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
