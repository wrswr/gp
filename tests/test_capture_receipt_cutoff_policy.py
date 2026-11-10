"""Capture receipts must preserve their W3 protocol's frozen cutoff clock."""
import datetime as dt

import pytest

from data_store import prediction_input_ref
from scripts import intraday_forecast_monitor as monitor


LEGACY = "legacy-frozen-forecast-cutoff-v1"
AVAILABLE = "w3-input-availability-cutoff-v1"
SLOT = dt.datetime.fromisoformat("2026-10-26T10:30:00+08:00")


@pytest.mark.parametrize("policy,offset,prepared_offset,asof_offset,received_offset,accepted", [
    (LEGACY, 0, 0, 20, 10, True),
    (LEGACY, 10, 10, 20, 10, False),
    (AVAILABLE, 15, 15, 20, 10, True),
    (AVAILABLE, -1, -1, 20, -2, False),
    (AVAILABLE, 25, 25, 20, 10, False),
    (AVAILABLE, 15, 10, 20, 10, False),
    (AVAILABLE, 15, 15, 20, 18, False),
    ("unknown-protocol", 0, 0, 20, 10, False),
])
def test_capture_receipt_preserves_declared_cutoff_policy(
    monkeypatch, policy, offset, prepared_offset, asof_offset, received_offset, accepted,
):
    cutoff = SLOT + dt.timedelta(seconds=offset)
    prepared_cutoff = SLOT + dt.timedelta(seconds=prepared_offset)
    current = SLOT + dt.timedelta(seconds=asof_offset)
    received = (SLOT + dt.timedelta(seconds=received_offset)).isoformat(timespec="seconds")
    plan = {str(h): {"state": "input_ready", "reason": None,
                     "target_at": (SLOT + dt.timedelta(minutes=h)).isoformat(timespec="seconds"),
                     "target_rule_version": "fixture-v1"} for h in (5, 15, 30, 60)}
    run = {"run_id": "task-id", "instrument_id": "600000", "dataset": "ohlcv", "frequency": "5m",
           "slot_end": SLOT.isoformat(timespec="seconds"), "cutoff_at": cutoff.isoformat(timespec="seconds"),
           "cutoff_policy_version": policy, "as_of": current.isoformat(timespec="seconds"),
           "received_at": received, "received_at_origin": "collection_event",
           "source_contract_version": "fixture-v1", "endpoint_id": "fixture",
           "feature_version": "fixture-feature", "model_artifact_id": None, "model_sha256": None,
           "input_ref_id": "batch-id", "input_batch_id": "batch-id",
           "input_sha256": "a" * 64, "input_batch_sha256": "b" * 64, "horizon_plan": plan}
    prepared = {"code": "600000", "run_id": "task-id", "anchor_text": SLOT.isoformat(timespec="seconds"),
                "input_batch_id": "batch-id", "input_hash": "a" * 64, "input_batch_sha256": "b" * 64,
                "cutoff_policy_version": policy, "cutoff_at": prepared_cutoff, "current": current,
                "received_text": received, "received_origin": "collection_event",
                "input_provenance": {"source_contract_version": "fixture-v1", "endpoint_id": "fixture"},
                "model_identity": None, "model_hash": None}
    task = {"task_id": "task-id", "run_id": "monitor-id", "instrument_id": "600000",
            "frequency": "5m", "slot_end": SLOT.isoformat(timespec="seconds")}
    sentinel = object()
    calls = []
    # The prediction service emits Shanghai offsets while the immutable W3
    # input-ref ledger stores the same targets in canonical UTC form.
    stored_run = dict(run)
    stored_run["horizon_plan"] = {
        horizon: {
            **item,
            "target_at": dt.datetime.fromisoformat(item["target_at"]).astimezone(dt.timezone.utc)
                .isoformat(timespec="microseconds"),
        }
        for horizon, item in plan.items()
    }

    def persist(value, conn):
        assert value is prepared and conn is sentinel
        calls.append("persist")
        return {"prediction_run": run, "snapshot": {"saved": True, "id": 1}}

    monkeypatch.setattr(monitor.intraday_prediction_service, "persist_prepared", persist)
    monkeypatch.setattr(prediction_input_ref, "get_run", lambda *args, **kwargs: stored_run)
    if accepted:
        receipt = monitor._persist_capture_receipt(prepared, sentinel, task)
        assert receipt["audit_reference_state"] == "linked"
        assert receipt["cutoff_at"] == cutoff.isoformat(timespec="seconds")
        assert receipt["slot_end"] == SLOT.isoformat(timespec="seconds")
        assert receipt["cutoff_policy_version"] == policy
    else:
        with pytest.raises(monitor.CaptureReceiptUnlinked):
            monitor._persist_capture_receipt(prepared, sentinel, task)
    assert calls == ["persist"]
