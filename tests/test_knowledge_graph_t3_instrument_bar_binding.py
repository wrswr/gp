"""Pending T3 checks for PIT-backed security identity on daily bars."""

from datetime import datetime, timedelta, timezone

from research.knowledge_graph.contracts import pit_availability, sha256_json, validate_record
from research.knowledge_graph.permissions import resolve_source_permission
from research.knowledge_graph.service import (
    KnowledgeGraphResearchService,
    _instrument_matches_bar,
)
from research.knowledge_graph.source_adapter import OHLCVProfile
from research.knowledge_graph.store import KnowledgeGraphStore


def _instrument(**updates):
    record = {
        "instrument_id": "SSE:600000",
        "code": "600000",
        "exchange": "SSE",
        "valid_from": "2020-01-01",
        "knowledge_at": "2020-01-01T00:00:00+08:00",
        "knowledge_precision": "instant",
        "listing_date": "2000-01-01",
        "state": "active",
    }
    record.update(updates)
    return record


def _bar(**updates):
    record = {
        "code": "600000",
        "exchange": "SSE",
        "trade_date": "2026-11-06",
        "metadata": {"instrument_id": "SSE:600000"},
    }
    record.update(updates)
    return record


def test_t3_bar_requires_matching_stable_id_code_exchange_and_valid_date():
    assert _instrument_matches_bar(_instrument(), _bar()) == (True, "bound")
    assert _instrument_matches_bar(_instrument(code="600001"), _bar())[0] is False
    assert _instrument_matches_bar(_instrument(exchange="SZSE"), _bar())[0] is False
    assert _instrument_matches_bar(_instrument(instrument_id="SSE:600001"), _bar())[0] is False


def test_t3_bar_binding_uses_half_open_validity_interval():
    assert _instrument_matches_bar(
        _instrument(valid_from="2026-11-06", valid_to="2026-11-07"), _bar()
    ) == (True, "bound")
    assert _instrument_matches_bar(
        _instrument(valid_from="2026-11-07"), _bar()
    ) == (False, "bar_outside_instrument_validity")
    assert _instrument_matches_bar(
        _instrument(valid_to="2026-11-06"), _bar()
    ) == (False, "bar_outside_instrument_validity")


def test_t3_bar_binding_respects_listing_and_delisting_dates():
    assert _instrument_matches_bar(
        _instrument(listing_date="2026-11-07"), _bar()
    ) == (False, "bar_precedes_instrument_listing")
    assert _instrument_matches_bar(
        _instrument(delisting_date="2026-11-05"), _bar()
    ) == (False, "bar_follows_instrument_delisting")


def test_t3_bar_binding_rejects_malformed_or_missing_identity_dates():
    assert _instrument_matches_bar(
        _instrument(valid_from=None), _bar()
    ) == (False, "bar_instrument_validity_invalid")
    assert _instrument_matches_bar(
        _instrument(), _bar(trade_date="not-a-date")
    ) == (False, "bar_instrument_validity_invalid")
    assert _instrument_matches_bar(
        _instrument(), _bar(metadata=[])
    ) == (False, "bar_instrument_id_mismatch")


def test_t3_instrument_date_validity_is_independent_of_knowledge_clock_precision():
    payload = _instrument_payload()
    assert validate_record("instrument", payload) == payload
    available, reason = pit_availability(
        "instrument", payload, "2026-11-08T08:00:00+00:00",
    )

    assert (available, reason) == (True, "available")


def test_t3_instrument_master_permission_can_be_reviewed_and_resolved_asof(tmp_path):
    store = KnowledgeGraphStore(tmp_path, allowed_root=tmp_path.parent)
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    published_at = (now - timedelta(days=1)).isoformat()
    source = {
        "schema_version": 1, "revision": 1, "doc_id": "instrument-master-rights",
        "source_id": "synthetic-catalog", "content_sha256": "a" * 64,
        "published_at": published_at, "first_seen_at": published_at,
        "time_precision": "instant", "capture_status": "captured",
        "license_scope": "internal_research",
    }
    store.append("source_document", source, pit_anchor_at=now.isoformat())

    review = service.review_source_permission(
        source["doc_id"], dataset="instrument_master", approved_for_research=True,
        reviewer_ref="fixture-reviewer", reason="isolated test fixture",
        evidence_sha256=source["content_sha256"],
    )
    permission = resolve_source_permission(
        store, source["source_id"], dataset="instrument_master",
        as_of=(now + timedelta(seconds=1)).isoformat(),
    )
    assert review["status"] == "appended"
    assert permission is not None
    assert permission["dataset"] == "instrument_master"
    assert permission["license_scope"] == "internal_research"


