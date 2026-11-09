"""PIT-safe source correction linking; authored for the unified test run, not run yet."""
from __future__ import annotations

import hashlib

from research.knowledge_graph.contracts import sha256_json
from research.knowledge_graph.service import _resolve_correction_target as _resolve_correction_target_with_permission


ANCHOR = "2026-11-08T16:00:00+08:00"


def _resolve_correction_target(record_type, candidate, corrects_doc_id, anchor_at, stored_rows):
    return _resolve_correction_target_with_permission(
        record_type, candidate, corrects_doc_id, anchor_at, stored_rows,
        source_permission_resolver=lambda _evidence: True,
    )


def _payload(record_type: str, *, record_id: str, revision: int, doc_id: str, object_id: str = "product:a") -> dict:
    matched_text = f"synthetic evidence for {doc_id}"
    content_sha256 = hashlib.sha256(matched_text.encode("utf-8")).hexdigest()
    common = {
        "schema_version": 1,
        "revision": revision,
        "published_at": "2026-11-07T10:00:00+08:00",
        "first_seen_at": "2026-11-07T10:01:00+08:00",
        "time_precision": "instant",
        "evidence_refs": [{
            "doc_id": doc_id,
            "source_id": "synthetic-source",
            "content_sha256": content_sha256,
            "matched_text": matched_text,
            "matched_text_sha256": content_sha256,
            "start_char": 0,
            "end_char": len(matched_text),
        }],
    }
    if record_type == "event":
        return {
            **common,
            "event_id": record_id,
            "event_type": "price_change",
            "state": "announced" if revision == 1 else "corrected",
            "subject_id": "SSE:600000",
            "occurred_at": "2026-11-07T09:00:00+08:00",
            "value": None,
            "unit": None,
            "value_type": "not_stated",
            "value_missing_reason": "not_stated_in_source",
            "extractor_version": "test-v1",
            "review_status": "candidate",
            **({"correction_of": record_id} if revision > 1 else {}),
        }
    return {
        **common,
        "relation_id": record_id,
        "subject_id": "SSE:600000",
        "predicate": "cooperation",
        "object_id": object_id,
        "state": "announced" if revision == 1 else "corrected",
        "valid_from": None,
        **({"correction_of": record_id} if revision > 1 else {}),
    }


def _row(record_type: str, payload: dict, *, created_at: str = "2026-11-08T15:00:00+08:00") -> dict:
    id_field = "event_id" if record_type == "event" else "relation_id"
    return {
        "record_type": record_type,
        "record_id": payload[id_field],
        "revision": payload["revision"],
        "schema_version": payload["schema_version"],
        "payload": payload,
        "payload_sha256": sha256_json(payload),
        "pit_available_at_ingest": True,
        "created_at": created_at,
    }


def test_correction_links_to_latest_asof_revision_of_matched_logical_event():
    original = _payload("event", record_id="event-1", revision=1, doc_id="doc-original")
    correction = _payload("event", record_id="event-1", revision=2, doc_id="doc-correction")
    result = _resolve_correction_target(
        "event", {"event_type": "price_change", "subject_id": "SSE:600000"},
        "doc-original", ANCHOR, [_row("event", original), _row("event", correction)],
    )
    assert result["status"] == "linked"
    assert result["parent_ref"]["record_id"] == "event-1"
    assert result["parent_ref"]["revision"] == 2
    assert result["parent_ref"]["payload_sha256"] == sha256_json(correction)


def test_correction_ignores_revision_archived_after_anchor_and_uses_prior_version():
    original = _payload("event", record_id="event-1", revision=1, doc_id="doc-original")
    later = _payload("event", record_id="event-1", revision=2, doc_id="doc-later")
    result = _resolve_correction_target(
        "event", {"event_type": "price_change", "subject_id": "SSE:600000"},
        "doc-original", ANCHOR,
        [_row("event", original), _row("event", later, created_at="2026-11-09T09:00:00+08:00")],
    )
    assert result["status"] == "linked"
    assert result["parent_ref"]["revision"] == 1


