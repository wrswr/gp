"""Offline caller-boundary tests. All evidence below is synthetic."""
import json
import socket

import pandas as pd
import pytest

from data_store import review_qfq_fallback as qfq
from data_store.eod_snapshot import build_eod_manifest, build_request_record, sha256_json, write_immutable_manifest
from data_store.frozen_review_identity import read_frozen_review_identity

DAY = "2020-01-02"
CUTOFF = "2020-01-02T08:30:00Z"


def identity(code="600460"):
    return {"ts_code": code + (".SH" if code.startswith("6") else ".SZ"),
            "status": "verified_non_st", "is_st": "0", "identity_as_of": "20200102",
            "source": "sina", "source_contract_id": "sina-exact-date-quote-identity-v1",
            "response_sha256": "a" * 64, "received_at": "2020-01-02T08:00:00Z"}


def local_frame(*args, **kwargs):
    assert kwargs["observation_cutoff_at"] == CUTOFF
    frame = pd.DataFrame({"timestamps": ["2020-01-01", DAY], "close": [10, 11]})
    return frame, ["20200101", "20200102"], {
        "adjustment_mode": "qfq", "basis_reference_status": "known",
        "basis_reference": "front_adjusted_as_of_" + DAY,
        "_basis_trust": "verified_qfq_contract",
        "parameters": {"adjustment_anchor_date": DAY},
    }, {}


@pytest.fixture
def no_external(monkeypatch):
    attempts = []
    def forbidden(*args, **kwargs):
        import traceback
        attempts.append("".join(traceback.format_stack()))
        raise AssertionError("network or write forbidden in offline test")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    import requests
    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    import data_store.data_acquisition_adapter as acquisition
    monkeypatch.setattr(acquisition, "acquire_dataset", forbidden)
    monkeypatch.setattr(qfq.data_coverage_repo, "record_observation_only", forbidden)
    yield forbidden
    assert not attempts, "a forbidden call was attempted and possibly swallowed:\n" + "\n".join(attempts)


def test_preflight_valid_missing_wrong_late_and_incomplete(monkeypatch, no_external):
    monkeypatch.setattr(qfq, "_local", local_frame)
    rows = {"600460": identity(), "600576": identity("600460"),
            "000538": {**identity("000538"), "received_at": "2020-01-02T08:31:00Z"}}
    result = qfq.preflight_verified_qfq_for_review(
        ["600460", "600576", "000538", "600171"], DAY,
        identity_by_code=rows, observation_cutoff_at=CUTOFF)
    assert result["ready_count"] == 1 and result["blocked_count"] == 3
    assert result["stocks"]["600576"]["reason"] == "missing_verified_same_day_identity"
    assert result["stocks"]["000538"]["identity_status"] == "unverified"
    assert result["stocks"]["600171"]["market_status"] == "verified"
    def incomplete(*args, **kwargs):
        frame, days, contract, status = local_frame(*args, **kwargs)
        return frame.iloc[1:], days, contract, status
    monkeypatch.setattr(qfq, "_local", incomplete)
    result = qfq.preflight_verified_qfq_for_review(["600460"], DAY,
        identity_by_code={"600460": identity()}, observation_cutoff_at=CUTOFF)
    assert result["stocks"]["600460"]["reason"] == "incomplete_or_unverified_qfq"


def test_explicit_facades_require_real_evidence(monkeypatch, no_external):
    import data_store.market_data_service as service
    import scripts.backfill_verified_baostock_qfq as script
    monkeypatch.setattr(qfq, "_local", local_frame)
    calls = []
    def collect(code, day, **kwargs):
        calls.append((code, day, kwargs))
        return {"status": "written"}
    monkeypatch.setattr(qfq, "_collect_stock", collect)
    monkeypatch.setattr(script, "_collect_stock", collect)
    assert service.ensure_verified_qfq_for_review("600460", anchor_date=DAY)["status"] == "blocked"
    assert script._collect_with_identity_fallback("600460", DAY, None)["status"] == "blocked"
    assert not calls
    assert service.ensure_verified_qfq_for_review("600460", anchor_date=DAY,
        identity_reference=identity(), observation_cutoff_at=CUTOFF)["status"] == "already_complete"
    assert script._collect_with_identity_fallback("600576", DAY, None, identity(), CUTOFF)["status"] == "blocked"
    assert script._collect_with_identity_fallback("600460", DAY, None, identity(), CUTOFF)["status"] == "written"
    monkeypatch.setattr(qfq, "_local", lambda *a, **kw: None)
    assert service.ensure_verified_qfq_for_review("600460", anchor_date=DAY,
        identity_reference=identity(), observation_cutoff_at=CUTOFF)["status"] == "written"
    assert all(call[2]["identity_cutoff"] == CUTOFF for call in calls)
    assert all(call[2]["identity_reference"] == identity() for call in calls)


