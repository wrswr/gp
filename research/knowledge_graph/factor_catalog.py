"""Deterministic registration helpers for automatically discovered factors."""
from __future__ import annotations

from typing import Any, Iterable

from .contracts import sha256_json, validate_record


def candidate_definitions_from_events(events: Iterable[dict[str, Any]], *, code_sha256: str, revision: int = 1) -> dict[str, Any]:
    """Create research-pool definitions only; never promote extracted factors."""
    candidates: dict[str, dict[str, Any]] = {}
    rejected: dict[str, int] = {}
    requested = 0
    for event in events:
        requested += 1
        try:
            event = validate_record("event", event)
        except (ValueError, TypeError):
            rejected["event_contract_invalid"] = rejected.get("event_contract_invalid", 0) + 1
            continue
        factor_id = event.get("metadata", {}).get("factor_candidate_id") if isinstance(event.get("metadata"), dict) else None
        if not isinstance(factor_id, str) or not factor_id:
            rejected["factor_candidate_missing"] = rejected.get("factor_candidate_missing", 0) + 1
            continue
        reference = event["evidence_refs"][0] if event["evidence_refs"] else {}
        doc_id = reference.get("doc_id")
        if not isinstance(doc_id, str) or not doc_id:
            rejected["source_evidence_missing"] = rejected.get("source_evidence_missing", 0) + 1
            continue
        item = candidates.setdefault(factor_id, {
            "factor_id": factor_id, "factor_version": "1",
            "factor_version_id": f"{factor_id}:v1",
            "lifecycle_status": "candidate", "review_status": "pending",
            "definition": {"kind": "event_category", "category": factor_id, "source_status": "candidate_only"},
            "inputs": [{"event_type": event["event_type"]}],
            "calculation": {"operator": "event_presence", "version": "1", "direction_inference": False},
            "missing_policy": {"default": "unknown", "zero_only_with_complete_source_coverage": True},
            "normalization": {"operator": "none", "version": "1"},
            "interaction_terms": [], "source_refs": [],
            "code_sha256": code_sha256,
            "knowledge_at": event.get("first_seen_at"),
            "time_precision": event.get("time_precision", "unknown"),
        })
        item["source_refs"].append({"source_id": reference.get("source_id"), "doc_id": doc_id, "content_sha256": reference.get("content_sha256"), "event_id": event["event_id"]})
        if item["knowledge_at"] is None:
            item["knowledge_at"] = event.get("published_at")
    output = []
    for factor_id, item in sorted(candidates.items()):
        item["revision"] = revision
        item["schema_version"] = 1
        # Retain every source but deduplicate identical provenance rows.
        unique_refs = {sha256_json(ref): ref for ref in item["source_refs"]}
        item["source_refs"] = [unique_refs[key] for key in sorted(unique_refs)]
        try:
            output.append(validate_record("factor_definition", item))
        except (ValueError, TypeError):
            rejected["candidate_definition_invalid"] = rejected.get("candidate_definition_invalid", 0) + 1
    return {"requested_events": requested, "candidate_factor_count": len(output), "rejected": dict(sorted(rejected.items())), "factor_definitions": output}
