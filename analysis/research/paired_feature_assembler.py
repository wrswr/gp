"""Research-only feature assembler for a frozen M0/M1 paired manifest.

It reads only caller-supplied ledger rows.  It does not query a provider,
fit a model, emit a formal forecast, or alter the production daily chain.
Missing observations (especially M1 industry breadth) reject that sample and
remain in the denominator; no zero or previous-value fill is performed.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime
import re
from typing import Any

from research.knowledge_graph.contracts import (
    ContractError,
    pit_availability,
    sha256_json,
    validate_record,
)
from research.knowledge_graph.factor_model import _observation_transform_matches_definition


SCHEMA_VERSION = "paired-feature-assembler-v1"
_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ALLOWED_FACTOR_STATUSES = {"research", "trial", "approved"}
_H05_FACTOR_ID = "industry_breadth_3d"
_H05_OUTCOME_ONLY_KEYS = {
    "return_pct", "future_return_pct", "realized_return_pct",
    "outcome_return_pct", "next_3_valid_stock_bars_v1",
}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else str(value or "").strip()


def _hash_ok(value: Any) -> bool:
    return isinstance(value, str) and bool(_HASH_RE.fullmatch(value.strip()))


def _key(row: Mapping[str, Any]) -> tuple[str, str]:
    return _text(row.get("anchor_at")), _text(row.get("instrument_id"))


def _manifest_digest(manifest: Mapping[str, Any]) -> bool:
    body = {key: value for key, value in dict(manifest).items() if key not in {"status", "manifest_sha256"}}
    return _hash_ok(manifest.get("manifest_sha256")) and sha256_json(body) == manifest.get("manifest_sha256")


def _ledger_rows(source_rows: Iterable[Mapping[str, Any]]) -> tuple[dict[tuple[str, str], dict[str, Any]], Counter[str], int]:
    indexed: dict[tuple[str, str], dict[str, Any]] = {}
    reasons: Counter[str] = Counter()
    invalid_n = 0
    for raw in source_rows:
        row = dict(raw) if isinstance(raw, Mapping) else {}
        key = _key(row)
        invalid = []
        if not key[0]:
            invalid.append("source_anchor_missing")
        if not key[1]:
            invalid.append("source_instrument_missing")
        if key in indexed:
            invalid.append("source_duplicate_key")
        if invalid:
            invalid_n += 1
            for reason in invalid:
                reasons[reason] += 1
            continue
        indexed[key] = row
    return indexed, reasons, invalid_n


def _created_before_anchor(row: Mapping[str, Any], anchor_at: str) -> bool:
    try:
        created = datetime.fromisoformat(_text(row.get("created_at")).replace("Z", "+00:00"))
        anchor = datetime.fromisoformat(anchor_at.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    return created.tzinfo is not None and anchor.tzinfo is not None and created <= anchor


def _h05_artifact_error(observation: Mapping[str, Any], definition: Mapping[str, Any]) -> str | None:
    """Require a PIT feature artifact; never accept realized-outcome diagnostics as inputs."""
    definition_metadata = definition.get("metadata") if isinstance(definition.get("metadata"), Mapping) else {}
    metadata = observation.get("metadata") if isinstance(observation.get("metadata"), Mapping) else {}
    if definition_metadata.get("artifact_role") != "pit_feature_definition":
        return "h05_feature_definition_role_invalid"
    if metadata.get("artifact_role") != "pit_feature_observation":
        return "h05_feature_observation_role_invalid"
    if metadata.get("feature_role") != "candidate_predictor":
        return "h05_feature_observation_not_predictor"
    if metadata.get("production_role") != "research_candidate_shadow_only":
        return "h05_production_boundary_invalid"
    if metadata.get("pit_status") != "ready":
        return "h05_pit_observation_not_ready"
    if metadata.get("pit_unknown_member_n") != 0 or metadata.get("pit_coverage") != 1.0:
        return "h05_member_coverage_incomplete"
    if _H05_OUTCOME_ONLY_KEYS.intersection(metadata):
        return "h05_outcome_diagnostic_artifact_rejected"
    if metadata.get("artifact_role") == "outcome_diagnostic":
        return "h05_outcome_diagnostic_artifact_rejected"
    return None


def assemble_research_feature_rows(
    *,
    trial_spec: Mapping[str, Any],
    manifest: Mapping[str, Any],
    source_rows: Iterable[Mapping[str, Any]],
    factor_definitions: Iterable[Mapping[str, Any]],
    side: str,
) -> dict[str, Any]:
    """Assemble one trial side from exact observation ledger revisions."""
    reasons: Counter[str] = Counter()
    if side not in {"m0", "m1"}:
        return {"schema_version": SCHEMA_VERSION, "status": "blocked", "reason_codes": ["trial_side_invalid"], "samples": []}
    try:
        spec = validate_record("trial_spec", dict(trial_spec))
    except (ContractError, TypeError, ValueError) as exc:
        return {"schema_version": SCHEMA_VERSION, "status": "blocked", "reason_codes": [f"trial_spec_invalid:{type(exc).__name__}"], "samples": []}
    if not _manifest_digest(manifest):
        reasons["paired_manifest_hash_mismatch"] += 1
    if manifest.get("status") not in {"ready", "partial"}:
        reasons["paired_manifest_not_usable"] += 1
    if spec.get("metadata", {}).get("common_manifest_sha256") != manifest.get("manifest_sha256"):
        reasons["trial_common_manifest_hash_mismatch"] += 1
    definitions: dict[str, dict[str, Any]] = {}
    for raw in factor_definitions:
        try:
            payload = raw.get("payload") if isinstance(raw, Mapping) and isinstance(raw.get("payload"), dict) else raw
            definition = validate_record("factor_definition", dict(payload))
            definitions[definition["factor_id"]] = definition
        except (ContractError, TypeError, ValueError):
            reasons["factor_definition_invalid"] += 1
    feature_ids = list(spec.get("feature_ids") or [])
    for factor_id in feature_ids:
        if factor_id not in definitions:
            reasons[f"factor_definition_missing:{factor_id}"] += 1
    rows, source_reasons, invalid_source_n = _ledger_rows(source_rows)
    reasons.update(source_reasons)
    common_rows = manifest.get("common_rows") if isinstance(manifest.get("common_rows"), list) else []
    samples: list[dict[str, Any]] = []
    if reasons:
        # Definition/manifest failures are global; still scan the common row
        # denominator below so callers receive complete counts and reasons.
        pass
    for common in common_rows:
        row_key = _key(common)
        source = rows.get(row_key)
        row_reasons: list[str] = []
        if source is None:
            row_reasons.append("source_row_missing")
        else:
            if source.get("label_sha256") != common.get("label_sha256"):
                row_reasons.append("source_label_hash_mismatch")
            if _text(source.get("target_version")) != _text(manifest.get("label_version")):
                row_reasons.append("source_target_version_mismatch")
            observations = source.get("factor_observations")
            if not isinstance(observations, list):
                row_reasons.append("factor_observation_rows_missing")
                observations = []
            selected: list[dict[str, Any]] = []
            for factor_id in feature_ids:
                matches = [item for item in observations if isinstance(item, Mapping) and isinstance(item.get("payload"), dict) and item["payload"].get("factor_id") == factor_id]
                if len(matches) != 1:
                    row_reasons.append(f"feature_missing_or_duplicate:{factor_id}")
                    continue
                ledger = dict(matches[0])
                try:
                    observation = validate_record("factor_observation", dict(ledger["payload"]))
                except (ContractError, TypeError, ValueError):
                    row_reasons.append(f"observation_invalid:{factor_id}")
                    continue
                definition = definitions.get(factor_id)
                if definition is None:
                    continue
                if (ledger.get("record_id") != observation["observation_id"]
                        or ledger.get("revision") != observation["revision"]
                        or ledger.get("payload_sha256") != sha256_json(observation)
                        or not _created_before_anchor(ledger, row_key[0])):
                    row_reasons.append(f"observation_ledger_identity_or_clock_invalid:{factor_id}")
                    continue
                if (observation["instrument_id"] != row_key[1]
                        or observation["anchor_at"] != row_key[0]
                        or observation["factor_version"] != definition["factor_version"]
                        or observation["factor_status"] not in _ALLOWED_FACTOR_STATUSES
                        or not _observation_transform_matches_definition(observation, definition)
                        or observation["availability"] != "available"
                        or not pit_availability("factor_observation", observation, row_key[0])[0]):
                    row_reasons.append(f"observation_identity_version_or_availability_invalid:{factor_id}")
                    continue
                if factor_id == _H05_FACTOR_ID:
                    h05_error = _h05_artifact_error(observation, definition)
                    if h05_error:
                        row_reasons.append(f"{h05_error}:{factor_id}")
                        continue
                selected.append(ledger)
            if not row_reasons:
                samples.append({
                    "sample_id": sha256_json({"side": side, "manifest_sha256": manifest.get("manifest_sha256"), "anchor_at": row_key[0], "instrument_id": row_key[1]}),
                    "instrument_id": row_key[1],
                    "anchor_at": row_key[0],
                    "target_version": manifest.get("label_version"),
                    "label_sha256": common.get("label_sha256"),
                    "factor_observations": selected,
                    "source_row_sha256": source.get("row_sha256"),
                })
        for reason in row_reasons:
            reasons[reason] += 1
    status = "ready" if samples and not reasons else ("partial" if samples else "blocked")
    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "production_role": "research_candidate_shadow_only",
        "formal_chain_touched": False,
        "raw_score_eligible": False,
        "side": side,
        "trial_version_id": spec.get("trial_version_id"),
        "paired_manifest_sha256": manifest.get("manifest_sha256"),
        "requested_common_n": len(common_rows),
        "assembled_n": len(samples),
        "excluded_n": sum(reasons.values()) + invalid_source_n,
        "exclusion_reasons": dict(sorted(reasons.items())),
        "samples": samples,
        "samples_sha256": sha256_json(samples),
    }


__all__ = ["SCHEMA_VERSION", "assemble_research_feature_rows"]