def frozen_files(tmp_path, rows, *, finished_at="2020-01-02T08:02:00Z"):
    params = {"trade_date": "20200102", "st_checks": rows}
    digest = sha256_json([])
    request = build_request_record("sina", "daily", params,
        started_at="2020-01-02T08:01:00Z", finished_at=finished_at,
        status="success", response_sha256=digest, source_contract_id="fixture")
    manifest = build_eod_manifest(DAY, CUTOFF, source_id="sina", source_contract_id="fixture",
        source_revision="fixture", adjustment_version="raw", calendar_sha256="b" * 64,
        expected_roster_sha256="c" * 64, input_sha256=digest, coverage={"status": "ready"},
        request_keys=[request["request_key"]], code_version="fixture",
        permission_status="verified", required_fields_status="ready")
    root, ledger = tmp_path / "snapshots", tmp_path / "requests.jsonl"
    write_immutable_manifest(root, manifest)
    ledger.write_text(json.dumps(request) + "\n", encoding="utf-8")
    return root, ledger


def test_frozen_reader_rejects_tampered_and_late_snapshot(tmp_path):
    root, ledger = frozen_files(tmp_path, [identity()])
    assert read_frozen_review_identity(DAY, CUTOFF, snapshot_root=root, request_ledger=ledger)["status"] == "ready"
    assert read_frozen_review_identity(DAY, "2020-01-02T08:29:00Z",
        snapshot_root=root, request_ledger=ledger)["status"] == "unavailable"
    record = json.loads(ledger.read_text(encoding="utf-8"))
    record["params"]["st_checks"][0]["is_st"] = "1"
    ledger.write_text(json.dumps(record) + "\n", encoding="utf-8")
    assert read_frozen_review_identity(DAY, CUTOFF, snapshot_root=root,
        request_ledger=ledger)["reason"] == "snapshot_request_contract_mismatch"


def test_frozen_reader_rejects_request_finished_after_freeze(tmp_path):
    root, ledger = frozen_files(tmp_path, [identity()], finished_at="2020-01-02T08:31:00Z")
    assert read_frozen_review_identity(DAY, CUTOFF, snapshot_root=root,
        request_ledger=ledger)["reason"] == "snapshot_request_outside_frozen_cutoff"


