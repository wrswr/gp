from __future__ import annotations

from analysis.research.forward_shadow import attach_forward_shadow_label, create_forward_shadow_slot
from research.knowledge_graph.contracts import sha256_json
from tests.test_paired_probability_evaluator import _snapshot


ANCHOR = "2026-10-01T15:00:00+08:00"


def _label(snapshot_id: str, *, status: str = "matured"):
    payload = {
        "schema_version": 1, "revision": 1,
        "label_id": sha256_json({"snapshot_id": snapshot_id, "target_version": "next_3_valid_stock_bars_v1"}),
        "snapshot_id": snapshot_id, "target_version": "next_3_valid_stock_bars_v1",
        "bar_dates": ["2026-10-02", "2026-10-05", "2026-10-06"] if status == "matured" else [],
        "bar_sha256s": ["1" * 64, "2" * 64, "3" * 64] if status == "matured" else [],
        "actual_session_span": 3 if status == "matured" else 0,
        "return_value": 0.1 if status == "matured" else None,
        "direction": "up" if status == "matured" else "unknown",
        "status": status,
        "matured_at": "2026-10-06T16:00:00+08:00" if status == "matured" else None,
        "missing_reason": None if status == "matured" else "synthetic_immature",
    }
    return {"record_id": payload["label_id"], "revision": 1, "payload_sha256": sha256_json(payload), "payload": payload}


def _slot():
    snapshot = _snapshot("m0", -0.4)
    return create_forward_shadow_slot(
        snapshot_ledger=snapshot, target_version="next_3_valid_stock_bars_v1", anchor_at=ANCHOR,
        captured_at="2026-10-01T15:01:00+08:00", source_contract_id="synthetic-source-contract-v1",
    )


def test_forward_shadow_stays_pending_until_exact_label_matures():
    slot = _slot()
    assert slot["status"] == "pending_label"
    assert slot["authorization_status"] == "unknown"
    pending = attach_forward_shadow_label(slot, _label(slot["snapshot_id"], status="immature"))
    assert pending["status"] == "pending_label"
    complete = attach_forward_shadow_label(pending, _label(slot["snapshot_id"]))
    assert complete["status"] == "complete"
    assert complete["label"]["direction"] == "up"


def test_mismatched_label_or_corrupt_snapshot_does_not_complete_slot():
    slot = _slot()
    mismatch = attach_forward_shadow_label(slot, _label("other-snapshot"))
    assert mismatch["status"] == "unavailable"
    assert mismatch["reason"] == "label_snapshot_or_target_mismatch"
    corrupt = dict(_snapshot("m0", -0.4))
    corrupt["payload_sha256"] = "f" * 64
    rejected = create_forward_shadow_slot(snapshot_ledger=corrupt, target_version="next_3_valid_stock_bars_v1", anchor_at=ANCHOR, captured_at=ANCHOR, source_contract_id="synthetic")
    assert rejected["status"] == "unavailable"
    assert rejected["reason"] == "snapshot_ledger_hash_mismatch"


def test_shadow_slot_clock_source_and_immutable_hash_are_required():
    before_anchor = create_forward_shadow_slot(
        snapshot_ledger=_snapshot("m0", -0.4), target_version="next_3_valid_stock_bars_v1",
        anchor_at=ANCHOR, captured_at="2026-10-01T14:59:00+08:00", source_contract_id="synthetic",
    )
    assert before_anchor["reason"] == "captured_at_before_anchor"
    slot = _slot()
    slot["source_contract_id"] = "tampered"
    rejected = attach_forward_shadow_label(slot, _label(slot["snapshot_id"]))
    assert rejected["status"] == "unavailable"
    assert rejected["reason"] == "shadow_slot_hash_mismatch"
