"""Cross-batch duplicate lookup cases; intentionally unrun until unified acceptance."""
from __future__ import annotations

import hashlib
from pathlib import Path
import shutil
import uuid

import pytest

from research.knowledge_graph.extraction import extract_event_candidates
from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.store import KnowledgeGraphStore


ANCHOR = "2026-11-08T16:00:00+08:00"
ISOLATED_ROOT = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph" / "kg2"


@pytest.fixture
def service():
    run_root = ISOLATED_ROOT / uuid.uuid4().hex
    instance = KnowledgeGraphResearchService(KnowledgeGraphStore(run_root))
    yield instance
    if run_root.exists():
        shutil.rmtree(run_root)


def _event(service: KnowledgeGraphResearchService, doc_id: str) -> dict:
    text = "示例公司产品涨价10%。"
    content = text.encode("utf-8")
    source = {
        "schema_version": 1, "revision": 1, "doc_id": doc_id,
        "source_id": f"source-{doc_id}",
        "content_sha256": hashlib.sha256(content).hexdigest(),
        "published_at": "2026-11-07T10:00:00+08:00",
        "first_seen_at": "2026-11-07T10:01:00+08:00", "time_precision": "instant",
        "capture_status": "captured", "license_scope": "internal_research",
        "raw_ref": service._persist_raw(f"company_documents/{doc_id}", content, "bin"),
        "metadata": {"encoding": "utf-8"},
    }
    service.store.append("source_document", source, pit_anchor_at=ANCHOR)
    service.review_source_permission(
        doc_id, dataset="company_documents", approved_for_research=True,
        reviewer_ref="synthetic-reviewer", reason="synthetic fixture permission",
        evidence_sha256=source["content_sha256"],
    )
    extracted = extract_event_candidates(
        source, content, anchor_at=ANCHOR, extractor_version="duplicate-history-v1",
    )
    event = next(row for row in extracted["event_candidates"] if row["event_type"] == "price_change")
    stored = service.store.append("event", event, pit_anchor_at=ANCHOR)
    return {"record": event, "stored": stored}


def test_raw_archive_uses_flat_content_hash_reference_and_verifies(service):
    content = b"flat archive payload"
    digest = hashlib.sha256(content).hexdigest()
    raw_ref = service._persist_raw("deep/path/that/used/to/be/nested", content, "bin")

    assert raw_ref == f"raw/{digest}"
    assert (service.store.root / raw_ref).read_bytes() == content
    assert service._verify_raw_archive({"raw_ref": raw_ref, "content_sha256": digest}) == (True, None)


def test_raw_archive_rejects_tampering_and_keeps_legacy_reference_compatible(service):
    content = b"legacy archive payload"
    digest = hashlib.sha256(content).hexdigest()
    legacy_ref = f"raw/{hashlib.sha256(b'legacy/path').hexdigest()[:20]}/{digest}.bin"
    legacy_path = service.store.root / legacy_ref
    legacy_path.parent.mkdir(parents=True)
    legacy_path.write_bytes(content)

    assert service._verify_raw_archive({"raw_ref": legacy_ref, "content_sha256": digest}) == (True, None)

    new_ref = service._persist_raw("ignored", content, "bin")
    (service.store.root / new_ref).write_bytes(b"tampered")
    assert service._verify_raw_archive({"raw_ref": new_ref, "content_sha256": digest}) == (
        False, "raw_archive_hash_mismatch",
    )


def test_raw_archive_rejects_malformed_or_digest_mismatched_references(service):
    content = b"reference validation payload"
    digest = hashlib.sha256(content).hexdigest()
    other_digest = hashlib.sha256(b"different payload").hexdigest()
    legacy_dir = hashlib.sha256(b"legacy/path").hexdigest()[:20]
    malformed_refs = (
        f"raw/{digest.upper()}",
        f"raw/{other_digest}",
        f"raw/{legacy_dir}/{other_digest}.bin",
        f"raw/{legacy_dir}/{digest}.bad/suffix",
        f"raw//{digest}",
        f"raw/{legacy_dir}/../{digest}.bin",
    )

    for raw_ref in malformed_refs:
        assert service._verify_raw_archive({"raw_ref": raw_ref, "content_sha256": digest}) == (
            False, "raw_archive_reference_invalid",
        )


