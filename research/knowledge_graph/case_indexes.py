"""Store-backed, point-in-time semantic and OHLCV case-search adapters."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime
import math
import sqlite3
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .contracts import (
    ContractError, _parse_time, document_eligibility, forecast_snapshot_artifact_error,
    pit_availability, sha256_json, validate_record,
)
from .industry_context import (
    INDUSTRY_CONTEXT_VERSION,
    compute_relative_log_excess_sequence,
    load_pit_daily_benchmark_bars,
    resolve_pit_industry_benchmark,
)
from .pdf_extraction import PDF_PAGE_CITATION_FIELDS
from .permissions import resolve_source_permission
from .retrieval import SearchRows, _eligible_case, _is_sha256
from .store import KnowledgeGraphStore, StorageBoundaryError


_REDACTED_RETRIEVAL_KEYS = {
    "text", "content", "raw_text", "full_text", "matched_text", "excerpt", "snippet",
    "source_uri", "title", "query", "semantic_query", "shape_query",
}


def _redact_unlicensed_content(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _redact_unlicensed_content(item)
            for key, item in value.items()
            if isinstance(key, str) and key.lower() not in _REDACTED_RETRIEVAL_KEYS
        }
    if isinstance(value, list):
        return [_redact_unlicensed_content(item) for item in value]
    if isinstance(value, tuple):
        return [_redact_unlicensed_content(item) for item in value]
    return value


def snapshot_retrieval_binding_error(store: KnowledgeGraphStore, snapshot: Any) -> str | None:
    """Verify an embedded retrieval snapshot against its exact immutable ledger row."""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("metadata"), dict):
        return "forecast_retrieval_snapshot_metadata_invalid"
    metadata = snapshot["metadata"]
    refs = metadata.get("input_refs")
    retrieval = metadata.get("retrieval_snapshot", {})
    if not isinstance(refs, list) or not isinstance(retrieval, dict):
        return "forecast_retrieval_snapshot_container_invalid"
    retrieval_refs = [
        ref for ref in refs
        if isinstance(ref, dict) and ref.get("record_type") == "retrieval_run"
    ]
    if not retrieval:
        return None if not retrieval_refs else "forecast_retrieval_snapshot_missing"
    if retrieval.get("status") == "unavailable" and not retrieval_refs:
        reason = retrieval.get("reason")
        reasons = snapshot.get("reason_codes")
        if (set(retrieval) == {"status", "reason"}
                and snapshot.get("output_status") == "unavailable"
                and snapshot.get("direction") == "unknown"
                and snapshot.get("calibration_status") == "unknown"
                and reason == "retrieval_not_attempted"
                and isinstance(reasons, list) and reason in reasons):
            return None
        return "forecast_retrieval_unavailable_placeholder_invalid"
    if len(retrieval_refs) != 1:
        return (
            "forecast_retrieval_reference_missing" if not retrieval_refs
            else "forecast_retrieval_reference_ambiguous"
        )
    try:
        supplied = validate_record("retrieval_run", retrieval)
    except (ContractError, KeyError, TypeError, ValueError):
        return "forecast_retrieval_snapshot_contract_invalid"
    ref = retrieval_refs[0]
    record_id, revision, payload_sha256 = (
        ref.get("record_id"), ref.get("revision"), ref.get("payload_sha256"),
    )
    if (not isinstance(record_id, str) or not record_id
            or isinstance(revision, bool) or not isinstance(revision, int) or revision < 1
            or not isinstance(payload_sha256, str) or len(payload_sha256) != 64
            or any(character not in "0123456789abcdef" for character in payload_sha256)):
        return "forecast_retrieval_reference_invalid"
    try:
        retrieval_anchor = _parse_time(supplied.get("anchor_at"), "retrieval_anchor_at")
        snapshot_anchor = _parse_time(snapshot.get("anchor_at"), "forecast_anchor_at")
    except (ContractError, TypeError, ValueError, OverflowError):
        return "forecast_retrieval_snapshot_contract_invalid"
    if (supplied.get("instrument_id") != snapshot.get("instrument_id")
            or supplied.get("retrieval_id") != record_id
            or supplied.get("revision") != revision
            or supplied != retrieval):
        return "forecast_retrieval_reference_mismatch"
    if retrieval_anchor > snapshot_anchor:
        return "forecast_retrieval_anchor_after_snapshot"
    try:
        stored = store.get_record("retrieval_run", record_id, revision)
    except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError):
        return "forecast_retrieval_snapshot_read_failed"
    if not isinstance(stored, dict):
        return "forecast_retrieval_snapshot_not_found"
    ledger_ok, _ = KnowledgeGraphStore.record_ledger_integrity(stored)
    if not ledger_ok:
        return "forecast_retrieval_snapshot_ledger_invalid"
    try:
        pit_ok, _ = KnowledgeGraphStore.record_pit_availability(stored, snapshot.get("anchor_at"))
    except (ContractError, TypeError, ValueError, OverflowError):
        pit_ok = False
    if not pit_ok:
        return "forecast_retrieval_snapshot_not_available_asof_anchor"
    if (stored.get("record_id") != record_id or stored.get("revision") != revision
            or stored.get("payload_sha256") != payload_sha256
            or _redact_unlicensed_content(stored.get("payload")) != retrieval):
        return "forecast_retrieval_snapshot_content_mismatch"
    return None


def _record_for_ref(store: KnowledgeGraphStore, ref: Any, *, not_after: datetime | date | None = None) -> dict[str, Any] | None:
    if not isinstance(ref, dict):
        return None
    record_type, record_id, revision = ref.get("record_type"), ref.get("record_id"), ref.get("revision")
    if not isinstance(record_type, str) or not isinstance(record_id, str) or isinstance(revision, bool) or not isinstance(revision, int):
        return None
    stored = store.get_record(record_type, record_id, revision)
    if stored is None or stored.get("payload_sha256") != ref.get("payload_sha256"):
        return None
    if not_after is not None:
        cutoff = (not_after if isinstance(not_after, datetime) else
                  datetime.combine(not_after, datetime.min.time(), tzinfo=ZoneInfo("Asia/Shanghai")))
        anchor_at = cutoff.isoformat()
        row_available, _ = KnowledgeGraphStore.record_pit_availability(stored, anchor_at)
        if not row_available:
            return None
        try:
            created_at = _parse_time(stored.get("created_at"), "record_created_at")
        except ValueError:
            return None
        if created_at > cutoff:
            return None
        eligible_versions = []
        invalid_clock = False
        for row in store.iter_records(record_type, record_id=record_id):
            try:
                row_created_at = _parse_time(row.get("created_at"), "record_created_at")
            except ValueError:
                invalid_clock = True
                continue
            if row_created_at <= cutoff:
                eligible_versions.append(row)
        if invalid_clock:
            return None
        latest = max(eligible_versions, key=lambda row: int(row.get("revision", 0))) if eligible_versions else None
        if latest is None or latest.get("revision") != revision or latest.get("payload_sha256") != ref.get("payload_sha256"):
            return None
    return stored["payload"]


class StoredCaseLoader:
    """Reconstruct immutable cases exclusively from hashes referenced by a snapshot."""

    def __init__(self, store: KnowledgeGraphStore):
        self.store = store

    def __call__(self, case_id: str) -> dict[str, Any] | None:
        stored_snapshot = self.store.get_record("forecast_snapshot", case_id)
        if (not isinstance(stored_snapshot, dict)
                or stored_snapshot.get("record_type") != "forecast_snapshot"
                or stored_snapshot.get("record_id") != case_id
                or not KnowledgeGraphStore.record_ledger_integrity(stored_snapshot)[0]):
            return None
        snapshot = stored_snapshot["payload"]
        if forecast_snapshot_artifact_error(snapshot) is not None:
            return None
        if snapshot_retrieval_binding_error(self.store, snapshot) is not None:
            return None
        refs = snapshot["metadata"]["input_refs"]
        try:
            snapshot_anchor = _parse_time(snapshot.get("anchor_at"), "snapshot_anchor")
        except ValueError:
            return None

        def source_asof(doc_id: str, *, expected_content_sha256: str | None = None):
            candidates = []
            invalid_clock = False
            for row in self.store.iter_records("source_document", record_id=doc_id):
                try:
                    written_at = _parse_time(row.get("created_at"), "source_record_created_at")
                except ValueError:
                    invalid_clock = True
                    continue
                if written_at > snapshot_anchor:
                    continue
                payload = row.get("payload")
                candidates.append(row)
            if invalid_clock:
                return None
            latest = max(candidates, key=lambda row: int(row["revision"])) if candidates else None
            if latest is None:
                return None
            row_available, _ = KnowledgeGraphStore.record_pit_availability(latest, snapshot_anchor.isoformat())
            if not row_available:
                return None
            payload = latest.get("payload")
            if expected_content_sha256 and (not isinstance(payload, dict) or payload.get("content_sha256") != expected_content_sha256):
                return None
            if not isinstance(payload, dict):
                return None
            permission = resolve_source_permission(
                self.store, str(payload.get("source_id", "")),
                dataset="company_documents", as_of=snapshot["anchor_at"], doc_id=doc_id,
            )
            if (permission is None
                    or permission.get("source_doc_revision") != latest.get("revision")
                    or permission.get("source_doc_payload_sha256") != latest.get("payload_sha256")):
                return None
            return latest

        sources: dict[str, dict[str, Any]] = {}
        events: dict[str, dict[str, Any]] = {}
        relations: dict[str, dict[str, Any]] = {}
        bars: dict[str, dict[str, Any]] = {}
        resolved_refs = 0
        unresolved_refs = 0
        for ref in refs:
            payload = _record_for_ref(self.store, ref, not_after=snapshot_anchor)
            if payload is None:
                unresolved_refs += 1
                continue
            resolved_refs += 1
            kind = ref.get("record_type")
            if kind == "source_document":
                sources[payload["doc_id"]] = payload
            elif kind == "event":
                events[payload["event_id"]] = payload
                for evidence in payload.get("evidence_refs", []):
                    if isinstance(evidence, dict):
                        doc = source_asof(str(evidence.get("doc_id", "")), expected_content_sha256=evidence.get("content_sha256"))
                        if doc:
                            sources[doc["record_id"]] = doc["payload"]
            elif kind == "relation":
                relations[payload["relation_id"]] = payload
                for evidence in payload.get("evidence_refs", []):
                    if isinstance(evidence, dict):
                        doc = source_asof(str(evidence.get("doc_id", "")), expected_content_sha256=evidence.get("content_sha256"))
                        if doc:
                            sources[doc["record_id"]] = doc["payload"]
            elif kind == "bar":
                bars[payload["bar_id"]] = payload
            elif kind == "retrieval_run":
                for item in payload.get("semantic_candidates", []):
                    if isinstance(item, dict) and isinstance(item.get("source_doc_id"), str):
                        doc = source_asof(item["source_doc_id"], expected_content_sha256=item.get("content_sha256"))
                        if doc:
                            sources[doc["record_id"]] = doc["payload"]
        label_id = sha256_json({"snapshot_id": case_id, "target_version": snapshot["target_version"]})
        stored_labels = list(self.store.iter_records("label_event", record_id=label_id))
        if not stored_labels:
            return None
        label_payloads = [item["payload"] for item in stored_labels]
        label = max(label_payloads, key=lambda item: int(item.get("revision", 0)))
        # Include only reviewable evidence explicitly connected to this stock.
        return {
            "forecast_snapshot": snapshot,
            "forecast_snapshot_recorded_at": stored_snapshot.get("created_at"),
            "input_ref_total": len(refs),
            "input_ref_resolved": resolved_refs,
            "input_ref_unresolved": unresolved_refs,
            "label_event": label,
            # Keep the append-only ledger timestamp beside each payload; a
            # later correction must not be backdated into an earlier query.
            "label_event_versions": stored_labels,
            "source_documents": list(sources.values()),
            "event_records": list(events.values()),
            "relation_records": list(relations.values()),
            "bar_records": list(bars.values()),
        }


class PersistentSemanticCaseIndex:
    """Map PIT-filtered RAG document hits onto matured, previously saved cases."""

    def __init__(self, vector_index, store: KnowledgeGraphStore, case_loader: StoredCaseLoader):
        self.vector_index = vector_index
        self.store = store
        self.case_loader = case_loader
        self.version = getattr(vector_index, "version", "unavailable")

    def verified_entity_scope(self, instrument_id: str, anchor_at: str, semantic_scope: str) -> set[str]:
        return set(self.verified_entity_scope_details(instrument_id, anchor_at, semantic_scope))

    def verified_entity_scope_details(self, instrument_id: str, anchor_at: str, semantic_scope: str) -> dict[str, list[dict[str, Any]]]:
        """Return only entities linked to the target by reviewed PIT relations.

        Caller-supplied entity IDs are never trusted to widen the search scope.
        Cross-instrument retrieval is possible only through an independently
        reviewed relation that was already recorded and licensed by the anchor.
        The relation revision and exact source hashes are returned for audit.
        """
        details: dict[str, list[dict[str, Any]]] = {instrument_id: []}
        if semantic_scope != "shared_entity":
            return details
        try:
            anchor = _parse_time(anchor_at, "semantic_scope_anchor")
        except ValueError:
            return details
        latest_documents: dict[str, dict[str, Any]] = {}
        invalid_document_clocks: set[str] = set()
        for row in self.store.iter_records("source_document"):
            record_id = row.get("record_id")
            if not isinstance(record_id, str):
                continue
            try:
                created_at = _parse_time(row.get("created_at"), "source_record_created_at")
            except ValueError:
                invalid_document_clocks.add(record_id)
                continue
            if created_at > anchor:
                continue
            current = latest_documents.get(row["record_id"])
            if current is None or int(current.get("revision", 0)) < int(row.get("revision", 0)):
                latest_documents[record_id] = row
        for record_id in invalid_document_clocks:
            latest_documents.pop(record_id, None)
        latest_relations: dict[str, dict[str, Any]] = {}
        invalid_relation_clocks: set[str] = set()
        for row in self.store.iter_records("relation"):
            record_id = row.get("record_id")
            if not isinstance(record_id, str):
                continue
            try:
                recorded_at = _parse_time(row.get("created_at"), "relation_record_created_at")
            except ValueError:
                invalid_relation_clocks.add(record_id)
                continue
            if recorded_at > anchor:
                continue
            current = latest_relations.get(row["record_id"])
            if current is None or int(current.get("revision", 0)) < int(row.get("revision", 0)):
                latest_relations[record_id] = row
        for record_id in invalid_relation_clocks:
            latest_relations.pop(record_id, None)
        for row in latest_relations.values():
            row_available, _ = KnowledgeGraphStore.record_pit_availability(row, anchor_at)
            if not row_available:
                continue
            relation = row.get("payload")
            if not isinstance(relation, dict) or relation.get("review_status") != "reviewed":
                continue
            if not pit_availability("relation", relation, anchor_at)[0]:
                continue
            endpoints = {relation.get("subject_id"), relation.get("object_id")}
            if instrument_id not in endpoints:
                continue
            refs = relation.get("evidence_refs", [])
            valid_source_refs = []
            for ref in refs:
                if not isinstance(ref, dict):
                    continue
                source_row = latest_documents.get(ref.get("doc_id"))
                if not isinstance(source_row, dict) or source_row.get("payload_sha256") is None:
                    continue
                source_available, _ = KnowledgeGraphStore.record_pit_availability(source_row, anchor_at)
                if not source_available:
                    continue
                source = source_row.get("payload")
                if not isinstance(source, dict) or source.get("content_sha256") != ref.get("content_sha256"):
                    continue
                if document_eligibility(source, anchor_at, "research")[0]:
                    permission = resolve_source_permission(
                        self.store, str(source.get("source_id", "")),
                        dataset="company_documents", as_of=anchor_at,
                        doc_id=str(source_row.get("record_id", "")),
                    )
                    if (permission is None
                            or permission.get("source_doc_revision") != source_row.get("revision")
                            or permission.get("source_doc_payload_sha256") != source_row.get("payload_sha256")):
                        continue
                    valid_source_refs.append({"doc_id": ref.get("doc_id"), "content_sha256": ref.get("content_sha256")})
            if valid_source_refs:
                for endpoint in endpoints:
                    if not isinstance(endpoint, str) or not endpoint or endpoint == instrument_id:
                        continue
                    details.setdefault(endpoint, []).append({
                        "shared_entity_id": endpoint,
                        "relation_id": relation.get("relation_id"),
                        "relation_revision": row.get("revision"),
                        "relation_payload_sha256": row.get("payload_sha256"),
                        "source_refs": sorted(valid_source_refs, key=lambda item: (str(item.get("doc_id")), str(item.get("content_sha256")))),
                    })
        for entity_id in details:
            details[entity_id].sort(key=lambda item: (str(item.get("relation_id")), int(item.get("relation_revision", 0))))
        return details

    def search(self, query: Any, *, limit: int, filters: dict[str, Any]):
        target = filters.get("instrument_id")
        semantic_scope = filters.get("semantic_scope", "same_instrument")
        if not isinstance(target, str) or not target or semantic_scope not in {"same_instrument", "shared_entity"}:
            return SearchRows([], status="unavailable", diagnostics={"reason": "semantic_scope_or_target_invalid"})
        scope_details = self.verified_entity_scope_details(target, filters["before_anchor"], semantic_scope)
        verified_scope = set(scope_details)
        if isinstance(query, dict):
            text = query.get("text")
            requested_ids = query.get("entity_ids")
            if requested_ids is not None and (not isinstance(requested_ids, list) or any(not isinstance(item, str) or not item for item in requested_ids)):
                return SearchRows([], status="unavailable", diagnostics={"reason": "semantic_entity_filter_invalid"})
            entity_ids = sorted(verified_scope if requested_ids is None else verified_scope.intersection(requested_ids))
        else:
            text = query
            entity_ids = sorted(verified_scope)
        if target not in entity_ids:
            entity_ids.append(target)
        result = self.vector_index.search(text, anchor_at=filters["before_anchor"], limit=min(100, max(limit * 4, limit)), entity_ids=entity_ids)
        vector_status = result.get("status") if isinstance(result, dict) else "unavailable"
        if vector_status not in {"complete", "partial", "unavailable"}:
            vector_status = "unavailable"
        vector_diagnostics = {
            "reason": result.get("reason") if isinstance(result, dict) else "vector_result_invalid",
            "denominator_scope": result.get("denominator_scope", "unknown") if isinstance(result, dict) else "unknown",
            "vector_requested": result.get("requested", 0) if isinstance(result, dict) else 0,
            "vector_available": result.get("available", 0) if isinstance(result, dict) else 0,
            "vector_displayed": result.get("displayed", 0) if isinstance(result, dict) else 0,
            "vector_excluded": result.get("excluded", {}) if isinstance(result, dict) else {},
            "vector_index_version": result.get("index_version", self.version) if isinstance(result, dict) else self.version,
            "vector_corpus_sha256": result.get("corpus_sha256") if isinstance(result, dict) else None,
        }
        if vector_status == "unavailable":
            return SearchRows([], status="unavailable", diagnostics=vector_diagnostics)
        try:
            query_anchor = _parse_time(filters["before_anchor"], "semantic_case_query_anchor")
        except (KeyError, TypeError, ValueError):
            return SearchRows([], status="unavailable", diagnostics={"reason": "semantic_case_query_anchor_invalid"})
        scores_by_doc_content: dict[tuple[str, str], float] = {}
        evidence_by_doc_content: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for hit in result.get("hits", []):
            if isinstance(hit, dict) and isinstance(hit.get("doc_id"), str):
                score = hit.get("score")
                doc_id, content_hash = hit.get("doc_id"), hit.get("content_sha256")
                if (isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score))
                        or not isinstance(doc_id, str) or not doc_id or not _is_sha256(content_hash)
                        or not isinstance(hit.get("source_id"), str) or not hit["source_id"]
                        or not _is_sha256(hit.get("point_id"))
                        or not isinstance(hit.get("indexed_at"), str)
                        or not _is_sha256(hit.get("text_sha256"))
                        or not _is_sha256(hit.get("point_sha256"))
                        or not _is_sha256(hit.get("point_basis_id"))
                        or not _is_sha256(hit.get("source_payload_sha256"))
                        or isinstance(hit.get("char_start"), bool) or not isinstance(hit.get("char_start"), int)
                        or isinstance(hit.get("char_end"), bool) or not isinstance(hit.get("char_end"), int)
                        or hit.get("char_start", -1) < 0 or hit.get("char_end", 0) <= hit.get("char_start", 0)
                        or isinstance(hit.get("chunk_index"), bool) or not isinstance(hit.get("chunk_index"), int)
                        or hit.get("chunk_index", -1) < 0
                        or not isinstance(hit.get("namespace"), str) or not hit["namespace"]
                        or not isinstance(hit.get("embedding_model_version"), str) or not hit["embedding_model_version"]
                        or not _is_sha256(hit.get("embedding_model_sha256"))
                        or not isinstance(hit.get("index_version"), str) or not hit["index_version"]
                        or not isinstance(hit.get("display_allowed"), bool)
                        or (hit.get("display_allowed") is False and any(hit.get(field) is not None for field in ("source_uri", "title", "text")))):
                    continue
                try:
                    indexed_at = _parse_time(hit["indexed_at"], "semantic_vector_indexed_at")
                except (TypeError, ValueError):
                    continue
                if indexed_at > query_anchor:
                    continue
                evidence_key = (doc_id, content_hash)
                scores_by_doc_content[evidence_key] = max(float(score), scores_by_doc_content.get(evidence_key, float("-inf")))
                evidence_by_doc_content.setdefault(evidence_key, []).append({
                    "point_id": hit.get("point_id"), "doc_id": doc_id,
                    "source_id": hit.get("source_id"), "source_uri": hit.get("source_uri"),
                    "title": hit.get("title"), "text": hit.get("text"),
                    "display_allowed": hit.get("display_allowed") is True,
                    "content_sha256": hit.get("content_sha256"), "text_sha256": hit.get("text_sha256"),
                    "source_payload_sha256": hit.get("source_payload_sha256"),
                    "point_sha256": hit.get("point_sha256"), "point_basis_id": hit.get("point_basis_id"),
                    "chunk_index": hit.get("chunk_index"), "char_start": hit.get("char_start"),
                    "char_end": hit.get("char_end"), "namespace": hit.get("namespace"),
                    "indexed_at": hit.get("indexed_at"),
                    "embedding_model_version": hit.get("embedding_model_version"),
                    "embedding_model_sha256": hit.get("embedding_model_sha256"),
                    "index_version": hit.get("index_version"), "score": float(score),
                    **{field: hit[field] for field in PDF_PAGE_CITATION_FIELDS if field in hit},
                })
        output = []
        counts = Counter()
        excluded: Counter[str] = Counter()
        for stored in self.store.iter_records("forecast_snapshot"):
            snapshot = stored["payload"]
            snapshot_instrument = snapshot.get("instrument_id")
            if semantic_scope != "shared_entity" and snapshot_instrument != target:
                continue
            try:
                created = _parse_time(stored.get("created_at"), "snapshot_ledger_created_at")
                cutoff = _parse_time(filters["before_anchor"], "before_anchor")
            except ValueError:
                # A row without a trustworthy ledger clock cannot be placed
                # into this historical query or its denominator.
                continue
            if created > cutoff:
                continue
            counts["snapshots_asof"] += 1
            try:
                case = self.case_loader(snapshot["snapshot_id"])
            except Exception as exc:
                excluded[f"case_load_failed:{type(exc).__name__}"] += 1
                continue
            if not isinstance(case, dict):
                excluded["case_not_available"] += 1
                continue
            case_ok, case_reason = _eligible_case(case, filters["before_anchor"], None if semantic_scope == "shared_entity" else target)
            if not case_ok:
                excluded[f"case_{case_reason}"] += 1
                continue
            counts["case_eligible"] += 1
            reviewed_doc_keys: set[tuple[str, str]] = set()
            matched_shared_entity_ids: set[str] = set()
            matched_case_relation_ids: set[str] = set()
            documents = {item.get("doc_id"): item for item in case.get("source_documents", []) if isinstance(item, dict)}
            if semantic_scope == "shared_entity" and snapshot_instrument != target:
                # Cross-stock cases must meet a target-linked, PIT-reviewed
                # entity through their own PIT-reviewed relation and the exact
                # source-content hash. A shared embedding hit alone is not enough.
                shared_ids = verified_scope - {target}
                for relation in case.get("relation_records", []):
                    if not isinstance(relation, dict) or relation.get("review_status") != "reviewed":
                        continue
                    if not pit_availability("relation", relation, snapshot["anchor_at"])[0]:
                        continue
                    endpoints = {relation.get("subject_id"), relation.get("object_id")}
                    if snapshot_instrument not in endpoints or not (endpoints & shared_ids):
                        continue
                    for ref in relation.get("evidence_refs", []):
                        if not isinstance(ref, dict):
                            continue
                        doc_id = ref.get("doc_id")
                        document = documents.get(doc_id)
                        evidence_key = (doc_id, ref.get("content_sha256"))
                        if (evidence_key in scores_by_doc_content and isinstance(document, dict)
                                and document.get("content_sha256") == ref.get("content_sha256")
                                and any(row.get("source_id") == document.get("source_id") for row in evidence_by_doc_content.get(evidence_key, []))
                                and document_eligibility(document, snapshot["anchor_at"], "research")[0]):
                            reviewed_doc_keys.add(evidence_key)
                            matched_shared_entity_ids.update(endpoints & shared_ids)
                            if isinstance(relation.get("relation_id"), str):
                                matched_case_relation_ids.add(relation["relation_id"])
            else:
                for event in case.get("event_records", []):
                    if not isinstance(event, dict) or event.get("review_status") != "reviewed":
                        continue
                    if not pit_availability("event", event, snapshot["anchor_at"])[0]:
                        continue
                    for ref in event.get("evidence_refs", []):
                        if not isinstance(ref, dict):
                            continue
                        doc_id = ref.get("doc_id")
                        document = documents.get(doc_id)
                        evidence_key = (doc_id, ref.get("content_sha256"))
                        if (evidence_key in scores_by_doc_content and isinstance(document, dict)
                                and document.get("content_sha256") == ref.get("content_sha256")
                                and any(row.get("source_id") == document.get("source_id") for row in evidence_by_doc_content.get(evidence_key, []))
                                and document_eligibility(document, snapshot["anchor_at"], "research")[0]):
                            reviewed_doc_keys.add(evidence_key)
                # Reviewed relation records are valid same-instrument semantic
                # evidence too; event-only cases remain supported.
                for relation in case.get("relation_records", []):
                    if not isinstance(relation, dict) or relation.get("review_status") != "reviewed":
                        continue
                    if not pit_availability("relation", relation, snapshot["anchor_at"])[0]:
                        continue
                    if snapshot_instrument not in {relation.get("subject_id"), relation.get("object_id")}:
                        continue
                    for ref in relation.get("evidence_refs", []):
                        if not isinstance(ref, dict):
                            continue
                        doc_id = ref.get("doc_id")
                        document = documents.get(doc_id)
                        evidence_key = (doc_id, ref.get("content_sha256"))
                        if (evidence_key in scores_by_doc_content and isinstance(document, dict)
                                and document.get("content_sha256") == ref.get("content_sha256")
                                and any(row.get("source_id") == document.get("source_id") for row in evidence_by_doc_content.get(evidence_key, []))
                                and document_eligibility(document, snapshot["anchor_at"], "research")[0]):
                            reviewed_doc_keys.add(evidence_key)
            if reviewed_doc_keys:
                matched_docs = sorted({doc_id for doc_id, _ in reviewed_doc_keys})
                semantic_evidence_hits = []
                for evidence_key in sorted(reviewed_doc_keys):
                    doc_id, content_hash = evidence_key
                    source_document = documents.get(doc_id, {})
                    point_rows = evidence_by_doc_content.get(evidence_key, [])
                    if not point_rows:
                        continue
                    best_point = max(point_rows, key=lambda row: (row["score"], str(row.get("point_id", ""))))
                    display_allowed = (
                        best_point.get("display_allowed") is True
                        and document_eligibility(source_document, filters["before_anchor"], "display")[0]
                    )
                    semantic_evidence_hits.append({
                        **best_point,
                        "source_uri": source_document.get("source_uri") if display_allowed else None,
                        "title": source_document.get("title") if display_allowed else None,
                        "published_at": source_document.get("published_at"),
                        "first_seen_at": source_document.get("first_seen_at"),
                        "text": best_point.get("text") if display_allowed else None,
                        "display_allowed": display_allowed,
                        "content_sha256": content_hash,
                    })
                hit = {
                    "case_id": snapshot["snapshot_id"],
                    "score": max(scores_by_doc_content[key] for key in reviewed_doc_keys),
                    "matched_doc_ids": matched_docs,
                    "semantic_evidence_hits": sorted(semantic_evidence_hits,
                        key=lambda row: (-row["score"], str(row.get("doc_id")), str(row.get("point_id")))),
                }
                if semantic_scope == "shared_entity" and snapshot_instrument != target:
                    hit["verified_shared_entity_ids"] = sorted(matched_shared_entity_ids)
                    hit["case_relation_ids"] = sorted(matched_case_relation_ids)
                    hit["target_relation_refs"] = [
                        ref for entity_id in sorted(matched_shared_entity_ids)
                        for ref in scope_details.get(entity_id, [])
                    ]
                output.append(hit)
                counts["case_candidates"] += 1
            else:
                excluded["case_event_relation_evidence_not_matched"] += 1
        ranked = sorted(output, key=lambda item: (-item["score"], item["case_id"]))
        diagnostics = {
            **vector_diagnostics, **dict(counts), "case_excluded": dict(sorted(excluded.items())),
            "case_candidates_before_limit": len(ranked), "displayed": min(limit, len(ranked)),
        }
        return SearchRows(ranked[:limit], status=vector_status, diagnostics=diagnostics)


def _shape_vector(bars: list[dict[str, Any]]) -> list[float] | None:
    if not bars:
        return None
    volumes = [float(item["volume"]) for item in bars if item.get("volume") is not None]
    if len(volumes) != len(bars) or any(value <= 0 for value in volumes):
        return None
    output: list[float] = []
    prior_close = None
    for item in bars:
        prices = [item.get(key) for key in ("open", "high", "low", "close")]
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) <= 0 for value in prices):
            return None
        close = float(item["close"])
        base = float(item.get("pre_close") or prior_close or item["open"])
        if base <= 0:
            return None
        output.extend((float(value) / base - 1.0 for value in prices))
        volume_ratio = float(item["volume"]) / max(1.0, sum(volumes) / len(volumes))
        output.append(math.log(volume_ratio))
        prior_close = close
    return output


class StoredPriceShapeIndex:
    """Deterministic OHLCV shape scan; scores use only pre-anchor input bars."""

    def __init__(
        self, store: KnowledgeGraphStore, case_loader: StoredCaseLoader,
        calendar_resolver: Callable[..., tuple[list[str] | None, dict[str, Any] | None, str | None]] | None = None,
    ):
        self.store = store
        self.case_loader = case_loader
        self.calendar_resolver = calendar_resolver
        self.version = "ohlcv-shape-exact-v4"

    def _contiguous_daily_sessions(
        self, bars: list[dict[str, Any]], *, cutoff: datetime,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Require a complete point-in-time exchange calendar for the bar span."""
        if self.calendar_resolver is None:
            return None, "trusted_market_calendar_resolver_missing"
        if not bars:
            return None, "shape_daily_window_empty"
        exchanges = {bar.get("exchange") for bar in bars}
        if len(exchanges) != 1 or not isinstance(next(iter(exchanges)), str) or not next(iter(exchanges)):
            return None, "shape_daily_window_exchange_mismatch"
        exchange = next(iter(exchanges))
        try:
            start_day = date.fromisoformat(bars[0]["trade_date"])
            end_day = date.fromisoformat(bars[-1]["trade_date"])
            sessions, calendar_ref, reason = self.calendar_resolver(
                exchange=exchange, start_day=start_day, end_day=end_day, as_of=cutoff.isoformat(),
            )
        except Exception as exc:
            return None, f"trusted_market_calendar_resolution_failed:{type(exc).__name__}"
        if not isinstance(sessions, list) or not isinstance(calendar_ref, dict):
            return None, reason or "trusted_market_calendar_missing_or_incomplete"
        if (calendar_ref.get("exchange") != exchange
                or calendar_ref.get("start_date") != start_day.isoformat()
                or calendar_ref.get("end_date") != end_day.isoformat()):
            return None, "trusted_market_calendar_reference_scope_mismatch"
        expected = [day for day in sessions if isinstance(day, str) and start_day.isoformat() <= day <= end_day.isoformat()]
        actual = [bar.get("trade_date") for bar in bars]
        if not expected or expected != sorted(set(expected)):
            return None, "trusted_market_calendar_sessions_invalid"
        if actual != expected:
            missing = sorted(set(expected) - set(actual))
            unexpected = sorted(set(actual) - set(expected))
            return {
                "market_calendar_ref": calendar_ref,
                "expected_open_sessions": len(expected),
                "observed_valid_bars": len(actual),
                "missing_open_sessions": missing,
                "unexpected_bar_dates": unexpected,
            }, "shape_daily_window_not_contiguous"
        return {
            "market_calendar_ref": calendar_ref,
            "expected_open_sessions": len(expected),
            "observed_valid_bars": len(actual),
            "missing_open_sessions": [],
            "unexpected_bar_dates": [],
        }, None

    def _verified_bars(
        self, requested_bars: list, *, instrument_id: str, cutoff: datetime,
        frequency: str, price_basis: str,
    ) -> tuple[list[dict[str, Any]], Counter[str]]:
        bars = []
        excluded: Counter[str] = Counter()
        seen_ids: set[str] = set()
        seen_days: set[str] = set()
        permissions: dict[tuple[str, str], dict[str, Any] | None] = {}
        anchor_at = cutoff.isoformat()
        dataset = "daily_ohlcv"
        for item in requested_bars:
            try:
                bar = validate_record("bar", item)
            except (ContractError, TypeError, ValueError):
                excluded["bar_contract_invalid"] += 1
                continue
            metadata = bar.get("metadata") if isinstance(bar.get("metadata"), dict) else {}
            if (metadata.get("instrument_id") != instrument_id or bar["frequency"] != frequency
                    or bar["price_basis"] != price_basis or bar["quality_status"] != "valid"
                    or bar["trade_status"] != "traded"):
                excluded["bar_scope_mismatch"] += 1
                continue
            available, reason = pit_availability("bar", bar, anchor_at)
            if not available:
                excluded[f"bar_{reason}"] += 1
                continue
            if bar["bar_id"] in seen_ids or (frequency == "1d" and bar["trade_date"] in seen_days):
                excluded["bar_duplicate_slot"] += 1
                continue
            stored = _record_for_ref(self.store, {
                "record_type": "bar", "record_id": bar["bar_id"],
                "revision": bar["revision"], "payload_sha256": sha256_json(bar),
            }, not_after=cutoff)
            if stored is None:
                excluded["bar_ledger_unverified_asof"] += 1
                continue
            permission_ref = metadata.get("source_permission_ref")
            doc_id = permission_ref.get("source_doc_id") if isinstance(permission_ref, dict) else None
            source_id = bar.get("source_id")
            if (not isinstance(source_id, str) or not source_id or not isinstance(doc_id, str) or not doc_id
                    or permission_ref.get("dataset") != dataset):
                excluded["bar_source_permission_unverified"] += 1
                continue
            key = (source_id, doc_id)
            if key not in permissions:
                permissions[key] = resolve_source_permission(
                    self.store, key[0], dataset=dataset, as_of=anchor_at, doc_id=doc_id,
                )
            permission = permissions[key]
            if permission is None or permission_ref.get("source_doc_payload_sha256") != permission["source_doc_payload_sha256"]:
                excluded["bar_source_permission_unverified"] += 1
                continue
            seen_ids.add(bar["bar_id"])
            seen_days.add(bar["trade_date"])
            bars.append(stored)
        bars.sort(key=lambda bar: (bar["trade_date"], bar["collected_at"], bar["bar_id"]))
        return bars, excluded

    def search(self, query: Any, *, limit: int, filters: dict[str, Any]):
        if not isinstance(query, dict) or not isinstance(query.get("bars"), list):
            return SearchRows([], status="unavailable", diagnostics={"reason": "shape_query_invalid", "requested_bars": 0})
        frequency = query.get("frequency")
        price_basis = query.get("price_basis")
        requested_bars = query["bars"]
        if frequency not in {"1d", "5m", "15m", "30m", "60m"} or price_basis not in {"raw", "qfq", "hfq"} or len(requested_bars) < 3:
            return SearchRows([], status="unavailable", diagnostics={
                "reason": "shape_query_contract_invalid", "requested_bars": len(requested_bars),
                "frequency": frequency, "price_basis": price_basis,
            })
        instrument_id = filters.get("instrument_id")
        try:
            cutoff = _parse_time(filters.get("before_anchor"), "shape_query_anchor")
        except (ContractError, TypeError, ValueError):
            cutoff = None
        if not isinstance(cutoff, datetime) or not isinstance(instrument_id, str) or not instrument_id:
            return SearchRows([], status="unavailable", diagnostics={
                "reason": "shape_query_scope_invalid", "requested_bars": len(requested_bars),
            })
        if (frequency != filters.get("shape_frequency", frequency)
                or price_basis != filters.get("shape_price_basis", price_basis)):
            return SearchRows([], status="unavailable", diagnostics={
                "reason": "shape_query_policy_mismatch", "requested_bars": len(requested_bars),
            })
        if frequency != "1d":
            return SearchRows([], status="unavailable", diagnostics={
                "reason": "shape_intraday_provenance_not_supported", "requested_bars": len(requested_bars),
            })
        current_bars, query_excluded = self._verified_bars(
            requested_bars, instrument_id=instrument_id, cutoff=cutoff,
            frequency=frequency, price_basis=price_basis,
        )
        if query_excluded:
            return SearchRows([], status="unavailable", diagnostics={
                "reason": "shape_query_bars_unverified", "requested_bars": len(requested_bars),
                "valid_query_bars": len(current_bars), "query_excluded": dict(sorted(query_excluded.items())),
            })
        window_bars = query.get("window_bars", len(current_bars))
        if isinstance(window_bars, bool) or not isinstance(window_bars, int) or window_bars < 3:
            return SearchRows([], status="unavailable", diagnostics={
                "reason": "shape_window_bars_invalid", "requested_bars": len(requested_bars),
                "valid_query_bars": len(current_bars),
            })
        window_size = min(len(current_bars), window_bars)
        minimum_bars = filters.get("minimum_shape_bars", 3)
        if isinstance(minimum_bars, bool) or not isinstance(minimum_bars, int) or minimum_bars < 3:
            return SearchRows([], status="unavailable", diagnostics={
                "reason": "shape_minimum_bars_invalid", "requested_bars": len(requested_bars),
            })
        if window_size < minimum_bars:
            return SearchRows([], status="unavailable", diagnostics={
                "reason": "shape_query_has_insufficient_valid_bars", "requested_bars": len(requested_bars),
                "valid_query_bars": len(current_bars), "required_bars": minimum_bars,
            })
        query_window = current_bars[-window_size:]
        query_calendar, query_calendar_error = self._contiguous_daily_sessions(query_window, cutoff=cutoff)
        if query_calendar_error:
            return SearchRows([], status="unavailable", diagnostics={
                "reason": query_calendar_error, "requested_bars": len(requested_bars),
                "valid_query_bars": len(current_bars), "window_bars": window_size,
                "calendar_diagnostics": query_calendar,
            })
        query_vector = _shape_vector(query_window)
        if query_vector is None:
            return SearchRows([], status="unavailable", diagnostics={
                "reason": "shape_query_vector_invalid", "requested_bars": len(requested_bars),
                "valid_query_bars": len(current_bars), "window_bars": window_size,
            })
        # Relative industry context is an independent diagnostic channel. It
        # never changes the established OHLCV score or candidate order.
        query_relative: dict[str, Any] = {
            "status": "unknown", "reason": "pit_industry_context_not_resolved",
            "method_version": INDUSTRY_CONTEXT_VERSION,
            "requested_sessions": window_size, "available_sessions": 0,
            "requested_return_points": max(0, window_size - 1), "available_return_points": 0,
        }
        query_relative_sequence: dict[str, Any] | None = None
        try:
            query_mapping = resolve_pit_industry_benchmark(
                self.store, instrument_id=instrument_id, anchor_at=cutoff.isoformat(),
            )
            query_relative["mapping_status"] = query_mapping.get("status", "unknown")
            query_relative["mapping_reason"] = query_mapping.get("reason")
            if query_mapping.get("status") == "available":
                query_benchmark = load_pit_daily_benchmark_bars(
                    self.store, mapping=query_mapping, stock_bars=query_window,
                    anchor_at=cutoff.isoformat(), price_basis=price_basis,
                )
                query_relative.update({
                    "mapping_refs": query_mapping.get("mapping_refs", []),
                    "mapping_sha256": query_mapping.get("mapping_sha256"),
                    "benchmark_bar_refs": query_benchmark.get("bar_refs", []),
                    "benchmark_bar_refs_sha256": query_benchmark.get("bar_refs_sha256"),
                    "requested_sessions": query_benchmark.get("requested_sessions", window_size),
                    "available_sessions": query_benchmark.get("available_sessions", 0),
                    "bar_status": query_benchmark.get("status", "unknown"),
                    "bar_reason": query_benchmark.get("reason"),
                    "bar_exclusions": query_benchmark.get("exclusions", {}),
                })
                if query_benchmark.get("status") == "available":
                    query_relative_sequence = compute_relative_log_excess_sequence(
                        query_window, query_benchmark["bars"],
                        stock_instrument_id=instrument_id,
                        benchmark_instrument_id=query_mapping["benchmark_instrument_id"],
                        expected_price_basis=price_basis,
                    )
                    query_relative.update({
                        "status": query_relative_sequence.get("status", "unknown"),
                        "reason": query_relative_sequence.get("reason"),
                        "available_return_points": query_relative_sequence.get("return_count", 0),
                        "query_sequence_sha256": query_relative_sequence.get("sequence_sha256"),
                        "industry_entity_id": query_mapping.get("industry_entity_id"),
                        "benchmark_instrument_id": query_mapping.get("benchmark_instrument_id"),
                    })
                else:
                    query_relative["reason"] = query_benchmark.get("reason", "industry_benchmark_bars_unavailable")
            else:
                query_relative["reason"] = query_mapping.get("reason", "pit_industry_mapping_unknown")
        except Exception as exc:
            query_relative["reason"] = f"relative_industry_context_failed:{type(exc).__name__}"
        output = []
        counts = Counter()
        excluded: Counter[str] = Counter()
        case_bar_failures: Counter[str] = Counter()
        relative_case_status: Counter[str] = Counter()
        relative_case_reasons: Counter[str] = Counter()
        for stored in self.store.iter_records("forecast_snapshot"):
            snapshot = stored["payload"]
            if not isinstance(snapshot, dict) or snapshot.get("instrument_id") != instrument_id:
                continue
            try:
                created = _parse_time(stored.get("created_at"), "snapshot_ledger_created_at")
            except (TypeError, ValueError):
                # An unplaceable snapshot is not counted in an as-of query.
                continue
            if created > cutoff:
                continue
            counts["snapshots_asof"] += 1
            snapshot_ok, snapshot_reason = KnowledgeGraphStore.record_pit_availability(stored, cutoff.isoformat())
            if not snapshot_ok:
                excluded[f"case_snapshot_{snapshot_reason}"] += 1
                continue
            try:
                case = self.case_loader(snapshot["snapshot_id"])
            except Exception as exc:
                excluded[f"case_load_failed:{type(exc).__name__}"] += 1
                continue
            if not isinstance(case, dict):
                excluded["case_not_available"] += 1
                continue
            case_ok, case_reason = _eligible_case(case, filters["before_anchor"], filters["instrument_id"])
            if not case_ok:
                excluded[f"case_{case_reason}"] += 1
                continue
            counts["case_eligible"] += 1
            case_bars = case.get("bar_records")
            if not isinstance(case_bars, list):
                excluded["case_bar_evidence_missing"] += 1
                continue
            comparable_bars = [
                bar for bar in case_bars if isinstance(bar, dict)
                and bar.get("frequency") == frequency and bar.get("price_basis") == price_basis
            ]
            candidates, case_bar_excluded = self._verified_bars(
                comparable_bars, instrument_id=instrument_id,
                cutoff=_parse_time(snapshot["anchor_at"], "shape_case_anchor"),
                frequency=frequency, price_basis=price_basis,
            )
            if case_bar_excluded:
                excluded["case_shape_bars_unverified"] += 1
                case_bar_failures.update(case_bar_excluded)
                continue
            if len(candidates) < window_size:
                excluded["case_shape_history_insufficient"] += 1
                continue
            case_window = candidates[-window_size:]
            case_calendar, case_calendar_error = self._contiguous_daily_sessions(
                case_window, cutoff=_parse_time(snapshot["anchor_at"], "shape_case_anchor"),
            )
            if case_calendar_error:
                excluded[case_calendar_error] += 1
                case_bar_failures[case_calendar_error] += 1
                continue
            historical_vector = _shape_vector(case_window)
            if historical_vector is None or len(historical_vector) != len(query_vector):
                excluded["case_shape_vector_invalid"] += 1
                continue
            squared_error = sum((left - right) ** 2 for left, right in zip(query_vector, historical_vector)) / len(query_vector)
            score = 1.0 / (1.0 + math.sqrt(squared_error))
            relative_case: dict[str, Any] = {
                "status": "unknown", "reason": "query_relative_industry_context_unavailable",
                "method_version": INDUSTRY_CONTEXT_VERSION,
                "requested_return_points": max(0, window_size - 1), "matched_return_points": 0,
            }
            try:
                case_anchor_at = snapshot["anchor_at"]
                if not isinstance(query_relative_sequence, dict) or query_relative_sequence.get("status") != "available":
                    relative_case["reason"] = str(query_relative.get("reason") or "query_relative_industry_context_unavailable")
                else:
                    case_mapping = resolve_pit_industry_benchmark(
                        self.store, instrument_id=instrument_id, anchor_at=case_anchor_at,
                    )
                    if case_mapping.get("status") != "available":
                        relative_case["reason"] = str(case_mapping.get("reason") or "case_pit_industry_mapping_unknown")
                    elif (case_mapping.get("industry_entity_id") != query_relative.get("industry_entity_id")
                          or case_mapping.get("benchmark_instrument_id") != query_relative.get("benchmark_instrument_id")
                          or case_mapping.get("mapping_version") != query_relative.get("method_version")):
                        relative_case["reason"] = "pit_industry_mapping_or_method_mismatch"
                    else:
                        case_benchmark = load_pit_daily_benchmark_bars(
                            self.store, mapping=case_mapping, stock_bars=case_window,
                            anchor_at=case_anchor_at, price_basis=price_basis,
                        )
                        if case_benchmark.get("status") != "available":
                            relative_case["reason"] = str(case_benchmark.get("reason") or "case_industry_benchmark_bars_unavailable")
                        else:
                            case_sequence = compute_relative_log_excess_sequence(
                                case_window, case_benchmark["bars"],
                                stock_instrument_id=instrument_id,
                                benchmark_instrument_id=case_mapping["benchmark_instrument_id"],
                                expected_price_basis=price_basis,
                            )
                            query_values = query_relative_sequence.get("log_excess_returns", [])
                            case_values = case_sequence.get("log_excess_returns", [])
                            if (case_sequence.get("status") != "available"
                                    or len(case_values) != len(query_values)
                                    or not query_values):
                                relative_case["reason"] = str(case_sequence.get("reason") or "relative_return_window_length_mismatch")
                            else:
                                relative_rmse = math.sqrt(sum(
                                    (left - right) ** 2 for left, right in zip(query_values, case_values)
                                ) / len(query_values))
                                relative_case = {
                                    "status": "available", "reason": None,
                                    "method_version": INDUSTRY_CONTEXT_VERSION,
                                    "industry_entity_id": query_relative["industry_entity_id"],
                                    "benchmark_instrument_id": query_relative["benchmark_instrument_id"],
                                    "requested_return_points": len(query_values),
                                    "matched_return_points": len(query_values),
                                    "relative_shape_rmse": relative_rmse,
                                    "query_sequence_sha256": query_relative_sequence["sequence_sha256"],
                                    "case_sequence_sha256": case_sequence["sequence_sha256"],
                                    "query_mapping_sha256": query_relative["mapping_sha256"],
                                    "case_mapping_sha256": case_mapping["mapping_sha256"],
                                    "case_mapping_refs": case_mapping["mapping_refs"],
                                    "case_benchmark_bar_refs": case_benchmark["bar_refs"],
                                    "case_benchmark_bar_refs_sha256": case_benchmark["bar_refs_sha256"],
                                }
            except Exception as exc:
                relative_case["reason"] = f"relative_industry_case_failed:{type(exc).__name__}"
            relative_case_status[relative_case["status"]] += 1
            if relative_case.get("status") != "available":
                relative_case_reasons[str(relative_case.get("reason") or "unspecified")] += 1
            output.append({
                "case_id": snapshot["snapshot_id"], "score": score,
                "market_calendar_ref": case_calendar["market_calendar_ref"],
                "relative_industry": relative_case,
            })
        ranked = sorted(output, key=lambda item: (-item["score"], item["case_id"]))
        diagnostics = {
            "requested_bars": len(requested_bars), "valid_query_bars": len(current_bars),
            "window_bars": window_size, **dict(counts),
            "query_calendar": query_calendar,
            "case_candidates_before_limit": len(ranked), "displayed": min(limit, len(ranked)),
            "case_excluded": dict(sorted(excluded.items())),
            "case_bar_excluded": dict(sorted(case_bar_failures.items())),
            "relative_industry_context": {
                **query_relative,
                "relative_case_candidates": sum(relative_case_status.values()),
                "relative_case_status_counts": dict(sorted(relative_case_status.items())),
                "relative_case_unknown_reasons": dict(sorted(relative_case_reasons.items())),
                "relative_case_rmse_is_diagnostic_only": True,
                "included_in_shape_score": False,
            },
        }
        return SearchRows(ranked[:limit], status="complete", diagnostics=diagnostics)
