from __future__ import annotations

from data_store.eod_collector import collect_eod_snapshot
from data_store.eod_snapshot import sha256_json
from webui.services import capture_kline_service as capture_module
from webui.services.capture_kline_service import StockKlineService
from webui.services.review_orchestration_service import ReviewOrchestrationService
import datetime as dt


def test_capture_service_uses_daily_snapshot_before_provider(monkeypatch, tmp_path):
    root = tmp_path / "snapshots"
    collect_eod_snapshot(
        anchor_date="2026-11-10",
        batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=[{
            "ts_code": "600460.SH", "status": "active",
            "status_available_at": "2026-11-10T07:00:00Z",
        }],
        fetch_daily=lambda day: [{
            "ts_code": "600460.SH", "trade_date": day,
            "open": 10, "high": 11, "low": 9, "close": 10.5,
            "vol": 100, "amount": 1050, "source_id": "sina",
            "provider_received_at": "2026-11-10T08:45:00+00:00",
            "adjustment_basis": "raw",
            "adjustment_contract": {
                "adjustment_mode": "raw", "basis_reference": "unadjusted",
                "basis_reference_status": "known",
            },
        }],
        output_root=root,
        source_id="synthetic",
        source_contract_id="synthetic-daily-v1",
        source_revision="test-1",
        adjustment_version="raw",
        code_version="test",
        permission_status="verified",
    )
    monkeypatch.setenv("EOD_OUTPUT_ROOT", str(root))
    service = StockKlineService(tmp_path / "legacy")
    monkeypatch.setattr(
        service, "_fetch_sina_kline_cached",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("provider must not run")),
    )
    payload, error = service.get_payload("600460", period="daily", purpose="historical_research")
    assert error is None
    assert payload is not None
    assert payload["source"] == "eod_snapshot"
    assert payload["records"][0]["close"] == 10.5
    assert payload["input_contract"]["source"] == "eod_snapshot"
    assert payload["received_at"] == "2026-11-10T08:45:00+00:00"
    assert payload["data_received_at"] == payload["received_at"]
    assert payload["price_adjustment"] == "raw"
    evidence_ref = payload["input_contract"]["price_adjustment_evidence_ref"]
    assert payload["input_contract"]["price_adjustment_evidence"] == "unadjusted"
    assert evidence_ref["status"] == "verified"
    assert evidence_ref["rows"][0]["snapshot_id"] == payload["source_snapshot_ids"][0]
    assert len(evidence_ref["rows"][0]["manifest_input_sha256"]) == 64
    review_input_ref = ReviewOrchestrationService._contract_summary(payload["input_contract"])
    assert review_input_ref["price_adjustment_evidence_ref"] == evidence_ref


