import pandas as pd
import datetime as dt
from zoneinfo import ZoneInfo
import pytest

from scripts import eod_collector_scheduler as scheduler


def test_eod_stage_summary_does_not_equate_raw_rows_with_qfq_or_admission():
    summary = scheduler._eod_stage_summary({
        "status": "blocked_data",
        "request_record": {"status": "success", "returned_rows": 51},
        "manifest": {
            "status": "blocked_data",
            "coverage": {
                "status": "blocked_data", "expected_n": 51,
                "observed_active_n": 51, "missing_active_n": 0,
                "unknown_status_n": 3, "identity_evidence_missing_or_invalid_n": 3,
                "errors": ["unknown_or_undated_status"],
            },
        },
        "persistence": {"status": "ready", "written_rows": 51},
        "qfq_coverage": {"status": "retryable_gap", "retryable_missing_count": 51},
        "auxiliary_datasets": {
            "pingan_qfq": {"status": "unavailable"},
            "review_qfq_fallback": {"status": "ready"},
        },
    })
    assert summary["raw_daily"]["request_status"] == "success"
    assert summary["raw_daily"]["returned_rows"] == 51
    assert summary["identity"]["status"] == "blocked_or_incomplete"
    assert summary["qfq"]["status"] == "retryable_gap"
    assert summary["qfq"]["coverage"]["retryable_missing_count"] == 51
    assert summary["snapshot_manifest_status"] == "blocked_data"
    assert summary["canonical_persistence"]["status"] == "ready"


def test_formal_settlement_scheduler_is_account_scoped_and_side_channel(monkeypatch, tmp_path):
    from analysis import formal_validation_ledger
    from data_store import connection
    from webui.services import user_context

    original = {"status": "collector_failed", "trade_date": "2026-12-01"}
    monkeypatch.delenv("EOD_FORMAL_VALIDATION_ACCOUNT_ID", raising=False)
    blocked = scheduler._attach_formal_settlement_status(original)
    assert blocked["formal_validation_settlement"]["reason"] == "scheduler_account_scope_missing"
    assert original == {"status": "collector_failed", "trade_date": "2026-12-01"}

    scoped_db = tmp_path / "accounts" / "acct-a" / "data" / "lumo_data.sqlite"
    monkeypatch.setenv("EOD_FORMAL_VALIDATION_ACCOUNT_ID", "acct-a")
    monkeypatch.setattr(connection, "db_path", lambda: scoped_db)
    calls = []
    def settle(*, account_id, db_path):
        calls.append((account_id, db_path, user_context.current_user_id()))
        return {"status": "not_started", "formal_write": False}
    monkeypatch.setattr(formal_validation_ledger, "settle_matured_formal_runs", settle)
    attached = scheduler._attach_formal_settlement_status(original)
    assert calls == [("acct-a", scoped_db, "acct-a")]
    assert attached["status"] == original["status"]
    assert attached["formal_validation_settlement"]["status"] == "not_started"


def _forward_cohort_eod_result(codes):
    cutoff = "2026-12-14T16:40:00+08:00"
    roster = [{"ts_code": code, "status": "active"} for code in codes]
    checks = [{
        "ts_code": code, "status": "verified_non_st", "is_st": "0",
        "identity_as_of": "20261214", "received_at": "2026-12-14T16:35:00+08:00",
        "source": "official_identity", "source_contract_id": "identity-v1",
        "response_sha256": "a" * 64,
    } for code in codes]
    return {
        "status": "ready", "trade_date": "20261214", "target_roster": roster,
        "manifest": {
            "status": "ready", "anchor_date": "20261214", "batch_cutoff_at": cutoff,
            "response_received_at": cutoff, "response_cutoff_status": "on_time",
            "source_contract_id": "eod-raw-v1", "snapshot_id": "c" * 64,
            "calendar_sha256": "d" * 64, "calendar_version": "reviewed-2026-v1",
            "expected_roster_sha256": "b" * 64,
            "coverage": {
                "status": "ready", "expected_n": len(codes), "observed_active_n": len(codes),
                "missing_active_n": 0, "unknown_status_n": 0,
                "identity_evidence_missing_or_invalid_n": 0,
                "duplicate_expected_n": 0, "duplicate_observed_n": 0,
                "errors": [], "expected_roster_sha256": "b" * 64,
            },
        },
        "request_record": {"finished_at": cutoff, "params": {"trade_date": "20261214", "st_checks": checks}},
        "qfq_coverage": {"status": "complete", "frozen_cutoff_at": cutoff,
                         "complete_codes": list(codes)},
    }


def test_forward_ledger_eod_gate_requires_verified_same_cutoff_pool(monkeypatch):
    from scripts import eod_collector_scheduler as scheduler
    from analysis import forward_ledger

    codes = ["600460", "000001"]
    result = _forward_cohort_eod_result(codes)
    calls = []

    def record(db, **kwargs):
        calls.append((db, kwargs))
        return {"ok": True, "inserted": len(codes) * 2, "pool_snapshot_id": "c" * 64}

    monkeypatch.setattr(forward_ledger, "record_forward_snapshot", record)
    accepted = scheduler.record_forward_ledger_from_eod_result(
        result, db_path="isolated.sqlite", generated_at="2026-12-14T17:00:00+08:00",
    )
    assert accepted["ok"] is True
    assert calls[0][1]["expected_codes"] == codes
    assert calls[0][1]["require_complete_cohort"] is True
    assert calls[0][1]["observation_cutoff_at"] == "2026-12-14T08:40:00+00:00"

    before = len(calls)
    intraday = scheduler.record_forward_ledger_from_eod_result(
        result, generated_at="2026-12-14T15:04:00+08:00",
    )
    assert intraday["reason"] == "after_close_or_current_session_not_verified"
    assert len(calls) == before

    late = _forward_cohort_eod_result(codes)
    late["manifest"]["response_received_at"] = "2026-12-14T16:40:00.000001+08:00"
    late["request_record"]["finished_at"] = late["manifest"]["response_received_at"]
    # Even a caller claiming ready/on_time cannot bypass the actual cutoff.
    rejected_late = scheduler.record_forward_ledger_from_eod_result(
        late, generated_at="2026-12-14T17:00:00+08:00",
    )
    assert rejected_late["reason"] == "eod_response_receipt_missing_or_after_cutoff"
    assert len(calls) == before

    bad_identity = _forward_cohort_eod_result(codes)
    bad_identity["request_record"]["params"]["st_checks"][0]["status"] = "unknown"
    rejected_identity = scheduler.record_forward_ledger_from_eod_result(
        bad_identity, generated_at="2026-12-14T17:00:00+08:00",
    )
    assert rejected_identity["reason"] == "frozen_identity_not_verified_non_st"
    assert len(calls) == before

    bad_qfq = _forward_cohort_eod_result(codes)
    bad_qfq["qfq_coverage"]["complete_codes"] = [codes[0]]
    rejected_qfq = scheduler.record_forward_ledger_from_eod_result(
        bad_qfq, generated_at="2026-12-14T17:00:00+08:00",
    )
    assert rejected_qfq["reason"] == "frozen_qfq_pool_coverage_incomplete"
    assert rejected_qfq["missing_codes"] == [codes[1]]
    assert len(calls) == before


def test_manual_forward_replay_uses_same_identity_alias_conflict_contract(monkeypatch):
    from analysis import forward_ledger

    result = _forward_cohort_eod_result(["600460", "000001"])
    checks = result["request_record"]["params"].pop("st_checks")
    result["source_details"] = {"security_identity_checks": list(reversed(checks))}
    calls = []
    monkeypatch.setattr(forward_ledger, "record_forward_snapshot",
                        lambda _db, **kwargs: calls.append(kwargs) or {
                            "ok": True, "inserted": 4, "pool_snapshot_id": "e" * 64,
                        })
    accepted = scheduler.record_forward_ledger_from_eod_result(
        result, db_path="isolated.sqlite", generated_at="2026-12-14T17:00:00+08:00",
    )
    assert accepted["ok"] is True
    assert calls[0]["expected_codes"] == ["600460", "000001"]

    conflict = _forward_cohort_eod_result(["600460", "000001"])
    original = conflict["request_record"]["params"]["st_checks"][0]
    contradicting = {**original, "status": "excluded_st", "is_st": "1",
                     "response_sha256": "f" * 64}
    conflict["source_details"] = {"security_identity_checks": [contradicting]}
    rejected = scheduler.record_forward_ledger_from_eod_result(
        conflict, db_path="isolated.sqlite", generated_at="2026-12-14T17:00:00+08:00",
    )
    assert rejected["reason"] == "frozen_identity_evidence_conflict_or_malformed"
    assert rejected["conflict_codes"] == ["600460"]
    assert len(calls) == 1

    malformed = _forward_cohort_eod_result(["600460", "000001"])
    malformed["request_record"]["params"]["st_checks"].append("bad-row")
    rejected_malformed = scheduler.record_forward_ledger_from_eod_result(
        malformed, db_path="isolated.sqlite", generated_at="2026-12-14T17:00:00+08:00",
    )
    assert rejected_malformed["reason"] == "frozen_identity_evidence_conflict_or_malformed"
    assert rejected_malformed["malformed_rows"]
    assert len(calls) == 1