def _instrument_payload():
    return {
        "schema_version": 1, "revision": 1,
        "instrument_id": "SSE:600000", "code": "600000", "exchange": "SSE",
        "name": "synthetic", "valid_from": "2020-01-01",
        "knowledge_at": "2020-01-01T00:00:00+08:00", "knowledge_precision": "instant",
        "state": "active", "source_id": "synthetic-catalog",
        "listing_date": "2000-01-01",
    }


class _BarImportStore:
    def __init__(self):
        payload = _instrument_payload()
        self.instrument_row = {
            "record_type": "instrument", "record_id": payload["instrument_id"],
            "revision": payload["revision"], "schema_version": payload["schema_version"],
            "payload": payload, "payload_sha256": sha256_json(payload),
            "created_at": "2026-11-07T08:00:00+00:00",
        }
        self.instrument_rows = [self.instrument_row]
        self.appended = []

    def get_record(self, record_type, record_id, revision=None):
        if record_type == "instrument" and record_id == "SSE:600000":
            return self.instrument_row
        return None

    def append(self, record_type, payload, *, pit_anchor_at=None):
        self.appended.append((record_type, payload, pit_anchor_at))
        return {"record_type": record_type, "payload": payload}

    def iter_records(self, record_type, record_id=None):
        rows = self.instrument_rows if record_type == "instrument" else []
        if record_id is not None:
            rows = [row for row in rows if row["record_id"] == record_id]
        return iter(rows)


def _profile_and_row(code="600000"):
    profile = OHLCVProfile(
        source_id="synthetic-bars", exchange="SSE",
        field_map={
            "code": "code", "trade_date": "trade_date", "open": "open",
            "high": "high", "low": "low", "close": "close",
            "volume": "volume", "amount": "amount",
        },
        date_format="%Y-%m-%d", volume_unit="shares", amount_unit="CNY",
        price_basis="raw", adjustment_version="none", volume_scale_to_shares=1,
        amount_scale_to_cny=1, traded_only_feed=True,
    )
    row = {
        "code": code, "trade_date": "2026-11-06", "open": 10,
        "high": 10.5, "low": 9.5, "close": 10,
        "volume": 1000, "amount": 10000,
    }
    return profile, row


def test_t3_daily_bar_import_records_independent_instrument_ledger_reference():
    service = object.__new__(KnowledgeGraphResearchService)
    service.store = _BarImportStore()
    service._resolve_source_permission = lambda source_id, **kwargs: {
        "source_id": source_id, "license_scope": "internal_research",
    }
    service._persist_raw = lambda *args, **kwargs: "raw/synthetic-bars/row.json"
    profile, row = _profile_and_row()

    result = service.import_daily_bars(
        [row], profile=profile, collected_at="2026-11-08T08:00:00+00:00",
        instrument_id="SSE:600000", code_map={"600000": "600000"},
        license_scope="internal_research",
    )

    assert result["identity_binding"] == {
        "requested": 1, "accepted": 1, "rejected": 0, "not_evaluated": 0,
        "excluded": {}, "instrument_refs": [{
            "record_type": "instrument", "record_id": "SSE:600000",
            "revision": 1, "payload_sha256": service.store.instrument_row["payload_sha256"],
        }],
    }
    assert result["accepted"] == result["stored"] == 1
    assert result["bars"][0]["metadata"]["instrument_ref"] == result["identity_binding"]["instrument_refs"][0]


