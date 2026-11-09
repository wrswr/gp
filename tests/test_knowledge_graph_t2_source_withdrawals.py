"""Source withdrawal-link cases for the later unified run; not executed here."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import shutil
import uuid

import pytest

from research.knowledge_graph.contracts import ContractError, document_eligibility, pit_availability, sha256_json, validate_record
from research.knowledge_graph.service import (
    KnowledgeGraphResearchService,
    _resolve_source_document_reinstatement,
    _resolve_source_document_withdrawal,
)
from research.knowledge_graph.store import KnowledgeGraphStore


ANCHOR = "2026-11-08T16:00:00+08:00"
ISOLATED_ROOT = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph"


@pytest.fixture
def service():
    run_root = ISOLATED_ROOT / uuid.uuid4().hex[:8]
    instance = KnowledgeGraphResearchService(KnowledgeGraphStore(run_root))
    yield instance, run_root
    if run_root.exists():
        shutil.rmtree(run_root)


def _document(
    doc_id: str, *, revision: int = 1, capture_status: str = "captured",
    withdraws_doc_id: str | None = None, reinstates_withdrawal_doc_id: str | None = None,
    withdrawal_ref: dict | None = None, reinstatement_ref: dict | None = None,
    status_changed_at: str | None = None, status_time_precision: str | None = None,
    raw_ref: str | None = None,
) -> dict:
    payload = {
        "schema_version": 1, "revision": revision, "doc_id": doc_id,
        "source_id": "issuer:example", "content_sha256": sha256_json({"doc": doc_id, "revision": revision}),
        "published_at": "2026-11-07T10:00:00+08:00",
        "first_seen_at": "2026-11-07T10:01:00+08:00", "time_precision": "instant",
        "capture_status": capture_status, "license_scope": "internal_research",
    }
    if withdraws_doc_id is not None:
        payload["withdraws_doc_id"] = withdraws_doc_id
    if reinstates_withdrawal_doc_id is not None:
        payload["reinstates_withdrawal_doc_id"] = reinstates_withdrawal_doc_id
    if withdrawal_ref is not None:
        payload["withdrawal_ref"] = withdrawal_ref
    if reinstatement_ref is not None:
        payload["reinstatement_ref"] = reinstatement_ref
    if status_changed_at is not None:
        payload["status_changed_at"] = status_changed_at
    if status_time_precision is not None:
        payload["status_time_precision"] = status_time_precision
    if raw_ref:
        payload["raw_ref"] = raw_ref
    return payload


def _row(payload: dict, *, created_at: str = "2026-11-08T12:00:00+08:00") -> dict:
    return {
        "record_type": "source_document", "record_id": payload["doc_id"],
        "revision": payload["revision"], "schema_version": payload["schema_version"], "payload": payload,
        "payload_sha256": sha256_json(payload), "pit_available_at_ingest": True,
        "created_at": created_at,
    }


def _notice_ref(row: dict) -> dict:
    payload = row["payload"]
    return {
        "doc_id": row["record_id"], "source_id": payload["source_id"],
        "revision": row["revision"], "payload_sha256": row["payload_sha256"],
        "content_sha256": payload["content_sha256"],
    }


def _allow_reinstatement_permission(payload: dict) -> dict:
    return {
        "source_id": payload["source_id"], "dataset": "company_documents",
        "license_scope": payload["license_scope"], "source_doc_id": payload["doc_id"],
        "source_doc_revision": payload["revision"],
        "source_doc_payload_sha256": sha256_json(payload),
        "content_sha256": payload["content_sha256"],
        "review_evidence_sha256": payload["content_sha256"],
        "reviewed_at": "2026-11-08T07:30:00+08:00",
    }


def test_withdrawal_links_exact_asof_source_revision():
    target = _row(_document("original"))
    notice = _row(_document("withdrawal-notice", withdraws_doc_id="original"))
    result = _resolve_source_document_withdrawal(notice, "original", ANCHOR, [target])
    assert result["status"] == "linked"
    assert result["target_row"]["payload_sha256"] == target["payload_sha256"]
    assert result["notice_ref"] == _notice_ref(notice)


def test_withdrawal_does_not_use_target_first_seen_after_anchor():
    target_payload = _document("original")
    target_payload["first_seen_at"] = "2026-11-09T09:00:00+08:00"
    target = _row(target_payload, created_at="2026-11-08T12:00:00+08:00")
    notice = _row(_document("withdrawal-notice", withdraws_doc_id="original"))
    result = _resolve_source_document_withdrawal(notice, "original", ANCHOR, [target])
    assert result["status"] == "target_not_available_at_anchor"


def test_withdrawal_does_not_backdate_notice_archived_after_anchor():
    target = _row(_document("original"), created_at="2026-11-08T11:00:00+08:00")
    notice = _row(
        _document("withdrawal-notice", withdraws_doc_id="original"),
        created_at="2026-11-09T09:00:00+08:00",
    )
    result = _resolve_source_document_withdrawal(notice, "original", ANCHOR, [target])
    assert result["status"] == "notice_not_available_at_anchor"


def test_withdrawal_refuses_to_append_behind_a_future_ledger_revision():
    earlier = _row(_document("original"), created_at="2026-11-08T11:00:00+08:00")
    future_payload = _document("original", revision=2)
    future = _row(future_payload, created_at="2026-11-09T09:00:00+08:00")
    notice = _row(_document("withdrawal-notice", withdraws_doc_id="original"))
    result = _resolve_source_document_withdrawal(notice, "original", ANCHOR, [earlier, future])
    assert result["status"] == "target_revision_history_ahead"
    assert "target_payload" not in result


def test_withdrawal_rejects_corrupt_older_asof_target_revision():
    earlier = _row(_document("original"), created_at="2026-11-08T11:00:00+08:00")
    earlier["schema_version"] += 1
    latest = _row(_document("original", revision=2), created_at="2026-11-08T12:30:00+08:00")
    notice = _row(_document("withdrawal-notice", withdraws_doc_id="original"))

    result = _resolve_source_document_withdrawal(
        notice, "original", ANCHOR, [earlier, latest],
    )

    assert result["status"] == "integrity_unverified"
    assert result["reason"].startswith("withdrawal_target_history_ledger_invalid:")


def test_identical_withdrawal_is_idempotently_recognized():
    notice = _row(_document("withdrawal-notice", withdraws_doc_id="original"))
    retracted_payload = _document(
        "original", revision=2, capture_status="retracted",
        withdrawal_ref=_notice_ref(notice), status_changed_at="2026-11-08T09:00:00+08:00",
        status_time_precision="instant",
    )
    result = _resolve_source_document_withdrawal(
        notice, "original", ANCHOR, [_row(retracted_payload)],
    )
    assert result["status"] == "already_linked"


def test_second_unrelated_notice_cannot_silently_replace_withdrawal_parent():
    first_notice = _row(_document("first-notice", withdraws_doc_id="original"))
    second_notice = _row(_document("second-notice", withdraws_doc_id="original"))
    retracted_payload = _document(
        "original", revision=2, capture_status="retracted",
        withdrawal_ref=_notice_ref(first_notice), status_changed_at="2026-11-08T09:00:00+08:00",
        status_time_precision="instant",
    )
    result = _resolve_source_document_withdrawal(
        second_notice, "original", ANCHOR, [_row(retracted_payload)],
    )
    assert result["status"] == "already_retracted"


def test_withdrawal_of_withdrawal_is_explicitly_held_for_reinstatement_rules():
    target = _row(_document("prior-notice", withdraws_doc_id="original"))
    notice = _row(_document("later-notice", withdraws_doc_id="prior-notice"))
    result = _resolve_source_document_withdrawal(notice, "prior-notice", ANCHOR, [target])
    assert result["status"] == "withdrawal_of_withdrawal_unsupported"


def test_reinstatement_links_exact_prior_withdrawal_and_notice_by_hash():
    target = _document("original", revision=2, capture_status="retracted", raw_ref="raw/original.bin")
    prior_payload = _document("withdrawal-notice", withdraws_doc_id="original")
    prior_payload["published_at"] = "2026-11-08T08:00:00+08:00"
    prior = _row(prior_payload, created_at="2026-11-08T08:01:00+08:00")
    target["withdrawal_ref"] = _notice_ref(prior)
    target["status_changed_at"] = prior_payload["published_at"]
    target["status_time_precision"] = "instant"
    target_row = _row(target, created_at="2026-11-08T08:02:00+08:00")
    reinstatement_payload = _document("reinstatement-notice", reinstates_withdrawal_doc_id="withdrawal-notice")
    reinstatement_payload["published_at"] = "2026-11-08T09:00:00+08:00"
    reinstatement = _row(reinstatement_payload, created_at="2026-11-08T09:01:00+08:00")

    result = _resolve_source_document_reinstatement(
        reinstatement, "withdrawal-notice", ANCHOR,
        [prior, target_row, reinstatement],
        source_permission_resolver=_allow_reinstatement_permission,
    )

    assert result["status"] == "linked"
    assert result["target_doc_id"] == "original"
    assert result["prior_withdrawal_ref"] == _notice_ref(prior)
    assert result["reinstatement_ref"] == {
        "prior_withdrawal": _notice_ref(prior),
        "reinstatement_notice": _notice_ref(reinstatement),
    }


def test_reinstatement_rejects_corrupt_older_asof_target_revision():
    original = _row(_document("original"), created_at="2026-11-08T07:00:00+08:00")
    original["schema_version"] += 1
    prior_payload = _document("withdrawal-notice", withdraws_doc_id="original")
    prior_payload["published_at"] = "2026-11-08T08:00:00+08:00"
    prior = _row(prior_payload, created_at="2026-11-08T08:01:00+08:00")
    target_payload = _document(
        "original", revision=2, capture_status="retracted", raw_ref="raw/original.bin",
        withdrawal_ref=_notice_ref(prior), status_changed_at=prior_payload["published_at"],
        status_time_precision="instant",
    )
    target = _row(target_payload, created_at="2026-11-08T08:02:00+08:00")
    reinstatement_payload = _document(
        "reinstatement-notice", reinstates_withdrawal_doc_id="withdrawal-notice",
    )
    reinstatement_payload["published_at"] = "2026-11-08T09:00:00+08:00"
    reinstatement = _row(reinstatement_payload, created_at="2026-11-08T09:01:00+08:00")

    result = _resolve_source_document_reinstatement(
        reinstatement, "withdrawal-notice", ANCHOR,
        [original, prior, target, reinstatement],
        source_permission_resolver=_allow_reinstatement_permission,
    )

    assert result["status"] == "integrity_unverified"
    assert result["reason"].startswith("reinstatement_target_ledger_invalid:")


def test_reinstatement_requires_permission_proof_for_retracted_content():
    prior_payload = _document("withdrawal-notice", withdraws_doc_id="original")
    prior_payload["published_at"] = "2026-11-08T08:00:00+08:00"
    prior = _row(prior_payload, created_at="2026-11-08T08:01:00+08:00")
    target_payload = _document(
        "original", revision=2, capture_status="retracted", raw_ref="raw/original.bin",
        withdrawal_ref=_notice_ref(prior), status_changed_at=prior_payload["published_at"],
        status_time_precision="instant",
    )
    target = _row(target_payload, created_at="2026-11-08T08:02:00+08:00")
    reinstatement_payload = _document(
        "reinstatement-notice", reinstates_withdrawal_doc_id="withdrawal-notice",
    )
    reinstatement_payload["published_at"] = "2026-11-08T09:00:00+08:00"
    reinstatement = _row(reinstatement_payload, created_at="2026-11-08T09:01:00+08:00")

    result = _resolve_source_document_reinstatement(
        reinstatement, "withdrawal-notice", ANCHOR,
        [prior, target, reinstatement], source_permission_resolver=lambda _payload: None,
    )

    assert result["status"] == "source_permission_unavailable"
    assert result["reason"] == "reinstatement_target_permission_not_proven_asof_anchor"
    assert document_eligibility(target_payload, ANCHOR, "research")[0] is False


def test_reinstatement_requires_same_source_and_later_proven_notice_time():
    target = _document("original", revision=2, capture_status="retracted", raw_ref="raw/original.bin")
    prior_payload = _document("withdrawal-notice", withdraws_doc_id="original")
    prior_payload["published_at"] = "2026-11-08T09:00:00+08:00"
    prior = _row(prior_payload, created_at="2026-11-08T09:01:00+08:00")
    target["withdrawal_ref"] = _notice_ref(prior)
    target["status_changed_at"] = prior_payload["published_at"]
    target["status_time_precision"] = "instant"
    target_row = _row(target, created_at="2026-11-08T09:02:00+08:00")
    reinstatement_payload = _document("reinstatement-notice", reinstates_withdrawal_doc_id="withdrawal-notice")
    reinstatement_payload["source_id"] = "issuer:other"
    reinstatement_payload["published_at"] = "2026-11-08T08:30:00+08:00"
    reinstatement = _row(reinstatement_payload, created_at="2026-11-08T09:03:00+08:00")

    result = _resolve_source_document_reinstatement(
        reinstatement, "withdrawal-notice", ANCHOR,
        [prior, target_row, reinstatement],
        source_permission_resolver=_allow_reinstatement_permission,
    )

    assert result["status"] == "source_mismatch"


def test_reinstatement_rejects_notice_not_proven_after_withdrawal():
    prior_payload = _document("withdrawal-notice", withdraws_doc_id="original")
    prior_payload["published_at"] = "2026-11-08T09:00:00+08:00"
    prior = _row(prior_payload, created_at="2026-11-08T09:01:00+08:00")
    target = _document(
        "original", revision=2, capture_status="retracted", raw_ref="raw/original.bin",
        withdrawal_ref=_notice_ref(prior), status_changed_at=prior_payload["published_at"],
        status_time_precision="instant",
    )
    target_row = _row(target, created_at="2026-11-08T09:02:00+08:00")
    reinstatement_payload = _document("reinstatement-notice", reinstates_withdrawal_doc_id="withdrawal-notice")
    reinstatement_payload["published_at"] = "2026-11-08T08:30:00+08:00"
    reinstatement = _row(reinstatement_payload, created_at="2026-11-08T09:03:00+08:00")

    result = _resolve_source_document_reinstatement(
        reinstatement, "withdrawal-notice", ANCHOR,
        [prior, target_row, reinstatement],
        source_permission_resolver=_allow_reinstatement_permission,
    )

    assert result["status"] == "time_order_unproven"


def test_reinstatement_requires_exact_prior_withdrawal_parent():
    prior_payload = _document("withdrawal-notice", withdraws_doc_id="original")
    prior_payload["published_at"] = "2026-11-08T08:00:00+08:00"
    prior = _row(prior_payload, created_at="2026-11-08T08:01:00+08:00")
    unrelated = _row(_document("other-withdrawal", withdraws_doc_id="original"))
    target = _document(
        "original", revision=2, capture_status="retracted", raw_ref="raw/original.bin",
        withdrawal_ref=_notice_ref(unrelated), status_changed_at="2026-11-08T08:30:00+08:00",
        status_time_precision="instant",
    )
    target_row = _row(target, created_at="2026-11-08T08:31:00+08:00")
    reinstatement_payload = _document("reinstatement-notice", reinstates_withdrawal_doc_id="withdrawal-notice")
    reinstatement_payload["published_at"] = "2026-11-08T09:00:00+08:00"
    reinstatement = _row(reinstatement_payload, created_at="2026-11-08T09:01:00+08:00")

    result = _resolve_source_document_reinstatement(
        reinstatement, "withdrawal-notice", ANCHOR,
        [prior, unrelated, target_row, reinstatement],
        source_permission_resolver=_allow_reinstatement_permission,
    )

    assert result["status"] == "withdrawal_parent_mismatch"


def test_reinstatement_contract_requires_captured_status_and_both_notice_refs():
    payload = _document(
        "original", revision=3, capture_status="captured",
        reinstatement_ref={"prior_withdrawal": {}, "reinstatement_notice": {}},
        status_changed_at="2026-11-08T09:00:00+08:00", status_time_precision="instant",
    )
    with pytest.raises(ContractError, match="invalid_reinstatement_reference"):
        validate_record("source_document", payload)


def test_reinstatement_contract_rejects_invalid_notice_hash_and_conflicting_action():
    bad_hash = {
        "doc_id": "withdrawal", "source_id": "issuer:example", "revision": 1,
        "payload_sha256": "z" * 64, "content_sha256": "2" * 64,
    }
    good_hash = {
        "doc_id": "reinstatement", "source_id": "issuer:example", "revision": 1,
        "payload_sha256": "1" * 64, "content_sha256": "2" * 64,
    }
    payload = _document(
        "original", revision=3, capture_status="captured",
        reinstatement_ref={"prior_withdrawal": bad_hash, "reinstatement_notice": good_hash},
        status_changed_at="2026-11-08T09:00:00+08:00", status_time_precision="instant",
    )
    with pytest.raises(ContractError, match="invalid_reinstatement_reference_hash"):
        validate_record("source_document", payload)
    conflicting = _document(
        "combined-notice", withdraws_doc_id="original",
        reinstates_withdrawal_doc_id="prior-withdrawal",
    )
    with pytest.raises(ContractError, match="conflicting_source_status_actions"):
        validate_record("source_document", conflicting)


def test_corrupt_notice_hash_fails_closed():
    target = _row(_document("original"))
    notice = _row(_document("withdrawal-notice", withdraws_doc_id="original"))
    notice["payload_sha256"] = "0" * 64
    result = _resolve_source_document_withdrawal(notice, "original", ANCHOR, [target])
    assert result["status"] == "integrity_unverified"


def test_cross_source_withdrawal_requires_an_explicit_trust_mapping():
    target_payload = _document("original")
    target_payload["source_id"] = "issuer:original"
    target = _row(target_payload)
    notice = _row(_document("withdrawal-notice", withdraws_doc_id="original"))
    result = _resolve_source_document_withdrawal(notice, "original", ANCHOR, [target])
    assert result["status"] == "source_mismatch"


def test_linked_withdrawal_requires_status_clock_and_exact_parent_ref():
    notice = _row(_document("withdrawal-notice", withdraws_doc_id="original"))
    retracted = _document("original", revision=2, capture_status="retracted", withdrawal_ref=_notice_ref(notice))
    with pytest.raises(ContractError, match="withdrawal_status_clock_required"):
        validate_record("source_document", retracted)


def test_document_cannot_be_its_own_withdrawal_parent():
    notice = _document("same-doc", withdraws_doc_id="same-doc")
    with pytest.raises(ContractError, match="self_withdrawal_forbidden"):
        validate_record("source_document", notice)


def test_date_only_withdrawal_status_is_not_available_on_the_same_date():
    notice = _row(_document("withdrawal-notice"))
    retracted = _document(
        "original", revision=2, capture_status="retracted", withdrawal_ref=_notice_ref(notice),
        status_changed_at="2026-11-08", status_time_precision="date",
    )
    assert pit_availability("source_document", retracted, ANCHOR) == (
        False, "status_changed_at_date_not_proven_before_anchor",
    )


def test_document_cannot_reference_itself_as_the_withdrawing_notice():
    retracted = _document(
        "same-doc", revision=2, capture_status="retracted",
        withdrawal_ref={
            "doc_id": "same-doc", "source_id": "issuer:example", "revision": 1,
            "payload_sha256": "1" * 64, "content_sha256": "2" * 64,
        }, status_changed_at="2026-11-08T09:00:00+08:00", status_time_precision="instant",
    )
    with pytest.raises(ContractError, match="self_withdrawal_reference_forbidden"):
        validate_record("source_document", retracted)


def _seed_ingest_document(
    service, doc_id: str, content: bytes, *, anchor_at: str,
    withdraws_doc_id: str | None = None, reinstates_withdrawal_doc_id: str | None = None,
    published_at: str | None = None, approve: bool = True,
):
    now = datetime.now(timezone.utc)
    document = {
        "schema_version": 1, "revision": 1, "doc_id": doc_id,
        "source_id": "synthetic-withdrawal-source",
        "content_sha256": hashlib.sha256(content).hexdigest(),
        "published_at": published_at or (now - timedelta(minutes=2)).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "first_seen_at": (now - timedelta(minutes=1)).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "time_precision": "instant", "capture_status": "captured",
        "license_scope": "internal_research", "metadata": {"encoding": "utf-8"},
    }
    if withdraws_doc_id is not None:
        document["withdraws_doc_id"] = withdraws_doc_id
    if reinstates_withdrawal_doc_id is not None:
        document["reinstates_withdrawal_doc_id"] = reinstates_withdrawal_doc_id
    document["raw_ref"] = service._persist_raw(document["source_id"], content, "bin")
    service.store.append("source_document", document, pit_anchor_at=anchor_at)
    if approve:
        decision = service.review_source_permission(
            doc_id, dataset="company_documents", approved_for_research=True,
            reviewer_ref="synthetic-reviewer", reason="synthetic permission for withdrawal integration case",
            evidence_sha256=document["content_sha256"],
        )
        assert decision["status"] == "appended"
    return document


def test_ingest_appends_retraction_revision_and_reports_full_slots(service):
    instance, _run_root = service
    now = datetime.now(timezone.utc)
    anchor_at = (now + timedelta(minutes=3)).isoformat(timespec="seconds").replace("+00:00", "Z")
    original_content = "示例公司原公告。".encode("utf-8")
    withdrawal_content = "撤回原公告。".encode("utf-8")
    original = _seed_ingest_document(instance, "original-doc", original_content, anchor_at=anchor_at)
    notice = _seed_ingest_document(
        instance, "withdrawal-doc", withdrawal_content, anchor_at=anchor_at,
        withdraws_doc_id="original-doc",
    )

    result = instance.ingest_documents(
        [
            {"source_document": original, "content": original_content},
            {"source_document": notice, "content": withdrawal_content},
        ],
        anchor_at=anchor_at, extractor_version="withdrawal-integration-v1",
    )

    target = instance.store.get_record("source_document", "original-doc")
    assert target["payload"]["capture_status"] == "retracted"
    assert target["payload"]["withdrawal_ref"]["doc_id"] == "withdrawal-doc"
    assert result["documents"]["withdrawal_excluded"] == 1
    assert [row["doc_id"] for row in result["extraction"]["documents"]] == ["withdrawal-doc"]
    assert result["source_withdrawals"] == {
        "candidate_slots": 2, "requested": 1, "evaluated": 2, "not_evaluated": 0,
        "statuses": {"linked": 1, "not_requested": 1},
    }


def test_ingest_counts_withdrawal_request_blocked_by_missing_project_permission(service):
    instance, _run_root = service
    now = datetime.now(timezone.utc)
    anchor_at = (now + timedelta(minutes=3)).isoformat(timespec="seconds").replace("+00:00", "Z")
    original_content = "示例公司原公告。".encode("utf-8")
    notice_content = "撤回原公告。".encode("utf-8")
    _seed_ingest_document(instance, "original-doc", original_content, anchor_at=anchor_at)
    notice = _seed_ingest_document(
        instance, "withdrawal-doc", notice_content, anchor_at=anchor_at,
        withdraws_doc_id="original-doc", approve=False,
    )
    result = instance.ingest_documents(
        [{"source_document": notice, "content": notice_content}],
        anchor_at=anchor_at, extractor_version="withdrawal-integration-v1",
    )
    target = instance.store.get_record("source_document", "original-doc")
    assert target["payload"]["capture_status"] == "captured"
    assert result["source_withdrawals"] == {
        "candidate_slots": 1, "requested": 1, "evaluated": 0, "not_evaluated": 1,
        "statuses": {},
    }


def test_ingest_fails_closed_on_withdrawal_notice_ledger_schema_mismatch(service, monkeypatch):
    instance, _run_root = service
    now = datetime.now(timezone.utc)
    anchor_at = (now + timedelta(minutes=3)).isoformat(timespec="seconds").replace("+00:00", "Z")
    original_content = b"original source"
    withdrawal_content = b"withdrawal notice"
    _seed_ingest_document(instance, "original-doc", original_content, anchor_at=anchor_at)
    notice = _seed_ingest_document(
        instance, "withdrawal-doc", withdrawal_content, anchor_at=anchor_at,
        withdraws_doc_id="original-doc",
    )

    get_record = instance.store.get_record

    def corrupt_notice_schema(record_type, record_id):
        row = get_record(record_type, record_id)
        if record_type == "source_document" and record_id == "withdrawal-doc":
            return {**row, "schema_version": row["schema_version"] + 1}
        return row

    monkeypatch.setattr(instance.store, "get_record", corrupt_notice_schema)
    result = instance.ingest_documents(
        [{"source_document": notice, "content": withdrawal_content}],
        anchor_at=anchor_at, extractor_version="withdrawal-integration-v1",
    )

    target = get_record("source_document", "original-doc")
    assert target["payload"]["capture_status"] == "captured"
    assert result["source_withdrawals"] == {
        "candidate_slots": 1, "requested": 1, "evaluated": 1, "not_evaluated": 0,
        "statuses": {"integrity_unverified": 1},
    }


def test_ingest_fails_closed_on_withdrawal_target_ledger_schema_mismatch(service, monkeypatch):
    instance, _run_root = service
    now = datetime.now(timezone.utc)
    anchor_at = (now + timedelta(minutes=3)).isoformat(timespec="seconds").replace("+00:00", "Z")
    original_content = b"original source"
    withdrawal_content = b"withdrawal notice"
    _seed_ingest_document(instance, "original-doc", original_content, anchor_at=anchor_at)
    notice = _seed_ingest_document(
        instance, "withdrawal-doc", withdrawal_content, anchor_at=anchor_at,
        withdraws_doc_id="original-doc",
    )

    iter_records = instance.store.iter_records

    def corrupt_target_schema(*args, **kwargs):
        rows = list(iter_records(*args, **kwargs))
        record_type = args[0] if args else kwargs.get("record_type")
        record_id = kwargs.get("record_id")
        if record_type == "source_document" and record_id == "original-doc":
            return [
                {**row, "schema_version": row["schema_version"] + 1}
                for row in rows
            ]
        return rows

    monkeypatch.setattr(instance.store, "iter_records", corrupt_target_schema)
    result = instance.ingest_documents(
        [{"source_document": notice, "content": withdrawal_content}],
        anchor_at=anchor_at, extractor_version="withdrawal-integration-v1",
    )

    target = instance.store.get_record("source_document", "original-doc")
    assert target["payload"]["capture_status"] == "captured"
    assert result["source_withdrawals"] == {
        "candidate_slots": 1, "requested": 1, "evaluated": 1, "not_evaluated": 0,
        "statuses": {"integrity_unverified": 1},
    }


def test_ingest_reinstates_only_after_exact_notice_and_keeps_append_only_history(service):
    instance, _run_root = service
    now = datetime.now(timezone.utc)
    anchor_at = (now + timedelta(minutes=5)).isoformat(timespec="seconds").replace("+00:00", "Z")
    original_content = "原公告：项目已签署。".encode("utf-8")
    withdrawal_content = "撤回前述原公告。".encode("utf-8")
    reinstatement_content = "撤回通知作废，原公告恢复有效。".encode("utf-8")
    original = _seed_ingest_document(instance, "original-doc", original_content, anchor_at=anchor_at)
    prior = _seed_ingest_document(
        instance, "withdrawal-doc", withdrawal_content, anchor_at=anchor_at,
        withdraws_doc_id="original-doc",
    )
    first = instance.ingest_documents(
        [
            {"source_document": original, "content": original_content},
            {"source_document": prior, "content": withdrawal_content},
        ],
        anchor_at=anchor_at, extractor_version="withdrawal-integration-v1",
    )
    assert first["source_withdrawals"]["statuses"].get("linked") == 1
    retracted = instance.store.get_record("source_document", "original-doc")
    assert retracted is not None
    assert retracted["payload"]["capture_status"] == "retracted"

    reinstatement = _seed_ingest_document(
        instance, "reinstatement-doc", reinstatement_content, anchor_at=anchor_at,
        reinstates_withdrawal_doc_id="withdrawal-doc",
        published_at=(now - timedelta(minutes=1)).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )
    second = instance.ingest_documents(
        [{"source_document": reinstatement, "content": reinstatement_content}],
        anchor_at=anchor_at, extractor_version="withdrawal-integration-v1",
    )

    restored = instance.store.get_record("source_document", "original-doc")
    assert restored["revision"] == retracted["revision"] + 1
    assert restored["payload"]["capture_status"] == "captured"
    assert "withdrawal_ref" not in restored["payload"]
    assert restored["payload"]["reinstatement_ref"]["prior_withdrawal"]["doc_id"] == "withdrawal-doc"
    assert restored["payload"]["reinstatement_ref"]["reinstatement_notice"]["doc_id"] == "reinstatement-doc"
    permission_ref = restored["payload"]["metadata"]["reinstatement_audit"][-1]["source_permission_ref"]
    assert permission_ref["source_doc_id"] == "original-doc"
    assert permission_ref["review_evidence_sha256"] == original["content_sha256"]
    assert permission_ref["dataset"] == "company_documents"
    assert second["source_reinstatements"] == {
        "candidate_slots": 1, "requested": 1, "evaluated": 1, "not_evaluated": 0,
        "statuses": {"linked": 1}, "reextraction_required": True,
    }


@pytest.mark.parametrize("permission_state", ["missing", "revoked", "future", "hash_mismatch"])
def test_ingest_keeps_retracted_target_when_permission_is_not_proven(service, permission_state):
    instance, _run_root = service
    now = datetime.now(timezone.utc)
    anchor_dt = now + timedelta(minutes=5)
    anchor_at = anchor_dt.isoformat(timespec="seconds").replace("+00:00", "Z")
    original_content = b"original source"
    withdrawal_content = b"withdrawal notice"
    reinstatement_content = b"reinstatement notice"
    original = _seed_ingest_document(
        instance, "original-doc", original_content, anchor_at=anchor_at,
        approve=permission_state not in {"missing", "future"},
    )
    if permission_state == "revoked":
        denial = instance.review_source_permission(
            "original-doc", dataset="company_documents", approved_for_research=False,
            reviewer_ref="synthetic-reviewer", reason="revoke permission in test fixture",
            evidence_sha256=original["content_sha256"],
        )
        assert denial["status"] == "appended"
    elif permission_state == "future":
        latest = instance.store.get_record("source_document", "original-doc")
        payload = dict(latest["payload"])
        metadata = dict(payload.get("metadata") or {})
        metadata["research_permission_audit"] = [{
            "dataset": "company_documents", "approved_for_research": True,
            "reviewer_ref": "synthetic-reviewer", "reason": "future-only permission",
            "review_evidence_sha256": original["content_sha256"],
            "reviewed_at": (anchor_dt + timedelta(days=1)).isoformat(timespec="seconds"),
        }]
        payload["metadata"] = metadata
        payload["revision"] = latest["revision"] + 1
        instance.store.append("source_document", payload, pit_anchor_at=anchor_at)
    elif permission_state == "hash_mismatch":
        latest = instance.store.get_record("source_document", "original-doc")
        payload = dict(latest["payload"])
        metadata = dict(payload.get("metadata") or {})
        audits = list(metadata.get("research_permission_audit") or [])
        audits[-1] = {**audits[-1], "review_evidence_sha256": "0" * 64}
        metadata["research_permission_audit"] = audits
        payload["metadata"] = metadata
        payload["revision"] = latest["revision"] + 1
        instance.store.append("source_document", payload, pit_anchor_at=anchor_at)

    withdrawal = _seed_ingest_document(
        instance, "withdrawal-doc", withdrawal_content, anchor_at=anchor_at,
        withdraws_doc_id="original-doc",
    )
    first = instance.ingest_documents(
        [{"source_document": withdrawal, "content": withdrawal_content}],
        anchor_at=anchor_at, extractor_version="withdrawal-permission-v1",
    )
    assert first["source_withdrawals"]["statuses"] == {"linked": 1}
    retracted = instance.store.get_record("source_document", "original-doc")
    assert retracted["payload"]["capture_status"] == "retracted"
    assert document_eligibility(retracted["payload"], anchor_at, "research")[0] is False

    reinstatement = _seed_ingest_document(
        instance, "reinstatement-doc", reinstatement_content, anchor_at=anchor_at,
        reinstates_withdrawal_doc_id="withdrawal-doc",
        published_at=(now - timedelta(minutes=1)).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )
    second = instance.ingest_documents(
        [{"source_document": reinstatement, "content": reinstatement_content}],
        anchor_at=anchor_at, extractor_version="withdrawal-permission-v1",
    )

    current = instance.store.get_record("source_document", "original-doc")
    assert current["payload"]["capture_status"] == "retracted"
    assert second["source_reinstatements"] == {
        "candidate_slots": 1, "requested": 1, "evaluated": 1, "not_evaluated": 0,
        "statuses": {"source_permission_unavailable": 1}, "reextraction_required": False,
    }


def test_ingest_holds_multiple_same_batch_status_actions_without_order_guessing(service):
    instance, _run_root = service
    now = datetime.now(timezone.utc)
    anchor_at = (now + timedelta(minutes=5)).isoformat(timespec="seconds").replace("+00:00", "Z")
    original_content = b"original source"
    first_content = b"first withdrawal"
    second_content = b"second withdrawal"
    original = _seed_ingest_document(instance, "original-doc", original_content, anchor_at=anchor_at)
    first = _seed_ingest_document(
        instance, "withdrawal-one", first_content, anchor_at=anchor_at,
        withdraws_doc_id="original-doc",
        published_at=(now - timedelta(minutes=3)).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )
    second = _seed_ingest_document(
        instance, "withdrawal-two", second_content, anchor_at=anchor_at,
        withdraws_doc_id="original-doc",
        published_at=(now - timedelta(minutes=2)).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )

    result = instance.ingest_documents(
        [
            {"source_document": original, "content": original_content},
            {"source_document": first, "content": first_content},
            {"source_document": second, "content": second_content},
        ],
        anchor_at=anchor_at, extractor_version="withdrawal-integration-v1",
    )

    target = instance.store.get_record("source_document", "original-doc")
    assert target["payload"]["capture_status"] == "captured"
    assert result["source_withdrawals"]["statuses"]["batch_status_action_conflict"] == 2


def test_ingest_does_not_restore_source_when_archived_bytes_fail_hash_check(service):
    instance, _run_root = service
    now = datetime.now(timezone.utc)
    anchor_at = (now + timedelta(minutes=5)).isoformat(timespec="seconds").replace("+00:00", "Z")
    original_content = b"original source"
    withdrawal_content = b"withdrawal notice"
    reinstatement_content = b"reinstatement notice"
    original = _seed_ingest_document(instance, "original-doc", original_content, anchor_at=anchor_at)
    withdrawal = _seed_ingest_document(
        instance, "withdrawal-action-doc", withdrawal_content, anchor_at=anchor_at,
        withdraws_doc_id="original-doc",
    )
    first = instance.ingest_documents(
        [
            {"source_document": original, "content": original_content},
            {"source_document": withdrawal, "content": withdrawal_content},
        ],
        anchor_at=anchor_at, extractor_version="withdrawal-integration-v1",
    )
    assert first["source_withdrawals"]["statuses"].get("linked") == 1

    current = instance.store.get_record("source_document", "original-doc")
    raw_path = instance.store.root.joinpath(*current["payload"]["raw_ref"].split("/"))
    raw_path.write_bytes(b"tampered original")
    reinstatement_content = b"reinstatement notice"
    reinstatement = _seed_ingest_document(
        instance, "reinstatement-doc", reinstatement_content, anchor_at=anchor_at,
        reinstates_withdrawal_doc_id="withdrawal-action-doc",
        published_at=(now - timedelta(minutes=1)).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )
    result = instance.ingest_documents(
        [{"source_document": reinstatement, "content": reinstatement_content}],
        anchor_at=anchor_at, extractor_version="withdrawal-integration-v1",
    )

    current = instance.store.get_record("source_document", "original-doc")
    assert current["payload"]["capture_status"] == "retracted"
    assert result["source_reinstatements"]["statuses"] == {"raw_source_unavailable": 1}