def test_worker_request_record_persistence_keeps_all_identity_aliases_verbatim():
    first = {"ts_code": "600460", "status": "verified_non_st", "is_st": "0",
             "identity_as_of": "20261214", "source": "sina",
             "source_contract_id": "sina-exact-v1", "received_at": "2026-12-14T08:30:00Z",
             "response_sha256": "a" * 64}
    other = {**first, "status": "excluded_st", "is_st": "1", "response_sha256": "b" * 64}
    result = {
        "request_record": {"request_key": "fixture", "params": {
            "trade_date": "20261214", "security_identity_checks": [other],
        }},
        "source_details": {"security_identity_checks": [first, "malformed"]},
    }
    saved = scheduler._persisted_request_record(result)
    assert saved["params"]["st_checks"] == [other]
    assert saved["params"]["security_identity_checks"] == [other]
    assert saved["params"]["source_details_security_identity_checks"] == [first, "malformed"]


def test_late_qfq_requires_a_new_same_day_freeze_and_is_idempotent(monkeypatch):
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-14")
    codes = ["600460", "600576"]
    status = {
        "last_attempt_trade_date": "20261214", "attempt_day": "20261214",
        "attempt_count": 2, "state": "attempts_exhausted",
        "target_roster": [{"ts_code": code, "status": "active"} for code in codes],
        "last_result_detail": {
            "trade_date": "20261214",
            "manifest": {"anchor_date": "20261214", "batch_cutoff_at": "2026-12-14T08:40:00Z",
                         "snapshot_id": "c" * 64,
                         "coverage": {"status": "blocked_data", "expected_n": len(codes),
                                      "unknown_status_n": len(codes),
                                      "identity_evidence_missing_or_invalid_n": len(codes)}},
            "target_roster": [{"ts_code": code, "status": "active"} for code in codes],
            "qfq_coverage": {"status": "retryable_gap", "retryable_missing_count": len(codes)},
        },
    }
    receipt = _complete_late_qfq_receipt(codes)
    now = dt.datetime(2026, 12, 14, 22, 41, tzinfo=ZoneInfo("Asia/Shanghai"))
    plan = scheduler._late_qfq_refreeze_candidate(
        status, {"20261214": receipt}, now.astimezone(dt.timezone.utc),
    )
    assert plan is not None
    one_attempt = {**status, "attempt_count": 1}
    assert scheduler._late_qfq_refreeze_candidate(
        one_attempt, {"20261214": receipt}, now.astimezone(dt.timezone.utc),
    ) is None
    assert plan["prior_snapshot_id"] == "c" * 64
    assert plan["trigger"] == "late_qfq_import_requires_new_immutable_freeze"
    assert plan["same_pool_codes"] == codes

    already_done = {**status, "late_qfq_refreeze_keys": [plan["refreeze_key"]]}
    assert scheduler._late_qfq_refreeze_candidate(
        already_done, {"20261214": receipt}, now.astimezone(dt.timezone.utc),
    ) is None
    before_old_cutoff = _complete_late_qfq_receipt(
        codes, checked_at="2026-12-14T08:39:00Z", received_at="2026-12-14T08:38:00Z",
    )
    assert scheduler._late_qfq_refreeze_candidate(
        status, {"20261214": before_old_cutoff}, now.astimezone(dt.timezone.utc),
    ) is None
    assert scheduler._late_qfq_refreeze_candidate(
        status, {"20261214": receipt}, dt.datetime(2026, 12, 15, 22, 41, tzinfo=dt.timezone.utc),
    ) is None


def test_run_once_freezes_new_same_pool_batch_after_late_qfq_without_mutating_prior_manifest(
    monkeypatch, tmp_path,
):
    from datetime import datetime as RealDateTime
    from types import SimpleNamespace
    from data_store import eod_collector
    from data_store import eod_knowledge_bridge
    from analysis import forward_ledger

    shanghai = ZoneInfo("Asia/Shanghai")
    codes = ["600460", "600576", "600171", "002617", "000001"]

    class FrozenDateTime(RealDateTime):
        current = RealDateTime(2026, 12, 14, 16, 40, tzinfo=shanghai)

        @classmethod
        def now(cls, tz=None):
            value = cls.current
            return value if tz is None else value.astimezone(tz)

    monkeypatch.setattr(scheduler, "dt", SimpleNamespace(
        datetime=FrozenDateTime, timezone=dt.timezone,
        date=dt.date, time=dt.time, timedelta=dt.timedelta,
    ))
    monkeypatch.setattr(eod_collector, "datetime", FrozenDateTime)
    monkeypatch.setattr(scheduler, "_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-14")
    monkeypatch.setattr(scheduler, "_completed_session_error", lambda *_args: None)
    monkeypatch.setattr(scheduler, "_should_freeze_scheduled_fetch_completion", lambda *_args: True)
    roster = [{"ts_code": code + (".SH" if code.startswith("6") else ".SZ"), "status": "active"}
              for code in codes]
    monkeypatch.setattr(scheduler, "resolve_expected_roster", lambda _day: (roster, {"status": "ready"}))
    monkeypatch.setattr(scheduler, "_collect_full_market_daily", lambda *_args, **_kwargs: {"status": "not_assessed"})
    monkeypatch.setattr(scheduler, "_collect_eod_turnover_rate", lambda *_args, **_kwargs: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_collect_stock_news", lambda *_args, **_kwargs: {"status": "not_assessed"})
    monkeypatch.setattr(scheduler, "collector_preflight", lambda: [])
    monkeypatch.setattr(scheduler, "_collect_unlock_schedule_eod", lambda *_args, **_kwargs: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_persist_market_daily", lambda rows, _manifest, **_kwargs: {
        "status": "written", "written_rows": len(rows),
    })

    def fetch_daily(day, requested_roster, **_kwargs):
        received = (FrozenDateTime.now(dt.timezone.utc)
                    - dt.timedelta(minutes=1)).isoformat()
        checks = []
        rows = []
        for item in requested_roster:
            code = item["ts_code"]
            checks.append({
                "ts_code": code, "status": "verified_non_st", "is_st": "0",
                "identity_as_of": day, "received_at": received,
                "source": "tushare", "source_contract_id": "tushare-pro-stock-st-dated-v1",
                "response_sha256": "a" * 64,
            })
            rows.append({"ts_code": code, "trade_date": day, "open": 10.0, "high": 10.5,
                         "low": 9.5, "close": 10.1, "volume": 1000, "amount": 10000})
        return {
            "rows": rows, "params": {"trade_date": day, "st_checks": checks,
                                       "security_identity_checks": list(reversed(checks))},
            "source_details": {"security_identity_checks": checks},
            "source_id": "tushare_batch", "source_contract_id": "tushare-pro-daily-batch-v1",
            "permission_status": "verified", "required_fields_status": "ready",
        }

    monkeypatch.setattr(scheduler, "_fetch_daily", fetch_daily)
    qfq_available = {"value": False}

    def enrich(day, result):
        cutoff = result["manifest"]["batch_cutoff_at"]
        coverage = ({"status": "complete", "complete_codes": [row["ts_code"] for row in roster],
                     "frozen_cutoff_at": cutoff, "retryable_missing_count": 0}
                    if qfq_available["value"] else
                    {"status": "retryable_gap", "complete_codes": [],
                     "frozen_cutoff_at": cutoff, "retryable_missing_count": len(roster)})
        result["trade_date"] = day
        result["qfq_coverage"] = coverage
        result["retry_assessment"] = scheduler._eod_retry_assessment(result)
        result["stage_summary"] = {}
        return result

    monkeypatch.setattr(scheduler, "_with_label_maturity", enrich)
    monkeypatch.setattr(eod_knowledge_bridge, "publish_to_shared_knowledge_graph",
                        lambda *_args: {"status": "not_attempted"})
    ledger_calls = []
    monkeypatch.setattr(forward_ledger, "record_forward_snapshot", lambda _db, **kwargs:
                        ledger_calls.append(kwargs) or {
                            "ok": True, "inserted": len(kwargs["expected_codes"]) * 2,
                            "pool_snapshot_id": "e" * 64,
                        })
    monkeypatch.setenv("EOD_OUTPUT_ROOT", str(tmp_path / "snapshots"))
    monkeypatch.setenv("EOD_REQUEST_LEDGER_PATH", str(tmp_path / "requests.jsonl"))

    first = scheduler.run_once("20261214", scheduled=True)
    assert first["manifest"]["status"] == "ready"
    assert first["forward_ledger"]["reason"] == "frozen_qfq_pool_coverage_incomplete"
    old_manifest_path = first["manifest_path"]
    old_bytes = open(old_manifest_path, "rb").read()
    assert first["manifest"]["coverage"]["expected_n"] == len(roster)

    old_status = {
        "last_attempt_trade_date": "20261214", "attempt_day": "20261214",
        "attempt_count": 2, "state": "attempts_exhausted",
        "last_result_detail": {
            "trade_date": "20261214", "manifest": first["manifest"],
            "target_roster": first["target_roster"],
            "qfq_coverage": first["qfq_coverage"],
            "retry_assessment": {"retryable": True},
        },
    }
    receipt = _complete_late_qfq_receipt(codes)
    late_plan = scheduler._late_qfq_refreeze_candidate(
        old_status, {"20261214": receipt},
        RealDateTime(2026, 12, 14, 22, 41, tzinfo=shanghai).astimezone(dt.timezone.utc),
    )
    assert late_plan is not None

    FrozenDateTime.current = RealDateTime(2026, 12, 14, 22, 45, tzinfo=shanghai)
    qfq_available["value"] = True
    second = scheduler.run_once("20261214", scheduled=True)
    assert second["manifest"]["status"] == "ready"
    assert second["manifest"]["snapshot_id"] != first["manifest"]["snapshot_id"]
    assert second["manifest"]["batch_cutoff_at"] != first["manifest"]["batch_cutoff_at"]
    assert second["qfq_coverage"]["frozen_cutoff_at"] == second["manifest"]["batch_cutoff_at"]
    assert second["forward_ledger"]["ok"] is True
    assert ledger_calls[0]["expected_codes"] == codes
    assert open(old_manifest_path, "rb").read() == old_bytes


