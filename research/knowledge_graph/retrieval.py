"""Separate semantic-event and price-shape case retrieval for research.

Backends are injected adapters. Search output is never treated as evidence
until case clocks, matured labels and source-use scope are rechecked locally.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
from typing import Any, Iterable, Protocol

from .contracts import ContractError, _parse_time, document_eligibility, pit_availability, sha256_json


class SearchRows(list):
    """Iterable search hits with explicit backend state and denominator data."""

    def __init__(self, rows=(), *, status: str = "complete", diagnostics: dict[str, Any] | None = None):
        super().__init__(rows)
        if status not in {"complete", "partial", "unavailable"}:
            raise ValueError("invalid_search_rows_status")
        self.status = status
        self.diagnostics = dict(diagnostics or {})


class SemanticIndex(Protocol):
    version: str
    def search(self, query: Any, *, limit: int, filters: dict[str, Any]) -> Iterable[dict[str, Any]]: ...


class ShapeIndex(Protocol):
    version: str
    def search(self, query: Any, *, limit: int, filters: dict[str, Any]) -> Iterable[dict[str, Any]]: ...


@dataclass(frozen=True)
class RetrievalPolicy:
    policy_version: str
    limit_per_channel: int
    rrf_constant: int
    minimum_counterexamples: int
    minimum_controls: int
    minimum_shape_bars: int
    shape_frequency: str
    shape_price_basis: str
    fusion_mode: str
    semantic_scope: str = "same_instrument"

    def validate(self) -> None:
        if not self.policy_version or self.limit_per_channel < 1 or self.rrf_constant < 1:
            raise ValueError("invalid_retrieval_policy")
        if self.minimum_counterexamples < 0 or self.minimum_controls < 0 or self.minimum_shape_bars < 3:
            raise ValueError("invalid_case_quota")
        if self.shape_frequency not in {"1d", "5m", "15m", "30m", "60m"} or self.shape_price_basis not in {"raw", "qfq", "hfq"}:
            raise ValueError("invalid_shape_data_contract")
        if self.fusion_mode not in {"separate", "rrf_candidate"}:
            raise ValueError("invalid_fusion_mode")
        if self.semantic_scope not in {"same_instrument", "shared_entity"}:
            raise ValueError("invalid_semantic_scope")


def _rank_hits(
    hits: Iterable[dict[str, Any]], *, anchor_at: str | None = None,
    require_market_calendar_ref: bool = False,
) -> tuple[list[dict[str, Any]], Counter[str]]:
    output = []
    seen: set[str] = set()
    rejected: Counter[str] = Counter()
    for hit in hits:
        if not isinstance(hit, dict):
            rejected["hit_not_object"] += 1
            continue
        case_id, score = hit.get("case_id"), hit.get("score")
        if not isinstance(case_id, str) or not case_id:
            rejected["missing_case_id"] += 1
            continue
        if require_market_calendar_ref and "market_calendar_ref" not in hit:
            rejected["missing_market_calendar_ref"] += 1
            continue
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score)):
            rejected["invalid_score"] += 1
            continue
        if case_id in seen:
            rejected["duplicate_case_id"] += 1
            continue
        normalized = {"case_id": case_id, "score": float(score), "rank": len(output) + 1}
        if "market_calendar_ref" in hit:
            ref = hit["market_calendar_ref"]
            if (not isinstance(ref, dict) or ref.get("record_type") != "market_calendar"
                    or not _is_sha256(ref.get("record_id")) or not _is_sha256(ref.get("payload_sha256"))
                    or isinstance(ref.get("revision"), bool) or not isinstance(ref.get("revision"), int)
                    or ref["revision"] < 1 or not isinstance(ref.get("source_doc_id"), str)
                    or not ref["source_doc_id"] or isinstance(ref.get("source_doc_revision"), bool)
                    or not isinstance(ref.get("source_doc_revision"), int) or ref["source_doc_revision"] < 1
                    or not _is_sha256(ref.get("source_doc_payload_sha256"))
                    or not isinstance(ref.get("exchange"), str) or not ref["exchange"]
                    or not isinstance(ref.get("start_date"), str) or not isinstance(ref.get("end_date"), str)):
                rejected["invalid_market_calendar_ref"] += 1
                continue
            normalized["market_calendar_ref"] = dict(ref)
        if "relative_industry" in hit:
            context = hit["relative_industry"]
            if (not isinstance(context, dict)
                    or context.get("status") not in {"available", "unknown"}
                    or not isinstance(context.get("method_version"), str) or not context["method_version"]
                    or isinstance(context.get("requested_return_points"), bool)
                    or not isinstance(context.get("requested_return_points"), int)
                    or context["requested_return_points"] < 0
                    or isinstance(context.get("matched_return_points"), bool)
                    or not isinstance(context.get("matched_return_points"), int)
                    or context["matched_return_points"] < 0
                    or context["matched_return_points"] > context["requested_return_points"]):
                rejected["invalid_relative_industry_context"] += 1
                continue
            if context["status"] == "unknown":
                if (set(context) != {"status", "reason", "method_version", "requested_return_points", "matched_return_points"}
                        or not isinstance(context.get("reason"), str) or not context["reason"]):
                    rejected["relative_industry_unknown_reason_missing"] += 1
                    continue
                if any(field in context for field in ("relative_shape_rmse", "query_sequence_sha256", "case_sequence_sha256")):
                    rejected["relative_industry_unknown_contains_metric"] += 1
                    continue
            else:
                def valid_refs(value: Any, *, minimum: int) -> bool:
                    return (isinstance(value, list) and len(value) >= minimum and all(
                        isinstance(ref, dict)
                        and set(ref) == {"record_type", "record_id", "revision", "payload_sha256"}
                        and ref.get("record_type") in {"relation", "entity", "instrument", "bar"}
                        and isinstance(ref.get("record_id"), str) and bool(ref["record_id"])
                        and isinstance(ref.get("revision"), int) and not isinstance(ref.get("revision"), bool)
                        and ref["revision"] >= 1
                        and _is_sha256(ref.get("payload_sha256"))
                        for ref in value
                    ))
                rmse = context.get("relative_shape_rmse")
                requested = context["requested_return_points"]
                matched = context["matched_return_points"]
                mapping_refs = context.get("case_mapping_refs")
                benchmark_refs = context.get("case_benchmark_bar_refs")
                if (set(context) != {
                            "status", "reason", "method_version", "industry_entity_id",
                            "benchmark_instrument_id", "requested_return_points", "matched_return_points",
                            "relative_shape_rmse", "query_sequence_sha256", "case_sequence_sha256",
                            "query_mapping_sha256", "case_mapping_sha256", "case_mapping_refs",
                            "case_benchmark_bar_refs", "case_benchmark_bar_refs_sha256",
                        }
                        or context.get("reason") is not None
                        or requested < 2 or matched != requested
                        or isinstance(rmse, bool) or not isinstance(rmse, (int, float))
                        or not math.isfinite(float(rmse)) or float(rmse) < 0
                        or any(not isinstance(context.get(field), str) or not context[field]
                               for field in ("industry_entity_id", "benchmark_instrument_id"))
                        or any(not _is_sha256(context.get(field)) for field in (
                            "query_sequence_sha256", "case_sequence_sha256",
                            "query_mapping_sha256", "case_mapping_sha256",
                            "case_benchmark_bar_refs_sha256",
                        ))
                        or not valid_refs(mapping_refs, minimum=4)
                        or not valid_refs(benchmark_refs, minimum=3)
                        or sha256_json(mapping_refs) != context.get("case_mapping_sha256")
                        or sha256_json(benchmark_refs) != context.get("case_benchmark_bar_refs_sha256")):
                    rejected["invalid_relative_industry_available_context"] += 1
                    continue
            normalized["relative_industry"] = dict(context)
        if "verified_shared_entity_ids" in hit:
            values = hit["verified_shared_entity_ids"]
            if not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values):
                rejected["invalid_verified_shared_entity_ids"] += 1
                continue
            normalized["verified_shared_entity_ids"] = sorted(set(values))
        if "matched_doc_ids" in hit:
            values = hit["matched_doc_ids"]
            if not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values):
                rejected["invalid_matched_doc_ids"] += 1
                continue
            normalized["matched_doc_ids"] = sorted(set(values))
        if "semantic_evidence_hits" in hit:
            values = hit["semantic_evidence_hits"]
            if not isinstance(values, list) or not values or any(
                not isinstance(value, dict)
                or not _is_sha256(value.get("point_id"))
                or not _is_sha256(value.get("point_sha256"))
                or not _is_sha256(value.get("point_basis_id"))
                or not _is_sha256(value.get("source_payload_sha256"))
                or not _is_sha256(value.get("embedding_model_sha256"))
                or not isinstance(value.get("doc_id"), str) or not value["doc_id"]
                or not isinstance(value.get("source_id"), str) or not value["source_id"]
                or not _is_sha256(value.get("content_sha256"))
                or not _is_sha256(value.get("text_sha256"))
                or isinstance(value.get("char_start"), bool) or not isinstance(value.get("char_start"), int)
                or isinstance(value.get("char_end"), bool) or not isinstance(value.get("char_end"), int)
                or value.get("char_start", -1) < 0 or value.get("char_end", 0) <= value.get("char_start", 0)
                or isinstance(value.get("chunk_index"), bool) or not isinstance(value.get("chunk_index"), int)
                or value.get("chunk_index", -1) < 0
                or not isinstance(value.get("namespace"), str) or not value["namespace"]
                or not isinstance(value.get("indexed_at"), str) or not value["indexed_at"]
                or not isinstance(value.get("embedding_model_version"), str) or not value["embedding_model_version"]
                or not isinstance(value.get("index_version"), str) or not value["index_version"]
                or not isinstance(value.get("display_allowed"), bool)
                or (value.get("display_allowed") is False and any(value.get(field) is not None for field in ("source_uri", "title", "text")))
                or isinstance(value.get("score"), bool)
                or not isinstance(value.get("score"), (int, float))
                or not math.isfinite(float(value["score"]))
                for value in values
            ):
                rejected["invalid_semantic_evidence_hits"] += 1
                continue
            time_invalid = False
            for value in values:
                try:
                    indexed_at = _parse_time(value["indexed_at"], "semantic_evidence_indexed_at")
                    anchor = _parse_time(anchor_at, "semantic_evidence_query_anchor") if anchor_at is not None else None
                except (ContractError, TypeError, ValueError):
                    time_invalid = True
                    break
                if anchor is not None and indexed_at > anchor:
                    time_invalid = True
                    break
            if time_invalid:
                rejected["semantic_evidence_not_available_at_anchor"] += 1
                continue
            normalized["semantic_evidence_hits"] = sorted(
                values, key=lambda value: (-float(value["score"]), value["point_id"])
            )
        if "case_relation_ids" in hit:
            values = hit["case_relation_ids"]
            if not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values):
                rejected["invalid_case_relation_ids"] += 1
                continue
            normalized["case_relation_ids"] = sorted(set(values))
        if "target_relation_refs" in hit:
            refs = hit["target_relation_refs"]
            if not isinstance(refs, list) or any(
                not isinstance(ref, dict)
                or not isinstance(ref.get("shared_entity_id"), str)
                or not isinstance(ref.get("relation_id"), str)
                or isinstance(ref.get("relation_revision"), bool)
                or not isinstance(ref.get("relation_revision"), int)
                or not _is_sha256(ref.get("relation_payload_sha256"))
                or not isinstance(ref.get("source_refs"), list)
                or any(not isinstance(source, dict) or not isinstance(source.get("doc_id"), str) or not _is_sha256(source.get("content_sha256")) for source in ref.get("source_refs", []))
                for ref in refs
            ):
                rejected["invalid_target_relation_refs"] += 1
                continue
            normalized["target_relation_refs"] = sorted(refs, key=lambda ref: (ref["shared_entity_id"], ref["relation_id"], ref["relation_revision"]))
        seen.add(case_id)
        normalized["rank"] = len(output) + 1
        output.append(normalized)
    return output, rejected


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(character in "0123456789abcdef" for character in value)


def _eligible_case(case: dict[str, Any], anchor_at: str, instrument_id: str | None) -> tuple[bool, str]:
    snapshot = case.get("forecast_snapshot")
    if not isinstance(snapshot, dict):
        return False, "missing_snapshot"
    if "input_ref_total" in case:
        total, resolved = case.get("input_ref_total"), case.get("input_ref_resolved")
        if isinstance(total, bool) or not isinstance(total, int) or total < 1:
            return False, "snapshot_input_refs_missing"
        if isinstance(resolved, bool) or not isinstance(resolved, int) or resolved != total:
            return False, "snapshot_input_ref_resolution_incomplete"
    if instrument_id is not None and snapshot.get("instrument_id") != instrument_id:
        return False, "instrument_mismatch"
    ok, reason = pit_availability("forecast_snapshot", snapshot, anchor_at)
    if not ok:
        return False, f"snapshot_{reason}"
    # The snapshot itself must already exist at the query cutoff. Its created_at
    # can legitimately be later than its own forecast anchor.
    from .contracts import _parse_time, ContractError
    try:
        created_at = _parse_time(case.get("forecast_snapshot_recorded_at", snapshot.get("created_at")), "snapshot_recorded_at")
        query_at = _parse_time(anchor_at, "anchor_at")
    except ContractError:
        return False, "invalid_snapshot_clock"
    if created_at > query_at:
        return False, "snapshot_created_after_query"
    label_versions = case.get("label_event_versions")
    if not isinstance(label_versions, list):
        label_versions = [case.get("label_event")]
    eligible_labels = []
    for label_row in label_versions:
        if not isinstance(label_row, dict):
            continue
        if isinstance(label_row.get("payload"), dict):
            try:
                recorded_at = _parse_time(label_row.get("created_at"), "label_record_created_at")
                if recorded_at > _parse_time(anchor_at, "query_anchor"):
                    continue
            except (ContractError, TypeError, ValueError):
                continue
            label = label_row["payload"]
        else:
            # Injected test adapters may supply the immutable payload directly;
            # production-backed adapters should include its ledger timestamp.
            label = label_row
        ok, reason = pit_availability("label_event", label, anchor_at)
        if ok and label.get("status") == "matured":
            eligible_labels.append(label)
    if not eligible_labels:
        return False, "label_not_matured_or_not_available_at_query"
    label = max(eligible_labels, key=lambda item: (item.get("revision", 0), item.get("matured_at", "")))
    case["label_event"] = label
    if label.get("snapshot_id") != snapshot.get("snapshot_id"):
        return False, "label_snapshot_mismatch"
    if label.get("target_version") != snapshot.get("target_version"):
        return False, "target_version_mismatch"
    snapshot_anchor = snapshot.get("anchor_at")
    try:
        case_at = _parse_time(snapshot_anchor, "snapshot_anchor")
        query_at = _parse_time(anchor_at, "anchor_at")
    except ContractError:
        return False, "invalid_case_anchor"
    if case_at >= query_at:
        return False, "case_not_prior_to_query"
    sources = case.get("source_documents", [])
    if not isinstance(sources, list):
        return False, "invalid_source_document_list"
    for source in sources:
        if not isinstance(source, dict):
            return False, "invalid_source_document"
        eligible, reason = document_eligibility(source, snapshot_anchor, "research")
        if not eligible:
            return False, f"source_{reason}"
    return True, "available"


def _semantic_evidence_ok(
    case: dict[str, Any], case_anchor: str, *, instrument_id: str,
    semantic_scope: str, verified_shared_entity_ids: list[str] | None = None,
    verified_case_relation_ids: list[str] | None = None,
    verified_target_relation_refs: list[dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    events = case.get("event_records")
    relations = case.get("relation_records")
    if not isinstance(events, list):
        events = []
    if not isinstance(relations, list):
        relations = []
    snapshot = case.get("forecast_snapshot") if isinstance(case.get("forecast_snapshot"), dict) else {}
    cross_instrument = snapshot.get("instrument_id") != instrument_id
    if cross_instrument and semantic_scope != "shared_entity":
        return False, "semantic_cross_instrument_scope_not_enabled"
    if cross_instrument and not verified_shared_entity_ids:
        return False, "semantic_cross_instrument_verified_scope_missing"
    if cross_instrument and not verified_case_relation_ids:
        return False, "semantic_cross_instrument_relation_refs_missing"
    if cross_instrument:
        target_relation_entities = {
            row.get("shared_entity_id") for row in (verified_target_relation_refs or [])
            if isinstance(row, dict) and isinstance(row.get("shared_entity_id"), str)
        }
        if not target_relation_entities.intersection(verified_shared_entity_ids or []):
            return False, "semantic_cross_instrument_target_relation_provenance_missing"
    if not events and not relations:
        return False, "semantic_event_and_relation_evidence_missing"
    sources = case.get("source_documents", [])
    if not isinstance(sources, list) or not sources:
        return False, "semantic_source_documents_missing"
    docs = {item.get("doc_id"): item for item in sources if isinstance(item, dict)}
    eligible_records = 0
    for record_type, records in (("event", events), ("relation", relations)):
        for record in records:
            if not isinstance(record, dict):
                continue
            metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
            if record.get("review_status", metadata.get("review_status")) != "reviewed":
                continue
            available, _ = pit_availability(record_type, record, case_anchor)
            if not available:
                continue
            if cross_instrument:
                shared = set(verified_shared_entity_ids or [])
                endpoints = {record.get("subject_id"), record.get("object_id")}
                relation_ids = set(verified_case_relation_ids or [])
                if (record_type != "relation" or record.get("relation_id") not in relation_ids
                        or snapshot.get("instrument_id") not in endpoints or not (endpoints & shared)):
                    continue
            valid_source = False
            for ref in record.get("evidence_refs", []):
                if not isinstance(ref, dict):
                    continue
                doc_id = ref.get("doc_id")
                document = docs.get(doc_id)
                if not isinstance(document, dict) or document.get("content_sha256") != ref.get("content_sha256"):
                    continue
                if document_eligibility(document, case_anchor, "research")[0]:
                    valid_source = True
                    break
            if valid_source:
                eligible_records += 1
    return (True, "available") if eligible_records else (False, "no_reviewed_pit_record_with_licensed_source")


def _shape_evidence_ok(case: dict[str, Any], case_anchor: str, policy: RetrievalPolicy) -> tuple[bool, str]:
    bars = case.get("bar_records")
    if not isinstance(bars, list):
        return False, "shape_bar_evidence_missing"
    valid = []
    for bar in bars:
        if not isinstance(bar, dict):
            continue
        if bar.get("frequency") != policy.shape_frequency or bar.get("price_basis") != policy.shape_price_basis:
            continue
        if bar.get("quality_status") != "valid" or bar.get("trade_status") != "traded":
            continue
        if not pit_availability("bar", bar, case_anchor)[0]:
            continue
        valid.append(bar)
    if len(valid) < policy.minimum_shape_bars:
        return False, "insufficient_valid_shape_bars"
    return True, "available"


def retrieve_cases(
    *,
    instrument_id: str,
    anchor_at: str,
    semantic_query: Any,
    shape_query: Any,
    semantic_index: SemanticIndex | None,
    shape_index: ShapeIndex | None,
    load_case,
    current_direction: str,
    policy: RetrievalPolicy,
    semantic_query_sha256: str,
    shape_query_sha256: str,
    sampling_seed: int,
) -> dict[str, Any]:
    """Run both channels, revalidate candidates, rank by frozen RRF policy.

    ``load_case(case_id)`` must return the stored forecast snapshot, matured
    label, and evidence documents. Backend filtering is only an optimization;
    the local PIT gate below is authoritative.
    """
    policy.validate()
    if not isinstance(instrument_id, str) or not instrument_id:
        raise ValueError("instrument_id_required")
    try:
        _parse_time(anchor_at, "retrieval_anchor_at")
    except (ContractError, TypeError, ValueError) as exc:
        raise ValueError("retrieval_anchor_invalid") from exc
    if current_direction not in {"up", "down", "flat", "unknown"}:
        raise ValueError("invalid_current_direction")
    if policy.semantic_scope == "shared_entity":
        if not isinstance(semantic_query, dict):
            raise ValueError("shared_entity_semantic_query_requires_entity_scope")
        requested_entities = semantic_query.get("entity_ids")
        if requested_entities is not None and (not isinstance(requested_entities, list) or any(not isinstance(value, str) or not value for value in requested_entities)):
            raise ValueError("shared_entity_ids_must_be_nonempty_strings")
    for digest in (semantic_query_sha256, shape_query_sha256):
        if not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("query_sha256_required")
    if isinstance(sampling_seed, bool) or not isinstance(sampling_seed, int):
        raise ValueError("sampling_seed_must_be_integer")
    filters = {"before_anchor": anchor_at, "instrument_id": instrument_id, "matured_only": True, "semantic_scope": policy.semantic_scope}
    raw: dict[str, list[dict[str, Any]]] = {"semantic": [], "shape": []}
    failures: Counter[str] = Counter()
    request_counts = {"semantic": 0, "shape": 0}
    search_diagnostics: dict[str, dict[str, Any]] = {"semantic": {}, "shape": {}}
    channel_status = {"semantic": "not_requested", "shape": "not_requested"}
    raw_hit_counts = {"semantic": 0, "shape": 0}
    structurally_valid_counts = {"semantic": 0, "shape": 0}
    over_limit_counts = {"semantic": 0, "shape": 0}
    index_versions = {"semantic": getattr(semantic_index, "version", "unavailable"), "shape": getattr(shape_index, "version", "unavailable")}
    for channel, index, query in (("semantic", semantic_index, semantic_query), ("shape", shape_index, shape_query)):
        if query is None:
            channel_status[channel] = "not_requested"
            continue
        if index is None:
            failures[f"{channel}_index_unavailable"] += 1
            channel_status[channel] = "unavailable"
            continue
        if channel == "semantic" and policy.semantic_scope == "shared_entity":
            scope_fn = getattr(index, "verified_entity_scope", None)
            if not callable(scope_fn):
                failures["semantic_verified_shared_entity_scope_unavailable"] += 1
                channel_status[channel] = "unavailable"
                continue
            try:
                verified_scope = scope_fn(instrument_id, anchor_at, "shared_entity")
                if not isinstance(verified_scope, (set, list, tuple)) or instrument_id not in verified_scope:
                    raise ValueError("target_instrument_missing_from_verified_scope")
                allowed_scope = set(verified_scope)
                requested_entities = query.get("entity_ids")
                if requested_entities is not None:
                    allowed_scope.intersection_update(requested_entities)
                    allowed_scope.add(instrument_id)
                filters["verified_semantic_entity_ids"] = sorted(allowed_scope)
            except Exception as exc:
                failures[f"semantic_verified_shared_entity_scope_failed:{type(exc).__name__}"] += 1
                channel_status[channel] = "unavailable"
                continue
        try:
            request_counts[channel] = 1
            channel_filters = filters
            if channel == "shape":
                channel_filters = {
                    **filters, "shape_frequency": policy.shape_frequency, "shape_price_basis": policy.shape_price_basis,
                    "minimum_shape_bars": policy.minimum_shape_bars,
                }
            search_result = index.search(query, limit=policy.limit_per_channel, filters=channel_filters)
            result_status = getattr(search_result, "status", "complete")
            result_diagnostics = getattr(search_result, "diagnostics", {})
            if not isinstance(result_diagnostics, dict):
                result_diagnostics = {"diagnostics_invalid": True}
            search_diagnostics[channel] = dict(result_diagnostics)
            if result_status not in {"complete", "partial", "unavailable"}:
                result_status = "unavailable"
                failures[f"{channel}_invalid_backend_status"] += 1
            raw_hits = list(search_result)
        except Exception as exc:
            failures[f"{channel}_search_failed:{type(exc).__name__}"] += 1
            channel_status[channel] = "unavailable"
            continue
        channel_status[channel] = result_status
        if result_status == "unavailable":
            reason = search_diagnostics[channel].get("reason")
            failures[f"{channel}_backend_unavailable:{reason or 'unspecified'}"] += 1
        elif result_status == "partial":
            failures[f"{channel}_backend_partial"] += 1
        raw_hit_counts[channel] = len(raw_hits)
        ranked, invalid = _rank_hits(
            raw_hits, anchor_at=anchor_at, require_market_calendar_ref=(channel == "shape"),
        )
        structurally_valid_counts[channel] = len(ranked)
        over_limit_counts[channel] = max(0, len(ranked) - policy.limit_per_channel)
        ranked = ranked[:policy.limit_per_channel]
        failures.update({f"{channel}_{key}": value for key, value in invalid.items()})
        raw[channel] = ranked

    validated: dict[str, list[dict[str, Any]]] = {"semantic": [], "shape": []}
    excluded: Counter[str] = Counter()
    channel_excluded: dict[str, Counter[str]] = {"semantic": Counter(), "shape": Counter()}
    loaded: dict[str, dict[str, Any]] = {}
    unique_ids = sorted({hit["case_id"] for rows in raw.values() for hit in rows})
    for case_id in unique_ids:
        try:
            case = load_case(case_id)
        except Exception as exc:
            excluded[f"load_failed:{type(exc).__name__}"] += 1
            continue
        if not isinstance(case, dict):
            excluded["case_not_object"] += 1
            continue
        interested = [channel for channel in raw if any(hit["case_id"] == case_id for hit in raw[channel])]
        for channel in ("semantic", "shape"):
            hits = [hit for hit in raw[channel] if hit["case_id"] == case_id]
            if not hits:
                continue
            cross_scope = channel == "semantic" and policy.semantic_scope == "shared_entity"
            eligible, reason = _eligible_case(case, anchor_at, None if cross_scope else instrument_id)
            if not eligible:
                excluded[reason] += 1
                channel_excluded[channel][reason] += 1
                continue
            shared_ids = hits[0].get("verified_shared_entity_ids") if cross_scope else None
            evidence_ok, evidence_reason = (
                _semantic_evidence_ok(case, case["forecast_snapshot"]["anchor_at"], instrument_id=instrument_id,
                                      semantic_scope=policy.semantic_scope, verified_shared_entity_ids=shared_ids,
                                      verified_case_relation_ids=hits[0].get("case_relation_ids") if cross_scope else None,
                                      verified_target_relation_refs=hits[0].get("target_relation_refs") if cross_scope else None)
                if channel == "semantic" else
                _shape_evidence_ok(case, case["forecast_snapshot"]["anchor_at"], policy)
            )
            if not evidence_ok:
                channel_excluded[channel][evidence_reason] += 1
                continue
            loaded[case_id] = case
            validated[channel].extend(hits)

    rank_score: Counter[str] = Counter()
    channel_ranks: dict[str, dict[str, int]] = {"semantic": {}, "shape": {}}
    for channel, rows in validated.items():
        for hit in rows:
            case_id, rank = hit["case_id"], hit["rank"]
            channel_ranks[channel][case_id] = rank
            if policy.fusion_mode == "rrf_candidate":
                rank_score[case_id] += 1.0 / (policy.rrf_constant + rank)
    intersection_ids = set(channel_ranks["semantic"]) & set(channel_ranks["shape"])
    if policy.fusion_mode == "rrf_candidate":
        fused_ids = sorted(set(channel_ranks["semantic"]) | set(channel_ranks["shape"]), key=lambda case_id: (-rank_score[case_id], case_id))
    else:
        fused_ids = list(dict.fromkeys([hit["case_id"] for hit in validated["semantic"]] + [hit["case_id"] for hit in validated["shape"]]))
        rank_score.update({case_id: 0.0 for case_id in fused_ids})
    candidates = []
    for case_id in fused_ids:
        label = loaded[case_id]["label_event"]
        direction = label.get("direction", "unknown")
        snapshot = loaded[case_id]["forecast_snapshot"]
        semantic_hit = next((hit for hit in validated["semantic"] if hit["case_id"] == case_id), {})
        case_instrument_id = snapshot.get("instrument_id")
        candidates.append({
            "case_id": case_id, "rrf_score": rank_score[case_id],
            "case_instrument_id": case_instrument_id,
            "cross_instrument": case_instrument_id != instrument_id,
            "verified_shared_entity_ids": semantic_hit.get("verified_shared_entity_ids", []),
            "case_relation_ids": semantic_hit.get("case_relation_ids", []),
            "target_relation_refs": semantic_hit.get("target_relation_refs", []),
            "matched_doc_ids": semantic_hit.get("matched_doc_ids", []),
            "semantic_evidence_hits": semantic_hit.get("semantic_evidence_hits", []),
            "semantic_rank": channel_ranks["semantic"].get(case_id),
            "shape_rank": channel_ranks["shape"].get(case_id),
            "in_both_channels": case_id in intersection_ids,
            "channels": [channel for channel in ("semantic", "shape") if case_id in channel_ranks[channel]],
            "historical_direction": direction,
        })
    opposite = {"up": "down", "down": "up"}.get(current_direction)
    counterexamples = [item for item in candidates if opposite and item["historical_direction"] == opposite]
    controls = [item for item in candidates if item["historical_direction"] in {"flat", "unknown", current_direction}]
    quotas = {
        "counterexamples_required": policy.minimum_counterexamples,
        "counterexamples_returned": min(len(counterexamples), policy.minimum_counterexamples),
        "controls_required": policy.minimum_controls,
        "controls_returned": min(len(controls), policy.minimum_controls),
    }
    result = {
        "status": ("complete" if all(value in {"complete", "not_requested"} for value in channel_status.values()) and any(value == "complete" for value in channel_status.values())
                   else "partial" if any(value in {"complete", "partial"} for value in channel_status.values()) else "unavailable"),
        "retrieval_policy_version": policy.policy_version,
        "fusion_mode": policy.fusion_mode,
        "semantic_scope": policy.semantic_scope,
        "instrument_id": instrument_id, "anchor_at": anchor_at,
        "index_versions": index_versions,
        "channel_status": channel_status,
        "requested_counts": {"semantic": request_counts["semantic"], "shape": request_counts["shape"]},
        "search_diagnostics": search_diagnostics,
        "raw_hits": raw_hit_counts, "structurally_valid_hits": structurally_valid_counts,
        "over_limit_hits": over_limit_counts,
        "eligible_counts": {"semantic": len(validated["semantic"]), "shape": len(validated["shape"]), "unique": len(loaded)},
        "excluded": dict(sorted(excluded.items())),
        "channel_excluded": {name: dict(sorted(counter.items())) for name, counter in channel_excluded.items()},
        "backend_errors": dict(sorted(failures.items())),
        "semantic_candidates": validated["semantic"], "price_shape_candidates": validated["shape"],
        "intersection": [item for item in candidates if item["case_id"] in intersection_ids],
        "fused_candidates": candidates,
        "counterexamples": counterexamples[:policy.minimum_counterexamples],
        "controls": controls[:policy.minimum_controls], "quotas": quotas,
        "insufficient_counterexamples": quotas["counterexamples_returned"] < quotas["counterexamples_required"],
        "insufficient_controls": quotas["controls_returned"] < quotas["controls_required"],
        "candidate_counts": {"semantic": len(raw["semantic"]), "shape": len(raw["shape"]), "valid_unique": len(loaded)},
        "filter_counts": dict(sorted(excluded.items())),
    }
    semantic_entity_ids = semantic_query.get("entity_ids") if isinstance(semantic_query, dict) else None
    result["query_sha256"] = sha256_json({"semantic": semantic_query_sha256, "semantic_entity_ids": semantic_entity_ids, "shape": shape_query_sha256, "anchor_at": anchor_at, "instrument_id": instrument_id, "semantic_scope": policy.semantic_scope})
    result["sampling_seed"] = sampling_seed
    result["policy_config"] = {
        "limit_per_channel": policy.limit_per_channel, "rrf_constant": policy.rrf_constant,
        "minimum_counterexamples": policy.minimum_counterexamples,
        "minimum_controls": policy.minimum_controls,
        "minimum_shape_bars": policy.minimum_shape_bars,
        "shape_frequency": policy.shape_frequency,
        "shape_price_basis": policy.shape_price_basis,
        "fusion_mode": policy.fusion_mode,
        "semantic_scope": policy.semantic_scope,
    }
    return result


def to_retrieval_record(result: dict[str, Any], *, revision: int = 1) -> dict[str, Any]:
    """Convert a retrieval response into the versioned immutable contract."""
    required = {"instrument_id", "anchor_at", "index_versions", "semantic_candidates", "price_shape_candidates", "intersection", "counterexamples", "controls", "candidate_counts", "filter_counts", "sampling_seed", "query_sha256"}
    if not required.issubset(result):
        raise ValueError("retrieval_result_missing_contract_fields")
    semantic_version = result["index_versions"].get("semantic", "unavailable")
    shape_version = result["index_versions"].get("shape", "unavailable")
    retrieval_id = sha256_json({"instrument_id": result["instrument_id"], "anchor_at": result["anchor_at"], "query_sha256": result["query_sha256"], "policy": result.get("retrieval_policy_version"), "policy_config": result.get("policy_config", {}), "semantic": result["semantic_candidates"], "shape": result["price_shape_candidates"], "intersection": result["intersection"], "channel_status": result.get("channel_status", {}), "search_diagnostics": result.get("search_diagnostics", {}), "raw_hits": result.get("raw_hits", {}), "structurally_valid_hits": result.get("structurally_valid_hits", {}), "eligible_counts": result.get("eligible_counts", {}), "filter_counts": result.get("filter_counts", {})})
    return {
        "schema_version": 1, "revision": revision, "retrieval_id": retrieval_id,
        "instrument_id": result["instrument_id"], "anchor_at": result["anchor_at"],
        "semantic_index_version": semantic_version, "shape_index_version": shape_version,
        "semantic_candidates": result["semantic_candidates"], "price_shape_candidates": result["price_shape_candidates"],
        "intersection": result["intersection"], "counterexamples": result["counterexamples"], "controls": result["controls"],
        "candidate_counts": {**result["candidate_counts"], "raw_hits": result.get("raw_hits", {})},
        "filter_counts": {**result["filter_counts"], **{f"{channel}:{key}": value for channel, values in result.get("channel_excluded", {}).items() for key, value in values.items()}}, "sampling_seed": result["sampling_seed"],
        "query_sha256": result["query_sha256"], "fusion_version": result.get("retrieval_policy_version"),
        "metadata": {
            "status": result.get("status", "unavailable"),
            "fused_candidates": result.get("fused_candidates", []),
            "quotas": result.get("quotas", {}),
            "backend_errors": result.get("backend_errors", {}),
            "channel_excluded": result.get("channel_excluded", {}),
            "channel_status": result.get("channel_status", {}),
            "search_diagnostics": result.get("search_diagnostics", {}),
            "denominators": {
                "backend_calls": result.get("requested_counts", {}),
                "raw_hits": result.get("raw_hits", {}),
                "structurally_valid_hits": result.get("structurally_valid_hits", {}),
                "over_limit_hits": result.get("over_limit_hits", {}),
                "eligible_counts": result.get("eligible_counts", {}),
            },
            "fusion_mode": result.get("fusion_mode", "separate"),
            "semantic_scope": result.get("semantic_scope", "same_instrument"),
            "policy_config": result.get("policy_config", {}),
        },
    }
