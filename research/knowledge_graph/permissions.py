"""Point-in-time, dataset-scoped project permission resolution."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from .contracts import ContractError, _parse_time, document_eligibility
from .store import KnowledgeGraphStore


def _resolve_source_permission(
    store: Any, source_id: str, *, dataset: str, as_of: str,
    doc_id: str | None = None, allowed_capture_status: str = "captured",
    expected_content_sha256: str | None = None,
) -> dict[str, Any] | None:
    """Resolve the latest human decision on each document revision as of a cutoff.

    A later denial or an unreviewed content revision cannot fall back to an
    older approval. If resolving a source-level feed, at least one currently
    approved document for that source and dataset must still be eligible.
    """
    if not isinstance(source_id, str) or not source_id.strip() or not isinstance(dataset, str) or not dataset:
        return None
    try:
        cutoff = _parse_time(as_of, "source_permission_as_of")
    except (ContractError, TypeError, ValueError):
        return None
    if not isinstance(cutoff, datetime):
        return None

    latest_documents: dict[str, tuple[datetime, dict[str, Any]]] = {}
    invalid_document_clocks: set[str] = set()
    try:
        iterator = getattr(store, "iter_records", None)
        rows = (iterator("source_document", record_id=doc_id) if callable(iterator) and doc_id is not None
                else iterator("source_document") if callable(iterator)
                else store.list_records("source_document"))
        for row in rows:
            if not isinstance(row, dict):
                continue
            record_id = row.get("record_id")
            if not isinstance(record_id, str) or (doc_id is not None and record_id != doc_id):
                continue
            try:
                written = _parse_time(row.get("created_at"), "source_permission_record_created_at")
            except (ContractError, TypeError, ValueError):
                invalid_document_clocks.add(record_id)
                continue
            if not isinstance(written, datetime) or written > cutoff:
                continue
            revision = row.get("revision")
            if isinstance(revision, bool) or not isinstance(revision, int):
                invalid_document_clocks.add(record_id)
                continue
            previous = latest_documents.get(record_id)
            if previous is None or (written, revision) > (previous[0], int(previous[1].get("revision", 0))):
                latest_documents[record_id] = (written, row)
    except (AttributeError, OSError, TypeError, ValueError):
        return None

    eligible = []
    for record_id, (written, row) in latest_documents.items():
        if record_id in invalid_document_clocks:
            continue
        ledger_available, _ = KnowledgeGraphStore.record_pit_availability(row, as_of)
        if not ledger_available:
            continue
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        if payload.get("source_id") != source_id:
            continue
        if payload.get("capture_status") != allowed_capture_status:
            continue
        if (expected_content_sha256 is not None
                and payload.get("content_sha256") != expected_content_sha256):
            continue
        if payload.get("license_scope") not in {"internal_research", "internal_display", "redistribution"}:
            continue
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        audits = metadata.get("research_permission_audit") if isinstance(metadata.get("research_permission_audit"), list) else []
        applicable = []
        malformed_audit_clock = False
        for position, audit in enumerate(audits):
            if not isinstance(audit, dict) or audit.get("dataset") != dataset:
                continue
            try:
                reviewed = _parse_time(audit.get("reviewed_at"), "source_permission_reviewed_at")
            except (ContractError, TypeError, ValueError):
                malformed_audit_clock = allowed_capture_status == "retracted"
                continue
            if (allowed_capture_status == "retracted"
                    and isinstance(reviewed, datetime) and reviewed > written):
                malformed_audit_clock = True
                continue
            if isinstance(reviewed, datetime) and reviewed <= cutoff:
                applicable.append((reviewed, position, audit))
        if malformed_audit_clock:
            continue
        if not applicable:
            continue
        reviewed, _, audit = max(applicable, key=lambda item: (item[0], item[1]))
        if audit.get("approved_for_research") is not True:
            continue
        if audit.get("review_evidence_sha256") != payload.get("content_sha256"):
            continue
        if allowed_capture_status == "captured":
            allowed, _ = document_eligibility(payload, as_of, "research")
            if not allowed:
                continue
        eligible.append((reviewed, written, row, payload, audit))
    if not eligible:
        return None
    reviewed, _, row, payload, audit = max(eligible, key=lambda item: (item[0], item[1], item[2].get("payload_sha256", "")))
    return {
        "source_id": source_id, "dataset": dataset, "license_scope": payload.get("license_scope"),
        "source_doc_id": row["record_id"], "source_doc_revision": row["revision"],
        "source_doc_payload_sha256": row["payload_sha256"],
        "content_sha256": payload.get("content_sha256"),
        "reviewed_at": audit.get("reviewed_at"), "reviewer_ref": audit.get("reviewer_ref"),
        "review_evidence_sha256": audit.get("review_evidence_sha256"),
    }


def resolve_source_permission(
    store: Any, source_id: str, *, dataset: str, as_of: str,
    doc_id: str | None = None,
) -> dict[str, Any] | None:
    """Resolve permission for ordinary captured-document use only."""
    return _resolve_source_permission(
        store, source_id, dataset=dataset, as_of=as_of, doc_id=doc_id,
        allowed_capture_status="captured",
    )


def resolve_source_permission_for_reinstatement(
    store: Any, source_id: str, *, dataset: str, as_of: str,
    doc_id: str, content_sha256: str,
) -> dict[str, Any] | None:
    """Prove permission for one retracted document solely for status restoration.

    This does not make retracted documents eligible for ordinary retrieval. The
    latest as-of ledger revision must still be retracted, PIT-valid, and carry
    an explicit, non-revoked permission whose review hash matches the content.
    """
    if (not isinstance(doc_id, str) or not doc_id
            or not isinstance(content_sha256, str) or len(content_sha256) != 64):
        return None
    return _resolve_source_permission(
        store, source_id, dataset=dataset, as_of=as_of, doc_id=doc_id,
        allowed_capture_status="retracted", expected_content_sha256=content_sha256,
    )