def test_scheduled_eod_invokes_same_forward_cohort_writer_after_freeze(monkeypatch, tmp_path):
    from scripts import eod_collector_scheduler as scheduler
    import data_store.eod_knowledge_bridge as bridge

    frozen_manifest = {"status": "ready", "anchor_date": "20261214",
                       "batch_cutoff_at": "2026-12-14T16:40:00+08:00",
                       "response_received_at": "2026-12-14T16:40:00+08:00",
                       "response_cutoff_status": "on_time"}
    monkeypatch.setattr(scheduler, "_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_collect_full_market_daily", lambda *_args, **_kwargs: {"status": "not_assessed"})
    monkeypatch.setattr(scheduler, "resolve_expected_roster", lambda _day: ([{"ts_code": "600460"}], {"status": "ready"}))
    monkeypatch.setattr(scheduler, "_collect_eod_turnover_rate", lambda *_args, **_kwargs: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_collect_stock_news", lambda *_args, **_kwargs: {"status": "not_assessed"})
    monkeypatch.setattr(scheduler, "collector_preflight", lambda: [])
    monkeypatch.setattr(scheduler, "_collect_unlock_schedule_eod", lambda *_args, **_kwargs: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_with_label_maturity", lambda day, result: {
        **result, "trade_date": day,
        "qfq_coverage": {"status": "blocked", "complete_codes": [],
                         "frozen_cutoff_at": "2026-12-14T16:40:00+08:00"},
        "retry_assessment": {"retryable": False}, "stage_summary": {},
    })
    monkeypatch.setattr(scheduler, "collect_eod_snapshot", lambda **_kwargs: {
        "status": "ready", "manifest": frozen_manifest,
        "manifest_path": str(tmp_path / "manifest.json"),
        "request_record": {"finished_at": "2026-12-14T16:40:00+08:00",
                           "params": {"trade_date": "20261214", "st_checks": []}},
        "persistence": {"status": "ready"},
    })
    monkeypatch.setattr(bridge, "publish_to_shared_knowledge_graph", lambda *_args: {"status": "not_attempted"})
    calls = []
    monkeypatch.setattr(scheduler, "record_forward_ledger_from_eod_result",
                        lambda result: calls.append(result) or {"ok": False, "reason": "isolated"})
    monkeypatch.setenv("EOD_OUTPUT_ROOT", str(tmp_path / "snapshots"))
    monkeypatch.setenv("EOD_REQUEST_LEDGER_PATH", str(tmp_path / "requests.jsonl"))

    result = scheduler.run_once("20261214")
    assert len(calls) == 1
    assert result["trade_date"] == "20261214"
    assert result["trade_date_binding"] == {
        "status": "verified",
        "expected_trade_date": "20261214",
        "manifest_anchor_date": "20261214",
        "request_trade_date": "20261214",
        "result_trade_date_before_binding": None,
        "result_trade_date_was_present": False,
        "reason": None,
    }
    assert scheduler._worker_result_detail(result)["trade_date_binding"] == result["trade_date_binding"]
    assert calls[0]["manifest"] is frozen_manifest
    assert calls[0]["target_roster"] == [{"ts_code": "600460.SH", "status": "active"}]
    assert result["forward_ledger"]["reason"] == "isolated"

    mismatched_manifest = {**frozen_manifest, "anchor_date": "20261213"}
    monkeypatch.setattr(scheduler, "collect_eod_snapshot", lambda **_kwargs: {
        "status": "ready", "manifest": mismatched_manifest,
        "manifest_path": str(tmp_path / "wrong-day-manifest.json"),
        "request_record": {"finished_at": "2026-12-14T16:40:00+08:00",
                           "params": {"trade_date": "20261214", "st_checks": []}},
        "persistence": {"status": "ready"},
    })
    conflicted = scheduler.run_once("20261214")
    assert conflicted["status"] == "blocked_data"
    assert conflicted.get("trade_date") is None
    assert conflicted["trade_date_binding"]["status"] == "blocked"
    assert conflicted["trade_date_binding"]["reason"] == "frozen_eod_trade_date_mismatch"
    assert conflicted["knowledge_graph"]["status"] == "not_attempted"
    assert conflicted["forward_ledger"]["inserted"] == 0
    assert scheduler._worker_result_detail(conflicted)["trade_date_binding"]["reason"] == "frozen_eod_trade_date_mismatch"
    assert len(calls) == 1


def test_frozen_trade_date_binding_never_overwrites_conflicting_result_day():
    expected = "20261214"
    result = {
        "trade_date": "20261213",
        "manifest": {"anchor_date": expected},
        "request_record": {"params": {"trade_date": expected}},
    }
    binding = scheduler._bind_frozen_trade_date(result, expected)
    assert binding["status"] == "blocked"
    assert result["trade_date"] == "20261213"
    assert binding["reason"] == "frozen_eod_trade_date_mismatch"


def test_frozen_trade_date_binding_rejects_missing_or_malformed_request_day():
    result = {
        "manifest": {"anchor_date": "20261214"},
        "request_record": {"params": {"trade_date": "not-a-date"}},
    }
    binding = scheduler._bind_frozen_trade_date(result, "2026-12-14")
    assert binding["status"] == "blocked"
    assert result.get("trade_date") is None


