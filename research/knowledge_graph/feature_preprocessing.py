"""Frozen training-only transforms shared by candidate fitting and scoring."""
from __future__ import annotations

import math
from typing import Any, Iterable

from .contracts import sha256_json


_INTERACTION_PREFIX = "__interaction__:"


def _finite_float(value: Any, reason: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(reason)
    try:
        converted = float(value)
    except (OverflowError, TypeError, ValueError):
        raise ValueError(reason)
    if not math.isfinite(converted):
        raise ValueError(reason)
    return converted


def _versioned(spec: Any, field: str) -> str:
    if not isinstance(spec, dict):
        raise ValueError(f"{field}_spec_invalid")
    version = spec.get("version")
    if not isinstance(version, str) or not version.strip() or version.strip().lower() == "unknown":
        raise ValueError(f"{field}_version_unknown")
    return version


def validate_feature_preprocessing_specs(
    feature_ids: Any, normalization_spec: Any, interaction_spec: Any,
) -> dict[str, Any]:
    """Validate and canonicalize the supported, explicitly frozen transform rules."""
    if (not isinstance(feature_ids, list) or not feature_ids
            or any(not isinstance(item, str) or not item for item in feature_ids)
            or len(set(feature_ids)) != len(feature_ids)):
        raise ValueError("feature_ids_invalid")
    if any(item.startswith(_INTERACTION_PREFIX) for item in feature_ids):
        raise ValueError("reserved_feature_id_prefix")
    if "__intercept__" in feature_ids:
        raise ValueError("reserved_intercept_feature_id")

    normalization_version = _versioned(normalization_spec, "normalization")
    if not isinstance(normalization_spec, dict):
        raise ValueError("normalization_spec_invalid")
    normalization_operator = normalization_spec.get("operator")
    if normalization_operator == "none":
        if set(normalization_spec) != {"version", "operator"}:
            raise ValueError("normalization_spec_shape_unsupported")
        normalization = {"version": normalization_version, "operator": "none"}
    elif normalization_operator == "zscore_train_population_v1":
        if (set(normalization_spec) != {"version", "operator", "ddof", "zero_variance"}
                or normalization_spec.get("ddof") != 0
                or isinstance(normalization_spec.get("ddof"), bool)
                or normalization_spec.get("zero_variance") != "unit_scale"):
            raise ValueError("normalization_spec_parameters_unsupported")
        normalization = {
            "version": normalization_version,
            "operator": normalization_operator,
            "ddof": 0,
            "zero_variance": "unit_scale",
        }
    else:
        raise ValueError("normalization_operator_unsupported")

    interaction_version = _versioned(interaction_spec, "interaction")
    if not isinstance(interaction_spec, dict):
        raise ValueError("interaction_spec_invalid")
    interaction_operator = interaction_spec.get("operator")
    terms = interaction_spec.get("terms")
    if interaction_operator == "none":
        if set(interaction_spec) != {"version", "operator", "terms"} or terms != []:
            raise ValueError("interaction_spec_shape_unsupported")
        canonical_terms: list[dict[str, str]] = []
    elif interaction_operator == "pairwise_product_v1":
        if set(interaction_spec) != {"version", "operator", "terms"} or not isinstance(terms, list):
            raise ValueError("interaction_spec_shape_unsupported")
        canonical_terms = []
        seen: set[tuple[str, str]] = set()
        feature_set = set(feature_ids)
        for term in terms:
            if not isinstance(term, dict) or set(term) != {"left", "right"}:
                raise ValueError("interaction_term_shape_invalid")
            left, right = term.get("left"), term.get("right")
            if (not isinstance(left, str) or not isinstance(right, str)
                    or left not in feature_set or right not in feature_set or left >= right):
                raise ValueError("interaction_term_features_invalid")
            pair = (left, right)
            if pair in seen:
                raise ValueError("interaction_term_duplicate")
            seen.add(pair)
            canonical_terms.append({"left": left, "right": right})
        if canonical_terms != sorted(canonical_terms, key=lambda item: (item["left"], item["right"])):
            raise ValueError("interaction_terms_must_be_canonical_order")
    else:
        raise ValueError("interaction_operator_unsupported")

    interaction = {
        "version": interaction_version,
        "operator": interaction_operator,
        "terms": canonical_terms,
    }
    feature_columns = list(feature_ids)
    for term in canonical_terms:
        feature_id = _INTERACTION_PREFIX + sha256_json([term["left"], term["right"]])
        if feature_id in feature_columns:
            raise ValueError("interaction_feature_id_collision")
        feature_columns.append(feature_id)
    return {
        "feature_ids": list(feature_ids),
        "normalization": normalization,
        "interaction": interaction,
        "transformed_feature_ids": feature_columns,
    }


def fit_feature_preprocessor(
    feature_ids: list[str], rows: Iterable[list[float]], *,
    normalization_spec: dict[str, Any], interaction_spec: dict[str, Any],
) -> tuple[list[list[float]], dict[str, Any]]:
    """Fit supported normalization on training rows, then add frozen interactions."""
    contract = validate_feature_preprocessing_specs(feature_ids, normalization_spec, interaction_spec)
    raw_rows = list(rows)
    if not raw_rows:
        raise ValueError("preprocessing_training_rows_empty")
    checked_rows: list[list[float]] = []
    for row in raw_rows:
        if not isinstance(row, (list, tuple)) or len(row) != len(feature_ids):
            raise ValueError("preprocessing_training_row_shape_invalid")
        values = [_finite_float(value, "preprocessing_training_value_invalid") for value in row]
        checked_rows.append(values)

    means: dict[str, float] = {}
    scales: dict[str, float] = {}
    if contract["normalization"]["operator"] == "none":
        means = {feature_id: 0.0 for feature_id in feature_ids}
        scales = {feature_id: 1.0 for feature_id in feature_ids}
    else:
        count = float(len(checked_rows))
        for column, feature_id in enumerate(feature_ids):
            column_values = [row[column] for row in checked_rows]
            try:
                mean = math.fsum(column_values) / count
                variance = math.fsum((value - mean) ** 2 for value in column_values) / count
                scale = math.sqrt(variance)
            except (OverflowError, ValueError):
                raise ValueError("normalization_numeric_range_unsupported")
            if not math.isfinite(mean) or not math.isfinite(scale):
                raise ValueError("normalization_numeric_range_unsupported")
            means[feature_id] = mean
            scales[feature_id] = scale if scale > 0 else 1.0

    base_rows: list[list[float]] = []
    for row in checked_rows:
        if contract["normalization"]["operator"] == "none":
            base = list(row)
        else:
            base = [
                (row[index] - means[feature_id]) / scales[feature_id]
                for index, feature_id in enumerate(feature_ids)
            ]
        if any(not math.isfinite(value) for value in base):
            raise ValueError("normalization_output_nonfinite")
        base_rows.append(base)

    transformed_rows = []
    for base in base_rows:
        by_id = {feature_id: base[index] for index, feature_id in enumerate(feature_ids)}
        expanded = list(base)
        for term in contract["interaction"]["terms"]:
            product = by_id[term["left"]] * by_id[term["right"]]
            if not math.isfinite(product):
                raise ValueError("interaction_output_nonfinite")
            expanded.append(product)
        transformed_rows.append(expanded)

    artifact_body = {
        "schema_version": 1,
        "feature_ids": contract["feature_ids"],
        "normalization": {
            **contract["normalization"],
            "means": means,
            "scales": scales,
            "fit_row_count": len(checked_rows),
        },
        "interaction": contract["interaction"],
        "transformed_feature_ids": contract["transformed_feature_ids"],
    }
    artifact = {**artifact_body, "preprocessor_sha256": sha256_json(artifact_body)}
    return transformed_rows, artifact


def apply_feature_preprocessor(values: dict[str, Any], artifact: dict[str, Any]) -> dict[str, float]:
    """Apply a ledger-bound fitted transform identically to forecast-time values."""
    if not isinstance(values, dict) or not isinstance(artifact, dict):
        raise ValueError("preprocessor_input_invalid")
    body = {key: value for key, value in artifact.items() if key != "preprocessor_sha256"}
    if (isinstance(artifact.get("schema_version"), bool) or artifact.get("schema_version") != 1
            or artifact.get("preprocessor_sha256") != sha256_json(body)):
        raise ValueError("preprocessor_hash_invalid")
    feature_ids = artifact.get("feature_ids")
    normalization = artifact.get("normalization")
    interaction = artifact.get("interaction")
    if not isinstance(feature_ids, list) or not isinstance(normalization, dict) or not isinstance(interaction, dict):
        raise ValueError("preprocessor_contract_invalid")
    validated = validate_feature_preprocessing_specs(
        feature_ids,
        {key: normalization[key] for key in ("version", "operator", "ddof", "zero_variance") if key in normalization},
        {key: interaction[key] for key in ("version", "operator", "terms") if key in interaction},
    )
    raw_means, raw_scales = normalization.get("means"), normalization.get("scales")
    if (not isinstance(raw_means, dict) or not isinstance(raw_scales, dict)
            or set(raw_means) != set(feature_ids) or set(raw_scales) != set(feature_ids)
            or set(artifact) != {"schema_version", "feature_ids", "normalization", "interaction", "transformed_feature_ids", "preprocessor_sha256"}
            or set(normalization) != (set(validated["normalization"]) | {"means", "scales", "fit_row_count"})
            or set(interaction) != {"version", "operator", "terms"}
            or artifact.get("transformed_feature_ids") != validated["transformed_feature_ids"]):
        raise ValueError("preprocessor_artifact_shape_invalid")
    fit_count = normalization.get("fit_row_count")
    if isinstance(fit_count, bool) or not isinstance(fit_count, int) or fit_count < 1:
        raise ValueError("preprocessor_fit_row_count_invalid")
    means: dict[str, float] = {}
    scales: dict[str, float] = {}
    for feature_id in feature_ids:
        mean = _finite_float(raw_means[feature_id], "preprocessor_statistics_invalid")
        scale = _finite_float(raw_scales[feature_id], "preprocessor_statistics_invalid")
        if scale <= 0:
            raise ValueError("preprocessor_statistics_invalid")
        means[feature_id] = mean
        scales[feature_id] = scale
    if normalization["operator"] == "none" and any(
        float(means[key]) != 0.0 or float(scales[key]) != 1.0 for key in feature_ids
    ):
        raise ValueError("preprocessor_identity_statistics_invalid")
    base = []
    for feature_id in feature_ids:
        value = _finite_float(values.get(feature_id), "preprocessor_feature_value_invalid")
        if normalization["operator"] == "none":
            transformed = value
        else:
            transformed = (value - means[feature_id]) / scales[feature_id]
        if not math.isfinite(transformed):
            raise ValueError("preprocessor_output_nonfinite")
        base.append(transformed)
    output = {feature_id: base[index] for index, feature_id in enumerate(feature_ids)}
    for term, feature_id in zip(interaction["terms"], validated["transformed_feature_ids"][len(feature_ids):]):
        product = output[term["left"]] * output[term["right"]]
        if not math.isfinite(product):
            raise ValueError("preprocessor_interaction_nonfinite")
        output[feature_id] = product
    return output
