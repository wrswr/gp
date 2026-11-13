"""Research-only adapter from the PIT breadth result to the KG factor contract.

The adapter deliberately keeps ``industry_breadth_3d`` outside the production
factor registry.  It creates a versioned candidate definition and a normal
``factor_observation`` record so W3 trials can use the same ledger contract as
other factors, while preserving unknown coverage and the complete PIT roster
hashes.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import re
from typing import Any

from research.knowledge_graph.contracts import sha256_json, validate_record
from research.knowledge_graph.factor_observation import build_factor_observation

from .industry_breadth_pit import FACTOR_ID, FACTOR_VERSION, SCHEMA_VERSION, build_industry_breadth_pit


OBSERVATION_CALCULATION_VERSION = "net-equal-weighted-breadth-v1"
_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def build_industry_breadth_definition(
    *,
    code_sha256: str,
    knowledge_at: str,
    source_refs: Iterable[Mapping[str, Any]],
    revision: int = 1,
) -> dict[str, Any]:
    """Return a research-pool definition for the PIT breadth candidate.

    ``review_status`` intentionally remains ``pending``: this definition is
    suitable for shadow/trial construction only and cannot be promoted by this
    helper.  Callers must provide at least one source identity; authorization
    and point-in-time coverage are retained as explicit evidence, not inferred.
    """
    refs = [dict(item) for item in source_refs]
    if not refs or any(not isinstance(item.get("source_id"), str) or not item["source_id"] for item in refs):
        raise ValueError("industry_breadth_source_refs_required")
    definition = {
        "schema_version": 1,
        "revision": revision,
        "factor_version_id": f"{FACTOR_ID}:{FACTOR_VERSION}",
        "factor_id": FACTOR_ID,
        "factor_version": FACTOR_VERSION,
        "lifecycle_status": "research",
        "review_status": "pending",
        "definition": {
            "kind": "net_equal_weighted_industry_breadth",
            "direction": "up_minus_down_over_known_members",
            "research_only": True,
            "probability": False,
        },
        "inputs": [
            {"kind": "pit_industry_member_roster", "required": True},
            {"kind": "past_return_3d", "version": "daily-p0-v1", "required": True},
            {"kind": "market_calendar", "required": True},
            {"kind": "adjustment_contract", "required": True},
        ],
        "calculation": {
            "operator": "net_equal_weighted_breadth_v1",
            "version": OBSERVATION_CALCULATION_VERSION,
            "range": [-1.0, 1.0],
            "formula": "(up_n-down_n)/(up_n+down_n+flat_n)",
        },
        "missing_policy": {
            "default": "unknown",
            "zero_only_with_complete_source_coverage": True,
            "no_prior_fill": True,
        },
        "normalization": {"operator": "none", "version": "none-v1"},
        "interaction_terms": [],
        "source_refs": refs,
        "code_sha256": code_sha256,
        "knowledge_at": knowledge_at,
        "time_precision": "instant",
        "metadata": {
            "artifact_role": "pit_feature_definition",
            "target_version": "next_3_valid_stock_bars_v1",
            "production_role": "research_candidate_shadow_only",
        },
    }
    return validate_record("factor_definition", definition)


def _hash_ref(kind: str, value: Any) -> dict[str, str]:
    if not isinstance(value, str) or not _HASH_RE.fullmatch(value):
        raise ValueError(f"industry_breadth_{kind}_hash_required")
    return {"kind": kind, "sha256": value}


def build_industry_breadth_observation(
    definition: Mapping[str, Any],
    *,
    pit_result: Mapping[str, Any],
    instrument_id: str,
    available_at: str,
    input_refs: Iterable[Mapping[str, Any]],
    revision: int = 1,
) -> dict[str, Any]:
    """Adapt one PIT result into a KG observation without filling unknowns."""
    definition = validate_record("factor_definition", dict(definition))
    pit = dict(pit_result)
    if pit.get("factor_id") != FACTOR_ID or pit.get("factor_version") != FACTOR_VERSION:
        raise ValueError("industry_breadth_factor_identity_mismatch")
    if pit.get("formal_usable_for_prediction") is not False:
        raise ValueError("industry_breadth_production_role_mismatch")
    refs = [dict(item) for item in input_refs]
    if not refs or any(not isinstance(item, dict) for item in refs):
        raise ValueError("industry_breadth_input_refs_required")
    refs.extend([
        _hash_ref("pit_roster", pit.get("member_roster_sha256")),
        _hash_ref("pit_member_rows", pit.get("row_hashes_sha256")),
    ])
    complete = (
        pit.get("status") == "ready"
        and pit.get("unknown_member_n") == 0
        and pit.get("coverage") == 1.0
        and isinstance(pit.get("value"), (int, float))
    )
    if complete:
        refs.append(_hash_ref("coverage_manifest", pit.get("member_roster_sha256")))
    observation = build_factor_observation(
        definition,
        instrument_id=instrument_id,
        anchor_at=str(pit.get("anchor_at", "")),
        available_at=available_at,
        raw_value=pit.get("value") if complete else None,
        input_refs=refs,
        source_coverage_complete=complete,
        unit="bounded_breadth",
        revision=revision,
    )
    metadata = dict(observation.get("metadata") or {})
    metadata.update({
        "research_only": True,
        "artifact_role": "pit_feature_observation",
        "feature_role": "candidate_predictor",
        "pit_status": pit.get("status", "unknown"),
        "pit_reason_codes": list(pit.get("reason_codes") or []),
        "pit_member_roster_n": pit.get("member_roster_n"),
        "pit_eligible_member_n": pit.get("eligible_member_n"),
        "pit_valid_member_n": pit.get("valid_member_n"),
        "pit_unknown_member_n": pit.get("unknown_member_n"),
        "pit_excluded_member_n": pit.get("excluded_member_n"),
        "pit_coverage": pit.get("coverage"),
        "pit_member_roster_sha256": pit.get("member_roster_sha256"),
        "pit_row_hashes_sha256": pit.get("row_hashes_sha256"),
        "production_role": "research_candidate_shadow_only",
    })
    observation["metadata"] = metadata
    return validate_record("factor_observation", observation)


__all__ = [
    "OBSERVATION_CALCULATION_VERSION",
    "build_industry_breadth_definition",
    "build_industry_breadth_observation",
    "build_industry_breadth_pit",
]
