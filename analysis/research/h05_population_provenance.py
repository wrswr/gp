"""Join existing Knowledge Graph rosters to H05 trial samples without widening scope.

This module does not create a roster, infer universe representativeness, or
register a trial.  It verifies the relationship between already-frozen KG
records and records whether the source-pool selection process is documented.
"""
from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from research.knowledge_graph.contracts import ContractError, sha256_json, validate_record


SCHEMA_VERSION = "h05-population-provenance-audit-v1"
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_SELECTION_FLAGS = (
    "uses_opportunity_scorer",
    "uses_prior_recommendations",
    "uses_watchlist",
    "uses_manual_selection",
)


def _hash_ok(value: Any) -> bool:
    return isinstance(value, str) and bool(_HASH_RE.fullmatch(value.strip().lower()))


def audit_h05_population_provenance(
    *,
    trial_spec: Mapping[str, Any],
    universe_roster: Mapping[str, Any],
    paired_manifest: Mapping[str, Any],
    selection_audit: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Return a fail-closed, per-anchor population and roster binding audit."""
    reasons: set[str] = set()
    try:
        spec = validate_record("trial_spec", dict(trial_spec))
    except (ContractError, TypeError, ValueError):
        spec = {}
        reasons.add("trial_spec_invalid")
    try:
        roster = validate_record("universe_roster", dict(universe_roster))
    except (ContractError, TypeError, ValueError):
        roster = {}
        reasons.add("universe_roster_invalid")

    manifest = dict(paired_manifest) if isinstance(paired_manifest, Mapping) else {}
    manifest_body = {key: value for key, value in manifest.items() if key not in {"status", "manifest_sha256"}}
    manifest_hash = manifest.get("manifest_sha256")
    if not _hash_ok(manifest_hash) or sha256_json(manifest_body) != manifest_hash:
        reasons.add("paired_manifest_hash_invalid")
    if manifest.get("status") not in {"ready", "partial"}:
        reasons.add("paired_manifest_not_usable")

    metadata = spec.get("metadata") if isinstance(spec.get("metadata"), Mapping) else {}
    shared_design = manifest.get("shared_design") if isinstance(manifest.get("shared_design"), Mapping) else {}
    roster_hash = roster.get("roster_sha256")
    if not spec:
        reasons.add("frozen_trial_spec_required")
    else:
        if spec.get("status") != "frozen":
            reasons.add("trial_spec_not_frozen")
        if metadata.get("paired_experiment_id") != manifest.get("paired_experiment_id"):
            reasons.add("trial_paired_experiment_mismatch")
        if metadata.get("common_manifest_sha256") != manifest_hash:
            reasons.add("trial_common_manifest_hash_mismatch")
        if metadata.get("universe_roster_sha256") != roster_hash:
            reasons.add("trial_universe_roster_hash_mismatch")
    if not roster:
        reasons.add("frozen_roster_required")
    else:
        if roster.get("trial_version_id") != spec.get("trial_version_id"):
            reasons.add("roster_trial_version_mismatch")
        if roster.get("trial_spec_sha256") != spec.get("spec_sha256"):
            reasons.add("roster_trial_spec_hash_mismatch")
        if roster.get("status") != "ready":
            reasons.add("roster_not_ready")
        if shared_design.get("universe_roster_sha256") != roster_hash:
            reasons.add("manifest_universe_roster_hash_mismatch")

    anchor = roster.get("anchor_at")
    common_rows = manifest.get("common_rows") if isinstance(manifest.get("common_rows"), list) else []
    anchor_rows = [row for row in common_rows if isinstance(row, Mapping) and row.get("anchor_at") == anchor]
    if not anchor_rows:
        reasons.add("paired_manifest_has_no_rows_for_roster_anchor")
    selected_ids = set(roster.get("selected_instrument_ids") or [])
    for row in anchor_rows:
        if row.get("instrument_id") not in selected_ids:
            reasons.add("paired_member_outside_frozen_roster")
            break

    audit = dict(selection_audit) if isinstance(selection_audit, Mapping) else {}
    required_text = ("input_population_id", "input_population_scope", "selection_source",
                     "roster_builder_version")
    for field in required_text:
        if not isinstance(audit.get(field), str) or not audit[field].strip():
            reasons.add(f"selection_audit_{field}_missing")
    for field in _SELECTION_FLAGS:
        if not isinstance(audit.get(field), bool):
            reasons.add(f"selection_audit_{field}_missing")
    if not _hash_ok(audit.get("source_pool_sha256")):
        reasons.add("selection_audit_source_pool_hash_missing")
    elif roster and audit.get("source_pool_sha256") != roster.get("source_pool_sha256"):
        reasons.add("selection_audit_source_pool_hash_mismatch")
    if not _hash_ok(audit.get("roster_builder_code_sha256")):
        reasons.add("selection_audit_builder_code_hash_missing")

    population_known = not any(reason.startswith("selection_audit_") for reason in reasons)
    conditional = any(audit.get(flag) is True for flag in _SELECTION_FLAGS)
    body = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete" if not reasons else "population_provenance_incomplete",
        "reason_codes": sorted(reasons),
        "trial_version_id": spec.get("trial_version_id"),
        "trial_spec_sha256": spec.get("spec_sha256"),
        "paired_experiment_id": manifest.get("paired_experiment_id"),
        "paired_manifest_sha256": manifest_hash,
        "roster_sha256": roster_hash,
        "anchor_at": anchor,
        "sampling_seed": roster.get("sampling_seed"),
        "input_population_id": audit.get("input_population_id"),
        "input_population_scope": audit.get("input_population_scope"),
        "selection_source": audit.get("selection_source"),
        "selection_audit": {field: audit.get(field) for field in (*_SELECTION_FLAGS, "roster_builder_version")},
        "source_pool_sha256": roster.get("source_pool_sha256"),
        "source_pool_count": roster.get("source_pool_count"),
        "eligible_pool_count": roster.get("eligible_pool_count"),
        "selected_count": roster.get("selected_count"),
        "selected_instrument_ids_sha256": sha256_json(roster.get("selected_instrument_ids", [])),
        "paired_anchor_requested_n": sum(1 for row in common_rows if isinstance(row, Mapping) and row.get("anchor_at") == anchor),
        "population_provenance_known": population_known,
        "conditional_population": conditional,
        "generalization_scope": "conditional_population_only" if conditional else audit.get("input_population_scope", "unknown"),
    }
    body["audit_sha256"] = sha256_json(body)
    return body


__all__ = ["SCHEMA_VERSION", "audit_h05_population_provenance"]