@pytest.mark.parametrize("has_identity", [True, False])
def test_batch_entry_reads_frozen_identity_without_adapter(tmp_path, monkeypatch, no_external, has_identity):
    # Importing the web service normally starts an unrelated industry-map
    # prewarm thread. Disable that startup activity for this offline test.
    monkeypatch.setenv("LUMO_OFFLINE_MODE", "1")
    import webui.core as core
    import analysis.batch_processor as processor_module
    from data_store import official_calendar
    root, ledger = frozen_files(tmp_path, [identity()] if has_identity else [])
    monkeypatch.setenv("EOD_OUTPUT_ROOT", str(root))
    monkeypatch.setenv("EOD_REQUEST_LEDGER_PATH", str(ledger))
    monkeypatch.setattr(official_calendar, "latest_completed_session", lambda *_: DAY)
    monkeypatch.setattr(core.JOB_SERVICE, "get", lambda *_: {})
    monkeypatch.setattr(core, "_update_job", lambda *a, **kw: None)
    monkeypatch.setattr(core, "_append_job_log", lambda *a, **kw: None)
    monkeypatch.setattr(core.WATCHLIST_SERVICE, "quotes", no_external)
    monkeypatch.setattr(qfq, "_local", local_frame)
    monkeypatch.setattr(qfq, "_collect_stock", no_external)
    captured = {}
    original = qfq.preflight_verified_qfq_for_review
    def capture(*a, **kw):
        captured["result"] = original(*a, **kw)
        return captured["result"]
    monkeypatch.setattr(qfq, "preflight_verified_qfq_for_review", capture)
    class StopAtProcess(BaseException):
        pass
    class Processor:
        def __init__(self, **kw):
            captured["processor"] = kw
        def set_progress_callback(self, callback):
            pass
        async def process_batch(self, *a, **kw):
            raise StopAtProcess()
    monkeypatch.setattr(processor_module, "BatchProcessor", Processor)
    import asyncio
    def run_until_first_await(coroutine):
        # This fixture's coroutine raises before awaiting. Windows event loops
        # otherwise create a loopback socket, which the offline guard forbids.
        try:
            return coroutine.send(None)
        finally:
            coroutine.close()
    monkeypatch.setattr(asyncio, "run", run_until_first_await)
    params = {"stock_codes": ["600460"], "stock_names": {}, "max_concurrent": 1,
              "collection_timeout": 1, "scoring_timeout": 1, "data_types": [],
              "filter_strategy": "all", "skip_scoring": False}
    with pytest.raises(StopAtProcess):
        core._run_batch_analysis_job("fixture-job", params)
    assert captured["processor"]["allow_market_fetch"] is False
    assert captured["processor"]["local_snapshot_only"] is True
    assert captured["processor"]["market_observation_cutoff_at"] == CUTOFF
    assert captured["result"]["ready_count"] == int(has_identity)


def test_real_batch_skips_live_collectors_and_scores_locally(monkeypatch):
    import asyncio
    import requests
    import data_store.data_acquisition_adapter as acquisition
    from analysis.batch_processor import BatchProcessor
    from analysis.opportunity_scorer import OpportunityScorer
    def forbidden(*args, **kwargs):
        raise AssertionError("live acquisition forbidden")
    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    monkeypatch.setattr(acquisition, "acquire_dataset", forbidden)
    monkeypatch.setattr(BatchProcessor, "_collect_data_phase", forbidden)
    def missing_prices(*args, **kwargs):
        from data_store.ohlcv_fetch import DailyRangeUnavailableError
        raise DailyRangeUnavailableError("fixture: missing frozen QFQ")
    monkeypatch.setattr(OpportunityScorer, "_fetch_historical_data", missing_prices)
    processor = BatchProcessor(max_concurrent=1, collection_timeout=2, scoring_timeout=5,
        enable_progress_bar=False, allow_market_fetch=False, local_snapshot_only=True,
        market_observation_cutoff_at=CUTOFF, market_observation_trade_date=DAY)
    _, details, stats = asyncio.run(processor.process_batch(["600460"], data_types=["comprehensive"]))
    assert processor.market_observation_cutoff_at == CUTOFF
    assert stats.total_stocks == 1
    assert details.get("scoring_error_details") or stats.scoring_errors


def test_local_scorer_does_not_call_live_sentiment_or_sector(monkeypatch, no_external):
    import numpy as np
    from analysis.opportunity_scorer import OpportunityScorer
    import analysis.opportunity_scorer as scoring
    monkeypatch.setattr(OpportunityScorer, "_score_investor_sentiment", no_external)
    monkeypatch.setattr(OpportunityScorer, "_score_dragon_tiger", no_external)
    monkeypatch.setattr(scoring, "InvestorSentimentAnalyzer", no_external)
    days = pd.bdate_range(end=DAY, periods=260)
    close = np.linspace(10, 15, len(days))
    frame = pd.DataFrame({"timestamps": days, "date": days, "open": close,
        "high": close * 1.01, "low": close * .99, "close": close,
        "volume": 1000000., "amount": 12000000.})
    result = OpportunityScorer().calculate_comprehensive_score(
        "600460", historical_data=frame, allow_market_fetch=True, local_snapshot_only=True,
        market_observation_cutoff_at=CUTOFF, market_observation_trade_date=DAY)
    assert result["factor_status"]["sentiment"]["status"] == "unavailable"
    assert result["factor_status"]["dragon_tiger"]["status"] == "unavailable"
