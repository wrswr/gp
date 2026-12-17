"""Scheduled snapshot bridge regression checks using local synthetic artifacts."""
import json
import multiprocessing
import os
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
import runpy

from data_store.eod_snapshot import sha256_json, EODSnapshotError
from research.knowledge_graph.service import KnowledgeGraphResearchService


def _fixture(tmp_path):
    import uuid

    helpers = runpy.run_path(str(Path(__file__).with_name("test_knowledge_graph_t3_instrument_bar_binding.py")))
    service = object.__new__(KnowledgeGraphResearchService)
    service.store = helpers["_BarImportStore"]()
    service._resolve_source_permission = lambda source_id, **kwargs: {
        "source_id": source_id, "license_scope": "internal_research",
    }
    service._persist_raw = lambda *args, **kwargs: "raw/synthetic-bars/row.json"
    profile, row = helpers["_profile_and_row"]()
    profile = replace(profile, date_format="%Y%m%d", field_map={
        **profile.field_map, "code": "ts_code",
    })
    row.pop("code")
    row.update(ts_code="600000.SH", trade_date="20261106",
               source_id=profile.source_id, adjustment_basis="raw")
    # Keep fixture paths short enough for Windows: receipt and lock paths add
    # more than 150 characters below the snapshot directory.
    snapshot_root = tmp_path.parent / uuid.uuid4().hex[:2]
    while snapshot_root.exists():
        snapshot_root = tmp_path.parent / uuid.uuid4().hex[:2]
    snapshot_root.mkdir()
    directory = snapshot_root / "20261106" / ("a" * 64)
    directory.mkdir(parents=True)
    raw = directory / "rows.json"
    raw.write_text(json.dumps([row]), encoding="utf-8")
    manifest = {
        "schema_version": "eod-snapshot-v1", "immutable": True,
        "snapshot_id": "a" * 64, "anchor_date": "20261106",
        "created_at": "2026-11-08T08:00:00+00:00", "status": "ready",
        "batch_cutoff_at": "2026-11-06T08:30:00Z",
        "response_received_at": "2026-11-06T08:29:59Z", "response_cutoff_status": "on_time",
        "calendar_sha256": "b" * 64,
        "input_sha256": sha256_json([row]), "raw_paths": [str(raw)],
        "formal_chain_touched": False,
    }
    path = directory / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return service, profile, row, path, manifest


def _import(service, profile, path):
    return service.import_scheduled_daily_snapshot(
        path, profile=profile, instrument_id="SSE:600000",
        code_map={"600000.SH": "600000"}, license_scope="internal_research",
    )


def test_scheduled_snapshot_import_keeps_exact_artifact_and_instrument_refs(tmp_path):
    service, profile, row, path, manifest = _fixture(tmp_path)
    result = _import(service, profile, path)
    assert result["accepted"] == result["stored"] == 1
    bar = result["bars"][0]
    assert bar["code"] == "600000" and bar["exchange"] == "SSE"
    assert bar["metadata"]["scheduled_snapshot_ref"] == {
        "snapshot_id": manifest["snapshot_id"],
        "input_sha256": manifest["input_sha256"], "created_at": manifest["created_at"],
    }
    assert bar["metadata"]["instrument_ref"]["record_id"] == "SSE:600000"


def test_scheduled_snapshot_tamper_rejected_before_ledger_write(tmp_path):
    service, profile, row, path, manifest = _fixture(tmp_path)
    row["amount"] += 1
    Path(manifest["raw_paths"][0]).write_text(json.dumps([row]), encoding="utf-8")
    try:
        _import(service, profile, path)
    except EODSnapshotError as exc:
        assert "hash mismatch" in str(exc)
    else:
        raise AssertionError("tampered snapshot admitted")
    assert service.store.appended == []


