"""Auditable, annotation-gated quality summaries for T2 extraction candidates.

This module does not create labels or infer missing annotations. Precision and
recall are computed only for documents explicitly attested as completely
reviewed against the exact source-content hash. The reviewer reference is
recorded as self-reported; this module does not authenticate reviewer identity.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from .contracts import ContractError, _parse_time


QUALITY_AUDIT_VERSION = "t2-extraction-quality-v1"


def _nonempty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _span_key(row: dict[str, Any]) -> tuple[str, str, str, int, int] | None:
    doc_id = row.get("doc_id")
    content_sha256 = row.get("content_sha256")
    event_type = row.get("event_type")
    start, end = row.get("start_char"), row.get("end_char")
    if (not _nonempty_text(doc_id) or not _nonempty_text(content_sha256)
            or len(content_sha256) != 64
            or any(char not in "0123456789abcdef" for char in content_sha256)
            or not _nonempty_text(event_type)
            or isinstance(start, bool) or not isinstance(start, int)
            or isinstance(end, bool) or not isinstance(end, int)
            or start < 0 or end <= start):
        return None
    return doc_id, content_sha256, event_type, start, end


def summarize_extraction_quality(
    extraction_batch: Any,
    annotations: Any,
) -> dict[str, Any]:
    """Compare extracted event spans with complete human annotations.

    ``extraction_batch`` is the output of :func:`extract_batch`. ``annotations``
    is a versioned object with ``complete_documents`` and ``event_spans`` arrays.
    A complete document row attests that all target event spans were reviewed;
    an empty complete document is a valid negative sample. Partial documents
    remain in the denominator but are excluded from precision/recall numerators.

    Exact event type and character-span matching is used. This is a descriptive
    research audit only, not model approval or a prediction-quality claim.
    """
    if not isinstance(extraction_batch, dict):
        return {"status": "unavailable", "reason": "extraction_batch_not_object"}
    documents = extraction_batch.get("documents")
    requested = extraction_batch.get("requested")
    if (not isinstance(documents, list) or isinstance(requested, bool)
            or not isinstance(requested, int) or requested != len(documents)):
        return {"status": "unavailable", "reason": "extraction_batch_denominator_invalid"}
    if (not isinstance(annotations, dict) or isinstance(annotations.get("schema_version"), bool)
            or annotations.get("schema_version") != 1):
        return {"status": "unavailable", "reason": "annotation_set_contract_invalid"}
    annotation_set_version = annotations.get("annotation_set_version")
    complete_rows = annotations.get("complete_documents")
    event_rows = annotations.get("event_spans")
    if (not _nonempty_text(annotation_set_version)
            or not isinstance(complete_rows, list) or not isinstance(event_rows, list)):
        return {"status": "unavailable", "reason": "annotation_set_fields_invalid"}

    batch_by_identity: dict[tuple[str, str], dict[str, Any]] = {}
    ambiguous_batch_identities: set[tuple[str, str]] = set()
    invalid_batch_documents = 0
    for item in documents:
        if not isinstance(item, dict):
            invalid_batch_documents += 1
            continue
        doc_id, digest = item.get("doc_id"), item.get("content_sha256")
        if (not _nonempty_text(doc_id) or not _nonempty_text(digest)
                or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)):
            invalid_batch_documents += 1
            continue
        identity = (doc_id, digest)
        if identity in ambiguous_batch_identities:
            invalid_batch_documents += 1
            continue
        if identity in batch_by_identity:
            invalid_batch_documents += 1
            ambiguous_batch_identities.add(identity)
            batch_by_identity.pop(identity, None)
            continue
        batch_by_identity[identity] = item

    annotation_rows_by_identity: dict[tuple[str, str], dict[str, Any]] = {}
    ambiguous_annotations: set[tuple[str, str]] = set()
    invalid_annotations = 0
    for row in complete_rows:
        if not isinstance(row, dict):
            invalid_annotations += 1
            continue
        doc_id, digest = row.get("doc_id"), row.get("content_sha256")
        if not _nonempty_text(doc_id) or not _nonempty_text(digest):
            invalid_annotations += 1
            continue
        identity = (doc_id, digest)
        try:
            reviewed_at = _parse_time(row.get("reviewed_at"), "annotation_reviewed_at")
        except (ContractError, TypeError, ValueError):
            reviewed_at = None
        if (isinstance(row.get("schema_version"), bool) or row.get("schema_version") != 1
                or not _nonempty_text(doc_id)
                or not _nonempty_text(digest) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
                or row.get("review_status") not in ("complete", "partial")
                or not _nonempty_text(row.get("reviewer_ref"))
                or reviewed_at is None or identity not in batch_by_identity):
            invalid_annotations += 1
            continue
        if identity in ambiguous_annotations:
            invalid_annotations += 1
            continue
        if identity in annotation_rows_by_identity:
            ambiguous_annotations.add(identity)
            invalid_annotations += 1
            continue
        annotation_rows_by_identity[identity] = row

    for identity in ambiguous_annotations:
        annotation_rows_by_identity.pop(identity, None)

    complete_identities = {
        identity for identity, row in annotation_rows_by_identity.items()
        if row.get("review_status") == "complete"
    }
    partial_identities = {
        identity for identity, row in annotation_rows_by_identity.items()
        if row.get("review_status") == "partial"
    }
    evaluable_identities = {
        identity for identity in complete_identities
        if batch_by_identity[identity].get("status") == "complete"
    }
    complete_annotation_extraction_unavailable = len(complete_identities - evaluable_identities)

    gold: Counter[tuple[str, str, str, int, int]] = Counter()
    invalid_event_annotations = 0
    seen_gold_spans: set[tuple[str, str, str, int, int]] = set()
    for row in event_rows:
        if not isinstance(row, dict):
            invalid_event_annotations += 1
            continue
        key = _span_key(row)
        if key is None:
            invalid_event_annotations += 1
            continue
        identity = (key[0], key[1])
        if identity not in complete_identities:
            invalid_event_annotations += 1
            continue
        if identity not in evaluable_identities:
            continue
        if key in seen_gold_spans:
            invalid_event_annotations += 1
            continue
        seen_gold_spans.add(key)
        gold[key] += 1

    predicted: Counter[tuple[str, str, str, int, int]] = Counter()
    excluded_candidates = 0
    invalid_candidates = 0
    for identity, item in batch_by_identity.items():
        rows = item.get("event_candidates")
        if not isinstance(rows, list):
            invalid_candidates += 1
            continue
        if item.get("status") != "complete":
            excluded_candidates += len(rows)
            continue
        if identity not in evaluable_identities:
            excluded_candidates += len(rows)
            continue
        for event in rows:
            if not isinstance(event, dict):
                invalid_candidates += 1
                continue
            evidence = event.get("evidence_refs")
            primary = evidence[0] if isinstance(evidence, list) and evidence and isinstance(evidence[0], dict) else {}
            key = _span_key({
                "doc_id": primary.get("doc_id"),
                "content_sha256": primary.get("content_sha256"),
                "event_type": event.get("event_type"),
                "start_char": primary.get("start_char"),
                "end_char": primary.get("end_char"),
            })
            if key is None or (key[0], key[1]) != identity:
                invalid_candidates += 1
                continue
            predicted[key] += 1

    event_types = sorted({key[2] for key in gold} | {key[2] for key in predicted})
    by_event_type: dict[str, dict[str, Any]] = {}
    total_tp = total_fp = total_fn = 0
    for event_type in event_types:
        type_gold = Counter({key: count for key, count in gold.items() if key[2] == event_type})
        type_predicted = Counter({key: count for key, count in predicted.items() if key[2] == event_type})
        tp = sum(min(count, type_predicted.get(key, 0)) for key, count in type_gold.items())
        fp = sum(max(0, count - type_gold.get(key, 0)) for key, count in type_predicted.items())
        fn = sum(max(0, count - type_predicted.get(key, 0)) for key, count in type_gold.items())
        precision_denominator, recall_denominator = tp + fp, tp + fn
        by_event_type[event_type] = {
            "tp": tp, "fp": fp, "fn": fn,
            "precision": tp / precision_denominator if precision_denominator else None,
            "precision_status": "evaluable" if precision_denominator else "no_predicted_events",
            "recall": tp / recall_denominator if recall_denominator else None,
            "recall_status": "evaluable" if recall_denominator else "no_annotated_events",
            "candidate_count_on_complete_docs": sum(type_predicted.values()),
            "gold_count_on_complete_docs": sum(type_gold.values()),
        }
        total_tp += tp
        total_fp += fp
        total_fn += fn

    complete_count = len(complete_identities)
    extraction_unavailable_event_annotation_count = 0
    for row in event_rows:
        if not isinstance(row, dict):
            continue
        key = _span_key(row)
        if key is not None and (key[0], key[1]) in (complete_identities - evaluable_identities):
            extraction_unavailable_event_annotation_count += 1
    precision_denominator, recall_denominator = total_tp + total_fp, total_tp + total_fn
    batch_eligible_documents = sum(1 for row in batch_by_identity.values() if row.get("status") == "complete")
    batch_failed_or_held_documents = len(batch_by_identity) - batch_eligible_documents
    return {
        "status": "evaluable_on_complete_annotation_subset" if evaluable_identities else "not_confirmed",
        "audit_version": QUALITY_AUDIT_VERSION,
        "annotation_set_version": annotation_set_version,
        "annotation_identity_status": "self_reported_not_authenticated",
        "requested_document_slots": requested,
        "valid_batch_document_count": len(batch_by_identity),
        "batch_eligible_document_count": batch_eligible_documents,
        "batch_failed_or_held_document_count": batch_failed_or_held_documents,
        "complete_annotation_document_count": complete_count,
        "evaluable_document_count": len(evaluable_identities),
        "complete_annotation_extraction_unavailable_count": complete_annotation_extraction_unavailable,
        "partial_annotation_document_count": len(partial_identities),
        "unannotated_or_unusable_document_count": max(0, requested - complete_count - len(partial_identities)),
        "invalid_batch_document_count": invalid_batch_documents,
        "invalid_annotation_row_count": invalid_annotations,
        "invalid_event_annotation_count": invalid_event_annotations,
        "event_annotation_count_excluded_for_extraction_unavailable": extraction_unavailable_event_annotation_count,
        "invalid_candidate_count": invalid_candidates,
        "candidate_count_excluded_outside_evaluable_subset": excluded_candidates,
        "tp": total_tp, "fp": total_fp, "fn": total_fn,
        "precision": total_tp / precision_denominator if precision_denominator else None,
        "precision_status": "evaluable" if precision_denominator else "no_predicted_events",
        "recall": total_tp / recall_denominator if recall_denominator else None,
        "recall_status": "evaluable" if recall_denominator else "no_annotated_events",
        "by_event_type": by_event_type,
    }
