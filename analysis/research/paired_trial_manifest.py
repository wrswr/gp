"""Research-only M0/M1 paired sample and trial compatibility contracts.

This module does not fit a model or change a production route.  It freezes the
shared T/B intersection metadata that both trial sides must consume, retaining
every excluded row and reason instead of silently shrinking a denominator.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
import re
from typing import Any

from research.knowledge_graph.contracts import sha256_json, validate_record


SCHEMA_VERSION = "paired-trial-manifest-v1"
M1_FACTOR_ID = "industry_breadth_3d"
_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else str(value or "").strip()


def _hash_ok(value: Any) -> bool:
    return isinstance(value, str) and bool(_HASH_RE.fullmatch(value.strip()))


def _row_key(row: Mapping[str, Any]) -> tuple[str, str]:
    return _text(row.get("anchor_at")), _text(row.get("instrument_id"))


def _input_hash(rows: list[Mapping[str, Any]]) -> str:
    # Input ordering is an ingestion detail; hash the canonical row set so a
    # stable manifest cannot change merely because a provider returned rows in
    # a different order.  Duplicate rows are retained and therefore remain
    # visible in the hash and denominator.
    canonical = [dict(row) for row in rows]
    canonical.sort(key=lambda row: (_row_key(row), _text(row.get("row_sha256")), sha256_json(row)))
    return sha256_json(canonical)


def _index_rows(rows: list[Mapping[str, Any]], side: str) -> tuple[dict[tuple[str, str], dict[str, Any]], Counter[str], int]:
    indexed: dict[tuple[str, str], dict[str, Any]] = {}
    reasons: Counter[str] = Counter()
    invalid_n = 0
    for raw in rows:
        row = dict(raw) if isinstance(raw, Mapping) else {}
        key = _row_key(row)
        invalid: list[str] = []
        if not key[0]:
            invalid.append("anchor_at_missing")
        if not key[1]:
            invalid.append("instrument_id_missing")
        if not _hash_ok(row.get("row_sha256")):
            invalid.append("row_sha256_missing")
        if not _hash_ok(row.get("label_sha256")):
            invalid.append("label_sha256_missing")
        if _text(row.get("target_version")) == "":
            invalid.append("target_version_missing")
        if key in indexed:
            invalid.append("duplicate_row_key")
        if invalid:
            invalid_n += 1
            for reason in invalid:
                reasons[f"{side}:{reason}"] += 1
            continue
        indexed[key] = row
    return indexed, reasons, invalid_n


def build_paired_sample_manifest(
    *,
    paired_experiment_id: str,
    label_version: str,
    m0_rows: Iterable[Mapping[str, Any]],
    m1_rows: Iterable[Mapping[str, Any]],
    shared_design: Mapping[str, Any],
) -> dict[str, Any]:
    """Build a deterministic common-row manifest for M0 and M1.

    A row is paired only when both sides expose the same anchor/instrument,
    mature label identity and target version, and both sides explicitly mark
    their feature inputs as available.  The function never fills or falls
    back; every non-paired key is retained in the exclusion denominator.
    """
    left = [dict(item) for item in m0_rows]
    right = [dict(item) for item in m1_rows]
    experiment = _text(paired_experiment_id)
    target = _text(label_version)
    if not experiment or not target:
        return {
            "schema_version": SCHEMA_VERSION,
            "status": "blocked",
            "reason_codes": ["paired_experiment_or_label_version_missing"],
            "paired_experiment_id": experiment,
            "label_version": target,
            "m0_requested_n": len(left), "m1_requested_n": len(right),
            "m0_input_sha256": _input_hash(left), "m1_input_sha256": _input_hash(right),
            "paired_n": 0, "excluded_n": 0, "exclusion_reasons": {},
            "common_rows": [], "common_rowset_sha256": sha256_json([]),
            "shared_design": dict(shared_design or {}),
        }

    m0, reasons, invalid_m0 = _index_rows(left, "m0")
    m1, right_reasons, invalid_m1 = _index_rows(right, "m1")
    reasons.update(right_reasons)
    common_rows: list[dict[str, Any]] = []
    union_keys = sorted(set(m0) | set(m1))
    for key in union_keys:
        left_row, right_row = m0.get(key), m1.get(key)
        row_reasons: list[str] = []
        if left_row is None:
            row_reasons.append("m0_row_missing")
        if right_row is None:
            row_reasons.append("m1_row_missing")
        if left_row is not None and right_row is not None:
            if _text(left_row.get("target_version")) != target or _text(right_row.get("target_version")) != target:
                row_reasons.append("target_version_mismatch")
            if left_row.get("label_sha256") != right_row.get("label_sha256"):
                row_reasons.append("label_hash_mismatch")
            if _text(left_row.get("label_status")) != "matured" or _text(right_row.get("label_status")) != "matured":
                row_reasons.append("label_not_matured")
            if left_row.get("feature_available") is not True:
                row_reasons.append("m0_feature_unavailable")
            if right_row.get("feature_available") is not True:
                row_reasons.append("m1_feature_unavailable")
            if not _hash_ok(left_row.get("feature_input_sha256")):
                row_reasons.append("m0_feature_input_hash_missing")
            if not _hash_ok(right_row.get("feature_input_sha256")):
                row_reasons.append("m1_feature_input_hash_missing")
        if row_reasons:
            for reason in row_reasons:
                reasons[reason] += 1
            continue
        common_rows.append({
            "anchor_at": key[0],
            "instrument_id": key[1],
            "target_version": target,
            "label_sha256": left_row["label_sha256"],
            "m0_row_sha256": left_row["row_sha256"],
            "m1_row_sha256": right_row["row_sha256"],
            "m0_feature_input_sha256": left_row["feature_input_sha256"],
            "m1_feature_input_sha256": right_row["feature_input_sha256"],
        })

    common_rows.sort(key=lambda row: (row["anchor_at"], row["instrument_id"]))
    status = "ready" if common_rows and not reasons else ("partial" if common_rows else "blocked")
    reason_codes = sorted(reasons)
    body = {
        "schema_version": SCHEMA_VERSION,
        "paired_experiment_id": experiment,
        "label_version": target,
        "m0_requested_n": len(left),
        "m1_requested_n": len(right),
        "m0_valid_n": len(m0),
        "m1_valid_n": len(m1),
        "union_key_n": len(union_keys),
        "paired_n": len(common_rows),
        "excluded_n": sum(reasons.values()) + invalid_m0 + invalid_m1,
        "invalid_m0_n": invalid_m0,
        "invalid_m1_n": invalid_m1,
        "m0_input_sha256": _input_hash(left),
        "m1_input_sha256": _input_hash(right),
        "common_rows": common_rows,
        "common_rowset_sha256": sha256_json(common_rows),
        "exclusion_reasons": dict(sorted(reasons.items())),
        "reason_codes": reason_codes,
        "shared_design": dict(shared_design or {}),
    }
    result = {
        **body,
        "status": status,
        "manifest_sha256": sha256_json(body),
    }
    return result


def validate_paired_trial_specs(
    m0_spec: Mapping[str, Any],
    m1_spec: Mapping[str, Any],
    *,
    manifest: Mapping[str, Any],
) -> dict[str, Any]:
    """Check that M0/M1 differ only in the preregistered candidate surface."""
    reasons: list[str] = []
    manifest_body = {key: value for key, value in dict(manifest).items() if key not in {"status", "manifest_sha256"}}
    if not _hash_ok(manifest.get("manifest_sha256")) or sha256_json(manifest_body) != manifest.get("manifest_sha256"):
        reasons.append("paired_manifest_hash_mismatch")
    try:
        left = validate_record("trial_spec", dict(m0_spec))
        right = validate_record("trial_spec", dict(m1_spec))
    except Exception as exc:  # contract output is deliberately de-identified
        return {"status": "blocked", "reason_codes": [f"trial_spec_invalid:{type(exc).__name__}"]}
    if manifest.get("status") not in {"ready", "partial"} or not manifest.get("manifest_sha256"):
        reasons.append("paired_manifest_not_usable")
    shared_design = manifest.get("shared_design") if isinstance(manifest.get("shared_design"), dict) else {}
    shared_metadata_fields = ("fit_data_cutoff", "train_rowset_sha256", "validation_roster_sha256", "confirmation_roster_sha256", "universe_roster_sha256")
    for spec_name, spec in (("m0", left), ("m1", right)):
        metadata = spec.get("metadata") if isinstance(spec.get("metadata"), dict) else {}
        if metadata.get("paired_experiment_id") != manifest.get("paired_experiment_id"):
            reasons.append(f"{spec_name}_paired_experiment_mismatch")
        if metadata.get("common_manifest_sha256") != manifest.get("manifest_sha256"):
            reasons.append(f"{spec_name}_common_manifest_hash_mismatch")
        for field in ("fit_data_cutoff", "train_rowset_sha256", "validation_roster_sha256", "confirmation_roster_sha256", "universe_roster_sha256"):
            if field not in metadata:
                reasons.append(f"{spec_name}_{field}_missing")
            elif field in shared_design and metadata.get(field) != shared_design.get(field):
                reasons.append(f"{spec_name}_{field}_manifest_mismatch")
        if metadata.get("fit_data_cutoff") != spec.get("fit_data_cutoff"):
            reasons.append(f"{spec_name}_fit_data_cutoff_spec_mismatch")
    shared_fields = (
        "target_version", "fit_data_cutoff", "transform_spec", "missing_spec",
        "normalization_spec", "training_config", "baseline_ids",
        "evaluation_protocol_id", "random_seed",
    )
    for field in shared_fields:
        if left.get(field) != right.get(field):
            reasons.append(f"shared_field_mismatch:{field}")
    left_meta, right_meta = left.get("metadata", {}), right.get("metadata", {})
    for field in ("paired_experiment_id", "common_manifest_sha256", *shared_metadata_fields):
        if left_meta.get(field) != right_meta.get(field):
            reasons.append(f"shared_metadata_mismatch:{field}")
    if M1_FACTOR_ID not in right.get("feature_ids", []):
        reasons.append("m1_industry_breadth_feature_missing")
    if M1_FACTOR_ID in left.get("feature_ids", []):
        reasons.append("m0_must_not_include_industry_breadth_feature")
    if left.get("feature_ids") != ["return_3d"]:
        reasons.append("m0_baseline_must_be_single_return_3d")
    if set(right.get("feature_ids", [])) != {"return_3d", M1_FACTOR_ID} or len(right.get("feature_ids", [])) != 2:
        reasons.append("m1_feature_set_must_be_return_3d_plus_industry_breadth")
    if set(left.get("factor_versions", {})) != {"return_3d"}:
        reasons.append("m0_factor_versions_must_match_single_return_3d")
    if set(right.get("factor_versions", {})) != {"return_3d", M1_FACTOR_ID}:
        reasons.append("m1_factor_versions_must_match_trial_features")
    return {
        "status": "ready" if not reasons else "blocked",
        "reason_codes": sorted(set(reasons)),
        "m0_trial_spec_sha256": left.get("spec_sha256"),
        "m1_trial_spec_sha256": right.get("spec_sha256"),
        "paired_manifest_sha256": manifest.get("manifest_sha256"),
        "paired_n": manifest.get("paired_n", 0),
        "excluded_n": manifest.get("excluded_n", 0),
    }


__all__ = ["SCHEMA_VERSION", "build_paired_sample_manifest", "validate_paired_trial_specs"]
