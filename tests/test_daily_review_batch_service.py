"""Pending unified regression: batch denominator, failures and immutable lineage."""
from datetime import datetime, timezone
import json

import pytest

from data_store.daily_forecast_repo import DailyForecastRepository, _extended_io_path
from webui.services.daily_review_batch_service import DailyReviewBatchService

NOW = datetime(2026, 11, 15, 10, 0, tzinfo=timezone.utc)


def _service(tmp_path, monkeypatch, runner):
    monkeypatch.setattr("research.knowledge_graph.pipeline_manifest.pipeline_code_manifest",
                        lambda: {"status": "complete", "pipeline_code_sha256": "a" * 64})
    repository = DailyForecastRepository(tmp_path)
    return repository, DailyReviewBatchService(repository, runner, clock=lambda: NOW)


def test_failed_and_capped_stocks_remain_in_frozen_denominator(tmp_path, monkeypatch):
    calls = []
    progress = []

    def runner(request):
        calls.append(request["code"])
        if request["code"] == "000001":
            raise RuntimeError("private supplier detail must not leak")
        return {"request_id": request["request_id"], "candidate_diagnostics": {
            "status": "candidate_only", "factor_model_score": {
                "status": "not_confirmed", "reason": "candidate_model_not_supplied"}}}

    repository, service = _service(tmp_path, monkeypatch, runner)
    result = service.run(cohort_id="batch-1", codes=["000001", "600000", "600001"],
                         executable_codes=["000001", "600000"],
                         submitted_codes=["000001", "600000", "600001", "000001"],
                         progress_callback=progress.append)
    assert calls == ["000001", "600000"]
    assert result["counts"] == {"requested_units": 3, "submitted_tokens": 4,
                                "terminal_units": 3, "produced": 0, "abstained": 0,
                                "no_output": 2, "blocked_data": 0,
                                "protocol_broken": 0, "run_failed": 1}
    stored = repository.get_review_cohort("batch-1")
    assert stored["manifest"]["codes"] == ["000001", "600000", "600001"]
    assert len(stored["events"]) == 6
    assert [(item["processed_stock_count"], item["total_stock_count"]) for item in progress] == [
        (0, 3), (1, 3), (2, 3), (3, 3),
    ]
    assert progress[-1]["last_code"] == "600001"
    assert {event["code"] for event in stored["events"] if event["status"] != "running"} == set(stored["manifest"]["codes"])
    assert "private supplier detail" not in json.dumps(stored)
    with pytest.raises(ValueError, match="manifest_conflict"):
        service.run(cohort_id="batch-1", codes=["000001"], executable_codes=["000001"], submitted_codes=["000001"])
    assert calls == ["000001", "600000"]


def test_historical_block_never_invokes_current_runner(tmp_path, monkeypatch):
    def runner(_):
        pytest.fail("historical batch must not use current data")

    repository, service = _service(tmp_path, monkeypatch, runner)
    result = service.run(cohort_id="history", codes=["600000"], executable_codes=["600000"],
                         submitted_codes=["600000"],
                         blocked_reason="historical_candidate_requires_point_in_time_snapshot")
    assert result["counts"]["blocked_data"] == 1
    assert result["counts"]["produced"] == 0
    assert result["counts"]["abstained"] == 0
    assert result["counts"]["no_output"] == 0
    assert result["counts"]["protocol_broken"] == 0
    assert result["counts"]["run_failed"] == 0
    assert repository.get_review_cohort("history")["manifest"]["input_policy"] == "scheduled_local_snapshot_only"


def test_event_replay_is_idempotent_and_tampering_is_detected(tmp_path):
    repository = DailyForecastRepository(tmp_path)
    repository.create_review_cohort({"cohort_id": "immutable", "codes": ["600000"]})
    identity = {"attempt_id": "a" * 32, "code": "600000",
                "unit_id": "b" * 64, "request_id": "replay-test"}
    repository.append_review_cohort_event("immutable", {
        **identity, "event_id": "a" * 32 + "-started", "status": "running",
    })
    event = {**identity, "event_id": "a" * 32 + "-terminal", "status": "blocked_data"}
    first = repository.append_review_cohort_event("immutable", event)
    assert repository.append_review_cohort_event("immutable", event) == first
    with pytest.raises(ValueError, match="event_conflict"):
        repository.append_review_cohort_event("immutable", {**event, "status": "produced"})
    assert len(repository.get_review_cohort("immutable")["events"]) == 2
    path = next((tmp_path / "daily-forecast-v1").glob("cohort-*-event-*.jsonl"))
    # Match the repository long-path support on Windows for fault injection.
    from pathlib import Path
    path = Path(_extended_io_path(path))
    corrupted = json.loads(path.read_text(encoding="utf-8"))
    corrupted["status"] = "produced"
    path.write_text(json.dumps(corrupted) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="event_sha256_mismatch"):
        repository.get_review_cohort("immutable")


