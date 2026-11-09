"""T2 human-reviewed conflict-group cases; intentionally unrun until unified acceptance."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import shutil
import uuid

import pytest

from research.knowledge_graph.extraction import extract_event_candidates
from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.store import KnowledgeGraphStore


ANCHOR = "2026-11-08T16:00:00+08:00"
ISOLATED_ROOT = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph" / "t2-conflict-groups"


@pytest.fixture
def service():
    run_root = ISOLATED_ROOT / uuid.uuid4().hex
    instance = KnowledgeGraphResearchService(KnowledgeGraphStore(run_root))
    yield instance
    if run_root.exists():
        shutil.rmtree(run_root)


def _member(
    service: KnowledgeGraphResearchService, label: str, *, approved: bool = True,
    bad_span: bool = False, archive: bool = True,
) -> dict:
    text = f"示例公司产品涨价{label}10%。"
    content = text.encode("utf-8")
    content_hash = hashlib.sha256(content).hexdigest()
    source_id = "synthetic-disclosure-source"
    document = {
        "schema_version": 1, "revision": 1, "doc_id": f"synthetic-doc-{label}",
        "source_id": source_id, "content_sha256": content_hash,
        "published_at": "2026-11-07T10:00:00+08:00",
        "first_seen_at": "2026-11-07T10:01:00+08:00", "time_precision": "instant",
        "capture_status": "captured", "license_scope": "internal_research",
        "metadata": {"encoding": "utf-8"},
    }
    if archive:
        document["raw_ref"] = service._persist_raw(source_id, content, "bin")
    service.store.append("source_document", document, pit_anchor_at=ANCHOR)
    if approved:
        permission = service.review_source_permission(
            document["doc_id"], dataset="company_documents", approved_for_research=True,
            reviewer_ref="synthetic-reviewer", reason="synthetic fixture permission",
            evidence_sha256=content_hash,
        )
        assert permission["status"] == "appended"
    instrument = {
        "schema_version": 1, "revision": 1, "instrument_id": "SSE:600000",
        "code": "600000", "exchange": "SSE", "name": "示例公司",
        "valid_from": "2020-01-02T09:00:00+08:00",
        "knowledge_at": "2020-01-02T09:00:00+08:00", "knowledge_precision": "instant",
        "state": "active", "source_id": "synthetic-security-master",
    }
    source = service.store.get_record("source_document", document["doc_id"])
    extracted = extract_event_candidates(
        source["payload"], content, anchor_at=ANCHOR,
        extractor_version="synthetic-conflict-test-v1", instruments=[instrument],
    )
    event = next(row for row in extracted["event_candidates"] if row["event_type"] == "price_change")
    if bad_span:
        event = dict(event)
        event["evidence_refs"] = [dict(event["evidence_refs"][0])]
        event["evidence_refs"][0]["start_char"] += 1
    saved = service.store.append("event", event, pit_anchor_at=ANCHOR)
    return {
        "record_type": "event", "record_id": event["event_id"],
        "revision": 1, "payload_sha256": saved["payload_sha256"],
    }


def _relation_member(service: KnowledgeGraphResearchService, label: str) -> dict:
    text = f"示例公司与测试供应商合作并披露文件{label}。"
    content = text.encode("utf-8")
    content_hash = hashlib.sha256(content).hexdigest()
    source_id = "synthetic-relation-source"
    doc_id = f"synthetic-relation-doc-{label}"
    document = {
        "schema_version": 1, "revision": 1, "doc_id": doc_id,
        "source_id": source_id, "content_sha256": content_hash,
        "published_at": "2026-11-07T10:00:00+08:00",
        "first_seen_at": "2026-11-07T10:01:00+08:00", "time_precision": "instant",
        "capture_status": "captured", "license_scope": "internal_research",
        "raw_ref": service._persist_raw(source_id, content, "bin"),
        "metadata": {"encoding": "utf-8"},
    }
    service.store.append("source_document", document, pit_anchor_at=ANCHOR)
    permission = service.review_source_permission(
        doc_id, dataset="company_documents", approved_for_research=True,
        reviewer_ref="synthetic-reviewer", reason="synthetic fixture permission",
        evidence_sha256=content_hash,
    )
    assert permission["status"] == "appended"
    relation = {
        "schema_version": 1, "revision": 1,
        "relation_id": hashlib.sha256(f"relation-{label}".encode("utf-8")).hexdigest(),
        "subject_id": "company:example", "predicate": "cooperation", "object_id": "supplier:test",
        "state": "announced", "valid_from": None,
        "published_at": "2026-11-07T10:00:00+08:00",
        "first_seen_at": "2026-11-07T10:01:00+08:00", "time_precision": "instant",
        "evidence_refs": [{
            "doc_id": doc_id, "source_id": source_id, "content_sha256": content_hash,
            "start_char": 0, "end_char": len(text), "matched_text": text,
            "matched_text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        }],
    }
    saved = service.store.append("relation", relation, pit_anchor_at=ANCHOR)
    return {
        "record_type": "relation", "record_id": relation["relation_id"],
        "revision": 1, "payload_sha256": saved["payload_sha256"],
    }


def test_conflict_group_preserves_exact_members_and_does_not_rewrite_facts(service):
    left = _member(service, "甲")
    right = _member(service, "乙")
    result = service.review_conflict_group(
        "event", [right, left], reviewer_ref="human:reviewer-1", reason="两个公告的涨价幅度相互冲突",
    )
    assert result["status"] == "appended"
    group = result["record"]
    assert group["status"] == "human_reviewed_conflict"
    assert group["member_refs"] == sorted([left, right], key=lambda ref: (ref["record_type"], ref["record_id"], ref["revision"], ref["payload_sha256"]))
    assert group["identity_member_refs"] == group["member_refs"]
    assert group["metadata"]["formal_chain_touched"] is False
    assert group["metadata"]["member_facts_mutated"] is False
    assert service.store.get_record("event", left["record_id"], left["revision"])["payload_sha256"] == left["payload_sha256"]
    assert service.store.get_record("event", right["record_id"], right["revision"])["payload_sha256"] == right["payload_sha256"]


def test_same_initial_set_is_idempotent_and_extension_keeps_identity_members(service):
    first, second, third = (_member(service, label) for label in ("甲", "乙", "丙"))
    created = service.review_conflict_group(
        "event", [first, second], reviewer_ref="human:reviewer-1", reason="人工复核确认冲突",
    )
    assert created["status"] == "appended"
    duplicate = service.review_conflict_group(
        "event", [second, first], reviewer_ref="human:reviewer-1", reason="人工复核确认冲突",
    )
    assert duplicate["status"] == "already_present"
    assert service.store.count("conflict_group") == 1
    extended = service.review_conflict_group(
        "event", [third], conflict_group_id=created["record"]["conflict_group_id"],
        reviewer_ref="human:reviewer-2", reason="补充核对第三份公告",
    )
    assert extended["status"] == "appended"
    assert extended["record"]["revision"] == 2
    assert extended["record"]["identity_member_refs"] == created["record"]["identity_member_refs"]
    assert len(extended["record"]["member_refs"]) == 3
    assert len(service.list_conflict_groups()) == 1
    assert service.list_conflict_groups()[0]["revision"] == 2


def test_one_member_can_appear_in_distinct_conflict_groups(service):
    first, second, third = (_member(service, label) for label in ("甲", "乙", "丙"))
    ab = service.review_conflict_group("event", [first, second], reviewer_ref="human:r", reason="复核AB")
    ac = service.review_conflict_group("event", [first, third], reviewer_ref="human:r", reason="复核AC")
    assert ab["status"] == ac["status"] == "appended"
    assert ab["record"]["conflict_group_id"] != ac["record"]["conflict_group_id"]
    assert service.store.count("conflict_group") == 2


def test_relation_conflicts_use_the_same_exact_source_review_path(service):
    first, second = _relation_member(service, "甲"), _relation_member(service, "乙")
    result = service.review_conflict_group(
        "relation", [first, second], reviewer_ref="human:relation-reviewer", reason="两个来源对合作状态描述冲突",
    )
    assert result["status"] == "appended"
    assert result["record"]["record_type"] == "relation"
    assert result["record"]["member_refs"] == sorted(
        [first, second], key=lambda ref: (ref["record_type"], ref["record_id"], ref["revision"], ref["payload_sha256"]),
    )


def test_conflict_group_rejects_missing_record_and_duplicate_exact_member(service):
    present = _member(service, "甲")
    absent = {**present, "record_id": "missing-event"}
    missing_result = service.review_conflict_group(
        "event", [present, absent], reviewer_ref="human:r", reason="复核",
    )
    assert missing_result == {"status": "unavailable", "reason": "conflict_member_revision_not_found"}
    duplicate_result = service.review_conflict_group(
        "event", [present, present], reviewer_ref="human:r", reason="复核",
    )
    assert duplicate_result == {"status": "unavailable", "reason": "conflict_group_duplicate_member"}
    assert service.store.count("conflict_group") == 0


def test_conflict_group_rejects_unverified_permission_and_tampered_source_span(service):
    approved = _member(service, "甲", approved=False)
    other = _member(service, "乙")
    denied = service.review_conflict_group("event", [approved, other], reviewer_ref="human:r", reason="复核")
    assert denied["status"] == "unavailable"
    assert denied["reason"] == "conflict_member_source_or_permission_unverified"
    tampered = _member(service, "丙", bad_span=True)
    mismatch = service.review_conflict_group("event", [other, tampered], reviewer_ref="human:r", reason="复核")
    assert mismatch["status"] == "unavailable"
    assert mismatch["reason"] == "conflict_member_source_span_mismatch"
    assert service.store.count("conflict_group") == 0


def test_conflict_group_rejects_member_without_archived_source(service):
    unarchived = _member(service, "甲", archive=False)
    other = _member(service, "乙")
    result = service.review_conflict_group(
        "event", [unarchived, other], reviewer_ref="human:r", reason="复核原文缺失",
    )
    assert result["status"] == "unavailable"
    assert result["reason"] == "conflict_member_raw_archive_reference_invalid"
    assert service.store.count("conflict_group") == 0


def test_conflict_group_is_not_pit_available_before_human_review_clock(service):
    first, second = _member(service, "甲"), _member(service, "乙")
    result = service.review_conflict_group("event", [first, second], reviewer_ref="human:r", reason="复核")
    reviewed = datetime.fromisoformat(result["record"]["reviewed_at"].replace("Z", "+00:00"))
    before = (reviewed - timedelta(seconds=1)).isoformat()
    after = (reviewed + timedelta(seconds=1)).isoformat()
    assert service.store.pit_partition("conflict_group", before)["available"] == 0
    assert service.store.pit_partition("conflict_group", after)["available"] == 1