def test_future_only_correction_target_is_not_used_for_historical_anchor():
    later = _payload("event", record_id="event-1", revision=1, doc_id="doc-original")
    result = _resolve_correction_target(
        "event", {"event_type": "price_change", "subject_id": "SSE:600000"},
        "doc-original", ANCHOR,
        [_row("event", later, created_at="2026-11-09T09:00:00+08:00")],
    )
    assert result["status"] == "not_available_at_anchor"


def test_multiple_logical_events_for_corrected_source_remain_ambiguous():
    left = _payload("event", record_id="event-1", revision=1, doc_id="doc-original")
    right = _payload("event", record_id="event-2", revision=1, doc_id="doc-original")
    result = _resolve_correction_target(
        "event", {"event_type": "price_change", "subject_id": "SSE:600000"},
        "doc-original", ANCHOR, [_row("event", left), _row("event", right)],
    )
    assert result["status"] == "ambiguous"
    assert "parent_ref" not in result


def test_relation_correction_can_fix_object_without_losing_logical_identity():
    old = _payload("relation", record_id="relation-1", revision=1, doc_id="doc-original", object_id="supplier:wrong")
    result = _resolve_correction_target(
        "relation", {"subject_id": "SSE:600000", "predicate": "cooperation", "object_id": "supplier:correct"},
        "doc-original", ANCHOR, [_row("relation", old)],
    )
    assert result["status"] == "linked"
    assert result["parent_ref"]["record_id"] == "relation-1"


def test_corrupted_parent_hash_fails_closed_instead_of_linking():
    old = _payload("event", record_id="event-1", revision=1, doc_id="doc-original")
    row = _row("event", old)
    row["payload_sha256"] = "0" * 64
    result = _resolve_correction_target(
        "event", {"event_type": "price_change", "subject_id": "SSE:600000"},
        "doc-original", ANCHOR, [row],
    )
    assert result["status"] == "integrity_unverified"
    assert "parent_ref" not in result


def test_corrupted_parent_ledger_schema_fails_closed_instead_of_linking():
    old = _payload("event", record_id="event-1", revision=1, doc_id="doc-original")
    row = _row("event", old)
    row["schema_version"] = 2
    result = _resolve_correction_target(
        "event", {"event_type": "price_change", "subject_id": "SSE:600000"},
        "doc-original", ANCHOR, [row],
    )
    assert result["status"] == "integrity_unverified"
    assert "parent_ref" not in result


def test_revoked_parent_source_permission_fails_closed_instead_of_linking():
    old = _payload("event", record_id="event-1", revision=1, doc_id="doc-original")
    result = _resolve_correction_target_with_permission(
        "event", {"event_type": "price_change", "subject_id": "SSE:600000"},
        "doc-original", ANCHOR, [_row("event", old)],
        source_permission_resolver=lambda _evidence: False,
    )
    assert result["status"] == "source_permission_unavailable"
    assert "parent_ref" not in result


def test_nonmatching_event_identity_is_not_auto_linked():
    old = _payload("event", record_id="event-1", revision=1, doc_id="doc-original")
    result = _resolve_correction_target(
        "event", {"event_type": "contract_signed", "subject_id": "SSE:600000"},
        "doc-original", ANCHOR, [_row("event", old)],
    )
    assert result["status"] == "identity_mismatch"


def test_latest_revision_identity_change_blocks_link_to_stale_identity():
    original = _payload("event", record_id="event-1", revision=1, doc_id="doc-original")
    later = _payload("event", record_id="event-1", revision=2, doc_id="doc-reclassified")
    later["event_type"] = "contract_signed"
    result = _resolve_correction_target(
        "event", {"event_type": "price_change", "subject_id": "SSE:600000"},
        "doc-original", ANCHOR, [_row("event", original), _row("event", later)],
    )
    assert result["status"] == "identity_mismatch"
    assert "parent_ref" not in result


def test_missing_correction_reference_is_explicitly_not_requested():
    result = _resolve_correction_target(
        "event", {"event_type": "price_change", "subject_id": "SSE:600000"},
        None, ANCHOR, [],
    )
    assert result["status"] == "not_requested"


def test_malformed_correction_reference_is_not_silently_treated_as_absent():
    result = _resolve_correction_target(
        "event", {"event_type": "price_change", "subject_id": "SSE:600000"},
        "   ", ANCHOR, [],
    )
    assert result["status"] == "invalid_reference"