def test_current_review_uses_ready_daily_snapshot_without_online_fallback(monkeypatch, tmp_path):
    latest_session = dt.date.today() - dt.timedelta(days=1)
    qfq_reference = f"front_adjusted_as_of_{latest_session.isoformat()}"
    records = []
    for offset in range(29, -1, -1):
        day = latest_session - dt.timedelta(days=offset)
        close = 10.0 + (29 - offset) * 0.01
        records.append({
            "date": day.isoformat(), "open": close, "high": close + 0.1,
            "low": close - 0.1, "close": close, "volume": 100.0,
            "amount": 1000.0, "pct_chg": 0.1,
            "received_at": "2026-11-17T05:00:00+08:00",
        })
    evidence_rows = [{
        "trade_date": row["date"], "code": "600460", "manifest_row_index": index - 1,
        "snapshot_id": f"snapshot-{index}",
        "manifest_input_sha256": f"{index:064x}",
        "manifest_created_at": "2026-11-17T05:00:00+00:00",
        "manifest_source_id": "sina", "manifest_source_contract_id": "sina-eod-v1",
        "manifest_adjustment_version": "qfq", "source_id": "sina",
        "row_adjustment_basis": "qfq",
        "adjustment_contract": {
            "adjustment_mode": "qfq", "basis_reference_status": "known",
            "basis_reference": qfq_reference,
        },
    } for index, row in enumerate(records, start=1)]
    evidence_payload = {
        "schema_version": "eod-adjustment-evidence-v1", "status": "verified",
        "price_adjustment": "qfq", "basis_reference": qfq_reference, "rows": evidence_rows,
    }
    evidence_ref = {**evidence_payload, "evidence_sha256": sha256_json(evidence_payload)}
    monkeypatch.setattr("data_store.official_calendar.calendar_rows", lambda *_: (
        [(latest_session.strftime("%Y%m%d"), 1)], {},
    ))
    monkeypatch.setattr(capture_module, "read_scheduled_daily_history", lambda *args, **kwargs: {
        "records": records, "source": "eod_snapshot", "source_id": "eod_snapshot",
        "snapshot_ids": ["snapshot-1"], "manifest_count": 30,
        "manifest_statuses": ["ready"], "formal_usable_for_prediction": True,
        "provenance_status": "daily_snapshot_ready", "data_as_of": latest_session.isoformat(),
        "adjustment_mode": "qfq", "adjustment_mode_verified": True,
        "adjustment_contract": {
            "adjustment_mode": "qfq", "basis_reference_status": "known",
            "basis_reference": qfq_reference,
        }, "adjustment_evidence_ref": evidence_ref,
        "invalid_rows": 0, "read_only": True,
    })
    service = StockKlineService(tmp_path / "legacy")
    monkeypatch.setattr(service, "_fetch_sina_kline_cached", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("online provider must not run")))
    payload, error = service.get_payload("600460", period="daily", purpose="current_review")
    assert error is None
    assert payload is not None
    assert payload["source"] == "eod_snapshot"
    assert payload["available"] is True
    assert payload["range_coverage"]["complete"] is True
    assert payload["records"][-1]["date"] == latest_session.isoformat()
    assert payload["received_at"] == "2026-11-17T05:00:00+08:00"
    assert payload["data_received_at"] == payload["received_at"]
    assert payload["price_adjustment"] == "qfq"
    assert payload["price_adjustment_evidence"] == qfq_reference
    assert payload["input_contract"]["price_adjustment_evidence_ref"] == evidence_ref


def test_eod_raw_label_without_source_contract_stays_unknown(monkeypatch, tmp_path):
    root = tmp_path / "snapshots"
    collect_eod_snapshot(
        anchor_date="2026-11-10",
        batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=[{
            "ts_code": "600460.SH", "status": "active",
            "status_available_at": "2026-11-10T07:00:00Z",
        }],
        fetch_daily=lambda day: [{
            "ts_code": "600460.SH", "trade_date": day,
            "open": 10, "high": 11, "low": 9, "close": 10.5,
            "vol": 100, "amount": 1050, "source_id": "sina",
            "adjustment_basis": "raw",
        }],
        output_root=root, source_id="synthetic", source_contract_id="synthetic-daily-v1",
        source_revision="test-1", adjustment_version="raw", code_version="test",
        permission_status="verified",
    )
    monkeypatch.setenv("EOD_OUTPUT_ROOT", str(root))
    payload, error = StockKlineService(tmp_path / "legacy").get_payload(
        "600460", period="daily", purpose="historical_research",
    )
    assert error is None and payload is not None
    assert payload["price_adjustment"] == "unknown"
    assert payload["price_adjustment_evidence"] is None
    assert payload["input_contract"]["price_adjustment_evidence_ref"] is None
    assert "price_adjustment_evidence_missing_or_invalid" in payload["input_contract"]["reason_codes"]


def test_expected_eod_session_uses_last_closed_session_before_collector_time(monkeypatch):
    from data_store import official_calendar

    monkeypatch.setattr(official_calendar, "calendar_rows", lambda start, end: (
        [(end.replace("-", ""), 1)], {"version": "test"},
    ))
    before_collector = dt.datetime(2026, 11, 17, 5, 55, tzinfo=capture_module._TZ)
    after_collector = dt.datetime(2026, 11, 17, 16, 31, tzinfo=capture_module._TZ)
    assert capture_module._expected_latest_eod_session(before_collector) == "2026-11-16"
    assert capture_module._expected_latest_eod_session(after_collector) == "2026-11-17"
