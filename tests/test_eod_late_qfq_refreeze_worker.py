"""Offline worker contracts. All receipts below are synthetic, not market data."""
import copy
import datetime as dt
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from scripts import eod_collector_scheduler as worker


DAY = "20261214"
NOW = dt.datetime(2026, 12, 14, 22, 45, tzinfo=ZoneInfo("Asia/Shanghai"))
CODES = ["600460", "600576"]


def status():
    return {
        "state": "attempts_exhausted", "attempt_day": DAY,
        "last_attempt_trade_date": DAY, "attempt_count": 2,
        "last_result_detail": {
            "trade_date": DAY,
            "manifest": {"anchor_date": DAY, "snapshot_id": "c" * 64,
                         "batch_cutoff_at": "2026-12-14T08:40:00Z",
                         "coverage": {"expected_n": len(CODES)}},
            "target_roster": [{"ts_code": c, "status": "active"} for c in CODES],
            "qfq_coverage": {"status": "retryable_gap", "retryable_missing_count": 2},
            "retry_assessment": {"retryable": True},
        },
    }


def qfq(code, received="2026-12-14T14:42:00+00:00"):
    return {
        "code": code, "latest_trade_date": "2026-12-14",
        "received_at": received, "expected_session_count": 480,
        "observed_session_count": 480, "missing_session_count": 0,
        "complete_session_window": True, "source": "tencent",
        "adjustment_mode": "qfq", "basis_reference_status": "known",
        "basis_reference": "front_adjusted_as_of_2026-12-14",
        "basis_trust": "verified_qfq_contract",
        "adjustment_anchor_date": "2026-12-14",
        "adjustment_contract_id": "tencent-qfq-v1",
        "observation_batch_refs": [{"batch_id": "batch-" + code,
                                    "payload_sha256": "a" * 64,
                                    "received_at": received}],
    }


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("EOD_WORKER_STATUS_PATH", str(tmp_path / "status.json"))
    monkeypatch.setenv("EOD_MAX_ATTEMPTS_PER_DAY", "2")
    monkeypatch.setattr(worker, "_latest_completed_session", lambda _: "2026-12-14")
    monkeypatch.setattr(worker, "_enabled", lambda: True)
    worker.write_worker_status(**status())
    return tmp_path


def test_next_freeze_is_normal_second_attempt_before_special_recovery():
    assessment = worker._eod_retry_assessment({
        "status": "ready", "qfq_coverage": {
            "status": "available_for_next_freeze",
            "available_for_next_freeze_codes": CODES,
        },
    })
    assert assessment["retryable"] and "qfq_verified_roster_gap" in assessment["reason_codes"]
    current = {**status(), "state": "retry_wait", "attempt_count": 1,
               "next_run_at": "2026-12-14T14:44:00Z",
               "last_result_detail": {"retry_assessment": assessment}}
    plan = worker._worker_retry_plan(current, DAY, NOW, 2)
    assert plan["should_attempt"] and not plan["exhausted"]


def test_receipt_requires_all_codes_and_verified_late_batches(isolated):
    complete = worker._late_qfq_local_receipt(status(), NOW, local_reader=lambda c, *_: qfq(c))
    assert complete["status"] == "ready"
    assert complete["verified_late_codes"] == CODES
    assert worker._late_qfq_refreeze_candidate(status(), {DAY: complete}, NOW)
    partial = worker._late_qfq_local_receipt(
        status(), NOW, local_reader=lambda c, *_: qfq(c) if c == CODES[0] else None,
    )
    assert partial["status"] == "partial" and partial["missing_codes"] == [CODES[1]]
    assert worker._late_qfq_refreeze_candidate(status(), {DAY: partial}, NOW) is None
    wrong = worker._late_qfq_local_receipt(
        status(), NOW, local_reader=lambda c, *_: qfq(CODES[0]),
    )
    assert wrong["status"] == "partial" and wrong["missing_codes"] == [CODES[1]]


@pytest.mark.parametrize("corrupt", ["future_check", "bad_hash", "unlinked_late", "duplicate", "wrong_anchor"])
def test_unverifiable_receipts_cannot_refreeze(isolated, corrupt):
    receipt = worker._late_qfq_local_receipt(status(), NOW, local_reader=lambda c, *_: qfq(c))
    if corrupt == "future_check":
        receipt["checked_at"] = "2026-12-14T15:00:00Z"
    elif corrupt == "bad_hash":
        receipt["signature"][0]["observation_batch_refs"][0]["payload_sha256"] = "bad"
    elif corrupt == "unlinked_late":
        receipt["signature"][0]["late_batches"][0]["batch_id"] = "other"
    elif corrupt == "duplicate":
        receipt["signature"].append(copy.deepcopy(receipt["signature"][0]))
    else:
        receipt["signature"][0]["adjustment_anchor_date"] = "20261211"
    assert worker._late_qfq_refreeze_candidate(status(), {DAY: receipt}, NOW) is None


