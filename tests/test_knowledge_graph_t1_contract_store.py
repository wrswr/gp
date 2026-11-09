"""T1 research-contract and append-only store acceptance cases.

These cases intentionally use only synthetic records and a unique lab_tmp
namespace. They are authored for the later frozen acceptance run and have not
been executed during the implementation phase.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from research.knowledge_graph.contracts import (
    ContractError,
    document_eligibility,
    pit_availability,
    validate_record,
    sha256_json,
)
from research.knowledge_graph.store import (
    ImmutableConflict,
    KnowledgeGraphStore,
    RevisionError,
    StorageBoundaryError,
)
from research.knowledge_graph.case_indexes import _record_for_ref
from research.knowledge_graph.permissions import resolve_source_permission
from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.windows import build_time_window_summaries


WORKING_ROOT = Path(__file__).resolve().parents[1]
KG_ROOT = WORKING_ROOT / "lab_tmp" / "knowledge_graph"


def _source_document(doc_id: str, *, revision: int = 1, digest: str = "a" * 64) -> dict:
    return {
        "schema_version": 1,
        "revision": revision,
        "doc_id": doc_id,
        "source_id": "cninfo",
        "content_sha256": digest,
        "published_at": "2026-10-12T09:10:00+08:00",
        "first_seen_at": "2026-11-08T09:00:00+08:00",
        "time_precision": "instant",
        "capture_status": "captured",
        "license_scope": "internal_research",
    }


def _bar(bar_id: str, instrument_id: str, day: str, close: float) -> dict:
    return {
        "schema_version": 1,
        "revision": 1,
        "bar_id": bar_id,
        "code": instrument_id.split(":", 1)[-1],
        "exchange": "SSE",
        "trade_date": day,
        "frequency": "1d",
        "open": close,
        "high": close + 0.2,
        "low": close - 0.2,
        "close": close,
        "volume": 1000,
        "amount": close * 1000,
        "trade_status": "traded",
        "source_id": "synthetic-test-source",
        "collected_at": f"{day}T16:00:00+08:00",
        "price_basis": "raw",
        "adjustment_version": "none",
        "quality_status": "valid",
        "row_sha256": "b" * 64,
        "metadata": {"instrument_id": instrument_id},
    }


def _instrument(instrument_id: str, *, revision: int = 1) -> dict:
    code = instrument_id.split(":", 1)[-1]
    return {
        "schema_version": 1, "revision": revision, "instrument_id": instrument_id,
        "code": code, "exchange": "SSE", "name": "synthetic instrument",
        "valid_from": "2020-01-01T00:00:00+00:00",
        "knowledge_at": "2020-01-01T00:00:00+00:00", "knowledge_precision": "instant",
        "state": "active", "source_id": "synthetic-test-source",
    }


@pytest.fixture
def research_store():
    """Create and remove a unique database below the authorized lab root."""
    root = KG_ROOT / "t1-tests" / uuid.uuid4().hex
    store = KnowledgeGraphStore(root)
    try:
        yield store
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_contract_rejects_naive_timestamps_and_unrecognized_fields():
    document = _source_document("doc-time-contract")
    document["published_at"] = "2026-10-12T09:10:00"
    with pytest.raises(ContractError) as exc:
        validate_record("source_document", document)
    assert exc.value.code == "timezone_required"

    document = _source_document("doc-extra-field")
    document["guessed_available_at"] = "2026-10-12T09:10:00+08:00"
    with pytest.raises(ContractError) as exc:
        validate_record("source_document", document)
    assert exc.value.code == "unexpected_fields"


def test_public_contract_gates_fail_closed_on_unhashable_json_values():
    with pytest.raises(ContractError) as exc:
        validate_record({"record_type": "source_document"}, {})
    assert exc.value.code == "unknown_record_type"

    document = _source_document("doc-unhashable-enum")
    document["license_scope"] = ["internal_research"]
    with pytest.raises(ContractError) as exc:
        validate_record("source_document", document)
    assert exc.value.code == "invalid_enum"

    available, reason = pit_availability([], {}, "2026-11-08T00:00:00+08:00")
    assert (available, reason) == (False, "unknown_record_type")
    available, reason = pit_availability("source_document", [], "2026-11-08T00:00:00+08:00")
    assert (available, reason) == (False, "invalid_record")
    allowed, reason = document_eligibility([], "2026-11-08T00:00:00+08:00")
    assert (allowed, reason) == (False, "invalid_source_document")
    allowed, reason = document_eligibility(_source_document("doc-list-purpose"), "2026-11-08T00:00:00+08:00", [])
    assert (allowed, reason) == (False, "unknown_purpose")

    malformed_precision = _source_document("doc-list-precision")
    malformed_precision["time_precision"] = []
    available, reason = pit_availability(
        "source_document", malformed_precision, "2026-11-08T00:00:00+08:00"
    )
    assert (available, reason) == (False, "invalid_time_precision")


def test_date_precision_is_not_available_until_next_shanghai_day():
    document = _source_document("doc-date-pit")
    document.update(
        time_precision="date",
        published_at="2026-10-12",
        first_seen_at="2026-11-07",
    )
    available, reason = pit_availability(
        "source_document", validate_record("source_document", document),
        "2026-11-07T15:00:00+08:00",
    )
    assert (available, reason) == (False, "first_seen_at_date_not_proven_before_anchor")

    available, reason = pit_availability(
        "source_document", document, "2026-11-08T00:00:00+08:00"
    )
    assert available is True
    assert reason == "available"


def test_store_accepts_unique_child_namespace_but_rejects_escape():
    child = KG_ROOT / "t1-tests" / uuid.uuid4().hex
    store = KnowledgeGraphStore(child)
    assert store.root == child.resolve(strict=False)

    with pytest.raises(StorageBoundaryError):
        KnowledgeGraphStore(WORKING_ROOT / "not-a-research-namespace")

@pytest.mark.skipif(os.name != "nt", reason="Windows extended-length path alias")
def test_store_accepts_extended_length_alias_of_isolated_root():
    canonical_root = KnowledgeGraphStore._comparison_path(KG_ROOT.resolve(strict=False))
    extended_root = Path("\\\\?\\" + str(canonical_root))
    child = extended_root / "t1-tests" / uuid.uuid4().hex
    store = KnowledgeGraphStore(child)
    assert store.root == child.resolve(strict=False)
    assert store._comparison_path(store.root) == store._comparison_path(KG_ROOT.resolve(strict=False) / "t1-tests" / child.name)

@pytest.mark.parametrize(
    ("extended", "plain"),
    [
        (r"\\?\E:\lab\knowledge_graph", r"E:\lab\knowledge_graph"),
        (r"\\?\UNC\server\share\lab\knowledge_graph", r"\\server\share\lab\knowledge_graph"),
    ],
)
@pytest.mark.skipif(os.name != "nt", reason="Windows extended-length path syntax")
def test_comparison_path_normalizes_drive_and_unc_aliases(extended, plain):
    assert KnowledgeGraphStore._comparison_path(Path(extended)) == Path(plain)


def test_append_is_idempotent_and_revisions_are_immutable(research_store):
    doc_id = "doc-" + uuid.uuid4().hex
    original = _source_document(doc_id)
    first = research_store.append("source_document", original)
    replay = research_store.append("source_document", original)
    assert first["status"] == "appended"
    assert replay["status"] == "already_present"
    assert replay["payload_sha256"] == first["payload_sha256"]

    conflicting = dict(original, title="different content")
    with pytest.raises(ImmutableConflict):
        research_store.append("source_document", conflicting)

    correction = _source_document(doc_id, revision=2, digest="c" * 64)
    assert research_store.append("source_document", correction)["status"] == "appended"
    assert research_store.get_record("source_document", doc_id, revision=1) is not None
    assert research_store.get_record("source_document", doc_id, revision=2) is not None
    with pytest.raises(RevisionError):
        research_store.append("source_document", _source_document(doc_id, revision=4, digest="d" * 64))


def test_database_guards_against_update_and_delete(research_store):
    doc_id = "doc-" + uuid.uuid4().hex
    research_store.append("source_document", _source_document(doc_id))
    connection = sqlite3.connect(str(research_store.database))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="immutable_research_record"):
            connection.execute(
                "UPDATE research_record SET payload_json='{}' WHERE record_id=?", (doc_id,)
            )
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="immutable_research_record"):
            connection.execute("DELETE FROM research_record WHERE record_id=?", (doc_id,))
        connection.rollback()
    finally:
        connection.close()


def test_stream_filters_bar_by_instrument_frequency_and_inclusive_dates(research_store):
    target = "SSE:600000"
    other = "SSE:600001"
    rows = (
        _bar("bar-a", target, "2026-10-01", 10.0),
        _bar("bar-b", target, "2026-10-02", 11.0),
        _bar("bar-c", target, "2026-10-03", 12.0),
        _bar("bar-d", other, "2026-10-02", 20.0),
    )
    for row in rows:
        research_store.append("bar", row)

    selected = list(research_store.iter_records(
        "bar",
        instrument_id=target,
        frequency="1d",
        trade_date_from="2026-10-02",
        trade_date_to="2026-10-03",
    ))
    assert [item["record_id"] for item in selected] == ["bar-b", "bar-c"]

    with pytest.raises(ValueError, match="trade_date_range_invalid"):
        list(research_store.iter_records(
            "bar", instrument_id=target,
            trade_date_from="2026-10-03", trade_date_to="2026-10-02",
        ))


def test_streaming_python_fallback_preserves_json_filter_results(research_store):
    target = "SSE:600010"
    for row in (
        _bar("fallback-a", target, "2026-10-01", 10.0),
        _bar("fallback-b", "SSE:600011", "2026-10-01", 11.0),
    ):
        research_store.append("bar", row)

    class NoJson1Connection:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, parameters=()):
            if "json_extract" in sql:
                raise sqlite3.OperationalError("no such function: json_extract")
            return self.connection.execute(sql, parameters)

        def close(self):
            self.connection.close()

    class NoJson1Store(KnowledgeGraphStore):
        def _connect(self, *, create):
            connection = super()._connect(create=create)
            return NoJson1Connection(connection) if connection is not None else None

    fallback = NoJson1Store(research_store.root)
    selected = list(fallback.iter_records("bar", instrument_id=target, frequency="1d"))
    assert [item["record_id"] for item in selected] == ["fallback-a"]


def test_pit_partition_excludes_late_archived_backfill_and_preserves_denominator(research_store):
    doc_id = "late-backfill-" + uuid.uuid4().hex
    document = _source_document(doc_id)
    document["published_at"] = "2020-01-02T09:00:00+08:00"
    document["first_seen_at"] = "2020-01-02T09:00:00+08:00"
    research_store.append("source_document", document)
    stored = research_store.get_record("source_document", doc_id, revision=1)
    assert stored is not None
    created_at = datetime.fromisoformat(stored["created_at"].replace("Z", "+00:00"))
    anchor_before_archive = (created_at - timedelta(seconds=1)).isoformat()

    result = research_store.pit_partition("source_document", anchor_before_archive)

    assert result["total"] == 1
    assert result["available"] == 0
    assert result["excluded"] == {"record_created_after_anchor": 1}
    assert result["records"] == []


def test_record_pit_availability_rejects_payload_hash_mismatch(research_store):
    doc_id = "tampered-ledger-" + uuid.uuid4().hex
    document = _source_document(doc_id)
    research_store.append("source_document", document)
    stored = research_store.get_record("source_document", doc_id, revision=1)
    assert stored is not None
    tampered = dict(stored, payload_sha256="0" * 64)

    available, reason = KnowledgeGraphStore.record_pit_availability(tampered, stored["created_at"])

    assert available is False
    assert reason == "ledger_payload_hash_mismatch"


def test_permission_gate_rejects_backdated_row_with_tampered_ledger_hash():
    anchor = "2026-11-08T12:00:00+00:00"
    payload = _source_document("doc-permission-ledger")
    payload["published_at"] = "2026-10-12T09:10:00+08:00"
    payload["first_seen_at"] = "2026-10-12T09:11:00+08:00"
    payload["metadata"] = {"research_permission_audit": [{
        "dataset": "company_documents", "reviewed_at": "2026-10-12T09:12:00+08:00",
        "reviewer_ref": "offline-review-1", "approved_for_research": True,
        "review_evidence_sha256": payload["content_sha256"],
    }]}
    row = {
        "record_type": "source_document", "record_id": payload["doc_id"], "revision": 1,
        "schema_version": 1, "payload": payload, "payload_sha256": "0" * 64,
        "created_at": "2026-10-12T09:13:00+08:00",
    }

    rows = [row]

    class TamperedStore:
        @staticmethod
        def iter_records(record_type, **filters):
            return iter(rows if record_type == "source_document" else [])

    assert resolve_source_permission(
        TamperedStore(), "cninfo", dataset="company_documents", as_of=anchor,
        doc_id=payload["doc_id"],
    ) is None
    valid_previous = dict(row, payload_sha256=sha256_json(payload))
    malformed_clock_revision = dict(
        valid_previous, revision=2,
        payload=dict(payload, revision=2),
        payload_sha256=sha256_json(dict(payload, revision=2)),
        created_at="not-a-timestamp",
    )
    rows[:] = [valid_previous, malformed_clock_revision]
    assert resolve_source_permission(
        TamperedStore(), "cninfo", dataset="company_documents", as_of=anchor,
        doc_id=payload["doc_id"],
    ) is None

    latest_payload = dict(payload, revision=2, source_id="other-provider")
    latest_row = dict(
        row, revision=2, payload=latest_payload, payload_sha256="f" * 64,
        created_at="2026-10-12T09:14:00+08:00",
    )
    rows[:] = [valid_previous, latest_row]
    assert resolve_source_permission(
        TamperedStore(), "cninfo", dataset="company_documents", as_of=anchor,
        doc_id=payload["doc_id"],
    ) is None


def test_case_reference_gate_rejects_tampered_payload_ledger_hash():
    payload = _source_document("doc-case-ledger")
    row = {
        "record_type": "source_document", "record_id": payload["doc_id"], "revision": 1,
        "schema_version": 1, "payload": payload, "payload_sha256": sha256_json(payload),
        "created_at": "2026-11-08T08:00:00+00:00",
    }

    rows = [row]

    class TamperedStore:
        @staticmethod
        def get_record(record_type, record_id, revision):
            return row

        @staticmethod
        def iter_records(record_type, **filters):
            return iter(rows if record_type == "source_document" else [])

    assert _record_for_ref(
        TamperedStore(), {
            "record_type": "source_document", "record_id": payload["doc_id"],
            "revision": 1, "payload_sha256": row["payload_sha256"],
        }, not_after=datetime.fromisoformat("2026-11-08T12:00:00+00:00"),
    ) == payload
    rows.append(dict(row, revision=2, created_at="not-a-timestamp"))
    assert _record_for_ref(
        TamperedStore(), {
            "record_type": "source_document", "record_id": payload["doc_id"],
            "revision": 1, "payload_sha256": row["payload_sha256"],
        }, not_after=datetime.fromisoformat("2026-11-08T12:00:00+00:00"),
    ) is None


def test_pit_availability_returns_reason_for_unhashable_status_precision():
    payload = _source_document("doc-unhashable-status-precision")
    payload["status_changed_at"] = "2026-10-12T09:12:00+08:00"
    payload["status_time_precision"] = []

    available, reason = pit_availability(
        "source_document", payload, "2026-11-08T12:00:00+00:00"
    )

    assert (available, reason) == (False, "invalid_status_time_precision")


def test_snapshot_input_validation_does_not_fallback_past_unclocked_revision():
    instrument_id = "SSE:600000"
    payload = _instrument(instrument_id)
    first = {
        "record_type": "instrument", "record_id": instrument_id, "revision": 1,
        "schema_version": 1, "payload": payload, "payload_sha256": sha256_json(payload),
        "created_at": "2026-11-08T08:00:00+00:00",
    }
    later_payload = _instrument(instrument_id, revision=2)
    later = {
        "record_type": "instrument", "record_id": instrument_id, "revision": 2,
        "schema_version": 1, "payload": later_payload,
        "payload_sha256": sha256_json(later_payload), "created_at": "invalid-ledger-clock",
    }

    class UnclockedRevisionStore:
        @staticmethod
        def get_record(record_type, record_id, revision):
            return first if record_type == "instrument" and revision == 1 else None

        @staticmethod
        def iter_records(record_type, **filters):
            return iter([first, later] if record_type == "instrument" else [])

    service = object.__new__(KnowledgeGraphResearchService)
    service.store = UnclockedRevisionStore()
    available, reasons = service._validate_input_refs(
        [{
            "record_type": "instrument", "record_id": instrument_id, "revision": 1,
            "payload_sha256": first["payload_sha256"],
        }],
        "2026-11-08T12:00:00+00:00", instrument_id,
    )

    assert available is False
    assert "input_record_not_latest_asof_anchor" in reasons
    assert "instrument_reference_missing" in reasons


def test_time_windows_reject_tampered_latest_revision_without_fallback():
    instrument_id = "SSE:600000"
    anchor = "2026-11-08T23:00:00+08:00"
    instrument_payload = _instrument(instrument_id)
    instrument_payload["listing_date"] = "2000-01-01"
    instrument_row = {
        "record_type": "instrument", "record_id": instrument_id, "revision": 1,
        "schema_version": 1, "payload": instrument_payload,
        "payload_sha256": sha256_json(instrument_payload),
        "created_at": "2026-11-08T08:00:00+00:00",
    }
    bar_id = "SSE:600000:1d:2026-11-06"
    older_payload = _bar(bar_id, instrument_id, "2026-11-06", 10.0)
    older_row = {
        "record_type": "bar", "record_id": bar_id, "revision": 1,
        "schema_version": 1, "payload": older_payload,
        "payload_sha256": sha256_json(older_payload),
        "created_at": "2026-11-06T08:00:00+00:00",
    }
    latest_payload = dict(_bar(bar_id, instrument_id, "2026-11-06", 11.0), revision=2)
    latest_row = {
        "record_type": "bar", "record_id": bar_id, "revision": 2,
        "schema_version": 1, "payload": latest_payload,
        "payload_sha256": "0" * 64,
        "created_at": "2026-11-07T08:00:00+00:00",
    }

    class TamperedWindowStore:
        @staticmethod
        def iter_records(record_type, **filters):
            if record_type == "instrument":
                return iter([instrument_row])
            if record_type == "bar":
                return iter([older_row, latest_row])
            return iter([])

    result = build_time_window_summaries(
        TamperedWindowStore(), [], instrument_id=instrument_id,
        anchor_at=anchor, calendar_resolver=None,
    )

    assert result["long_term"]["bar_count"] == 0
    assert result["long_term"]["unknown_reasons"]["ledger_row_invalid:ledger_payload_hash_mismatch"] == 1
