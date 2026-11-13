"""Point-in-time data-readiness contract for the industry-breadth trial.

This is a local, side-effect-free gate.  It does not fetch data or infer
permissions from connectivity.  Any unknown permission, missing artifact,
late availability, or missing hash leaves the breadth input blocked.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
import re
from typing import Any

from research.knowledge_graph.contracts import sha256_json


SCHEMA_VERSION = "industry-breadth-data-readiness-v2"
_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_DATASETS = ("industry_membership", "instrument_status", "historical_prices", "trading_calendar", "adjustment_policy")
_RIGHTS = {"allowed", "denied", "unconfirmed"}


def _clock(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _hash(value: Any) -> bool:
    return isinstance(value, str) and bool(_HASH_RE.fullmatch(value.strip()))


def build_data_readiness(
    *,
    as_of: str,
    source_id: str,
    source_contract_version: str,
    rights_status: str,
    rights_evidence: Mapping[str, Any] | None,
    datasets: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Return ``ready`` only when all W1 PIT and rights evidence is present."""
    reasons: list[str] = []
    cutoff = _clock(as_of)
    if cutoff is None:
        reasons.append("as_of_invalid")
    if not isinstance(source_id, str) or not source_id.strip():
        reasons.append("source_id_missing")
    if not isinstance(source_contract_version, str) or not source_contract_version.strip():
        reasons.append("source_contract_version_missing")
    if rights_status not in _RIGHTS:
        reasons.append("rights_status_invalid")
    elif rights_status != "allowed":
        reasons.append(f"rights_{rights_status}")
    evidence = dict(rights_evidence) if isinstance(rights_evidence, Mapping) else {}
    for field in ("evidence_ref", "verified_by"):
        if not isinstance(evidence.get(field), str) or not evidence[field].strip():
            reasons.append(f"rights_{field}_missing")
    for field in ("evidence_sha256", "terms_document_sha256"):
        if not _hash(evidence.get(field)):
            reasons.append(f"rights_{field}_missing")
    if _clock(evidence.get("verified_at")) is None:
        reasons.append("rights_verified_at_missing")
    raw = datasets if isinstance(datasets, Mapping) else {}
    normalized: dict[str, dict[str, Any]] = {}
    raw_ingested_n = 0
    feature_computable_n = 0
    for dataset in _DATASETS:
        entry = dict(raw.get(dataset, {})) if isinstance(raw.get(dataset, {}), Mapping) else {}
        available_at = _clock(entry.get("available_at"))
        available = entry.get("available") is True
        pit = entry.get("point_in_time") is True
        normalized[dataset] = {
            "available": available,
            "point_in_time": pit,
            "available_at": entry.get("available_at"),
            "artifact_sha256": entry.get("artifact_sha256"),
            "feature_computable": entry.get("feature_computable") is True,
        }
        artifact_valid = _hash(entry.get("artifact_sha256"))
        if available:
            raw_ingested_n += 1
        if (available and artifact_valid and entry.get("feature_computable") is True
                and cutoff is not None and available_at is not None and available_at <= cutoff):
            feature_computable_n += 1
        if not available:
            reasons.append(f"{dataset}_unavailable")
        if not pit:
            reasons.append(f"{dataset}_pit_unconfirmed")
        if cutoff is None or available_at is None:
            reasons.append(f"{dataset}_available_at_missing")
        elif available_at > cutoff:
            reasons.append(f"{dataset}_available_after_cutoff")
        if not _hash(entry.get("artifact_sha256")):
            reasons.append(f"{dataset}_artifact_hash_missing")
    permission_blocked = rights_status != "allowed" or any(reason.startswith("rights_") for reason in reasons)
    data_blocked = any(not reason.startswith("rights_") for reason in reasons)
    raw_ingested = raw_ingested_n == len(_DATASETS)
    feature_computable = feature_computable_n == len(_DATASETS)
    if permission_blocked:
        status = "blocked_permission"
    elif data_blocked:
        status = "blocked_data"
    else:
        status = "ready"
    result = {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "calculation_allowed": status == "ready",
        "raw_ingested_status": "complete" if raw_ingested else "partial_or_unknown",
        "raw_ingested_n": raw_ingested_n,
        "raw_ingested_denominator": len(_DATASETS),
        "feature_computability_status": "computable" if feature_computable else "blocked_or_unknown",
        "feature_computable_n": feature_computable_n,
        "feature_computable_denominator": len(_DATASETS),
        "development_calculation_allowed": feature_computable,
        "confirmatory_eligibility_status": status,
        "confirmatory_eligible": status == "ready",
        "as_of": as_of,
        "source_id": source_id,
        "source_contract_version": source_contract_version,
        "rights_status": rights_status,
        "rights_evidence": {
            "evidence_ref": evidence.get("evidence_ref"),
            "evidence_sha256": evidence.get("evidence_sha256"),
            "terms_document_sha256": evidence.get("terms_document_sha256"),
            "verified_by": evidence.get("verified_by"),
            "verified_at": evidence.get("verified_at"),
        },
        "dataset_denominator": len(_DATASETS),
        "dataset_available_n": sum(item["available"] for item in normalized.values()),
        "dataset_pit_confirmed_n": sum(item["point_in_time"] for item in normalized.values()),
        "datasets": normalized,
        "reason_codes": sorted(set(reasons)),
    }
    result["readiness_sha256"] = sha256_json(result)
    return result


__all__ = ["SCHEMA_VERSION", "build_data_readiness"]
