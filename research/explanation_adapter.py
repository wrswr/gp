"""Fail-closed validation for additive model-output explanations.

This is a contract adapter, not an explainer.  It does not calculate SHAP or
other contributions and does not infer them from correlations, factor ranks,
rules, or prose.  Callers must supply baseline, raw model output, and actual
additive contribution values from one immutable model run and input snapshot.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any


SCHEMA_VERSION = "p7.explanation.v1"
MODEL_EXECUTION_NOT_IMPLEMENTED = "MODEL_EXECUTION_NOT_IMPLEMENTED"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_REQUIRED = (
    "schema_version",
    "run",
    "prediction",
    "input",
    "method",
    "baseline",
    "contributions",
    "raw_model_output",
    "output_unit",
    "calculated_at",
)


def _p6_execution_blocker(record: Mapping[str, Any], run: Mapping[str, Any]) -> tuple[bool, str | None]:
    """Return a fail-closed P6 blocked state, rejecting malformed blocker fields."""
    blocked_statuses = {
        "blocked",
        "blocked_unimplemented",
        MODEL_EXECUTION_NOT_IMPLEMENTED.casefold(),
    }
    for source in (record, run):
        for key in ("status", "model_execution_status", "error_code"):
            if key not in source or source[key] is None:
                continue
            value = source[key]
            if not isinstance(value, str):
                return False, "P6_BLOCKER_FIELD_INVALID"
            if value.strip().casefold() in blocked_statuses:
                return True, None
        for key in ("error_codes", "implementation_blockers"):
            if key not in source:
                continue
            values = source[key]
            if not isinstance(values, list) or any(not isinstance(item, str) or not item.strip() for item in values):
                return False, "P6_BLOCKER_FIELD_INVALID"
            if any(item.strip().casefold() in blocked_statuses for item in values):
                return True, None
    return False, None


def adapt_explanation(
    record: Mapping[str, Any],
    *,
    absolute_tolerance: float | None,
    relative_tolerance: float | None,
) -> dict[str, Any]:
    """Validate an additive explanation and reconstruct the exact raw output.

    Tolerances must come from the frozen model interface for this output unit;
    they are mandatory so this adapter never invents an acceptance threshold.
    The function is atomic: rejection returns no partial contribution list.
    """
    if not isinstance(record, Mapping):
        return _empty("rejected", "INVALID_RECORD")

    run = record.get("run")
    run = run if isinstance(run, Mapping) else {}
    model_type = run.get("model_type") if isinstance(run, Mapping) else None
    is_blocked, blocker_error = _p6_execution_blocker(record, run)
    if blocker_error:
        return _empty(
            "rejected", blocker_error,
            run_id=run.get("run_id"),
            output_unit=_safe_unit(record),
            method=_safe_method(record),
        )
    if (
        model_type == "qlib"
        or is_blocked
    ):
        return _empty(
            "blocked_unimplemented",
            MODEL_EXECUTION_NOT_IMPLEMENTED,
            run_id=run.get("run_id"),
            output_unit=_safe_unit(record),
            method=_safe_method(record),
        )

    synthetic = record.get("synthetic")
    fixture_only = record.get("fixture_only")
    if not isinstance(synthetic, bool) or not isinstance(fixture_only, bool) or synthetic != fixture_only:
        return _empty(
            "rejected", "SYNTHETIC_PROVENANCE_INCONSISTENT",
            run_id=run.get("run_id"),
            output_unit=_safe_unit(record),
            method=_safe_method(record),
        )

    error = _validate_header(record)
    if error:
        return _empty("rejected", error, output_unit=_safe_unit(record), method=_safe_method(record))

    abs_tol = _nonnegative_finite(absolute_tolerance)
    rel_tol = _nonnegative_finite(relative_tolerance)
    if absolute_tolerance is None or relative_tolerance is None:
        return _empty("rejected", "FROZEN_TOLERANCE_REQUIRED", output_unit=record["output_unit"], method=dict(record["method"]))
    if abs_tol is None or rel_tol is None:
        return _empty("rejected", "INVALID_TOLERANCE", output_unit=record["output_unit"], method=dict(record["method"]))

    expected_lineage = _lineage(record)
    baseline, error = _read_component(record["baseline"], record["output_unit"], expected_lineage)
    if error:
        return _empty("rejected", error, output_unit=record["output_unit"], method=dict(record["method"]))
    raw_output, error = _read_component(record["raw_model_output"], record["output_unit"], expected_lineage)
    if error:
        return _empty("rejected", error, output_unit=record["output_unit"], method=dict(record["method"]))

    schema_pairs = {
        (feature["feature_id"], feature["feature_name"])
        for feature in record["input"]["feature_schema"]
    }
    contribution_pairs: set[tuple[str, str]] = set()
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    normalized: list[dict[str, Any]] = []
    citations: dict[tuple[str, str], dict[str, str]] = {}
    reconstructed = baseline

    for contribution in record["contributions"]:
        if not isinstance(contribution, Mapping):
            return _empty("rejected", "CONTRIBUTION_SHAPE_MISMATCH", output_unit=record["output_unit"], method=dict(record["method"]))
        feature_id = contribution.get("feature_id")
        feature_name = contribution.get("feature_name")
        if not _text(feature_id) or not _text(feature_name):
            return _empty("rejected", "FEATURE_ID_OR_NAME_MISSING", output_unit=record["output_unit"], method=dict(record["method"]))
        feature_id, feature_name = feature_id.strip(), feature_name.strip()
        if feature_id in seen_ids or feature_name in seen_names:
            return _empty("rejected", "DUPLICATE_FEATURE_ID_OR_NAME", output_unit=record["output_unit"], method=dict(record["method"]))
        seen_ids.add(feature_id)
        seen_names.add(feature_name)
        contribution_pairs.add((feature_id, feature_name))

        value, error = _read_component(contribution, record["output_unit"], expected_lineage)
        if error:
            return _empty("rejected", error, output_unit=record["output_unit"], method=dict(record["method"]))
        source = contribution.get("source")
        expected_kind = "synthetic_additive_fixture" if record.get("fixture_only") is True else "model_additive_contribution"
        citation, error = _read_source(source, expected_kind)
        if error:
            return _empty("rejected", error, output_unit=record["output_unit"], method=dict(record["method"]))
        citations[(citation["source_ref"], citation["source_hash"])] = citation
        reconstructed += value
        normalized.append({
            "feature_id": feature_id,
            "feature_name": feature_name,
            "value": value,
            "unit": record["output_unit"],
        })

    if len(record["contributions"]) != len(schema_pairs) or contribution_pairs != schema_pairs:
        return _empty("rejected", "FEATURE_SCHEMA_CONTRIBUTION_MISMATCH", output_unit=record["output_unit"], method=dict(record["method"]))

    for component in (record["baseline"], record["raw_model_output"]):
        citation, error = _read_source(component.get("source"), "model_run_output")
        if error:
            return _empty("rejected", error, output_unit=record["output_unit"], method=dict(record["method"]))
        citations[(citation["source_ref"], citation["source_hash"])] = citation

    absolute_error = abs(reconstructed - raw_output)
    allowed_error = max(abs_tol, rel_tol * abs(raw_output))
    relative_error = absolute_error / abs(raw_output) if raw_output != 0 else None
    reconstruction = {
        "state": "matched" if absolute_error <= allowed_error else "mismatch",
        "baseline_plus_contributions": reconstructed,
        "raw_model_output": raw_output,
        "absolute_error": absolute_error,
        # Undefined when the raw output is zero; do not emit a misleading 0.
        "relative_error": relative_error,
        "absolute_tolerance": abs_tol,
        "relative_tolerance": rel_tol,
        "allowed_error": allowed_error,
    }
    if reconstruction["state"] == "mismatch":
        return _empty(
            "rejected", "RECONSTRUCTION_MISMATCH", output_unit=record["output_unit"],
            method=dict(record["method"]), reconstruction=reconstruction,
        )

    fixture = record.get("fixture_only") is True
    status = "synthetic_fixture_reconstructed" if fixture else "reconstructed"
    reconstruction["state"] = status
    return {
        "status": status,
        "reason_code": None,
        "run_id": record["run"]["run_id"],
        "prediction_id": record["prediction"]["prediction_id"],
        "model": dict(record["run"]),
        "prediction": dict(record["prediction"]),
        "input": dict(record["input"]),
        "method": dict(record["method"]),
        "contributions": normalized,
        "citations": list(citations.values()),
        "output_unit": record["output_unit"],
        "raw_model_output": raw_output,
        "calculated_at": record["calculated_at"],
        "reconstruction": reconstruction,
        "effect_status": "not_confirmed",
    }


def _validate_header(record: Mapping[str, Any]) -> str | None:
    if any(key not in record for key in _REQUIRED):
        return "MISSING_REQUIRED_FIELDS"
    if record.get("schema_version") != SCHEMA_VERSION:
        return "SCHEMA_VERSION_MISMATCH"

    run = record.get("run")
    if not isinstance(run, Mapping):
        return "RUN_METADATA_MISSING"
    if not all(_text(run.get(key)) for key in ("run_id", "model_id", "model_hash", "model_type", "model_version")):
        return "MODEL_IDENTITY_MISSING"
    if not _sha256(run.get("model_hash")):
        return "INVALID_MODEL_HASH"
    if run.get("model_execution_status") != "complete":
        return "MODEL_EXECUTION_NOT_COMPLETE"

    prediction = record.get("prediction")
    if not isinstance(prediction, Mapping) or not all(
        _text(prediction.get(key)) for key in ("prediction_id", "security", "as_of", "task")
    ):
        return "PREDICTION_METADATA_MISSING"
    if not isinstance(prediction.get("horizon"), (str, int)) or isinstance(prediction.get("horizon"), bool):
        return "PREDICTION_HORIZON_MISSING"

    input_meta = record.get("input")
    if not isinstance(input_meta, Mapping) or not all(
        _text(input_meta.get(key)) for key in ("feature_schema_version", "feature_schema_hash", "input_row_hash")
    ):
        return "INPUT_METADATA_MISSING"
    if not _sha256(input_meta.get("feature_schema_hash")) or not _sha256(input_meta.get("input_row_hash")):
        return "INVALID_INPUT_HASH"
    features = input_meta.get("feature_schema")
    if not isinstance(features, Sequence) or isinstance(features, (str, bytes)):
        return "FEATURE_SCHEMA_MISSING"
    feature_ids: set[str] = set()
    feature_names: set[str] = set()
    for feature in features:
        if not isinstance(feature, Mapping):
            return "FEATURE_SCHEMA_INVALID"
        feature_id, feature_name = feature.get("feature_id"), feature.get("feature_name")
        if not _text(feature_id) or not _text(feature_name):
            return "FEATURE_SCHEMA_INVALID"
        feature_id, feature_name = feature_id.strip(), feature_name.strip()
        if feature_id in feature_ids or feature_name in feature_names:
            return "DUPLICATE_FEATURE_ID_OR_NAME"
        feature_ids.add(feature_id)
        feature_names.add(feature_name)

    method = record.get("method")
    if not isinstance(method, Mapping) or not all(_text(method.get(key)) for key in ("name", "version")):
        return "CONTRIBUTION_METHOD_MISSING"
    if not _text(record.get("output_unit")) or not _text(record.get("calculated_at")):
        return "OUTPUT_UNIT_OR_CALCULATION_TIME_MISSING"
    for key in ("baseline", "raw_model_output"):
        if not isinstance(record.get(key), Mapping):
            return "BASELINE_OR_RAW_OUTPUT_MISSING"
    contributions = record.get("contributions")
    if not isinstance(contributions, Sequence) or isinstance(contributions, (str, bytes)):
        return "CONTRIBUTION_SHAPE_MISMATCH"
    return None


def _lineage(record: Mapping[str, Any]) -> dict[str, Any]:
    run, prediction, input_meta, method = (
        record["run"], record["prediction"], record["input"], record["method"]
    )
    return {
        "run_id": run["run_id"],
        "model_id": run["model_id"],
        "model_hash": run["model_hash"],
        "model_version": run["model_version"],
        "feature_schema_version": input_meta["feature_schema_version"],
        "feature_schema_hash": input_meta["feature_schema_hash"],
        "input_row_hash": input_meta["input_row_hash"],
        "prediction_id": prediction["prediction_id"],
        "task": prediction["task"],
        "horizon": prediction["horizon"],
        "method": method["name"],
        "method_version": method["version"],
        "unit": record["output_unit"],
    }


def _read_component(
    component: Mapping[str, Any], unit: str, expected_lineage: Mapping[str, Any]
) -> tuple[float | None, str | None]:
    value = _finite_number(component.get("value"))
    if value is None:
        return None, "NON_FINITE_OR_NON_NUMERIC_VALUE"
    if component.get("unit") != unit:
        return None, "OUTPUT_UNIT_MISMATCH"
    source = component.get("source")
    if not isinstance(source, Mapping):
        return None, "COMPONENT_SOURCE_MISSING"
    lineage = source.get("lineage")
    if not isinstance(lineage, Mapping) or any(lineage.get(key) != expected for key, expected in expected_lineage.items()):
        return None, "SOURCE_LINEAGE_MISMATCH"
    if not _text(source.get("source_ref")) or not _sha256(source.get("source_hash")):
        return None, "SOURCE_REFERENCE_OR_HASH_INVALID"
    return value, None


def _read_source(source: Any, expected_kind: str) -> tuple[dict[str, str] | None, str | None]:
    if not isinstance(source, Mapping) or source.get("kind") != expected_kind:
        return None, "CONTRIBUTION_SOURCE_MISMATCH"
    if not _text(source.get("source_ref")) or not _sha256(source.get("source_hash")):
        return None, "SOURCE_REFERENCE_OR_HASH_INVALID"
    return {
        "kind": expected_kind,
        "source_ref": source["source_ref"],
        "source_hash": source["source_hash"].lower(),
    }, None


def _empty(
    status: str,
    reason_code: str,
    *,
    run_id: Any = None,
    output_unit: Any = None,
    method: Any = None,
    reconstruction: Any = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "reason_code": reason_code,
        "run_id": run_id,
        "method": method,
        "contributions": [],
        "citations": [],
        "output_unit": output_unit,
        "reconstruction": reconstruction or {"state": "not_attempted"},
        "effect_status": "not_confirmed",
    }


def _safe_method(record: Mapping[str, Any]) -> Any:
    value = record.get("method")
    return dict(value) if isinstance(value, Mapping) else None


def _safe_unit(record: Mapping[str, Any]) -> Any:
    value = record.get("output_unit")
    return value if _text(value) else None


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    converted = float(value)
    return converted if math.isfinite(converted) else None


def _nonnegative_finite(value: Any) -> float | None:
    converted = _finite_number(value)
    return converted if converted is not None and converted >= 0 else None