def test_forward_ledger_busy_retry_reuses_saved_freeze_without_collection(monkeypatch):
    codes = ["600460", "000001"]
    frozen = _forward_cohort_eod_result(codes)
    status = {
        "last_result": "ready", "last_attempt_trade_date": "20261214",
        "last_result_detail": {
            "eod_status": "ready", "trade_date": "20261214",
            "manifest": frozen["manifest"], "request_record": frozen["request_record"],
            "target_roster": frozen["target_roster"], "qfq_coverage": frozen["qfq_coverage"],
            "forward_ledger": {"ok": False, "retryable": True,
                               "reason": "forward_cohort_sqlite_busy"},
            "stage_summary": {"identity": {"status": "verified_for_roster"}},
        },
    }
    calls = []
    results = iter([
        {"ok": False, "retryable": True, "reason": "forward_cohort_sqlite_busy", "inserted": 0},
        {"ok": True, "retryable": False, "reason": "ok", "inserted": len(codes) * 2},
    ])
    def record(result, **kwargs):
        calls.append((result, kwargs))
        return next(results)
    monkeypatch.setattr(scheduler, "record_forward_ledger_from_eod_result", record)
    monkeypatch.setattr(scheduler, "run_once", lambda *_args: (_ for _ in ()).throw(AssertionError("must not recollect")))

    first = scheduler.retry_forward_ledger_from_worker_status(
        status, db_path="isolated.sqlite", generated_at="2026-12-14T17:15:00+08:00",
    )
    assert first["forward_ledger"]["retryable"] is True
    assert first["retry_assessment"]["reason_codes"] == ["forward_ledger_sqlite_busy"]
    assert first["stage_summary"] == status["last_result_detail"]["stage_summary"]
    second = scheduler.retry_forward_ledger_from_worker_status(
        status, db_path="isolated.sqlite", generated_at="2026-12-14T17:30:00+08:00",
    )
    assert second["forward_ledger"]["ok"] is True
    assert second["retry_assessment"]["retryable"] is False
    assert len(calls) == 2
    for result, _kwargs in calls:
        assert result["manifest"] is frozen["manifest"]
        assert result["qfq_coverage"] == frozen["qfq_coverage"]
        assert result["request_record"] == frozen["request_record"]


def test_eod_dispatch_uses_retry_only_only_when_all_frozen_day_keys_match(monkeypatch):
    calls = []
    monkeypatch.setattr(scheduler, "run_once", lambda day: calls.append(("collect", day)) or {"trade_date": day})
    monkeypatch.setattr(scheduler, "retry_forward_ledger_from_worker_status",
                        lambda status: calls.append(("ledger_only", status)) or {"forward_ledger_retry_only": True})

    def busy_status(claim_day, frozen_day):
        return {
            "state": "retry_wait", "last_attempt_trade_date": claim_day,
            "attempt_day": claim_day,
            "last_result_detail": {
                "trade_date": frozen_day,
                "manifest": {"anchor_date": frozen_day},
                "forward_ledger": {"retryable": True, "reason": "forward_cohort_sqlite_busy"},
            },
        }

    yesterday_exhausted = busy_status("20261214", "20261214")
    result = scheduler.dispatch_eod_attempt("20261215", yesterday_exhausted)
    assert result["trade_date"] == "20261215"
    assert calls[-1] == ("collect", "20261215")

    same_day_busy = busy_status("20261215", "20261215")
    result = scheduler.dispatch_eod_attempt("20261215", same_day_busy)
    assert result["forward_ledger_retry_only"] is True
    assert calls[-1] == ("ledger_only", same_day_busy)

    # A new-day claim may crash before rewriting last_result_detail. The stale
    # prior-day manifest must not be replayed after restart.
    cross_day_claim_crash = busy_status("20261215", "20261214")
    result = scheduler.dispatch_eod_attempt("20261215", cross_day_claim_crash)
    assert result["trade_date"] == "20261215"
    assert calls[-1] == ("collect", "20261215")


def test_forward_ledger_retry_assessment_distinguishes_busy_from_terminal():
    base = {"status": "ready", "qfq_coverage": {"status": "complete"}}
    busy = scheduler._eod_retry_assessment({
        **base, "forward_ledger": {"retryable": True, "reason": "forward_cohort_sqlite_busy"},
    })
    assert busy["retryable"] is True
    assert busy["reason_codes"] == ["forward_ledger_sqlite_busy"]
    permanent = scheduler._eod_retry_assessment({
        **base, "forward_ledger": {"retryable": False, "reason": "existing_forward_cohort_conflict"},
    })
    assert permanent["retryable"] is False


def test_forward_ledger_maturity_requires_official_session_after_1505(monkeypatch):
    import analysis.forward_ledger as ledger
    calls = []
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda now: now.date().isoformat())
    monkeypatch.setattr(scheduler, "_completed_session_error", lambda _day, _now: None)
    monkeypatch.setattr(ledger, "backfill_matured_outcomes", lambda _db, now_iso: calls.append(now_iso) or {
        "ok": True, "checked": 2, "matured": 1,
    })

    before_close = scheduler.run_forward_ledger_maturity(
        db_path="isolated.sqlite", now="2026-12-14T15:04:59+08:00",
    )
    assert before_close["reason"] == "after_close_cutoff_not_reached"
    assert calls == []

    completed = scheduler.run_forward_ledger_maturity(
        db_path="isolated.sqlite", now="2026-12-14T15:05:00+08:00",
    )
    assert completed["matured"] == 1
    assert completed["label_domain"] == "forward_prediction_outcomes"
    assert completed["kg_label_maturity_separate"] is True
    assert len(calls) == 1

    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-11")
    non_session = scheduler.run_forward_ledger_maturity(
        db_path="isolated.sqlite", now="2026-12-12T15:10:00+08:00",
    )
    assert non_session["reason"] == "today_exchange_closed"
    assert len(calls) == 1

    not_verified = scheduler.run_forward_ledger_maturity(
        db_path="isolated.sqlite", now="2026-12-14T15:10:00+08:00",
    )
    assert not_verified["reason"] == "today_not_verified_completed_session"
    assert not_verified["latest_completed_session"] == "2026-12-11"
    assert len(calls) == 1


