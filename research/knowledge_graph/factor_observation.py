"""Versioned, no-zero-imputation factor observation construction."""
from __future__ import annotations

import math
from typing import Any, Iterable

from .contracts import sha256_json, validate_record


def _mapped_value(definition: dict[str, Any], raw_value: Any, *, source_coverage_complete: bool) -> tuple[float | None, str, str | None]:
    operator = definition.get("calculation", {}).get("operator")
    if operator == "event_presence":
        if raw_value is True:
            return 1.0, "available", None
        if raw_value is False and source_coverage_complete:
            return 0.0, "available", None
        return None, "unknown", "absence_not_proven_by_complete_source_coverage"
    if operator == "numeric_identity":
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)) or not math.isfinite(float(raw_value)):
            return None, "missing", "numeric_input_missing_or_invalid"
        return float(raw_value), "available", None
    if operator == "categorical_map":
        value_map = definition.get("calculation", {}).get("value_map")
        if not isinstance(value_map, dict) or not isinstance(raw_value, str) or raw_value not in value_map:
            return None, "unknown", "categorical_value_has_no_frozen_mapping"
        value = value_map[raw_value]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            return None, "unknown", "frozen_mapping_value_invalid"
        return float(value), "available", None
    if operator == "numeric_log1p":
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)) or not math.isfinite(float(raw_value)) or float(raw_value) <= -1:
            return None, "missing", "log1p_input_missing_or_out_of_domain"
        return math.log1p(float(raw_value)), "available", None
    if operator == "net_equal_weighted_breadth_v1":
        # The PIT industry-breadth candidate is a bounded diagnostic, not a
        # probability.  A value is usable only when the member coverage
        # manifest proves that every expected member was classified.  Missing
        # members must remain unknown; never turn them into zero or carry the
        # prior observation forward.
        if not source_coverage_complete:
            return None, "unknown", "breadth_coverage_not_complete"
        if (isinstance(raw_value, bool) or not isinstance(raw_value, (int, float))
                or not math.isfinite(float(raw_value))):
            return None, "unknown", "breadth_value_missing_or_invalid"
        value = float(raw_value)
        if value < -1.0 or value > 1.0:
            return None, "unknown", "breadth_value_out_of_domain"
        return value, "available", None
    return None, "unknown", "unsupported_or_unfrozen_calculation_operator"


def build_factor_observation(
    definition: dict[str, Any], *, instrument_id: str, anchor_at: str,
    available_at: str, raw_value: Any, input_refs: Iterable[dict[str, Any]],
    source_coverage_complete: bool = False, conflict: bool = False,
    unit: str | None = None, revision: int = 1,
) -> dict[str, Any]:
    """Build one feature value only under its explicit versioned calculation."""
    definition = validate_record("factor_definition", definition)
    refs = list(input_refs)
    if not refs or any(not isinstance(ref, dict) for ref in refs):
        raise ValueError("factor_input_refs_required")
    if source_coverage_complete and not any(ref.get("kind") == "coverage_manifest" and isinstance(ref.get("sha256"), str) for ref in refs):
        source_coverage_complete = False
    value, availability, missing_reason = _mapped_value(definition, raw_value, source_coverage_complete=source_coverage_complete)
    if conflict:
        value, availability, missing_reason = None, "conflict", "source_or_entity_conflict"
    elif definition["lifecycle_status"] in {"suspended", "retired"}:
        value, availability, missing_reason = None, "unknown", "factor_lifecycle_not_active"
    if availability != "available":
        value = None
    identity = {
        "factor_version_id": definition["factor_version_id"], "instrument_id": instrument_id,
        "anchor_at": anchor_at, "available_at": available_at,
        "input_refs": refs, "transform_version": definition["calculation"].get("version", "unknown"),
    }
    observation_id = sha256_json(identity)
    status = definition["lifecycle_status"]
    payload = {
        "schema_version": 1, "revision": revision, "observation_id": observation_id,
        "factor_id": definition["factor_id"], "factor_version": definition["factor_version"],
        "factor_status": status, "instrument_id": instrument_id,
        "anchor_at": anchor_at, "available_at": available_at,
        "value": value, "unit": unit, "availability": availability,
        "input_refs": refs, "transform_version": definition["calculation"].get("version", "unknown"),
        "missing_reason": missing_reason,
        "metadata": {"source_coverage_complete": bool(source_coverage_complete), "review_status": definition.get("review_status", "pending")},
    }
    return validate_record("factor_observation", payload)