def test_t3_daily_bar_import_rejects_code_to_instrument_mismatch_without_writing():
    service = object.__new__(KnowledgeGraphResearchService)
    service.store = _BarImportStore()
    service._resolve_source_permission = lambda source_id, **kwargs: {
        "source_id": source_id, "license_scope": "internal_research",
    }
    service._persist_raw = lambda *args, **kwargs: "raw/synthetic-bars/row.json"
    profile, row = _profile_and_row(code="600001")

    result = service.import_daily_bars(
        [row], profile=profile, collected_at="2026-11-08T08:00:00+00:00",
        instrument_id="SSE:600000", code_map={"600001": "600001"},
        license_scope="internal_research",
    )

    assert result["identity_binding"]["rejected"] == 1
    assert result["identity_binding"]["excluded"] == {"bar_instrument_code_mismatch": 1}
    assert result["accepted"] == result["stored"] == 0
    assert service.store.appended == []


def test_t3_daily_bar_import_resolves_historical_code_by_effective_catalog_revision():
    service = object.__new__(KnowledgeGraphResearchService)
    service.store = _BarImportStore()
    old_payload = dict(
        _instrument_payload(), code="600000", valid_from="2000-01-01",
        valid_to="2023-05-01",
    )
    new_payload = dict(
        _instrument_payload(), revision=2, code="600999",
        valid_from="2023-05-01",
    )
    service.store.instrument_rows = [
        {"record_type": "instrument", "record_id": "SSE:600000", "revision": 1,
         "schema_version": 1, "payload": old_payload, "payload_sha256": sha256_json(old_payload),
         "created_at": "2020-01-01T00:00:00+00:00"},
        {"record_type": "instrument", "record_id": "SSE:600000", "revision": 2,
         "schema_version": 1, "payload": new_payload, "payload_sha256": sha256_json(new_payload),
         "created_at": "2023-05-01T00:00:00+00:00"},
    ]
    service._resolve_source_permission = lambda source_id, **kwargs: {
        "source_id": source_id, "license_scope": "internal_research",
    }
    service._persist_raw = lambda *args, **kwargs: "raw/synthetic-bars/row.json"
    profile, row = _profile_and_row(code="600000")
    row["trade_date"] = "2022-12-30"

    result = service.import_daily_bars(
        [row], profile=profile, collected_at="2026-11-08T08:00:00+00:00",
        instrument_id="SSE:600000", code_map={"600000": "600000"},
        license_scope="internal_research",
    )

    assert result["identity_binding"]["accepted"] == 1
    assert result["identity_binding"]["instrument_refs"] == [{
        "record_type": "instrument", "record_id": "SSE:600000", "revision": 1,
        "payload_sha256": sha256_json(old_payload),
    }]
    assert result["stored"] == 1


def test_t3_daily_bar_import_missing_catalog_is_unavailable_and_keeps_denominator():
    service = object.__new__(KnowledgeGraphResearchService)
    service.store = _BarImportStore()
    service.store.instrument_rows = []
    service._resolve_source_permission = lambda source_id, **kwargs: {
        "source_id": source_id, "license_scope": "internal_research",
    }
    service._persist_raw = lambda *args, **kwargs: "raw/synthetic-bars/row.json"
    profile, row = _profile_and_row()

    result = service.import_daily_bars(
        [row], profile=profile, collected_at="2026-11-08T08:00:00+00:00",
        instrument_id="SSE:600000", code_map={"600000": "600000"},
        license_scope="internal_research",
    )

    assert result["status"] == "unavailable"
    assert result["requested"] == result["rejected"] == 1
    assert result["identity_binding"]["requested"] == 1
    assert result["identity_binding"]["excluded"] == {"instrument_catalog_record_missing": 1}
    assert service.store.appended == []