def test_eod_completion_runs_forward_outcome_maturity_separately(monkeypatch):
    from data_store import official_calendar, review_index_fallback, daily_forecast_maturity
    maturity_calls = []
    label_maturity_calls = []
    routed_repository = object()
    monkeypatch.setattr(scheduler, "_daily_forecast_maturity_repository", lambda: routed_repository)
    monkeypatch.setattr(official_calendar, "calendar_coverage_health", lambda *_args: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_queue_pingan_terminal_export", lambda *_args: {"status": "not_due"})
    monkeypatch.setattr(scheduler, "_collect_pingan_qfq", lambda *_args: {"status": "unavailable"})
    monkeypatch.setattr(scheduler, "read_worker_status", lambda: {})
    monkeypatch.setattr(scheduler, "write_worker_status", lambda **_kwargs: {})
    monkeypatch.setattr(review_index_fallback, "collect_completed_index_bars", lambda *_args: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_collect_pingan_flow", lambda *_args: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_collect_eastmoney_auxiliary_flow", lambda *_args: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_collect_verified_sector_metrics", lambda *_args: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_collect_recent_pingan_exports", lambda *_args: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_mature_research_five_day", lambda *_args: {"status": "ready"})
    monkeypatch.setattr(scheduler, "_collect_eod_cyq", lambda *_args: {"status": "ready"})
    monkeypatch.setattr(daily_forecast_maturity, "mature_daily_forecast_labels", lambda *_args, **_kwargs:
        label_maturity_calls.append(_kwargs) or {
            "status": "ready", "label_domain": "daily_forecast_kg",
        })
    monkeypatch.setattr(scheduler, "_verified_qfq_roster_coverage", lambda *_args: {
        "status": "complete", "complete_codes": ["600460"],
    })
    monkeypatch.setattr(scheduler, "_eod_retry_assessment", lambda *_args: {"retryable": False})
    monkeypatch.setattr(scheduler, "_eod_stage_summary", lambda *_args: {})
    monkeypatch.setattr(scheduler, "run_forward_ledger_maturity", lambda **kwargs: maturity_calls.append(kwargs) or {
        "ok": True, "checked": 3, "matured": 1,
        "label_domain": "forward_prediction_outcomes", "kg_label_maturity_separate": True,
    })

    result = scheduler._with_label_maturity("2026-12-14", {"status": "ready", "trade_date": "2026-12-14"})
    assert len(label_maturity_calls) == 1
    assert label_maturity_calls[0]["repository"] is routed_repository
    assert label_maturity_calls[0]["account_scope_status"] == "complete"
    assert len(maturity_calls) == 1
    assert result["label_maturity"]["label_domain"] == "daily_forecast_kg"
    assert result["forward_ledger_maturity"]["label_domain"] == "forward_prediction_outcomes"
    assert result["forward_ledger_maturity"]["kg_label_maturity_separate"] is True


def test_daily_forecast_maturity_repository_uses_canonical_shared_results_root(monkeypatch, tmp_path):
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services import paths, user_context

    resolved_scopes = []
    monkeypatch.setattr(paths, "results_dir", lambda: resolved_scopes.append(user_context.current_user_id()) or tmp_path)
    with user_context.user_scope("legacy", tmp_path / "legacy-account-root"):
        repository = scheduler._daily_forecast_maturity_repository()
    assert isinstance(repository, DailyForecastRepository)
    assert repository.root == tmp_path
    assert resolved_scopes == [None], "the scheduler must not inherit an account request scope"


def _qfq_coverage_input(codes):
    return {
        "manifest": {
            "anchor_date": "2026-12-14",
            "batch_cutoff_at": "2026-12-14T16:30:00+08:00",
            "coverage": {},
        },
        "qfq_observation_checked_at": "2026-12-14T16:35:00+08:00",
        "request_record": {"params": {"trade_date": "2026-12-14"}},
        "target_roster": [{"ts_code": code, "status": "active"} for code in codes],
        "auxiliary_datasets": {
            "review_qfq_fallback": {"status": "ready", "stocks": {}},
            "pingan_qfq": {"status": "ready", "exports": []},
            "auxiliary_capital_flow": {"status": "ready"},
            "turnover_rate": {"status": "ready"},
        },
    }


def _verified_qfq_row(code, *, source="tencent", trade_date="2026-12-14"):
    return {
        "code": code,
        "latest_trade_date": trade_date,
        "received_at": "2026-12-14T16:20:00+08:00",
        "window_start": "20241214", "window_end": "20261214",
        "expected_session_count": 480, "observed_session_count": 480,
        "missing_session_count": 0, "complete_session_window": True,
        "source": source,
        "adjustment_mode": "qfq",
        "basis_reference_status": "known",
        "basis_reference": "front_adjusted_as_of_2026-12-14",
        "basis_trust": "verified_qfq_contract",
        "adjustment_anchor_date": "2026-12-14",
        "adjustment_contract_id": "qfq-contract-1",
        "observation_batch_refs": [{
            "batch_id": "qfq-batch-1", "payload_sha256": "a" * 64,
            "received_at": "2026-12-14T16:20:00+08:00",
        }],
    }


def _complete_late_qfq_receipt(codes, *, checked_at="2026-12-14T22:40:13+08:00",
                               received_at="2026-12-14T22:40:00+08:00"):
    signature = []
    for code in sorted(codes):
        ref = {
            "batch_id": f"qfq-{code}", "payload_sha256": "a" * 64,
            "received_at": received_at,
        }
        signature.append({
            "code": code, "source": "tencent",
            "adjustment_contract_id": "tencent-qfq-v1",
            "adjustment_anchor_date": "20261214",
            "received_at": received_at,
            "observation_batch_refs": [ref], "late_batches": [ref],
        })
    return {
        "status": "ready", "checked_at": checked_at,
        "source": "verified_local_qfq_observations",
        "signature": signature, "verified_codes": sorted(codes),
        "verified_late_codes": sorted(codes), "missing_codes": [],
        "target_roster_n": len(codes),
    }


def test_qfq_gap_retries_even_when_other_auxiliary_stages_are_ready():
    result = _qfq_coverage_input(["600460"])
    result["qfq_coverage"] = {
        "status": "retryable_gap", "retryable_missing_count": 1,
    }
    assert scheduler._has_retryable_eod_auxiliary_gap(result)
    assessment = scheduler._eod_retry_assessment({"status": "ready", **result})
    assert assessment["retryable"] is True
    assert assessment["reason_codes"] == ["qfq_verified_roster_gap"]


def test_qfq_ready_receipt_for_one_of_51_is_not_roster_ready():
    codes = [f"{index:06d}" for index in range(1, 52)]
    result = _qfq_coverage_input(codes)
    one = codes[0]
    result["auxiliary_datasets"]["review_qfq_fallback"]["stocks"] = {
        one: {"status": "ready"},
    }
    coverage = scheduler._verified_qfq_roster_coverage(
        result, "2026-12-14", local_reader=lambda code, _day, _cutoff: (
            _verified_qfq_row(code) if code == one else None
        ),
    )
    assert coverage["status"] == "retryable_gap"
    assert coverage["active_codes_checked"] == 51
    assert coverage["complete_codes"] == [one]
    assert coverage["retryable_missing_count"] == 50
    assert scheduler._has_retryable_eod_auxiliary_gap({
        **result, "qfq_coverage": coverage,
    })


def test_qfq_coverage_accepts_verified_per_stock_source_substitution():
    codes = ["600460", "600576", "000001"]
    result = _qfq_coverage_input(codes)
    providers = {codes[0]: "tencent", codes[1]: "pingan_terminal", codes[2]: "baostock"}
    coverage = scheduler._verified_qfq_roster_coverage(
        result, "2026-12-14",
        local_reader=lambda code, _day, _cutoff: _verified_qfq_row(code, source=providers[code]),
    )
    assert coverage["status"] == "complete"
    assert coverage["complete_codes"] == sorted(codes)
    assert coverage["retryable_missing_count"] == 0
    assert not scheduler._has_retryable_eod_auxiliary_gap({
        **result, "qfq_coverage": coverage,
    })


def test_qfq_coverage_ignores_cross_day_observation_and_retries_gap():
    result = _qfq_coverage_input(["600460"])
    coverage = scheduler._verified_qfq_roster_coverage(
        result, "2026-12-14",
        local_reader=lambda code, _day, _cutoff: _verified_qfq_row(
            code, trade_date="2026-12-11",
        ),
    )
    assert coverage["status"] == "retryable_gap"
    assert coverage["retryable_missing_codes"] == ["600460"]
    assert scheduler._has_retryable_eod_auxiliary_gap({
        **result, "qfq_coverage": coverage,
    })


def test_late_qfq_is_available_for_next_freeze_without_relabeling_frozen_batch():
    result = _qfq_coverage_input(["600460"])
    result["qfq_observation_checked_at"] = "2026-12-14T08:35:00+00:00"
    initial_row = _verified_qfq_row("600460")
    initial_row.update({
        "expected_session_count": 480, "observed_session_count": 479,
        "missing_session_count": 1, "complete_session_window": False,
    })
    later_row = _verified_qfq_row("600460")
    later_row["observation_batch_refs"] = [
        {"batch_id": "target-close", "payload_sha256": "b" * 64,
         "received_at": "2026-12-14T08:20:00+00:00"},
        # The historical gap is filled after the original freeze. The latest
        # target-day bar remains the earlier 16:20 observation.
        {"batch_id": "history-backfill", "payload_sha256": "c" * 64,
         "received_at": "2026-12-14T08:32:00+00:00"},
    ]
    calls = []

    def read(code, _day, cutoff):
        calls.append(cutoff.isoformat())
        cutoff_utc = cutoff.astimezone(dt.timezone.utc)
        return later_row if cutoff_utc >= dt.datetime(2026, 12, 14, 8, 32, tzinfo=dt.timezone.utc) else initial_row

    coverage = scheduler._verified_qfq_roster_coverage(result, "2026-12-14", local_reader=read)
    assert len(calls) == 2
    assert coverage["status"] == "available_for_next_freeze"
    assert coverage["complete_codes"] == []
    assert coverage["frozen_cutoff_missing_codes"] == ["600460"]
    assert coverage["available_for_next_freeze_codes"] == ["600460"]
    assert coverage["window_coverage_by_code"]["600460"]["missing_sessions"] == 1
    assert coverage["next_freeze_window_coverage_by_code"]["600460"]["complete"] is True
    assert coverage["next_freeze_window_coverage_by_code"]["600460"]["latest_batch_received_at"] == "2026-12-14T08:32:00+00:00"
    retry = scheduler._eod_retry_assessment({
        "status": "ready", "auxiliary_datasets": result["auxiliary_datasets"],
        "qfq_coverage": coverage,
    })
    assert retry["retryable"] is True
    assert "qfq_verified_roster_gap" in retry["reason_codes"]


def test_qfq_wrong_anchor_and_single_bar_do_not_satisfy_complete_window():
    result = _qfq_coverage_input(["600460"])
    wrong_anchor = _verified_qfq_row("600460")
    wrong_anchor["basis_reference"] = "front_adjusted_as_of_2026-12-11"
    wrong_anchor["adjustment_anchor_date"] = "2026-12-11"
    rejected = scheduler._verified_qfq_roster_coverage(
        result, "2026-12-14", local_reader=lambda *_args: wrong_anchor,
    )
    assert rejected["status"] == "blocked"
    assert rejected["reasons_by_code"]["600460"] == "qfq_source_contract_unverified"

    one_bar = _verified_qfq_row("600460")
    one_bar.update({
        "expected_session_count": 480, "observed_session_count": 1,
        "missing_session_count": 479, "complete_session_window": False,
    })
    incomplete = scheduler._verified_qfq_roster_coverage(
        result, "2026-12-14", local_reader=lambda *_args: one_bar,
    )
    assert incomplete["status"] == "retryable_gap"
    assert incomplete["reasons_by_code"]["600460"] == "qfq_history_window_incomplete"
    assert incomplete["window_coverage_by_code"]["600460"]["missing_sessions"] == 479


def test_qfq_rights_or_contract_block_is_not_retryable():
    result = _qfq_coverage_input(["600460"])
    denied = scheduler._verified_qfq_roster_coverage(
        result, "2026-12-14",
        local_reader=lambda *_args: (_ for _ in ()).throw(PermissionError("denied")),
    )
    assert denied["status"] == "blocked"
    assert denied["retryable_missing_count"] == 0
    assert not scheduler._has_retryable_eod_auxiliary_gap({**result, "qfq_coverage": denied})

    unverified = scheduler._verified_qfq_roster_coverage(
        result, "2026-12-14",
        local_reader=lambda code, _day, _cutoff: {
            **_verified_qfq_row(code), "basis_trust": "unverified",
        },
    )
    assert unverified["status"] == "blocked"
    assert unverified["reasons_by_code"]["600460"] == "qfq_source_contract_unverified"
    assert not scheduler._has_retryable_eod_auxiliary_gap({**result, "qfq_coverage": unverified})


def test_qfq_empty_roster_never_reports_ready_or_triggers_retry():
    result = {"target_roster": [], "auxiliary_datasets": {
        "review_qfq_fallback": {"status": "ready"},
        "auxiliary_capital_flow": {"status": "ready"},
        "turnover_rate": {"status": "ready"},
    }}
    coverage = scheduler._verified_qfq_roster_coverage(result, "2026-12-14")
    assert coverage["status"] == "not_ready_empty_roster"
    assert coverage["stocks_requested"] == 0
    assert not scheduler._has_retryable_eod_auxiliary_gap({**result, "qfq_coverage": coverage})


def test_worker_retry_budget_exhausts_per_session_and_resets_on_next_trade_date():
    now = dt.datetime(2026, 12, 15, 9, 0, tzinfo=dt.timezone.utc)
    exhausted = {
        "last_attempt_trade_date": "20261214", "attempt_day": "20261214",
        "attempt_count": 2, "state": "partial", "next_run_at": None,
    }
    old_session = scheduler._worker_retry_plan(exhausted, "20261214", now, 2)
    next_session = scheduler._worker_retry_plan(exhausted, "20261215", now, 2)
    assert old_session == {
        "should_attempt": False, "attempt_count": 2, "exhausted": True,
        "retry_due": False,
    }
    assert next_session == {
        "should_attempt": True, "attempt_count": 0, "exhausted": False,
        "retry_due": True,
    }


def test_worker_retry_wait_respects_aware_due_time_and_rejects_naive_time():
    base = {"last_attempt_trade_date": "20261214", "attempt_day": "20261214",
            "attempt_count": 1}
    future = scheduler._worker_retry_plan(
        {**base, "next_run_at": "2026-12-14T08:15:00+00:00"},
        "20261214", dt.datetime(2026, 12, 14, 8, 14, tzinfo=dt.timezone.utc), 2,
    )
    due = scheduler._worker_retry_plan(
        {**base, "next_run_at": "2026-12-14T16:15:00+08:00"},
        "20261214", dt.datetime(2026, 12, 14, 8, 15, tzinfo=dt.timezone.utc), 2,
    )
    naive = scheduler._worker_retry_plan(
        {**base, "next_run_at": "2026-12-14T08:00:00"},
        "20261214", dt.datetime(2026, 12, 14, 9, 0, tzinfo=dt.timezone.utc), 2,
    )
    assert not future["should_attempt"] and not future["exhausted"]
    assert due["should_attempt"] and not due["exhausted"]
    assert not naive["should_attempt"] and not naive["exhausted"]


def test_eod_turnover_empty_keeps_provider_filter_diagnostics(monkeypatch):
    from data_store import eod_control_state, turnover_history_adapter, turnover_history_repo

    monkeypatch.setattr(scheduler, "_completed_session_error", lambda *_args: None)
    monkeypatch.setattr(eod_control_state, "read_priority_roster", lambda: [])
    monkeypatch.setattr(turnover_history_repo, "read_turnover_series", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        turnover_history_repo, "upsert_turnover_rows",
        lambda *_args, **_kwargs: pytest.fail("no rows should be written for an empty provider result"),
    )
    monkeypatch.setattr(
        turnover_history_adapter, "fetch_baostock_turnover_history_batch",
        lambda codes, start, end, **_kwargs: {
            "status": "empty", "source": "baostock", "unit": "pct",
            "contract_version": "baostock-daily-turnover-v1",
            "received_at": "2026-12-14T08:40:00+00:00", "rows": [],
            "per_stock": {
                code: {"status": "empty", "source": "baostock", "rows": [],
                       "received_at": "2026-12-14T08:40:00+00:00",
                       "skipped_suspended": 0, "skipped_invalid": 3}
                for code in codes
            },
        },
    )

    result = scheduler._collect_eod_turnover_rate(
        "2026-12-14", [{"code": "600460"}],
    )
    assert result["status"] == "unavailable"
    assert result["observed"] == 0
    assert result["provider_status"] == "empty"
    assert result["provider_returned_rows"] == 0
    assert result["provider_outcomes_by_code"]["600460"] == {
        "status": "empty", "reason": None, "source": "baostock",
        "received_at": "2026-12-14T08:40:00+00:00",
        "returned_rows_for_code": 0, "skipped_suspended": 0,
        "skipped_invalid": 3,
    }


def test_fetch_completion_freeze_is_only_for_today_after_official_close(monkeypatch):
    shanghai = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-14")

    today_after_close = dt.datetime(2026, 12, 14, 15, 6, tzinfo=shanghai)
    assert scheduler._should_freeze_scheduled_fetch_completion("2026-12-14", today_after_close)
    assert not scheduler._should_freeze_scheduled_fetch_completion("2026-12-11", today_after_close)

    before_close = dt.datetime(2026, 12, 14, 15, 4, tzinfo=shanghai)
    assert not scheduler._should_freeze_scheduled_fetch_completion("2026-12-14", before_close)

    weekend = dt.datetime(2026, 12, 19, 16, 0, tzinfo=shanghai)
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-18")
    assert not scheduler._should_freeze_scheduled_fetch_completion("2026-12-18", weekend)


@pytest.mark.parametrize("action_key", ["eod_scheduled", "watchlist_freeze_scheduled"])
def test_scheduled_ui_trigger_is_written_as_scheduled_not_button(tmp_path, monkeypatch, action_key):
    from webui.services.job_store import JobStore

    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    scheduler._record_scheduled_ui_action(action_key, "20261224")

    events = JobStore(tmp_path / "data" / "webui_jobs.sqlite").list_ui_action_triggers(scope_id="system")
    assert len(events) == 1
    assert events[0]["action_key"] == action_key
    assert events[0]["trigger_source"] == "scheduled"
    assert events[0]["target"] == "20261224"


def test_market_daily_mapping_keeps_only_known_raw_prices_and_converts_units():
    raw = {
        "ts_code": "600001.SH", "trade_date": "20261112", "source_id": "sina",
        "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
        "volume": 250_000.0, "amount": 2_550_000.0, "pct_chg": None,
        "adjustment_basis": "raw",
        "adjustment_contract": {
            "adjustment_mode": "raw", "basis_reference_status": "known",
            "basis_reference": "unadjusted",
        },
    }
    adjusted = {
        **raw, "ts_code": "000002.SZ", "source_id": "eastmoney",
        "adjustment_basis": "qfq",
        "adjustment_contract": {
            "adjustment_mode": "qfq", "basis_reference_status": "unknown",
            "basis_reference": None,
        },
    }

    frame, counts = scheduler._market_daily_frame([raw, adjusted])

    assert len(frame) == 1
    assert frame.iloc[0]["ts_code"] == "600001.SH"
    assert frame.iloc[0]["vol"] == 2500.0
    assert frame.iloc[0]["amount"] == 2550.0
    assert pd.isna(frame.iloc[0]["pct_chg"])
    assert counts["skipped_rows"]["unknown_or_adjusted_basis"] == 1


def test_daily_upsert_preserves_existing_non_null_fields_when_refresh_is_partial(monkeypatch):
    import sqlite3
    from data_store import market_snapshot_repo

    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE market_daily (
        ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,
        pre_close REAL, change REAL, pct_chg REAL, vol REAL, amount REAL,
        PRIMARY KEY(ts_code, trade_date)
    )""")
    monkeypatch.setattr(market_snapshot_repo, "get_conn", lambda: conn)
    first = pd.DataFrame([{
        "ts_code": "600001.SH", "trade_date": "20261112", "open": 10,
        "high": 10.5, "low": 9.8, "close": 10.2, "vol": 2500,
        "amount": 2550, "pct_chg": 1.0,
    }])
    refresh = pd.DataFrame([{
        "ts_code": "600001.SH", "trade_date": "20261112", "close": 10.3,
        "vol": 2501, "amount": None, "pct_chg": None,
    }])

    market_snapshot_repo.upsert_daily_df(first)
    market_snapshot_repo.upsert_daily_df(refresh)
    row = conn.execute(
        "SELECT close,vol,amount,pct_chg FROM market_daily WHERE ts_code='600001.SH'"
    ).fetchone()

    assert row == (10.3, 2501.0, 2550.0, 1.0)
    conn.close()


def test_invalid_optional_fields_do_not_erase_valid_bar():
    from scripts import eod_collector_scheduler as scheduler
    row={'ts_code':'600036.SH','trade_date':'20261112','source_id':'sina',
         'open':10,'high':11,'low':9,'close':10,'volume':100,
         'amount':'invalid','pct_chg':float('inf'),
         'adjustment_contract':{'adjustment_mode':'raw','basis_reference_status':'known','basis_reference':'unadjusted'}}
    frame,counts=scheduler._market_daily_frame([row])
    assert len(frame)==1
    assert pd.isna(frame.iloc[0]['amount'])
    assert pd.isna(frame.iloc[0]['pct_chg'])


def test_pingan_qfq_receipt_reuses_ready_and_retries_partial_after_throttle():
    now = dt.datetime(2026, 12, 3, 18, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    signature = [["600460.txt", 1024, 123456789, 123456789]]
    ready = {"status": "ready", "signature": signature}
    assert scheduler._can_reuse_pingan_qfq_receipt(ready, signature, now=now)

    recent_partial = {
        "status": "partial", "signature": signature,
        "checked_at": (now - dt.timedelta(seconds=299)).isoformat(),
    }
    expired_partial = {
        "status": "partial", "signature": signature,
        "checked_at": (now - dt.timedelta(seconds=300)).isoformat(),
    }
    assert scheduler._can_reuse_pingan_qfq_receipt(recent_partial, signature, now=now)
    assert not scheduler._can_reuse_pingan_qfq_receipt(expired_partial, signature, now=now)
    assert not scheduler._can_reuse_pingan_qfq_receipt(
        {"status": "partial", "signature": signature}, signature, now=now,
    )
    assert not scheduler._can_reuse_pingan_qfq_receipt(
        ready, [["600460.txt", 1025, 123456790]], now=now,
    )


def test_pingan_qfq_poll_does_not_enumerate_unbounded_root(tmp_path, monkeypatch):
    from pathlib import Path

    root = tmp_path / "inbox"
    root.mkdir()
    monkeypatch.setattr(scheduler, "_pingan_qfq_inbox_root", lambda: root)
    original_iterdir = Path.iterdir

    def guarded_iterdir(path):
        if path == root:
            raise AssertionError("poll must probe known dates instead of listing inbox root")
        yield from original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", guarded_iterdir)
    days = []
    monkeypatch.setattr(scheduler, "_collect_pingan_qfq", lambda day, previous=None: (
        days.append(day) or {"status": "missing_export", "trade_date": day}
    ))

    now = dt.datetime(2026, 12, 24, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    result = scheduler._poll_pingan_qfq_inbox(now, {})

    assert len(days) == 16
    assert len(result) == 16
    assert days[0] == "20261209"
    assert days[-1] == "20261224"


def test_pingan_qfq_missing_receipt_is_reused_until_directory_changes(tmp_path, monkeypatch):
    root = tmp_path / "inbox"
    root.mkdir()
    monkeypatch.setattr(scheduler, "_pingan_qfq_inbox_root", lambda: root)

    first = scheduler._collect_pingan_qfq("2026-12-24")
    second = scheduler._collect_pingan_qfq("2026-12-24", first)

    assert first["status"] == second["status"] == "missing_export"
    assert first["checked_at"] == second["checked_at"]
    (root / "20261224" / "qfq").mkdir(parents=True)
    third = scheduler._collect_pingan_qfq("2026-12-24", second)
    assert third["directory_signature"] != second["directory_signature"]


def test_pingan_qfq_rejected_file_retries_only_after_input_changes(tmp_path, monkeypatch):
    from scripts import import_pingan_qfq_export

    root = tmp_path / "inbox"
    export_dir = root / "20261224" / "qfq"
    export_dir.mkdir(parents=True)
    export = export_dir / "600460.txt"
    export.write_text("real export placeholder", encoding="utf-8")
    monkeypatch.setattr(scheduler, "_pingan_qfq_inbox_root", lambda: root)
    calls = []
    monkeypatch.setattr(import_pingan_qfq_export, "import_exports", lambda *args, **kwargs: (
        calls.append((args, kwargs)) or {"status": "rejected", "rows_written": 0}
    ))

    first = scheduler._collect_pingan_qfq("20261224")
    repeated = scheduler._collect_pingan_qfq("20261224", first)
    assert len(calls) == 1
    assert repeated["checked_at"] == first["checked_at"]

    export.write_text("changed real export placeholder", encoding="utf-8")
    retried = scheduler._collect_pingan_qfq("20261224", repeated)
    assert len(calls) == 2
    assert retried["signature"] != first["signature"]


def test_pingan_qfq_partial_receipt_expiry_reaches_importer(tmp_path, monkeypatch):
    from scripts import import_pingan_qfq_export

    inbox = tmp_path / "inbox"
    export_dir = inbox / "20261203" / "qfq"
    export_dir.mkdir(parents=True)
    export = export_dir / "600460.txt"
    export.write_text("export-placeholder", encoding="utf-8")
    stat = export.stat()
    signature = [[export.name, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]]
    now = dt.datetime.now(ZoneInfo("Asia/Shanghai"))
    previous = {
        "status": "partial", "signature": signature,
        "checked_at": (now - dt.timedelta(seconds=301)).isoformat(),
    }
    calls = []
    monkeypatch.setattr(scheduler, "_pingan_qfq_inbox_root", lambda: inbox)
    monkeypatch.setattr(import_pingan_qfq_export, "import_exports", lambda *args, **kwargs: (
        calls.append((args, kwargs)) or {"status": "partial", "exports": []}
    ))

    result = scheduler._collect_pingan_qfq("2026-12-03", previous)

    assert len(calls) == 1
    assert result["status"] == "partial"
    assert result["signature"] == signature
    assert result["checked_at"]


def test_eod_cyq_collection_is_scoped_and_rejects_old_source_dates(monkeypatch):
    from data_store import sentiment_repo, sync_log_repo
    from scripts import sync_institutional_data

    monkeypatch.setenv("EOD_CYQ_FORCE_ENABLE", "1")
    monkeypatch.setenv("EOD_CYQ_CODES", "600460")
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-07")
    monkeypatch.setattr(scheduler, "read_worker_status", lambda: {})
    calls = []
    monkeypatch.setattr(sync_institutional_data, "run", lambda args: calls.append(args) or 0)
    monkeypatch.setattr(sync_log_repo, "latest", lambda *_args: {
        "ran_at": dt.datetime.now().isoformat(timespec="seconds"),
        "status": "ok", "rows": 30, "error": None,
    })
    monkeypatch.setattr(sentiment_repo, "get", lambda *_args: ({
        "as_of": "2026-12-04", "data_source": "eastmoney_stock_cyq_em",
        "retrieved_at": "2026-12-07T16:00:00+08:00",
    }, 1.0))

    result = scheduler._collect_eod_cyq("2026-12-07")

    assert calls and calls[0].codes == "600460"
    assert calls[0].tables == "cyq"
    assert result["status"] == "partial"
    assert result["instruments"][0]["freshness_status"] == "source_date_mismatch"
    assert result["instruments"][0]["data_as_of"] == "2026-12-04"


def test_eod_cyq_collection_skips_non_latest_session_without_fetch(monkeypatch):
    monkeypatch.setenv("EOD_CYQ_FORCE_ENABLE", "1")
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-07")
    called = []

    result = scheduler._collect_eod_cyq("2026-12-04")

    assert result["status"] == "not_latest_completed_session"
    assert result["latest_completed_session"] == "2026-12-07"
    assert called == []


def test_eod_turnover_rate_uses_unique_priority_and_candidate_codes(monkeypatch):
    from data_store import eod_control_state, turnover_history_adapter, turnover_history_repo

    monkeypatch.setattr(scheduler, "_completed_session_error", lambda *_args: None)
    monkeypatch.setattr(eod_control_state, "read_priority_roster", lambda: [
        {"ts_code": "600460.SH"}, {"ts_code": "000001.SZ"},
    ])
    calls = []

    def read(code, start, end, *, source=None):
        if code == "600460" and start == end == "2026-12-08" and source == "baostock":
            return [{
                "code": code, "trade_date": "2026-12-08", "turnover_rate": 2.5763,
                "source": "baostock", "unit": "pct", "as_of": "2026-12-08",
                "received_at": "2026-12-08T12:00:00+00:00",
                "contract_version": turnover_history_adapter.CONTRACT_VERSION,
            }]
        return []

    def fetch(codes, start, end, **kwargs):
        calls.append((list(codes), start, end, kwargs))
        return {
            "status": "empty", "rows": [], "per_stock": {
                code: {"status": "empty", "code": code, "source": "baostock", "unit": "pct",
                       "contract_version": turnover_history_adapter.CONTRACT_VERSION,
                       "received_at": "2026-12-08T12:00:00+00:00", "skipped_suspended": 1, "rows": []}
                for code in codes
            },
        }

    monkeypatch.setattr(turnover_history_repo, "read_turnover_series", read)
    monkeypatch.setattr(turnover_history_repo, "upsert_turnover_rows", lambda _rows: None)
    monkeypatch.setattr(turnover_history_adapter, "fetch_baostock_turnover_history_batch", fetch)
    result = scheduler._collect_eod_turnover_rate("20261208", [
        {"ts_code": "600460.SH"}, {"ts_code": "600703.SH"},
    ])

    assert result["status"] == "complete"
    assert result["trade_date"] == "2026-12-08"
    assert result["stocks_requested"] == 3
    assert result["observed"] == 1
    assert result["verified_suspended"] == 2
    assert calls == [(["000001", "600703"], "2026-12-08", "2026-12-08",
                      {"purpose": "current_review"})]


def test_eod_turnover_rate_does_not_fetch_incomplete_session(monkeypatch):
    from data_store import market_data_service

    monkeypatch.setattr(scheduler, "_completed_session_error", lambda *_args: "trade_date_not_completed")
    monkeypatch.setattr(market_data_service, "get_historical_turnover_rate",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not fetch")))

    result = scheduler._collect_eod_turnover_rate("20261209", [{"ts_code": "600460.SH"}])

    assert result == {
        "status": "not_due", "trade_date": "2026-12-09",
        "reason": "trade_date_not_completed",
    }


def test_auxiliary_flow_requires_target_day_and_triggers_eod_retry(monkeypatch):
    from data_store import data_acquisition_adapter, external_moneyflow_repo

    monkeypatch.setattr(scheduler, "_completed_session_error", lambda *_args: None)
    monkeypatch.setattr(scheduler, "_configured_eod_auxiliary_flow_codes", lambda: ["600460.SH"])
    monkeypatch.setattr(data_acquisition_adapter, "acquire_dataset", lambda *_args, **_kwargs: {
        "status": "ready", "records": [{
            "source_id": "eastmoney_efinance", "ts_code": "600460.SH",
            "trade_date": "2026-12-08",
        }],
    })
    monkeypatch.setattr(external_moneyflow_repo, "append_efinance_observations", lambda rows: {
        "inserted": len(rows), "identical_existing": 0, "candidate_rows": len(rows), "conflicts": [],
    })

    result = scheduler._collect_eastmoney_auxiliary_flow("2026-12-09")

    assert result["status"] == "partial"
    assert result["codes"][0]["target_trade_date_found"] is False
    assert result["codes"][0]["latest_trade_date"] == "2026-12-08"
    assert scheduler._has_retryable_eod_auxiliary_gap({
        "auxiliary_datasets": {"auxiliary_capital_flow": result["codes"][0]},
    })

    monkeypatch.setattr(data_acquisition_adapter, "acquire_dataset", lambda *_args, **_kwargs: {
        "status": "ready", "records": [{
            "source_id": "eastmoney_efinance", "ts_code": "600460.SH",
            "trade_date": "2026-12-09",
        }],
    })
    ready = scheduler._collect_eastmoney_auxiliary_flow("2026-12-09")
    assert ready["status"] == "ready"
    assert ready["codes"][0]["target_trade_date_found"] is True
    assert not scheduler._has_retryable_eod_auxiliary_gap({
        "auxiliary_datasets": {"auxiliary_capital_flow": ready["codes"][0]},
    })

def test_late_qfq_local_receipt_detects_non_pingan_verified_adapter(monkeypatch):
    monkeypatch.setattr(scheduler, "_latest_completed_session", lambda _now: "2026-12-14")
    shanghai = ZoneInfo("Asia/Shanghai")
    now = dt.datetime(2026, 12, 14, 22, 41, tzinfo=shanghai)
    row = _verified_qfq_row("600460", source="tencent")
    row["received_at"] = "2026-12-14T22:40:00+08:00"
    row["observation_batch_refs"][0].update({
        "batch_id": "tencent-qfq-late-1",
        "received_at": "2026-12-14T22:40:00+08:00",
        "payload_sha256": "f" * 64,
    })
    status = {
        "last_attempt_trade_date": "20261214", "attempt_day": "20261214",
        "attempt_count": 2, "state": "attempts_exhausted",
        "last_result_detail": {
            "trade_date": "20261214",
            "manifest": {"anchor_date": "20261214", "batch_cutoff_at": "2026-12-14T08:40:00Z",
                         "coverage": {"status": "blocked_data", "expected_n": 1,
                                      "unknown_status_n": 1}},
            "target_roster": [{"ts_code": "600460", "status": "active"}],
            "qfq_coverage": {"status": "retryable_gap", "retryable_missing_count": 1,
                             "complete_codes": []},
            "retry_assessment": {"retryable": True},
        },
    }
    receipt = scheduler._late_qfq_local_receipt(
        status, now,
        local_reader=lambda _code, _day, cutoff: (
            row if cutoff.astimezone(dt.timezone.utc) > dt.datetime(2026, 12, 14, 8, 40,
                                                                     tzinfo=dt.timezone.utc)
            else None
        ),
    )
    assert receipt["source"] == "verified_local_qfq_observations"
    assert receipt["status"] == "ready"
    assert receipt["verified_late_codes"] == ["600460"]
    assert receipt["signature"][0]["source"] == "tencent"
