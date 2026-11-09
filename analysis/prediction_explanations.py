"""Validate additive model explanations without inventing contributions.

This module is deliberately an adapter/validator, not an explainer.  It only
accepts values emitted by a model contribution interface and verifies that
they reconstruct that same model output.  In particular, a score, factor
ranking, correlation, or prose description is not an additive contribution.

The tolerances are required call-time inputs because the frozen contract must
set them for the model interface and output unit.  This module does not pick a
tolerance or convert units on the caller's behalf.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any


SCHEMA_VERSION = "p7.prediction-explanation.v1"
MODEL_EXECUTION_NOT_IMPLEMENTED = "MODEL_EXECUTION_NOT_IMPLEMENTED"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_REQUIRED_TOP_LEVEL = (
    "schema_version",
    "model",
    "prediction",
    "input",
    "method",
    "baseline",
    "contributions",
    "model_output",
    "output_unit",
    "calculated_at",
    "execution_status",
    "contribution_status",
)
_IDENTITY_FIELDS = (
    "model_hash",
    "factor_version",
    "factor_hash",
    "prediction_id",
    "input_row_hash",
    "method",
    "method_version",
)


def adapt_prediction_explanation(
    payload: Mapping[str, Any],
    *,
    absolute_tolerance: float | None,
    relative_tolerance: float | None,
) -> dict[str, Any]:
    """Validate additive contributions and return an auditable reconstruction.

    Args:
        payload: A single explanation record from the actual model output
            interface.  Its component-level ``source`` objects must identify
            the same model/factor/prediction/input/method lineage.
        absolute_tolerance: Frozen absolute tolerance for this output unit.
        relative_tolerance: Frozen relative tolerance for this model interface.

    Returns:
        A result with ``method``, ``contributions``, ``citations``,
        ``output_unit``, and ``reconstruction``.  Invalid inputs are rejected
        atomically with empty contributions/citations.  An unimplemented P6
        execution path is explicitly blocked and never emits feature values.
    """
    if not isinstance(payload, Mapping):
        return _result("rejected", "INVALID_PAYLOAD", output_unit=None)

    # The current P6/Qlib path has no model execution or contribution output.
    # Honor that state before examining any purported contribution values.
    model = payload.get("model")
    model_type = model.get("type") if isinstance(model, Mapping) else None
    if (
        model_type == "qlib"
        or payload.get("execution_status") == "blocked_unimplemented"
        or payload.get("contribution_status") == "blocked_unimplemented"
    ):
        return _result(
            "blocked_unimplemented",
            MODEL_EXECUTION_NOT_IMPLEMENTED,
            method=_safe_method(payload),
            output_unit=_safe_unit(payload),
            reconstruction={"state": "not_attempted"},
        )

    error = _validate_header(payload)
    if error:
        return _result("rejected", error, method=_safe_method(payload), output_unit=_safe_unit(payload))

    if absolute_tolerance is None or relative_tolerance is None:
        return _result(
            "rejected", "FROZEN_TOLERANCE_REQUIRED", method=payload["method"],
            output_unit=payload["output_unit"],
        )
    abs_tol = _finite_nonnegative(absolute_tolerance)
    rel_tol = _finite_nonnegative(relative_tolerance)
    if abs_tol is None or rel_tol is None:
        return _result(
            "rejected", "INVALID_TOLERANCE", method=payload["method"],
            output_unit=payload["output_unit"],
        )

    identity = _lineage_identity(payload)
    baseline, error = _component_value(payload["baseline"], payload["output_unit"], identity)
    if error:
        return _result("rejected", error, method=payload["method"], output_unit=payload["output_unit"])
    output, error = _component_value(payload["model_output"], payload["output_unit"], identity)
    if error:
        return _result("rejected", error, method=payload["method"], output_unit=payload["output_unit"])

    contributions: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    citation_by_key: dict[tuple[str, str], dict[str, str]] = {}
    running_total = baseline
    for item in payload["contributions"]:
        if not isinstance(item, Mapping):
            return _result("rejected", "CONTRIBUTION_SHAPE_MISMATCH", method=payload["method"], output_unit=payload["output_unit"])
        feature_id, feature_name = item.get("feature_id"), item.get("feature_name")
        if not _nonempty_string(feature_id) or not _nonempty_string(feature_name):
            return _result("rejected", "FEATURE_ID_OR_NAME_MISSING", method=payload["method"], output_unit=payload["output_unit"])
        feature_id, feature_name = feature_id.strip(), feature_name.strip()
        if feature_id in seen_ids or feature_name in seen_names:
            return _result("rejected", "DUPLICATE_FEATURE_ID_OR_NAME", method=payload["method"], output_unit=payload["output_unit"])
        seen_ids.add(feature_id)
        seen_names.add(feature_name)

        value, error = _component_value(item, payload["output_unit"], identity)
        if error:
            return _result("rejected", error, method=payload["method"], output_unit=payload["output_unit"])
        source = item.get("source")
        if not isinstance(source, Mapping) or source.get("kind") != "model_additive_contribution":
            return _result("rejected", "NON_ADDITIVE_OR_UNVERIFIED_CONTRIBUTION_SOURCE", method=payload["method"], output_unit=payload["output_unit"])
        citation, error = _validate_source(source)
        if error:
            return _result("rejected", error, method=payload["method"], output_unit=payload["output_unit"])
        citation_by_key[(citation["source_ref"], citation["source_hash"])] = citation
        running_total += value
        contributions.append({
            "feature_id": feature_id,
            "feature_name": feature_name,
            "value": value,
            "unit": payload["output_unit"],
        })

    baseline_source = payload["baseline"].get("source")
    output_source = payload["model_output"].get("source")
    for source in (baseline_source, output_source):
        citation, error = _validate_source(source)
        if error:
            return _result("rejected", error, method=payload["method"], output_unit=payload["output_unit"])
        citation_by_key[(citation["source_ref"], citation["source_hash"])] = citation

    absolute_error = abs(running_total - output)
    allowed_error = max(abs_tol, rel_tol * abs(output))
    relative_error = absolute_error / abs(output) if output != 0 else None
    reconstructed = absolute_error <= allowed_error
    if not reconstructed:
        return _result(
            "rejected", "RECONSTRUCTION_MISMATCH", method=payload["method"],
            output_unit=payload["output_unit"], reconstruction={
                "state": "mismatch",
                "baseline_plus_contributions": running_total,
                "model_output": output,
                "absolute_error": absolute_error,
                "relative_error": relative_error,
                "absolute_tolerance": abs_tol,
                "relative_tolerance": rel_tol,
                "allowed_error": allowed_error,
            },
        )

    synthetic = payload.get("fixture_only") is True
    state = "synthetic_fixture_reconstructed" if synthetic else "reconstructed"
    return {
        "status": state,
        "reason_code": None,
        "method": dict(payload["method"]),
        "contributions": contributions,
        "citations": list(citation_by_key.values()),
        "output_unit": payload["output_unit"],
        "model_output": output,
        "prediction": dict(payload["prediction"]),
        "model": dict(payload["model"]),
        "input": dict(payload["input"]),
        "calculated_at": payload["calculated_at"],
        "reconstruction": {
            "state": state,
            "baseline_plus_contributions": running_total,
            "model_output": output,
            "absolute_error": absolute_error,
            "relative_error": relative_error,
            "absolute_tolerance": abs_tol,
            "relative_tolerance": rel_tol,
            "allowed_error": allowed_error,
        },
        "effect_status": "not_confirmed",
    }


def _validate_header(payload: Mapping[str, Any]) -> str | None:
    missing = [key for key in _REQUIRED_TOP_LEVEL if key not in payload]
    if missing:
        return "MISSING_REQUIRED_FIELDS"
    if payload.get("schema_version") != SCHEMA_VERSION:
        return "SCHEMA_VERSION_MISMATCH"
    model, prediction, input_meta, method = (
        payload.get("model"), payload.get("prediction"),
        payload.get("input"), payload.get("method"),
    )
    if not isinstance(model, Mapping) or not all(_nonempty_string(model.get(k)) for k in ("id", "hash", "type", "version")):
        return "MODEL_IDENTITY_MISSING"
    if not _is_sha256(model.get("hash")):
        return "INVALID_MODEL_HASH"
    if not isinstance(prediction, Mapping) or not all(
        _nonempty_string(prediction.get(k)) for k in ("id", "security", "as_of", "horizon", "task")
    ):
        return "PREDICTION_IDENTITY_MISSING"
    if not isinstance(input_meta, Mapping) or not all(
        _nonempty_string(input_meta.get(k)) for k in ("factor_version", "factor_hash", "feature_schema_version", "input_row_hash")
    ):
        return "INPUT_IDENTITY_MISSING"
    if not _is_sha256(input_meta.get("factor_hash")) or not _is_sha256(input_meta.get("input_row_hash")):
        return "INVALID_INPUT_HASH"
    schema = input_meta.get("feature_schema")
    if not isinstance(schema, Sequence) or isinstance(schema, (str, bytes)):
        return "FEATURE_SCHEMA_MISSING"
    schema_ids: set[str] = set()
    schema_names: set[str] = set()
    for feature in schema:
        if not isinstance(feature, Mapping):
            return "FEATURE_SCHEMA_INVALID"
        feature_id, feature_name = feature.get("feature_id"), feature.get("feature_name")
        if not _nonempty_string(feature_id) or not _nonempty_string(feature_name):
            return "FEATURE_SCHEMA_INVALID"
        if feature_id in schema_ids or feature_name in schema_names:
            return "DUPLICATE_FEATURE_ID_OR_NAME"
        schema_ids.add(feature_id)
        schema_names.add(feature_name)
    if not isinstance(method, Mapping) or not all(_nonempty_string(method.get(k)) for k in ("name", "version")):
        return "CONTRIBUTION_METHOD_MISSING"
    if not _nonempty_string(payload.get("output_unit")) or not _nonempty_string(payload.get("calculated_at")):
        return "OUTPUT_UNIT_OR_CALCULATION_TIME_MISSING"
    if payload.get("execution_status") != "complete" or payload.get("contribution_status") != "available":
        return "MODEL_CONTRIBUTIONS_UNAVAILABLE"
    if not isinstance(payload.get("contributions"), Sequence) or isinstance(payload.get("contributions"), (str, bytes)):
        return "CONTRIBUTION_SHAPE_MISMATCH"
    if len(payload["contributions"]) != len(schema_ids):
        return "CONTRIBUTION_DIMENSION_MISMATCH"
    contribution_pairs = set()
    for item in payload["contributions"]:
        if not isinstance(item, Mapping):
            return "CONTRIBUTION_SHAPE_MISMATCH"
        feature_id, feature_name = item.get("feature_id"), item.get("feature_name")
        if not _nonempty_string(feature_id) or not _nonempty_string(feature_name):
            return "FEATURE_ID_OR_NAME_MISSING"
        contribution_pairs.add((feature_id, feature_name))
    schema_pairs = {
        (feature["feature_id"], feature["feature_name"])
        for feature in schema
    }
    if contribution_pairs != schema_pairs:
        return "FEATURE_SCHEMA_CONTRIBUTION_MISMATCH"
    for key in ("baseline", "model_output"):
        if not isinstance(payload.get(key), Mapping):
            return "BASELINE_OR_MODEL_OUTPUT_MISSING"
    return None


def _component_value(
    component: Mapping[str, Any], expected_unit: str, identity: Mapping[str, Any]
) -> tuple[float | None, str | None]:
    value = _finite_number(component.get("value"))
    if value is None:
        return None, "NON_FINITE_OR_NON_NUMERIC_VALUE"
    if component.get("unit") != expected_unit:
        return None, "OUTPUT_UNIT_MISMATCH"
    source = component.get("source")
    if not isinstance(source, Mapping):
        return None, "COMPONENT_SOURCE_MISSING"
    for key, expected in identity.items():
        if source.get(key) != expected:
            return None, "SOURCE_LINEAGE_MISMATCH"
    return value, None


def _lineage_identity(payload: Mapping[str, Any]) -> dict[str, Any]:
    method = payload["method"]
    return {
        "model_hash": payload["model"]["hash"],
        "factor_version": payload["input"]["factor_version"],
        "factor_hash": payload["input"]["factor_hash"],
        "prediction_id": payload["prediction"]["id"],
        "input_row_hash": payload["input"]["input_row_hash"],
        "method": method["name"],
        "method_version": method["version"],
    }


def _validate_source(source: Any) -> tuple[dict[str, str] | None, str | None]:
    if not isinstance(source, Mapping):
        return None, "COMPONENT_SOURCE_MISSING"
    reference, digest = source.get("source_ref"), source.get("source_hash")
    if not _nonempty_string(reference):
        return None, "SOURCE_REFERENCE_MISSING"
    if not _is_sha256(digest):
        return None, "INVALID_SOURCE_HASH"
    return {"source_ref": reference, "source_hash": digest.lower()}, None


def _result(
    status: str,
    reason_code: str | None,
    *,
    method: Any = None,
    output_unit: Any = None,
    reconstruction: Any = None,
) -> dict[str, Any]:
    # Fail closed: no partial contributions/citations leak from rejected input.
    return {
        "status": status,
        "reason_code": reason_code,
        "method": method,
        "contributions": [],
        "citations": [],
        "output_unit": output_unit,
        "reconstruction": reconstruction or {"state": "not_attempted"},
        "effect_status": "not_confirmed",
    }


def _safe_method(payload: Mapping[str, Any]) -> Any:
    value = payload.get("method")
    return dict(value) if isinstance(value, Mapping) else None


def _safe_unit(payload: Mapping[str, Any]) -> Any:
    value = payload.get("output_unit")
    return value if _nonempty_string(value) else None


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _finite_nonnegative(value: Any) -> float | None:
    result = _finite_number(value)
    return result if result is not None and result >= 0 else None


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))
