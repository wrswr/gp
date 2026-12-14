"""Isolated orchestration facade for the knowledge-graph research workflow."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import heapq
import math
from json import JSONDecodeError
from pathlib import Path, PurePosixPath
import sqlite3
import uuid
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .case_indexes import (
    PersistentSemanticCaseIndex, StoredCaseLoader, StoredPriceShapeIndex,
    _redact_unlicensed_content,
    snapshot_retrieval_binding_error,
)
from .contracts import (
    ContractError, _parse_time, canonical_json, document_eligibility, forecast_snapshot_artifact_error,
    pit_availability, sha256_json, validate_record, validate_source_byte_span,
)
from .evaluation import paired_direction_report, sample_asof_universe
from .extraction import extract_batch
from .pdf_extraction import parse_pdf_document, verify_pdf_page_span
from .factor_catalog import candidate_definitions_from_events
from .factor_model import fit_logistic_candidate
from .factor_observation import build_factor_observation
from .labels import TARGET_VERSION, build_label, target_anchor_day
from .permissions import resolve_source_permission, resolve_source_permission_for_reinstatement
from .trial_protocol import (
    evaluate_frozen_gate, freeze_trial_spec, validate_candidate_direction_rule,
    validate_preregistration,
)
from .retrieval import RetrievalPolicy, retrieve_cases, to_retrieval_record
from .source_adapter import OHLCVProfile, normalize_batch
from .store import ImmutableConflict, KnowledgeGraphStore, RevisionError, StorageBoundaryError
from .windows import build_time_window_summaries
from .pipeline_manifest import pipeline_code_manifest


_ALLOWED_RESEARCH_SCOPES = {"internal_research", "internal_display", "redistribution"}


def _raw_archive_reference_valid(raw_ref: Any, content_sha256: Any) -> bool:
    """Accept only flat current refs or the exact legacy nested ref shape."""
    def is_lower_hex(value: Any, length: int) -> bool:
        return (isinstance(value, str) and len(value) == length
                and all(char in "0123456789abcdef" for char in value))

    if not is_lower_hex(content_sha256, 64) or not isinstance(raw_ref, str):
        return False
    if "\\" in raw_ref or ":" in raw_ref or "\x00" in raw_ref:
        return False
    raw_parts = raw_ref.split("/")
    if any(part in {"", ".", ".."} for part in raw_parts):
        return False
    relative = PurePosixPath(raw_ref)
    if relative.is_absolute():
        return False
    parts = relative.parts
    if len(parts) == 2:
        return parts[0] == "raw" and parts[1] == content_sha256
    if len(parts) != 3 or parts[0] != "raw" or not is_lower_hex(parts[1], 20):
        return False
    basename = parts[2]
    digest, separator, suffix = basename.partition(".")
    return (
        separator == "." and digest == content_sha256 and bool(suffix)
        and len(suffix) <= 16
        and all(char.isascii() and (char.isalnum() or char in "_-") for char in suffix)
    )


class ForecastRunPersistenceError(RuntimeError):
    """The immutable snapshot may exist, but this invocation was not audited."""


class ForecastRunReadError(RuntimeError):
    """The invocation or its referenced snapshot could not be read from storage."""


class ForecastSnapshotReadError(RuntimeError):
    """A snapshot exists, but a required immutable reference could not be read."""


def _instrument_validity_matches_bar(instrument: Any, bar: Any) -> tuple[bool, str]:
    """Check that the instrument record's effective dates include this bar."""
    if not isinstance(instrument, dict) or not isinstance(bar, dict):
        return False, "instrument_or_bar_not_object"
    try:
        trade_day = date.fromisoformat(bar.get("trade_date", ""))
        precision = instrument.get("knowledge_precision", "instant")

        def market_day(value: Any, field: str) -> date:
            parsed = _parse_time(value, field, date_allowed=True)
            return parsed.astimezone(ZoneInfo("Asia/Shanghai")).date() if isinstance(parsed, datetime) else parsed

        valid_from = market_day(instrument.get("valid_from"), "instrument_valid_from")
        valid_to_value = instrument.get("valid_to")
        valid_to = market_day(valid_to_value, "instrument_valid_to") if valid_to_value is not None else None
        listing_value = instrument.get("listing_date")
        listing_day = date.fromisoformat(listing_value) if listing_value is not None else None
        delisting_value = instrument.get("delisting_date")
        delisting_day = date.fromisoformat(delisting_value) if delisting_value is not None else None
    except (ContractError, TypeError, ValueError):
        return False, "bar_instrument_validity_invalid"
    if trade_day < valid_from or (valid_to is not None and trade_day >= valid_to):
        return False, "bar_outside_instrument_validity"
    if listing_day is not None and trade_day < listing_day:
        return False, "bar_precedes_instrument_listing"
    if delisting_day is not None and trade_day > delisting_day:
        return False, "bar_follows_instrument_delisting"
    return True, "bound"


def _instrument_matches_bar(instrument: Any, bar: Any) -> tuple[bool, str]:
    """Bind a bar's stable ID, exchange, code, and trade date to one catalog row."""
    if not isinstance(instrument, dict) or not isinstance(bar, dict):
        return False, "instrument_or_bar_not_object"
    metadata = bar.get("metadata")
    if not isinstance(metadata, dict) or instrument.get("instrument_id") != metadata.get("instrument_id"):
        return False, "bar_instrument_id_mismatch"
    valid, reason = _instrument_validity_matches_bar(instrument, bar)
    if not valid:
        return False, reason
    if instrument.get("code") != bar.get("code"):
        return False, "bar_instrument_code_mismatch"
    if instrument.get("exchange") != bar.get("exchange"):
        return False, "bar_instrument_exchange_mismatch"
    return True, "bound"


def _latest_ledger_rows_asof(
    rows: Iterable[dict[str, Any]], cutoff: datetime, *, record_type: str, identity_field: str,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]], dict[str, Any]]:
    """Select each ledger identity's latest revision before applying payload PIT.

    A later revision that is immature or unavailable at the downstream PIT
    anchor must shadow an older eligible revision. Corrupt rows tied to a
    logical identity fail closed; unidentifiable rows remain explicit slots.
    """
    latest: dict[str, dict[str, Any]] = {}
    poisoned_revisions: dict[str, int] = {}
    poisoned_unknown_order: set[str] = set()
    unassigned_exclusions: list[dict[str, str]] = []
    excluded: Counter[str] = Counter()
    scan: dict[str, Any] = {
        "rows_seen": 0,
        "rows_with_valid_clock_at_or_before_cutoff": 0,
        "rows_after_cutoff": 0,
        "rows_with_invalid_clock": 0,
        "ledger_integrity_excluded": {},
        "identities_shadowed_by_invalid_revision": 0,
    }

    for item in rows:
        scan["rows_seen"] += 1
        if not isinstance(item, dict):
            reason = f"{record_type}_row_not_object"
            excluded[reason] += 1
            unassigned_exclusions.append({"assembly_exclusion_reason": reason})
            continue
        try:
            created_at = _parse_time(item.get("created_at"), f"{record_type}_ledger_created_at")
        except (ContractError, TypeError, ValueError):
            created_at = None
        try:
            identity_payload = validate_record(record_type, item.get("payload"))
        except (ContractError, TypeError):
            identity_payload = None
        # The storage key identifies the revision to quarantine even when its
        # payload is unreadable or claims another identity.
        logical_id = item.get("record_id")

        if not isinstance(created_at, datetime):
            scan["rows_with_invalid_clock"] += 1
            excluded[f"{record_type}_ledger_clock_invalid"] += 1
            if isinstance(logical_id, str) and logical_id:
                poisoned_unknown_order.add(logical_id)
            else:
                unassigned_exclusions.append({"assembly_exclusion_reason": f"{record_type}_ledger_clock_invalid"})
            continue
        if created_at > cutoff:
            scan["rows_after_cutoff"] += 1
            continue
        scan["rows_with_valid_clock_at_or_before_cutoff"] += 1

        if item.get("record_type") != record_type:
            integrity_ok, integrity_reason = False, "ledger_record_type_mismatch"
        else:
            integrity_ok, integrity_reason = KnowledgeGraphStore.record_ledger_integrity(item)
        if not integrity_ok:
            excluded[integrity_reason] += 1
            if isinstance(logical_id, str) and logical_id:
                row_revision = item.get("revision")
                if (isinstance(row_revision, int) and not isinstance(row_revision, bool)
                        and row_revision > 0):
                    poisoned_revisions[logical_id] = max(poisoned_revisions.get(logical_id, 0), row_revision)
                else:
                    poisoned_unknown_order.add(logical_id)
            else:
                unassigned_exclusions.append({"assembly_exclusion_reason": f"{record_type}_ledger_identity_unverifiable"})
            continue

        if not isinstance(identity_payload, dict):
            # Defensive: the integrity helper should already reject this row.
            reason = f"{record_type}_payload_unavailable_after_integrity_check"
            excluded[reason] += 1
            unassigned_exclusions.append({"assembly_exclusion_reason": reason})
            continue
        logical_id = identity_payload[identity_field]
        current = latest.get(logical_id)
        if current is None or current["revision"] < item["revision"]:
            latest[logical_id] = item

    poisoned_ids = set(poisoned_unknown_order)
    poisoned_ids.update(
        logical_id for logical_id, revision in poisoned_revisions.items()
        if latest.get(logical_id) is None or latest[logical_id]["revision"] <= revision
    )
    for logical_id in poisoned_ids:
        latest.pop(logical_id, None)
        unassigned_exclusions.append({"assembly_exclusion_reason": f"{record_type}_latest_revision_integrity_unverified"})
    scan["identities_shadowed_by_invalid_revision"] = len(poisoned_ids)
    scan["ledger_integrity_excluded"] = dict(sorted(excluded.items()))
    return latest, unassigned_exclusions, scan


def _factor_input_effective_available_at(payload: dict[str, Any]) -> datetime:
    """Return the conservative evidence-availability clock for event/source inputs."""
    precision = payload.get("time_precision", "instant")
    clocks = []
    for field in ("published_at", "first_seen_at"):
        parsed = _parse_time(payload.get(field), field, precision == "date")
        if isinstance(parsed, date) and not isinstance(parsed, datetime):
            parsed = datetime.combine(
                parsed + timedelta(days=1), time.min, tzinfo=ZoneInfo("Asia/Shanghai"),
            ).astimezone(timezone.utc)
        clocks.append(parsed)
    return max(clocks)


def _load_factor_observation_refs(
    store: KnowledgeGraphStore, refs: Any, *, anchor_at: str, training_cutoff: str | datetime,
    expected_instrument_id: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Resolve exact observations: source facts as of anchor, ledger rows by fit cutoff."""
    counts: Counter[str] = Counter()
    rows: list[dict[str, Any]] = []
    try:
        if isinstance(training_cutoff, datetime):
            if training_cutoff.tzinfo is None or training_cutoff.utcoffset() is None:
                raise ContractError("invalid_training_cutoff", "fit cutoff needs a timezone")
            fit_cutoff = training_cutoff.astimezone(timezone.utc)
        else:
            fit_cutoff = _parse_time(training_cutoff, "fit_data_cutoff")
        if not isinstance(fit_cutoff, datetime):
            raise ContractError("invalid_training_cutoff", "fit cutoff must be an instant")
    except (ContractError, TypeError, ValueError):
        counts["training_cutoff_invalid"] += 1
        return rows, dict(sorted(counts.items()))
    if not isinstance(refs, list):
        counts["reference_container_invalid"] += 1
        return rows, dict(sorted(counts.items()))
    for ref in refs:
        counts["references_seen"] += 1
        if not isinstance(ref, dict):
            counts["reference_not_object"] += 1
            continue
        if ref.get("record_type") != "factor_observation":
            counts["non_observation_refs"] += 1
            continue
        record_id = ref.get("record_id")
        revision = ref.get("revision")
        payload_sha256 = ref.get("payload_sha256")
        if (not isinstance(record_id, str) or not record_id
                or isinstance(revision, bool) or not isinstance(revision, int) or revision < 1
                or not isinstance(payload_sha256, str) or len(payload_sha256) != 64
                or any(character not in "0123456789abcdef" for character in payload_sha256)):
            counts["observation_ref_invalid"] += 1
            continue
        try:
            row = store.get_record("factor_observation", record_id, revision)
        except (sqlite3.Error, OSError, StorageBoundaryError, ValueError, TypeError, OverflowError):
            counts["observation_ref_read_failed"] += 1
            continue
        if row is None:
            counts["observation_ref_missing"] += 1
            continue
        if (not isinstance(row, dict) or row.get("record_type") != "factor_observation"
                or row.get("record_id") != record_id
                or type(row.get("revision")) is not int or row["revision"] != revision
                or row.get("payload_sha256") != payload_sha256
                or isinstance(row.get("schema_version"), bool) or not isinstance(row.get("schema_version"), int)
                or not isinstance(row.get("created_at"), str)
                or not isinstance(row.get("payload"), dict)):
            counts["observation_ref_mismatch"] += 1
            continue
        try:
            observation = validate_record("factor_observation", row["payload"])
            observation_hash = sha256_json(observation)
        except (ContractError, TypeError, ValueError, OverflowError):
            counts["observation_payload_invalid"] += 1
            continue
        if (observation.get("observation_id") != record_id
                or observation.get("revision") != revision
                or row.get("schema_version") != observation.get("schema_version")
                or observation_hash != payload_sha256):
            counts["observation_ref_mismatch"] += 1
            continue
        if expected_instrument_id is not None and observation.get("instrument_id") != expected_instrument_id:
            counts["observation_instrument_mismatch"] += 1
            continue
        observation_pit, _ = pit_availability("factor_observation", observation, anchor_at)
        if not observation_pit:
            counts["observation_not_available_asof_anchor"] += 1
            continue

        input_refs = observation.get("input_refs")
        if not isinstance(input_refs, list) or not input_refs:
            counts["observation_input_refs_invalid"] += 1
            continue
        input_rows: list[tuple[str, dict[str, Any]]] = []
        input_failed = False
        for input_ref in input_refs:
            counts["observation_input_refs_seen"] += 1
            if not isinstance(input_ref, dict):
                counts["observation_input_ref_invalid"] += 1
                input_failed = True
                continue
            input_type = input_ref.get("record_type")
            input_id = input_ref.get("record_id")
            input_revision = input_ref.get("revision")
            input_hash = input_ref.get("payload_sha256")
            if (not isinstance(input_type, str) or input_type not in {"event", "source_document"}
                    or not isinstance(input_id, str) or not input_id
                    or isinstance(input_revision, bool) or not isinstance(input_revision, int) or input_revision < 1
                    or not isinstance(input_hash, str) or len(input_hash) != 64
                    or any(character not in "0123456789abcdef" for character in input_hash)):
                counts["observation_input_ref_invalid_or_unsupported"] += 1
                input_failed = True
                continue
            try:
                input_row = store.get_record(input_type, input_id, input_revision)
            except (sqlite3.Error, OSError, StorageBoundaryError, ValueError, TypeError, OverflowError):
                counts["observation_input_ref_read_failed"] += 1
                input_failed = True
                continue
            if (not isinstance(input_row, dict) or input_row.get("record_type") != input_type
                    or input_row.get("record_id") != input_id
                    or type(input_row.get("revision")) is not int or input_row["revision"] != input_revision
                    or input_row.get("payload_sha256") != input_hash
                    or isinstance(input_row.get("schema_version"), bool)
                    or not isinstance(input_row.get("schema_version"), int)
                    or not isinstance(input_row.get("payload"), dict)
                    or not isinstance(input_row.get("created_at"), str)):
                counts["observation_input_ref_missing_or_mismatched"] += 1
                input_failed = True
                continue
            try:
                input_created_at = _parse_time(input_row["created_at"], "ledger_created_at")
            except (ContractError, TypeError, ValueError, OverflowError):
                counts["observation_input_ledger_clock_invalid"] += 1
                input_failed = True
                continue
            if not isinstance(input_created_at, datetime):
                counts["observation_input_ledger_clock_invalid"] += 1
                input_failed = True
                continue
            if input_created_at > fit_cutoff:
                counts["observation_input_not_in_ledger_by_cutoff"] += 1
                input_failed = True
                continue
            try:
                payload_hash = sha256_json(input_row["payload"])
            except (ContractError, TypeError, ValueError, OverflowError):
                counts["observation_input_payload_invalid"] += 1
                input_failed = True
                continue
            if payload_hash != input_hash:
                counts["observation_input_ref_missing_or_mismatched"] += 1
                input_failed = True
                continue
            try:
                input_payload = validate_record(input_type, input_row["payload"])
            except (ContractError, TypeError, ValueError, OverflowError):
                counts["observation_input_payload_invalid"] += 1
                input_failed = True
                continue
            identity_field = "doc_id" if input_type == "source_document" else "event_id"
            if (input_row["schema_version"] != input_payload["schema_version"]
                    or input_payload[identity_field] != input_id
                    or input_payload["revision"] != input_revision):
                counts["observation_input_ref_missing_or_mismatched"] += 1
                input_failed = True
                continue
            if input_type == "event" and input_payload["subject_id"] != observation["instrument_id"]:
                counts["observation_event_subject_mismatch"] += 1
                input_failed = True
                continue
            if input_type == "source_document":
                eligible, _ = document_eligibility(input_payload, anchor_at, "research")
                if eligible:
                    try:
                        permission = resolve_source_permission(
                            store, input_payload["source_id"], dataset="company_documents",
                            as_of=anchor_at, doc_id=input_id,
                        )
                    except (sqlite3.Error, OSError, StorageBoundaryError, TypeError, ValueError):
                        permission = None
                    if (not isinstance(permission, dict)
                            or permission.get("source_doc_revision") != input_revision
                            or permission.get("source_doc_payload_sha256") != input_hash
                            or permission.get("review_evidence_sha256") != input_payload.get("content_sha256")):
                        counts["observation_source_permission_missing_or_unproven"] += 1
                        input_failed = True
                        continue
            else:
                eligible, _ = pit_availability(input_type, input_payload, anchor_at)
            if not eligible:
                counts["observation_input_not_eligible_asof_anchor"] += 1
                input_failed = True
                continue
            input_rows.append((input_type, input_payload))
            counts["observation_input_refs_resolved"] += 1

        # An event-derived factor must retain every cited source document; otherwise
        # its event clock alone cannot prove the underlying evidence was usable.
        source_keys = {
            (payload.get("doc_id"), payload.get("content_sha256"))
            for input_type, payload in input_rows if input_type == "source_document"
        }
        for input_type, input_payload in input_rows:
            if input_type != "event":
                continue
            evidence_refs = input_payload.get("evidence_refs")
            if not isinstance(evidence_refs, list) or not evidence_refs:
                counts["observation_event_evidence_missing"] += 1
                input_failed = True
                continue
            for evidence_ref in evidence_refs:
                doc_id = evidence_ref.get("doc_id") if isinstance(evidence_ref, dict) else None
                content_hash = evidence_ref.get("content_sha256") if isinstance(evidence_ref, dict) else None
                if (not isinstance(doc_id, str) or not isinstance(content_hash, str)
                        or (doc_id, content_hash) not in source_keys):
                    counts["observation_event_source_unresolved"] += 1
                    input_failed = True

        if input_rows:
            try:
                observation_available = _parse_time(observation["available_at"], "available_at")
                latest_input_available = max(
                    _factor_input_effective_available_at(input_payload)
                    for _input_type, input_payload in input_rows
                )
                if observation_available < latest_input_available:
                    counts["observation_available_at_precedes_input"] += 1
                    input_failed = True
            except (ContractError, TypeError, ValueError, OverflowError):
                counts["observation_input_clock_invalid"] += 1
                input_failed = True

        if input_failed:
            counts["observation_ref_input_ineligible"] += 1
            continue
        counts["observation_ref_resolved"] += 1
        rows.append({
            "record_id": row["record_id"], "revision": row["revision"],
            "payload_sha256": row["payload_sha256"], "created_at": row["created_at"],
            "payload": observation,
        })
    return rows, dict(sorted(counts.items()))


def _candidate_factor_observation_ref(row: Any) -> dict[str, Any]:
    if not isinstance(row, dict):
        return {"record_type": "factor_observation"}
    return {
        "record_type": row.get("record_type"),
        "record_id": row.get("record_id"),
        "revision": row.get("revision"),
        "payload_sha256": row.get("payload_sha256"),
    }


def _candidate_factor_evidence_from_refs(
    store: KnowledgeGraphStore, *, instrument_id: str, as_of: str,
    references: list[Any], source_status: str, source_reason: str | None = None,
    revision_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Build a separate, non-scoring evidence artifact from exact PIT refs."""
    audit: dict[str, int] = {}
    observations: list[dict[str, Any]] = []
    requested_reference_count = len(references)
    validated_references: list[dict[str, Any]] = []
    cutoff: datetime | None = None
    try:
        parsed = _parse_time(as_of, "candidate_factor_as_of")
        if isinstance(parsed, datetime):
            cutoff = parsed
    except (ContractError, TypeError, ValueError, OverflowError):
        source_status = "unavailable"
        source_reason = "candidate_factor_anchor_invalid"
        references = []
    if source_status == "complete" and cutoff is not None:
        loaded, audit = _load_factor_observation_refs(
            store, references, anchor_at=as_of, training_cutoff=as_of,
            expected_instrument_id=instrument_id,
        )
        for item in loaded:
            try:
                ledger_clock = _parse_time(item.get("created_at"), "factor_observation_ledger_created_at")
            except (ContractError, TypeError, ValueError, OverflowError):
                raise ValueError("factor_observation_ledger_clock_invalid")
            if not isinstance(ledger_clock, datetime) or ledger_clock > cutoff:
                raise ValueError("factor_observation_not_in_ledger_by_cutoff")
            payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
            source_refs = []
            for input_ref in payload.get("input_refs", []):
                if not isinstance(input_ref, dict):
                    continue
                record_type = input_ref.get("record_type")
                record_id = input_ref.get("record_id")
                revision = input_ref.get("revision")
                payload_sha256 = input_ref.get("payload_sha256")
                if (record_type not in {"event", "source_document"}
                        or not isinstance(record_id, str) or not record_id
                        or isinstance(revision, bool) or not isinstance(revision, int) or revision < 1
                        or not isinstance(payload_sha256, str) or len(payload_sha256) != 64):
                    continue
                source_refs.append({
                    "record_type": record_type, "record_id": record_id,
                    "revision": revision, "payload_sha256": payload_sha256,
                })
            observations.append({
                "reference": {
                    "record_type": "factor_observation",
                    "record_id": item.get("record_id"),
                    "revision": item.get("revision"),
                    "payload_sha256": item.get("payload_sha256"),
                },
                "factor_id": payload.get("factor_id"),
                "factor_version": payload.get("factor_version"),
                "factor_status": payload.get("factor_status"),
                "availability": payload.get("availability"),
                "value": payload.get("value"),
                "unit": payload.get("unit"),
                "anchor_at": payload.get("anchor_at"),
                "available_at": payload.get("available_at"),
                "source_refs": source_refs,
                "verification_status": "validated",
            })
            validated_references.append(observations[-1]["reference"])
    else:
        audit = {}

    duplicate_counts: Counter[tuple[Any, ...]] = Counter(
        (instrument_id, item["factor_id"], item["factor_version"], item["anchor_at"])
        for item in observations
    )
    duplicate_groups = sum(count > 1 for count in duplicate_counts.values())
    duplicate_observations = sum(count for count in duplicate_counts.values() if count > 1)
    for item in observations:
        key = (instrument_id, item["factor_id"], item["factor_version"], item["anchor_at"])
        item["duplicate_factor_version_count"] = duplicate_counts[key]
    ready_count = sum(item.get("availability") == "available" for item in observations)
    source_complete = source_status == "complete" and cutoff is not None
    excluded = max(0, requested_reference_count - len(observations)) if source_complete else None
    instrument_reassigned = (
        (revision_counts or {}).get("instrument_reassigned_records_excluded", 0)
        if source_complete else None
    )
    partial_coverage = (
        ready_count > 0 and (
            ready_count != len(observations) or excluded != 0
            or instrument_reassigned != 0 or duplicate_groups > 0
        )
    )
    status = (
        "unavailable" if not source_complete
        else "unknown" if ready_count == 0
        else "partial" if partial_coverage
        else "ready"
    )
    return {
        "schema_version": 1,
        "instrument_id": instrument_id,
        "as_of": as_of,
        "status": status,
        "source_status": "complete" if source_complete else "unavailable",
        "source_reason": None if source_complete else (source_reason or "candidate_factor_source_unavailable"),
        "formal_scoring_status": "not_in_formal_scoring",
        "factor_universe_status": "unknown",
        "factor_universe_denominator": None,
        "denominator_status": "query_complete_factor_universe_unknown" if source_complete else "partial_unknown",
        "denominators": {
            "indexed_ledger_revisions_visible": (
                (revision_counts or {}).get("indexed_ledger_revisions_visible", requested_reference_count)
                if source_complete else None
            ),
            "latest_observation_revisions_selected": (
                (revision_counts or {}).get("latest_observation_revisions_selected", requested_reference_count)
                if source_complete else None
            ),
            "superseded_revisions_excluded": (
                (revision_counts or {}).get("superseded_revisions_excluded", 0)
                if source_complete else None
            ),
            "instrument_reassigned_records_excluded": instrument_reassigned,
            "validated_observations": len(observations) if source_complete else None,
            "excluded_observations": excluded,
            "available_observations": ready_count if source_complete else None,
            "duplicate_factor_version_groups": duplicate_groups if source_complete else None,
            "duplicate_factor_version_observations": duplicate_observations if source_complete else None,
        },
        "excluded_reasons": dict(sorted(audit.items())),
        # Never expose rejected, future, or otherwise unvalidated refs as if
        # they were part of this as-of evidence set. The input count remains in
        # the denominators so exclusions are still auditable.
        "references": validated_references if source_complete else [],
        "observations": observations,
    }


def _candidate_factor_evidence_for_instrument(
    store: KnowledgeGraphStore, *, instrument_id: str, as_of: str,
) -> dict[str, Any]:
    """Fetch only one instrument's indexed observations; fail closed on index errors."""
    references: list[Any] = []

    def database_available() -> bool:
        if not isinstance(store, KnowledgeGraphStore):
            return True
        try:
            return store.database.is_file()
        except OSError:
            return False

    try:
        cutoff = _parse_time(as_of, "candidate_factor_as_of")
        if not isinstance(cutoff, datetime):
            raise ValueError("candidate_factor_anchor_invalid")
    except (ContractError, TypeError, ValueError, OverflowError):
        return _candidate_factor_evidence_from_refs(
            store, instrument_id=instrument_id, as_of=as_of, references=[],
            source_status="unavailable", source_reason="candidate_factor_anchor_invalid",
        )
    if not database_available():
        return _candidate_factor_evidence_from_refs(
            store, instrument_id=instrument_id, as_of=as_of, references=[],
            source_status="unavailable", source_reason="candidate_factor_store_database_missing",
        )
    try:
        candidate_record_ids: set[str] = set()
        for row in store.iter_records("factor_observation", instrument_id=instrument_id):
            try:
                ledger_clock = _parse_time(row.get("created_at") if isinstance(row, dict) else None,
                                           "factor_observation_ledger_created_at")
            except (ContractError, TypeError, ValueError, OverflowError):
                return _candidate_factor_evidence_from_refs(
                    store, instrument_id=instrument_id, as_of=as_of, references=[],
                    source_status="unavailable", source_reason="candidate_factor_ledger_clock_invalid",
                )
            if not isinstance(ledger_clock, datetime):
                return _candidate_factor_evidence_from_refs(
                    store, instrument_id=instrument_id, as_of=as_of, references=[],
                    source_status="unavailable", source_reason="candidate_factor_ledger_clock_invalid",
                )
            if ledger_clock > cutoff:
                continue
            record_id = row.get("record_id") if isinstance(row, dict) else None
            revision = row.get("revision") if isinstance(row, dict) else None
            if (not isinstance(record_id, str) or not record_id
                    or isinstance(revision, bool) or not isinstance(revision, int) or revision < 1):
                return _candidate_factor_evidence_from_refs(
                    store, instrument_id=instrument_id, as_of=as_of, references=[],
                    source_status="unavailable", source_reason="candidate_factor_record_identity_invalid",
                )
            candidate_record_ids.add(record_id)

        visible_revisions = 0
        latest_revision_count = 0
        reassigned_records = 0
        for record_id in sorted(candidate_record_ids):
            latest_row: dict[str, Any] | None = None
            for row in store.iter_records("factor_observation", record_id=record_id):
                if (not isinstance(row, dict) or row.get("record_type") != "factor_observation"
                        or row.get("record_id") != record_id):
                    return _candidate_factor_evidence_from_refs(
                        store, instrument_id=instrument_id, as_of=as_of, references=[],
                        source_status="unavailable", source_reason="candidate_factor_revision_identity_invalid",
                    )
                try:
                    ledger_clock = _parse_time(row.get("created_at"), "factor_observation_ledger_created_at")
                except (ContractError, TypeError, ValueError, OverflowError):
                    return _candidate_factor_evidence_from_refs(
                        store, instrument_id=instrument_id, as_of=as_of, references=[],
                        source_status="unavailable", source_reason="candidate_factor_ledger_clock_invalid",
                    )
                if not isinstance(ledger_clock, datetime):
                    return _candidate_factor_evidence_from_refs(
                        store, instrument_id=instrument_id, as_of=as_of, references=[],
                        source_status="unavailable", source_reason="candidate_factor_ledger_clock_invalid",
                    )
                if ledger_clock > cutoff:
                    continue
                revision = row.get("revision")
                if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
                    return _candidate_factor_evidence_from_refs(
                        store, instrument_id=instrument_id, as_of=as_of, references=[],
                        source_status="unavailable", source_reason="candidate_factor_revision_identity_invalid",
                    )
                visible_revisions += 1
                previous_revision = latest_row.get("revision") if latest_row is not None else None
                if latest_row is None or revision > previous_revision:
                    latest_row = row
                elif revision == previous_revision:
                    return _candidate_factor_evidence_from_refs(
                        store, instrument_id=instrument_id, as_of=as_of, references=[],
                        source_status="unavailable", source_reason="candidate_factor_revision_identity_conflict",
                    )
            if latest_row is None:
                return _candidate_factor_evidence_from_refs(
                    store, instrument_id=instrument_id, as_of=as_of, references=[],
                    source_status="unavailable", source_reason="candidate_factor_revision_chain_missing",
                )
            latest_revision_count += 1
            latest_payload = latest_row.get("payload")
            if not isinstance(latest_payload, dict):
                return _candidate_factor_evidence_from_refs(
                    store, instrument_id=instrument_id, as_of=as_of, references=[],
                    source_status="unavailable", source_reason="candidate_factor_latest_revision_payload_invalid",
                )
            if latest_payload.get("instrument_id") != instrument_id:
                ledger_ok, _ = KnowledgeGraphStore.record_ledger_integrity(latest_row)
                if not ledger_ok:
                    return _candidate_factor_evidence_from_refs(
                        store, instrument_id=instrument_id, as_of=as_of, references=[],
                        source_status="unavailable", source_reason="candidate_factor_latest_revision_integrity_invalid",
                    )
                reassigned_records += 1
                continue
            references.append(_candidate_factor_observation_ref(latest_row))
        references.sort(key=lambda ref: str(ref.get("record_id", "")))
        if not database_available():
            return _candidate_factor_evidence_from_refs(
                store, instrument_id=instrument_id, as_of=as_of, references=[],
                source_status="unavailable", source_reason="candidate_factor_store_database_missing",
            )
    except Exception as exc:
        return _candidate_factor_evidence_from_refs(
            store, instrument_id=instrument_id, as_of=as_of, references=[],
            source_status="unavailable", source_reason=f"candidate_factor_index_or_store_error:{type(exc).__name__}",
        )
    try:
        return _candidate_factor_evidence_from_refs(
            store, instrument_id=instrument_id, as_of=as_of, references=references,
            source_status="complete",
            revision_counts={
                "indexed_ledger_revisions_visible": visible_revisions,
                "superseded_revisions_excluded": visible_revisions - latest_revision_count,
                "latest_observation_revisions_selected": latest_revision_count,
                "instrument_reassigned_records_excluded": reassigned_records,
            },
        )
    except Exception as exc:
        return _candidate_factor_evidence_from_refs(
            store, instrument_id=instrument_id, as_of=as_of, references=[],
            source_status="unavailable", source_reason=f"candidate_factor_validation_error:{type(exc).__name__}",
        )


def _instrument_known_asof(row: Any, anchor_at: str) -> tuple[bool, str]:
    """Check ledger and knowledge clocks without applying validity to the anchor date."""
    if not isinstance(row, dict):
        return False, "instrument_catalog_row_invalid"
    try:
        anchor = _parse_time(anchor_at, "instrument_catalog_anchor")
        created = _parse_time(row.get("created_at"), "instrument_catalog_created_at")
    except (ContractError, TypeError, ValueError):
        return False, "instrument_catalog_clock_invalid"
    if not isinstance(anchor, datetime) or not isinstance(created, datetime):
        return False, "instrument_catalog_clock_invalid"
    if created > anchor:
        return False, "instrument_catalog_created_after_anchor"
    ledger_ok, ledger_reason = KnowledgeGraphStore.record_ledger_integrity(row)
    if not ledger_ok:
        return False, ledger_reason
    # Historical catalog versions may have a valid_to before the current
    # anchor. Their knowledge clock remains usable for bars from that interval.
    knowledge_payload = dict(row["payload"], valid_from=None, valid_to=None)
    available, reason = pit_availability("instrument", knowledge_payload, anchor_at)
    return (True, "available") if available else (False, reason)


def _resolve_instrument_row_for_bar(
    catalog_rows: Iterable[dict[str, Any]], *, instrument_id: str,
    bar: dict[str, Any], anchor_at: str,
) -> tuple[dict[str, Any] | None, str]:
    """Resolve exactly one latest-known catalog revision effective on bar date."""
    candidates: list[dict[str, Any]] = []
    excluded: Counter[str] = Counter()
    saw_record = False
    for row in catalog_rows:
        if not isinstance(row, dict) or row.get("record_id") != instrument_id:
            excluded["instrument_catalog_identity_invalid"] += 1
            continue
        saw_record = True
        known, reason = _instrument_known_asof(row, anchor_at)
        if not known:
            if reason == "instrument_catalog_created_after_anchor":
                continue
            # A corrupt or unclocked as-of revision must not be hidden by an
            # older catalog row for the same stable security identity.
            if reason not in {"not_yet_effective", "knowledge_at_date_not_proven_before_anchor"}:
                return None, f"instrument_catalog_unverifiable:{reason}"
            excluded[reason] += 1
            continue
        revision = row.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            return None, "instrument_catalog_revision_invalid"
        valid, valid_reason = _instrument_validity_matches_bar(row["payload"], bar)
        if valid:
            candidates.append(row)
        else:
            excluded[valid_reason] += 1
    if not saw_record:
        return None, "instrument_catalog_record_missing"
    if not candidates:
        if excluded:
            reason, _ = excluded.most_common(1)[0]
            return None, f"instrument_catalog_no_effective_revision:{reason}"
        return None, "instrument_catalog_no_effective_revision"
    latest_revision = max(row["revision"] for row in candidates)
    latest = [row for row in candidates if row["revision"] == latest_revision]
    if len(latest) != 1:
        return None, "instrument_catalog_effective_revision_ambiguous"
    selected = latest[0]
    matched, reason = _instrument_matches_bar(selected["payload"], bar)
    return (selected, "bound") if matched else (None, reason)


def _resolve_correction_target(
    record_type: str,
    candidate: dict[str, Any],
    corrects_doc_id: Any,
    anchor_at: str,
    stored_rows: Iterable[dict[str, Any]],
    *, source_permission_resolver: Any,
) -> dict[str, Any]:
    """Resolve one source correction to a unique, integrity-checked PIT revision.

    Revisions of one logical event/relation are grouped before ambiguity is
    decided. Storage creation time is part of the as-of check: a row archived
    after the forecast anchor cannot be used to reconstruct what was knowable
    then, even if its source text carries an earlier publication timestamp.
    """
    if record_type not in {"event", "relation"}:
        return {"status": "unavailable", "reason": "unsupported_correction_record_type"}
    if corrects_doc_id is None:
        return {"status": "not_requested", "reason": None}
    if not isinstance(corrects_doc_id, str) or not corrects_doc_id.strip():
        return {"status": "invalid_reference", "reason": "corrects_doc_id_must_be_nonempty_text"}
    try:
        anchor = _parse_time(anchor_at, "correction_anchor_at")
        if not isinstance(anchor, datetime):
            return {"status": "unavailable", "reason": "correction_anchor_must_be_instant"}
    except (ContractError, TypeError, ValueError):
        return {"status": "unavailable", "reason": "correction_anchor_invalid"}

    id_field = "event_id" if record_type == "event" else "relation_id"
    identity_fields = ("event_type", "subject_id") if record_type == "event" else ("subject_id", "predicate")
    identity = tuple(candidate.get(field) for field in identity_fields)
    found_source_reference = False
    found_identity_match = False
    found_integrity_failure = False
    found_pit_exclusion = False
    found_permission_failure = False
    latest_by_logical_id: dict[str, dict[str, Any]] = {}
    target_logical_ids: set[str] = set()
    integrity_logical_ids: set[str] = set()

    for row in stored_rows:
        if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
            continue
        payload = row["payload"]
        refs = payload.get("evidence_refs", [])
        has_target_reference = isinstance(refs, list) and any(
            isinstance(ref, dict) and ref.get("doc_id") == corrects_doc_id for ref in refs
        )
        if has_target_reference:
            found_source_reference = True
        try:
            validated = validate_record(record_type, payload)
            logical_id = validated[id_field]
            revision = validated["revision"]
        except (ContractError, KeyError, TypeError, ValueError):
            if has_target_reference:
                found_integrity_failure = True
            else:
                possible_id = payload.get(id_field)
                if isinstance(possible_id, str) and possible_id:
                    integrity_logical_ids.add(possible_id)
            continue

        row_identity = tuple(validated.get(field) for field in identity_fields)
        identity_matches = row_identity == identity
        if has_target_reference and identity_matches:
            found_identity_match = True
        if (row.get("record_type", record_type) != record_type
                or row.get("record_id") != logical_id
                or row.get("revision") != revision
                or row.get("payload_sha256") != sha256_json(validated)):
            if has_target_reference:
                found_integrity_failure = True
            else:
                integrity_logical_ids.add(logical_id)
            continue
        ledger_ok, _ledger_reason = KnowledgeGraphStore.record_ledger_integrity(row)
        if not ledger_ok:
            if has_target_reference:
                found_integrity_failure = True
            else:
                integrity_logical_ids.add(logical_id)
            continue
        try:
            row_created = _parse_time(row.get("created_at"), "correction_parent_created_at")
            available, _reason = pit_availability(record_type, validated, anchor_at)
        except (ContractError, TypeError, ValueError):
            if has_target_reference:
                found_integrity_failure = True
            else:
                integrity_logical_ids.add(logical_id)
            continue
        if (not isinstance(row_created, datetime) or row_created > anchor
                or row.get("pit_available_at_ingest") is not True or not available):
            if has_target_reference:
                found_pit_exclusion = True
            continue
        if has_target_reference and identity_matches:
            matching_refs = [
                ref for ref in refs
                if isinstance(ref, dict) and ref.get("doc_id") == corrects_doc_id
            ]
            if (not callable(source_permission_resolver) or not matching_refs
                    or not any(source_permission_resolver(ref) is True for ref in matching_refs)):
                found_permission_failure = True
                continue
            target_logical_ids.add(logical_id)
        current = latest_by_logical_id.get(logical_id)
        if current is None or revision > current["revision"]:
            latest_by_logical_id[logical_id] = {
                "record_type": record_type,
                "record_id": logical_id,
                "revision": revision,
                "payload_sha256": row["payload_sha256"],
                "identity": row_identity,
                "evidence_refs": list(validated.get("evidence_refs", [])),
            }

    if found_integrity_failure or target_logical_ids.intersection(integrity_logical_ids):
        return {"status": "integrity_unverified", "reason": "matching_revision_failed_integrity_check"}
    if found_permission_failure:
        return {
            "status": "source_permission_unavailable",
            "reason": "corrected_source_permission_not_available_at_anchor",
        }
    matched_targets = [
        latest_by_logical_id[record_id]
        for record_id in sorted(target_logical_ids)
        if record_id in latest_by_logical_id and latest_by_logical_id[record_id]["identity"] == identity
    ]
    if len(matched_targets) == 1:
        latest_refs = matched_targets[0].get("evidence_refs", [])
        if (not isinstance(latest_refs, list) or not latest_refs
                or not callable(source_permission_resolver)
                or not all(source_permission_resolver(ref) is True for ref in latest_refs)):
            return {
                "status": "source_permission_unavailable",
                "reason": "parent_revision_source_permission_not_available_at_anchor",
            }
    if len(matched_targets) == 1:
        parent_ref = {key: matched_targets[0][key] for key in ("record_type", "record_id", "revision", "payload_sha256")}
        return {"status": "linked", "reason": None, "parent_ref": parent_ref}
    if len(matched_targets) > 1:
        return {"status": "ambiguous", "reason": "multiple_logical_records_match_corrected_source"}
    if target_logical_ids:
        return {"status": "identity_mismatch", "reason": "latest_asof_revision_identity_changed"}
    if found_pit_exclusion:
        return {"status": "not_available_at_anchor", "reason": "matching_revision_not_point_in_time_eligible"}
    if found_source_reference and not found_identity_match:
        return {"status": "identity_mismatch", "reason": "corrected_source_has_no_matching_event_identity"}
    return {"status": "not_found", "reason": "corrected_source_revision_not_found"}


def _resolve_source_document_withdrawal(
    notice_row: dict[str, Any], target_doc_id: Any, anchor_at: str,
    stored_rows: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Resolve one explicit source-document withdrawal without backdating it.

    The caller must have resolved project permission for the notice. Both the
    notice and target revision are independently checked here; callers append
    a new target status revision only for ``linked``. A withdrawal of another
    withdrawal is held because reinstatement semantics need a separate rule.
    """
    if target_doc_id is None:
        return {"status": "not_requested", "reason": None}
    if not isinstance(target_doc_id, str) or not target_doc_id.strip():
        return {"status": "invalid_reference", "reason": "withdraws_doc_id_must_be_nonempty_text"}
    if not isinstance(notice_row, dict) or not isinstance(notice_row.get("payload"), dict):
        return {"status": "integrity_unverified", "reason": "withdrawal_notice_row_invalid"}
    notice_payload = notice_row["payload"]
    try:
        notice = validate_record("source_document", notice_payload)
        notice_clock = _parse_time(anchor_at, "withdrawal_anchor_at")
    except (ContractError, TypeError, ValueError):
        return {"status": "integrity_unverified", "reason": "withdrawal_notice_or_anchor_invalid"}
    if (notice_row.get("record_type") != "source_document"
            or notice_row.get("record_id") != notice.get("doc_id")
            or notice_row.get("revision") != notice.get("revision")
            or notice_row.get("payload_sha256") != sha256_json(notice)
            or notice.get("withdraws_doc_id") != target_doc_id
            or target_doc_id == notice.get("doc_id")):
        return {"status": "integrity_unverified", "reason": "withdrawal_notice_identity_mismatch"}
    try:
        notice_recorded_at = _parse_time(notice_row.get("created_at"), "withdrawal_notice_created_at")
    except (ContractError, TypeError, ValueError):
        return {"status": "integrity_unverified", "reason": "withdrawal_notice_ledger_clock_invalid"}
    if (notice_row.get("pit_available_at_ingest") is not True
            or not isinstance(notice_clock, datetime)
            or not isinstance(notice_recorded_at, datetime)
            or notice_recorded_at > notice_clock
            or not document_eligibility(notice, anchor_at, "research")[0]):
        return {"status": "notice_not_available_at_anchor", "reason": "withdrawal_notice_not_pit_eligible"}
    ledger_ok, ledger_reason = KnowledgeGraphStore.record_ledger_integrity(notice_row)
    if not ledger_ok:
        return {"status": "integrity_unverified", "reason": f"withdrawal_notice_ledger_invalid:{ledger_reason}"}

    all_target_rows = [
        row for row in stored_rows
        if isinstance(row, dict) and row.get("record_id") == target_doc_id
    ]
    if not all_target_rows:
        return {"status": "not_found", "reason": "withdrawal_target_not_found"}
    eligible_rows = []
    future_rows = []
    for row in all_target_rows:
        try:
            created_at = _parse_time(row.get("created_at"), "withdrawal_target_created_at")
        except (ContractError, TypeError, ValueError):
            return {"status": "integrity_unverified", "reason": "withdrawal_target_ledger_clock_invalid"}
        if not isinstance(created_at, datetime):
            return {"status": "integrity_unverified", "reason": "withdrawal_target_ledger_clock_invalid"}
        if created_at > notice_clock:
            future_rows.append(row)
        else:
            ledger_ok, ledger_reason = KnowledgeGraphStore.record_ledger_integrity(row)
            if not ledger_ok:
                return {
                    "status": "integrity_unverified",
                    "reason": f"withdrawal_target_history_ledger_invalid:{ledger_reason}",
                }
            eligible_rows.append(row)
    if not eligible_rows:
        return {"status": "target_not_available_at_anchor", "reason": "withdrawal_target_has_no_asof_revision"}
    latest_row = max(eligible_rows, key=lambda row: int(row.get("revision", 0)) if isinstance(row.get("revision"), int) else -1)
    try:
        target = validate_record("source_document", latest_row.get("payload"))
    except (ContractError, TypeError):
        return {"status": "integrity_unverified", "reason": "withdrawal_target_contract_invalid"}
    if (latest_row.get("record_type") != "source_document"
            or latest_row.get("record_id") != target.get("doc_id")
            or latest_row.get("revision") != target.get("revision")
            or latest_row.get("payload_sha256") != sha256_json(target)):
        return {"status": "integrity_unverified", "reason": "withdrawal_target_hash_or_identity_mismatch"}
    ledger_ok, ledger_reason = KnowledgeGraphStore.record_ledger_integrity(latest_row)
    if not ledger_ok:
        return {"status": "integrity_unverified", "reason": f"withdrawal_target_ledger_invalid:{ledger_reason}"}
    if target.get("source_id") != notice.get("source_id"):
        return {"status": "source_mismatch", "reason": "cross_source_withdrawal_requires_explicit_trust_mapping"}
    if latest_row.get("pit_available_at_ingest") is not True or not pit_availability("source_document", target, anchor_at)[0]:
        return {"status": "target_not_available_at_anchor", "reason": "withdrawal_target_revision_not_pit_eligible"}
    if future_rows:
        # SQLite revisions are globally sequential. Do not append an older
        # as-of version after a later revision already exists in the ledger.
        return {"status": "target_revision_history_ahead", "reason": "cannot_append_retroactive_withdrawal_revision"}

    notice_ref = {
        "doc_id": notice["doc_id"], "source_id": notice["source_id"],
        "revision": notice["revision"], "payload_sha256": notice_row["payload_sha256"],
        "content_sha256": notice["content_sha256"],
    }
    if target.get("capture_status") == "retracted":
        if target.get("withdrawal_ref") == notice_ref:
            return {"status": "already_linked", "reason": None, "notice_ref": notice_ref}
        return {"status": "already_retracted", "reason": "target_has_a_different_or_unverified_withdrawal"}
    if target.get("capture_status") != "captured":
        return {"status": "target_not_captured", "reason": "only_a_captured_source_can_be_retracted"}
    if target.get("withdraws_doc_id") is not None:
        return {"status": "withdrawal_of_withdrawal_unsupported", "reason": "reinstatement_semantics_not_defined"}
    return {
        "status": "linked", "reason": None, "notice_ref": notice_ref,
        "target_row": latest_row, "target_payload": dict(target),
    }


def _resolve_source_document_reinstatement(
    notice_row: dict[str, Any], prior_withdrawal_doc_id: Any, anchor_at: str,
    stored_rows: Iterable[dict[str, Any]] | Any, *,
    source_permission_resolver: Any,
) -> dict[str, Any]:
    """Resolve a same-source reinstatement against the exact withdrawal chain.

    ``stored_rows`` may be a record-id iterator factory to avoid materializing
    the full archive, or an iterable used by isolated unit fixtures. A restore
    is append-only and is available only from the notice's own proven PIT time.
    """
    if not isinstance(prior_withdrawal_doc_id, str) or not prior_withdrawal_doc_id.strip():
        return {"status": "invalid_reference", "reason": "reinstates_withdrawal_doc_id_must_be_nonempty_text"}
    if not isinstance(notice_row, dict) or not isinstance(notice_row.get("payload"), dict):
        return {"status": "integrity_unverified", "reason": "reinstatement_notice_row_invalid"}
    try:
        notice = validate_record("source_document", notice_row["payload"])
        anchor = _parse_time(anchor_at, "reinstatement_anchor_at")
    except (ContractError, TypeError, ValueError):
        return {"status": "integrity_unverified", "reason": "reinstatement_notice_or_anchor_invalid"}
    if (notice_row.get("record_type") != "source_document"
            or notice_row.get("record_id") != notice.get("doc_id")
            or notice_row.get("revision") != notice.get("revision")
            or notice_row.get("payload_sha256") != sha256_json(notice)
            or notice.get("reinstates_withdrawal_doc_id") != prior_withdrawal_doc_id
            or notice.get("doc_id") == prior_withdrawal_doc_id):
        return {"status": "integrity_unverified", "reason": "reinstatement_notice_identity_mismatch"}
    try:
        notice_created = _parse_time(notice_row.get("created_at"), "reinstatement_notice_created_at")
    except (ContractError, TypeError, ValueError):
        return {"status": "integrity_unverified", "reason": "reinstatement_notice_ledger_clock_invalid"}
    notice_ledger_available, _ = KnowledgeGraphStore.record_pit_availability(notice_row, anchor_at)
    if (notice_row.get("pit_available_at_ingest") is not True
            or not isinstance(anchor, datetime) or not isinstance(notice_created, datetime)
            or notice_created > anchor
            or not notice_ledger_available
            or not document_eligibility(notice, anchor_at, "research")[0]):
        return {"status": "notice_not_available_at_anchor", "reason": "reinstatement_notice_not_pit_eligible"}

    if callable(stored_rows):
        rows_for_id = lambda record_id: list(stored_rows(record_id))
    else:
        all_rows = list(stored_rows)
        rows_for_id = lambda record_id: [
            row for row in all_rows
            if isinstance(row, dict) and row.get("record_id") == record_id
        ]

    def latest_asof(record_id: str, label: str) -> tuple[dict[str, Any] | None, str | None]:
        matches = rows_for_id(record_id)
        if not matches:
            return None, f"{label}_not_found"
        eligible: list[dict[str, Any]] = []
        future = False
        for row in matches:
            try:
                created_at = _parse_time(row.get("created_at"), f"{label}_created_at")
            except (ContractError, TypeError, ValueError):
                return None, f"{label}_ledger_clock_invalid"
            if not isinstance(created_at, datetime):
                return None, f"{label}_ledger_clock_invalid"
            if created_at > anchor:
                future = True
            else:
                ledger_ok, ledger_reason = KnowledgeGraphStore.record_ledger_integrity(row)
                if not ledger_ok:
                    return None, f"{label}_ledger_invalid:{ledger_reason}"
                eligible.append(row)
        if future:
            return None, f"{label}_revision_history_ahead"
        if not eligible:
            return None, f"{label}_not_available_at_anchor"
        return max(eligible, key=lambda row: int(row.get("revision", 0)) if isinstance(row.get("revision"), int) else -1), None

    prior_row, prior_error = latest_asof(prior_withdrawal_doc_id, "prior_withdrawal_notice")
    if prior_error:
        status = "not_found" if prior_error.endswith("not_found") else "integrity_unverified"
        if prior_error.endswith("not_available_at_anchor"):
            status = "not_available_at_anchor"
        return {"status": status, "reason": prior_error}
    try:
        prior_notice = validate_record("source_document", prior_row.get("payload"))
    except (ContractError, TypeError):
        return {"status": "integrity_unverified", "reason": "prior_withdrawal_notice_contract_invalid"}
    if (prior_row.get("record_type") != "source_document"
            or prior_row.get("record_id") != prior_notice.get("doc_id")
            or prior_row.get("revision") != prior_notice.get("revision")
            or prior_row.get("payload_sha256") != sha256_json(prior_notice)
            or prior_notice.get("capture_status") != "captured"
            or not isinstance(prior_notice.get("withdraws_doc_id"), str)
            or not prior_notice.get("withdraws_doc_id")):
        return {"status": "integrity_unverified", "reason": "prior_notice_is_not_an_active_withdrawal"}
    prior_available, _ = KnowledgeGraphStore.record_pit_availability(prior_row, anchor_at)
    if not prior_available or not document_eligibility(prior_notice, anchor_at, "research")[0]:
        return {"status": "not_available_at_anchor", "reason": "prior_withdrawal_notice_not_pit_eligible"}

    target_doc_id = prior_notice["withdraws_doc_id"]
    if target_doc_id in {prior_withdrawal_doc_id, notice["doc_id"]}:
        return {"status": "invalid_reference", "reason": "status_notice_chain_contains_self_reference"}
    if prior_notice.get("source_id") != notice.get("source_id"):
        return {"status": "source_mismatch", "reason": "cross_source_reinstatement_requires_explicit_trust_mapping"}

    target_row, target_error = latest_asof(target_doc_id, "reinstatement_target")
    if target_error:
        status = "not_found" if target_error.endswith("not_found") else "integrity_unverified"
        if target_error.endswith("not_available_at_anchor"):
            status = "target_not_available_at_anchor"
        return {"status": status, "reason": target_error}
    try:
        target = validate_record("source_document", target_row.get("payload"))
    except (ContractError, TypeError):
        return {"status": "integrity_unverified", "reason": "reinstatement_target_contract_invalid"}
    if (target_row.get("record_type") != "source_document"
            or target_row.get("record_id") != target.get("doc_id")
            or target_row.get("revision") != target.get("revision")
            or target_row.get("payload_sha256") != sha256_json(target)):
        return {"status": "integrity_unverified", "reason": "reinstatement_target_hash_or_identity_mismatch"}
    if target.get("source_id") != notice.get("source_id"):
        return {"status": "source_mismatch", "reason": "cross_source_reinstatement_requires_explicit_trust_mapping"}
    target_ledger_available, _ = KnowledgeGraphStore.record_pit_availability(target_row, anchor_at)
    if (target_row.get("pit_available_at_ingest") is not True or not target_ledger_available
            or not pit_availability("source_document", target, anchor_at)[0]):
        return {"status": "target_not_available_at_anchor", "reason": "reinstatement_target_revision_not_pit_eligible"}

    prior_precision = prior_notice.get("time_precision")
    notice_precision = notice.get("time_precision")
    if prior_precision != notice_precision or prior_precision not in {"instant", "date"}:
        return {"status": "time_order_unknown", "reason": "reinstatement_order_requires_comparable_notice_precision"}
    try:
        prior_published = _parse_time(prior_notice.get("published_at"), "prior_withdrawal_published_at", prior_precision == "date")
        reinstatement_published = _parse_time(notice.get("published_at"), "reinstatement_published_at", notice_precision == "date")
    except (ContractError, TypeError, ValueError):
        return {"status": "integrity_unverified", "reason": "status_notice_publication_clock_invalid"}
    if type(prior_published) is not type(reinstatement_published) or reinstatement_published <= prior_published:
        return {"status": "time_order_unproven", "reason": "reinstatement_notice_must_be_proven_after_withdrawal"}

    prior_ref = {
        "doc_id": prior_notice["doc_id"], "source_id": prior_notice["source_id"],
        "revision": prior_notice["revision"], "payload_sha256": prior_row["payload_sha256"],
        "content_sha256": prior_notice["content_sha256"],
    }
    reinstatement_ref = {
        "doc_id": notice["doc_id"], "source_id": notice["source_id"],
        "revision": notice["revision"], "payload_sha256": notice_row["payload_sha256"],
        "content_sha256": notice["content_sha256"],
    }
    expected_ref = {"prior_withdrawal": prior_ref, "reinstatement_notice": reinstatement_ref}
    if target.get("capture_status") == "captured":
        if target.get("reinstatement_ref") == expected_ref:
            return {"status": "already_linked", "reason": None, "target_doc_id": target_doc_id, "reinstatement_ref": expected_ref}
        return {"status": "already_captured", "reason": "target_is_not_retracted_by_the_referenced_notice"}
    if target.get("capture_status") != "retracted":
        return {"status": "target_not_retracted", "reason": "reinstatement_requires_a_retracted_target"}
    if target.get("withdrawal_ref") != prior_ref:
        return {"status": "withdrawal_parent_mismatch", "reason": "target_is_not_retracted_by_the_referenced_notice"}
    if not callable(source_permission_resolver):
        return {"status": "source_permission_unavailable", "reason": "reinstatement_source_permission_resolver_missing"}
    permission = source_permission_resolver(target)
    if (not isinstance(permission, dict)
            or permission.get("source_id") != target.get("source_id")
            or permission.get("dataset") != "company_documents"
            or permission.get("source_doc_id") != target_doc_id
            or permission.get("source_doc_revision") != target_row.get("revision")
            or permission.get("source_doc_payload_sha256") != target_row.get("payload_sha256")
            or permission.get("content_sha256") != target.get("content_sha256")
            or permission.get("review_evidence_sha256") != target.get("content_sha256")
            or permission.get("license_scope") != target.get("license_scope")):
        return {"status": "source_permission_unavailable", "reason": "reinstatement_target_permission_not_proven_asof_anchor"}
    try:
        permission_reviewed_at = _parse_time(permission.get("reviewed_at"), "reinstatement_permission_reviewed_at")
    except (ContractError, TypeError, ValueError):
        return {"status": "source_permission_unavailable", "reason": "reinstatement_target_permission_clock_invalid"}
    if (not isinstance(permission_reviewed_at, datetime)
            or permission_reviewed_at > anchor
            or permission_reviewed_at > _parse_time(target_row.get("created_at"), "reinstatement_target_created_at")
            or permission.get("license_scope") not in _ALLOWED_RESEARCH_SCOPES):
        return {"status": "source_permission_unavailable", "reason": "reinstatement_target_permission_not_proven_asof_anchor"}
    if not isinstance(target.get("raw_ref"), str) or not target.get("raw_ref"):
        return {"status": "raw_source_unavailable", "reason": "reinstatement_cannot_restore_missing_original_archive"}
    return {
        "status": "linked", "reason": None, "target_doc_id": target_doc_id,
        "target_row": target_row, "target_payload": dict(target),
        "prior_withdrawal_ref": prior_ref, "reinstatement_ref": expected_ref,
        "source_permission_ref": permission,
    }


class KnowledgeGraphResearchService:
    """All persistence is confined to the exact isolated `lab_tmp` store."""

    def __init__(self, store: KnowledgeGraphStore, *, semantic_index=None, shape_index=None, evidence_index=None, case_loader=None):
        if not isinstance(store, KnowledgeGraphStore):
            raise StorageBoundaryError("isolated_knowledge_graph_store_required")
        self.store = store
        self.case_loader = case_loader or StoredCaseLoader(store)
        self.evidence_index = evidence_index
        self.semantic_index = semantic_index or (PersistentSemanticCaseIndex(evidence_index, store, self.case_loader) if evidence_index is not None else None)
        self.shape_index = shape_index or StoredPriceShapeIndex(
            store, self.case_loader, calendar_resolver=self._trusted_market_calendar_range,
        )

    def rebuild_semantic_index_from_archives(self, *, candidate_namespace: str) -> dict[str, Any]:
        """Expose an isolated, non-activating rebuild from verified raw archives."""
        rebuild = getattr(self.evidence_index, "rebuild_from_archives", None)
        if not callable(rebuild):
            return {
                "status": "unavailable", "reason": "semantic_index_rebuild_not_configured",
                "candidate_only": True, "counts": {},
            }
        return rebuild(candidate_namespace=candidate_namespace)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")

    def _persist_raw(self, relative_dir: str, content: bytes, suffix: str) -> str:
        digest = hashlib.sha256(content).hexdigest()
        # Content-addressed flat layout avoids Windows MAX_PATH failures from
        # nesting a 64-character digest beneath another hashed directory.
        directory = self.store.root / "raw"
        self.store._reject_symlink_components(directory)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / digest
        self.store._reject_symlink_components(target)
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                raise StorageBoundaryError("raw_archive_hash_conflict")
        else:
            try:
                with target.open("xb") as handle:
                    handle.write(content)
                    handle.flush()
            except FileExistsError:
                if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                    raise StorageBoundaryError("raw_archive_concurrent_hash_conflict")
        return target.relative_to(self.store.root).as_posix()

    def _verify_raw_archive(self, source_document: dict[str, Any]) -> tuple[bool, str | None]:
        """Verify an archived source by safe path, regular-file, and content hash."""
        raw_ref = source_document.get("raw_ref") if isinstance(source_document, dict) else None
        expected_hash = source_document.get("content_sha256") if isinstance(source_document, dict) else None
        if not _raw_archive_reference_valid(raw_ref, expected_hash):
            return False, "raw_archive_reference_invalid"
        relative = PurePosixPath(raw_ref)
        target = self.store.root.joinpath(*relative.parts)
        try:
            self.store._reject_symlink_components(target)
            resolved = target.resolve(strict=True)
            resolved.relative_to(self.store.root)
            if not resolved.is_file():
                return False, "raw_archive_not_regular_file"
            content = resolved.read_bytes()
        except (OSError, ValueError, StorageBoundaryError):
            return False, "raw_archive_unavailable_or_outside_root"
        if hashlib.sha256(content).hexdigest() != expected_hash:
            return False, "raw_archive_hash_mismatch"
        return True, None

    def ingest_documents(self, documents: Iterable[dict[str, Any]], *, anchor_at: str, extractor_version: str, instruments: Iterable[dict[str, Any]] = (), entities: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
        rows = list(documents)
        catalog = list(instruments)
        entity_catalog = list(entities)
        prepared = []
        document_counts = {"requested": len(rows), "stored": 0, "raw_archived": 0, "failed": 0}
        document_errors: dict[str, int] = {}
        withdrawal_counts: Counter[str] = Counter()
        reinstatement_counts: Counter[str] = Counter()
        pending_withdrawals: list[tuple[dict[str, Any], str]] = []
        pending_reinstatements: list[tuple[dict[str, Any], str]] = []
        withdrawal_excluded_document_count = 0
        withdrawal_requested = sum(
            1 for item in rows
            if isinstance(item, dict) and isinstance(item.get("source_document"), dict)
            and item["source_document"].get("withdraws_doc_id") is not None
        )
        reinstatement_requested = sum(
            1 for item in rows
            if isinstance(item, dict) and isinstance(item.get("source_document"), dict)
            and item["source_document"].get("reinstates_withdrawal_doc_id") is not None
        )
        catalog_counts = {
            "instrument_requested": len(catalog), "instrument_stored": 0,
            "entity_requested": len(entity_catalog), "entity_stored": 0,
            "rejected": 0, "rejected_by_reason": {},
        }
        requested_chunks = indexed_chunks = rejected_chunks = 0
        indexing_failures: Counter[str] = Counter()
        index_chunk_errors: Counter[str] = Counter()
        indexed_pdf_pages: Counter[str] = Counter()
        for item in rows:
            if not isinstance(item, dict) or not isinstance(item.get("source_document"), dict) or not isinstance(item.get("content"), bytes):
                document_counts["failed"] += 1
                document_errors["document_request_invalid"] = document_errors.get("document_request_invalid", 0) + 1
                continue
            document = dict(item["source_document"])
            content = item["content"]
            if hashlib.sha256(content).hexdigest() != document.get("content_sha256"):
                document_counts["failed"] += 1
                document_errors["content_hash_mismatch"] = document_errors.get("content_hash_mismatch", 0) + 1
                continue
            try:
                # Store metadata first and resolve the reviewed permission before
                # copying source bytes into the immutable raw archive.
                incoming_record = validate_record("source_document", document)
                existing_record = self.store.get_record("source_document", incoming_record["doc_id"])
                if (existing_record is not None
                        and int(existing_record.get("revision", 0)) >= int(incoming_record.get("revision", 0))
                        and existing_record.get("payload", {}).get("content_sha256") == incoming_record.get("content_sha256")
                        and existing_record.get("payload", {}).get("source_id") == incoming_record.get("source_id")):
                    stored = existing_record
                    record = existing_record["payload"]
                else:
                    record = dict(incoming_record)
                    record.pop("raw_ref", None)
                    stored = self.store.append("source_document", record, pit_anchor_at=anchor_at)
                document_counts["stored"] += 1
                permission = self._resolve_source_permission(
                    record["source_id"], dataset="company_documents", as_of=anchor_at,
                    doc_id=record["doc_id"],
                )
                if permission is None:
                    document_errors["source_rights_not_reviewed_for_company_documents"] = document_errors.get("source_rights_not_reviewed_for_company_documents", 0) + 1
                    continue
                reviewed_record = self.store.get_record("source_document", record["doc_id"])
                if reviewed_record is None or reviewed_record.get("payload_sha256") != permission.get("source_doc_payload_sha256"):
                    document_errors["source_permission_revision_not_resolved"] = document_errors.get("source_permission_revision_not_resolved", 0) + 1
                    continue
                record = reviewed_record["payload"]
                if not record.get("raw_ref"):
                    archived_record = dict(record)
                    archived_record["revision"] = int(record["revision"]) + 1
                    archived_record["raw_ref"] = self._persist_raw(
                        str(record.get("source_id", "unknown")), content, "bin",
                    )
                    archived_record = validate_record("source_document", archived_record)
                    self.store.append("source_document", archived_record, pit_anchor_at=anchor_at)
                    permission = self._resolve_source_permission(
                        archived_record["source_id"], dataset="company_documents", as_of=anchor_at,
                        doc_id=archived_record["doc_id"],
                    )
                    reviewed_record = self.store.get_record("source_document", archived_record["doc_id"])
                    if (permission is None or reviewed_record is None
                            or reviewed_record.get("payload_sha256") != permission.get("source_doc_payload_sha256")):
                        document_errors["source_permission_revision_not_resolved"] = document_errors.get("source_permission_revision_not_resolved", 0) + 1
                        continue
                    record = reviewed_record["payload"]
                archive_valid, archive_reason = self._verify_raw_archive(record)
                if not archive_valid:
                    document_errors[archive_reason or "raw_archive_unverified"] = document_errors.get(archive_reason or "raw_archive_unverified", 0) + 1
                    continue
                document_counts["raw_archived"] += 1
                if record.get("withdraws_doc_id") is not None:
                    pending_withdrawals.append((reviewed_record, record["withdraws_doc_id"]))
                    reinstatement_counts["not_requested"] += 1
                elif record.get("reinstates_withdrawal_doc_id") is not None:
                    pending_reinstatements.append((reviewed_record, record["reinstates_withdrawal_doc_id"]))
                    withdrawal_counts["not_requested"] += 1
                else:
                    withdrawal_counts["not_requested"] += 1
                    reinstatement_counts["not_requested"] += 1
                prepared.append({"source_document": record, "content": content, "purpose": item.get("purpose", "research")})
                if self.evidence_index is not None:
                    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
                    indexed = self.evidence_index.index_document(
                        record, content, encoding=metadata.get("encoding", "utf-8"),
                        entity_ids=metadata.get("resolved_entity_ids", ()),
                    )
                    requested_chunks += int(indexed.get("requested_chunks", 0))
                    indexed_chunks += int(indexed.get("indexed", 0))
                    rejected_chunks += int(indexed.get("rejected", 0))
                    if isinstance(indexed.get("errors"), dict):
                        index_chunk_errors.update(indexed["errors"])
                    if isinstance(indexed.get("pdf_pages"), dict):
                        indexed_pdf_pages.update(indexed["pdf_pages"])
                    if indexed.get("status") != "complete" or indexed.get("rejected", 0):
                        indexing_failures[indexed.get("reason") or "semantic_index_incomplete"] += max(1, int(indexed.get("rejected", 0)))
                else:
                    indexing_failures["semantic_index_not_configured"] += 1
            except (OSError, StorageBoundaryError):
                document_counts["failed"] += 1
                document_errors["raw_archive_failed"] = document_errors.get("raw_archive_failed", 0) + 1
            except (ContractError, ValueError, TypeError):
                document_counts["failed"] += 1
                document_errors["source_document_or_store_invalid"] = document_errors.get("source_document_or_store_invalid", 0) + 1
        # Resolve only after the whole source batch has been archived so a
        # notice can point to another document in the same batch regardless
        # of caller ordering. Refuse multiple status changes to one target in
        # a batch: a same-batch order is not a substitute for an auditable
        # sequence of independently observed notices.
        pre_resolved_reinstatements: dict[str, dict[str, Any]] = {}
        status_actions_by_target: dict[str, set[tuple[str, str, str]]] = {}
        for action_notice_row, target_doc_id in pending_withdrawals:
            action_key = (
                str(action_notice_row.get("record_id", "")),
                str(action_notice_row.get("revision", "")),
                str(action_notice_row.get("payload_sha256", "")),
            )
            status_actions_by_target.setdefault(target_doc_id, set()).add(action_key)
        for notice_row, prior_notice_id in pending_reinstatements:
            reinstatement_result = _resolve_source_document_reinstatement(
                notice_row, prior_notice_id, anchor_at,
                lambda record_id: self.store.iter_records("source_document", record_id=record_id),
                source_permission_resolver=lambda target: resolve_source_permission_for_reinstatement(
                    self.store, target.get("source_id", ""),
                    dataset="company_documents", as_of=anchor_at,
                    doc_id=target.get("doc_id", ""),
                    content_sha256=target.get("content_sha256", ""),
                ),
            )
            if reinstatement_result.get("status") == "linked":
                archived, archive_reason = self._verify_raw_archive(reinstatement_result["target_payload"])
                if not archived:
                    reinstatement_result = {
                        "status": "raw_source_unavailable", "reason": archive_reason,
                        "target_doc_id": reinstatement_result.get("target_doc_id"),
                    }
            pre_resolved_reinstatements[notice_row["record_id"]] = reinstatement_result
            target_doc_id = reinstatement_result.get("target_doc_id")
            if isinstance(target_doc_id, str):
                action_key = (
                    str(notice_row.get("record_id", "")),
                    str(notice_row.get("revision", "")),
                    str(notice_row.get("payload_sha256", "")),
                )
                status_actions_by_target.setdefault(target_doc_id, set()).add(action_key)

        # Apply validated transitions before extraction. A conflicted action
        # remains in the report denominator and never changes source status.
        withdrawn_doc_ids: set[str] = set()
        for notice_row, target_doc_id in pending_withdrawals:
            if len(status_actions_by_target.get(target_doc_id, set())) > 1:
                withdrawal_result = {"status": "batch_status_action_conflict", "reason": "multiple_status_actions_for_target_in_one_batch"}
            else:
                withdrawal_result = _resolve_source_document_withdrawal(
                    notice_row, target_doc_id, anchor_at,
                    self.store.iter_records("source_document", record_id=target_doc_id),
                )
            withdrawal_status = withdrawal_result["status"]
            if withdrawal_status == "linked":
                notice_record = notice_row["payload"]
                target_payload = dict(withdrawal_result["target_payload"])
                target_payload["revision"] = int(withdrawal_result["target_row"]["revision"]) + 1
                target_payload["capture_status"] = "retracted"
                target_payload.pop("reinstatement_ref", None)
                target_payload["withdrawal_ref"] = withdrawal_result["notice_ref"]
                target_payload["status_changed_at"] = notice_record["published_at"]
                target_payload["status_time_precision"] = notice_record["time_precision"]
                target_metadata = dict(target_payload.get("metadata") or {})
                audit = list(target_metadata.get("withdrawal_audit", [])) if isinstance(target_metadata.get("withdrawal_audit"), list) else []
                audit.append({
                    "notice_doc_id": notice_record["doc_id"],
                    "notice_revision": notice_record["revision"],
                    "notice_payload_sha256": notice_row["payload_sha256"],
                    "status_changed_at": notice_record["published_at"],
                    "status_time_precision": notice_record["time_precision"],
                })
                target_metadata["withdrawal_audit"] = audit
                target_payload["metadata"] = target_metadata
                try:
                    self.store.append("source_document", target_payload, pit_anchor_at=anchor_at)
                    withdrawn_doc_ids.add(target_doc_id)
                except (ContractError, RevisionError, ValueError, TypeError, OSError, StorageBoundaryError):
                    withdrawal_status = "append_failed"
            withdrawal_counts[withdrawal_status] += 1
        reinstated_doc_ids: set[str] = set()
        for notice_row, prior_notice_id in pending_reinstatements:
            reinstatement_result = pre_resolved_reinstatements[notice_row["record_id"]]
            target_doc_id = reinstatement_result.get("target_doc_id")
            if isinstance(target_doc_id, str) and len(status_actions_by_target.get(target_doc_id, set())) > 1:
                reinstatement_status = "batch_status_action_conflict"
            else:
                reinstatement_status = reinstatement_result["status"]
            if reinstatement_status == "linked":
                notice_record = notice_row["payload"]
                target_payload = dict(reinstatement_result["target_payload"])
                target_payload["revision"] = int(reinstatement_result["target_row"]["revision"]) + 1
                target_payload["capture_status"] = "captured"
                target_payload.pop("withdrawal_ref", None)
                target_payload["reinstatement_ref"] = reinstatement_result["reinstatement_ref"]
                target_payload["status_changed_at"] = notice_record["published_at"]
                target_payload["status_time_precision"] = notice_record["time_precision"]
                target_metadata = dict(target_payload.get("metadata") or {})
                audit = list(target_metadata.get("reinstatement_audit", [])) if isinstance(target_metadata.get("reinstatement_audit"), list) else []
                audit.append({
                    "prior_withdrawal_doc_id": prior_notice_id,
                    "prior_withdrawal_revision": reinstatement_result["reinstatement_ref"]["prior_withdrawal"]["revision"],
                    "prior_withdrawal_payload_sha256": reinstatement_result["reinstatement_ref"]["prior_withdrawal"]["payload_sha256"],
                    "notice_doc_id": notice_record["doc_id"],
                    "notice_revision": notice_record["revision"],
                    "notice_payload_sha256": notice_row["payload_sha256"],
                    "status_changed_at": notice_record["published_at"],
                    "status_time_precision": notice_record["time_precision"],
                    "source_permission_ref": reinstatement_result["source_permission_ref"],
                })
                target_metadata["reinstatement_audit"] = audit
                target_payload["metadata"] = target_metadata
                try:
                    self.store.append("source_document", target_payload, pit_anchor_at=anchor_at)
                    reinstated_doc_ids.add(target_doc_id)
                except (ContractError, RevisionError, ValueError, TypeError, OSError, StorageBoundaryError):
                    reinstatement_status = "append_failed"
            reinstatement_counts[reinstatement_status] += 1
        if withdrawn_doc_ids:
            retained_prepared = [
                item for item in prepared
                if item["source_document"].get("doc_id") not in withdrawn_doc_ids
            ]
            withdrawal_excluded_document_count = len(prepared) - len(retained_prepared)
            prepared = retained_prepared

        # Reference catalogs can affect entity resolution and factor extraction.
        # Bind them to reviewed source evidence before making them visible to the
        # extractor; syntactic validity alone is not enough provenance.
        approved_catalog = []
        approved_entities = []
        for raw_record in catalog:
            reason = "instrument_catalog_record_invalid"
            try:
                record = validate_record("instrument", raw_record)
                permission = resolve_source_permission(
                    self.store, record["source_id"], dataset="instrument_master", as_of=anchor_at,
                )
                if permission is None:
                    reason = "instrument_catalog_source_permission_unverified"
                    raise ValueError(reason)
                record = validate_record("instrument", record)
                self.store.append("instrument", record, pit_anchor_at=anchor_at)
                approved_catalog.append(record)
                catalog_counts["instrument_stored"] += 1
            except (ContractError, ValueError, TypeError, OSError, StorageBoundaryError) as exc:
                catalog_counts["rejected"] += 1
                rejection = reason if str(exc) == reason else getattr(exc, "code", reason)
                catalog_counts["rejected_by_reason"][rejection] = catalog_counts["rejected_by_reason"].get(rejection, 0) + 1

        for raw_record in entity_catalog:
            reason = "entity_catalog_record_invalid"
            try:
                record = validate_record("entity", raw_record)
                source_refs = record.get("source_refs") or []
                if not source_refs:
                    reason = "entity_catalog_source_refs_missing"
                    raise ValueError(reason)
                bound_refs = []
                for source_ref in source_refs:
                    doc_id = source_ref.get("doc_id")
                    content_sha256 = source_ref.get("content_sha256")
                    if not isinstance(doc_id, str) or not isinstance(content_sha256, str):
                        reason = "entity_catalog_source_ref_invalid"
                        raise ValueError(reason)
                    source_row = self.store.get_record("source_document", doc_id)
                    source_payload = source_row.get("payload") if isinstance(source_row, dict) else None
                    if (not isinstance(source_payload, dict)
                            or source_payload.get("content_sha256") != content_sha256
                            or (source_ref.get("source_id") is not None
                                and source_ref.get("source_id") != source_payload.get("source_id"))):
                        reason = "entity_catalog_source_ref_mismatch"
                        raise ValueError(reason)
                    permission = resolve_source_permission(
                        self.store, source_payload.get("source_id", ""),
                        dataset="company_documents", as_of=anchor_at, doc_id=doc_id,
                    )
                    if permission is None:
                        reason = "entity_catalog_source_permission_unverified"
                        raise ValueError(reason)
                    bound_refs.append(source_ref)
                record["source_refs"] = bound_refs
                record = validate_record("entity", record)
                self.store.append("entity", record, pit_anchor_at=anchor_at)
                approved_entities.append(record)
                catalog_counts["entity_stored"] += 1
            except (ContractError, ValueError, TypeError, OSError, StorageBoundaryError) as exc:
                catalog_counts["rejected"] += 1
                rejection = reason if str(exc) == reason else getattr(exc, "code", reason)
                catalog_counts["rejected_by_reason"][rejection] = catalog_counts["rejected_by_reason"].get(rejection, 0) + 1

        extraction = extract_batch(
            prepared, anchor_at=anchor_at, extractor_version=extractor_version,
            instruments=approved_catalog, entities=approved_entities,
        )
        saved_events = 0
        saved_relations = 0
        save_errors: dict[str, int] = {}
        correction_counts: dict[str, Counter[str]] = {"event": Counter(), "relation": Counter()}
        correction_cache: dict[tuple[str, str, tuple[Any, ...]], dict[str, Any]] = {}
        source_by_doc = {item["source_document"]["doc_id"]: item["source_document"] for item in prepared}
        for document_result in extraction["documents"]:
            source_record = source_by_doc.get(document_result.get("doc_id"), {})
            corrects_doc_id = source_record.get("corrects_doc_id")

            def link_correction(record_type: str, candidate: dict[str, Any]) -> dict[str, Any]:
                counts = correction_counts[record_type]
                counts["candidate_slots"] += 1
                if corrects_doc_id is None:
                    result = {"status": "not_requested", "reason": None}
                elif not isinstance(corrects_doc_id, str) or not corrects_doc_id.strip():
                    counts["requested"] += 1
                    result = {"status": "invalid_reference", "reason": "corrects_doc_id_must_be_nonempty_text"}
                else:
                    counts["requested"] += 1
                    identity_fields = ("event_type", "subject_id") if record_type == "event" else ("subject_id", "predicate")
                    cache_key = (record_type, corrects_doc_id, tuple(candidate.get(field) for field in identity_fields))
                    if cache_key not in correction_cache:
                        def parent_source_permission_available(evidence: dict[str, Any]) -> bool:
                            evidence_doc_id = evidence.get("doc_id")
                            if not isinstance(evidence_doc_id, str) or not evidence_doc_id:
                                return False
                            permission = self._resolve_source_permission(
                                evidence.get("source_id", ""),
                                dataset="company_documents", as_of=anchor_at,
                                doc_id=evidence_doc_id,
                            )
                            return bool(
                                permission is not None
                                and permission.get("source_doc_id") == evidence_doc_id
                                and permission.get("content_sha256") == evidence.get("content_sha256")
                            )

                        correction_cache[cache_key] = _resolve_correction_target(
                            record_type, candidate, corrects_doc_id, anchor_at,
                            self.store.iter_records(record_type),
                            source_permission_resolver=parent_source_permission_available,
                        )
                    result = correction_cache[cache_key]
                counts[result["status"]] += 1
                metadata = candidate.get("metadata") if isinstance(candidate.get("metadata"), dict) else {}
                if result["status"] != "not_requested":
                    metadata["correction_link_status"] = result["status"]
                    if result.get("reason"):
                        metadata["correction_link_reason"] = result["reason"]
                    if result.get("parent_ref"):
                        metadata["correction_parent_ref"] = result["parent_ref"]
                    candidate["metadata"] = metadata
                return result

            for event in document_result.get("event_candidates", []):
                try:
                    link = link_correction("event", event)
                    if link["status"] == "linked":
                        parent = link["parent_ref"]
                        event.update({
                            "event_id": parent["record_id"], "revision": int(parent["revision"]) + 1,
                            "correction_of": parent["record_id"], "state": "corrected",
                        })
                    self.store.append("event", event, pit_anchor_at=anchor_at)
                    saved_events += 1
                except (ContractError, ValueError, TypeError):
                    save_errors["event_append_failed"] = save_errors.get("event_append_failed", 0) + 1
            for relation in document_result.get("relation_candidates", []):
                try:
                    link = link_correction("relation", relation)
                    if link["status"] == "linked":
                        parent = link["parent_ref"]
                        relation.update({
                            "relation_id": parent["record_id"], "revision": int(parent["revision"]) + 1,
                            "correction_of": parent["record_id"], "state": "corrected",
                        })
                    self.store.append("relation", relation, pit_anchor_at=anchor_at)
                    saved_relations += 1
                except (ContractError, ValueError, TypeError):
                    save_errors["relation_append_failed"] = save_errors.get("relation_append_failed", 0) + 1
        event_rows = [event for document_result in extraction["documents"] for event in document_result.get("event_candidates", [])]
        code_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        factor_result = candidate_definitions_from_events(event_rows, code_sha256=code_hash)
        saved_factor_candidates = 0
        for definition in factor_result["factor_definitions"]:
            prior = self.store.get_record("factor_definition", definition["factor_version_id"])
            if prior is not None:
                prior_payload = prior["payload"]
                refs = {sha256_json(ref): ref for ref in prior_payload.get("source_refs", [])}
                refs.update({sha256_json(ref): ref for ref in definition.get("source_refs", [])})
                definition["source_refs"] = [refs[key] for key in sorted(refs)]
                definition["knowledge_at"] = prior_payload["knowledge_at"]
                candidate_without_revision = {key: value for key, value in definition.items() if key != "revision"}
                prior_without_revision = {key: value for key, value in prior_payload.items() if key != "revision"}
                if candidate_without_revision == prior_without_revision:
                    continue
                definition["revision"] = prior["revision"] + 1
            try:
                self.store.append("factor_definition", definition, pit_anchor_at=anchor_at)
                saved_factor_candidates += 1
            except (ContractError, ValueError, TypeError):
                save_errors["factor_definition_append_failed"] = save_errors.get("factor_definition_append_failed", 0) + 1
        definition_by_factor = {}
        for definition in factor_result["factor_definitions"]:
            stored_definition = self.store.get_record("factor_definition", definition["factor_version_id"])
            if stored_definition is not None:
                definition_by_factor[definition["factor_id"]] = stored_definition["payload"]
        grouped_events: dict[tuple[str, str], list[dict[str, Any]]] = {}
        observation_excluded: Counter[str] = Counter()
        for event in event_rows:
            metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
            factor_id = metadata.get("factor_candidate_id")
            subject_id = event.get("subject_id")
            if not isinstance(factor_id, str) or factor_id not in definition_by_factor:
                observation_excluded["candidate_definition_missing"] += 1
                continue
            if not isinstance(subject_id, str) or not subject_id:
                observation_excluded["event_subject_unresolved"] += 1
                continue
            if not pit_availability("event", event, anchor_at)[0]:
                observation_excluded["event_time_unknown_or_after_anchor"] += 1
                continue
            grouped_events.setdefault((factor_id, subject_id), []).append(event)
        observations_created = 0
        for (factor_id, subject_id), factor_events in sorted(grouped_events.items()):
            available_values = []
            event_refs = []
            source_refs = []
            for event in factor_events:
                try:
                    available_value = _parse_time(event["first_seen_at"], "first_seen_at", event.get("time_precision") == "date")
                    if isinstance(available_value, date) and not isinstance(available_value, datetime):
                        available_value = datetime.combine(available_value + timedelta(days=1), time.min, tzinfo=ZoneInfo("Asia/Shanghai"))
                    available_values.append(available_value)
                    stored_event = self.store.get_record("event", event["event_id"], event["revision"])
                    if stored_event is None:
                        observation_excluded["event_record_missing"] += 1
                        continue
                    event_refs.append({"record_type": "event", "record_id": event["event_id"], "revision": event["revision"], "payload_sha256": stored_event["payload_sha256"]})
                    for evidence in event.get("evidence_refs", []):
                        if not isinstance(evidence, dict):
                            continue
                        stored_source = self.store.get_record("source_document", str(evidence.get("doc_id", "")))
                        if stored_source and stored_source["payload"].get("content_sha256") == evidence.get("content_sha256"):
                            source_refs.append({"record_type": "source_document", "record_id": stored_source["record_id"], "revision": stored_source["revision"], "payload_sha256": stored_source["payload_sha256"]})
                except (KeyError, ContractError, TypeError):
                    observation_excluded["event_first_seen_time_unknown"] += 1
            if not event_refs or not available_values:
                observation_excluded["factor_observation_inputs_incomplete"] += 1
                continue
            available_at = max(available_values).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            input_refs = sorted({sha256_json(ref): ref for ref in event_refs + source_refs}.values(), key=lambda ref: (ref["record_type"], ref["record_id"], ref["revision"]))
            try:
                observation = build_factor_observation(
                    definition_by_factor[factor_id], instrument_id=subject_id,
                    anchor_at=anchor_at, available_at=available_at, raw_value=True,
                    input_refs=input_refs, source_coverage_complete=False,
                )
                self.store.append("factor_observation", observation, pit_anchor_at=anchor_at)
                observations_created += 1
            except (ContractError, ValueError, TypeError):
                observation_excluded["factor_observation_append_failed"] += 1
        failure_reasons = []
        if document_errors:
            failure_reasons.extend(f"document:{key}" for key in document_errors)
        if catalog_counts["rejected"]:
            failure_reasons.append("catalog_records_rejected")
        if indexing_failures:
            failure_reasons.extend(f"semantic_index:{key}" for key in indexing_failures)
        if extraction.get("status") != "complete" or extraction.get("totals", {}).get("failed_or_held", 0):
            failure_reasons.append("event_extraction_incomplete")
        if save_errors:
            failure_reasons.extend(f"record_append:{key}" for key in save_errors)
        if observation_excluded:
            failure_reasons.extend(f"factor_observation:{key}" for key in observation_excluded)
        for record_type, counts in correction_counts.items():
            for link_status, count in counts.items():
                if count and link_status not in {"candidate_slots", "requested", "not_requested", "linked"}:
                    failure_reasons.append(f"correction_link:{record_type}:{link_status}")
        for link_status, count in withdrawal_counts.items():
            if count and link_status not in {"linked", "already_linked"}:
                failure_reasons.append(f"source_withdrawal:{link_status}")
        for link_status, count in reinstatement_counts.items():
            if count and link_status not in {"linked", "already_linked", "not_requested"}:
                failure_reasons.append(f"source_reinstatement:{link_status}")
        if not rows:
            status = "unavailable"
            failure_reasons.append("document_batch_empty")
        elif not prepared:
            status = "unavailable"
        elif (failure_reasons or document_counts["stored"] != len(rows)
                or len(prepared) + withdrawal_excluded_document_count != len(rows)):
            status = "partial"
        elif self.evidence_index is None or indexing_failures:
            status = "partial"
            failure_reasons.append("semantic_index_not_complete")
        else:
            status = "complete"
        return {
            "status": status, "reason_codes": sorted(set(failure_reasons)), "anchor_at": anchor_at,
            "documents": {
                **document_counts, "withdrawal_excluded": withdrawal_excluded_document_count,
                "errors": dict(sorted(document_errors.items())),
            },
            "catalog": catalog_counts,
            "extraction": extraction,
            "semantic_index": {
                "status": "unavailable" if self.evidence_index is None else ("partial" if indexing_failures else "complete"),
                "requested_chunks": requested_chunks,
                "indexed_chunks": indexed_chunks,
                "rejected_chunks": rejected_chunks,
                "chunk_errors": dict(sorted(index_chunk_errors.items())),
                "pdf_pages": dict(sorted(indexed_pdf_pages.items())),
                "index_version": getattr(self.evidence_index, "version", "unavailable"),
                "excluded_or_failed": dict(sorted(indexing_failures.items())),
            },
            "events_saved": saved_events,
            "correction_links": {
                record_type: dict(sorted(counts.items()))
                for record_type, counts in correction_counts.items()
            },
            "source_withdrawals": {
                "candidate_slots": len(rows),
                "requested": withdrawal_requested,
                "evaluated": sum(withdrawal_counts.values()),
                "not_evaluated": max(0, len(rows) - sum(withdrawal_counts.values())),
                "statuses": dict(sorted(withdrawal_counts.items())),
            },
            "source_reinstatements": {
                "candidate_slots": len(rows),
                "requested": reinstatement_requested,
                "evaluated": sum(reinstatement_counts.values()),
                "not_evaluated": max(0, len(rows) - sum(reinstatement_counts.values())),
                "statuses": dict(sorted(reinstatement_counts.items())),
                "reextraction_required": bool(reinstated_doc_ids),
            },
            "relations_requested": extraction.get("candidate_relations", 0),
            "relations_saved": saved_relations,
            "factor_candidates_registered": saved_factor_candidates,
            "factor_candidates_not_approved": saved_factor_candidates,
            "factor_observations_requested": len(grouped_events),
            "factor_observations_created": observations_created,
            "factor_observations_excluded": dict(sorted(observation_excluded.items())),
            "save_errors": dict(sorted(save_errors.items())),
        }

    def review_source_permission(
        self, doc_id: str, *, dataset: str, approved_for_research: bool,
        reviewer_ref: str, reason: str, evidence_sha256: str,
    ) -> dict[str, Any]:
        """Append a human-reviewed, dataset-scoped permission decision.

        This records the project-side review; it does not manufacture provider
        rights. The referenced captured source document must already declare a
        research-compatible scope and the review hash must match its content.
        """
        if dataset not in {"daily_ohlcv", "instrument_master", "market_calendar", "company_documents"}:
            return {"status": "unavailable", "reason": "source_dataset_not_supported"}
        if not isinstance(approved_for_research, bool):
            return {"status": "unavailable", "reason": "source_review_decision_required"}
        if not isinstance(reviewer_ref, str) or not reviewer_ref.strip() or not isinstance(reason, str) or not reason.strip():
            return {"status": "unavailable", "reason": "source_review_identity_and_reason_required"}
        source = self.store.get_record("source_document", doc_id)
        if source is None:
            return {"status": "unavailable", "reason": "source_document_not_found"}
        payload = dict(source["payload"])
        if payload.get("capture_status") != "captured" or payload.get("license_scope") not in {"internal_research", "internal_display", "redistribution"}:
            return {"status": "pending", "reason": "captured_research_scope_evidence_required"}
        if evidence_sha256 != payload.get("content_sha256"):
            return {"status": "unavailable", "reason": "source_review_evidence_hash_mismatch"}
        metadata = dict(payload.get("metadata") or {})
        audits = list(metadata.get("research_permission_audit", [])) if isinstance(metadata.get("research_permission_audit"), list) else []
        reviewed_at = self._now()
        audits.append({
            "dataset": dataset, "approved_for_research": approved_for_research,
            "reviewer_ref": reviewer_ref.strip(), "reason": reason.strip(),
            "review_evidence_sha256": evidence_sha256, "reviewed_at": reviewed_at,
        })
        metadata["research_permission_audit"] = audits
        payload["metadata"] = metadata
        payload["revision"] = int(source["revision"]) + 1
        try:
            stored = self.store.append("source_document", payload, pit_anchor_at=reviewed_at)
        except (ContractError, ValueError, TypeError, OSError, StorageBoundaryError) as exc:
            return {"status": "unavailable", "reason": f"source_permission_review_append_failed:{type(exc).__name__}"}
        return {"status": "appended", "source_doc_id": doc_id, "dataset": dataset, "approved_for_research": approved_for_research, "stored": stored}

    def _resolve_source_permission(
        self, source_id: str, *, dataset: str, as_of: str, doc_id: str | None = None,
    ) -> dict[str, Any] | None:
        return resolve_source_permission(
            self.store, source_id, dataset=dataset, as_of=as_of, doc_id=doc_id,
        )

    def import_scheduled_daily_snapshot(
        self, manifest_path: Path, *, profile: OHLCVProfile,
        instrument_id: str, code_map: dict[str, str], license_scope: str,
    ) -> dict[str, Any]:
        """Import one security/source slice from a verified local EOD artifact."""
        from data_store.eod_snapshot import read_snapshot_rows

        snapshot = read_snapshot_rows(manifest_path)
        return self._import_verified_scheduled_snapshot(
            snapshot, manifest_path, profile=profile, instrument_id=instrument_id,
            code_map=code_map, license_scope=license_scope,
        )

    def _import_verified_scheduled_snapshot(
        self, snapshot: dict[str, Any], manifest_path: Path, *, profile: OHLCVProfile,
        instrument_id: str, code_map: dict[str, str], license_scope: str,
    ) -> dict[str, Any]:
        """Internal collector bridge; caller must have verified the complete artifact."""
        manifest = snapshot["manifest"]
        anchor_day = datetime.strptime(manifest["anchor_date"], "%Y%m%d").date()
        if (manifest_path.parent.name != manifest["snapshot_id"]
                or manifest_path.parent.parent.name != anchor_day.strftime("%Y%m%d")):
            raise ValueError("scheduled_snapshot_manifest_identity_mismatch")
        collected_at = manifest["created_at"]
        if not isinstance(_parse_time(collected_at, "scheduled_snapshot_created_at"), datetime):
            raise ValueError("scheduled_snapshot_created_at_requires_instant")
        if profile.price_basis != "raw" or profile.volume_unit != "shares" or profile.amount_unit != "CNY":
            raise ValueError("scheduled_snapshot_requires_raw_canonical_units")
        if (profile.price_scale_to_cny, profile.volume_scale_to_shares, profile.amount_scale_to_cny) != (1, 1, 1):
            raise ValueError("scheduled_snapshot_scaling_invalid")
        code_field = profile.field_map["code"]
        rows = [
            row for row in snapshot["rows"] if isinstance(row, dict)
            and isinstance(row.get(code_field), str) and row[code_field] in code_map
            and row.get("source_id") == profile.source_id
        ]
        if any(row.get("adjustment_basis") != "raw" for row in rows):
            raise ValueError("scheduled_snapshot_row_basis_mismatch")
        day_field = profile.field_map["trade_date"]
        if any(datetime.strptime(row[day_field], profile.date_format).date() != anchor_day for row in rows):
            raise ValueError("scheduled_snapshot_row_anchor_mismatch")
        # This importer records one provider permission per bar. Reconciled
        # fields from another provider need their own field-level permission.
        if any(
            any(source != profile.source_id for source in row["field_sources"].values())
            for row in rows if isinstance(row.get("field_sources"), dict)
        ):
            return {"status": "pending", "reason": "scheduled_snapshot_field_source_permission_required",
                    "requested": len(rows), "accepted": 0, "rejected": len(rows)}
        if not rows:
            return {"status": "unavailable", "reason": "scheduled_snapshot_source_slice_empty",
                    "requested": 0, "accepted": 0, "rejected": 0}
        result = self.import_daily_bars(
            rows, profile=profile, collected_at=collected_at, instrument_id=instrument_id,
            code_map=code_map, license_scope=license_scope,
            scheduled_snapshot_ref={
                "snapshot_id": manifest["snapshot_id"],
                "input_sha256": manifest["input_sha256"],
                "created_at": collected_at,
            },
        )
        return {**result, "source_snapshot_id": manifest["snapshot_id"],
                "source_snapshot_input_sha256": manifest["input_sha256"]}

    def import_daily_bars(self, rows: Iterable[dict[str, Any]], *, profile: OHLCVProfile, collected_at: str, instrument_id: str, code_map: dict[str, str], license_scope: str,
                          scheduled_snapshot_ref: dict[str, str] | None = None) -> dict[str, Any]:
        input_rows = list(rows)
        if license_scope not in _ALLOWED_RESEARCH_SCOPES:
            return {"status": "unavailable", "reason": "license_scope_unknown_or_insufficient", "requested": len(input_rows), "accepted": 0, "rejected": len(input_rows)}
        permission = self._resolve_source_permission(profile.source_id, dataset="daily_ohlcv", as_of=collected_at)
        if permission is None or permission.get("license_scope") not in _ALLOWED_RESEARCH_SCOPES:
            return {"status": "pending", "reason": "source_rights_not_reviewed_for_daily_ohlcv", "source_id": profile.source_id, "requested": len(input_rows), "accepted": 0, "rejected": len(input_rows)}
        if license_scope != permission.get("license_scope"):
            return {"status": "unavailable", "reason": "caller_license_scope_does_not_match_reviewed_source_scope", "source_id": profile.source_id, "requested": len(input_rows), "accepted": 0, "rejected": len(input_rows)}
        raw_by_sha = {}
        for row in input_rows:
            try:
                raw_bytes = canonical_json(dict(row)).encode("utf-8")
                raw_by_sha[hashlib.sha256(raw_bytes).hexdigest()] = raw_bytes
            except (TypeError, ValueError):
                continue
        batch = normalize_batch(input_rows, profile, collected_at=collected_at, instrument_id=instrument_id, code_map=code_map)
        instrument_iter = getattr(self.store, "iter_records", None)
        try:
            catalog_rows = list(instrument_iter("instrument", record_id=instrument_id)) if callable(instrument_iter) else []
        except (ContractError, TypeError, ValueError, OSError):
            catalog_rows = []
        identity_excluded: Counter[str] = Counter()
        identity_bound_count = 0
        identity_refs_by_key: dict[tuple[int, str], dict[str, Any]] = {}
        instrument_permission_cache: dict[str, dict[str, Any] | None] = {}
        stored_bars: list[dict[str, Any]] = []
        saved, errors = 0, {}
        for bar in batch["bars"]:
            instrument_row, identity_reason = _resolve_instrument_row_for_bar(
                catalog_rows, instrument_id=instrument_id, bar=bar, anchor_at=collected_at,
            )
            if instrument_row is None:
                identity_excluded[identity_reason] += 1
                continue
            instrument_payload = instrument_row["payload"]
            instrument_source_id = instrument_payload.get("source_id", "")
            if instrument_source_id not in instrument_permission_cache:
                instrument_permission_cache[instrument_source_id] = self._resolve_source_permission(
                    instrument_source_id, dataset="instrument_master", as_of=collected_at,
                )
            instrument_permission = instrument_permission_cache[instrument_source_id]
            if (instrument_permission is None
                    or instrument_permission.get("license_scope") not in _ALLOWED_RESEARCH_SCOPES):
                identity_excluded["instrument_catalog_source_rights_not_reviewed"] += 1
                continue
            identity_bound_count += 1
            instrument_ref = {
                "record_type": "instrument", "record_id": instrument_id,
                "revision": instrument_row.get("revision"),
                "payload_sha256": instrument_row.get("payload_sha256"),
            }
            identity_refs_by_key[(instrument_ref["revision"], instrument_ref["payload_sha256"])] = instrument_ref
            metadata = dict(bar.get("metadata") or {})
            metadata["source_permission_ref"] = permission
            if scheduled_snapshot_ref is not None:
                metadata["scheduled_snapshot_ref"] = dict(scheduled_snapshot_ref)
            metadata["instrument_ref"] = instrument_ref
            metadata["instrument_source_permission_ref"] = instrument_permission
            bar["metadata"] = metadata
            bar["row_sha256"] = sha256_json({key: value for key, value in bar.items() if key != "row_sha256"})
            raw_sha = bar.get("metadata", {}).get("raw_row_sha256")
            raw_bytes = raw_by_sha.get(raw_sha)
            if raw_bytes is None:
                errors["raw_market_archive_missing"] = errors.get("raw_market_archive_missing", 0) + 1
                continue
            try:
                self._persist_raw(profile.source_id, raw_bytes, "json")
            except (ValueError, OSError, StorageBoundaryError):
                errors["raw_market_archive_failed"] = errors.get("raw_market_archive_failed", 0) + 1
                continue
            try:
                self.store.append("bar", bar, pit_anchor_at=collected_at)
                saved += 1
                stored_bars.append(bar)
            except (ContractError, ValueError, TypeError):
                errors["bar_append_failed"] = errors.get("bar_append_failed", 0) + 1
        excluded = Counter(batch.get("excluded", {}))
        excluded.update(identity_excluded)
        normalized_count = batch["accepted"]
        excluded.update(errors)
        total_rejected = batch["requested"] - saved
        result_status = "complete" if total_rejected == 0 else ("partial" if saved else "unavailable")
        return {
            **batch, "status": result_status, "normalized": normalized_count,
            "accepted": saved, "rejected": total_rejected,
            "excluded": dict(sorted(excluded.items())), "bars": stored_bars,
            "identity_binding": {
                "requested": normalized_count, "accepted": identity_bound_count,
                "rejected": sum(identity_excluded.values()),
                "not_evaluated": batch["rejected"],
                "excluded": dict(sorted(identity_excluded.items())),
                "instrument_refs": [identity_refs_by_key[key] for key in sorted(identity_refs_by_key)],
            },
            "stored": saved, "source_permission_ref": permission,
            "store_errors": dict(sorted(errors.items())),
        }

    def import_market_calendar(self, calendar: dict[str, Any]) -> dict[str, Any]:
        """Append a research calendar only when its captured source is licensed and hash-linked."""
        try:
            record = validate_record("market_calendar", calendar)
            expected_id = sha256_json({
                "exchange": record["exchange"], "start_date": record["start_date"],
                "end_date": record["end_date"], "open_sessions": record["open_sessions"],
                "source_id": record["source_id"], "source_doc_id": record["source_doc_id"],
                "source_doc_revision": record["source_doc_revision"],
                "source_doc_payload_sha256": record["source_doc_payload_sha256"],
                "content_sha256": record["content_sha256"],
            })
            if record["calendar_id"] != expected_id:
                return {"status": "unavailable", "reason": "calendar_id_content_mismatch"}
            source = self.store.get_record("source_document", record["source_doc_id"], record["source_doc_revision"])
            if source is None or source.get("payload_sha256") != record["source_doc_payload_sha256"]:
                return {"status": "unavailable", "reason": "calendar_source_document_hash_mismatch"}
            source_payload = source["payload"]
            if source_payload.get("source_id") != record["source_id"] or source_payload.get("content_sha256") != record["content_sha256"]:
                return {"status": "unavailable", "reason": "calendar_source_identity_or_content_mismatch"}
            permission = self._resolve_source_permission(
                record["source_id"], dataset="market_calendar", as_of=record["collected_at"],
                doc_id=record["source_doc_id"],
            )
            if permission is None or permission.get("source_doc_payload_sha256") != record["source_doc_payload_sha256"]:
                return {"status": "pending", "reason": "market_calendar_source_rights_not_reviewed"}
            metadata = dict(record.get("metadata") or {})
            metadata["source_permission_ref"] = permission
            record["metadata"] = metadata
            stored = self.store.append("market_calendar", record, pit_anchor_at=record["collected_at"])
            return {"status": "appended", "calendar_id": record["calendar_id"], "stored": stored}
        except (ContractError, TypeError, ValueError, OSError, StorageBoundaryError) as exc:
            return {"status": "unavailable", "reason": f"market_calendar_rejected:{type(exc).__name__}"}

    def _trusted_market_calendar_range(
        self, *, exchange: str, start_day: date, end_day: date, as_of: str,
    ) -> tuple[list[str] | None, dict[str, Any] | None, str | None]:
        """Resolve a complete, licensed, immutable calendar covering a date range."""
        try:
            cutoff = _parse_time(as_of, "calendar_as_of")
        except (ContractError, TypeError, ValueError):
            return None, None, "market_calendar_cutoff_invalid"
        if not isinstance(cutoff, datetime):
            return None, None, "market_calendar_cutoff_invalid"
        candidates = []
        calendar_iter = getattr(self.store, "iter_records", None)
        rows = (calendar_iter("market_calendar", exchange=exchange)
                if callable(calendar_iter) else self.store.list_records("market_calendar"))
        for row in rows:
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            if payload.get("exchange") != exchange or payload.get("coverage_status") != "complete":
                continue
            try:
                payload = validate_record("market_calendar", payload)
                if (row.get("record_id") != payload.get("calendar_id")
                        or row.get("payload_sha256") != sha256_json(payload)):
                    continue
                if date.fromisoformat(payload["start_date"]) > start_day or date.fromisoformat(payload["end_date"]) < end_day:
                    continue
                collected = _parse_time(payload["collected_at"], "calendar_collected_at")
                written = _parse_time(row.get("created_at"), "calendar_record_created_at")
            except (KeyError, ContractError, TypeError, ValueError):
                continue
            if not isinstance(collected, datetime) or not isinstance(written, datetime) or collected > cutoff or written > cutoff:
                continue
            ledger_available, _ = KnowledgeGraphStore.record_pit_availability(row, as_of)
            if not ledger_available:
                continue
            source = self.store.get_record(
                "source_document", payload.get("source_doc_id", ""), payload.get("source_doc_revision"),
            )
            if source is None or source.get("payload_sha256") != payload.get("source_doc_payload_sha256"):
                continue
            source_payload = source.get("payload") if isinstance(source.get("payload"), dict) else {}
            if source_payload.get("source_id") != payload.get("source_id") or source_payload.get("content_sha256") != payload.get("content_sha256"):
                continue
            permission = self._resolve_source_permission(
                payload.get("source_id", ""), dataset="market_calendar", as_of=as_of,
                doc_id=payload.get("source_doc_id"),
            )
            if permission is None or permission.get("source_doc_payload_sha256") != payload.get("source_doc_payload_sha256"):
                continue
            sessions = [day for day in payload.get("open_sessions", []) if start_day.isoformat() <= day <= end_day.isoformat()]
            candidates.append((sessions, row, payload))
        if not candidates:
            return None, None, "trusted_market_calendar_missing_or_incomplete"
        schedules = {tuple(item[0]) for item in candidates}
        if len(schedules) != 1:
            return None, None, "trusted_market_calendar_conflict"
        sessions = list(next(iter(schedules)))
        chosen = max(candidates, key=lambda item: (item[2]["collected_at"], item[1]["created_at"], item[1]["payload_sha256"]))
        ref = {
            "record_type": "market_calendar", "record_id": chosen[1]["record_id"],
            "revision": chosen[1]["revision"], "payload_sha256": chosen[1]["payload_sha256"],
            "source_doc_id": chosen[2]["source_doc_id"],
            "source_doc_revision": chosen[2]["source_doc_revision"],
            "source_doc_payload_sha256": chosen[2]["source_doc_payload_sha256"],
            "exchange": exchange, "start_date": start_day.isoformat(), "end_date": end_day.isoformat(),
        }
        return sessions, ref, None

    def _trusted_market_sessions(
        self, *, exchange: str, start_day: date, end_day: date, as_of: str,
    ) -> tuple[list[str] | None, dict[str, Any] | None, str | None]:
        """Resolve a PIT calendar when both label endpoints must be open sessions."""
        sessions, ref, reason = self._trusted_market_calendar_range(
            exchange=exchange, start_day=start_day, end_day=end_day, as_of=as_of,
        )
        if sessions is None or start_day.isoformat() not in sessions or end_day.isoformat() not in sessions:
            return None, None, reason or "trusted_market_calendar_endpoints_not_open_sessions"
        return sessions, ref, None

    def search_cases(self, *, instrument_id: str, anchor_at: str, semantic_query: Any, shape_query: Any, semantic_query_sha256: str, shape_query_sha256: str, sampling_seed: int, current_direction: str, policy: RetrievalPolicy) -> dict[str, Any]:
        result = retrieve_cases(
            instrument_id=instrument_id, anchor_at=anchor_at,
            semantic_query=semantic_query, shape_query=shape_query,
            semantic_index=self.semantic_index, shape_index=self.shape_index,
            load_case=self.case_loader, current_direction=current_direction,
            policy=policy, semantic_query_sha256=semantic_query_sha256,
            shape_query_sha256=shape_query_sha256, sampling_seed=sampling_seed,
        )
        record = to_retrieval_record(result)
        stored = self.store.append("retrieval_run", record, pit_anchor_at=anchor_at)
        result["stored_retrieval"] = stored
        return result

    def _validate_input_refs(
        self, input_refs: Any, anchor_at: str, instrument_id: str, *,
        latest_asof_records: dict[tuple[str, str], dict[str, Any]] | None = None,
    ) -> tuple[bool, list[str]]:
        if not isinstance(input_refs, list) or not input_refs:
            return False, ["input_refs_missing"]
        if not isinstance(instrument_id, str) or not instrument_id:
            return False, ["instrument_id_missing"]
        reasons = []
        allowed = {"source_document", "instrument", "entity", "event", "relation", "bar", "market_calendar", "factor_observation", "retrieval_run"}
        try:
            cutoff = _parse_time(anchor_at, "input_reference_anchor")
        except (ContractError, TypeError, ValueError):
            return False, ["input_reference_anchor_invalid"]
        latest_asof = latest_asof_records if isinstance(latest_asof_records, dict) else {}

        def latest_record_asof(kind: str, record_id: str) -> dict[str, Any] | None:
            key = (kind, record_id)
            if kind not in allowed:
                return None
            iterator = getattr(self.store, "iter_records", None)
            rows = (iterator(kind, record_id=record_id)
                    if callable(iterator) else self.store.list_records(kind))
            latest = None
            invalid_clock_or_revision = False
            for ledger_row in rows:
                if not isinstance(ledger_row, dict) or ledger_row.get("record_id") != record_id:
                    continue
                try:
                    recorded_at = _parse_time(ledger_row.get("created_at"), "input_record_ledger_time")
                except (ContractError, TypeError, ValueError):
                    invalid_clock_or_revision = True
                    continue
                if recorded_at > cutoff:
                    continue
                revision = ledger_row.get("revision")
                if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
                    invalid_clock_or_revision = True
                    continue
                if latest is None or latest.get("revision", 0) < revision:
                    latest = ledger_row
            if invalid_clock_or_revision or latest is None:
                latest = None
            else:
                row_available, _ = KnowledgeGraphStore.record_pit_availability(latest, anchor_at)
                if not row_available:
                    latest = None
            if key in latest_asof:
                indexed = latest_asof[key]
                if (not isinstance(indexed, dict) or latest is None
                        or indexed.get("record_id") != latest.get("record_id")
                        or indexed.get("revision") != latest.get("revision")
                        or indexed.get("payload_sha256") != latest.get("payload_sha256")):
                    latest = None
            latest_asof[key] = latest
            return latest

        def resolves_asof(ref: dict[str, Any], kind: str, record_id: str, revision: int) -> bool:
            ledger = latest_record_asof(kind, record_id)
            return bool(ledger and ledger.get("revision") == revision and ledger.get("payload_sha256") == ref.get("payload_sha256"))

        explicit_source_doc_ids = {
            ref.get("record_id") for ref in input_refs
            if isinstance(ref, dict) and ref.get("record_type") == "source_document"
            and isinstance(ref.get("record_id"), str)
        }
        source_text_cache: dict[str, tuple[str | None, str | None]] = {}
        source_bytes_cache: dict[str, bytes] = {}
        source_pdf_cache: dict[str, dict[str, Any]] = {}

        def archived_source_text(doc_id: str) -> tuple[str | None, str | None]:
            """Load only a hash-verified regular file beneath the isolated raw archive."""
            if doc_id in source_text_cache:
                return source_text_cache[doc_id]
            source_row = latest_record_asof("source_document", doc_id)
            source_payload = source_row.get("payload") if isinstance(source_row, dict) else None
            raw_ref = source_payload.get("raw_ref") if isinstance(source_payload, dict) else None
            expected_hash = source_payload.get("content_sha256") if isinstance(source_payload, dict) else None
            if not _raw_archive_reference_valid(raw_ref, expected_hash):
                result = (None, "input_evidence_raw_archive_missing_or_invalid")
                source_text_cache[doc_id] = result
                return result
            relative = PurePosixPath(raw_ref)
            target = self.store.root.joinpath(*relative.parts)
            try:
                self.store._reject_symlink_components(target)
                resolved = target.resolve(strict=True)
                resolved.relative_to(self.store.root)
                if not resolved.is_file():
                    raise OSError("raw_archive_not_regular_file")
                raw_content = resolved.read_bytes()
            except (OSError, ValueError, StorageBoundaryError):
                result = (None, "input_evidence_raw_archive_unreadable_or_outside_root")
                source_text_cache[doc_id] = result
                return result
            if hashlib.sha256(raw_content).hexdigest() != expected_hash:
                result = (None, "input_evidence_raw_archive_hash_mismatch")
                source_text_cache[doc_id] = result
                return result
            source_bytes_cache[doc_id] = raw_content
            metadata = source_payload.get("metadata") if isinstance(source_payload.get("metadata"), dict) else {}
            if b"%PDF-" in raw_content[:1024]:
                parsed_pdf = parse_pdf_document(raw_content)
                if parsed_pdf.get("status") not in {"complete", "partial"} or not isinstance(parsed_pdf.get("text"), str):
                    result = (None, f"input_evidence_{parsed_pdf.get('reason') or 'pdf_text_unavailable'}")
                    source_text_cache[doc_id] = result
                    return result
                source_pdf_cache[doc_id] = parsed_pdf
                decoded = parsed_pdf["text"]
            else:
                encoding = metadata.get("encoding", "utf-8")
                if not isinstance(encoding, str) or encoding.lower() not in {"utf-8", "utf8", "utf-8-sig", "gb18030", "gbk"}:
                    result = (None, "input_evidence_source_encoding_unsupported")
                    source_text_cache[doc_id] = result
                    return result
                try:
                    decoded = raw_content.decode(encoding, errors="strict")
                except (UnicodeDecodeError, LookupError):
                    result = (None, "input_evidence_source_decode_failed")
                    source_text_cache[doc_id] = result
                    return result
            result = (decoded, None)
            source_text_cache[doc_id] = result
            return result

        def validate_evidence_span(evidence: dict[str, Any]) -> None:
            doc_id = evidence.get("doc_id")
            if not isinstance(doc_id, str) or not doc_id:
                reasons.append("input_evidence_source_id_invalid")
                return
            text, failure = archived_source_text(doc_id)
            if failure is not None or text is None:
                reasons.append(failure or "input_evidence_raw_archive_unavailable")
                return
            source_row = latest_record_asof("source_document", doc_id)
            source_payload = source_row.get("payload") if isinstance(source_row, dict) else None
            if (not isinstance(source_payload, dict)
                    or evidence.get("source_id") != source_payload.get("source_id")
                    or evidence.get("content_sha256") != source_payload.get("content_sha256")):
                reasons.append("input_evidence_source_identity_mismatch")
                return
            start, end = evidence.get("start_char"), evidence.get("end_char")
            matched_text = evidence.get("matched_text")
            matched_hash = evidence.get("matched_text_sha256")
            if (isinstance(start, bool) or not isinstance(start, int) or isinstance(end, bool)
                    or not isinstance(end, int) or start < 0 or end <= start or end > len(text)):
                reasons.append("input_evidence_span_invalid")
                return
            if not isinstance(matched_text, str) or not matched_text or not isinstance(matched_hash, str):
                reasons.append("input_evidence_excerpt_missing")
                return
            actual = text[start:end]
            if (actual.strip() != matched_text
                    or hashlib.sha256(matched_text.encode("utf-8")).hexdigest() != matched_hash):
                reasons.append("input_evidence_excerpt_mismatch")
                return
            if doc_id in source_pdf_cache:
                if any(field in evidence for field in ("source_byte_start", "source_byte_end", "source_byte_encoding")):
                    reasons.append("input_evidence_pdf_container_byte_offset_forbidden")
                    return
                page_valid, page_reason = verify_pdf_page_span(source_pdf_cache[doc_id], evidence)
                if (not page_valid or evidence.get("source_byte_location_status") != "unknown"
                        or evidence.get("source_byte_location_reason") != "pdf_container_object_offsets_not_supported"):
                    reasons.append(f"input_evidence_{page_reason if not page_valid else 'pdf_byte_location_status_mismatch'}")
                    return
            elif any(field in evidence for field in (
                "pdf_page_number", "pdf_page_text_sha256", "pdf_page_start_char",
                "pdf_page_end_char", "pdf_parser_id", "pdf_parser_version", "pdf_extraction_version",
            )):
                reasons.append("input_evidence_non_pdf_has_pdf_page_citation")
                return
            if any(field in evidence for field in ("source_byte_start", "source_byte_end", "source_byte_encoding")):
                metadata = source_payload.get("metadata") if isinstance(source_payload.get("metadata"), dict) else {}
                valid_bytes, byte_reason = validate_source_byte_span(
                    evidence, text, source_bytes_cache.get(doc_id, b""), metadata.get("encoding", "utf-8"),
                )
                if not valid_bytes:
                    reasons.append(f"input_evidence_{byte_reason}")

        def validate_semantic_chunk(evidence: dict[str, Any], retrieval_payload: dict[str, Any]) -> None:
            """Bind a RAG hit to an as-of vector point and the exact archived text span."""
            doc_id = evidence.get("doc_id")
            if not isinstance(doc_id, str) or not doc_id:
                reasons.append("input_retrieval_semantic_evidence_ref_invalid")
                return
            text, failure = archived_source_text(doc_id)
            if failure is not None or text is None:
                reasons.append(failure or "input_retrieval_raw_archive_unavailable")
                return
            source_row = latest_record_asof("source_document", doc_id)
            source_payload = source_row.get("payload") if isinstance(source_row, dict) else None
            source_hash = source_row.get("payload_sha256") if isinstance(source_row, dict) else None
            if (not isinstance(source_payload, dict)
                    or evidence.get("source_id") != source_payload.get("source_id")
                    or evidence.get("content_sha256") != source_payload.get("content_sha256")
                    or evidence.get("source_payload_sha256") != source_hash):
                reasons.append("input_retrieval_semantic_source_identity_mismatch")
                return
            start, end = evidence.get("char_start"), evidence.get("char_end")
            if (isinstance(start, bool) or not isinstance(start, int) or isinstance(end, bool)
                    or not isinstance(end, int) or start < 0 or end <= start or end > len(text)):
                reasons.append("input_retrieval_semantic_span_invalid")
                return
            actual = text[start:end].strip()
            text_hash = hashlib.sha256(actual.encode("utf-8")).hexdigest()
            if doc_id in source_pdf_cache:
                pdf_evidence = {
                    **evidence, "start_char": start, "end_char": end,
                }
                page_valid, page_reason = verify_pdf_page_span(source_pdf_cache[doc_id], pdf_evidence)
                if not page_valid:
                    reasons.append(f"input_retrieval_semantic_{page_reason}")
                    return
                if any(field in evidence for field in ("source_byte_start", "source_byte_end", "source_byte_encoding")):
                    reasons.append("input_retrieval_semantic_pdf_container_byte_offset_forbidden")
                    return
            elif any(field in evidence for field in (
                "pdf_page_number", "pdf_page_text_sha256", "pdf_page_start_char",
                "pdf_page_end_char", "pdf_parser_id", "pdf_parser_version", "pdf_extraction_version",
            )):
                reasons.append("input_retrieval_semantic_non_pdf_has_pdf_page_citation")
                return
            point_id, point_hash = evidence.get("point_id"), evidence.get("point_sha256")
            basis_id = evidence.get("point_basis_id")
            model_version, model_hash = evidence.get("embedding_model_version"), evidence.get("embedding_model_sha256")
            namespace, chunk_index = evidence.get("namespace"), evidence.get("chunk_index")
            indexed_at, index_version = evidence.get("indexed_at"), evidence.get("index_version")
            is_sha256 = lambda value: isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)
            if (not is_sha256(point_id) or not is_sha256(point_hash) or not is_sha256(basis_id)
                    or not is_sha256(model_hash) or not isinstance(model_version, str) or not model_version
                    or not isinstance(namespace, str) or not namespace
                    or isinstance(chunk_index, bool) or not isinstance(chunk_index, int) or chunk_index < 0
                    or not isinstance(index_version, str) or index_version != retrieval_payload.get("semantic_index_version")
                    or not isinstance(indexed_at, str) or not is_sha256(evidence.get("text_sha256"))
                    or text_hash != evidence.get("text_sha256")):
                reasons.append("input_retrieval_semantic_point_identity_invalid")
                return
            try:
                point_clock = _parse_time(indexed_at, "semantic_point_indexed_at")
            except (ContractError, TypeError, ValueError):
                reasons.append("input_retrieval_semantic_point_clock_invalid")
                return
            if point_clock > cutoff:
                reasons.append("input_retrieval_semantic_point_after_anchor")
                return
            expected_basis = sha256_json({
                "doc_id": doc_id, "revision": source_payload.get("revision"),
                "chunk_index": chunk_index, "text_sha256": evidence.get("text_sha256"),
                "model_version": model_version, "model_sha256": model_hash,
                "namespace": namespace,
            })
            if basis_id != expected_basis or point_id != sha256_json({"point_basis_id": basis_id, "indexed_at": indexed_at}):
                reasons.append("input_retrieval_semantic_point_hash_mismatch")
                return
            display_allowed = evidence.get("display_allowed")
            if not isinstance(display_allowed, bool):
                reasons.append("input_retrieval_semantic_display_scope_invalid")
                return
            if display_allowed:
                display_eligible, display_reason = document_eligibility(source_payload, anchor_at, "display")
                if not display_eligible:
                    reasons.append(f"input_retrieval_semantic_display_not_eligible:{display_reason}")
                elif evidence.get("text") != actual:
                    reasons.append("input_retrieval_semantic_display_text_mismatch")
            elif evidence.get("text") is not None:
                reasons.append("input_retrieval_semantic_display_scope_mismatch")

        def validate_evidence_source(doc_id: Any, expected_content_sha256: Any = None) -> None:
            if not isinstance(doc_id, str) or not doc_id:
                reasons.append("input_evidence_source_id_invalid")
                return
            if doc_id not in explicit_source_doc_ids:
                reasons.append("input_evidence_source_reference_missing")
                return
            source = latest_record_asof("source_document", doc_id)
            if source is None:
                reasons.append("input_evidence_source_not_available_asof_anchor")
                return
            payload = source.get("payload") if isinstance(source.get("payload"), dict) else {}
            if expected_content_sha256 is not None and payload.get("content_sha256") != expected_content_sha256:
                reasons.append("input_evidence_source_content_hash_mismatch")
                return
            permission = self._resolve_source_permission(
                payload.get("source_id", ""), dataset="company_documents",
                as_of=anchor_at, doc_id=doc_id,
            )
            if permission is None or permission.get("source_doc_payload_sha256") != source.get("payload_sha256"):
                reasons.append("input_evidence_source_permission_not_proven_asof_anchor")

        linked_source_ids: set[str] = set()
        instrument_seen = False
        # Resolve source links before validating individual refs so list order
        # cannot change whether an otherwise-linked source is admitted.
        for candidate_ref in input_refs:
            if not isinstance(candidate_ref, dict) or candidate_ref.get("record_type") not in ("event", "relation"):
                continue
            candidate_type = candidate_ref.get("record_type")
            candidate_id = candidate_ref.get("record_id")
            candidate_revision = candidate_ref.get("revision")
            if not isinstance(candidate_id, str) or isinstance(candidate_revision, bool) or not isinstance(candidate_revision, int):
                continue
            candidate = self.store.get_record(candidate_type, candidate_id, candidate_revision)
            if (candidate is None or candidate.get("payload_sha256") != candidate_ref.get("payload_sha256")
                    or not resolves_asof(candidate_ref, candidate_type, candidate_id, candidate_revision)):
                continue
            linked_source_ids.update(
                item.get("doc_id") for item in candidate["payload"].get("evidence_refs", [])
                if isinstance(item, dict) and isinstance(item.get("doc_id"), str)
            )
        for ref in input_refs:
            if not isinstance(ref, dict):
                reasons.append("input_ref_not_object")
                continue
            kind, record_id, revision, expected_hash = ref.get("record_type"), ref.get("record_id"), ref.get("revision"), ref.get("payload_sha256")
            if not isinstance(kind, str) or kind not in allowed or not isinstance(record_id, str) or isinstance(revision, bool) or not isinstance(revision, int):
                reasons.append("input_ref_identity_invalid")
                continue
            stored = self.store.get_record(kind, record_id, revision)
            if stored is None:
                reasons.append("input_record_missing")
                continue
            if stored["payload_sha256"] != expected_hash:
                reasons.append("input_record_hash_mismatch")
                continue
            if not resolves_asof(ref, kind, record_id, revision):
                reasons.append("input_record_not_latest_asof_anchor")
                continue
            ok, reason = pit_availability(kind, stored["payload"], anchor_at)
            if not ok:
                reasons.append(f"input_not_available_at_anchor:{reason}")
                continue
            payload = stored["payload"]
            metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
            if kind == "instrument":
                if payload.get("instrument_id") != instrument_id:
                    reasons.append("input_instrument_mismatch")
                else:
                    instrument_seen = True
            elif kind == "entity":
                entity_instruments = metadata.get("instrument_ids", [])
                if metadata.get("instrument_id") != instrument_id and (not isinstance(entity_instruments, list) or instrument_id not in entity_instruments):
                    reasons.append("input_entity_not_linked_to_instrument")
            elif kind == "event":
                if instrument_id not in {payload.get("subject_id"), payload.get("object_id")}:
                    reasons.append("input_event_not_linked_to_instrument")
                evidence_refs = payload.get("evidence_refs", [])
                if not isinstance(evidence_refs, list) or not evidence_refs:
                    reasons.append("input_event_evidence_refs_missing")
                else:
                    for evidence in evidence_refs:
                        if not isinstance(evidence, dict):
                            reasons.append("input_event_evidence_ref_invalid")
                            continue
                        doc_id = evidence.get("doc_id")
                        linked_source_ids.update([doc_id] if isinstance(doc_id, str) else [])
                        validate_evidence_source(doc_id, evidence.get("content_sha256"))
                        validate_evidence_span(evidence)
            elif kind == "relation":
                if instrument_id not in {payload.get("subject_id"), payload.get("object_id")}:
                    reasons.append("input_relation_not_linked_to_instrument")
                evidence_refs = payload.get("evidence_refs", [])
                if not isinstance(evidence_refs, list) or not evidence_refs:
                    reasons.append("input_relation_evidence_refs_missing")
                else:
                    for evidence in evidence_refs:
                        if not isinstance(evidence, dict):
                            reasons.append("input_relation_evidence_ref_invalid")
                            continue
                        doc_id = evidence.get("doc_id")
                        linked_source_ids.update([doc_id] if isinstance(doc_id, str) else [])
                        validate_evidence_source(doc_id, evidence.get("content_sha256"))
                        validate_evidence_span(evidence)
            elif kind == "bar":
                if metadata.get("instrument_id") != instrument_id:
                    reasons.append("input_bar_not_linked_to_instrument")
                else:
                    binding_ref = metadata.get("instrument_ref")
                    if (not isinstance(binding_ref, dict)
                            or set(binding_ref) != {"record_type", "record_id", "revision", "payload_sha256"}
                            or binding_ref.get("record_type") != "instrument"
                            or binding_ref.get("record_id") != instrument_id
                            or isinstance(binding_ref.get("revision"), bool)
                            or not isinstance(binding_ref.get("revision"), int)
                            or not isinstance(binding_ref.get("payload_sha256"), str)
                            or len(binding_ref.get("payload_sha256", "")) != 64
                            or any(ch not in "0123456789abcdef" for ch in binding_ref.get("payload_sha256", ""))):
                        reasons.append("input_bar_instrument_binding_ref_invalid")
                    else:
                        binding_row = self.store.get_record(
                            "instrument", instrument_id, binding_ref["revision"],
                        )
                        binding_payload = binding_row.get("payload") if isinstance(binding_row, dict) else None
                        binding_valid = bool(
                            isinstance(binding_row, dict)
                            and binding_row.get("revision") == binding_ref.get("revision")
                            and binding_row.get("payload_sha256") == binding_ref.get("payload_sha256")
                        )
                        if binding_valid:
                            collected_known, _ = _instrument_known_asof(binding_row, payload.get("collected_at", ""))
                            anchor_known, _ = _instrument_known_asof(binding_row, anchor_at)
                            catalog_rows = list(self.store.iter_records("instrument", record_id=instrument_id))
                            resolved_row, binding_reason = _resolve_instrument_row_for_bar(
                                catalog_rows, instrument_id=instrument_id,
                                bar=payload, anchor_at=anchor_at,
                            )
                            if not collected_known or not anchor_known:
                                reasons.append("input_bar_instrument_binding_not_pit_available")
                            elif resolved_row is None:
                                prefix = "instrument_catalog_no_effective_revision:"
                                mismatch = (
                                    binding_reason[len(prefix):]
                                    if binding_reason.startswith(prefix)
                                    else binding_reason
                                )
                                if mismatch in {
                                    "bar_instrument_id_mismatch",
                                    "bar_instrument_code_mismatch",
                                    "bar_instrument_exchange_mismatch",
                                }:
                                    reasons.append(f"input_bar_security_identity_unproven:{mismatch}")
                                else:
                                    reasons.append("input_bar_instrument_binding_not_latest_effective_asof_anchor")
                            elif (resolved_row.get("revision") != binding_ref.get("revision")
                                  or resolved_row.get("payload_sha256") != binding_ref.get("payload_sha256")):
                                reasons.append("input_bar_instrument_binding_not_latest_effective_asof_anchor")
                            else:
                                source_id = binding_payload.get("source_id", "")
                                stored_permission = metadata.get("instrument_source_permission_ref")
                                collection_permission = self._resolve_source_permission(
                                    source_id, dataset="instrument_master",
                                    as_of=payload.get("collected_at", ""),
                                )
                                anchor_permission = self._resolve_source_permission(
                                    source_id, dataset="instrument_master", as_of=anchor_at,
                                )
                                if (not isinstance(stored_permission, dict)
                                        or collection_permission is None
                                        or anchor_permission is None
                                        or stored_permission != collection_permission
                                        or stored_permission != anchor_permission
                                        or stored_permission.get("license_scope") not in _ALLOWED_RESEARCH_SCOPES):
                                    reasons.append("input_bar_instrument_source_rights_not_proven_asof")
                        else:
                            reasons.append("input_bar_instrument_binding_record_mismatch")
            elif kind == "market_calendar":
                source = self.store.get_record(
                    "source_document", payload.get("source_doc_id", ""), payload.get("source_doc_revision"),
                )
                source_payload = source.get("payload") if isinstance(source, dict) and isinstance(source.get("payload"), dict) else {}
                if (payload.get("coverage_status") != "complete"
                        or source is None
                        or source.get("payload_sha256") != payload.get("source_doc_payload_sha256")
                        or source_payload.get("source_id") != payload.get("source_id")
                        or source_payload.get("content_sha256") != payload.get("content_sha256")):
                    reasons.append("input_market_calendar_source_binding_invalid")
                else:
                    permission = self._resolve_source_permission(
                        payload.get("source_id", ""), dataset="market_calendar",
                        as_of=anchor_at, doc_id=payload.get("source_doc_id"),
                    )
                    if (permission is None
                            or permission.get("source_doc_payload_sha256") != payload.get("source_doc_payload_sha256")):
                        reasons.append("input_market_calendar_permission_not_proven_asof_anchor")
                instrument_row = latest_record_asof("instrument", instrument_id)
                instrument_payload = instrument_row.get("payload") if isinstance(instrument_row, dict) else None
                if (not isinstance(instrument_payload, dict)
                        or instrument_payload.get("instrument_id") != instrument_id
                        or instrument_payload.get("exchange") != payload.get("exchange")):
                    reasons.append("input_market_calendar_exchange_not_linked_to_instrument")
            elif kind == "factor_observation":
                if payload.get("instrument_id") != instrument_id:
                    reasons.append("input_factor_not_linked_to_instrument")
                    continue
                try:
                    observations, audit = _load_factor_observation_refs(
                        self.store, [ref], anchor_at=anchor_at, training_cutoff=cutoff,
                    )
                    if not observations:
                        reasons.extend(
                            f"input_factor_lineage:{reason}" for reason in audit
                            if reason not in {"references_seen", "observation_input_refs_seen",
                                              "observation_input_refs_resolved"}
                        )
                        continue
                    for evidence_ref in observations[0]["payload"]["input_refs"]:
                        evidence_type = evidence_ref["record_type"]
                        evidence_row = latest_record_asof(evidence_type, evidence_ref["record_id"])
                        if (evidence_row is None
                                or evidence_row["revision"] != evidence_ref["revision"]
                                or evidence_row["payload_sha256"] != evidence_ref["payload_sha256"]):
                            reasons.append("input_factor_evidence_not_latest_asof_anchor")
                            continue
                        if evidence_type == "event":
                            for citation in evidence_row["payload"]["evidence_refs"]:
                                validate_evidence_span(citation)
                except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError):
                    reasons.append("input_factor_lineage_read_failed")
            elif kind == "retrieval_run":
                if payload.get("instrument_id") != instrument_id:
                    reasons.append("input_retrieval_not_linked_to_instrument")
                retrieval_metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
                semantic_candidates = payload.get("semantic_candidates", [])
                fused_candidates = retrieval_metadata.get("fused_candidates", [])
                evidence_rows = []
                if isinstance(semantic_candidates, list):
                    evidence_rows.extend(semantic_candidates)
                if isinstance(fused_candidates, list):
                    evidence_rows.extend(fused_candidates)
                for candidate in evidence_rows:
                    if not isinstance(candidate, dict):
                        continue
                    # Legacy adapters can expose one direct source reference;
                    # the current RAG adapter records all matched chunks.
                    direct_doc_id = candidate.get("source_doc_id")
                    if isinstance(direct_doc_id, str):
                        linked_source_ids.add(direct_doc_id)
                        validate_evidence_source(direct_doc_id, candidate.get("source_doc_content_sha256"))
                    matched_doc_ids = candidate.get("matched_doc_ids", [])
                    semantic_hits = candidate.get("semantic_evidence_hits", [])
                    if isinstance(semantic_hits, list):
                        evidenced_doc_ids = set()
                        for evidence in semantic_hits:
                            if not isinstance(evidence, dict) or not isinstance(evidence.get("doc_id"), str):
                                reasons.append("input_retrieval_semantic_evidence_ref_invalid")
                                continue
                            doc_id = evidence["doc_id"]
                            evidenced_doc_ids.add(doc_id)
                            linked_source_ids.add(doc_id)
                            validate_evidence_source(doc_id, evidence.get("content_sha256"))
                            validate_semantic_chunk(evidence, payload)
                        if (not isinstance(matched_doc_ids, list)
                                or any(not isinstance(doc_id, str) or not doc_id for doc_id in matched_doc_ids)
                                or not set(matched_doc_ids).issubset(evidenced_doc_ids)):
                            if matched_doc_ids:
                                reasons.append("input_retrieval_evidence_hash_missing")
                    elif isinstance(matched_doc_ids, list):
                        # IDs without immutable content hashes are not sufficient
                        # to authorize/replay evidence; do not bind them as refs.
                        if matched_doc_ids:
                            reasons.append("input_retrieval_evidence_hash_missing")
            elif kind == "source_document":
                declared_ids = metadata.get("instrument_ids", [])
                is_direct = metadata.get("instrument_id") == instrument_id or (isinstance(declared_ids, list) and instrument_id in declared_ids)
                if payload.get("doc_id") not in linked_source_ids and not is_direct:
                    reasons.append("input_source_not_linked_to_instrument")
                ok, reason = document_eligibility(stored["payload"], anchor_at, "research")
                if not ok:
                    reasons.append(f"input_source_not_eligible:{reason}")
                permission = self._resolve_source_permission(
                    payload.get("source_id", ""), dataset="company_documents",
                    as_of=anchor_at, doc_id=record_id,
                )
                if permission is None or permission.get("source_doc_payload_sha256") != expected_hash:
                    reasons.append("input_source_permission_not_proven_asof_anchor")
        if not instrument_seen:
            reasons.append("instrument_reference_missing")
        return not reasons, reasons

    def _bind_retrieval_snapshot(
        self, retrieval: dict[str, Any] | None, input_refs: Any, *,
        instrument_id: str, anchor_at: str,
    ) -> tuple[dict[str, Any], str | None]:
        """Accept only the exact PIT retrieval run named by snapshot input refs."""
        retrieval_refs = [
            ref for ref in input_refs
            if isinstance(ref, dict) and ref.get("record_type") == "retrieval_run"
        ] if isinstance(input_refs, list) else []

        def unavailable(reason: str) -> tuple[dict[str, Any], str]:
            return {"status": "unavailable", "reason": reason}, reason

        if retrieval is None or not retrieval:
            if retrieval_refs:
                return unavailable("forecast_retrieval_snapshot_missing")
            return {}, None
        if len(retrieval_refs) != 1:
            return unavailable(
                "forecast_retrieval_reference_missing" if not retrieval_refs
                else "forecast_retrieval_reference_ambiguous"
            )
        try:
            if {"schema_version", "retrieval_id", "semantic_index_version", "shape_index_version"}.issubset(retrieval):
                supplied = validate_record("retrieval_run", retrieval)
            else:
                supplied = validate_record("retrieval_run", to_retrieval_record(retrieval))
        except (ContractError, KeyError, TypeError, ValueError):
            return unavailable("forecast_retrieval_snapshot_contract_invalid")

        ref = retrieval_refs[0]
        record_id, revision, payload_sha256 = (
            ref.get("record_id"), ref.get("revision"), ref.get("payload_sha256"),
        )
        if (supplied.get("instrument_id") != instrument_id
                or supplied.get("retrieval_id") != record_id
                or supplied.get("revision") != revision
                or not isinstance(payload_sha256, str)
                or sha256_json(supplied) != payload_sha256):
            return unavailable("forecast_retrieval_reference_mismatch")
        try:
            retrieval_anchor = _parse_time(supplied.get("anchor_at"), "retrieval_anchor_at")
            snapshot_anchor = _parse_time(anchor_at, "forecast_anchor_at")
        except (ContractError, TypeError, ValueError):
            return unavailable("forecast_retrieval_snapshot_contract_invalid")
        if retrieval_anchor > snapshot_anchor:
            return unavailable("forecast_retrieval_anchor_after_snapshot")
        try:
            stored = self.store.get_record("retrieval_run", record_id, revision)
        except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError):
            return unavailable("forecast_retrieval_snapshot_read_failed")
        if not isinstance(stored, dict):
            return unavailable("forecast_retrieval_snapshot_not_found")
        ledger_ok, _ = KnowledgeGraphStore.record_ledger_integrity(stored)
        if not ledger_ok:
            return unavailable("forecast_retrieval_snapshot_ledger_invalid")
        pit_ok, _ = KnowledgeGraphStore.record_pit_availability(stored, anchor_at)
        if not pit_ok:
            return unavailable("forecast_retrieval_snapshot_not_available_asof_anchor")
        if (stored.get("record_id") != record_id or stored.get("revision") != revision
                or stored.get("payload_sha256") != payload_sha256
                or stored.get("payload") != supplied):
            return unavailable("forecast_retrieval_snapshot_content_mismatch")
        safe = _redact_unlicensed_content(supplied)
        return (safe, None) if isinstance(safe, dict) else unavailable("forecast_retrieval_snapshot_redaction_failed")

    def create_research_snapshot(self, *, instrument_id: str, anchor_at: str, target_version: str, input_refs: Any, feature_values: Any, retrieval: dict[str, Any] | None, model_version: str | None, factor_set_version: str | None, input_status: str, input_reasons: list[str] | None = None, request_id: str | None = None, candidate_forecasts: dict[str, Any] | None = None, candidate_factor_evidence: dict[str, Any] | None = None, run_started_at: str | None = None) -> dict[str, Any]:
        if not isinstance(feature_values, dict):
            raise ValueError("feature_values_must_be_object")
        if retrieval is not None and not isinstance(retrieval, dict):
            raise ValueError("retrieval_must_be_object_or_none")
        if candidate_forecasts is not None and not isinstance(candidate_forecasts, dict):
            raise ValueError("candidate_forecasts_must_be_object_or_none")
        if candidate_factor_evidence is not None and not isinstance(candidate_factor_evidence, dict):
            raise ValueError("candidate_factor_evidence_must_be_object_or_none")
        if request_id is not None and (not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 200):
            raise ValueError("request_id_invalid")
        if input_reasons is not None and (not isinstance(input_reasons, list) or any(not isinstance(item, str) for item in input_reasons)):
            raise ValueError("input_reasons_must_be_string_array")
        if not isinstance(input_status, str) or input_status not in {"available", "unknown", "missing", "conflict", "unavailable"}:
            raise ValueError("input_status_invalid")
        created_at = self._now()
        run_started_at = run_started_at or created_at
        supplied_refs = input_refs if isinstance(input_refs, list) else []
        time_windows = build_time_window_summaries(
            self.store, supplied_refs, instrument_id=instrument_id, anchor_at=anchor_at,
            calendar_resolver=self._trusted_market_calendar_range,
        )
        window_refs = time_windows.pop("_source_input_refs", [])
        window_refs_sha256 = time_windows.pop("_source_input_refs_sha256", sha256_json([]))
        effective_refs: list[Any] = []
        seen_refs: set[tuple[str, str, int, str]] = set()
        for position, ref in enumerate(supplied_refs):
            if isinstance(ref, dict):
                revision = ref.get("revision")
                key = (str(ref.get("record_type", "")), str(ref.get("record_id", "")), revision if isinstance(revision, int) and not isinstance(revision, bool) else -position - 1, str(ref.get("payload_sha256", "")))
                if key in seen_refs:
                    continue
                seen_refs.add(key)
            effective_refs.append(ref)
        for ref in window_refs:
            key = (str(ref.get("record_type", "")), str(ref.get("record_id", "")), int(ref.get("revision", 0)), str(ref.get("payload_sha256", "")))
            if key not in seen_refs:
                effective_refs.append(ref)
                seen_refs.add(key)
        input_refs = effective_refs
        input_hash = sha256_json(input_refs)
        safe_features = _redact_unlicensed_content(feature_values)
        safe_retrieval, retrieval_binding_reason = self._bind_retrieval_snapshot(
            retrieval, input_refs, instrument_id=instrument_id, anchor_at=anchor_at,
        )
        safe_candidates = _redact_unlicensed_content(candidate_forecasts or {})
        safe_factor_evidence = candidate_factor_evidence
        target_anchor_date = safe_features.get("target_anchor_date") if isinstance(safe_features, dict) else None
        if target_anchor_date is not None:
            target_anchor_day({"anchor_at": anchor_at, "metadata": {"target_anchor_date": target_anchor_date}})
        feature_hash = sha256_json(safe_features)
        retrieval_hash = sha256_json(safe_retrieval)
        candidate_hash = sha256_json(safe_candidates)
        candidate_factor_hash = sha256_json(safe_factor_evidence) if safe_factor_evidence is not None else None
        code_manifest = pipeline_code_manifest()
        code_manifest_sha256 = sha256_json(code_manifest)
        pipeline_code_sha256 = code_manifest.get("pipeline_code_sha256") if code_manifest.get("status") == "complete" else None
        code_manifest_complete = isinstance(pipeline_code_sha256, str) and len(pipeline_code_sha256) == 64
        candidate_manifest = safe_candidates.get("implementation_manifest")
        candidate_code_mismatch = (
            candidate_manifest is not None and
            (not isinstance(candidate_manifest, dict) or candidate_manifest.get("pipeline_code_sha256") != pipeline_code_sha256)
        )
        try:
            refs_available, ref_reasons = self._validate_input_refs(input_refs, anchor_at, instrument_id)
        except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError):
            refs_available, ref_reasons = False, ["input_reference_validation_read_failed"]
        if window_refs:
            try:
                window_refs_available, _ = self._validate_input_refs(window_refs, anchor_at, instrument_id)
            except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError):
                window_refs_available = False
            if not window_refs_available:
                time_windows = {
                    key: {"status": "unknown", "coverage_status": "unknown",
                          "unknown_reasons": {"window_source_permission_or_reference_unverified": 1}}
                    for key in ("long_term", "one_year", "twenty_trading_days")
                }
        if retrieval_binding_reason is not None:
            output_status, reason_codes = "unavailable", (input_reasons or []) + ref_reasons + [retrieval_binding_reason]
        elif not code_manifest_complete:
            output_status, reason_codes = "unavailable", (input_reasons or []) + ref_reasons + ["pipeline_code_manifest_unavailable"]
            if input_status != "available" and not input_reasons:
                reason_codes.append("required_input_unavailable")
        elif candidate_code_mismatch:
            output_status, reason_codes = "unavailable", (input_reasons or []) + ref_reasons + ["candidate_pipeline_code_hash_mismatch"]
        elif input_status != "available" or not refs_available:
            output_status, reason_codes = "unavailable", (input_reasons or []) + ref_reasons
            if input_status != "available" and not input_reasons:
                reason_codes.append("required_input_unavailable")
        else:
            candidate_score = safe_candidates.get("factor_model_score") if isinstance(safe_candidates, dict) else None
            candidate_direction = candidate_score.get("direction") if isinstance(candidate_score, dict) else None
            try:
                direction_rule = validate_candidate_direction_rule(
                    candidate_score.get("direction_rule") if isinstance(candidate_score, dict) else None,
                )
            except (TypeError, ValueError):
                direction_rule = None
            raw_score = candidate_score.get("raw_score") if isinstance(candidate_score, dict) else None
            expected_candidate_direction = None
            if direction_rule is not None and isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) and math.isfinite(float(raw_score)):
                if raw_score > direction_rule["threshold"]:
                    expected_candidate_direction = "up"
                elif raw_score < direction_rule["threshold"]:
                    expected_candidate_direction = "down"
                else:
                    expected_candidate_direction = "abstain"
            valid_candidate_direction = (
                isinstance(candidate_score, dict)
                and candidate_score.get("status") == "candidate_score_only"
                and candidate_direction == expected_candidate_direction
                and direction_rule is not None
                and isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool)
                and math.isfinite(float(raw_score))
                and candidate_score.get("probability") is None
                and candidate_score.get("calibration_status") == "unknown"
                and candidate_score.get("model_snapshot_id")
                and isinstance(candidate_score.get("model_payload_sha256"), str)
                and len(candidate_score["model_payload_sha256"]) == 64
                and isinstance(candidate_score.get("model_ledger_payload_sha256"), str)
                and len(candidate_score["model_ledger_payload_sha256"]) == 64
                and isinstance(candidate_score.get("model_trial_version_id"), str)
                and bool(candidate_score["model_trial_version_id"].strip())
                and isinstance(candidate_score.get("model_trial_spec_sha256"), str)
                and len(candidate_score["model_trial_spec_sha256"]) == 64
                and candidate_score.get("model_factor_set_version") == factor_set_version
                and candidate_score.get("model_target_version") == target_version
                and candidate_score.get("model_code_sha256") == pipeline_code_sha256
            )
            if valid_candidate_direction:
                output_status = candidate_direction
                reason_codes = [
                    "research_only_candidate_direction",
                    "direction_rule:" + direction_rule["rule_id"] + ":" + direction_rule["version"],
                    "uncalibrated_not_official_prediction",
                ]
            else:
                output_status, reason_codes = "abstain", [
                    "candidate_direction_missing_or_invalid", "uncalibrated_research_model",
                ]
        snapshot_id = str(uuid.uuid4())
        if request_id is not None:
            snapshot_identity = {
                "namespace": "kg-research-forecast-snapshot-v1",
                "pipeline_version": safe_candidates.get("pipeline_version", "manual-research-snapshot-v1"),
                "request_id": request_id.strip(), "instrument_id": instrument_id,
                "anchor_at": anchor_at, "target_version": target_version,
                "input_sha256": input_hash, "feature_sha256": feature_hash,
                "retrieval_sha256": retrieval_hash, "candidate_sha256": candidate_hash,
                "pipeline_code_sha256": pipeline_code_sha256,
                "pipeline_code_manifest_sha256": code_manifest_sha256,
                "model_version": model_version or "unavailable",
                "factor_set_version": factor_set_version or "unavailable",
            }
            if candidate_factor_hash is not None:
                snapshot_identity["candidate_factor_evidence_sha256"] = candidate_factor_hash
            snapshot_id = sha256_json(snapshot_identity)
            try:
                existing = self.store.get_record("forecast_snapshot", snapshot_id)
            except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError) as exc:
                raise ForecastSnapshotReadError("forecast_snapshot_read_failed") from exc
            if existing is not None:
                ledger_ok, _ = KnowledgeGraphStore.record_ledger_integrity(existing)
                if not ledger_ok:
                    raise ValueError("research_snapshot_existing_ledger_invalid")
                existing_payload = existing["payload"]
                existing_metadata = existing_payload.get("metadata") if isinstance(existing_payload.get("metadata"), dict) else {}
                existing_valid, existing_reason = self._forecast_snapshot_row_integrity(
                    existing, expected_snapshot_id=snapshot_id,
                    expected_revision=existing.get("revision"),
                )
                if not existing_valid:
                    raise ValueError("research_snapshot_existing_integrity_invalid:" + existing_reason)
                if (
                    forecast_snapshot_artifact_error(existing_payload) is not None
                    or existing_payload.get("snapshot_id") != snapshot_id
                    or existing_payload.get("instrument_id") != instrument_id
                    or existing_payload.get("anchor_at") != anchor_at
                    or existing_payload.get("target_version") != target_version
                    or existing_payload.get("pipeline_code_sha256") != pipeline_code_sha256
                    or existing_metadata.get("pipeline_code_manifest_sha256") != code_manifest_sha256
                    or existing_payload.get("model_version") != (model_version or "unavailable")
                    or existing_payload.get("factor_set_version") != (factor_set_version or "unavailable")
                    or existing_metadata.get("request_id") != request_id.strip()
                    or existing_payload.get("input_sha256") != input_hash
                    or existing_payload.get("feature_sha256") != feature_hash
                    or existing_payload.get("retrieval_sha256") != retrieval_hash
                    or existing_metadata.get("candidate_forecasts_sha256") != candidate_hash
                    or existing_metadata.get("candidate_factor_evidence_sha256") != candidate_factor_hash
                ):
                    raise ValueError("research_snapshot_idempotency_conflict")
                if not refs_available and existing_payload.get("output_status") != "unavailable":
                    raise ValueError("research_snapshot_existing_inputs_unverifiable")
                replay = self._record_forecast_run(
                    existing_payload, existing, reused=True,
                    request_id=request_id, started_at=run_started_at,
                )
                if isinstance(existing.get("candidate_factor_evidence_readback"), dict):
                    replay_snapshot = dict(replay["snapshot"])
                    replay_snapshot["candidate_factor_evidence_readback"] = existing["candidate_factor_evidence_readback"]
                    replay["snapshot"] = replay_snapshot
                return replay
        snapshot = {
            "schema_version": 1, "revision": 1,
            "snapshot_id": snapshot_id, "instrument_id": instrument_id,
            "anchor_at": anchor_at, "created_at": created_at,
            "target_version": target_version, "input_sha256": input_hash,
            "pipeline_code_sha256": pipeline_code_sha256,
            "feature_sha256": feature_hash, "retrieval_sha256": retrieval_hash,
            "model_version": model_version or "unavailable",
            "factor_set_version": factor_set_version or "unavailable",
            "output_status": output_status,
            "direction": output_status if output_status in {"up", "down"} else "unknown",
            "calibration_status": "unknown", "reason_codes": reason_codes,
            "metadata": {
                "research_only": True, "formal_chain_touched": False, "probability": None,
                "pipeline_code_manifest": code_manifest,
                "pipeline_code_manifest_sha256": code_manifest_sha256,
                "input_refs": input_refs if isinstance(input_refs, list) else [],
                "feature_values": safe_features if isinstance(safe_features, dict) else {},
                "retrieval_snapshot": safe_retrieval if isinstance(safe_retrieval, dict) else {},
                "time_windows": time_windows,
                "time_window_input_refs_sha256": window_refs_sha256,
                "time_window_input_ref_count": len(window_refs),
                "time_window_feature_policy": "descriptive_only_not_auto_promoted_to_trial_features",
                "request_id": request_id.strip() if isinstance(request_id, str) else None,
                "candidate_forecasts": safe_candidates,
                "target_anchor_date": target_anchor_date,
                "candidate_forecasts_sha256": candidate_hash,
                "model_status": "not_confirmed",
                **({
                    "candidate_factor_evidence": safe_factor_evidence,
                    "candidate_factor_evidence_sha256": candidate_factor_hash,
                } if safe_factor_evidence is not None else {}),
            },
        }
        snapshot = validate_record("forecast_snapshot", snapshot)
        stored = self.store.append("forecast_snapshot", snapshot, pit_anchor_at=anchor_at)
        return self._record_forecast_run(
            snapshot, stored, reused=stored.get("status") == "already_present",
            request_id=request_id, started_at=run_started_at,
        )

    def _record_forecast_run(
        self, snapshot: dict[str, Any], stored: dict[str, Any], *,
        reused: bool, request_id: str | None, started_at: str,
    ) -> dict[str, Any]:
        """Append a fresh invocation receipt even when snapshot content is reused.

        A receipt is never evidence of a new historical prediction: its own
        clock and the original snapshot's clock remain distinct. If this
        append fails the snapshot is retained and a retry can reuse it.
        """
        run = {
            "schema_version": 1, "revision": 1, "run_id": str(uuid.uuid4()),
            "snapshot_id": snapshot["snapshot_id"], "snapshot_revision": snapshot["revision"],
            "snapshot_payload_sha256": stored["payload_sha256"],
            "namespace_sha256": sha256_json(str(self.store.root)),
            "request_sha256": sha256_json(request_id.strip() if request_id is not None else None),
            "started_at": started_at, "created_at": self._now(),
            "outcome": "snapshot_reused" if reused else "snapshot_created",
            "metadata": {"research_only": True, "formal_chain_touched": False},
        }
        try:
            receipt = self.store.append("forecast_run", run)
        except (sqlite3.Error, ValueError, RuntimeError, OSError) as exc:
            raise ForecastRunPersistenceError("forecast_run_persistence_failed") from exc
        return {
            "snapshot": snapshot, "stored": stored, "idempotent_replay": reused,
            "run_id": run["run_id"], "run": run, "run_stored": receipt,
        }

    def get_forecast_run(self, run_id: str) -> dict[str, Any] | None:
        """Read an invocation only with a verifiable snapshot in this namespace."""
        try:
            row = self.store.get_record("forecast_run", run_id)
            if (not isinstance(row, dict) or row.get("record_type") != "forecast_run"
                    or row.get("record_id") != run_id
                    or not KnowledgeGraphStore.record_ledger_integrity(row)[0]):
                return None
            run = row["payload"]
            if run["namespace_sha256"] != sha256_json(str(self.store.root)):
                return None
            snapshot_row = self.get_snapshot(run["snapshot_id"], run["snapshot_revision"])
            if snapshot_row is None or snapshot_row["payload_sha256"] != run["snapshot_payload_sha256"]:
                return None
            return row
        except ForecastSnapshotReadError as exc:
            raise ForecastRunReadError("forecast_run_read_failed") from exc
        except JSONDecodeError as exc:
            # A malformed serialized ledger row is a storage/read failure,
            # not evidence that the run is absent or merely unverifiable.
            raise ForecastRunReadError("forecast_run_read_failed") from exc
        except (sqlite3.Error, OSError, StorageBoundaryError) as exc:
            raise ForecastRunReadError("forecast_run_read_failed") from exc
        except (ContractError, KeyError, TypeError, ValueError):
            return None

    def _load_candidate_model_snapshot(
        self, snapshot_id: str, *, anchor_at: str,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Load only a ledger-intact candidate model that existed by the anchor."""
        try:
            stored = self.store.get_record("factor_weight_snapshot", snapshot_id)
        except (sqlite3.Error, OSError, StorageBoundaryError, ValueError):
            return None, "candidate_model_snapshot_read_failed"
        if stored is None:
            return None, "candidate_model_snapshot_not_found"
        ledger_ok, ledger_reason = KnowledgeGraphStore.record_ledger_integrity(stored)
        if not ledger_ok:
            return None, f"candidate_model_snapshot_ledger_invalid:{ledger_reason}"
        pit_ok, pit_reason = KnowledgeGraphStore.record_pit_availability(stored, anchor_at)
        if not pit_ok:
            return None, f"candidate_model_snapshot_not_available_asof_anchor:{pit_reason}"
        model = dict(stored["payload"])
        model_metadata = dict(model.get("metadata") or {})
        trial_version_id = model_metadata.get("trial_version_id")
        trial_spec_sha256 = model_metadata.get("trial_spec_sha256")
        if (not isinstance(trial_version_id, str) or not trial_version_id
                or not isinstance(trial_spec_sha256, str) or len(trial_spec_sha256) != 64
                or any(character not in "0123456789abcdef" for character in trial_spec_sha256)):
            return None, "candidate_model_trial_binding_missing_or_invalid"
        try:
            trial_row = self.store.get_record("trial_spec", trial_version_id)
        except (sqlite3.Error, OSError, StorageBoundaryError, ValueError):
            return None, "candidate_model_trial_spec_read_failed"
        if trial_row is None:
            return None, "candidate_model_trial_spec_missing"
        trial_ok, trial_reason = KnowledgeGraphStore.record_ledger_integrity(trial_row)
        if not trial_ok:
            return None, f"candidate_model_trial_spec_ledger_invalid:{trial_reason}"
        trial_payload = trial_row.get("payload") if isinstance(trial_row, dict) else None
        if (not isinstance(trial_payload, dict)
                or trial_row.get("record_type") != "trial_spec"
                or trial_row.get("record_id") != trial_version_id
                or trial_payload.get("trial_version_id") != trial_version_id
                or trial_payload.get("spec_sha256") != trial_spec_sha256
                or trial_payload.get("status") != "frozen"
                or model.get("factor_set_version") != trial_payload.get("factor_set_version")
                or model_metadata.get("target_version") != trial_payload.get("target_version")
                or trial_payload.get("pipeline_code_sha256") != model.get("code_sha256")):
            return None, "candidate_model_trial_spec_binding_mismatch"
        try:
            preregistration = validate_preregistration(
                trial_payload.get("metadata"),
                frozen_at=trial_payload.get("frozen_at"),
                fit_data_cutoff=trial_payload.get("fit_data_cutoff"),
            )
        except (ContractError, KeyError, TypeError, ValueError):
            return None, "candidate_model_trial_spec_preregistration_invalid"
        if model_metadata.get("formal_score_mapping") != preregistration.get("formal_score_mapping"):
            return None, "candidate_model_score_mapping_differs_from_frozen_trial"
        if preregistration.get("candidate_code_sha256") != trial_payload.get("pipeline_code_sha256"):
            return None, "candidate_model_trial_spec_preregistration_code_mismatch"
        if (
            model_metadata.get("candidate_direction_rule") != preregistration.get("candidate_direction_rule")
            or model_metadata.get("direction_threshold") != preregistration["candidate_direction_rule"]["threshold"]
        ):
            return None, "candidate_model_direction_rule_differs_from_frozen_trial"
        try:
            model_cutoff = _parse_time(model.get("trained_through"), "model_trained_through")
            trial_cutoff = _parse_time(trial_payload.get("fit_data_cutoff"), "trial_fit_data_cutoff")
        except (ContractError, TypeError, ValueError):
            return None, "candidate_model_trial_cutoff_invalid"
        if model_cutoff != trial_cutoff:
            return None, "candidate_model_trial_cutoff_mismatch"
        # The trial specification must already have been in the ledger at the
        # model's training cutoff, not merely before the later forecast anchor.
        # Otherwise a specification registered after fitting could be attached
        # retroactively to an otherwise valid model snapshot.
        trial_pit_ok, trial_pit_reason = KnowledgeGraphStore.record_pit_availability(
            trial_row, model.get("trained_through"),
        )
        if not trial_pit_ok:
            return None, f"candidate_model_trial_spec_not_available_asof_training_cutoff:{trial_pit_reason}"
        model_metadata["_kg_ledger_created_at"] = stored["created_at"]
        model_metadata["_kg_ledger_payload_sha256"] = stored["payload_sha256"]
        model["metadata"] = model_metadata
        return model, None

    def get_candidate_model_snapshot(self, snapshot_id: str, *, anchor_at: str) -> dict[str, Any]:
        """Expose one explicitly selected, PIT-checked model to the host review path."""
        if (not isinstance(snapshot_id, str) or not snapshot_id
                or len(snapshot_id) != 64
                or any(character not in "0123456789abcdef" for character in snapshot_id)
                or not isinstance(anchor_at, str) or not anchor_at.strip()):
            return {"status": "unavailable", "reason": "candidate_model_snapshot_request_invalid"}
        try:
            model, reason = self._load_candidate_model_snapshot(snapshot_id, anchor_at=anchor_at)
        except (ContractError, KeyError, TypeError, ValueError, sqlite3.Error, OSError, StorageBoundaryError):
            return {"status": "unavailable", "reason": "candidate_model_snapshot_read_failed"}
        if model is None:
            return {"status": "unavailable", "reason": reason or "candidate_model_snapshot_unavailable"}
        metadata = model.get("metadata") if isinstance(model.get("metadata"), dict) else {}
        return {
            "status": "available", "model": model,
            "model_snapshot_id": snapshot_id,
            "model_payload_sha256": metadata.get("_kg_ledger_payload_sha256"),
            "trial_version_id": metadata.get("trial_version_id"),
            "trial_spec_sha256": metadata.get("trial_spec_sha256"),
        }

    def create_daily_research_snapshot(
        self, *, instrument_id: str, anchor_at: str, input_snapshot: dict[str, Any],
        input_refs: Any, request_id: str, generated_at: str,
        calendar_ref: dict[str, Any] | None = None,
        retrieval: dict[str, Any] | None = None,
        candidate_model_snapshot_id: str | None = None,
        cohort_id: str | None = None, retry_of: str | None = None,
    ) -> dict[str, Any]:
        """Persist a candidate slot and immutable attempt around daily assembly."""
        if candidate_model_snapshot_id is None:
            if cohort_id is not None or retry_of is not None:
                raise ValueError("candidate_cohort_requires_candidate_model")
            return self._create_daily_research_snapshot_impl(
                instrument_id=instrument_id, anchor_at=anchor_at, input_snapshot=input_snapshot,
                input_refs=input_refs, request_id=request_id, generated_at=generated_at,
                calendar_ref=calendar_ref, retrieval=retrieval,
                candidate_model_snapshot_id=None,
            )
        if not isinstance(candidate_model_snapshot_id, str) or not candidate_model_snapshot_id.strip():
            raise ValueError("candidate_model_snapshot_id_invalid")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("candidate_request_id_required")
        effective_cohort = cohort_id if cohort_id is not None else request_id
        if not isinstance(effective_cohort, str) or not effective_cohort.strip() or len(effective_cohort) > 200:
            raise ValueError("candidate_cohort_id_invalid")
        attempt_started_at = self._now()
        slot = self._ensure_candidate_unit(
            candidate_model_snapshot_id=candidate_model_snapshot_id.strip(),
            cohort_id=effective_cohort.strip(), instrument_id=instrument_id,
            anchor_at=anchor_at, target_version="next_3_valid_stock_bars_v1",
        )
        previous_attempts = self._candidate_attempts(slot["candidate_unit_id"])
        latest_attempt = previous_attempts[-1] if previous_attempts else None
        if latest_attempt is not None and retry_of != latest_attempt["attempt_id"]:
            rejected_attempt_id = str(uuid.uuid4())
            self._append_candidate_attempt(
                attempt_id=rejected_attempt_id, candidate_unit_id=slot["candidate_unit_id"],
                retry_of=retry_of, status="protocol_broken", started_at=attempt_started_at,
                reason_codes=["candidate_retry_must_reference_latest_attempt"],
            )
            raise ValueError("candidate_retry_must_reference_latest_attempt")
        if retry_of is not None and (
            latest_attempt is None or retry_of != latest_attempt["attempt_id"]
        ):
            rejected_attempt_id = str(uuid.uuid4())
            self._append_candidate_attempt(
                attempt_id=rejected_attempt_id, candidate_unit_id=slot["candidate_unit_id"],
                retry_of=retry_of, status="protocol_broken", started_at=attempt_started_at,
                reason_codes=["candidate_retry_parent_not_latest"],
            )
            raise ValueError("candidate_retry_parent_not_latest")
        attempt_id = str(uuid.uuid4())
        try:
            result = self._create_daily_research_snapshot_impl(
                instrument_id=instrument_id, anchor_at=anchor_at, input_snapshot=input_snapshot,
                input_refs=input_refs, request_id=request_id, generated_at=generated_at,
                calendar_ref=calendar_ref, retrieval=retrieval,
                candidate_model_snapshot_id=candidate_model_snapshot_id.strip(),
            )
        except Exception as exc:
            self._append_candidate_attempt(
                attempt_id=attempt_id, candidate_unit_id=slot["candidate_unit_id"],
                retry_of=retry_of, status="run_failed", started_at=attempt_started_at,
                reason_codes=[f"candidate_run_failed:{type(exc).__name__}"],
            )
            raise
        snapshot = result.get("snapshot") if isinstance(result, dict) else None
        candidates = snapshot.get("metadata", {}).get("candidate_forecasts") if isinstance(snapshot, dict) else None
        score = candidates.get("factor_model_score") if isinstance(candidates, dict) else None
        status, reasons = self._candidate_attempt_terminal(snapshot, score)
        stored = result.get("stored") if isinstance(result, dict) else None
        self._append_candidate_attempt(
            attempt_id=attempt_id, candidate_unit_id=slot["candidate_unit_id"],
            retry_of=retry_of, status=status, started_at=attempt_started_at,
            reason_codes=reasons, stored=stored,
            forecast_run_id=result.get("run_id") if isinstance(result, dict) else None,
        )
        return {
            **result,
            "candidate_unit": slot,
            "candidate_attempt": {
                "attempt_id": attempt_id, "retry_of": retry_of,
                "status": status, "reason_codes": reasons,
            },
        }

    def _ensure_candidate_unit(
        self, *, candidate_model_snapshot_id: str, cohort_id: str,
        instrument_id: str, anchor_at: str, target_version: str,
    ) -> dict[str, Any]:
        unit_id = sha256_json({
            "namespace": "candidate-unit-v1", "cohort_id": cohort_id,
            "instrument_id": instrument_id, "anchor_at": anchor_at,
            "target_version": target_version,
            "candidate_model_snapshot_id": candidate_model_snapshot_id,
        })
        existing = self.store.get_record("candidate_unit", unit_id)
        if existing is not None:
            if not KnowledgeGraphStore.record_ledger_integrity(existing)[0]:
                raise ValueError("candidate_unit_manifest_ledger_invalid")
            payload = existing["payload"]
            expected = (cohort_id, instrument_id, anchor_at, target_version, candidate_model_snapshot_id)
            actual = (payload["cohort_id"], payload["instrument_id"], payload["anchor_at"], payload["target_version"], payload["candidate_model_snapshot_id"])
            if actual != expected:
                raise ValueError("candidate_unit_manifest_identity_conflict")
            return payload
        model, model_issue = self._load_candidate_model_snapshot(
            candidate_model_snapshot_id, anchor_at=anchor_at,
        )
        metadata = model.get("metadata") if isinstance(model, dict) and isinstance(model.get("metadata"), dict) else {}
        raw_payload: dict[str, Any] = {
            "schema_version": 1, "revision": 1, "candidate_unit_id": unit_id,
            "cohort_id": cohort_id, "instrument_id": instrument_id, "anchor_at": anchor_at,
            "target_version": target_version,
            "candidate_model_snapshot_id": candidate_model_snapshot_id,
            "trial_version_id": metadata.get("trial_version_id"),
            "candidate_method_version": model.get("method_version") if isinstance(model, dict) else None,
            "created_at": self._now(),
            "metadata": {
                "registration_status": "registered" if model is not None else "unresolved",
                "resolution_reason": model_issue,
            },
        }
        for field, value in (
            ("trial_spec_sha256", metadata.get("trial_spec_sha256")),
            ("code_sha256", model.get("code_sha256") if isinstance(model, dict) else None),
            ("candidate_model_payload_sha256", metadata.get("_kg_ledger_payload_sha256")),
        ):
            if value is not None:
                raw_payload[field] = value
        payload = validate_record("candidate_unit", raw_payload)
        try:
            self.store.append("candidate_unit", payload, pit_anchor_at=anchor_at)
        except ImmutableConflict:
            raced = self.store.get_record("candidate_unit", unit_id)
            if raced is None or not KnowledgeGraphStore.record_ledger_integrity(raced)[0]:
                raise
            prior = raced["payload"]
            if any(prior.get(key) != payload.get(key) for key in (
                "candidate_unit_id", "cohort_id", "instrument_id", "anchor_at", "target_version",
                "candidate_model_snapshot_id",
            )):
                raise ValueError("candidate_unit_manifest_identity_conflict")
            return prior
        return payload

    def _candidate_attempts(self, candidate_unit_id: str) -> list[dict[str, Any]]:
        rows = list(self.store.iter_records(
            "candidate_attempt", candidate_unit_id=candidate_unit_id,
        ))
        if any(not KnowledgeGraphStore.record_ledger_integrity(row)[0] for row in rows):
            raise ValueError("candidate_attempt_ledger_invalid")
        for row in rows:
            payload = row["payload"]
            snapshot_id = payload.get("forecast_snapshot_id")
            if snapshot_id is None:
                continue
            snapshot_row = self.store.get_record(
                "forecast_snapshot", snapshot_id, payload.get("forecast_snapshot_revision"),
            )
            if (
                snapshot_row is None
                or not KnowledgeGraphStore.record_ledger_integrity(snapshot_row)[0]
                or snapshot_row.get("payload_sha256") != payload.get("forecast_snapshot_payload_sha256")
            ):
                raise ValueError("candidate_attempt_snapshot_reference_invalid")
        return [row["payload"] for row in rows]

    def _append_candidate_attempt(
        self, *, attempt_id: str, candidate_unit_id: str, retry_of: str | None,
        status: str, started_at: str, reason_codes: list[str],
        stored: dict[str, Any] | None = None, forecast_run_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": 1, "revision": 1, "attempt_id": attempt_id,
            "candidate_unit_id": candidate_unit_id, "retry_of": retry_of,
            "status": status, "started_at": started_at,
            "created_at": self._now(), "reason_codes": reason_codes,
        }
        if isinstance(stored, dict) and all(key in stored for key in (
            "record_id", "revision", "payload_sha256",
        )):
            payload.update(
                forecast_snapshot_id=stored["record_id"],
                forecast_snapshot_revision=stored["revision"],
                forecast_snapshot_payload_sha256=stored["payload_sha256"],
            )
        if isinstance(forecast_run_id, str) and forecast_run_id:
            payload["forecast_run_id"] = forecast_run_id
        record = validate_record("candidate_attempt", payload)
        self.store.append("candidate_attempt", record, pit_anchor_at=started_at)
        return record

    @staticmethod
    def _candidate_attempt_terminal(
        snapshot: Any, score: Any,
    ) -> tuple[str, list[str]]:
        reasons: list[str] = []
        if isinstance(score, dict) and isinstance(score.get("reason"), str):
            reasons.append(score["reason"])
        if isinstance(snapshot, dict) and isinstance(snapshot.get("reason_codes"), list):
            reasons.extend(item for item in snapshot["reason_codes"] if isinstance(item, str))
        if isinstance(score, dict) and score.get("status") == "candidate_score_only":
            if score.get("direction") in {"up", "down"}:
                return "produced", sorted(set(reasons))
            if score.get("direction") == "abstain":
                return "abstained", sorted(set(reasons))
            return "no_output", sorted(set(reasons + ["candidate_direction_not_produced"]))
        joined = " ".join(reasons).lower()
        if any(marker in joined for marker in ("not_found", "not_available_asof", "snapshot_read_failed")):
            return "blocked_data", sorted(set(reasons + ["candidate_model_or_input_unavailable"]))
        if isinstance(snapshot, dict) and snapshot.get("output_status") == "abstain":
            return "abstained", sorted(set(reasons + ["candidate_output_abstained"]))
        if any(marker in joined for marker in ("hash", "mismatch", "invalid", "ledger", "binding", "protocol")):
            return "protocol_broken", sorted(set(reasons + ["candidate_protocol_validation_failed"]))
        if isinstance(snapshot, dict) and snapshot.get("output_status") == "unavailable":
            return "blocked_data", sorted(set(reasons + ["candidate_data_or_input_blocked"]))
        return "no_output", sorted(set(reasons + ["candidate_direction_not_produced"]))

    def get_candidate_unit(self, candidate_unit_id: str) -> dict[str, Any] | None:
        row = self.store.get_record("candidate_unit", candidate_unit_id)
        if row is None:
            return None
        if not KnowledgeGraphStore.record_ledger_integrity(row)[0]:
            return None
        unit = row["payload"]
        unit_metadata = unit.get("metadata") if isinstance(unit.get("metadata"), dict) else {}
        model_payload_sha256 = unit.get("candidate_model_payload_sha256")
        if unit_metadata.get("registration_status") == "registered":
            model_row = self.store.get_record("factor_weight_snapshot", unit["candidate_model_snapshot_id"])
            if (
                not isinstance(model_payload_sha256, str)
                or model_row is None
                or not KnowledgeGraphStore.record_ledger_integrity(model_row)[0]
                or model_row.get("payload_sha256") != model_payload_sha256
                or model_row["payload"].get("code_sha256") != unit.get("code_sha256")
                or model_row["payload"].get("method_version") != unit.get("candidate_method_version")
            ):
                return None
            model_metadata = model_row["payload"].get("metadata")
            model_metadata = model_metadata if isinstance(model_metadata, dict) else {}
            if (
                model_metadata.get("trial_version_id") != unit.get("trial_version_id")
                or model_metadata.get("trial_spec_sha256") != unit.get("trial_spec_sha256")
            ):
                return None
        attempts = self._candidate_attempts(candidate_unit_id)
        return {
            "candidate_unit": unit,
            "attempts": attempts,
            "current_status": attempts[-1]["status"] if attempts else "awaiting_run",
        }

    def _create_daily_research_snapshot_impl(
        self, *, instrument_id: str, anchor_at: str, input_snapshot: dict[str, Any],
        input_refs: Any, request_id: str, generated_at: str,
        calendar_ref: dict[str, Any] | None = None,
        retrieval: dict[str, Any] | None = None,
        candidate_model_snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        """Assemble isolated P0 evidence and B0/B1/C1 research outputs.

        The P1 snapshot and all evidence refs are supplied by the caller; this
        method does not fetch providers, train models, or touch formal scoring.
        """
        run_started_at = self._now()
        from .forecast import build_daily_research_candidates

        matched_bar_refs: list[dict[str, Any]] = []
        p1_verified_records, p1_reasons = self._verify_p1_bar_rows(
            instrument_id=instrument_id, anchor_at=anchor_at, input_snapshot=input_snapshot,
            matched_bar_refs=matched_bar_refs,
        )
        supplied_refs = list(input_refs) if isinstance(input_refs, list) else []
        if isinstance(input_refs, list):
            has_instrument_ref = any(
                isinstance(ref, dict) and ref.get("record_type") == "instrument"
                for ref in supplied_refs
            )
            supplied_refs.extend(
                ref for ref in matched_bar_refs
                if ref not in supplied_refs
                and (ref["record_type"] == "bar" or not has_instrument_ref)
            )
            input_refs = supplied_refs
        try:
            reference_windows = build_time_window_summaries(
                self.store, supplied_refs, instrument_id=instrument_id, anchor_at=anchor_at,
                calendar_resolver=self._trusted_market_calendar_range,
            )
            stored_window_refs = reference_windows.get("_source_input_refs", [])
            combined_refs = list(supplied_refs) + (stored_window_refs if isinstance(stored_window_refs, list) else [])
            refs_available, ref_reasons = self._validate_input_refs(combined_refs, anchor_at, instrument_id)
        except (ContractError, TypeError, ValueError, OSError, StorageBoundaryError):
            refs_available, ref_reasons = False, ["p1_reference_validation_failed"]
        if not refs_available:
            p1_verified_records = None
            p1_reasons = sorted(set(p1_reasons + ref_reasons))
        verified_snapshot = dict(input_snapshot) if isinstance(input_snapshot, dict) else {}
        if p1_verified_records is not None:
            verified_snapshot["records"] = p1_verified_records
        else:
            verified_snapshot["records"] = []
            contract = dict(verified_snapshot.get("input_contract") or {})
            contract["data_status"] = "unavailable"
            contract["reason_codes"] = sorted(set((contract.get("reason_codes") or []) + p1_reasons))
            verified_snapshot["input_contract"] = contract

        model = None
        model_ref = "unavailable"
        model_issue: str | None = None
        if candidate_model_snapshot_id is not None:
            if not isinstance(candidate_model_snapshot_id, str) or not candidate_model_snapshot_id.strip():
                raise ValueError("candidate_model_snapshot_id_invalid")
            model, model_issue = self._load_candidate_model_snapshot(
                candidate_model_snapshot_id.strip(), anchor_at=anchor_at,
            )
            if model is not None:
                model_ref = model.get("method_version", "candidate_model")
        candidates = build_daily_research_candidates(
            verified_snapshot, request_id=request_id, generated_at=generated_at, anchor_at=anchor_at,
            calendar_ref=calendar_ref, candidate_model=model,
        )
        if model is not None:
            model_metadata = model.get("metadata") if isinstance(model.get("metadata"), dict) else {}
            model_provenance = {
                "model_snapshot_id": model.get("weight_snapshot_id"),
                "model_ledger_payload_sha256": model_metadata.get("_kg_ledger_payload_sha256"),
                "model_trial_version_id": model_metadata.get("trial_version_id"),
                "model_trial_spec_sha256": model_metadata.get("trial_spec_sha256"),
                "model_factor_set_version": model.get("factor_set_version"),
                "model_target_version": model_metadata.get("target_version"),
                "model_trained_through": model.get("trained_through"),
                "model_code_sha256": model.get("code_sha256"),
            }
            model_score = candidates.get("factor_model_score")
            if isinstance(model_score, dict):
                candidates["factor_model_score"] = {**model_score, **model_provenance}
        if model_issue is not None:
            # Preserve the daily baseline snapshot and its denominator while
            # explicitly excluding the unverified candidate artifact.
            candidates["factor_model_score"] = {
                "status": "unavailable", "reason": model_issue,
                "requested_model_snapshot_id": candidate_model_snapshot_id.strip(),
                "probability": None, "direction": "unknown",
                "calibration_status": "unknown",
            }
            reasons_for_model = candidates.get("overall_reason_codes")
            if not isinstance(reasons_for_model, list):
                reasons_for_model = []
            candidates["overall_reason_codes"] = sorted(set(
                [item for item in reasons_for_model if isinstance(item, str)] + [model_issue]
            ))
        p0 = candidates.get("factor_evidence", {}) if isinstance(candidates, dict) else {}
        p1_contract = verified_snapshot.get("input_contract") if isinstance(verified_snapshot.get("input_contract"), dict) else {}
        input_status = "available" if p1_verified_records is not None and p1_contract.get("data_status") == "available" else "unavailable"
        if candidates.get("status") == "unavailable":
            input_status = "unavailable"
        reasons = list(p1_contract.get("reason_codes", [])) if isinstance(p1_contract.get("reason_codes"), list) else []
        reasons.extend(p1_reasons)
        reasons.extend(p0.get("overall_reason_codes", []) if isinstance(p0.get("overall_reason_codes"), list) else [])
        for baseline in candidates.get("baselines", {}).values():
            if isinstance(baseline, dict) and baseline.get("data_status") != "available":
                reasons.extend(baseline.get("reason_codes", []))
        # Optional candidate-factor retrieval is deliberately outside input_refs/P0.
        # Its read or lineage failures must not change the formal baseline status.
        candidate_factor_evidence = _candidate_factor_evidence_for_instrument(
            self.store, instrument_id=instrument_id, as_of=anchor_at,
        )
        try:
            capture_clock = _parse_time(generated_at, "candidate_factor_capture_at")
            run_clock = _parse_time(run_started_at, "candidate_factor_run_started_at")
            if not isinstance(capture_clock, datetime) or not isinstance(run_clock, datetime) or capture_clock > run_clock:
                candidate_factor_evidence = _candidate_factor_evidence_from_refs(
                    self.store, instrument_id=instrument_id, as_of=anchor_at, references=[],
                    source_status="unavailable", source_reason="candidate_factor_capture_after_run_start",
                )
        except (ContractError, TypeError, ValueError, OverflowError):
            candidate_factor_evidence = _candidate_factor_evidence_from_refs(
                self.store, instrument_id=instrument_id, as_of=anchor_at, references=[],
                source_status="unavailable", source_reason="candidate_factor_capture_clock_invalid",
            )
        snapshot_result = self.create_research_snapshot(
            instrument_id=instrument_id, anchor_at=anchor_at,
            target_version=TARGET_VERSION, input_refs=input_refs,
            feature_values={"p0_factor_evidence": p0,
                            "target_anchor_date": p1_verified_records[-1]["date"] if p1_verified_records else None},
            retrieval=retrieval, model_version=model_ref,
            factor_set_version=p0.get("factor_version"), input_status=input_status,
            input_reasons=sorted(set(item for item in reasons if isinstance(item, str) and item)),
            request_id=request_id, candidate_forecasts=candidates,
            candidate_factor_evidence=candidate_factor_evidence,
            run_started_at=run_started_at,
        )
        return {"status": candidates.get("status", "unavailable"), **snapshot_result, "research_candidates": candidates}

    @staticmethod
    def _p1_day(value: Any) -> str | None:
        if isinstance(value, datetime):
            if value.tzinfo is None or value.utcoffset() is None:
                return None
            return value.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, str):
            text = value.strip()
            try:
                if len(text) == 10:
                    return date.fromisoformat(text).isoformat()
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if parsed.tzinfo is None or parsed.utcoffset() is None:
                    return None
                return parsed.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
            except ValueError:
                return None
        return None

    @staticmethod
    def _same_finite_number(left: Any, right: Any) -> bool:
        if left is None or right is None:
            return left is None and right is None
        if isinstance(left, bool) or isinstance(right, bool):
            return False
        try:
            a, b = Decimal(str(left).strip()), Decimal(str(right).strip())
        except (InvalidOperation, TypeError, ValueError, AttributeError):
            return False
        return a.is_finite() and b.is_finite() and a == b

    def _verify_p1_bar_rows(
        self, *, instrument_id: str, anchor_at: str, input_snapshot: Any,
        matched_bar_refs: list[dict[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]] | None, list[str]]:
        """Rebuild P1's OHLCV rows from exact stored bar payload hashes before scoring."""
        reasons: Counter[str] = Counter()
        if not isinstance(input_snapshot, dict):
            return None, ["p1_snapshot_not_object"]
        contract = input_snapshot.get("input_contract") if isinstance(input_snapshot.get("input_contract"), dict) else {}
        rows = input_snapshot.get("records")
        if contract.get("data_status") != "available" or not isinstance(rows, list) or not rows:
            return None, ["p1_input_unavailable_or_empty"]
        if not isinstance(input_snapshot.get("code"), str) or not input_snapshot["code"].strip():
            return None, ["p1_code_missing"]
        try:
            cutoff = _parse_time(anchor_at, "p1_snapshot_anchor")
            if not isinstance(cutoff, datetime):
                raise ValueError("anchor_must_be_instant")
            cutoff_day = cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
            anchor_day = input_snapshot.get("anchor_date", cutoff_day)
            if (not isinstance(anchor_day, str) or date.fromisoformat(anchor_day).isoformat() != anchor_day
                    or anchor_day > cutoff_day):
                raise ValueError("target_anchor_date_invalid")
        except (ContractError, TypeError, ValueError):
            return None, ["p1_snapshot_anchor_invalid"]

        source_id = contract.get("source_id") or contract.get("source")
        price_basis = contract.get("price_basis") or contract.get("price_adjustment") or contract.get("adjustment_basis")
        scheduled = source_id == "eod_snapshot" and price_basis == "manifest_declared"
        if scheduled:
            scheduled_ref = input_snapshot.get("scheduled_source_ref")
            if not isinstance(scheduled_ref, dict):
                return None, ["p1_scheduled_snapshot_ref_missing"]
            snapshot_ids = scheduled_ref.get("snapshot_by_date")
            snapshot_hashes = scheduled_ref.get("snapshot_input_sha256_by_date")
            if not isinstance(snapshot_ids, dict) or not isinstance(snapshot_hashes, dict):
                return None, ["p1_scheduled_snapshot_ref_invalid"]
            source_ids = {row.get("source_id") for row in rows if isinstance(row, dict)
                          and isinstance(row.get("source_id"), str)}
            if any(not isinstance(row, dict) or not isinstance(row.get("source_id"), str)
                   or not row["source_id"].strip() or row["source_id"] in {"unknown", "eod_snapshot"}
                   for row in rows):
                return None, ["p1_scheduled_source_unconfirmed"]
            # Cross-source raw prices share the unadjusted basis. Adjusted
            # prices require a common anchor that this wrapper cannot prove.
            if any(row.get("adjustment_basis") != "raw" for row in rows):
                return None, ["p1_scheduled_raw_basis_unconfirmed"]
            price_basis = "raw"
        else:
            if not isinstance(source_id, str) or not source_id.strip():
                return None, ["p1_source_id_unavailable"]
            if price_basis not in {"raw", "qfq", "hfq"}:
                return None, ["p1_price_basis_unavailable"]
            source_ids = {source_id}

        stored_by_day: dict[str, list[dict[str, Any]]] = {}
        bar_iter = getattr(self.store, "iter_records", None)
        try:
            bar_rows = (bar_iter(
                "bar", instrument_id=instrument_id, frequency="1d",
                trade_date_to=anchor_day,
            ) if callable(bar_iter) else self.store.list_records("bar"))
            for ledger_row in bar_rows:
                bar = ledger_row.get("payload") if isinstance(ledger_row.get("payload"), dict) else {}
                metadata = bar.get("metadata") if isinstance(bar.get("metadata"), dict) else {}
                if (
                    metadata.get("instrument_id") != instrument_id
                    or bar.get("code") != input_snapshot.get("code")
                    or bar.get("frequency") != "1d"
                    or bar.get("source_id") not in source_ids
                    or bar.get("price_basis") != price_basis
                    or bar.get("trade_status") != "traded"
                    or bar.get("quality_status") != "valid"
                ):
                    continue
                try:
                    created = _parse_time(ledger_row.get("created_at"), "bar_record_created_at")
                    collected = _parse_time(bar.get("collected_at"), "bar_collected_at")
                    available, _ = pit_availability("bar", bar, anchor_at)
                except (ContractError, TypeError, ValueError):
                    continue
                if not isinstance(created, datetime) or created > cutoff or not isinstance(collected, datetime) or collected > cutoff or not available:
                    continue
                if ledger_row.get("payload_sha256") != sha256_json(bar):
                    reasons["stored_bar_payload_hash_mismatch"] += 1
                    continue
                permission_ref = metadata.get("source_permission_ref") if isinstance(metadata.get("source_permission_ref"), dict) else {}
                permission = self._resolve_source_permission(
                    bar["source_id"], dataset="daily_ohlcv", as_of=anchor_at,
                    doc_id=permission_ref.get("source_doc_id") if isinstance(permission_ref.get("source_doc_id"), str) else None,
                )
                if (
                    permission is None
                    or permission_ref.get("source_doc_payload_sha256") != permission.get("source_doc_payload_sha256")
                    or permission_ref.get("dataset") != "daily_ohlcv"
                ):
                    reasons["bar_source_permission_not_proven_asof"] += 1
                    continue
                stored_by_day.setdefault(bar["trade_date"], []).append(ledger_row)
        except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError):
            # The full P1 bar scan is now unverifiable. Do not let a partial
            # iterator result masquerade as a complete snapshot or escape as
            # an HTTP 500; the caller persists an unavailable research record.
            return None, ["p1_bar_ledger_read_failed"]

        normalized = []
        verified_refs = []
        seen_days = set()
        date_aliases = ("date", "timestamp", "timestamps", "datetime", "trade_date")
        for raw in rows:
            if not isinstance(raw, dict):
                reasons["p1_record_not_object"] += 1
                continue
            raw_dates = [raw.get(key) for key in date_aliases if key in raw and raw.get(key) not in (None, "")]
            day_values = [self._p1_day(value) for value in raw_dates]
            if not day_values or any(value is None for value in day_values) or len(set(day_values)) != 1:
                reasons["p1_record_date_missing_or_conflicting"] += 1
                continue
            day = day_values[0]
            if day in seen_days:
                reasons["p1_duplicate_record_date"] += 1
                continue
            seen_days.add(day)
            matches = []
            for ledger_row in stored_by_day.get(day, []):
                bar = ledger_row["payload"]
                if scheduled:
                    stored_ref = bar["metadata"].get("scheduled_snapshot_ref")
                    if (bar["source_id"] != raw["source_id"] or not isinstance(stored_ref, dict)
                            or not snapshot_ids.get(day) or not snapshot_hashes.get(day)
                            or stored_ref.get("snapshot_id") != snapshot_ids[day]
                            or stored_ref.get("input_sha256") != snapshot_hashes[day]):
                        continue
                if all(self._same_finite_number(raw.get(field), bar.get(field)) for field in ("open", "high", "low", "close", "volume", "amount")):
                    matches.append((ledger_row, bar))
            distinct = {item[0].get("payload_sha256") for item in matches}
            if len(distinct) != 1:
                reasons["p1_record_not_bound_to_one_immutable_bar"] += 1
                continue
            ledger_row, bar = matches[0]
            verified_refs.append({
                "record_type": "bar", "record_id": ledger_row["record_id"],
                "revision": ledger_row["revision"], "payload_sha256": ledger_row["payload_sha256"],
            })
            instrument_ref = bar["metadata"].get("instrument_ref")
            if (isinstance(instrument_ref, dict)
                    and instrument_ref.get("record_type") == "instrument"
                    and instrument_ref.get("record_id") == instrument_id
                    and instrument_ref not in verified_refs):
                verified_refs.append(dict(instrument_ref))
            normalized.append({
                "date": bar["trade_date"], "open": bar["open"], "high": bar["high"],
                "low": bar["low"], "close": bar["close"], "volume": bar["volume"],
                "amount": bar["amount"],
            })

        if len(normalized) != len(rows):
            reasons["p1_rows_not_fully_reconstructed"] += len(rows) - len(normalized)
        if not normalized or normalized[-1].get("date") != anchor_day:
            reasons["p1_last_bar_does_not_match_snapshot_anchor_day"] += 1
        if normalized and any(normalized[index]["date"] >= normalized[index + 1]["date"] for index in range(len(normalized) - 1)):
            reasons["p1_bar_order_invalid"] += 1
        if reasons:
            return None, sorted(reasons)
        if matched_bar_refs is not None:
            matched_bar_refs.extend(verified_refs)
        return normalized, []

    def _forecast_snapshot_row_integrity(
        self, row: Any, *, expected_snapshot_id: str | None = None,
        expected_revision: int | None = None,
    ) -> tuple[bool, str]:
        if not isinstance(row, dict) or row.get("record_type") != "forecast_snapshot":
            return False, "forecast_snapshot_ledger_row_invalid"
        if expected_snapshot_id is not None and row.get("record_id") != expected_snapshot_id:
            return False, "forecast_snapshot_ledger_identity_mismatch"
        if expected_revision is not None:
            if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
                return False, "forecast_snapshot_requested_revision_invalid"
            if row.get("revision") != expected_revision:
                return False, "forecast_snapshot_ledger_revision_mismatch"
        ledger_ok, reason = KnowledgeGraphStore.record_ledger_integrity(row)
        if not ledger_ok:
            return False, reason
        artifact_error = forecast_snapshot_artifact_error(row["payload"])
        if artifact_error is not None:
            return False, artifact_error
        payload = row["payload"]
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        if "candidate_factor_evidence" in metadata:
            evidence = metadata.get("candidate_factor_evidence")
            evidence_sha256 = metadata.get("candidate_factor_evidence_sha256")
            evidence_readback_reason = None
            if (not isinstance(evidence, dict) or not isinstance(evidence_sha256, str)
                    or len(evidence_sha256) != 64 or sha256_json(evidence) != evidence_sha256
                    or evidence.get("instrument_id") != payload.get("instrument_id")
                    or evidence.get("formal_scoring_status") != "not_in_formal_scoring"
                    or evidence.get("factor_universe_status") != "unknown"
                    or evidence.get("factor_universe_denominator") is not None
                    or not isinstance(evidence.get("references"), list)):
                evidence_readback_reason = "candidate_factor_evidence_hash_or_binding_invalid"
            elif evidence.get("source_status") == "complete":
                try:
                    evidence_clock = _parse_time(evidence.get("as_of"), "candidate_factor_as_of")
                    snapshot_created = _parse_time(payload.get("created_at"), "forecast_snapshot_created_at")
                    if not isinstance(evidence_clock, datetime) or not isinstance(snapshot_created, datetime) or evidence_clock > snapshot_created:
                        evidence_readback_reason = "candidate_factor_evidence_clock_invalid"
                    else:
                        # Re-run the bounded instrument index scan at the saved T0.
                        # This verifies both the exact refs and that they are the
                        # latest revisions that existed by T0; later ledger arrivals
                        # must not affect the result.
                        rebuilt_evidence = _candidate_factor_evidence_for_instrument(
                            self.store, instrument_id=payload["instrument_id"],
                            as_of=evidence["as_of"],
                        )
                        if sha256_json(rebuilt_evidence) != evidence_sha256:
                            evidence_readback_reason = "candidate_factor_evidence_reference_unverifiable"
                except Exception:
                    evidence_readback_reason = "candidate_factor_evidence_reference_unverifiable"
            elif (evidence.get("source_status") != "unavailable"
                    or evidence.get("status") != "unavailable"
                    or evidence.get("references") != []
                    or evidence.get("observations") != []
                    or not isinstance(evidence.get("denominators"), dict)
                    or any(value is not None for value in evidence["denominators"].values())):
                evidence_readback_reason = "candidate_factor_evidence_failure_shape_invalid"
            row["candidate_factor_evidence_readback"] = (
                {"status": "unavailable", "reason": evidence_readback_reason}
                if evidence_readback_reason is not None
                else {"status": "verified", "reason": "candidate_factor_evidence_hash_and_pit_verified"}
            )
        windows = metadata.get("time_windows") if isinstance(metadata.get("time_windows"), dict) else {}
        if any(isinstance(window, dict) and isinstance(window.get("bar_count"), int)
               and not isinstance(window.get("bar_count"), bool) and window["bar_count"] > 0
               for window in windows.values()):
            try:
                refs_valid, _ = self._validate_input_refs(
                    metadata.get("input_refs"), payload.get("anchor_at"), payload.get("instrument_id"),
                )
            except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError):
                refs_valid = False
            if not refs_valid:
                return False, "forecast_window_source_unverifiable"
            try:
                for ref in metadata.get("input_refs", []):
                    if not isinstance(ref, dict) or ref.get("record_type") != "bar":
                        continue
                    bar_row = self.store.get_record("bar", ref.get("record_id"), ref.get("revision"))
                    bar = bar_row.get("payload") if isinstance(bar_row, dict) else None
                    bar_meta = bar.get("metadata") if isinstance(bar, dict) and isinstance(bar.get("metadata"), dict) else {}
                    permission_ref = bar_meta.get("source_permission_ref")
                    if not isinstance(permission_ref, dict):
                        return False, "forecast_window_current_permission_unverifiable"
                    current_permission = self._resolve_source_permission(
                        bar.get("source_id", ""), dataset="daily_ohlcv", as_of=self._now(),
                        doc_id=permission_ref.get("source_doc_id"),
                    )
                    if current_permission is None or current_permission.get("source_doc_payload_sha256") != permission_ref.get("source_doc_payload_sha256"):
                        return False, "forecast_window_current_permission_unverifiable"
            except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError):
                return False, "forecast_window_current_permission_unverifiable"
        retrieval = metadata.get("retrieval_snapshot")
        def visible_evidence(value):
            if isinstance(value, dict):
                if value.get("display_allowed") is True:
                    yield value
                for child in value.values():
                    yield from visible_evidence(child)
            elif isinstance(value, list):
                for child in value:
                    yield from visible_evidence(child)
        try:
            for evidence in visible_evidence(retrieval):
                doc_id, source_id = evidence.get("doc_id"), evidence.get("source_id")
                permission = self._resolve_source_permission(
                    source_id, dataset="company_documents", as_of=self._now(), doc_id=doc_id,
                )
                if permission is None or permission.get("content_sha256") != evidence.get("content_sha256"):
                    return False, "forecast_document_current_permission_unverifiable"
                source_row = self.store.get_record("source_document", doc_id, permission.get("source_doc_revision"))
                if not isinstance(source_row, dict) or source_row.get("payload_sha256") != permission.get("source_doc_payload_sha256"):
                    return False, "forecast_document_current_permission_unverifiable"
                eligible, _ = document_eligibility(source_row.get("payload"), self._now(), "display")
                if not eligible:
                    return False, "forecast_document_current_display_unavailable"
        except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError):
            return False, "forecast_document_current_permission_unverifiable"
        retrieval_error = snapshot_retrieval_binding_error(self.store, row["payload"])
        return (False, retrieval_error) if retrieval_error is not None else (True, "valid")

    def get_snapshot(self, snapshot_id: str, revision: int | None = None) -> dict[str, Any] | None:
        try:
            row = self.store.get_record("forecast_snapshot", snapshot_id, revision)
        except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError) as exc:
            raise ForecastSnapshotReadError("forecast_snapshot_read_failed") from exc
        if row is None:
            return None
        ledger_ok, integrity_reason = self._forecast_snapshot_row_integrity(
            row, expected_snapshot_id=snapshot_id, expected_revision=revision,
        )
        if integrity_reason == "forecast_retrieval_snapshot_read_failed":
            raise ForecastSnapshotReadError("forecast_snapshot_read_failed")
        if not ledger_ok:
            return None
        return row

    def list_snapshots(self, *, instrument_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("snapshot_limit_out_of_range")
        try:
            rows = self.store.iter_records("forecast_snapshot", instrument_id=instrument_id) if instrument_id is not None else self.store.iter_records("forecast_snapshot")
        except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError) as exc:
            raise ForecastSnapshotReadError("forecast_snapshot_read_failed") from exc

        def guarded_rows():
            try:
                yield from rows
            except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError) as exc:
                # A corrupt or interrupted ledger scan makes the list's
                # denominator incomplete; never return its partial prefix as
                # a complete history page.
                raise ForecastSnapshotReadError("forecast_snapshot_read_failed") from exc

        listed_rows: list[dict[str, Any]] = []
        for index, row in enumerate(guarded_rows(), start=1):
            valid, reason = self._forecast_snapshot_row_integrity(row)
            if valid:
                listed_rows.append(row)
                continue
            raw_id = row.get("record_id") if isinstance(row, dict) else None
            display_id = raw_id if isinstance(raw_id, str) and raw_id else f"invalid-record-{index}"
            raw_revision = row.get("revision") if isinstance(row, dict) else None
            display_revision = (
                raw_revision if isinstance(raw_revision, int) and not isinstance(raw_revision, bool) and raw_revision > 0
                else None
            )
            raw_created_at = row.get("created_at") if isinstance(row, dict) else None
            try:
                parsed_created_at = _parse_time(raw_created_at, "snapshot_list_ledger_created_at")
                safe_created_at = (
                    parsed_created_at.astimezone(timezone.utc).isoformat()
                    if isinstance(parsed_created_at, datetime) else ""
                )
            except (ContractError, TypeError, ValueError):
                safe_created_at = ""
            listed_rows.append({
                "record_type": "forecast_snapshot",
                "record_id": display_id,
                "revision": display_revision,
                "created_at": safe_created_at,
                "integrity_status": "invalid",
                "integrity_reason": reason,
                "payload": {
                    "snapshot_id": display_id,
                    "instrument_id": "unknown",
                    "anchor_at": "unknown",
                    "output_status": "unavailable",
                    "reason_codes": ["snapshot_ledger_invalid"],
                    "metadata": {"research_only": True, "formal_chain_touched": False},
                },
            })

        def sort_created_at(item: dict[str, Any]) -> str:
            if item.get("integrity_status") == "invalid":
                return item.get("created_at", "")
            payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
            try:
                created = _parse_time(payload.get("created_at"), "snapshot_created_at")
                return created.astimezone(timezone.utc).isoformat() if isinstance(created, datetime) else ""
            except (ContractError, TypeError, ValueError):
                return ""

        return heapq.nlargest(
            limit, listed_rows,
            key=lambda item: (sort_created_at(item), item.get("record_id", "")),
        )

    def get_latest_label(self, snapshot_id: str) -> dict[str, Any] | None:
        snapshot = self.get_snapshot(snapshot_id)
        if snapshot is None:
            return None
        label_id = sha256_json({"snapshot_id": snapshot_id, "target_version": snapshot["payload"].get("target_version")})
        return self.store.get_record("label_event", label_id)

    def freeze_universe_roster(self, trial_version_id: str, *, anchor_at: str) -> dict[str, Any]:
        """Freeze the preregistered 1,000-stock PIT roster from the local ledger."""
        trial_row = self.store.get_record("trial_spec", trial_version_id)
        if trial_row is None:
            return {"status": "unavailable", "reason": "frozen_trial_spec_not_found"}
        spec = trial_row.get("payload") if isinstance(trial_row.get("payload"), dict) else {}
        try:
            spec = validate_record("trial_spec", spec)
            registration = validate_preregistration(
                spec.get("metadata"), frozen_at=spec["frozen_at"],
                fit_data_cutoff=spec["fit_data_cutoff"],
            )
            anchor = _parse_time(anchor_at, "roster_anchor")
            start = _parse_time(registration["evaluation_start"], "evaluation_start")
            end = _parse_time(registration["evaluation_end"], "evaluation_end")
            created = _parse_time(self._now(), "roster_created_at")
        except (KeyError, ContractError, TypeError, ValueError) as exc:
            return {"status": "unavailable", "reason": f"roster_preregistration_or_time_invalid:{type(exc).__name__}"}
        if spec.get("status") != "frozen" or not all(isinstance(value, datetime) for value in (anchor, start, end, created)):
            return {"status": "unavailable", "reason": "frozen_trial_and_instant_anchor_required"}
        if not start <= anchor <= end:
            return {"status": "unavailable", "reason": "roster_anchor_outside_preregistered_evaluation_window"}
        if anchor not in {_parse_time(item, "evaluation_anchor") for item in registration["evaluation_anchors"]}:
            return {"status": "unavailable", "reason": "roster_anchor_not_in_preregistered_schedule"}
        if created > anchor:
            return {"status": "unavailable", "reason": "roster_must_be_frozen_before_or_at_anchor"}
        policy = registration["universe_policy"]
        sample_size = policy["sample_size"]
        seed = spec["random_seed"]
        anchor_text = anchor.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

        latest: dict[str, dict[str, Any]] = {}
        scanned_rows = 0
        instrument_iter = getattr(self.store, "iter_records", None)
        instrument_rows = (instrument_iter("instrument") if callable(instrument_iter)
                           else self.store.list_records("instrument"))
        for row in instrument_rows:
            scanned_rows += 1
            try:
                recorded_at = _parse_time(row.get("created_at"), "instrument_record_created_at")
                if not isinstance(recorded_at, datetime) or recorded_at > anchor:
                    continue
            except (ContractError, TypeError, ValueError):
                continue
            record_id = row.get("record_id")
            revision = row.get("revision")
            if not isinstance(record_id, str) or isinstance(revision, bool) or not isinstance(revision, int):
                continue
            current = latest.get(record_id)
            if current is None or int(current.get("revision", 0)) < revision:
                latest[record_id] = row

        source_rows = []
        source_refs = []
        for record_id, row in sorted(latest.items()):
            payload = row.get("payload")
            try:
                payload = validate_record("instrument", payload)
            except (ContractError, TypeError):
                continue
            if payload.get("instrument_id") != record_id or row.get("payload_sha256") != sha256_json(payload):
                continue
            source_rows.append(payload)
            source_refs.append({
                "record_type": "instrument", "record_id": record_id,
                "revision": row["revision"], "payload_sha256": row["payload_sha256"],
                "created_at": row["created_at"],
            })
        sampled = sample_asof_universe(source_rows, anchor_at=anchor_text, seed=seed, sample_size=sample_size)
        refs_by_id = {ref["record_id"]: ref for ref in source_refs}
        eligible_ids = sampled.get("eligible_instrument_ids", [])
        selected_ids = sampled.get("selected_instrument_ids", [])
        eligible_refs = [refs_by_id[item] for item in eligible_ids if item in refs_by_id]
        selected_refs = [refs_by_id[item] for item in selected_ids if item in refs_by_id]
        if len(eligible_refs) != len(eligible_ids) or len(selected_refs) != len(selected_ids):
            return {"status": "unavailable", "reason": "roster_source_reference_resolution_failed"}

        body = {
            "schema_version": 1, "revision": 1,
            "trial_version_id": trial_version_id, "trial_spec_sha256": spec["spec_sha256"],
            "anchor_at": anchor_text, "sampling_seed": seed,
            "universe_policy_sha256": sha256_json(policy),
            "source_pool_count": len(source_refs), "eligible_pool_count": len(eligible_refs),
            "requested_sample_size": sample_size, "selected_count": len(selected_ids),
            "source_pool_sha256": sha256_json(source_refs),
            "eligible_pool_sha256": sha256_json(eligible_refs),
            "source_pool_refs": source_refs,
            "eligible_instrument_ids": eligible_ids,
            "eligible_instrument_refs": eligible_refs,
            "selected_instrument_ids": selected_ids,
            "selected_instrument_refs": selected_refs,
            "status": sampled["status"],
            "exclusions": sampled.get("excluded", {}),
            "metadata": {
                "selection": policy["selection"], "shortfall_policy": policy["shortfall"],
                "source_ledger_rows_scanned": scanned_rows,
            },
        }
        if sampled.get("reason"):
            body["reason"] = sampled["reason"]
        digest = sha256_json(body)
        payload = {
            **body, "roster_id": digest, "roster_sha256": digest,
            "created_at": created.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
        try:
            payload = validate_record("universe_roster", payload)
        except (ContractError, TypeError, ValueError) as exc:
            return {"status": "unavailable", "reason": f"roster_contract_invalid:{type(exc).__name__}"}

        roster_iter = getattr(self.store, "iter_records", None)
        roster_rows = (roster_iter("universe_roster") if callable(roster_iter)
                       else self.store.list_records("universe_roster"))
        for existing in roster_rows:
            prior = existing.get("payload") if isinstance(existing.get("payload"), dict) else {}
            if prior.get("trial_version_id") != trial_version_id or prior.get("anchor_at") != anchor_text:
                continue
            if (existing.get("record_id") == digest and prior.get("roster_sha256") == digest
                    and existing.get("payload_sha256") == sha256_json(prior)):
                return {"status": prior.get("status"), "roster": prior, "stored": existing, "idempotent_replay": True}
            return {"status": "unavailable", "reason": "roster_already_frozen_for_trial_anchor", "existing_roster_id": existing.get("record_id")}
        try:
            stored = self.store.append("universe_roster", payload, pit_anchor_at=anchor_text)
        except (ContractError, ValueError, TypeError, OSError, StorageBoundaryError) as exc:
            return {"status": "unavailable", "reason": f"universe_roster_append_failed:{type(exc).__name__}"}
        return {"status": sampled["status"], "roster": payload, "stored": stored, "idempotent_replay": False}

    def _resolve_evaluation_snapshot(
        self, raw: Any, *, instrument_id: str, anchor_at: str, method_version: str,
        target_version: str, candidate_code_sha256: str | None = None,
    ) -> dict[str, Any] | None:
        """Resolve one slot's prediction from its own ledger reference."""
        if isinstance(raw, str):
            snapshot_id, requested_revision, requested_hash = raw, None, None
        elif isinstance(raw, dict):
            snapshot_id = raw.get("snapshot_id")
            requested_revision = raw.get("revision")
            requested_hash = raw.get("payload_sha256")
        else:
            return None
        if not isinstance(snapshot_id, str) or not snapshot_id:
            return None
        if requested_revision is not None and (
            type(requested_revision) is not int or requested_revision < 1
        ):
            return None

        try:
            stored = self.store.get_record("forecast_snapshot", snapshot_id, requested_revision)
            ledger_ok, _ = self._forecast_snapshot_row_integrity(
                stored, expected_snapshot_id=snapshot_id, expected_revision=requested_revision,
            )
            if not ledger_ok or (
                requested_hash is not None and requested_hash != stored["payload_sha256"]
            ):
                return None
            payload = stored["payload"]
            if (payload["instrument_id"] != instrument_id or payload["anchor_at"] != anchor_at
                    or payload["model_version"] != method_version or payload["target_version"] != target_version):
                return None
            metadata = payload["metadata"]
            refs = metadata["input_refs"]
            if (metadata.get("research_only") is not True
                    or metadata.get("formal_chain_touched") is not False
                    or not refs):
                return None
            market_tz = ZoneInfo("Asia/Shanghai")
            created = _parse_time(payload["created_at"], "forecast_snapshot_created_at")
            recorded = _parse_time(stored["created_at"], "forecast_snapshot_ledger_created_at")
            anchor = _parse_time(anchor_at, "forecast_snapshot_anchor")
            if (not anchor <= created <= recorded
                    or recorded.astimezone(market_tz).date() != anchor.astimezone(market_tz).date()):
                return None
            if candidate_code_sha256 is not None:
                forecasts = metadata.get("candidate_forecasts")
                manifest = forecasts.get("implementation_manifest") if isinstance(forecasts, dict) else None
                if (not isinstance(manifest, dict)
                        or manifest.get("pipeline_code_sha256") != candidate_code_sha256):
                    return None
            refs_available, _ = self._validate_input_refs(refs, anchor_at, instrument_id)
            return stored if refs_available else None
        except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, StorageBoundaryError):
            return None

    def evaluate(self, slots: Iterable[dict[str, Any]], *, method_ids: Iterable[str], trial_version_id: str, method_versions: dict[str, str], sampling_seed: int, source_lock_sha256: str | None = None, historical_diagnostic: bool = False, inference_artifact: dict[str, Any] | None = None) -> dict[str, Any]:
        raw_slots = list(slots)
        methods = list(method_ids)
        if (any(not isinstance(method, str) or not method for method in methods)
                or len(set(methods)) != len(methods) or not {"B0", "B1", "B2", "candidate"}.issubset(methods)
                or not isinstance(method_versions, dict)
                or any(not isinstance(key, str) or not key or not isinstance(value, str) or not value for key, value in method_versions.items())
                or not set(methods).issubset(method_versions)):
            return {"status": "not_evaluable", "reason": "paired_method_versions_or_baselines_invalid", "slot_count": len(raw_slots)}
        trial_row = self.store.get_record("trial_spec", trial_version_id)
        if trial_row is None:
            return {"status": "not_evaluable", "reason": "frozen_trial_spec_not_found", "slot_count": len(raw_slots)}
        if trial_row.get("record_type") != "trial_spec" or trial_row.get("record_id") != trial_version_id:
            return {"status": "not_evaluable", "reason": "frozen_trial_spec_ledger_identity_mismatch", "slot_count": len(raw_slots)}
        ledger_ok, ledger_reason = KnowledgeGraphStore.record_ledger_integrity(trial_row)
        if not ledger_ok:
            return {"status": "not_evaluable", "reason": f"frozen_trial_spec_ledger_invalid:{ledger_reason}", "slot_count": len(raw_slots)}
        try:
            trial_spec = validate_record("trial_spec", trial_row.get("payload"))
            registration = validate_preregistration(
                trial_spec.get("metadata"), frozen_at=trial_spec["frozen_at"],
                fit_data_cutoff=trial_spec["fit_data_cutoff"],
            )
        except (ContractError, KeyError, TypeError, ValueError):
            return {"status": "not_evaluable", "reason": "frozen_trial_preregistration_invalid", "slot_count": len(raw_slots)}
        if trial_spec.get("trial_version_id") != trial_version_id:
            return {"status": "not_evaluable", "reason": "frozen_trial_spec_payload_identity_mismatch", "slot_count": len(raw_slots)}
        if trial_spec.get("status") != "frozen":
            return {"status": "not_evaluable", "reason": "trial_spec_not_frozen", "slot_count": len(raw_slots)}
        if (method_versions != registration["method_versions"]
                or set(methods) != set(registration["method_versions"])):
            return {"status": "not_evaluable", "reason": "method_versions_differ_from_frozen_trial", "slot_count": len(raw_slots)}
        if trial_spec.get("pipeline_code_sha256") != registration.get("candidate_code_sha256"):
            return {"status": "not_evaluable", "reason": "candidate_pipeline_code_hash_differs_from_preregistration", "slot_count": len(raw_slots)}
        if isinstance(sampling_seed, bool) or sampling_seed != trial_spec.get("random_seed"):
            return {"status": "not_evaluable", "reason": "sampling_seed_differs_from_frozen_trial", "slot_count": len(raw_slots)}

        expected_anchors = {
            _parse_time(item, "evaluation_anchor") for item in registration["evaluation_anchors"]
        }
        diagnostic_ranges = [
            (_parse_time(item["start"], "diagnostic_start"), _parse_time(item["end"], "diagnostic_end"))
            for item in registration["diagnostic_only_ranges"]
        ]

        # Only immutable, complete, preregistered rosters can define the
        # evaluation denominator. Caller-provided slot membership is never
        # allowed to silently omit a selected instrument.
        roster_rows: dict[str, dict[str, Any]] = {}
        roster_anchor_ids: dict[datetime, str] = {}
        roster_failures: list[dict[str, Any]] = []
        roster_hashes: list[dict[str, str]] = []
        for row in self.store.iter_records("universe_roster"):
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            if payload.get("trial_version_id") != trial_version_id:
                continue
            try:
                canonical = validate_record("universe_roster", payload)
                created = _parse_time(row.get("created_at"), "roster_ledger_created_at")
                anchor = _parse_time(canonical["anchor_at"], "roster_anchor")
            except (ContractError, KeyError, TypeError, ValueError):
                continue
            if row.get("record_id") != canonical.get("roster_id") or row.get("payload_sha256") != sha256_json(canonical):
                continue
            if not isinstance(created, datetime) or not isinstance(anchor, datetime) or created > anchor:
                continue
            if canonical.get("trial_spec_sha256") != trial_spec.get("spec_sha256"):
                continue
            if canonical.get("sampling_seed") != sampling_seed:
                continue
            if canonical.get("universe_policy_sha256") != sha256_json(registration["universe_policy"]):
                continue
            if historical_diagnostic:
                if not any(isinstance(start, datetime) and isinstance(end, datetime) and start <= anchor <= end for start, end in diagnostic_ranges):
                    continue
            elif anchor not in expected_anchors:
                continue
            roster_id = canonical["roster_id"]
            if canonical.get("status") != "ready" or canonical.get("selected_count") != 1000:
                roster_failures.append({
                    "roster_id": roster_id, "anchor_at": canonical.get("anchor_at"),
                    "status": canonical.get("status"), "selected_count": canonical.get("selected_count"),
                    "requested_sample_size": canonical.get("requested_sample_size"),
                })
                continue
            if isinstance(anchor, datetime):
                existing_anchor_roster = roster_anchor_ids.get(anchor)
                if existing_anchor_roster is not None and existing_anchor_roster != roster_id:
                    return {"status": "not_evaluable", "reason": "multiple_frozen_rosters_for_anchor", "slot_count": len(raw_slots)}
                roster_anchor_ids[anchor] = roster_id
            prior = roster_rows.get(roster_id)
            if prior is not None and prior.get("payload_sha256") != row.get("payload_sha256"):
                return {"status": "not_evaluable", "reason": "duplicate_roster_identity_conflict", "slot_count": len(raw_slots)}
            roster_rows[roster_id] = {"payload": canonical, "payload_sha256": row["payload_sha256"]}
        if roster_failures and not historical_diagnostic:
            return {
                "status": "not_evaluable", "reason": "preregistered_roster_shortfall_or_unavailable",
                "slot_count": len(raw_slots), "roster_failures": roster_failures,
            }
        if not roster_rows:
            return {"status": "not_evaluable", "reason": "no_complete_preregistered_universe_rosters", "slot_count": len(raw_slots)}
        if not historical_diagnostic and set(roster_anchor_ids) != expected_anchors:
            missing = sorted(item.isoformat() for item in expected_anchors - set(roster_anchor_ids))
            return {
                "status": "not_evaluable", "reason": "frozen_roster_schedule_incomplete",
                "slot_count": len(raw_slots), "expected_anchor_count": len(expected_anchors),
                "available_anchor_count": len(roster_anchor_ids), "missing_anchors": missing,
            }

        roster_slots: dict[str, dict[str, dict[str, Any]]] = {roster_id: {} for roster_id in roster_rows}
        for item in raw_slots:
            if not isinstance(item, dict):
                return {"status": "not_evaluable", "reason": "slot_contract_invalid", "slot_count": len(raw_slots)}
            roster_id = item.get("universe_roster_id")
            roster_entry = roster_rows.get(roster_id) if isinstance(roster_id, str) else None
            if roster_entry is None:
                return {"status": "not_evaluable", "reason": "slot_missing_or_unknown_universe_roster", "slot_count": len(raw_slots)}
            roster = roster_entry["payload"]
            instrument_id = item.get("instrument_id")
            if not isinstance(instrument_id, str) or instrument_id not in roster["selected_instrument_ids"]:
                return {"status": "not_evaluable", "reason": "slot_instrument_not_in_frozen_roster", "slot_count": len(raw_slots)}
            try:
                slot_anchor = _parse_time(item.get("anchor_at"), "slot_anchor")
                roster_anchor = _parse_time(roster["anchor_at"], "roster_anchor")
            except (ContractError, TypeError, ValueError):
                return {"status": "not_evaluable", "reason": "slot_anchor_invalid", "slot_count": len(raw_slots)}
            if not isinstance(slot_anchor, datetime) or slot_anchor != roster_anchor:
                return {"status": "not_evaluable", "reason": "slot_anchor_differs_from_frozen_roster", "slot_count": len(raw_slots)}
            by_instrument = roster_slots[roster_id]
            if instrument_id in by_instrument:
                return {"status": "not_evaluable", "reason": "duplicate_instrument_slot", "slot_count": len(raw_slots)}
            canonical_slot = dict(item)
            canonical_slot["slot_id"] = sha256_json({
                "trial_version_id": trial_version_id, "universe_roster_id": roster_id,
                "instrument_id": instrument_id, "anchor_at": roster["anchor_at"],
            })
            canonical_slot["universe_roster_id"] = roster_id
            by_instrument[instrument_id] = canonical_slot

        for roster_id, entry in roster_rows.items():
            roster = entry["payload"]
            source_instruments: list[dict[str, Any]] = []
            for source_ref in roster["source_pool_refs"]:
                instrument_row = self.store.get_record("instrument", source_ref["record_id"], source_ref["revision"])
                if (instrument_row is None or instrument_row.get("payload_sha256") != source_ref["payload_sha256"]
                        or instrument_row.get("record_id") != source_ref["record_id"]
                        or instrument_row.get("created_at") != source_ref["created_at"]
                        or instrument_row.get("payload_sha256") != sha256_json(instrument_row.get("payload"))):
                    return {
                        "status": "not_evaluable", "reason": "roster_source_instrument_ledger_mismatch",
                        "slot_count": len(raw_slots), "roster_id": roster_id,
                        "instrument_id": source_ref.get("record_id"),
                    }
                try:
                    if _parse_time(instrument_row.get("created_at"), "instrument_ledger_created_at") > _parse_time(roster["anchor_at"], "roster_anchor"):
                        raise ValueError("instrument_record_after_anchor")
                except (ContractError, TypeError, ValueError):
                    return {
                        "status": "not_evaluable", "reason": "roster_source_instrument_not_point_in_time",
                        "slot_count": len(raw_slots), "roster_id": roster_id,
                        "instrument_id": source_ref.get("record_id"),
                    }
                source_instruments.append(instrument_row["payload"])
            reproduced = sample_asof_universe(
                source_instruments, anchor_at=roster["anchor_at"],
                seed=roster["sampling_seed"], sample_size=roster["requested_sample_size"],
            )
            reproduced_eligible = reproduced.get("eligible_instrument_ids", [])
            reproduced_selected = reproduced.get("selected_instrument_ids", [])
            if (reproduced["status"] != roster["status"]
                    or reproduced_eligible != roster["eligible_instrument_ids"]
                    or reproduced_selected != roster["selected_instrument_ids"]):
                return {
                    "status": "not_evaluable", "reason": "frozen_roster_selection_reproduction_mismatch",
                    "slot_count": len(raw_slots), "roster_id": roster_id,
                }
            selected = roster["selected_instrument_ids"]
            by_instrument = roster_slots[roster_id]
            if set(by_instrument) != set(selected) or len(by_instrument) != 1000:
                return {
                    "status": "not_evaluable", "reason": "evaluation_slots_do_not_cover_frozen_roster",
                    "slot_count": len(raw_slots), "roster_id": roster_id,
                    "expected_slots": 1000, "received_slots": len(by_instrument),
                }
            roster_hashes.append({
                "roster_id": roster_id, "anchor_at": roster["anchor_at"],
                "roster_sha256": entry["payload_sha256"],
            })

        roster_hashes.sort(key=lambda item: item["roster_id"])
        computed_source_lock = sha256_json(roster_hashes)
        if source_lock_sha256 is not None and source_lock_sha256 != computed_source_lock:
            return {"status": "not_evaluable", "reason": "caller_source_lock_differs_from_frozen_rosters", "slot_count": len(raw_slots)}

        canonical_slots = []
        common_input_mismatches = []
        candidate_models: set[tuple[str, str]] = set()
        candidate_model_binding_missing = 0
        candidate_direction_model_bindings = 0
        label_refs: list[dict[str, Any]] = []
        snapshot_refs_by_identity: dict[tuple[str, int], dict[str, Any]] = {}
        for roster_id in sorted(roster_slots):
            roster = roster_rows[roster_id]["payload"]
            by_instrument = roster_slots[roster_id]
            for instrument_id in roster["selected_instrument_ids"]:
                slot = by_instrument[instrument_id]
                raw_predictions = slot.get("predictions") if isinstance(slot.get("predictions"), dict) else {}
                predictions = {}
                used_snapshot_ids: set[str] = set()
                market_input_hashes = {}
                for method_id in methods:
                    raw_prediction = raw_predictions.get(method_id)
                    if raw_prediction is None:
                        predictions[method_id] = None
                        continue
                    stored_prediction = self._resolve_evaluation_snapshot(
                        raw_prediction, instrument_id=instrument_id, anchor_at=roster["anchor_at"],
                        method_version=method_versions[method_id], target_version=registration["label_version"],
                        candidate_code_sha256=registration["candidate_code_sha256"] if method_id == "candidate" else None,
                    )
                    if stored_prediction is None:
                        predictions[method_id] = {"invalid_record": True}
                        continue
                    snapshot_id = stored_prediction["record_id"]
                    if snapshot_id in used_snapshot_ids:
                        return {
                            "status": "not_evaluable",
                            "reason": "forecast_snapshot_reused_across_methods",
                            "slot_count": len(raw_slots),
                            "slot_id": slot["slot_id"],
                        }
                    used_snapshot_ids.add(snapshot_id)
                    predictions[method_id] = stored_prediction["payload"]
                    if method_id == "candidate":
                        forecasts = predictions[method_id]["metadata"].get("candidate_forecasts")
                        score = forecasts.get("factor_model_score") if isinstance(forecasts, dict) else None
                        model_id = score.get("model_snapshot_id") if isinstance(score, dict) else None
                        model_hash = score.get("model_ledger_payload_sha256") if isinstance(score, dict) else None
                        if isinstance(model_id, str) and model_id and isinstance(model_hash, str) and model_hash:
                            candidate_models.add((model_id, model_hash))
                            if predictions[method_id]["output_status"] in {"up", "down"}:
                                candidate_direction_model_bindings += 1
                        else:
                            candidate_model_binding_missing += 1
                    refs = predictions[method_id]["metadata"]["input_refs"]
                    bar_refs = sorted(
                        (ref["record_id"], ref["revision"], ref["payload_sha256"])
                        for ref in refs if ref.get("record_type") == "bar"
                    )
                    market_input_hashes[method_id] = sha256_json(bar_refs) if bar_refs else None
                    identity = (stored_prediction["record_id"], stored_prediction["revision"])
                    snapshot_refs_by_identity[identity] = {
                        "record_type": "forecast_snapshot", "record_id": identity[0], "revision": identity[1],
                        "payload_sha256": stored_prediction["payload_sha256"],
                        "recorded_at": stored_prediction["created_at"],
                    }
                # Labels are resolved from the immutable ledger by prediction
                # snapshot identity. Caller-supplied label payloads are ignored,
                # so the evaluation cannot cherry-pick or rewrite outcomes.
                canonical_labels = []
                snapshot_ids = sorted({
                    prediction["snapshot_id"] for prediction in predictions.values()
                    if isinstance(prediction, dict) and not prediction.get("invalid_record")
                    and prediction.get("instrument_id") == instrument_id
                    and prediction.get("anchor_at") == roster["anchor_at"]
                    and prediction.get("target_version") == trial_spec.get("target_version")
                })
                for snapshot_id in snapshot_ids:
                    label_id = sha256_json({"snapshot_id": snapshot_id, "target_version": trial_spec["target_version"]})
                    stored = self.store.get_record("label_event", label_id)
                    if stored is None:
                        continue
                    if (stored.get("record_id") != label_id
                            or stored.get("payload_sha256") != sha256_json(stored.get("payload"))):
                        canonical_labels.append({"invalid_record": True})
                        continue
                    label = stored.get("payload")
                    try:
                        label = validate_record("label_event", label)
                        if label.get("snapshot_id") != snapshot_id or label.get("target_version") != trial_spec.get("target_version"):
                            raise ContractError("label_snapshot_identity_mismatch", "label must match its deterministic snapshot identity")
                    except (ContractError, TypeError):
                        canonical_labels.append({"invalid_record": True})
                        continue
                    canonical_labels.append(label)
                    label_refs.append({"record_type": "label_event", "record_id": stored["record_id"], "revision": stored["revision"], "payload_sha256": stored["payload_sha256"]})
                if market_input_hashes and (
                    None in market_input_hashes.values()
                    or len(set(market_input_hashes.values())) > 1
                ):
                    common_input_mismatches.append({
                        "slot_id": slot["slot_id"],
                        "reason": "common_market_input_missing_or_mismatched",
                        "market_input_sha256_by_method": market_input_hashes,
                    })
                    predictions = {
                        method_id: {"invalid_record": True} if prediction is not None else None
                        for method_id, prediction in predictions.items()
                    }
                canonical_slots.append({
                    "slot_id": slot["slot_id"], "universe_roster_id": roster_id,
                    "instrument_id": instrument_id, "anchor_at": roster["anchor_at"],
                    "predictions": predictions, "labels": canonical_labels,
                })

        slot_roster_sha256 = computed_source_lock
        input_manifest = {
            "candidate_models": [
                {"record_id": model_id, "payload_sha256": digest}
                for model_id, digest in sorted(candidate_models)
            ],
            "candidate_model_binding_missing": candidate_model_binding_missing,
            "candidate_direction_model_bindings": candidate_direction_model_bindings,
            "trial": {
                "record_type": "trial_spec",
                "record_id": trial_version_id,
                "revision": trial_row["revision"],
                "payload_sha256": trial_row["payload_sha256"],
                "spec_sha256": trial_spec["spec_sha256"],
            },
            "rosters": roster_hashes,
            "snapshots": sorted(snapshot_refs_by_identity.values(), key=lambda item: (item["record_id"], item["revision"])),
            "labels": sorted({sha256_json(item): item for item in label_refs}.values(), key=lambda item: (item["record_id"], item["revision"])),
        }
        source_manifest_sha256 = sha256_json(input_manifest)
        report = paired_direction_report(
            canonical_slots, method_ids=methods, trial_version_id=trial_version_id,
            method_versions=method_versions, sampling_seed=sampling_seed,
            source_lock_sha256=slot_roster_sha256,
            historical_diagnostic=historical_diagnostic,
        )
        report["source_manifest"] = input_manifest
        report["source_manifest_sha256"] = source_manifest_sha256
        report["summary"]["source_manifest_sha256"] = source_manifest_sha256
        report["summary"]["roster_count"] = len(roster_rows)
        report["summary"]["expected_roster_count"] = len(expected_anchors) if not historical_diagnostic else len(roster_rows)
        report["summary"]["roster_ids"] = sorted(roster_rows)
        report["summary"]["common_input_mismatches"] = common_input_mismatches
        record = report.get("evaluation_record")
        if isinstance(record, dict):
            report_sha256 = sha256_json({"summary": report["summary"], "paired_rows": report["paired_rows"]})
            record = dict(record)
            record["report_sha256"] = report_sha256
            report["evaluation_record"] = record
        acceptance_gate = evaluate_frozen_gate(
            trial_spec,
            report,
            inference_artifact=inference_artifact,
        )
        report["acceptance_gate"] = acceptance_gate
        record = report.get("evaluation_record")
        if isinstance(record, dict):
            record = dict(record)
            metadata = dict(record.get("metadata") or {})
            metadata["acceptance_gate"] = acceptance_gate
            acceptance_gate_sha256 = sha256_json(acceptance_gate)
            metadata["acceptance_gate_sha256"] = acceptance_gate_sha256
            metadata["source_manifest"] = input_manifest
            metadata["source_manifest_sha256"] = source_manifest_sha256
            record["metadata"] = metadata
            record["evaluation_id"] = self._bound_evaluation_id(record, acceptance_gate_sha256)
            record = validate_record("evaluation_run", record)
            report["evaluation_record"] = record
            report["stored_evaluation"] = self.store.append("evaluation_run", record)
        return report

    @staticmethod
    def _bound_evaluation_id(record: dict[str, Any], gate_sha256: str) -> str:
        return sha256_json({
            "trial_version_id": record["trial_version_id"],
            "roster_sha256": record["slot_roster_sha256"],
            "report_sha256": record["report_sha256"],
            "sampling_seed": record["sampling_seed"],
            "acceptance_gate_sha256": gate_sha256,
        })

    @staticmethod
    def _paired_record_ref(row: dict[str, Any]) -> dict[str, Any]:
        return {key: row[key] for key in ("record_type", "record_id", "revision", "payload_sha256")}

    def register_paired_cohort(self, *, m0_trial_version_id: str, m1_trial_version_id: str, anchor_at: str) -> dict[str, Any]:
        """Freeze an append-only paired cohort only from already frozen KG evidence.

        Pair identifiers, roles, target, cutoff, and the compatibility manifest
        must already be embedded in both immutable trial specs. This method
        never manufactures historical trial bindings from caller hashes.
        """
        try:
            trial_rows = [self.store.get_record("trial_spec", item) for item in
                          (m0_trial_version_id, m1_trial_version_id)]
            if any(row is None for row in trial_rows):
                raise ValueError("paired_trial_spec_missing")
            for row, expected_id in zip(trial_rows, (m0_trial_version_id, m1_trial_version_id)):
                if (row.get("record_type") != "trial_spec" or row.get("record_id") != expected_id
                        or not KnowledgeGraphStore.record_ledger_integrity(row)[0]):
                    raise ValueError("paired_trial_spec_ledger_invalid")
            specs = [validate_record("trial_spec", row["payload"]) for row in trial_rows]
            if any(spec.get("status") != "frozen" for spec in specs):
                raise ValueError("paired_trial_spec_not_frozen")
            metadata = [spec.get("metadata") if isinstance(spec.get("metadata"), dict) else {} for spec in specs]
            manifests = [item.get("paired_manifest") for item in metadata]
            if not isinstance(manifests[0], dict) or manifests[0] != manifests[1]:
                raise ValueError("paired_manifest_missing_or_mismatched_in_frozen_trial_specs")
            manifest = manifests[0]
            from analysis.research.paired_trial_manifest import validate_paired_trial_specs
            pairing = validate_paired_trial_specs(specs[0], specs[1], manifest=manifest)
            if pairing.get("status") != "ready":
                reasons = ",".join(pairing.get("reason_codes", [])) or "paired_manifest_not_ready"
                raise ValueError("paired_trial_contract_invalid:" + reasons)
            experiment = manifest.get("paired_experiment_id")
            versions = {"m0": m0_trial_version_id, "m1": m1_trial_version_id}
            for side, item in zip(("m0", "m1"), metadata):
                if (item.get("paired_role") != side
                        or item.get("paired_trial_version_ids") != versions
                        or item.get("paired_experiment_id") != experiment
                        or item.get("common_manifest_sha256") != manifest.get("manifest_sha256")
                        or not isinstance(item.get("paired_model_version"), str)
                        or not item["paired_model_version"].strip()):
                    raise ValueError(f"{side}_paired_binding_missing_or_mismatched_in_frozen_trial_spec")
            if specs[0]["target_version"] != specs[1]["target_version"] or manifest.get("label_version") != specs[0]["target_version"]:
                raise ValueError("paired_target_version_mismatch")
            if specs[0]["target_version"] != TARGET_VERSION:
                raise ValueError("paired_target_version_unsupported")
            shared = manifest.get("shared_design") if isinstance(manifest.get("shared_design"), dict) else {}
            if shared.get("paired_trial_version_ids") != versions:
                raise ValueError("paired_trial_versions_missing_from_frozen_manifest")
            if type(shared.get("horizon")) is not int or shared["horizon"] != 3:
                raise ValueError("paired_horizon_missing_or_not_three")
            cutoff_text = shared.get("decision_cutoff_at")
            cutoff = _parse_time(cutoff_text, "decision_cutoff_at")
            anchor = _parse_time(anchor_at, "anchor_at")
            if not isinstance(cutoff, datetime) or not isinstance(anchor, datetime) or cutoff > anchor:
                raise ValueError("paired_decision_cutoff_order_invalid")
            for spec in specs:
                registration = validate_preregistration(spec.get("metadata"), frozen_at=spec["frozen_at"], fit_data_cutoff=spec["fit_data_cutoff"])
                if anchor not in {_parse_time(value, "evaluation_anchor") for value in registration["evaluation_anchors"]}:
                    raise ValueError("paired_anchor_not_preregistered")
            frozen_at = self._now()
            frozen_clock = _parse_time(frozen_at, "paired_cohort_frozen_at")
            if not isinstance(frozen_clock, datetime) or frozen_clock > cutoff:
                raise ValueError("paired_cohort_must_be_frozen_before_decision_cutoff")

            roster_rows_by_side = []
            roster_payloads = []
            for side, spec, trial_row in zip(("m0", "m1"), specs, trial_rows):
                matching = []
                for row in self.store.iter_records("universe_roster"):
                    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
                    if payload.get("trial_version_id") != spec["trial_version_id"]:
                        continue
                    try:
                        if _parse_time(payload.get("anchor_at"), "roster_anchor") == anchor:
                            matching.append(row)
                    except (ContractError, TypeError, ValueError):
                        continue
                if len(matching) != 1:
                    raise ValueError(f"{side}_roster_missing_or_ambiguous_for_anchor")
                row = matching[0]
                if not KnowledgeGraphStore.record_ledger_integrity(row)[0]:
                    raise ValueError(f"{side}_roster_ledger_invalid")
                roster = validate_record("universe_roster", row["payload"])
                if (roster["trial_spec_sha256"] != trial_row["payload"]["spec_sha256"]
                        or roster["status"] != "ready"
                        or roster["selected_count"] != roster["requested_sample_size"]
                        or roster["sampling_seed"] != spec["random_seed"]
                        or roster["universe_policy_sha256"] != sha256_json(registration["universe_policy"])):
                    raise ValueError(f"{side}_roster_not_complete_or_not_bound_to_frozen_trial")
                recorded = _parse_time(row.get("created_at"), "roster_ledger_created_at")
                payload_created = _parse_time(roster["created_at"], "roster_created_at")
                if not isinstance(recorded, datetime) or not isinstance(payload_created, datetime) or max(recorded, payload_created) > cutoff:
                    raise ValueError(f"{side}_roster_not_frozen_by_decision_cutoff")
                roster_rows_by_side.append(row)
                roster_payloads.append(roster)
            selected_m0 = roster_payloads[0]["selected_instrument_ids"]
            selected_m1 = roster_payloads[1]["selected_instrument_ids"]
            if selected_m0 != selected_m1 or len(selected_m0) != len(set(selected_m0)) or not selected_m0:
                raise ValueError("paired_roster_selected_instrument_sets_differ")
            roster_refs = [self._paired_record_ref(row) for row in roster_rows_by_side]
            shared_roster_sha256 = sha256_json({"m0": roster_refs[0], "m1": roster_refs[1], "selected_instrument_ids": selected_m0})
            anchor_text = anchor.isoformat(timespec="seconds")
            cutoff_text = cutoff.isoformat(timespec="seconds")
            slots = [{
                "slot_id": sha256_json({"paired_experiment_id": experiment, "anchor_at": anchor_text,
                                        "instrument_id": instrument_id, "universe_roster_sha256": shared_roster_sha256}),
                "instrument_id": instrument_id, "anchor_at": anchor_text, "cutoff_at": cutoff_text,
                "target_version": specs[0]["target_version"], "horizon": 3,
                "universe_roster_sha256": shared_roster_sha256,
            } for instrument_id in selected_m0]
            slots.sort(key=lambda item: (item["anchor_at"], item["instrument_id"]))
            body = {
                "schema_version": 1, "revision": 1,
                "paired_experiment_id": experiment, "frozen_at": frozen_at,
                "decision_cutoff_at": cutoff_text, "anchor_at": anchor_text,
                "target_version": specs[0]["target_version"], "horizon": 3,
                "m0_trial_ref": self._paired_record_ref(trial_rows[0]),
                "m1_trial_ref": self._paired_record_ref(trial_rows[1]),
                "m0": {"model_version": metadata[0]["paired_model_version"],
                       "factor_set_version": specs[0]["factor_set_version"],
                       "trial_spec_sha256": specs[0]["spec_sha256"]},
                "m1": {"model_version": metadata[1]["paired_model_version"],
                       "factor_set_version": specs[1]["factor_set_version"],
                       "trial_spec_sha256": specs[1]["spec_sha256"]},
                "paired_manifest": manifest, "paired_manifest_sha256": manifest["manifest_sha256"],
                "m0_roster_ref": roster_refs[0], "m1_roster_ref": roster_refs[1],
                "universe_roster_sha256": shared_roster_sha256,
                "slot_count": len(slots), "slots": slots,
            }
            body["cohort_id"] = sha256_json(body)
            cohort = validate_record("paired_cohort", body)
            stored = self.store.append("paired_cohort", cohort, pit_anchor_at=cutoff_text)
            row = self.store.get_record("paired_cohort", cohort["cohort_id"], revision=1)
            if (row is None or not KnowledgeGraphStore.record_ledger_integrity(row)[0]
                    or _parse_time(row["created_at"], "cohort_ledger_created_at") > cutoff):
                raise ValueError("paired_cohort_ledger_clock_not_before_decision_cutoff")
            return {"status": "registered", "cohort": cohort, "stored": stored, "idempotent_replay": stored.get("status") == "already_present"}
        except (ContractError, KeyError, TypeError, ValueError, OSError, sqlite3.Error, StorageBoundaryError, ImmutableConflict) as exc:
            return {"status": "not_evaluable", "reason": str(exc) or type(exc).__name__, "cohort_id": None}

    def append_paired_ledger_index(self, cohort_id: str, *, attempt_refs_by_slot: dict[str, Any]) -> dict[str, Any]:
        """Append exact post-run attempt/snapshot/label refs; omitted slots stay missing."""
        try:
            cohort_row = self.store.get_record("paired_cohort", cohort_id)
            if cohort_row is None or not KnowledgeGraphStore.record_ledger_integrity(cohort_row)[0]:
                raise ValueError("paired_cohort_missing_or_invalid")
            cohort = cohort_row["payload"]
            slot_by_id = {slot["slot_id"]: slot for slot in cohort["slots"]}
            if not isinstance(attempt_refs_by_slot, dict) or set(attempt_refs_by_slot) - set(slot_by_id):
                raise ValueError("paired_index_has_extra_or_invalid_slot")
            ledger_index = {}
            index_slots = []
            side_refs = {side: cohort[side + "_trial_ref"]["record_id"] for side in ("m0", "m1")}
            for slot in cohort["slots"]:
                supplied = attempt_refs_by_slot.get(slot["slot_id"], {})
                if not isinstance(supplied, dict) or supplied.keys() - {"m0", "m1"}:
                    raise ValueError("paired_index_attempt_side_invalid")
                assembler_refs = {}
                frozen_attempt_refs = {}
                for side in ("m0", "m1"):
                    ref = supplied.get(side)
                    attempt = None
                    if ref is not None:
                        attempt = self._read_paired_attempt_ref(cohort, slot, side, ref)
                        frozen_attempt_refs[side + "_attempt_ref"] = ref
                    else:
                        frozen_attempt_refs[side + "_attempt_ref"] = None
                    if attempt is not None:
                        attempt_payload = attempt["payload"]
                        snapshot_id = attempt_payload.get("forecast_snapshot_id")
                        if snapshot_id:
                            snapshot_ref = {"record_type": "forecast_snapshot", "record_id": snapshot_id,
                                            "revision": attempt_payload["forecast_snapshot_revision"],
                                            "payload_sha256": attempt_payload["forecast_snapshot_payload_sha256"]}
                            assembler_refs[side] = snapshot_ref
                            label_id = sha256_json({"snapshot_id": snapshot_id, "target_version": cohort["target_version"]})
                            label = self.store.get_record("label_event", label_id)
                            if label is not None:
                                if (not KnowledgeGraphStore.record_ledger_integrity(label)[0]
                                        or label["payload"].get("snapshot_id") != snapshot_id
                                        or label["payload"].get("target_version") != cohort["target_version"]):
                                    raise ValueError("paired_index_label_reference_invalid")
                                assembler_refs[side + "_label"] = self._paired_record_ref(label)
                ledger_index[slot["slot_id"]] = assembler_refs
                index_slots.append({"slot_id": slot["slot_id"], **frozen_attempt_refs})
            index_id = sha256_json({"paired_cohort_id": cohort_id, "cohort_revision": cohort_row["revision"]})
            prior = list(self.store.iter_records("paired_ledger_index", record_id=index_id))
            revision = max((row["revision"] for row in prior), default=0) + 1
            index_body = {
                "schema_version": 1, "revision": revision, "index_id": index_id,
                "cohort_id": cohort_id, "cohort_revision": cohort_row["revision"],
                "cohort_payload_sha256": cohort_row["payload_sha256"], "created_at": self._now(),
                "slot_count": len(cohort["slots"]), "slots": index_slots,
                "ledger_index": ledger_index, "ledger_index_sha256": sha256_json(ledger_index),
            }
            index = validate_record("paired_ledger_index", index_body)
            stored = self.store.append("paired_ledger_index", index)
            return {"status": "appended", "index": index, "stored": stored}
        except (ContractError, KeyError, TypeError, ValueError, OSError, sqlite3.Error, StorageBoundaryError, ImmutableConflict) as exc:
            return {"status": "not_evaluable", "reason": str(exc) or type(exc).__name__}

    def _read_paired_attempt_ref(self, cohort: dict[str, Any], slot: dict[str, Any], side: str, ref: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(ref, dict) or set(ref) != {"record_type", "record_id", "revision", "payload_sha256"} or ref.get("record_type") != "candidate_attempt":
            raise ValueError("paired_attempt_ref_invalid")
        row = self.store.get_record("candidate_attempt", ref["record_id"], revision=ref["revision"])
        if (row is None or not KnowledgeGraphStore.record_ledger_integrity(row)[0]
                or self._paired_record_ref(row) != ref):
            raise ValueError("paired_attempt_ledger_ref_mismatch")
        attempt = row["payload"]
        unit_row = self.store.get_record("candidate_unit", attempt["candidate_unit_id"])
        if unit_row is None or not KnowledgeGraphStore.record_ledger_integrity(unit_row)[0]:
            raise ValueError("paired_candidate_unit_missing_or_invalid")
        unit = unit_row["payload"]
        expected_trial_ref = cohort[side + "_trial_ref"]
        expected_unit = {
            "cohort_id": cohort["paired_experiment_id"],
            "trial_version_id": expected_trial_ref["record_id"],
            "trial_spec_sha256": cohort[side]["trial_spec_sha256"],
            "instrument_id": slot["instrument_id"],
            "anchor_at": slot["anchor_at"], "target_version": slot["target_version"],
        }
        mismatched = [field for field, expected in expected_unit.items() if unit.get(field) != expected]
        if mismatched:
            detail = ",".join(f"{field}={unit.get(field)!r}!={expected_unit[field]!r}" for field in mismatched)
            raise ValueError("paired_candidate_unit_binding_mismatch:" + detail)
        siblings = list(self.store.iter_records("candidate_attempt", candidate_unit_id=attempt["candidate_unit_id"]))
        if any(not KnowledgeGraphStore.record_ledger_integrity(item)[0] for item in siblings):
            raise ValueError("paired_attempt_history_invalid")
        siblings.sort(key=lambda item: (item["created_at"], item["record_id"], item["revision"]))
        if not siblings or siblings[-1]["record_id"] != row["record_id"] or siblings[-1]["revision"] != row["revision"]:
            raise ValueError("paired_attempt_is_not_terminal_latest_attempt")
        if attempt["status"] == "produced" and not attempt.get("forecast_snapshot_id"):
            raise ValueError("paired_produced_attempt_snapshot_missing")
        if attempt.get("forecast_snapshot_id"):
            snapshot = self.store.get_record("forecast_snapshot", attempt["forecast_snapshot_id"], revision=attempt["forecast_snapshot_revision"])
            if (snapshot is None or not KnowledgeGraphStore.record_ledger_integrity(snapshot)[0]
                    or snapshot["payload_sha256"] != attempt["forecast_snapshot_payload_sha256"]):
                raise ValueError("paired_attempt_snapshot_reference_mismatch")
            payload, metadata = snapshot["payload"], snapshot["payload"].get("metadata", {})
            if (payload.get("instrument_id") != slot["instrument_id"]
                    or _parse_time(payload.get("anchor_at"), "paired_snapshot_anchor") != _parse_time(slot["anchor_at"], "paired_slot_anchor")
                    or payload.get("target_version") != slot["target_version"]
                    or payload.get("model_version") != cohort[side]["model_version"]
                    or payload.get("factor_set_version") != cohort[side]["factor_set_version"]
                    or metadata.get("paired_experiment_id") != cohort["paired_experiment_id"]
                    or metadata.get("trial_spec_sha256") != cohort[side]["trial_spec_sha256"]
                    or metadata.get("universe_roster_sha256") != slot["universe_roster_sha256"]
                    or metadata.get("horizon") != slot["horizon"]
                    or metadata.get("decision_cutoff_at") != slot["cutoff_at"]):
                raise ValueError("paired_attempt_snapshot_binding_mismatch")
        return row

    def get_paired_evaluation_bundle(self, cohort_id: str) -> dict[str, Any]:
        """Reload frozen cohort/index from the KG after process restart."""
        try:
            cohort_row = self.store.get_record("paired_cohort", cohort_id)
            if cohort_row is None:
                return {"status": "missing", "reason": "paired_cohort_missing"}
            if (not KnowledgeGraphStore.record_ledger_integrity(cohort_row)[0]
                    or _parse_time(cohort_row["created_at"], "paired_cohort_created_at") > _parse_time(cohort_row["payload"]["decision_cutoff_at"], "paired_cutoff")):
                return {"status": "invalid", "reason": "paired_cohort_ledger_or_time_invalid"}
            cohort = cohort_row["payload"]
            cutoff = _parse_time(cohort["decision_cutoff_at"], "paired_cutoff")
            specs, rosters = [], []
            for side in ("m0", "m1"):
                trial_ref = cohort[side + "_trial_ref"]
                roster_ref = cohort[side + "_roster_ref"]
                trial = self.store.get_record("trial_spec", trial_ref["record_id"], revision=trial_ref["revision"])
                roster = self.store.get_record("universe_roster", roster_ref["record_id"], revision=roster_ref["revision"])
                if (trial is None or roster is None
                        or not KnowledgeGraphStore.record_ledger_integrity(trial)[0]
                        or not KnowledgeGraphStore.record_ledger_integrity(roster)[0]
                        or self._paired_record_ref(trial) != trial_ref
                        or self._paired_record_ref(roster) != roster_ref):
                    return {"status": "invalid", "reason": f"{side}_frozen_trial_or_roster_reference_invalid", "cohort_row": cohort_row}
                spec, roster_payload = trial["payload"], roster["payload"]
                if (spec.get("status") != "frozen" or spec.get("spec_sha256") != cohort[side]["trial_spec_sha256"]
                        or spec.get("target_version") != cohort["target_version"]
                        or spec.get("factor_set_version") != cohort[side]["factor_set_version"]
                        or (spec.get("metadata") or {}).get("paired_model_version") != cohort[side]["model_version"]
                        or roster_payload.get("trial_version_id") != spec.get("trial_version_id")
                        or roster_payload.get("trial_spec_sha256") != spec.get("spec_sha256")
                        or _parse_time(roster_payload.get("anchor_at"), "paired_roster_anchor") != _parse_time(cohort["anchor_at"], "paired_cohort_anchor")
                        or roster_payload.get("status") != "ready"
                        or roster_payload.get("selected_count") != roster_payload.get("requested_sample_size")
                        or _parse_time(roster["created_at"], "paired_roster_created_at") > cutoff
                        or _parse_time(roster_payload["created_at"], "paired_roster_payload_created_at") > cutoff):
                    return {"status": "invalid", "reason": f"{side}_frozen_trial_or_roster_binding_invalid", "cohort_row": cohort_row}
                if (_parse_time(trial["created_at"], "paired_trial_ledger_created_at") > cutoff
                        or _parse_time(spec["frozen_at"], "paired_trial_frozen_at") > cutoff):
                    return {"status": "invalid", "reason": f"{side}_trial_not_frozen_by_cutoff", "cohort_row": cohort_row}
                specs.append(spec)
                rosters.append(roster_payload)
            paired_metadata = [item.get("metadata") if isinstance(item.get("metadata"), dict) else {} for item in specs]
            if any(item.get("paired_manifest") != cohort.get("paired_manifest") for item in paired_metadata):
                return {"status": "invalid", "reason": "paired_manifest_not_bound_to_both_frozen_trials", "cohort_row": cohort_row}
            expected_trial_ids = {side: cohort[side + "_trial_ref"]["record_id"] for side in ("m0", "m1")}
            for side, metadata_item in zip(("m0", "m1"), paired_metadata):
                if (metadata_item.get("paired_role") != side
                        or metadata_item.get("paired_trial_version_ids") != expected_trial_ids
                        or metadata_item.get("paired_experiment_id") != cohort["paired_experiment_id"]
                        or metadata_item.get("common_manifest_sha256") != cohort["paired_manifest_sha256"]
                        or metadata_item.get("paired_model_version") != cohort[side]["model_version"]):
                    return {"status": "invalid", "reason": f"{side}_paired_trial_metadata_binding_invalid", "cohort_row": cohort_row}
            from analysis.research.paired_trial_manifest import validate_paired_trial_specs
            pairing = validate_paired_trial_specs(specs[0], specs[1], manifest=cohort["paired_manifest"])
            if pairing.get("status") != "ready":
                return {"status": "invalid", "reason": "paired_trial_spec_revalidation_failed", "cohort_row": cohort_row}
            if rosters[0].get("selected_instrument_ids") != rosters[1].get("selected_instrument_ids"):
                return {"status": "invalid", "reason": "paired_roster_instrument_sets_differ", "cohort_row": cohort_row}
            if [slot.get("instrument_id") for slot in cohort["slots"]] != rosters[0].get("selected_instrument_ids"):
                return {"status": "invalid", "reason": "paired_cohort_denominator_differs_from_frozen_roster", "cohort_row": cohort_row}
            index_id = sha256_json({"paired_cohort_id": cohort_id, "cohort_revision": cohort_row["revision"]})
            rows = list(self.store.iter_records("paired_ledger_index", record_id=index_id))
            if not rows:
                return {"status": "index_missing", "cohort_row": cohort_row}
            index_row = max(rows, key=lambda item: item["revision"])
            index = index_row.get("payload", {})
            if (not KnowledgeGraphStore.record_ledger_integrity(index_row)[0]
                    or index.get("cohort_id") != cohort_id
                    or index.get("cohort_revision") != cohort_row["revision"]
                    or index.get("cohort_payload_sha256") != cohort_row["payload_sha256"]
                    or [item.get("slot_id") for item in index.get("slots", [])] != [item["slot_id"] for item in cohort["slots"]]):
                return {"status": "index_invalid", "cohort_row": cohort_row}
            for slot, indexed in zip(cohort["slots"], index["slots"]):
                derived = {}
                for side in ("m0", "m1"):
                    ref = indexed[side + "_attempt_ref"]
                    if ref is not None:
                        attempt_row = self._read_paired_attempt_ref(cohort, slot, side, ref)
                        snapshot_id = attempt_row["payload"].get("forecast_snapshot_id")
                        if snapshot_id:
                            derived[side] = {
                                "record_type": "forecast_snapshot",
                                "record_id": snapshot_id,
                                "revision": attempt_row["payload"]["forecast_snapshot_revision"],
                                "payload_sha256": attempt_row["payload"]["forecast_snapshot_payload_sha256"],
                            }
                            label_id = sha256_json({"snapshot_id": snapshot_id, "target_version": cohort["target_version"]})
                            label = self.store.get_record("label_event", label_id)
                            if label is not None:
                                derived[side + "_label"] = self._paired_record_ref(label)
                if index["ledger_index"].get(slot["slot_id"], {}) != derived:
                    return {"status": "index_invalid", "cohort_row": cohort_row}
            return {"status": "available", "cohort_row": cohort_row, "index_row": index_row}
        except (ContractError, KeyError, TypeError, ValueError, OSError, sqlite3.Error, StorageBoundaryError):
            return {"status": "index_invalid", "reason": "paired_ledger_bundle_invalid"}

    @staticmethod
    def _paired_probability_report_core(report: Any) -> dict[str, Any]:
        """Copy the complete public descriptive report, excluding its ledger row."""
        if not isinstance(report, dict):
            raise ValueError("paired_probability_report_invalid")
        fields = (
            "schema_version", "status", "metrics", "missing_by_reason",
            "paired_rowset_sha256_by_anchor", "paired_rows", "report_sha256",
        )
        if any(field not in report for field in fields):
            raise ValueError("paired_probability_report_fields_missing")
        return {field: report[field] for field in fields}

    @staticmethod
    def _validate_paired_probability_binding(
        record: dict[str, Any], report: dict[str, Any], *, requested_slot_count: int,
    ) -> None:
        """Validate denominator, reason accounting, report digest and deterministic ID."""
        if (report.get("schema_version") != "paired-probability-evaluator-v1"
                or report.get("status") not in {"descriptive_only", "not_evaluable"}):
            raise ValueError("paired_probability_report_schema_or_status_invalid")
        if record.get("revision") != 1:
            raise ValueError("paired_probability_evaluation_must_start_at_revision_one")
        if (isinstance(requested_slot_count, bool) or not isinstance(requested_slot_count, int)
                or requested_slot_count < 0):
            raise ValueError("paired_probability_requested_denominator_invalid")
        metrics = report.get("metrics")
        missing = report.get("missing_by_reason")
        rowset = report.get("paired_rowset_sha256_by_anchor")
        paired_rows = report.get("paired_rows")
        digest = report.get("report_sha256")
        if (not isinstance(metrics, dict) or not isinstance(missing, dict)
                or not isinstance(rowset, dict) or not isinstance(paired_rows, list)
                or not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)):
            raise ValueError("paired_probability_report_shape_invalid")
        if any(not isinstance(reason, str) or not reason.strip()
               or isinstance(count, bool) or not isinstance(count, int) or count <= 0
               for reason, count in missing.items()):
            raise ValueError("paired_probability_missing_reason_accounting_invalid")
        if any(not isinstance(anchor, str) or not anchor
               or not isinstance(value, str) or len(value) != 64
               or any(char not in "0123456789abcdef" for char in value)
               for anchor, value in rowset.items()):
            raise ValueError("paired_probability_rowset_hash_invalid")
        if any(not isinstance(item, dict) or not isinstance(item.get("slot_id"), str)
               or not item["slot_id"] or not isinstance(item.get("scored"), bool)
               for item in paired_rows):
            raise ValueError("paired_probability_row_invalid")
        slot_ids = [item["slot_id"] for item in paired_rows]
        if len(slot_ids) != len(set(slot_ids)) or len(paired_rows) > requested_slot_count:
            raise ValueError("paired_probability_report_denominator_mismatch")
        if (isinstance(metrics.get("requested_slots"), bool)
                or metrics.get("requested_slots") != requested_slot_count):
            raise ValueError("paired_probability_report_denominator_mismatch")
        scored_count = sum(item["scored"] for item in paired_rows)
        if (isinstance(metrics.get("paired_scored_rows"), bool)
                or metrics.get("paired_scored_rows") != scored_count):
            raise ValueError("paired_probability_scored_count_mismatch")
        expected_status = "descriptive_only" if scored_count else "not_evaluable"
        if report["status"] != expected_status:
            raise ValueError("paired_probability_status_mismatch")
        report_body = {
            "paired_experiment_id": (record.get("metadata") or {}).get("paired_experiment_id"),
            "metrics": metrics,
            "missing_by_reason": missing,
            "paired_rowset_sha256_by_anchor": rowset,
            "paired_rows": paired_rows,
        }
        if sha256_json(report_body) != digest or record.get("report_sha256") != digest:
            raise ValueError("paired_probability_report_hash_mismatch")
        metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
        record_metrics = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
        record_metric_core = {
            key: value for key, value in record_metrics.items()
            if key not in {"missing_by_reason", "paired_rowset_sha256_by_anchor"}
        }
        if (isinstance(record_metrics.get("requested_slots"), bool)
                or not isinstance(record_metrics.get("requested_slots"), int)
                or isinstance(record_metrics.get("paired_scored_rows"), bool)
                or not isinstance(record_metrics.get("paired_scored_rows"), int)
                or record.get("slot_count") != requested_slot_count
                or record_metrics.get("requested_slots") != requested_slot_count
                or canonical_json(record_metric_core) != canonical_json(metrics)
                or canonical_json(record_metrics.get("missing_by_reason")) != canonical_json(missing)
                or canonical_json(record_metrics.get("paired_rowset_sha256_by_anchor")) != canonical_json(rowset)
                or canonical_json(metadata.get("paired_rows")) != canonical_json(paired_rows)
                or canonical_json(metadata.get("denominators")) != canonical_json(metrics)
                or metadata.get("production_status") != "research_only"
                or metadata.get("probability_status") != "uncalibrated_evaluation_only"
                or record.get("status") != report.get("status")):
            raise ValueError("paired_probability_record_report_mismatch")
        experiment_id = metadata.get("paired_experiment_id")
        if not isinstance(experiment_id, str) or not experiment_id.strip():
            raise ValueError("paired_probability_experiment_id_missing")
        index_ref = metadata.get("paired_ledger_index_ref")
        expected_index_id = index_ref.get("record_id") if isinstance(index_ref, dict) else None
        if (metadata.get("paired_ledger_index_id") != expected_index_id
                or metadata.get("ledger_index_sha256") != metadata.get("paired_ledger_index_sha256")):
            raise ValueError("paired_probability_index_identity_alias_mismatch")
        expected_id = sha256_json({
            "paired_experiment_id": experiment_id,
            "trial_version_id": record.get("trial_version_id"),
            "report_sha256": digest,
            "sampling_seed": record.get("sampling_seed"),
            "paired_ledger_index_ref": metadata.get("paired_ledger_index_ref"),
            "paired_ledger_index_sha256": metadata.get("paired_ledger_index_sha256"),
        })
        if record.get("evaluation_id") != expected_id:
            raise ValueError("paired_probability_evaluation_id_mismatch")

    def _validate_paired_ledger_index_binding(
        self, *, experiment_id: str, index_ref: Any, index_sha256: Any,
    ) -> dict[str, Any]:
        """Resolve one exact immutable paired index revision, never the moving head."""
        if (not isinstance(index_ref, dict)
                or set(index_ref) != {"record_type", "record_id", "revision", "payload_sha256"}
                or index_ref.get("record_type") != "paired_ledger_index"
                or not isinstance(index_ref.get("record_id"), str) or not index_ref["record_id"].strip()
                or isinstance(index_ref.get("revision"), bool)
                or not isinstance(index_ref.get("revision"), int) or index_ref["revision"] < 1
                or not isinstance(index_ref.get("payload_sha256"), str)
                or len(index_ref["payload_sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in index_ref["payload_sha256"])
                or not isinstance(index_sha256, str) or len(index_sha256) != 64
                or any(c not in "0123456789abcdef" for c in index_sha256)):
            raise ValueError("paired_probability_index_reference_invalid")
        index_row = self.store.get_record("paired_ledger_index", index_ref["record_id"], revision=index_ref["revision"])
        if (index_row is None or not KnowledgeGraphStore.record_ledger_integrity(index_row)[0]
                or self._paired_record_ref(index_row) != index_ref):
            raise ValueError("paired_probability_index_ledger_reference_invalid")
        index = validate_record("paired_ledger_index", index_row["payload"])
        if (index.get("index_id") != index_ref["record_id"]
                or index.get("ledger_index_sha256") != index_sha256
                or sha256_json(index.get("ledger_index")) != index_sha256):
            raise ValueError("paired_probability_index_payload_binding_invalid")
        cohort_row = self.store.get_record("paired_cohort", index.get("cohort_id"), revision=index.get("cohort_revision"))
        if (cohort_row is None or not KnowledgeGraphStore.record_ledger_integrity(cohort_row)[0]
                or cohort_row["payload_sha256"] != index.get("cohort_payload_sha256")
                or cohort_row["payload"].get("paired_experiment_id") != experiment_id):
            raise ValueError("paired_probability_index_cohort_binding_invalid")
        cohort = validate_record("paired_cohort", cohort_row["payload"])
        slot_ids = [slot["slot_id"] for slot in cohort["slots"]]
        if ([slot.get("slot_id") for slot in index.get("slots", [])] != slot_ids
                or index.get("slot_count") != len(slot_ids)):
            raise ValueError("paired_probability_index_denominator_binding_invalid")
        return index_row

    @staticmethod
    def _same_paired_evaluation_content(
        left: dict[str, Any], right: dict[str, Any], *, ignore_created_at: bool,
    ) -> bool:
        """Ignore retry time only for index-pinned evaluations; preserve legacy conflicts."""
        left_core, right_core = dict(left), dict(right)
        if ignore_created_at:
            left_core.pop("created_at", None)
            right_core.pop("created_at", None)
        return sha256_json(left_core) == sha256_json(right_core)

    def persist_paired_probability_evaluation(
        self, result: dict[str, Any], *, requested_rows: list[dict[str, Any]],
        paired_ledger_index_ref: dict[str, Any] | None = None,
        paired_ledger_index_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Append an immutable descriptive paired report and return its stored form."""
        try:
            if (not isinstance(requested_rows, list)
                    or any(not isinstance(row, dict) for row in requested_rows)):
                raise ValueError("paired_probability_requested_rows_invalid")
            requested_slot_count = len(requested_rows)
            report = self._paired_probability_report_core(result)
            raw_record = result.get("evaluation_record") if isinstance(result, dict) else None
            if not isinstance(raw_record, dict):
                raise ValueError("paired_probability_evaluation_record_missing")
            record = validate_record("evaluation_run", dict(raw_record))
            if record.get("slot_roster_sha256") != sha256_json(requested_rows):
                raise ValueError("paired_probability_requested_roster_mismatch")
            metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
            if (metadata.get("paired_ledger_index_ref") != paired_ledger_index_ref
                    or metadata.get("paired_ledger_index_id") != (paired_ledger_index_ref.get("record_id") if paired_ledger_index_ref else None)
                    or metadata.get("paired_ledger_index_sha256") != paired_ledger_index_sha256
                    or metadata.get("ledger_index_sha256") != paired_ledger_index_sha256):
                raise ValueError("paired_probability_index_binding_mismatch")
            if paired_ledger_index_ref is not None:
                self._validate_paired_ledger_index_binding(
                    experiment_id=metadata.get("paired_experiment_id"),
                    index_ref=paired_ledger_index_ref, index_sha256=paired_ledger_index_sha256,
                )
            self._validate_paired_probability_binding(
                record, report, requested_slot_count=requested_slot_count,
            )
            metadata = dict(record.get("metadata") or {})
            if "paired_probability_report" in metadata:
                raise ValueError("paired_probability_report_already_embedded")
            metadata["paired_probability_report"] = report
            record = validate_record("evaluation_run", {**record, "metadata": metadata})
        except (ContractError, TypeError, ValueError, KeyError):
            return {"status": "not_evaluable", "reason": "paired_probability_persistence_contract_invalid",
                    "persisted": False}

        evaluation_id = record["evaluation_id"]
        try:
            existing = self.store.get_record("evaluation_run", evaluation_id)
            if existing is not None:
                if not KnowledgeGraphStore.record_ledger_integrity(existing)[0]:
                    return {"status": "unavailable", "reason": "paired_probability_ledger_invalid",
                            "evaluation_id": evaluation_id, "persisted": False}
                existing_payload = existing.get("payload") if isinstance(existing.get("payload"), dict) else {}
                if (existing.get("revision") != 1
                        or not self._same_paired_evaluation_content(
                            existing_payload, record, ignore_created_at=paired_ledger_index_ref is not None,
                        )):
                    return {"status": "conflict", "reason": "evaluation_id_content_conflict",
                            "evaluation_id": evaluation_id, "persisted": False}
                record = validate_record("evaluation_run", existing_payload)
            else:
                try:
                    self.store.append("evaluation_run", record)
                except ImmutableConflict:
                    # Resolve a concurrent identical append idempotently, but do
                    # not accept a changed payload under the same identity.
                    existing = self.store.get_record("evaluation_run", evaluation_id)
                    if (existing is None
                            or not KnowledgeGraphStore.record_ledger_integrity(existing)[0]):
                        return {"status": "unavailable", "reason": "paired_probability_ledger_invalid",
                                "evaluation_id": evaluation_id, "persisted": False}
                    existing_payload = existing.get("payload") if isinstance(existing.get("payload"), dict) else {}
                    if (existing.get("revision") != 1
                            or not self._same_paired_evaluation_content(
                                existing_payload, record, ignore_created_at=paired_ledger_index_ref is not None,
                            )):
                        return {"status": "conflict", "reason": "evaluation_id_content_conflict",
                                "evaluation_id": evaluation_id, "persisted": False}
                    record = validate_record("evaluation_run", existing_payload)
            stored = self.store.get_record("evaluation_run", evaluation_id)
            if (stored is None or not KnowledgeGraphStore.record_ledger_integrity(stored)[0]
                    or stored.get("revision") != 1
                    or sha256_json(stored.get("payload")) != sha256_json(record)):
                return {"status": "unavailable", "reason": "paired_probability_ledger_invalid",
                        "evaluation_id": evaluation_id, "persisted": False}
            validated = validate_record("evaluation_run", stored["payload"])
            self._validate_paired_probability_binding(
                validated, validated["metadata"]["paired_probability_report"],
                requested_slot_count=validated["slot_count"],
            )
            if paired_ledger_index_ref is not None:
                self._validate_paired_ledger_index_binding(
                    experiment_id=validated["metadata"].get("paired_experiment_id"),
                    index_ref=paired_ledger_index_ref, index_sha256=paired_ledger_index_sha256,
                )
        except (ContractError, TypeError, ValueError, KeyError, sqlite3.Error,
                OSError, StorageBoundaryError):
            return {"status": "unavailable", "reason": "paired_probability_persistence_unavailable",
                    "evaluation_id": evaluation_id, "persisted": False}
        return {
            **validated["metadata"]["paired_probability_report"],
            "evaluation_id": evaluation_id,
            "evaluation_record": validated,
            "persisted": True,
            "formal_chain_touched": False,
        }

    def get_paired_probability_evaluation(self, evaluation_id: str) -> dict[str, Any]:
        """Read a paired report only after verifying its immutable ledger and digest."""
        try:
            row = self.store.get_record("evaluation_run", evaluation_id)
            if row is None:
                return {"status": "unavailable", "reason": "paired_probability_evaluation_missing",
                        "evaluation_id": evaluation_id, "persisted": False}
            if not KnowledgeGraphStore.record_ledger_integrity(row)[0]:
                raise ValueError("paired_probability_ledger_invalid")
            record = validate_record("evaluation_run", row["payload"])
            report = (record.get("metadata") or {}).get("paired_probability_report")
            if not isinstance(report, dict) or row.get("revision") != 1:
                raise ValueError("paired_probability_report_missing")
            report = self._paired_probability_report_core(report)
            self._validate_paired_probability_binding(
                record, report, requested_slot_count=record["slot_count"],
            )
            metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
            index_ref = metadata.get("paired_ledger_index_ref")
            index_sha256 = metadata.get("paired_ledger_index_sha256")
            if index_ref is not None:
                self._validate_paired_ledger_index_binding(
                    experiment_id=metadata.get("paired_experiment_id"),
                    index_ref=index_ref, index_sha256=index_sha256,
                )
            elif index_sha256 is not None:
                raise ValueError("paired_probability_index_binding_incomplete")
        except (ContractError, TypeError, ValueError, KeyError, sqlite3.Error,
                OSError, StorageBoundaryError):
            return {"status": "unavailable", "reason": "paired_probability_record_invalid_or_unavailable",
                    "evaluation_id": evaluation_id, "persisted": False}
        if record.get("evaluation_id") != evaluation_id:
            return {"status": "unavailable", "reason": "paired_probability_identity_mismatch",
                    "evaluation_id": evaluation_id, "persisted": False}
        return {
            **report,
            "evaluation_id": evaluation_id,
            "evaluation_record": record,
            "persisted": True,
            "formal_chain_touched": False,
        }

    def get_factor_promotion_evidence(self, evaluation_id: str) -> dict[str, Any]:
        """Resolve a passing evaluation and its exact registered trial revision."""
        try:
            row = self.store.get_record("evaluation_run", evaluation_id)
            if row is None or not KnowledgeGraphStore.record_ledger_integrity(row)[0]:
                raise ValueError("evaluation_ledger_unavailable")
            record = validate_record("evaluation_run", row["payload"])
            metadata = record.get("metadata") or {}
            gate = metadata["acceptance_gate"]
            manifest = metadata["source_manifest"]
            trial_ref = manifest["trial"]
            gate_sha256 = sha256_json(gate)
            if (
                record["evaluation_id"] != evaluation_id
                or self._bound_evaluation_id(record, gate_sha256) != evaluation_id
                or gate.get("status") != "candidate_passed_frozen_gate"
                or gate.get("blockers") != []
                or metadata.get("acceptance_gate_sha256") != gate_sha256
                or metadata.get("source_manifest_sha256") != sha256_json(manifest)
                or trial_ref["record_id"] != record["trial_version_id"]
                or gate.get("trial_version_id") != record["trial_version_id"]
            ):
                raise ValueError("evaluation_binding_invalid")
            trial = self.store.get_record("trial_spec", trial_ref["record_id"], trial_ref["revision"])
            if (
                trial is None or not KnowledgeGraphStore.record_ledger_integrity(trial)[0]
                or trial["payload_sha256"] != trial_ref["payload_sha256"]
            ):
                raise ValueError("trial_ledger_unavailable")
            spec = validate_record("trial_spec", trial["payload"])
            if (
                spec["status"] != "frozen"
                or spec["spec_sha256"] != trial_ref["spec_sha256"]
                or spec["spec_sha256"] != gate.get("trial_spec_sha256")
                or spec["target_version"] != record["target_version"]
            ):
                raise ValueError("trial_binding_invalid")
            registration = validate_preregistration(
                spec.get("metadata"), frozen_at=spec["frozen_at"], fit_data_cutoff=spec["fit_data_cutoff"],
            )
            if (
                record["method_versions"] != registration["method_versions"]
                or record["target_version"] != registration["label_version"]
                or record["sampling_seed"] != spec["random_seed"]
                or spec["pipeline_code_sha256"] != registration["candidate_code_sha256"]
            ):
                raise ValueError("evaluation_preregistration_binding_invalid")
            models = manifest.get("candidate_models")
            if manifest.get("candidate_model_binding_missing") != 0 or not isinstance(models, list) or len(models) != 1:
                raise ValueError("single_evaluated_model_binding_required")
            direction_count = manifest.get("candidate_direction_model_bindings")
            if type(direction_count) is not int or direction_count <= 0:
                return {"status": "unavailable", "reason": "evaluated_model_direction_output_missing"}
            model_ref = models[0]
            model_row = self.store.get_record("factor_weight_snapshot", model_ref["record_id"], 1)
            if (
                model_row is None or not KnowledgeGraphStore.record_ledger_integrity(model_row)[0]
                or model_row["payload_sha256"] != model_ref["payload_sha256"]
            ):
                raise ValueError("evaluated_model_ledger_invalid")
            model = validate_record("factor_weight_snapshot", model_row["payload"])
            model_metadata = model.get("metadata") or {}
            if (
                model["method_version"] != registration["method_versions"]["candidate"]
                or model["factor_set_version"] != spec["factor_set_version"]
                or model_metadata.get("trial_version_id") != spec["trial_version_id"]
                or model_metadata.get("trial_spec_sha256") != spec["spec_sha256"]
                or model_metadata.get("target_version") != spec["target_version"]
            ):
                raise ValueError("evaluated_model_trial_binding_invalid")
        except (ContractError, KeyError, TypeError, ValueError, AttributeError, sqlite3.Error, OSError, StorageBoundaryError):
            return {"status": "unavailable", "reason": "promotion_evidence_invalid_or_unavailable"}
        return {
            "status": "eligible_for_approval",
            "evaluation_id": evaluation_id,
            "evaluation_payload_sha256": row["payload_sha256"],
            "trial_spec_sha256": spec["spec_sha256"],
            "target_version": spec["target_version"],
            "candidate_code_sha256": spec["pipeline_code_sha256"],
            "candidate_method_version": registration["method_versions"]["candidate"],
            "model_snapshot_id": model["weight_snapshot_id"],
            "model_payload_sha256": model_row["payload_sha256"],
        }

    def record_factor_promotion_approval(
        self, evaluation_id: str, *, reviewer_ref: str, reason: str,
    ) -> dict[str, Any]:
        """Record a product decision from a trusted operator context."""
        evidence = self.get_factor_promotion_evidence(evaluation_id)
        if evidence["status"] != "eligible_for_approval":
            return evidence
        binding = {key: value for key, value in evidence.items() if key != "status"}
        binding.update(reviewer_ref=reviewer_ref, reason=reason)
        try:
            approval_id = sha256_json(binding)
            record = validate_record("factor_promotion_approval", {
                **binding, "schema_version": 1, "revision": 1,
                "approval_id": approval_id, "created_at": self._now(),
            })
            try:
                self.store.append("factor_promotion_approval", record)
            except ImmutableConflict:
                prior = self.store.get_record("factor_promotion_approval", approval_id, 1)
                if (
                    prior is None or not KnowledgeGraphStore.record_ledger_integrity(prior)[0]
                    or any(prior["payload"].get(key) != value for key, value in binding.items())
                ):
                    raise
                record = prior["payload"]
        except (ContractError, TypeError, ValueError, sqlite3.Error, OSError,
                StorageBoundaryError, ImmutableConflict, RevisionError):
            return {"status": "unavailable", "reason": "promotion_approval_not_recorded"}
        return {"status": "approved", "approval": record}

    def get_factor_promotion_approval(self, approval_id: str) -> dict[str, Any]:
        """Verify a stored product decision against its current ledger evidence."""
        try:
            row = self.store.get_record("factor_promotion_approval", approval_id, 1)
            if row is None or not KnowledgeGraphStore.record_ledger_integrity(row)[0]:
                raise ValueError("approval_ledger_unavailable")
            approval = validate_record("factor_promotion_approval", row["payload"])
            binding = {
                key: value for key, value in approval.items()
                if key not in {"schema_version", "revision", "approval_id", "created_at"}
            }
            evidence = self.get_factor_promotion_evidence(approval["evaluation_id"])
            if (
                approval["approval_id"] != approval_id
                or sha256_json(binding) != approval_id
                or evidence.get("status") != "eligible_for_approval"
                or any(approval.get(key) != value for key, value in evidence.items() if key != "status")
            ):
                raise ValueError("approval_binding_invalid")
        except (ContractError, KeyError, TypeError, ValueError, sqlite3.Error, OSError, StorageBoundaryError):
            return {"status": "unavailable", "reason": "promotion_approval_invalid_or_unavailable"}
        return {"status": "approved", "approval": approval, "payload_sha256": row["payload_sha256"]}

    def get_daily_factor_release(self, *, selected_at: str | None = None) -> dict[str, Any]:
        """Select the revision covering the cutoff and revalidate its approval."""
        selected_at = self._now() if selected_at is None else selected_at
        try:
            cutoff = _parse_time(selected_at, "release_selected_at")
            if cutoff > _parse_time(self._now(), "release_current_time"):
                raise ValueError("release_cutoff_in_future")
            release = None
            effective_from = None
            effective_to = None
            for revision, row in enumerate(
                sorted(self.store.iter_records("factor_release", record_id="daily-direction"),
                       key=lambda entry: entry["revision"]), 1,
            ):
                if row["revision"] != revision or not KnowledgeGraphStore.record_ledger_integrity(row)[0]:
                    raise ValueError("release_ledger_invalid")
                record = validate_record("factor_release", row["payload"])
                starts = max(_parse_time(record["created_at"], "release_created_at"),
                             _parse_time(row["created_at"], "release_ledger_created_at"))
                if effective_from is not None and starts < effective_from:
                    raise ValueError("release_ledger_clock_out_of_order")
                if starts > cutoff:
                    effective_to = starts
                    break
                release, effective_from = record, starts
            interval = {
                "rule": "append_only_release_revision_interval_v1",
                "effective_from": effective_from.isoformat() if effective_from is not None else None,
                "effective_to": effective_to.isoformat() if effective_to is not None else None,
            }
            validity = {"selected_at": selected_at, "effective_interval": interval}
            if release is None:
                return {"status": "baseline", "revision": 0, **validity}
            approval_id = release["approval_id"]
            if approval_id is None:
                return {"status": "baseline", "revision": release["revision"], "release": release, **validity}
            evidence = self.get_factor_promotion_approval(approval_id)
            if evidence["status"] != "approved":
                raise ValueError("release_approval_unavailable")
            model, model_error = self._load_candidate_model_snapshot(
                evidence["approval"]["model_snapshot_id"], anchor_at=selected_at,
            )
            if model_error is not None or not isinstance(model, dict):
                raise ValueError("released_model_unavailable")
            mapping = model.get("metadata", {}).get("formal_score_mapping")
        except (ContractError, KeyError, TypeError, ValueError, sqlite3.Error, OSError, StorageBoundaryError):
            return {"status": "unavailable", "reason": "factor_release_unverifiable"}
        return {
            "status": "released", "revision": release["revision"], "release": release, **validity,
            "approval": evidence["approval"],
            "score_mapping": mapping,
            "model_contract": {
                "revision": model.get("revision"),
                "method_version": model.get("method_version"),
                "factor_set_version": model.get("factor_set_version"),
                "features": sorted(key for key in model["weights"] if key != "__intercept__"),
                "factor_definitions_sha256": model["metadata"].get("factor_definitions_sha256"),
                "preprocessing_contract_sha256": model["metadata"].get("preprocessing_contract_sha256"),
                "feature_preprocessor_sha256": model["metadata"].get("feature_preprocessor_sha256"),
                "pipeline_code_sha256": model.get("code_sha256"),
            },
        }

    def change_daily_factor_release(
        self, *, expected_revision: int, operator_ref: str, reason: str,
        approval_id: str | None = None, rollback_to: int | None = None,
    ) -> dict[str, Any]:
        """Append a release or restore an earlier revision, including baseline 0."""
        kind, release_id = "factor_release", "daily-direction"
        try:
            if type(expected_revision) is not int or expected_revision < 0:
                raise ValueError("expected_revision_invalid")
            if (approval_id is None) == (rollback_to is None):
                raise ValueError("provide_approval_or_rollback")
            current = self.store.get_record(kind, release_id)
            if current is not None and not KnowledgeGraphStore.record_ledger_integrity(current)[0]:
                raise ValueError("release_ledger_invalid")
            if expected_revision != (current["revision"] if current else 0):
                return {"status": "conflict", "reason": "release_revision_changed"}
            if rollback_to is not None:
                if type(rollback_to) is not int or not 0 <= rollback_to < expected_revision:
                    raise ValueError("rollback_revision_invalid")
                if rollback_to:
                    prior = self.store.get_record(kind, release_id, rollback_to)
                    if prior is None or not KnowledgeGraphStore.record_ledger_integrity(prior)[0]:
                        raise ValueError("rollback_revision_unavailable")
                    approval_id = prior["payload"]["approval_id"]
            if approval_id is not None and self.get_factor_promotion_approval(approval_id)["status"] != "approved":
                raise ValueError("release_approval_unavailable")
            record = validate_record(kind, {
                "schema_version": 1, "revision": expected_revision + 1, "release_id": release_id,
                "approval_id": approval_id, "rollback_to": rollback_to, "operator_ref": operator_ref,
                "reason": reason, "created_at": self._now(),
            })
            self.store.append(kind, record)
        except (ImmutableConflict, RevisionError):
            return {"status": "conflict", "reason": "release_revision_changed"}
        except (ContractError, TypeError, ValueError, sqlite3.Error, OSError, StorageBoundaryError):
            return {"status": "unavailable", "reason": "factor_release_not_recorded"}
        return {"status": "recorded", "release": record}

    def search_evidence(self, query: str, *, anchor_at: str, limit: int = 10, entity_ids: Iterable[str] = (), purpose: str = "research") -> dict[str, Any]:
        if self.evidence_index is None:
            return {"status": "unavailable", "reason": "semantic_vector_index_not_configured", "requested": 0, "available": 0, "displayed": 0, "hits": []}
        if not isinstance(query, str) or not isinstance(anchor_at, str) or not isinstance(entity_ids, (list, tuple, set)) or any(not isinstance(item, str) or not item for item in entity_ids):
            return {"status": "unavailable", "reason": "evidence_search_request_invalid", "requested": 0, "available": 0, "displayed": 0, "hits": []}
        if isinstance(limit, bool) or not isinstance(limit, int) or not isinstance(purpose, str) or purpose not in {"research", "display", "redistribution"}:
            return {"status": "unavailable", "reason": "evidence_search_policy_invalid", "requested": 0, "available": 0, "displayed": 0, "hits": []}
        result = self.evidence_index.search(query, anchor_at=anchor_at, limit=limit, entity_ids=list(entity_ids), purpose=purpose)
        result["formal_chain_touched"] = False
        return result

    def review_evidence_record(self, record_type: str, record_id: str, *, review_status: str, reviewer_ref: str, reason: str) -> dict[str, Any]:
        """Append a human review revision; never mutate or promote a factor weight."""
        if record_type not in {"event", "relation"}:
            return {"status": "unavailable", "reason": "only_event_or_relation_records_can_be_reviewed"}
        allowed_statuses = {"candidate", "reviewed", "conflict", "rejected", "unknown"}
        if not isinstance(review_status, str) or review_status not in allowed_statuses:
            return {"status": "unavailable", "reason": "review_status_invalid"}
        if not isinstance(reviewer_ref, str) or not reviewer_ref.strip() or len(reviewer_ref) > 256:
            return {"status": "unavailable", "reason": "reviewer_ref_required"}
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            return {"status": "unavailable", "reason": "review_reason_required"}
        prior = self.store.get_record(record_type, record_id)
        if prior is None:
            return {"status": "unavailable", "reason": "evidence_record_not_found"}
        payload = dict(prior["payload"])
        payload["revision"] = int(prior["revision"]) + 1
        payload["review_status"] = review_status
        reviewed_at = self._now()
        metadata = dict(payload.get("metadata") or {})
        review_log = list(metadata.get("review_audit", [])) if isinstance(metadata.get("review_audit"), list) else []
        review_log.append({
            "review_status": review_status, "reviewer_ref": reviewer_ref.strip(),
            "reason": reason.strip(), "reviewed_at": reviewed_at,
        })
        metadata["review_audit"] = review_log
        metadata["review_status"] = review_status
        payload["metadata"] = metadata
        try:
            validated = validate_record(record_type, payload)
            stored = self.store.append(record_type, validated, pit_anchor_at=reviewed_at)
        except (ContractError, ValueError, TypeError, OSError, StorageBoundaryError) as exc:
            return {"status": "unavailable", "reason": f"review_append_failed:{type(exc).__name__}"}
        return {"status": "appended", "record": validated, "stored": stored}

    def _validate_conflict_member(self, record_type: str, member_ref: Any, *, reviewed_at: str) -> tuple[dict[str, Any] | None, str | None]:
        """Verify one exact event/relation revision and every archived evidence span."""
        keys = {"record_type", "record_id", "revision", "payload_sha256"}
        if (not isinstance(member_ref, dict) or set(member_ref) != keys
                or member_ref.get("record_type") != record_type
                or not isinstance(member_ref.get("record_id"), str) or not member_ref["record_id"].strip()
                or isinstance(member_ref.get("revision"), bool) or not isinstance(member_ref.get("revision"), int)
                or member_ref["revision"] < 1 or not isinstance(member_ref.get("payload_sha256"), str)
                or len(member_ref["payload_sha256"]) != 64
                or any(char not in "0123456789abcdef" for char in member_ref["payload_sha256"])):
            return None, "conflict_member_reference_invalid"
        try:
            stored = self.store.get_record(record_type, member_ref["record_id"], member_ref["revision"])
        except (sqlite3.Error, OSError):
            return None, "conflict_member_store_unavailable"
        if stored is None:
            return None, "conflict_member_revision_not_found"
        payload = stored.get("payload") if isinstance(stored.get("payload"), dict) else None
        if (payload is None or stored.get("payload_sha256") != member_ref["payload_sha256"]
                or sha256_json(payload) != member_ref["payload_sha256"]):
            return None, "conflict_member_revision_hash_mismatch"
        try:
            payload = validate_record(record_type, payload)
            member_asof, _ = pit_availability(record_type, payload, reviewed_at)
        except (ContractError, TypeError, ValueError):
            return None, "conflict_member_contract_invalid"
        if not member_asof:
            return None, "conflict_member_not_point_in_time_eligible"
        evidence_refs = payload.get("evidence_refs")
        if not isinstance(evidence_refs, list) or not evidence_refs:
            return None, "conflict_member_evidence_missing"
        source_iter = getattr(self.store, "iter_records", None)
        if not callable(source_iter):
            return None, "conflict_source_stream_unavailable"
        verified_source_text: dict[tuple[str, str, str], str] = {}
        verified_source_pdf: dict[tuple[str, str, str], dict[str, Any]] = {}
        for evidence in evidence_refs:
            if not isinstance(evidence, dict):
                return None, "conflict_member_evidence_reference_invalid"
            doc_id, source_id, content_hash = evidence.get("doc_id"), evidence.get("source_id"), evidence.get("content_sha256")
            if (not isinstance(doc_id, str) or not doc_id or not isinstance(source_id, str) or not source_id
                    or not isinstance(content_hash, str) or len(content_hash) != 64
                    or any(char not in "0123456789abcdef" for char in content_hash)):
                return None, "conflict_member_evidence_identity_invalid"
            source_key = (doc_id, content_hash, source_id)
            source_text = verified_source_text.get(source_key)
            if source_text is None:
                source_rows = source_iter("source_document", record_id=doc_id)
                matching = None
                source_permission_unavailable = False
                try:
                    for source_row in source_rows:
                        source_payload = source_row.get("payload") if isinstance(source_row.get("payload"), dict) else {}
                        if (source_payload.get("source_id") != source_id
                                or source_payload.get("content_sha256") != content_hash
                                or source_payload.get("capture_status") != "captured"):
                            continue
                        try:
                            source_payload = validate_record("source_document", source_payload)
                        except (ContractError, TypeError, ValueError):
                            continue
                        if (source_payload.get("doc_id") != doc_id
                                or sha256_json(source_payload) != source_row.get("payload_sha256")):
                            continue
                        eligible, _ = document_eligibility(source_payload, reviewed_at, "research")
                        permission = self._resolve_source_permission(
                            source_id, dataset="company_documents", as_of=reviewed_at, doc_id=doc_id,
                        )
                        if eligible and permission is None:
                            ledger_eligible, _ = KnowledgeGraphStore.record_pit_availability(source_row, reviewed_at)
                            if ledger_eligible:
                                source_permission_unavailable = True
                        if (eligible and permission is not None
                                and permission.get("source_doc_payload_sha256") == source_row.get("payload_sha256")):
                            matching = source_payload
                            break
                except (sqlite3.Error, OSError):
                    return None, "conflict_source_store_unavailable"
                if matching is None:
                    if source_permission_unavailable:
                        return None, "conflict_member_source_permission_unavailable"
                    return None, "conflict_member_source_or_permission_unverified"
                raw_ref = matching.get("raw_ref")
                if not _raw_archive_reference_valid(raw_ref, content_hash):
                    return None, "conflict_member_raw_archive_reference_invalid"
                relative = PurePosixPath(raw_ref)
                target = self.store.root.joinpath(*relative.parts)
                try:
                    self.store._reject_symlink_components(target)
                    resolved = target.resolve(strict=True)
                    resolved.relative_to(self.store.root)
                    if not resolved.is_file():
                        return None, "conflict_member_raw_archive_not_regular_file"
                    raw_content = resolved.read_bytes()
                except (OSError, ValueError, StorageBoundaryError):
                    return None, "conflict_member_raw_archive_unavailable"
                if hashlib.sha256(raw_content).hexdigest() != content_hash:
                    return None, "conflict_member_raw_archive_hash_mismatch"
                if b"%PDF-" in raw_content[:1024]:
                    parsed_pdf = parse_pdf_document(raw_content)
                    if parsed_pdf.get("status") not in {"complete", "partial"} or not isinstance(parsed_pdf.get("text"), str):
                        return None, f"conflict_member_{parsed_pdf.get('reason') or 'pdf_text_unavailable'}"
                    source_text = parsed_pdf["text"]
                    verified_source_pdf[source_key] = parsed_pdf
                else:
                    metadata = matching.get("metadata") if isinstance(matching.get("metadata"), dict) else {}
                    encoding = metadata.get("encoding", "utf-8")
                    if not isinstance(encoding, str) or encoding.lower() not in {"utf-8", "utf8", "utf-8-sig", "gb18030", "gbk"}:
                        return None, "conflict_member_source_encoding_unsupported"
                    try:
                        source_text = raw_content.decode(encoding, errors="strict")
                    except (UnicodeDecodeError, LookupError):
                        return None, "conflict_member_source_decode_failed"
                verified_source_text[source_key] = source_text
            start, end = evidence.get("start_char"), evidence.get("end_char")
            excerpt, excerpt_hash = evidence.get("matched_text"), evidence.get("matched_text_sha256")
            if (isinstance(start, bool) or not isinstance(start, int) or isinstance(end, bool)
                    or not isinstance(end, int) or start < 0 or end <= start or end > len(source_text)
                    or not isinstance(excerpt, str) or not excerpt
                    or not isinstance(excerpt_hash, str)
                    or source_text[start:end].strip() != excerpt
                    or hashlib.sha256(excerpt.encode("utf-8")).hexdigest() != excerpt_hash):
                return None, "conflict_member_source_span_mismatch"
            if source_key in verified_source_pdf:
                if any(field in evidence for field in ("source_byte_start", "source_byte_end", "source_byte_encoding")):
                    return None, "conflict_member_pdf_container_byte_offset_forbidden"
                page_valid, page_reason = verify_pdf_page_span(verified_source_pdf[source_key], evidence)
                if (not page_valid or evidence.get("source_byte_location_status") != "unknown"
                        or evidence.get("source_byte_location_reason") != "pdf_container_object_offsets_not_supported"):
                    return None, f"conflict_member_{page_reason if not page_valid else 'pdf_byte_location_status_mismatch'}"
            elif any(field in evidence for field in (
                "pdf_page_number", "pdf_page_text_sha256", "pdf_page_start_char",
                "pdf_page_end_char", "pdf_parser_id", "pdf_parser_version", "pdf_extraction_version",
            )):
                return None, "conflict_member_non_pdf_has_pdf_page_citation"
            if any(field in evidence for field in ("source_byte_start", "source_byte_end", "source_byte_encoding")):
                valid_bytes, byte_reason = validate_source_byte_span(
                    evidence, source_text, raw_content, encoding,
                )
                if not valid_bytes:
                    return None, f"conflict_member_{byte_reason}"
        return {
            "record_type": record_type, "record_id": member_ref["record_id"],
            "revision": member_ref["revision"], "payload_sha256": member_ref["payload_sha256"],
        }, None

    def review_conflict_group(
        self, record_type: str, member_refs: Any, *, reviewer_ref: str, reason: str,
        conflict_group_id: str | None = None,
    ) -> dict[str, Any]:
        """Append a human-reviewed conflict set without changing any member fact."""
        if record_type not in {"event", "relation"}:
            return {"status": "unavailable", "reason": "only_event_or_relation_conflicts_are_supported"}
        minimum_members = 1 if conflict_group_id is not None else 2
        if not isinstance(member_refs, list) or not minimum_members <= len(member_refs) <= 100:
            return {"status": "unavailable", "reason": f"conflict_group_requires_{minimum_members}_to_100_exact_members"}
        if not isinstance(reviewer_ref, str) or not reviewer_ref.strip() or len(reviewer_ref.strip()) > 256:
            return {"status": "unavailable", "reason": "reviewer_ref_required"}
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 2000:
            return {"status": "unavailable", "reason": "review_reason_required"}
        reviewed_at = self._now()
        verified_refs = []
        for member_ref in member_refs:
            verified, failure = self._validate_conflict_member(record_type, member_ref, reviewed_at=reviewed_at)
            if failure is not None:
                if failure == "conflict_member_source_permission_unavailable":
                    failure = "conflict_member_source_or_permission_unverified"
                return {"status": "unavailable", "reason": failure}
            verified_refs.append(verified)
        verified_refs.sort(key=lambda ref: (ref["record_type"], ref["record_id"], ref["revision"], ref["payload_sha256"]))
        if len({(ref["record_type"], ref["record_id"], ref["revision"], ref["payload_sha256"]) for ref in verified_refs}) != len(verified_refs):
            return {"status": "unavailable", "reason": "conflict_group_duplicate_member"}
        prior = None
        if conflict_group_id is None:
            identity_member_refs = verified_refs
            conflict_group_id = sha256_json({"record_type": record_type, "identity_member_refs": identity_member_refs})
            try:
                prior = self.store.get_record("conflict_group", conflict_group_id)
            except (sqlite3.Error, OSError):
                return {"status": "unavailable", "reason": "conflict_group_store_unavailable"}
            if prior is not None:
                try:
                    prior_payload = validate_record("conflict_group", prior.get("payload"))
                except (ContractError, TypeError, ValueError):
                    return {"status": "unavailable", "reason": "conflict_group_record_invalid"}
                if (prior.get("record_id") != conflict_group_id
                        or prior.get("payload_sha256") != sha256_json(prior_payload)):
                    return {"status": "unavailable", "reason": "conflict_group_record_hash_mismatch"}
                prior = {**prior, "payload": prior_payload}
        else:
            if not isinstance(conflict_group_id, str) or len(conflict_group_id) != 64 or any(char not in "0123456789abcdef" for char in conflict_group_id):
                return {"status": "unavailable", "reason": "conflict_group_id_invalid"}
            try:
                prior = self.store.get_record("conflict_group", conflict_group_id)
            except (sqlite3.Error, OSError):
                return {"status": "unavailable", "reason": "conflict_group_store_unavailable"}
            if prior is None:
                return {"status": "unavailable", "reason": "conflict_group_not_found_for_extension"}
            try:
                prior_payload = validate_record("conflict_group", prior.get("payload"))
            except (ContractError, TypeError, ValueError):
                return {"status": "unavailable", "reason": "conflict_group_record_invalid"}
            if (prior.get("record_id") != conflict_group_id
                    or prior.get("payload_sha256") != sha256_json(prior_payload)):
                return {"status": "unavailable", "reason": "conflict_group_record_hash_mismatch"}
            prior = {**prior, "payload": prior_payload}
            if prior["payload"].get("record_type") != record_type:
                return {"status": "unavailable", "reason": "conflict_group_type_mismatch"}
            identity_member_refs = prior["payload"].get("identity_member_refs")
            if not isinstance(identity_member_refs, list):
                return {"status": "unavailable", "reason": "conflict_group_identity_members_invalid"}
            expected_id = sha256_json({"record_type": record_type, "identity_member_refs": identity_member_refs})
            if expected_id != conflict_group_id:
                return {"status": "unavailable", "reason": "conflict_group_identity_mismatch"}
        combined = { (ref["record_type"], ref["record_id"], ref["revision"], ref["payload_sha256"]): ref
                     for ref in ((prior["payload"]["member_refs"] if prior else []) + verified_refs) }
        ordered_refs = sorted(combined.values(), key=lambda ref: (ref["record_type"], ref["record_id"], ref["revision"], ref["payload_sha256"]))
        retained_keys = {(ref["record_type"], ref["record_id"], ref["revision"], ref["payload_sha256"]) for ref in ordered_refs}
        identity_keys = {(ref["record_type"], ref["record_id"], ref["revision"], ref["payload_sha256"]) for ref in identity_member_refs}
        if len(ordered_refs) < 2 or len(ordered_refs) > 500 or not identity_keys.issubset(retained_keys):
            return {"status": "unavailable", "reason": "conflict_group_membership_invalid"}
        reviewer = reviewer_ref.strip()
        review_reason = reason.strip()
        evidence_digest = sha256_json({
            "record_type": record_type, "conflict_group_id": conflict_group_id,
            "member_refs": ordered_refs, "reviewer_ref": reviewer, "reason": review_reason,
        })
        if prior is not None:
            previous_payload = prior["payload"]
            if (previous_payload.get("member_refs") == ordered_refs
                    and previous_payload.get("reviewer_ref") == reviewer
                    and previous_payload.get("reason") == review_reason
                    and previous_payload.get("review_evidence_sha256") == evidence_digest):
                return {"status": "already_present", "record": previous_payload, "stored": prior}
            created_at = previous_payload["created_at"]
            revision = int(prior["revision"]) + 1
        else:
            created_at = reviewed_at
            revision = 1
        payload = {
            "schema_version": 1, "revision": revision,
            "conflict_group_id": conflict_group_id, "record_type": record_type,
            "identity_member_refs": identity_member_refs, "member_refs": ordered_refs,
            "status": "human_reviewed_conflict", "reviewer_ref": reviewer,
            "reason": review_reason, "review_evidence_sha256": evidence_digest,
            "created_at": created_at, "reviewed_at": reviewed_at,
            "metadata": {
                "formal_chain_touched": False, "member_facts_mutated": False,
                "review_evidence_hash_basis": "canonical_review_manifest_v1",
            },
        }
        try:
            validated = validate_record("conflict_group", payload)
            stored = self.store.append("conflict_group", validated, pit_anchor_at=reviewed_at)
        except (ContractError, ValueError, TypeError, OSError, sqlite3.Error, StorageBoundaryError) as exc:
            return {"status": "unavailable", "reason": f"conflict_group_append_failed:{type(exc).__name__}"}
        return {"status": "appended", "record": validated, "stored": stored}

    def list_conflict_groups(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Return newest immutable revision per reviewed group, bounded for UI use."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("conflict_group_limit_invalid")
        latest: dict[str, dict[str, Any]] = {}
        try:
            for row in self.store.iter_records("conflict_group"):
                latest[row["record_id"]] = row
        except (sqlite3.Error, OSError) as exc:
            raise ValueError("conflict_group_store_unavailable") from exc
        ordered = sorted(
            latest.values(),
            key=lambda row: (str(row["payload"].get("reviewed_at", "")), row["record_id"]),
            reverse=True,
        )
        return ordered[:limit]

    def find_duplicate_candidates(
        self, duplicate_group_id: str, *, record_type: str | None = None, limit: int = 100,
    ) -> dict[str, Any]:
        """Find persisted event/relation candidates sharing one extraction identity.

        This is an audit lookup only: it never merges records or feeds a forecast.
        Every stored revision is scanned so the returned denominator and any
        malformed rows remain visible across ingestion batches.
        """
        if (not isinstance(duplicate_group_id, str) or len(duplicate_group_id) != 64
                or any(char not in "0123456789abcdef" for char in duplicate_group_id)):
            return {"status": "unavailable", "reason": "duplicate_group_id_invalid"}
        if record_type is not None and (not isinstance(record_type, str) or record_type not in {"event", "relation"}):
            return {"status": "unavailable", "reason": "duplicate_record_type_unsupported"}
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            return {"status": "unavailable", "reason": "duplicate_group_limit_invalid"}

        kinds = [record_type] if record_type else ["event", "relation"]
        scanned_by_type = {kind: 0 for kind in kinds}
        excluded: Counter[str] = Counter()
        matches: list[dict[str, Any]] = []
        matching_count = 0
        eligible_count = 0
        lookup_at = self._now()
        for kind in kinds:
            try:
                rows = self.store.iter_records(kind)
                for row in rows:
                    scanned_by_type[kind] += 1
                    payload = row.get("payload") if isinstance(row.get("payload"), dict) else None
                    if payload is None:
                        excluded["stored_payload_invalid"] += 1
                        continue
                    try:
                        payload = validate_record(kind, payload)
                    except (ContractError, TypeError, ValueError):
                        excluded["stored_record_contract_invalid"] += 1
                        continue
                    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
                    group_id = metadata.get("duplicate_group_id")
                    if group_id is None:
                        excluded["duplicate_group_id_missing"] += 1
                        continue
                    if (not isinstance(group_id, str) or len(group_id) != 64
                            or any(char not in "0123456789abcdef" for char in group_id)):
                        excluded["duplicate_group_id_invalid"] += 1
                        continue
                    is_match = group_id == duplicate_group_id
                    if is_match:
                        matching_count += 1
                    ledger_ok, ledger_reason = KnowledgeGraphStore.record_ledger_integrity(row)
                    if not ledger_ok:
                        bucket = "matching_candidate_ledger_invalid" if is_match else "stored_ledger_invalid"
                        excluded[f"{bucket}:{ledger_reason}"] += 1
                        continue
                    if not is_match:
                        continue
                    pit_ok, pit_reason = KnowledgeGraphStore.record_pit_availability(row, lookup_at)
                    if not pit_ok:
                        excluded[f"matching_candidate_pit_unavailable:{pit_reason}"] += 1
                        continue
                    record_id = payload.get(f"{kind}_id")
                    verified_member, evidence_failure = self._validate_conflict_member(
                        kind,
                        {
                            "record_type": kind, "record_id": record_id,
                            "revision": row.get("revision"), "payload_sha256": row["payload_sha256"],
                        },
                        reviewed_at=lookup_at,
                    )
                    if evidence_failure is not None or verified_member is None:
                        if evidence_failure == "conflict_member_source_permission_unavailable":
                            excluded["matching_candidate_source_permission_unavailable"] += 1
                        else:
                            excluded["matching_candidate_evidence_or_span_unverified"] += 1
                        continue
                    evidence_refs = payload.get("evidence_refs", [])
                    sources = []
                    source_permission_failed = False
                    source_permission_cache: dict[tuple[str, str, str], bool] = {}
                    for ref in evidence_refs if isinstance(evidence_refs, list) else []:
                        if (not isinstance(ref, dict)
                                or not isinstance(ref.get("doc_id"), str)
                                or not isinstance(ref.get("source_id"), str)
                                or not isinstance(ref.get("content_sha256"), str)):
                            excluded["matching_candidate_evidence_ref_invalid"] += 1
                            source_permission_failed = True
                            continue
                        source_key = (ref["doc_id"], ref["source_id"], ref["content_sha256"])
                        if source_key not in source_permission_cache:
                            permission = self._resolve_source_permission(
                                ref["source_id"], dataset="company_documents", as_of=lookup_at,
                                doc_id=ref["doc_id"],
                            )
                            if permission is None or permission.get("content_sha256") != ref["content_sha256"]:
                                source_permission_cache[source_key] = False
                                excluded["matching_candidate_source_permission_unavailable"] += 1
                            else:
                                source_row = self.store.get_record(
                                    "source_document", permission["source_doc_id"], permission["source_doc_revision"],
                                )
                                source_payload = source_row.get("payload") if source_row and isinstance(source_row.get("payload"), dict) else {}
                                try:
                                    source_payload = validate_record("source_document", source_payload)
                                except (ContractError, TypeError, ValueError):
                                    source_payload = {}
                                if (source_row is None
                                        or source_row.get("payload_sha256") != permission.get("source_doc_payload_sha256")
                                        or source_row.get("payload_sha256") != sha256_json(source_payload)
                                        or source_payload.get("doc_id") != ref["doc_id"]
                                        or source_payload.get("content_sha256") != ref["content_sha256"]
                                        or source_payload.get("source_id") != ref["source_id"]):
                                    source_permission_cache[source_key] = False
                                    excluded["matching_candidate_source_identity_unverified"] += 1
                                else:
                                    source_permission_cache[source_key] = True
                        if not source_permission_cache[source_key]:
                            source_permission_failed = True
                            continue
                        sources.append({key: ref[key] for key in (
                            "doc_id", "source_id", "content_sha256", "start_char", "end_char",
                            "matched_text_sha256", "source_byte_start", "source_byte_end",
                            "source_byte_encoding", "source_byte_location_status",
                            "source_byte_location_reason", "pdf_page_number", "pdf_page_text_sha256",
                            "pdf_page_start_char", "pdf_page_end_char", "pdf_parser_id",
                            "pdf_parser_version", "pdf_extraction_version",
                        ) if key in ref})
                    if not isinstance(evidence_refs, list) or not evidence_refs or source_permission_failed:
                        if not evidence_refs:
                            excluded["matching_candidate_evidence_missing"] += 1
                        continue
                    eligible_count += 1
                    if len(matches) >= limit:
                        continue
                    matches.append({
                        "record_type": kind, "record_id": record_id,
                        "revision": row.get("revision"), "payload_sha256": row["payload_sha256"],
                        "created_at": row.get("created_at"),
                        "candidate_status": payload.get("review_status", payload.get("state", "unknown")),
                        "duplicate_group_id": group_id,
                        "source_refs": sorted(sources, key=lambda ref: (
                            str(ref.get("source_id", "")), str(ref.get("doc_id", "")),
                            int(ref.get("start_char", -1)) if isinstance(ref.get("start_char"), int) else -1,
                        )),
                    })
            except (sqlite3.Error, OSError, StorageBoundaryError):
                return {
                    "status": "unavailable", "reason": "duplicate_group_store_unavailable",
                    "duplicate_group_id": duplicate_group_id,
                    "scanned_by_type": scanned_by_type,
                    "records_scanned": sum(scanned_by_type.values()),
                    "matching_candidate_records": matching_count,
                    "eligible_candidate_records": eligible_count,
                    "returned_candidate_records": len(matches),
                    "excluded": dict(sorted(excluded.items())),
                }

        matches.sort(key=lambda row: (
            row["record_type"], row["record_id"], row["revision"], row["payload_sha256"],
        ))
        returned = matches[:limit]
        lookup_status = "partial" if excluded else ("complete" if matching_count else "not_found")
        return {
            "status": lookup_status,
            "reason": "duplicate_group_lookup_incomplete" if lookup_status == "partial" and not matching_count
                     else ("duplicate_group_not_found" if lookup_status == "not_found" else None),
            "duplicate_group_id": duplicate_group_id,
            "record_type_filter": record_type,
            "records_scanned": sum(scanned_by_type.values()),
            "scanned_by_type": scanned_by_type,
            "matching_candidate_records": matching_count,
            "eligible_candidate_records": eligible_count,
            "returned_candidate_records": len(returned),
            "truncated": eligible_count > limit,
            "excluded": dict(sorted(excluded.items())),
            "candidate_records": returned,
            "formal_chain_touched": False,
            "forecast_input": False,
        }

    def review_factor_definition(self, factor_version_id: str, *, approved: bool, reviewer_ref: str, reason: str, review_evidence_sha256: str) -> dict[str, Any]:
        """Append an explicit factor review; approval only admits it to research trial fitting."""
        if not isinstance(approved, bool):
            return {"status": "unavailable", "reason": "factor_approval_must_be_boolean"}
        if not isinstance(reviewer_ref, str) or not reviewer_ref.strip() or len(reviewer_ref) > 256:
            return {"status": "unavailable", "reason": "reviewer_ref_required"}
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            return {"status": "unavailable", "reason": "review_reason_required"}
        if not isinstance(review_evidence_sha256, str) or len(review_evidence_sha256) != 64 or any(char not in "0123456789abcdef" for char in review_evidence_sha256):
            return {"status": "unavailable", "reason": "factor_review_evidence_hash_required"}
        prior = self.store.get_record("factor_definition", factor_version_id)
        if prior is None:
            return {"status": "unavailable", "reason": "factor_definition_not_found"}
        payload = dict(prior["payload"])
        payload["revision"] = int(prior["revision"]) + 1
        payload["review_status"] = "approved" if approved else "rejected"
        reviewed_at = self._now()
        payload["knowledge_at"] = reviewed_at
        payload["time_precision"] = "instant"
        if approved:
            payload["lifecycle_status"] = "trial"
        elif payload.get("lifecycle_status") == "trial":
            payload["lifecycle_status"] = "suspended"
        metadata = dict(payload.get("metadata") or {})
        audit = list(metadata.get("review_audit", [])) if isinstance(metadata.get("review_audit"), list) else []
        audit.append({
            "approved_for_research_trial": approved, "reviewer_ref": reviewer_ref.strip(),
            "reason": reason.strip(), "review_evidence_sha256": review_evidence_sha256,
            "reviewed_at": reviewed_at,
        })
        metadata["review_audit"] = audit
        payload["metadata"] = metadata
        try:
            validated = validate_record("factor_definition", payload)
            stored = self.store.append("factor_definition", validated, pit_anchor_at=reviewed_at)
        except (ContractError, ValueError, TypeError, OSError, StorageBoundaryError) as exc:
            return {"status": "unavailable", "reason": f"factor_review_append_failed:{type(exc).__name__}"}
        return {"status": "appended", "record": validated, "stored": stored}

    @staticmethod
    def _bar_with_ledger_proof(row: dict[str, Any]) -> dict[str, Any]:
        payload = dict(row.get("payload") or {})
        metadata = dict(payload.get("metadata") or {})
        metadata["_kg_ledger_payload_sha256"] = row.get("payload_sha256")
        metadata["_kg_ledger_created_at"] = row.get("created_at")
        payload["metadata"] = metadata
        return payload

    def create_label(self, snapshot_id: str) -> dict[str, Any]:
        """Mature only from immutable stored bars and a linked point-in-time calendar."""
        stored_snapshot = self.store.get_record("forecast_snapshot", snapshot_id)
        if stored_snapshot is None:
            return {"status": "unavailable", "reason": "forecast_snapshot_not_found"}
        integrity_ok, integrity_reason = self._forecast_snapshot_row_integrity(
            stored_snapshot, expected_snapshot_id=snapshot_id,
        )
        if not integrity_ok:
            return {
                "status": "unavailable", "reason": "forecast_snapshot_integrity_invalid",
                "integrity_reason": integrity_reason,
            }
        snapshot = stored_snapshot["payload"]
        if snapshot.get("target_version") != TARGET_VERSION:
            return {"status": "unavailable", "reason": "unsupported_label_target_version"}
        label_id = sha256_json({"snapshot_id": snapshot_id, "target_version": TARGET_VERSION})
        previous = self.store.get_record("label_event", label_id)
        revision = 1 if previous is None else int(previous["revision"]) + 1
        matured_at = self._now()
        try:
            anchor = _parse_time(snapshot["anchor_at"], "snapshot_anchor")
            if not isinstance(anchor, datetime):
                raise ValueError("anchor_not_instant")
            anchor_day = target_anchor_day(snapshot)
            maturity_clock = _parse_time(matured_at, "label_maturity_clock")
            if not isinstance(maturity_clock, datetime):
                raise ValueError("maturity_clock_not_instant")
        except (KeyError, ContractError, TypeError, ValueError):
            return {"status": "unavailable", "reason": "forecast_anchor_invalid"}

        anchor_candidates = []
        snapshot_metadata = snapshot.get("metadata") if isinstance(snapshot.get("metadata"), dict) else {}
        snapshot_refs = snapshot_metadata.get("input_refs") if isinstance(snapshot_metadata.get("input_refs"), list) else []
        for ref in snapshot_refs:
            if not isinstance(ref, dict) or ref.get("record_type") != "bar":
                continue
            if not isinstance(ref.get("record_id"), str) or isinstance(ref.get("revision"), bool) or not isinstance(ref.get("revision"), int):
                continue
            row = self.store.get_record("bar", ref["record_id"], ref["revision"])
            if row is None or row.get("payload_sha256") != ref.get("payload_sha256"):
                continue
            try:
                created = _parse_time(row.get("created_at"), "bar_record_created_at")
                bar = row["payload"]
                available, _ = pit_availability("bar", bar, snapshot["anchor_at"])
            except (KeyError, ContractError, TypeError, ValueError):
                continue
            metadata = bar.get("metadata") if isinstance(bar.get("metadata"), dict) else {}
            if (
                isinstance(created, datetime) and created <= anchor and available
                and metadata.get("instrument_id") == snapshot["instrument_id"]
                and bar.get("frequency") == "1d"
                and bar.get("trade_date") == anchor_day.isoformat()
            ):
                anchor_candidates.append(self._bar_with_ledger_proof(row))
        unique_anchors = {item["metadata"]["_kg_ledger_payload_sha256"]: item for item in anchor_candidates}
        anchor_bar = next(iter(unique_anchors.values())) if len(unique_anchors) == 1 else None

        stored_bars = []
        bar_iter = getattr(self.store, "iter_records", None)
        maturity_day = maturity_clock.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        future_bar_rows = (bar_iter(
            "bar", instrument_id=snapshot["instrument_id"], frequency="1d",
            trade_date_from=anchor_day.isoformat(), trade_date_to=maturity_day,
        ) if callable(bar_iter) else self.store.list_records("bar"))
        for row in future_bar_rows:
            try:
                created = _parse_time(row.get("created_at"), "bar_record_created_at")
                bar = row["payload"]
                collected = _parse_time(bar.get("collected_at"), "bar_collected_at")
            except (KeyError, ContractError, TypeError, ValueError):
                continue
            metadata = bar.get("metadata") if isinstance(bar.get("metadata"), dict) else {}
            if (
                metadata.get("instrument_id") == snapshot["instrument_id"]
                and isinstance(created, datetime) and created <= maturity_clock
                and isinstance(collected, datetime) and collected <= maturity_clock
                and bar.get("trade_date", "") > anchor_day.isoformat()
            ):
                stored_bars.append(self._bar_with_ledger_proof(row))

        calendar_sessions = None
        calendar_ref = None
        calendar_reason = "trusted_market_calendar_missing_or_incomplete"
        if anchor_bar is not None:
            anchor_payload = anchor_bar
            stream = (anchor_payload["source_id"], anchor_payload["price_basis"], anchor_payload["adjustment_version"], anchor_payload["exchange"])
            possible_dates = set()
            for bar in stored_bars:
                if (
                    bar.get("frequency") == "1d" and bar.get("trade_status") == "traded"
                    and bar.get("quality_status") == "valid" and bar.get("pct_change") is not None
                    and float(bar["pct_change"]) > -100.0
                    and (bar["source_id"], bar["price_basis"], bar["adjustment_version"], bar["exchange"]) == stream
                ):
                    possible_dates.add(bar["trade_date"])
            target_dates = sorted(possible_dates)
            if len(target_dates) >= 3:
                calendar_sessions, calendar_ref, calendar_error = self._trusted_market_sessions(
                    exchange=anchor_payload["exchange"], start_day=anchor_day,
                    end_day=date.fromisoformat(target_dates[2]), as_of=matured_at,
                )
                calendar_reason = calendar_error or calendar_reason
            else:
                calendar_reason = "fewer_than_three_candidate_future_bars"
        label = build_label(
            snapshot, stored_bars, anchor_bar=anchor_bar,
            market_sessions=calendar_sessions, calendar_ref=calendar_ref,
            calendar_reason=calendar_reason, matured_at=matured_at, revision=revision,
        )
        stored = self.store.append("label_event", label, pit_anchor_at=label["matured_at"] or matured_at)
        return {
            "status": label["status"], "label": label, "stored": stored,
            "bar_rows_scanned": len(stored_bars),
            "anchor_reference_count": len(anchor_candidates),
            "calendar_status": "available" if calendar_ref is not None else calendar_reason,
        }

    def freeze_trial(self, draft: dict[str, Any]) -> dict[str, Any]:
        frozen = freeze_trial_spec(draft, frozen_at=self._now())
        stored = self.store.append("trial_spec", frozen)
        return {"status": frozen["status"], "trial_spec": frozen, "stored": stored}

    def fit_trial_candidate(self, trial_version_id: str) -> dict[str, Any]:
        try:
            stored_spec = self.store.get_record("trial_spec", trial_version_id)
        except (sqlite3.Error, OSError, StorageBoundaryError, TypeError, ValueError, OverflowError):
            return {
                "status": "not_confirmed", "reason": "frozen_trial_spec_read_failed",
                "requested_samples": None, "eligible_samples": None,
                "source_assembly": {
                    "scan_status": "not_started",
                    "denominator_status": "unknown",
                    "completed_scans": {},
                    "failed_stage": "trial_spec",
                    "failure_class": "storage_read_error",
                },
            }
        if stored_spec is None:
            return {"status": "not_confirmed", "reason": "frozen_trial_spec_not_found", "requested_samples": 0, "eligible_samples": 0}
        if (not isinstance(stored_spec, dict)
                or stored_spec.get("record_type") != "trial_spec"
                or stored_spec.get("record_id") != trial_version_id):
            return {
                "status": "not_confirmed", "reason": "frozen_trial_spec_ledger_identity_mismatch",
                "requested_samples": 0, "eligible_samples": 0,
            }
        ledger_ok, ledger_reason = KnowledgeGraphStore.record_ledger_integrity(stored_spec)
        if not ledger_ok:
            return {
                "status": "not_confirmed",
                "reason": f"frozen_trial_spec_ledger_invalid:{ledger_reason}",
                "requested_samples": 0, "eligible_samples": 0,
            }
        try:
            spec = validate_record("trial_spec", stored_spec.get("payload"))
        except (ContractError, TypeError):
            return {
                "status": "not_confirmed", "reason": "frozen_trial_spec_payload_invalid",
                "requested_samples": 0, "eligible_samples": 0,
            }
        if spec.get("trial_version_id") != trial_version_id or spec.get("status") != "frozen":
            return {
                "status": "not_confirmed", "reason": "frozen_trial_spec_identity_or_state_mismatch",
                "requested_samples": 0, "eligible_samples": 0,
            }
        try:
            preregistration = validate_preregistration(
                spec.get("metadata"), frozen_at=spec.get("frozen_at"),
                fit_data_cutoff=spec.get("fit_data_cutoff"),
            )
        except (ContractError, KeyError, TypeError, ValueError):
            return {
                "status": "not_confirmed",
                "reason": "frozen_trial_spec_preregistration_invalid",
                "requested_samples": 0, "eligible_samples": 0,
            }
        if preregistration.get("candidate_code_sha256") != spec.get("pipeline_code_sha256"):
            return {
                "status": "not_confirmed",
                "reason": "frozen_trial_spec_preregistration_code_mismatch",
                "requested_samples": 0, "eligible_samples": 0,
            }
        pit_ok, pit_reason = KnowledgeGraphStore.record_pit_availability(
            stored_spec, spec["fit_data_cutoff"],
        )
        if not pit_ok:
            return {
                "status": "not_confirmed",
                "reason": f"frozen_trial_spec_not_available_by_fit_cutoff:{pit_reason}",
                "requested_samples": 0, "eligible_samples": 0,
            }
        try:
            cutoff = _parse_time(spec["fit_data_cutoff"], "fit_data_cutoff")
        except (ContractError, TypeError, ValueError):
            return {"status": "not_confirmed", "reason": "fit_cutoff_invalid", "requested_samples": 0, "eligible_samples": 0}

        source_assembly: dict[str, Any] = {
            "scan_status": "incomplete",
            "denominator_status": "unknown",
            "completed_scans": {},
        }

        def source_scan_failed(stage: str, exc: Exception) -> dict[str, Any]:
            return {
                "status": "not_confirmed",
                "reason": f"training_source_scan_failed:{stage}:{type(exc).__name__}",
                "requested_samples": None,
                "eligible_samples": None,
                "source_assembly": {
                    **source_assembly,
                    "failed_stage": stage,
                    "failure_class": type(exc).__name__,
                },
            }

        # Resolve revisions using immutable ledger arrival clocks first. Payload
        # creation/PIT checks are left to the fitter so a newer unavailable
        # revision cannot be hidden and replaced by an older snapshot.
        stage = "forecast_snapshots"
        try:
            snapshots, unresolved_snapshot_slots, snapshot_scan = _latest_ledger_rows_asof(
                self.store.iter_records("forecast_snapshot"), cutoff,
                record_type="forecast_snapshot", identity_field="snapshot_id",
            )
            snapshot_binding_exclusions: Counter[str] = Counter()
            for snapshot_id, snapshot_row in list(snapshots.items()):
                snapshot_ok, snapshot_reason = self._forecast_snapshot_row_integrity(
                    snapshot_row, expected_snapshot_id=snapshot_id,
                )
                if snapshot_ok:
                    continue
                snapshots.pop(snapshot_id, None)
                unresolved_snapshot_slots.append({
                    "assembly_exclusion_reason": f"forecast_snapshot_unverifiable:{snapshot_reason}",
                })
                snapshot_binding_exclusions[snapshot_reason] += 1
            snapshot_scan["snapshot_content_excluded"] = dict(sorted(snapshot_binding_exclusions.items()))
            snapshot_scan["snapshot_content_excluded_count"] = sum(snapshot_binding_exclusions.values())
            source_assembly["completed_scans"][stage] = snapshot_scan
            stage = "label_events"
            latest_labels, unresolved_label_slots, label_scan = _latest_ledger_rows_asof(
                self.store.iter_records("label_event"), cutoff,
                record_type="label_event", identity_field="label_id",
            )
            source_assembly["completed_scans"][stage] = label_scan
            stage = "factor_definitions"
            factor_definitions, unresolved_definitions, definition_scan = _latest_ledger_rows_asof(
                self.store.iter_records("factor_definition"), cutoff,
                record_type="factor_definition", identity_field="factor_version_id",
            )
            definition_scan["candidate_slots"] = len(factor_definitions) + len(unresolved_definitions)
            source_assembly["completed_scans"][stage] = definition_scan
        except (sqlite3.Error, OSError, StorageBoundaryError, ValueError, TypeError, KeyError) as exc:
            return source_scan_failed(stage, exc)

        samples = []
        factor_reference_scan: Counter[str] = Counter()
        for label_row in latest_labels.values():
            label = label_row["payload"]
            snapshot_row = snapshots.get(label.get("snapshot_id"))
            snapshot = snapshot_row["payload"] if snapshot_row is not None else None
            refs = snapshot.get("metadata", {}).get("input_refs", []) if isinstance(snapshot, dict) and isinstance(snapshot.get("metadata"), dict) else []
            factor_observations, ref_scan = _load_factor_observation_refs(
                self.store, refs,
                anchor_at=snapshot.get("anchor_at") if isinstance(snapshot, dict) else None,
                training_cutoff=cutoff,
            )
            factor_reference_scan.update(ref_scan)
            samples.append({
                "sample_id": label["label_id"] + ":" + str(label["revision"]),
                "instrument_id": snapshot["instrument_id"] if snapshot is not None else None,
                "anchor_at": snapshot["anchor_at"] if snapshot is not None else None,
                "label_record_created_at": label_row["created_at"],
                "label_record_payload_sha256": label_row["payload_sha256"],
                "snapshot_record_created_at": snapshot_row["created_at"] if snapshot_row is not None else None,
                "snapshot_record_payload_sha256": snapshot_row["payload_sha256"] if snapshot_row is not None else None,
                "label_event": label,
                "forecast_snapshot": snapshot,
                "snapshot_input_refs": refs if isinstance(refs, list) else [],
                "factor_observations": factor_observations,
                "factor_observation_refs_incomplete": any(
                    ref_scan.get(reason, 0) for reason in (
                        "reference_container_invalid", "reference_not_object",
                        "observation_ref_invalid", "observation_ref_read_failed",
                        "observation_ref_missing", "observation_ref_mismatch",
                        "observation_payload_invalid", "observation_not_available_asof_anchor",
                        "observation_input_refs_invalid", "observation_input_ref_invalid",
                        "observation_input_ref_invalid_or_unsupported", "observation_input_ref_read_failed",
                        "observation_input_ref_missing_or_mismatched", "observation_input_payload_invalid",
                        "observation_input_ledger_clock_invalid", "observation_input_not_in_ledger_by_cutoff",
                        "observation_input_not_eligible_asof_anchor", "observation_event_evidence_missing",
                        "observation_event_source_unresolved", "observation_available_at_precedes_input",
                        "observation_input_clock_invalid", "observation_ref_input_ineligible",
                        "observation_source_permission_missing_or_unproven", "training_cutoff_invalid",
                    )
                ),
            })
        for index, unresolved in enumerate(unresolved_label_slots, start=1):
            samples.append({
                "sample_id": f"unresolved-label-slot:{index}",
                "assembly_exclusion_reason": unresolved["assembly_exclusion_reason"],
            })
        label_scan["candidate_slots"] = len(samples)
        snapshot_scan["candidate_slots"] = len(snapshots) + len(unresolved_snapshot_slots)
        source_assembly = {
            "scan_status": "complete",
            "denominator_status": "complete",
            "completed_scans": source_assembly["completed_scans"],
            "label_events": label_scan,
            "forecast_snapshots": snapshot_scan,
            "factor_observation_refs": dict(sorted(factor_reference_scan.items())),
        }
        try:
            result = fit_logistic_candidate(
                samples, trial_spec=spec,
                factor_definitions=[{
                    "record_id": item["record_id"], "revision": item["revision"],
                    "payload_sha256": item["payload_sha256"], "created_at": item["created_at"],
                    "payload": item["payload"],
                } for item in factor_definitions.values()],
                created_at=self._now(),
            )
        except (ContractError, KeyError, OverflowError, TypeError, ValueError) as exc:
            failure_class = type(exc).__name__
            fit_source_assembly = {
                **source_assembly,
                "model_fit_status": "rejected_before_row_validation",
                "model_fit_failure_class": failure_class,
                "model_fit_denominator_status": "partial_unknown",
            }
            return {
                "status": "not_confirmed",
                "reason": f"candidate_fit_rejected:{failure_class}",
                "requested_samples": len(samples),
                "eligible_samples": None,
                "denominator": {
                    "requested_samples": len(samples),
                    "mature_labels": None,
                    "directional_mature_labels": None,
                    "eligible_training_rows": None,
                    "up_labels": None,
                    "down_labels": None,
                    "excluded": None,
                    "factor_definitions_requested": len(factor_definitions),
                    "factor_definition_excluded": None,
                    "preprocessing_contract_blockers": None,
                    "fit_status": "rejected_before_row_validation",
                    "source_assembly": fit_source_assembly,
                },
                "source_assembly": fit_source_assembly,
                "model_snapshot": None,
                "stored_model": None,
            }
        result["source_assembly"] = source_assembly
        if isinstance(result.get("denominator"), dict):
            result["denominator"]["source_assembly"] = result["source_assembly"]
        model_snapshot = result.get("model_snapshot")
        if model_snapshot is not None:
            metadata = dict(model_snapshot.get("metadata", {}))
            model_denominator = dict(metadata.get("denominator", {}))
            model_denominator["source_assembly"] = result["source_assembly"]
            metadata["denominator"] = model_denominator
            try:
                model_snapshot = validate_record(
                    "factor_weight_snapshot", {**model_snapshot, "metadata": metadata},
                )
            except (ContractError, KeyError, OverflowError, TypeError, ValueError) as exc:
                failure_class = type(exc).__name__
                result["status"] = "not_confirmed"
                result["reason"] = f"candidate_model_validation_failed:{failure_class}"
                result["model_snapshot"] = None
                result["stored_model"] = None
                if isinstance(result.get("denominator"), dict):
                    result["denominator"]["model_persistence_status"] = "rejected_before_persist"
                    result["denominator"]["model_validation_failure_class"] = failure_class
                result["source_assembly"] = {
                    **result["source_assembly"],
                    "model_persistence_status": "rejected_before_persist",
                    "model_validation_failure_class": failure_class,
                }
                if isinstance(result.get("denominator"), dict):
                    result["denominator"]["source_assembly"] = result["source_assembly"]
                return result
            try:
                stored_model = self.store.append("factor_weight_snapshot", model_snapshot)
            except (sqlite3.Error, OSError, StorageBoundaryError, ImmutableConflict, RevisionError) as exc:
                result["status"] = "not_confirmed"
                result["reason"] = f"candidate_model_persistence_failed:{type(exc).__name__}"
                result["model_snapshot"] = None
                result["stored_model"] = None
                result["candidate_model_sha256"] = sha256_json(model_snapshot)
                return result
            result["model_snapshot"] = model_snapshot
            result["stored_model"] = stored_model
        return result