def test_refreeze_rejects_roster_with_exchange_suffix_mismatch(isolated):
    current = status()
    current["last_result_detail"]["target_roster"][0]["ts_code"] = "600460.SZ"
    plan = {
        "trade_date": DAY,
        "prior_snapshot_id": "c" * 64,
        "prior_cutoff_at": "2026-12-14T08:40:00Z",
        "same_pool_codes": CODES,
    }

    result = worker._run_late_qfq_refreeze(DAY, current, plan)

    assert result["status"] == "blocked_data"
    assert result["late_qfq_refreeze"]["reason"] == "late_qfq_refreeze_roster_invalid"
    assert result["forward_ledger"]["inserted"] == 0


def test_worker_claims_once_and_persists_new_batch_receipts(isolated, monkeypatch):
    monkeypatch.setattr(worker, "_late_qfq_local_receipt", lambda s, t: (
        worker._late_qfq_local_receipt_original(s, t, local_reader=lambda c, *_: qfq(c))
    ))
    # Bind the real reader before replacing it with the isolated local source.
    monkeypatch.setattr(worker, "_late_qfq_local_receipt_original", ORIGINAL_RECEIPT, raising=False)
    calls = []
    def run(day, claimed, plan):
        calls.append((day, claimed["late_qfq_refreeze_in_progress"], plan["same_pool_codes"]))
        return {
            "status": "ready", "trade_date": day,
            "manifest": {"snapshot_id": "d" * 64, "anchor_date": day,
                         "batch_cutoff_at": "2026-12-14T14:45:00Z"},
            "target_roster": claimed["last_result_detail"]["target_roster"],
            "qfq_coverage": {"status": "complete"},
            "forward_ledger": {"ok": True, "inserted": 2},
            "retry_assessment": {"retryable": False},
        }
    monkeypatch.setattr(worker, "_run_late_qfq_refreeze", run)
    result = worker._handle_exhausted_worker_attempt(DAY, 2, NOW)
    saved = worker.read_worker_status()
    assert result["status"] == "completed"
    assert calls == [(DAY, True, CODES)]
    assert saved["attempt_count"] == 2
    assert saved["last_result_detail"]["manifest"]["snapshot_id"] == "d" * 64
    assert saved["last_result_detail"]["forward_ledger"]["ok"]
    assert saved["last_result_detail"]["qfq_coverage"]["status"] == "complete"
    assert len(saved["late_qfq_refreeze_attempts"]) == 1
    assert worker._handle_exhausted_worker_attempt(DAY, 2, NOW)["status"] == "not_exhausted"
    assert len(calls) == 1


def test_interrupted_claim_is_not_replayed(isolated, monkeypatch):
    worker.write_worker_status(state="late_qfq_refreeze_running",
                               late_qfq_refreeze_attempt_day=DAY,
                               late_qfq_refreeze_attempt_key="key",
                               late_qfq_refreeze_in_progress=True)
    monkeypatch.setattr(worker, "_run_late_qfq_refreeze", lambda *_: pytest.fail("replayed"))
    result = worker._handle_exhausted_worker_attempt(DAY, 2, NOW)
    assert result["status"] == "interrupted"
    assert worker.read_worker_status()["late_qfq_refreeze_in_progress"] is False


def test_partial_pool_does_not_claim_or_write(isolated, monkeypatch):
    partial = ORIGINAL_RECEIPT(status(), NOW, local_reader=lambda c, *_: qfq(c) if c == CODES[0] else None)
    monkeypatch.setattr(worker, "_late_qfq_local_receipt", lambda *_: partial)
    monkeypatch.setattr(worker, "_run_late_qfq_refreeze", lambda *_: pytest.fail("partial run"))
    assert worker._handle_exhausted_worker_attempt(DAY, 2, NOW)["status"] == "not_ready"
    assert "late_qfq_refreeze_attempt_day" not in worker.read_worker_status()


def test_busy_ledger_retries_same_new_snapshot_without_refreezing(isolated, monkeypatch):
    receipt = ORIGINAL_RECEIPT(status(), NOW, local_reader=lambda c, *_: qfq(c))
    monkeypatch.setattr(worker, "_late_qfq_local_receipt", lambda *_: receipt)
    calls = []
    def run(*_):
        calls.append("freeze")
        return {"status": "ready", "trade_date": DAY,
                "manifest": {"snapshot_id": "d" * 64, "anchor_date": DAY},
                "target_roster": status()["last_result_detail"]["target_roster"],
                "qfq_coverage": {"status": "complete"},
                "forward_ledger": {"ok": False, "retryable": True, "reason": "forward_cohort_sqlite_busy"},
                "retry_assessment": {"retryable": True},
                "late_qfq_refreeze": {"new_snapshot_id": "d" * 64}}
    monkeypatch.setattr(worker, "_run_late_qfq_refreeze", run)
    def retry(saved):
        calls.append(saved["last_result_detail"]["manifest"]["snapshot_id"])
        return {**saved["last_result_detail"], "forward_ledger": {"ok": True, "inserted": 2},
                "retry_assessment": {"retryable": False}}
    monkeypatch.setattr(worker, "retry_forward_ledger_from_worker_status", retry)
    worker._handle_exhausted_worker_attempt(DAY, 2, NOW)
    worker.write_worker_status(late_qfq_refreeze_checked_at="2026-12-14T14:40:00Z")
    outcome = worker._handle_exhausted_worker_attempt(DAY, 2, NOW)
    assert outcome["status"] == "completed"
    assert calls == ["freeze", "d" * 64]
    assert worker.read_worker_status()["late_qfq_ledger_retry_count"] == 1


