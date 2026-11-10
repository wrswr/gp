"""Immutable research candidate snapshot for an uncalibrated raw score.

The record deliberately uses the existing ``forecast_snapshot`` envelope while
keeping direction/probability unavailable.  It is an audit artifact for M0/M1
research only; it cannot be consumed as a formal forecast or recommendation.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
import re
from typing import Any

from research.knowledge_graph.contracts import (
    ContractError,
    forecast_snapshot_artifact_error,
    sha256_json,
    validate_record,
)


SCHEMA_VERSION = "research-raw-score-snapshot-v1"
_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _hash_ok(value: Any) -> bool:
    return isinstance(value, str) and bool(_HASH_RE.fullmatch(value.strip()))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else str(value or "").strip()


def _unavailable(reason: str, *, formal_chain_touched: bool = False) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "unavailable",
        "reason": reason,
        "formal_chain_touched": formal_chain_touched,
        "snapshot": None,
    }


def build_raw_score_candidate_snapshot(
    *,
    instrument_id: str,
    anchor_at: str,
    created_at: str,
    target_version: str,
    model_version: str,
    factor_set_version: str,
    candidate_model_snapshot_id: str,
    raw_score: Any,
    input_refs: Iterable[Mapping[str, Any]],
    feature_values: Mapping[str, Any],
    retrieval_snapshot: Mapping[str, Any],
    pipeline_manifest: Mapping[str, Any],
    request_id: str | None = None,
) -> dict[str, Any]:
    """Create a validated, idempotent, directionless raw-score snapshot."""
    score = None if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)) else float(raw_score)
    if score is None or not math.isfinite(score):
        return _unavailable("raw_score_missing_or_nonfinite")
    if not _text(candidate_model_snapshot_id):
        return _unavailable("candidate_model_snapshot_id_missing")
    refs = [dict(item) for item in input_refs]
    if not refs or any(not isinstance(item, dict) for item in refs):
        return _unavailable("raw_score_input_refs_missing")
    features = dict(feature_values) if isinstance(feature_values, Mapping) else None
    if features is None or any(
        isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value))
        for value in features.values()
    ):
        return _unavailable("raw_score_feature_values_invalid")
    retrieval = dict(retrieval_snapshot) if isinstance(retrieval_snapshot, Mapping) else None
    if retrieval is None:
        return _unavailable("raw_score_retrieval_snapshot_invalid")
    manifest = dict(pipeline_manifest) if isinstance(pipeline_manifest, Mapping) else None
    if manifest is None or manifest.get("status") != "complete":
        return _unavailable("pipeline_code_manifest_incomplete")
    code_hash = manifest.get("pipeline_code_sha256")
    if not _hash_ok(code_hash):
        return _unavailable("pipeline_code_hash_missing")
    try:
        manifest_hash = sha256_json(manifest)
        candidate_forecasts = {
            "status": "candidate_score_only",
            "candidate_model_snapshot_id": _text(candidate_model_snapshot_id),
            "raw_score": score,
            "probability": None,
            "direction": "unknown",
            "calibration_status": "unknown",
            "reason": "uncalibrated_score_is_not_a_probability_or_direction",
        }
        input_hash = sha256_json(refs)
        feature_hash = sha256_json(features)
        retrieval_hash = sha256_json(retrieval)
        candidate_hash = sha256_json(candidate_forecasts)
        identity = {
            "namespace": SCHEMA_VERSION,
            "request_id": _text(request_id),
            "instrument_id": _text(instrument_id),
            "anchor_at": _text(anchor_at),
            "target_version": _text(target_version),
            "input_sha256": input_hash,
            "feature_sha256": feature_hash,
            "retrieval_sha256": retrieval_hash,
            "candidate_forecasts_sha256": candidate_hash,
            "pipeline_code_sha256": code_hash,
            "pipeline_code_manifest_sha256": manifest_hash,
            "model_version": _text(model_version),
            "factor_set_version": _text(factor_set_version),
        }
        snapshot = {
            "schema_version": 1,
            "revision": 1,
            "snapshot_id": sha256_json(identity),
            "instrument_id": _text(instrument_id),
            "anchor_at": _text(anchor_at),
            "created_at": _text(created_at),
            "target_version": _text(target_version),
            "input_sha256": input_hash,
            "pipeline_code_sha256": code_hash,
            "feature_sha256": feature_hash,
            "retrieval_sha256": retrieval_hash,
            "model_version": _text(model_version),
            "factor_set_version": _text(factor_set_version),
            "output_status": "abstain",
            "direction": "unknown",
            "calibration_status": "uncalibrated",
            "reason_codes": ["research_candidate_raw_score_only", "uncalibrated_research_model"],
            "metadata": {
                "research_only": True,
                "formal_chain_touched": False,
                "candidate_forecasts": candidate_forecasts,
                "candidate_forecasts_sha256": candidate_hash,
                "input_refs": refs,
                "feature_values": features,
                "retrieval_snapshot": retrieval,
                "pipeline_code_manifest": manifest,
                "pipeline_code_manifest_sha256": manifest_hash,
                "candidate_model_snapshot_id": _text(candidate_model_snapshot_id),
                "raw_score": score,
                "probability": None,
                "request_id": _text(request_id) if request_id is not None else None,
            },
        }
        snapshot = validate_record("forecast_snapshot", snapshot)
        artifact_error = forecast_snapshot_artifact_error(snapshot)
        if artifact_error is not None:
            return _unavailable(artifact_error)
    except (ContractError, TypeError, ValueError, OverflowError):
        return _unavailable("raw_score_snapshot_contract_invalid")
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "candidate_score_only",
        "formal_chain_touched": False,
        "raw_score": score,
        "snapshot": snapshot,
        "snapshot_sha256": sha256_json(snapshot),
    }


__all__ = ["SCHEMA_VERSION", "build_raw_score_candidate_snapshot"]