def test_t3_daily_bar_import_requires_instrument_master_rights_before_write():
    service = object.__new__(KnowledgeGraphResearchService)
    service.store = _BarImportStore()
    service._resolve_source_permission = lambda source_id, **kwargs: (
        {"source_id": source_id, "license_scope": "internal_research"}
        if kwargs.get("dataset") == "daily_ohlcv" else None
    )
    service._persist_raw = lambda *args, **kwargs: "raw/synthetic-bars/row.json"
    profile, row = _profile_and_row()

    result = service.import_daily_bars(
        [row], profile=profile, collected_at="2026-11-08T08:00:00+00:00",
        instrument_id="SSE:600000", code_map={"600000": "600000"},
        license_scope="internal_research",
    )

    assert result["identity_binding"]["rejected"] == 1
    assert result["identity_binding"]["excluded"] == {"instrument_catalog_source_rights_not_reviewed": 1}
    assert result["stored"] == 0
    assert service.store.appended == []


class _InputRefStore(_BarImportStore):
    def __init__(self, bar_payload):
        super().__init__()
        self.bar_row = {
            "record_type": "bar", "record_id": bar_payload["bar_id"],
            "revision": bar_payload["revision"], "schema_version": bar_payload["schema_version"],
            "payload": bar_payload, "payload_sha256": sha256_json(bar_payload),
            "created_at": "2026-11-07T08:00:00+00:00",
        }

    def get_record(self, record_type, record_id, revision=None):
        if record_type == "instrument" and record_id == "SSE:600000":
            return self.instrument_row
        if record_type == "bar" and record_id == "bar:600000:2026-11-06":
            return self.bar_row
        return None

    def iter_records(self, record_type, record_id=None):
        rows = [self.instrument_row] if record_type == "instrument" else [self.bar_row]
        if record_id is not None:
            rows = [row for row in rows if row["record_id"] == record_id]
        return iter(rows)


def test_t3_snapshot_input_requires_pit_instrument_reference_matching_bar_code_and_exchange():
    instrument = _instrument_payload()
    instrument_ref = {
        "record_type": "instrument", "record_id": instrument["instrument_id"],
        "revision": 1, "payload_sha256": sha256_json(instrument),
    }
    bar = {
        "schema_version": 1, "revision": 1, "bar_id": "bar:600000:2026-11-06",
        "code": "600000", "exchange": "SSE", "trade_date": "2026-11-06",
        "frequency": "1d", "open": 10.0, "high": 10.5, "low": 9.5, "close": 10.0,
        "volume": 1000.0, "amount": 10000.0, "trade_status": "traded",
        "source_id": "synthetic-bars", "collected_at": "2026-11-06T16:00:00+08:00",
        "price_basis": "raw", "adjustment_version": "none", "quality_status": "valid",
        "row_sha256": "b" * 64,
        "metadata": {
            "instrument_id": "SSE:600000", "instrument_ref": instrument_ref,
            "instrument_source_permission_ref": {
                "source_id": "synthetic-catalog", "license_scope": "internal_research",
            },
        },
    }
    service = object.__new__(KnowledgeGraphResearchService)
    service.store = _InputRefStore(bar)
    service._resolve_source_permission = lambda source_id, **kwargs: {
        "source_id": source_id, "license_scope": "internal_research",
    }
    service.store.instrument_row["created_at"] = "2026-11-06T08:00:00+00:00"
    service.store.bar_row["created_at"] = "2026-11-06T08:00:00+00:00"
    bar_row = service.store.bar_row
    refs = [
        instrument_ref,
        {"record_type": "bar", "record_id": bar["bar_id"], "revision": 1,
         "payload_sha256": bar_row["payload_sha256"]},
    ]

    available, reasons = service._validate_input_refs(
        refs, "2026-11-08T08:00:00+00:00", "SSE:600000",
    )

    assert available is True
    assert reasons == []

    wrong_code = dict(bar, code="600001")
    wrong_code["row_sha256"] = "c" * 64
    service.store = _InputRefStore(wrong_code)
    service.store.instrument_row["created_at"] = "2026-11-06T07:00:00+00:00"
    refs[1] = {
        "record_type": "bar", "record_id": wrong_code["bar_id"], "revision": 1,
        "payload_sha256": service.store.bar_row["payload_sha256"],
    }

    available, reasons = service._validate_input_refs(
        refs, "2026-11-08T08:00:00+00:00", "SSE:600000",
    )

    assert available is False
    assert "input_bar_security_identity_unproven:bar_instrument_code_mismatch" in reasons