def test_failure_preserves_prior_batch_and_does_not_repeat(isolated, monkeypatch):
    receipt = ORIGINAL_RECEIPT(status(), NOW, local_reader=lambda c, *_: qfq(c))
    monkeypatch.setattr(worker, "_late_qfq_local_receipt", lambda *_: receipt)
    calls = []
    def fail(*_):
        calls.append(1)
        raise RuntimeError("isolated failure")
    monkeypatch.setattr(worker, "_run_late_qfq_refreeze", fail)
    assert worker._handle_exhausted_worker_attempt(DAY, 2, NOW)["status"] == "blocked"
    saved = worker.read_worker_status()
    assert saved["last_result_detail"]["manifest"]["snapshot_id"] == "c" * 64
    worker._handle_exhausted_worker_attempt(DAY, 2, NOW)
    assert calls == [1]


def test_new_freeze_uses_same_roster_and_never_rewrites_prior(isolated, monkeypatch):
    from data_store import eod_collector

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz is None else NOW.astimezone(tz)

    monkeypatch.setattr(worker, "dt", SimpleNamespace(
        datetime=Clock, timezone=dt.timezone, date=dt.date, time=dt.time, timedelta=dt.timedelta,
    ))
    monkeypatch.setattr(eod_collector, "datetime", Clock)
    monkeypatch.setenv("EOD_OUTPUT_ROOT", str(isolated / "snapshots"))
    monkeypatch.setenv("EOD_REQUEST_LEDGER_PATH", str(isolated / "requests.jsonl"))
    monkeypatch.setattr(worker, "collector_preflight", lambda: [])
    monkeypatch.setattr(worker, "_persist_market_daily", lambda *a, **kw: {
        "status": "not_requested", "written_rows": 0,
    })
    calls = []

    def fetch(day, roster, **kwargs):
        calls.append([r["ts_code"] for r in roster])
        checks = [{"ts_code": r["ts_code"], "status": "verified_non_st", "is_st": "0",
                   "identity_as_of": day, "received_at": "2026-12-14T14:44:00Z",
                   "source": "tushare", "source_contract_id": "tushare-pro-stock-st-dated-v1",
                   "response_sha256": "a" * 64} for r in roster]
        rows = [{"ts_code": r["ts_code"], "trade_date": day, "open": 10, "high": 11,
                 "low": 9, "close": 10, "volume": 1000, "amount": 10000} for r in roster]
        return {"rows": rows, "params": {"trade_date": day, "st_checks": checks},
                "source_details": {"security_identity_checks": checks},
                "source_id": "tushare_batch", "source_contract_id": "tushare-pro-daily-batch-v1",
                "permission_status": "verified", "required_fields_status": "ready"}

    monkeypatch.setattr(worker, "_fetch_daily", fetch)
    monkeypatch.setattr(worker, "_verified_qfq_roster_coverage", lambda *_: {"status": "complete"})
    ledger_calls = []
    monkeypatch.setattr(worker, "record_forward_ledger_from_eod_result",
                        lambda result: ledger_calls.append(result["manifest"]["snapshot_id"])
                        or {"ok": True, "inserted": 2})
    old = status()
    before = copy.deepcopy(old)
    receipt = ORIGINAL_RECEIPT(old, NOW, local_reader=lambda c, *_: qfq(c))
    plan = worker._late_qfq_refreeze_candidate(old, {DAY: receipt}, NOW)
    result = worker._run_late_qfq_refreeze(DAY, old, plan)
    assert calls == [["600460.SH", "600576.SH"]]
    assert old == before
    assert result["manifest"]["snapshot_id"] != before["last_result_detail"]["manifest"]["snapshot_id"]
    assert result["manifest"]["batch_cutoff_at"] != before["last_result_detail"]["manifest"]["batch_cutoff_at"]
    assert ledger_calls == [result["manifest"]["snapshot_id"]]
    assert result["forward_ledger"]["ok"]


ORIGINAL_RECEIPT = worker._late_qfq_local_receipt