def test_local_only_input_does_not_reach_provider_path(tmp_path, monkeypatch):
    from webui.services.capture_kline_service import StockKlineService

    monkeypatch.setattr("webui.services.capture_kline_service.read_scheduled_daily_history", lambda *a, **k: None)
    service = StockKlineService(tmp_path)
    monkeypatch.setattr(service, "_trusted_bar_timeline",
                        lambda *a, **k: pytest.fail("local-only read reached provider/timeline path"))
    payload, error = service.get_payload("600000", purpose="current_review", local_only=True)
    assert error is None
    assert payload["available"] is False
    assert payload["records"] == []
    assert payload["gap_status"] == "scheduled_snapshot_missing"


def test_batch_frozen_input_missing_does_not_reach_any_provider_path(tmp_path, monkeypatch):
    from webui.services.capture_kline_service import StockKlineService

    service = StockKlineService(tmp_path)
    monkeypatch.setattr(service, "_local_qfq_current_review_payload", lambda *a, **k: None)
    monkeypatch.setattr(service, "_trusted_bar_timeline",
                        lambda *a, **k: pytest.fail("batch freeze reached online timeline/provider path"))
    payload, error = service.get_payload(
        "600000", purpose="current_review", local_only=True,
        observation_cutoff_at="2026-11-12T09:00:00+00:00",
        expected_trade_date="2026-11-12",
    )
    assert error is None
    assert payload["available"] is False
    assert payload["gap_status"] == "batch_frozen_input_missing"


def _market_ref(code, trade_date, cutoff):
    return {
        "code": code,
        "source": "baostock",
        "trade_date": trade_date,
        "adjustment_mode": "qfq",
        "basis_reference_status": "known",
        "basis_reference": f"front_adjusted_as_of_{trade_date}",
        "data_as_of": trade_date,
        "input_sha256": "a" * 64,
        "observation_cutoff_at": cutoff,
        "observation_batch_refs": [{
            "code": code, "source": "baostock", "batch_id": f"batch-{code}",
            "payload_sha256": "b" * 64, "received_at": "2026-11-12T08:00:00+00:00",
        }],
    }


@pytest.mark.parametrize("right_ref,expected_reason", [
    (_market_ref("600001", "2026-11-12", "2026-11-12T09:01:00+00:00"),
     "cohort_market_input_cutoff_mixed"),
    (_market_ref("600001", "2026-11-13", "2026-11-14T01:00:00+00:00"),
     "cohort_market_input_trade_date_mixed"),
])
def test_mixed_expansion_freeze_blocks_entire_cohort(
    tmp_path, monkeypatch, right_ref, expected_reason,
):
    def runner(_request):
        pytest.fail("mixed cutoff/trade date must never reach formal or candidate runner")

    repository, service = _service(tmp_path, monkeypatch, runner)
    refs = {
        "600000": _market_ref(
            "600000", "2026-11-12",
            "2026-11-14T01:00:00+00:00" if expected_reason.endswith("trade_date_mixed")
            else "2026-11-12T09:00:00+00:00",
        ),
        "600001": right_ref,
    }
    result = service.run(
        cohort_id="mixed-freeze", codes=["600000", "600001"],
        executable_codes=["600000", "600001"], submitted_codes=["600000", "600001"],
        market_input_refs=refs, enforce_market_input_freeze=True,
    )
    assert result["counts"]["blocked_data"] == 2
    assert result["counts"]["produced"] == 0
    assert {item["batch_candidate_attempt"]["reason"]
            for item in result["by_code"].values()} == {expected_reason}
    assert repository.get_review_cohort("mixed-freeze")["manifest"]["market_input_freeze"]["cohort_issue"] == expected_reason