def test_scheduled_snapshot_foreign_field_source_retains_full_denominator(tmp_path):
    service, profile, row, path, manifest = _fixture(tmp_path)
    row["field_sources"] = {"amount": "another-provider"}
    Path(manifest["raw_paths"][0]).write_text(json.dumps([row]), encoding="utf-8")
    manifest["input_sha256"] = sha256_json([row])
    path.write_text(json.dumps(manifest), encoding="utf-8")
    result = _import(service, profile, path)
    assert result["status"] == "pending"
    assert (result["requested"], result["accepted"], result["rejected"]) == (1, 0, 1)
    assert service.store.appended == []


def test_scheduled_snapshot_api_normalizes_exchange_and_provider_suffix(tmp_path):
    from flask import Flask
    from research.knowledge_graph.api import create_blueprint
    service, profile, row, path, manifest = _fixture(tmp_path)
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(service, authorize_request=lambda: True))
    body = {"snapshot_id": manifest["snapshot_id"], "trade_date": "2026-11-06",
            "code": "600000", "exchange": "SSE", "instrument_id": "SSE:600000",
            "source_id": profile.source_id, "license_scope": "internal_research"}
    snapshot_root = path.parent.parent.parent
    with patch("data_store.eod_history_reader._snapshot_root", return_value=snapshot_root):
        response = app.test_client().post("/api/research/knowledge/market/daily-snapshot/import", json=body)
        assert response.status_code == 200, response.get_json()
        assert response.get_json()["stored"] == 1
        body["exchange"] = "invalid"
        response = app.test_client().post("/api/research/knowledge/market/daily-snapshot/import", json=body)
        assert response.status_code == 422


