"""Point-in-time binding for retrieval runs archived before candidate snapshots."""
from datetime import datetime, timedelta, timezone

from research.knowledge_graph.case_indexes import snapshot_retrieval_binding_error
from research.knowledge_graph.contracts import sha256_json
from research.knowledge_graph.retrieval import to_retrieval_record
from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.store import KnowledgeGraphStore


INSTRUMENT_ID = "SSE:600000"


def _append_retrieval(store, *, anchor_at):
    result = {
        "instrument_id": INSTRUMENT_ID,
        "anchor_at": anchor_at,
        "index_versions": {"semantic": "semantic-v1", "shape": "shape-v1"},
        "semantic_candidates": [],
        "price_shape_candidates": [],
        "intersection": [],
        "counterexamples": [],
        "controls": [],
        "candidate_counts": {"semantic": 0, "shape": 0, "valid_unique": 0},
        "filter_counts": {},
        "sampling_seed": 7,
        "query_sha256": sha256_json({"fixture": "asof"}),
        "status": "unavailable",
        "channel_status": {"semantic": "unavailable", "shape": "not_requested"},
        "requested_counts": {"semantic": 1, "shape": 0},
    }
    payload = to_retrieval_record(result)
    stored = store.append("retrieval_run", payload, pit_anchor_at=anchor_at)
    ref = {
        "record_type": "retrieval_run", "record_id": stored["record_id"],
        "revision": stored["revision"], "payload_sha256": stored["payload_sha256"],
    }
    return payload, stored, ref


def _snapshot(payload, ref, *, anchor_at):
    return {
        "instrument_id": INSTRUMENT_ID,
        "anchor_at": anchor_at,
        "output_status": "unavailable",
        "direction": "unknown",
        "calibration_status": "unknown",
        "reason_codes": ["fixture_unavailable"],
        "metadata": {
            "input_refs": [ref],
            "retrieval_snapshot": payload,
        },
    }


def test_older_persisted_retrieval_binds_and_passes_readback(tmp_path):
    store = KnowledgeGraphStore(tmp_path / "kg", allowed_root=tmp_path)
    service = KnowledgeGraphResearchService(store)
    query_anchor = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
    payload, stored, ref = _append_retrieval(store, anchor_at=query_anchor)
    snapshot_anchor = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()

    bound, reason = service._bind_retrieval_snapshot(
        payload, [ref], instrument_id=INSTRUMENT_ID, anchor_at=snapshot_anchor,
    )

    assert reason is None
    assert bound["anchor_at"] == query_anchor
    assert bound["metadata"]["status"] == "unavailable"
    assert bound["metadata"]["denominators"]["backend_calls"] == {"semantic": 1, "shape": 0}
    available, _ = KnowledgeGraphStore.record_pit_availability(stored, snapshot_anchor)
    assert available is True
    saved_snapshot = _snapshot(bound, ref, anchor_at=snapshot_anchor)
    assert snapshot_retrieval_binding_error(store, saved_snapshot) is None
    assert saved_snapshot["metadata"]["retrieval_snapshot"]["status"] == "unavailable"


def test_unavailable_placeholder_without_ledger_reference_remains_valid():
    snapshot = {
        "output_status": "unavailable",
        "direction": "unknown",
        "calibration_status": "unknown",
        "reason_codes": ["retrieval_not_attempted"],
        "metadata": {
            "input_refs": [],
            "retrieval_snapshot": {
                "status": "unavailable",
                "reason": "retrieval_not_attempted",
            },
        },
    }

    assert snapshot_retrieval_binding_error(None, snapshot) is None


def test_unavailable_placeholder_with_forged_retrieval_reference_is_rejected():
    snapshot = {
        "output_status": "unavailable",
        "direction": "unknown",
        "calibration_status": "unknown",
        "reason_codes": ["retrieval_not_attempted"],
        "metadata": {
            "input_refs": [{
                "record_type": "retrieval_run",
                "record_id": "forged-retrieval",
                "revision": 1,
                "payload_sha256": "a" * 64,
            }],
            "retrieval_snapshot": {
                "status": "unavailable",
                "reason": "retrieval_not_attempted",
            },
        },
    }

    assert snapshot_retrieval_binding_error(None, snapshot) == "forecast_retrieval_snapshot_contract_invalid"


def test_future_retrieval_anchor_is_rejected_at_creation_and_readback(tmp_path):
    store = KnowledgeGraphStore(tmp_path / "kg", allowed_root=tmp_path)
    service = KnowledgeGraphResearchService(store)
    snapshot_anchor = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    query_anchor = (datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat()
    payload, _, ref = _append_retrieval(store, anchor_at=query_anchor)

    bound, reason = service._bind_retrieval_snapshot(
        payload, [ref], instrument_id=INSTRUMENT_ID, anchor_at=snapshot_anchor,
    )

    assert bound == {
        "status": "unavailable", "reason": "forecast_retrieval_anchor_after_snapshot",
    }
    assert reason == "forecast_retrieval_anchor_after_snapshot"
    assert snapshot_retrieval_binding_error(
        store, _snapshot(payload, ref, anchor_at=snapshot_anchor),
    ) == "forecast_retrieval_anchor_after_snapshot"


def test_ledger_created_after_snapshot_is_still_rejected(tmp_path):
    store = KnowledgeGraphStore(tmp_path / "kg", allowed_root=tmp_path)
    service = KnowledgeGraphResearchService(store)
    query_anchor = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
    payload, _, ref = _append_retrieval(store, anchor_at=query_anchor)
    snapshot_anchor = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()

    bound, reason = service._bind_retrieval_snapshot(
        payload, [ref], instrument_id=INSTRUMENT_ID, anchor_at=snapshot_anchor,
    )

    assert bound == {
        "status": "unavailable",
        "reason": "forecast_retrieval_snapshot_not_available_asof_anchor",
    }
    assert reason == "forecast_retrieval_snapshot_not_available_asof_anchor"
    assert snapshot_retrieval_binding_error(
        store, _snapshot(payload, ref, anchor_at=snapshot_anchor),
    ) == "forecast_retrieval_snapshot_not_available_asof_anchor"