def test_duplicate_lookup_finds_same_extraction_identity_across_document_batches(service):
    first = _event(service, "batch-a-doc")
    second = _event(service, "batch-b-doc")
    group_id = first["record"]["metadata"]["duplicate_group_id"]
    assert second["record"]["metadata"]["duplicate_group_id"] == group_id

    result = service.find_duplicate_candidates(group_id)
    assert result["status"] == "complete"
    assert result["records_scanned"] == 2
    assert result["matching_candidate_records"] == 2
    assert {ref["doc_id"] for row in result["candidate_records"] for ref in row["source_refs"]} == {
        "batch-a-doc", "batch-b-doc",
    }
    assert result["formal_chain_touched"] is False
    assert result["forecast_input"] is False


def test_duplicate_lookup_limit_reports_full_matching_denominator(service):
    first = _event(service, "batch-a-doc")
    second = _event(service, "batch-b-doc")
    group_id = first["record"]["metadata"]["duplicate_group_id"]

    result = service.find_duplicate_candidates(group_id, record_type="event", limit=1)
    assert result["records_scanned"] == 2
    assert result["matching_candidate_records"] == 2
    assert result["eligible_candidate_records"] == 2
    assert result["returned_candidate_records"] == 1
    assert result["truncated"] is True


def test_duplicate_lookup_rejects_bad_filter_and_limit(service):
    group_id = hashlib.sha256(b"not-found").hexdigest()
    assert service.find_duplicate_candidates("invalid") == {
        "status": "unavailable", "reason": "duplicate_group_id_invalid",
    }
    assert service.find_duplicate_candidates(group_id, record_type="bar")["reason"] == "duplicate_record_type_unsupported"
    assert service.find_duplicate_candidates(group_id, limit=True)["reason"] == "duplicate_group_limit_invalid"


def test_duplicate_lookup_reports_absent_group_without_hiding_scanned_slots(service):
    _event(service, "existing-doc")
    absent_id = hashlib.sha256(b"absent-group").hexdigest()
    result = service.find_duplicate_candidates(absent_id)
    assert result["status"] == "not_found"
    assert result["matching_candidate_records"] == 0
    assert result["records_scanned"] == 1
    assert result["scanned_by_type"] == {"event": 1, "relation": 0}


def test_duplicate_lookup_hides_candidates_after_source_permission_is_revoked(service):
    item = _event(service, "revoked-doc")
    event = item["record"]
    service.review_source_permission(
        event["evidence_refs"][0]["doc_id"], dataset="company_documents",
        approved_for_research=False, reviewer_ref="synthetic-reviewer",
        reason="synthetic permission revocation",
        evidence_sha256=event["evidence_refs"][0]["content_sha256"],
    )

    result = service.find_duplicate_candidates(event["metadata"]["duplicate_group_id"])
    assert result["status"] == "partial"
    assert result["matching_candidate_records"] == 1
    assert result["returned_candidate_records"] == 0
    assert result["excluded"]["matching_candidate_source_permission_unavailable"] == 1


def test_duplicate_lookup_keeps_matching_denominator_when_ledger_envelope_is_corrupt(service, monkeypatch):
    item = _event(service, "corrupt-ledger-doc")
    event = item["record"]
    iter_records = service.store.iter_records

    def corrupt_event_schema(record_type, *args, **kwargs):
        rows = list(iter_records(record_type, *args, **kwargs))
        if record_type == "event":
            rows = [{**row, "schema_version": row["schema_version"] + 1} for row in rows]
        return iter(rows)

    monkeypatch.setattr(service.store, "iter_records", corrupt_event_schema)
    result = service.find_duplicate_candidates(event["metadata"]["duplicate_group_id"])

    assert result["status"] == "partial"
    assert result["records_scanned"] == 1
    assert result["matching_candidate_records"] == 1
    assert result["eligible_candidate_records"] == 0
    assert result["returned_candidate_records"] == 0
    assert result["excluded"]["matching_candidate_ledger_invalid:ledger_schema_version_mismatch"] == 1
