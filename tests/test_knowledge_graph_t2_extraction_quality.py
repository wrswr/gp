"""Unrun acceptance cases for annotation-gated T2 extraction quality reports."""
from __future__ import annotations

from research.knowledge_graph.extraction_quality import summarize_extraction_quality


def _candidate(doc_id: str, digest: str, event_type: str, start: int, end: int) -> dict:
    phrase = "候选事件"
    return {
        "event_type": event_type,
        "evidence_refs": [{
            "doc_id": doc_id, "content_sha256": digest,
            "start_char": start, "end_char": end,
            "matched_text": phrase,
        }],
    }


def _annotation(doc_id: str, digest: str, *, status: str = "complete") -> dict:
    return {
        "schema_version": 1, "doc_id": doc_id, "content_sha256": digest,
        "review_status": status, "reviewer_ref": "self-reported-reviewer-1",
        "reviewed_at": "2026-11-08T09:00:00+08:00",
    }


def test_quality_metrics_use_only_exact_hash_complete_annotation_subset():
    d1, h1 = "doc-1", "a" * 64
    d2, h2 = "doc-2", "b" * 64
    batch = {
        "requested": 2,
        "documents": [
            {"doc_id": d1, "content_sha256": h1, "status": "complete",
             "event_candidates": [_candidate(d1, h1, "policy_support", 10, 14)]},
            {"doc_id": d2, "content_sha256": h2, "status": "complete",
             "event_candidates": [_candidate(d2, h2, "policy_support", 20, 24)]},
        ],
    }
    annotations = {
        "schema_version": 1, "annotation_set_version": "gold-v1",
        "complete_documents": [
            _annotation(d1, h1),
            _annotation(d2, "f" * 64),
        ],
        "event_spans": [{
            "doc_id": d1, "content_sha256": h1, "event_type": "policy_support",
            "start_char": 10, "end_char": 14,
        }, {
            "doc_id": d2, "content_sha256": "f" * 64, "event_type": "policy_support",
            "start_char": 20, "end_char": 24,
        }],
    }

    report = summarize_extraction_quality(batch, annotations)

    assert report["status"] == "evaluable_on_complete_annotation_subset"
    assert report["requested_document_slots"] == 2
    assert report["complete_annotation_document_count"] == 1
    assert report["invalid_annotation_row_count"] == 1
    assert report["invalid_event_annotation_count"] == 1
    assert report["unannotated_or_unusable_document_count"] == 1
    assert report["candidate_count_excluded_outside_evaluable_subset"] == 1
    assert (report["tp"], report["fp"], report["fn"]) == (1, 0, 0)
    assert report["annotation_identity_status"] == "self_reported_not_authenticated"
    assert "候选事件" not in repr(report)


def test_complete_negative_document_counts_false_positive_without_fabricating_recall():
    doc_id, digest = "negative-doc", "c" * 64
    batch = {
        "requested": 1,
        "documents": [{"doc_id": doc_id, "content_sha256": digest, "status": "complete",
                       "event_candidates": [_candidate(doc_id, digest, "policy_support", 2, 6)]}],
    }
    annotations = {
        "schema_version": 1, "annotation_set_version": "gold-v1",
        "complete_documents": [_annotation(doc_id, digest)], "event_spans": [],
    }

    report = summarize_extraction_quality(batch, annotations)

    assert report["tp"] == 0 and report["fp"] == 1 and report["fn"] == 0
    assert report["precision"] == 0.0
    assert report["recall"] is None
    assert report["recall_status"] == "no_annotated_events"


def test_partial_annotations_do_not_enter_quality_metrics():
    doc_id, digest = "partial-doc", "d" * 64
    batch = {
        "requested": 1,
        "documents": [{"doc_id": doc_id, "content_sha256": digest, "status": "complete",
                       "event_candidates": [_candidate(doc_id, digest, "policy_support", 2, 6)]}],
    }
    annotations = {
        "schema_version": 1, "annotation_set_version": "gold-v1",
        "complete_documents": [_annotation(doc_id, digest, status="partial")],
        "event_spans": [{
            "doc_id": doc_id, "content_sha256": digest, "event_type": "policy_support",
            "start_char": 2, "end_char": 6,
        }],
    }

    report = summarize_extraction_quality(batch, annotations)

    assert report["status"] == "not_confirmed"
    assert report["partial_annotation_document_count"] == 1
    assert report["tp"] == report["fp"] == report["fn"] == 0
    assert report["candidate_count_excluded_outside_evaluable_subset"] == 1


def test_complete_labels_for_held_extraction_are_not_counted_as_false_negatives():
    doc_id, digest = "held-doc", "e" * 64
    batch = {
        "requested": 1,
        "documents": [{"doc_id": doc_id, "content_sha256": digest, "status": "held",
                       "event_candidates": [_candidate(doc_id, digest, "policy_support", 2, 6)]}],
    }
    annotations = {
        "schema_version": 1, "annotation_set_version": "gold-v1",
        "complete_documents": [_annotation(doc_id, digest)],
        "event_spans": [{
            "doc_id": doc_id, "content_sha256": digest, "event_type": "policy_support",
            "start_char": 2, "end_char": 6,
        }],
    }

    report = summarize_extraction_quality(batch, annotations)

    assert report["status"] == "not_confirmed"
    assert report["complete_annotation_extraction_unavailable_count"] == 1
    assert report["event_annotation_count_excluded_for_extraction_unavailable"] == 1
    assert report["fn"] == 0
    assert report["candidate_count_excluded_outside_evaluable_subset"] == 1
