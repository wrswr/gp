"""Forward-only shadow slot contract for candidate snapshots and labels.

The helper creates no network request and no store mutation.  It records the
anchor-time candidate snapshot and later accepts only its exact matured label,
keeping authorization/data readiness unknown until the real runtime supplies
evidence.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from research.knowledge_graph.contracts import ContractError, sha256_json, validate_record


SCHEMA_VERSION = "forward-shadow-slot-v1"


def _pending(slot: dict[str, Any], reason: str) -> dict[str, Any]:
    result = dict(slot)
    result.update({"status": "pending_label", "reason": reason, "label": None})
    result["slot_sha256"] = sha256_json({key: value for key, value in result.items() if key != "slot_sha256"})
    return result


def create_forward_shadow_slot(
    *,
    snapshot_ledger: Mapping[str, Any],
    target_version: str,
    anchor_at: str,
    captured_at: str,
    source_contract_id: str,
    authorization_status: str = "unknown",
) -> dict[str, Any]:
    """Bind one candidate snapshot to a future label without filling it."""
    try:
        ledger = dict(snapshot_ledger)
        snapshot = validate_record("forecast_snapshot", dict(ledger["payload"]))
    except (KeyError, ContractError, TypeError, ValueError):
        return {"schema_version": SCHEMA_VERSION, "status": "unavailable", "reason": "snapshot_ledger_invalid", "slot_sha256": None}
    if (ledger.get("record_id") != snapshot["snapshot_id"]
            or ledger.get("revision") != snapshot["revision"]
            or ledger.get("payload_sha256") != sha256_json(snapshot)):
        return {"schema_version": SCHEMA_VERSION, "status": "unavailable", "reason": "snapshot_ledger_hash_mismatch", "slot_sha256": None}
    if snapshot["anchor_at"] != anchor_at or snapshot["target_version"] != target_version:
        return {"schema_version": SCHEMA_VERSION, "status": "unavailable", "reason": "snapshot_anchor_or_target_mismatch", "slot_sha256": None}
    if snapshot.get("metadata", {}).get("formal_chain_touched") is not False:
        return {"schema_version": SCHEMA_VERSION, "status": "unavailable", "reason": "formal_chain_touched", "slot_sha256": None}
    if authorization_status not in {"unknown", "pending", "verified"}:
        return {"schema_version": SCHEMA_VERSION, "status": "unavailable", "reason": "authorization_status_invalid", "slot_sha256": None}
    base = {
        "schema_version": SCHEMA_VERSION,
        "slot_id": sha256_json({"snapshot_id": snapshot["snapshot_id"], "snapshot_revision": snapshot["revision"], "anchor_at": anchor_at, "target_version": target_version}),
        "instrument_id": snapshot["instrument_id"],
        "anchor_at": anchor_at,
        "captured_at": captured_at,
        "target_version": target_version,
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_revision": snapshot["revision"],
        "snapshot_payload_sha256": ledger["payload_sha256"],
        "source_contract_id": source_contract_id,
        "authorization_status": authorization_status,
        "production_role": "research_candidate_shadow_only",
        "formal_chain_touched": False,
        "label": None,
    }
    return _pending(base, "awaiting_next_3_valid_stock_bars_v1_maturity")


def attach_forward_shadow_label(slot: Mapping[str, Any], label_ledger: Mapping[str, Any]) -> dict[str, Any]:
    """Attach only the exact, mature label for the slot's snapshot."""
    current = dict(slot)
    if current.get("status") not in {"pending_label", "complete"}:
        return {**current, "status": "unavailable", "reason": "shadow_slot_not_pending", "slot_sha256": None}
    try:
        ledger = dict(label_ledger)
        label = validate_record("label_event", dict(ledger["payload"]))
    except (KeyError, ContractError, TypeError, ValueError):
        return {**current, "status": "unavailable", "reason": "label_ledger_invalid", "slot_sha256": None}
    if (ledger.get("record_id") != label["label_id"]
            or ledger.get("revision") != label["revision"]
            or ledger.get("payload_sha256") != sha256_json(label)):
        return {**current, "status": "unavailable", "reason": "label_ledger_hash_mismatch", "slot_sha256": None}
    if label["snapshot_id"] != current.get("snapshot_id") or label["target_version"] != current.get("target_version"):
        return {**current, "status": "unavailable", "reason": "label_snapshot_or_target_mismatch", "slot_sha256": None}
    if label["status"] != "matured":
        return _pending(current, f"label_{label['status']}")
    result = {**current, "status": "complete", "reason": None, "label": {"record_id": ledger["record_id"], "revision": ledger["revision"], "payload_sha256": ledger["payload_sha256"], "direction": label["direction"], "matured_at": label["matured_at"]}}
    result["slot_sha256"] = sha256_json({key: value for key, value in result.items() if key != "slot_sha256"})
    return result


__all__ = ["SCHEMA_VERSION", "attach_forward_shadow_label", "create_forward_shadow_slot"]