def test_collector_bridge_uses_one_verified_read_and_full_denominator(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    from data_store.eod_snapshot import read_snapshot_rows
    service, profile, row, path, manifest = _fixture(tmp_path)
    missing = {**row, "ts_code": "600001.SH"}
    invalid = {**row, "ts_code": "invalid"}
    rows = [row, missing, invalid]
    Path(manifest["raw_paths"][0]).write_text(json.dumps(rows), encoding="utf-8")
    manifest["input_sha256"] = sha256_json(rows)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with patch("data_store.eod_knowledge_bridge.read_snapshot_rows", wraps=read_snapshot_rows) as reader:
        result = publish_scheduled_snapshot(path, service=service)
        assert reader.call_count == 1, (
            f"bridge_status={result.get('bridge_status')}, "
            f"operation_error={result.get('operation_error_type')}, "
            f"failure_reason={result.get('failure_reason')}, "
            f"receipt={result.get('receipt')}"
        )
    assert result["status"] == "partial"
    assert (result["requested"], result["accepted"], result["rejected"]) == (3, 1, 2)
    assert result["excluded"] == {"scheduled_instrument_identity_missing": 1,
                                  "scheduled_security_or_source_invalid": 1}
    assert result["identity_contract"]["required_instrument_fields"] == [
        "schema_version", "revision", "instrument_id", "code", "exchange", "name",
        "valid_from", "knowledge_at", "knowledge_precision", "state", "source_id",
    ]
    assert sum(result["excluded"].values()) == result["rejected"]


def _instrument_ledger_row(payload, *, created_at="2026-11-07T08:00:00+00:00"):
    return {
        "record_type": "instrument", "record_id": payload["instrument_id"],
        "revision": payload["revision"], "schema_version": payload["schema_version"],
        "payload": payload, "payload_sha256": sha256_json(payload),
        "created_at": created_at,
    }


def test_collector_bridge_rejects_duplicate_verified_instrument_ids_with_denominator(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    original = service.store.instrument_row["payload"]
    duplicate = {**original, "instrument_id": "SSE:600000:second-registration"}
    service.store.instrument_rows.append(_instrument_ledger_row(duplicate))

    result = publish_scheduled_snapshot(path, service=service)

    assert (result["requested"], result["accepted"], result["rejected"]) == (1, 0, 1)
    assert result["excluded"] == {"scheduled_instrument_identity_ambiguous": 1}
    assert result["securities"] == []
    assert sum(result["excluded"].values()) == result["rejected"]


def test_collector_bridge_uses_anchor_visible_revision_not_future_revision(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    current = service.store.instrument_row["payload"]
    future = {
        **current, "revision": 2, "name": "future revision",
        "knowledge_at": "2026-11-09T08:00:00+00:00",
    }
    service.store.instrument_rows.append(_instrument_ledger_row(
        future, created_at="2026-11-09T08:00:00+00:00",
    ))

    result = publish_scheduled_snapshot(path, service=service)

    assert (result["requested"], result["accepted"], result["rejected"]) == (1, 1, 0)
    assert result["securities"][0]["instrument_id"] == current["instrument_id"]
    assert result["identity_catalog"]["records_not_available_as_of"] == 1
    stored_bars = [payload for record_type, payload, _ in service.store.appended
                   if record_type == "bar"]
    assert stored_bars[0]["metadata"]["instrument_ref"]["revision"] == current["revision"]


def test_collector_bridge_future_only_instrument_is_missing_at_historical_anchor(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    future = {
        **service.store.instrument_row["payload"],
        "knowledge_at": "2026-11-09T08:00:00+00:00",
    }
    service.store.instrument_rows = [_instrument_ledger_row(
        future, created_at="2026-11-09T08:00:00+00:00",
    )]

    result = publish_scheduled_snapshot(path, service=service)

    assert (result["requested"], result["accepted"], result["rejected"]) == (1, 0, 1)
    assert result["excluded"] == {"scheduled_instrument_identity_missing": 1}
    assert result["identity_catalog"]["status"] == "not_available_as_of"
    assert sum(result["excluded"].values()) == result["rejected"]


def test_collector_bridge_fails_closed_for_corrupt_anchor_candidate(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    corrupt = dict(service.store.instrument_row)
    corrupt["payload_sha256"] = "0" * 64
    service.store.instrument_rows = [corrupt]

    result = publish_scheduled_snapshot(path, service=service)

    assert (result["requested"], result["accepted"], result["rejected"]) == (1, 0, 1)
    assert result["excluded"] == {"scheduled_instrument_identity_record_invalid": 1}
    assert sum(result["excluded"].values()) == result["rejected"]


def test_collector_bridge_matches_same_code_by_exchange_and_keeps_invalid_row_denominator(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    sse_payload = service.store.instrument_row["payload"]
    szse_payload = {
        **sse_payload, "instrument_id": "SZSE:600000", "exchange": "SZSE",
    }
    service.store.instrument_rows.append(_instrument_ledger_row(szse_payload))
    imported = []

    def import_slice(snapshot, manifest_path, *, profile, instrument_id, code_map, license_scope):
        imported.append((profile.exchange, instrument_id, tuple(sorted(code_map))))
        return {"status": "complete", "accepted": len(snapshot["rows"])}

    service._import_verified_scheduled_snapshot = import_slice
    sse_row = dict(row)
    sse_row["ts_code"] = "600000.SH"
    szse_row = dict(row)
    szse_row["ts_code"] = "600000.SZ"
    invalid_row = dict(row)
    invalid_row["ts_code"] = "600000.BJ"
    rows = [sse_row, szse_row, invalid_row]
    Path(manifest["raw_paths"][0]).write_text(json.dumps(rows), encoding="utf-8")
    manifest["input_sha256"] = sha256_json(rows)
    path.write_text(json.dumps(manifest), encoding="utf-8")

    result = publish_scheduled_snapshot(path, service=service)

    assert (result["requested"], result["accepted"], result["rejected"]) == (3, 2, 1)
    assert result["excluded"] == {"scheduled_security_or_source_invalid": 1}
    assert imported == [
        ("SSE", "SSE:600000", ("600000.SH",)),
        ("SZSE", "SZSE:600000", ("600000.SZ",)),
    ]
    assert sum(result["excluded"].values()) == result["rejected"]


def test_collector_bridge_records_archive_failure_without_accepting_bar(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    service._persist_raw = lambda *args, **kwargs: (_ for _ in ()).throw(OSError("fixture disk failure"))
    result = publish_scheduled_snapshot(path, service=service)
    assert (result["requested"], result["accepted"], result["rejected"]) == (1, 0, 1)
    assert result["excluded"] == {"raw_market_archive_failed": 1}
    assert service.store.appended == []


def test_scheduler_publishes_only_ready_artifact_and_preserves_collector_success(tmp_path):
    import scripts.eod_collector_scheduler as scheduler
    from contextlib import ExitStack
    manifest_path = tmp_path / "manifest.json"
    ready_manifest = {
        "schema_version": "eod-snapshot-v1", "immutable": True,
        "snapshot_id": "a" * 64, "anchor_date": "20261106",
        "created_at": "2026-11-08T08:00:00+00:00", "status": "ready",
        "calendar_sha256": "b" * 64, "input_sha256": "c" * 64,
        "raw_paths": [], "formal_chain_touched": False,
        "batch_cutoff_at": "2026-11-06T08:30:00Z",
        "response_received_at": "2026-11-06T08:29:59Z", "response_cutoff_status": "on_time",
    }
    manifest_path.write_text(json.dumps(ready_manifest), encoding="utf-8")
    base = {"status": "ready", "manifest": ready_manifest,
            "request_record": {"finished_at": "2026-11-06T08:29:59Z"},
            "manifest_path": str(manifest_path)}
    with ExitStack() as stack:
        stack.enter_context(patch.object(scheduler, "_enabled", return_value=True))
        stack.enter_context(patch.object(scheduler, "resolve_expected_roster", return_value=([{"ts_code":"600000.SH"}], {})))
        stack.enter_context(patch.object(scheduler, "collector_preflight", return_value=[]))
        for name in ("_collect_full_market_daily", "_collect_eod_turnover_rate",
                     "_collect_stock_news", "_collect_unlock_schedule_eod", "_with_label_maturity"):
            stack.enter_context(patch.object(scheduler, name, side_effect=(
                (lambda day, result: result) if name == "_with_label_maturity" else (lambda *a, **kw: {})
            )))
        stack.enter_context(patch.object(scheduler, "record_forward_ledger_from_eod_result", return_value={}))
        collect = stack.enter_context(patch.object(scheduler, "collect_eod_snapshot", return_value=dict(base)))
        publish = stack.enter_context(patch("data_store.eod_knowledge_bridge.publish_to_shared_knowledge_graph", return_value={"status":"complete","accepted":1}))
        result = scheduler.run_once("20261106")
        publish.assert_called_once_with(base["manifest_path"])
        assert result["knowledge_graph"]["accepted"] == 1
        publish.reset_mock()
        partial_manifest = {**ready_manifest, "status": "partial"}
        manifest_path.write_text(json.dumps(partial_manifest), encoding="utf-8")
        collect.return_value = {**base, "status":"partial", "manifest":partial_manifest}
        result = scheduler.run_once("20261106")
        publish.assert_not_called()
        assert result["knowledge_graph"]["status"] == "not_attempted"
        assert result["knowledge_graph"]["receipt"]["persisted"] is True
        assert json.loads(manifest_path.read_text(encoding="utf-8"))["status"] == "partial"
        manifest_path.write_text(json.dumps(ready_manifest), encoding="utf-8")
        collect.return_value = dict(base)
        publish.side_effect = OSError("fixture write failed")
        result = scheduler.run_once("20261106")
        assert result["status"] == "ready"
        assert result["knowledge_graph"] == {"status":"failed","error_type":"OSError"}


def test_collector_bridge_real_sqlite_ledger_replay_is_idempotent(tmp_path):
    from datetime import datetime, timedelta, timezone
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    from research.knowledge_graph.store import KnowledgeGraphStore
    fixture_service, profile, row, path, manifest = _fixture(tmp_path)
    store = KnowledgeGraphStore(tmp_path / "kg", allowed_root=tmp_path)
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    published = (now - timedelta(days=1)).isoformat()
    for source_id, dataset in [("synthetic-catalog", "instrument_master"), (profile.source_id, "daily_ohlcv")]:
        source = {"schema_version":1, "revision":1, "doc_id":source_id + "-rights",
                  "source_id":source_id, "content_sha256":"a" * 64,
                  "published_at":published, "first_seen_at":published,
                  "time_precision":"instant", "capture_status":"captured",
                  "license_scope":"internal_research"}
        store.append("source_document", source, pit_anchor_at=now.isoformat())
        receipt = service.review_source_permission(
            source["doc_id"], dataset=dataset, approved_for_research=True,
            reviewer_ref="synthetic-fixture", reason="local regression fixture",
            evidence_sha256=source["content_sha256"],
        )
        assert receipt["status"] == "appended", receipt
    store.append("instrument", fixture_service.store.instrument_row["payload"], pit_anchor_at=now.isoformat())
    manifest["created_at"] = (now + timedelta(seconds=5)).isoformat()
    path.write_text(json.dumps(manifest), encoding="utf-8")
    first = publish_scheduled_snapshot(path, service=service)
    second = publish_scheduled_snapshot(path, service=service)
    assert first["accepted"] == second["accepted"] == 1, (first, second)
    assert store.count("bar") == 1
    stored = list(store.iter_records("bar"))[0]
    assert stored["payload"]["metadata"]["scheduled_snapshot_ref"]["snapshot_id"] == manifest["snapshot_id"]


def _bridge_service_with_import(service, imported):
    def import_slice(snapshot, manifest_path, *, profile, instrument_id, code_map, license_scope):
        imported.append((snapshot, profile, instrument_id, code_map, license_scope))
        return {"status": "complete", "accepted": len(snapshot["rows"])}
    service._import_verified_scheduled_snapshot = import_slice
    return service


def _receipt_jsons(path):
    import hashlib
    import json
    snapshot_id = json.loads(path.read_text(encoding="utf-8"))["snapshot_id"]
    key_dir = hashlib.sha256(snapshot_id.encode("utf-8")).hexdigest()
    root = path.parent / ".knowledge_graph_bridge_receipts" / key_dir
    return sorted(root.glob("*.json")), root


def test_collector_bridge_writes_immutable_receipt_with_reconciled_denominator(tmp_path):
    import hashlib
    import json
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    imported = []
    _bridge_service_with_import(service, imported)
    manifest_before = hashlib.sha256(path.read_bytes()).hexdigest()

    result = publish_scheduled_snapshot(path, service=service)

    assert result["bridge_status"] == "imported"
    assert result["receipt"]["persisted"] is True
    assert result["requested"] == result["accepted"] + result["rejected"]
    assert result["rejected"] == sum(result["excluded"].values())
    assert result["receipt"]["path"].endswith(".json")
    receipt_path = path.parent / result["receipt"]["path"]
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["bridge_status"] == "imported"
    assert receipt["manifest_sha256"] == manifest_before
    assert receipt["input_sha256"] == manifest["input_sha256"]
    assert receipt["policy_version"]
    assert receipt["policy_sha256"]
    stored_receipt_sha256 = receipt.pop("receipt_sha256")
    assert stored_receipt_sha256 == hashlib.sha256(
        json.dumps(receipt, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert receipt["denominator"] == {
        "requested": 1, "accepted": 1, "rejected": 0,
        "excluded_count": 0, "excluded_reasons": {}, "reconciled": True,
    }
    assert hashlib.sha256(path.read_bytes()).hexdigest() == manifest_before
    assert len(imported) == 1


def test_collector_bridge_source_rights_refusal_is_blocked_and_preserved(tmp_path):
    import json
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    service._import_verified_scheduled_snapshot = lambda *args, **kwargs: {
        "status": "pending", "accepted": 0,
        "reason": "source_permission_pending",
        "excluded": {"source_permission_pending": 1},
    }

    result = publish_scheduled_snapshot(path, service=service)

    assert result["bridge_status"] == "blocked"
    assert (result["requested"], result["accepted"], result["rejected"]) == (1, 0, 1)
    assert result["excluded"] == {"source_permission_pending": 1}
    receipt = json.loads((path.parent / result["receipt"]["path"]).read_text(encoding="utf-8"))
    assert receipt["result"]["excluded"] == {"source_permission_pending": 1}
    assert receipt["denominator"]["reconciled"] is True


def test_collector_bridge_invalid_security_row_is_rejected_with_full_denominator(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    invalid_row = {**row, "ts_code": "not-a-security"}
    Path(manifest["raw_paths"][0]).write_text(json.dumps([invalid_row]), encoding="utf-8")
    manifest["input_sha256"] = sha256_json([invalid_row])
    path.write_text(json.dumps(manifest), encoding="utf-8")

    result = publish_scheduled_snapshot(path, service=service)

    assert result["bridge_status"] == "rejected"
    assert (result["requested"], result["accepted"], result["rejected"]) == (1, 0, 1)
    assert result["excluded"] == {"scheduled_security_or_source_invalid": 1}
    assert result["receipt"]["persisted"] is True


def test_collector_bridge_same_input_retry_adds_receipt_without_reimport(tmp_path):
    import json
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    imported = []
    _bridge_service_with_import(service, imported)

    first = publish_scheduled_snapshot(path, service=service)
    second = publish_scheduled_snapshot(path, service=service)

    assert len(imported) == 1
    assert first["accepted"] == second["accepted"] == 1
    assert first["receipt"]["path"] != second["receipt"]["path"]
    assert second["idempotent_replay"] is True
    receipts, _ = _receipt_jsons(path)
    assert len(receipts) == 2
    assert all(json.loads(item.read_text(encoding="utf-8"))["snapshot_id"] == manifest["snapshot_id"]
               for item in receipts)


def test_collector_bridge_changed_input_hash_creates_new_import_attempt(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    imported = []
    _bridge_service_with_import(service, imported)
    first = publish_scheduled_snapshot(path, service=service)
    changed_rows = [{**row, "close": row["close"] + 0.01}]
    Path(manifest["raw_paths"][0]).write_text(json.dumps(changed_rows), encoding="utf-8")
    manifest["input_sha256"] = sha256_json(changed_rows)
    path.write_text(json.dumps(manifest), encoding="utf-8")

    second = publish_scheduled_snapshot(path, service=service)

    assert len(imported) == 2
    assert second["idempotent_replay"] is False
    assert first["receipt"]["path"] != second["receipt"]["path"]


def test_collector_bridge_changed_policy_creates_new_attempt(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    imported = []
    _bridge_service_with_import(service, imported)
    first = publish_scheduled_snapshot(path, service=service)
    with patch("data_store.eod_knowledge_bridge._BRIDGE_POLICY_VERSION", "eod-knowledge-bridge-policy-test-next"):
        second = publish_scheduled_snapshot(path, service=service)

    assert len(imported) == 2
    assert second["idempotent_replay"] is False
    assert first["receipt"]["path"] != second["receipt"]["path"]


def test_collector_bridge_receipt_write_failure_is_explicit(tmp_path):
    from data_store.eod_knowledge_bridge import publish_scheduled_snapshot
    service, profile, row, path, manifest = _fixture(tmp_path)
    imported = []
    _bridge_service_with_import(service, imported)
    with patch("data_store.eod_knowledge_bridge._persist_terminal_receipt",
               side_effect=OSError("synthetic receipt disk failure")):
        result = publish_scheduled_snapshot(path, service=service)

    assert result["accepted"] == 1
    assert result["status"] == "failed"
    assert result["import_status"] == "complete"
    assert result["bridge_status"] == "failed"
    assert result["receipt"] == {"persisted": False, "error_type": "OSError"}
    assert result["receipt_error_type"] == "OSError"


def test_collector_bridge_not_attempted_path_writes_separate_receipt(tmp_path):
    import json
    from data_store.eod_knowledge_bridge import record_scheduled_snapshot_not_attempted
    service, profile, row, path, manifest = _fixture(tmp_path)
    manifest["status"] = "partial"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    manifest_before = path.read_bytes()

    result = record_scheduled_snapshot_not_attempted(path, reason="snapshot_not_ready")

    assert result["status"] == "not_attempted"
    assert result["bridge_status"] == "not_attempted"
    assert result["receipt"]["persisted"] is True
    receipt = json.loads((path.parent / result["receipt"]["path"]).read_text(encoding="utf-8"))
    assert receipt["bridge_status"] == "not_attempted"
    assert receipt["result"]["reason"] == "snapshot_not_ready"
    assert receipt["denominator"]["requested"] is None
    assert path.read_bytes() == manifest_before


def test_not_attempted_receipt_does_not_block_later_ready_import(tmp_path):
    import json
    from data_store.eod_knowledge_bridge import (
        publish_scheduled_snapshot, record_scheduled_snapshot_not_attempted,
    )
    service, profile, row, path, manifest = _fixture(tmp_path)
    imported = []
    _bridge_service_with_import(service, imported)

    manifest["status"] = "partial"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    skipped = record_scheduled_snapshot_not_attempted(path, reason="snapshot_not_ready")
    manifest["status"] = "ready"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    published = publish_scheduled_snapshot(path, service=service)

    assert skipped["bridge_status"] == "not_attempted"
    assert published["bridge_status"] == "imported"
    assert published["idempotent_replay"] is False
    assert len(imported) == 1


def _hold_bridge_attempt_lock(lock_path, ready, release):
    from data_store.eod_knowledge_bridge import _attempt_lock
    with _attempt_lock(Path(lock_path), key="concurrency-fixture", attempt_id="holder"):
        ready.set()
        if not release.wait(60):
            os._exit(24)


def _crash_while_holding_bridge_lock(lock_path, ready):
    from data_store.eod_knowledge_bridge import _attempt_lock
    with _attempt_lock(Path(lock_path), key="crash-fixture", attempt_id="crashed-owner"):
        ready.set()
        os._exit(23)


def test_bridge_attempt_lock_blocks_concurrent_process_then_releases(tmp_path):
    from data_store.eod_knowledge_bridge import _attempt_lock, _read_lock_owner
    lock_path = tmp_path / ".bridge-attempt.lock"
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    worker = context.Process(target=_hold_bridge_attempt_lock,
                             args=(str(lock_path), ready, release))
    worker.start()
    try:
        if not ready.wait(10):
            raise AssertionError("lock holder did not acquire within timeout")
        owner = _read_lock_owner(lock_path)
        assert owner is not None, "owner metadata must be readable while the lock is held"
        assert owner["attempt_id"] == "holder"
        assert owner["pid"] == worker.pid
        assert owner["host"]
        try:
            with _attempt_lock(lock_path, key="concurrency-fixture", attempt_id="contender"):
                raise AssertionError("contender acquired an already held lock")
        except FileExistsError:
            pass
    finally:
        release.set()
        worker.join(10)
        if worker.is_alive():
            worker.terminate()
            worker.join(5)
    assert worker.exitcode == 0
    assert lock_path.exists(), "the lock file remains persistent after release"
    with _attempt_lock(lock_path, key="concurrency-fixture", attempt_id="after-release") as owner:
        assert owner["attempt_id"] == "after-release"


def test_bridge_attempt_lock_is_reacquirable_after_owner_process_crashes(tmp_path):
    from data_store.eod_knowledge_bridge import _attempt_lock, _read_lock_owner
    lock_path = tmp_path / ".bridge-attempt.lock"
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    worker = context.Process(target=_crash_while_holding_bridge_lock,
                             args=(str(lock_path), ready))
    worker.start()
    assert ready.wait(10), "crashing owner did not acquire the lock"
    worker.join(10)
    assert worker.exitcode == 23
    assert lock_path.exists(), "lock file is persistent and should not be deleted"
    crashed_owner = _read_lock_owner(lock_path)
    assert crashed_owner["attempt_id"] == "crashed-owner"
    with _attempt_lock(lock_path, key="crash-fixture", attempt_id="recovered-owner") as owner:
        assert owner["attempt_id"] == "recovered-owner"
    assert _read_lock_owner(lock_path)["attempt_id"] == "recovered-owner"


