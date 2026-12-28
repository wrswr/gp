"""Offline clock/entry-point tests. All provider data is synthetic."""
import datetime as real_dt
import json
from types import SimpleNamespace

import pytest

from data_store import eod_collector
from data_store.frozen_review_identity import read_frozen_review_identity
from scripts import eod_collector_scheduler as scheduler


class Clock(real_dt.datetime):
    current = real_dt.datetime(2026, 12, 14, 8, 30, tzinfo=real_dt.timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)


@pytest.fixture
def clock(monkeypatch):
    Clock.current = real_dt.datetime(2026, 12, 14, 8, 30, tzinfo=real_dt.timezone.utc)
    monkeypatch.setattr(eod_collector, "datetime", Clock)
    class DateModule:
        datetime = Clock

        def __getattr__(self, name):
            return getattr(real_dt, name)
    monkeypatch.setattr(scheduler, "dt", DateModule())
    from data_store import eod_snapshot
    monkeypatch.setattr(eod_snapshot, "_dt", DateModule())
    return Clock


def test_scheduled_date_and_exchange_clock(clock):
    assert scheduler._latest_completed_session(clock.current) == "2026-12-14"
    assert scheduler._should_freeze_scheduled_fetch_completion("20261214", clock.current)
    assert scheduler._should_freeze_scheduled_fetch_completion("2026-12-14", clock.current)
    assert not scheduler._should_freeze_scheduled_fetch_completion("20261211", clock.current)
    assert not scheduler._should_freeze_scheduled_fetch_completion("20260230", clock.current)
    assert not scheduler._should_freeze_scheduled_fetch_completion("20261214", clock.current.replace(tzinfo=None))
    before = real_dt.datetime.fromisoformat("2026-12-14T15:04:59+08:00")
    assert not scheduler._should_freeze_scheduled_fetch_completion("20261214", before)
    midnight = real_dt.datetime.fromisoformat("2026-12-15T00:00:00+08:00")
    assert not scheduler._should_freeze_scheduled_fetch_completion("20261214", midnight)


@pytest.mark.parametrize("scheduled,has_identity", [(True, True), (False, True), (True, False)])
def test_real_dispatch_to_snapshot_and_reader(tmp_path, monkeypatch, clock, scheduled, has_identity):
    from data_store import eod_knowledge_bridge
    day = "20261214"
    identity = {"ts_code": "600460.SH", "status": "verified_non_st", "is_st": "0",
                "identity_as_of": day, "source": "sina",
                "source_contract_id": "sina-exact-date-quote-identity-v1",
                "received_at": clock.current.isoformat(), "response_sha256": "a" * 64}
    roster = [{"ts_code": "600460.SH", "status": "active", "source": "fixture"}]
    monkeypatch.setenv("EOD_OUTPUT_ROOT", str(tmp_path / "snapshots"))
    monkeypatch.setenv("EOD_REQUEST_LEDGER_PATH", str(tmp_path / "requests.jsonl"))
    monkeypatch.setattr(scheduler, "_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "read_worker_status", lambda: {})
    monkeypatch.setattr(scheduler, "resolve_expected_roster", lambda day: (roster, {}))
    monkeypatch.setattr(scheduler, "collector_preflight", lambda: [])
    for name in ("_collect_full_market_daily", "_collect_eod_turnover_rate",
                 "_collect_stock_news", "_collect_unlock_schedule_eod",
                 "_persist_market_daily", "record_forward_ledger_from_eod_result"):
        monkeypatch.setattr(scheduler, name, lambda *a, **kw: {})
    monkeypatch.setattr(scheduler, "_with_label_maturity", lambda day, result: result)
    monkeypatch.setattr(scheduler, "_eod_retry_assessment", lambda result: {"retryable": False})
    monkeypatch.setattr(eod_knowledge_bridge, "publish_to_shared_knowledge_graph", lambda path: {})
    def fetch(*args, **kwargs):
        def rows():
            clock.current += real_dt.timedelta(microseconds=1)
            yield {"ts_code": "600460.SH", "trade_date": day, "close": 10}
        return {"rows": rows(), "params": {"trade_date": day, "st_checks": [identity] if has_identity else []},
                "source_id": "sina", "source_contract_id": "fixture-daily-v1",
                "permission_status": "verified", "required_fields_status": "ready"}
    monkeypatch.setattr(scheduler, "_fetch_daily", fetch)
    append = eod_collector.append_request_record
    def delayed_append(*args, **kwargs):
        clock.current += real_dt.timedelta(seconds=5)
        return append(*args, **kwargs)
    monkeypatch.setattr(eod_collector, "append_request_record", delayed_append)
    result = scheduler.dispatch_eod_attempt(day, {}, scheduled=True) if scheduled else scheduler.run_once(day)
    manifest = result["manifest"]
    assert manifest["status"] == ("ready" if has_identity else "blocked_data")
    assert manifest["batch_cutoff_at"] == result["request_record"]["finished_at"]
    loaded = read_frozen_review_identity(day, clock.current.isoformat(),
        snapshot_root=tmp_path / "snapshots", request_ledger=tmp_path / "requests.jsonl")
    assert loaded["status"] == ("ready" if has_identity else "unavailable")
    if has_identity:
        assert len(loaded["rows"]) == 1
        from data_store.eod_snapshot import sha256_json
        manifest_path = (tmp_path / "snapshots" / day / manifest["snapshot_id"] / "manifest.json")
        legacy_manifest = dict(manifest)
        legacy_manifest.pop("calendar_file_sha256", None)
        core_keys = ("anchor_date", "batch_cutoff_at", "source_id", "source_contract_id",
                     "source_revision", "adjustment_version", "calendar_sha256",
                     "expected_roster_sha256", "input_sha256", "request_keys", "code_version")
        legacy_manifest["snapshot_id"] = sha256_json({key: legacy_manifest[key] for key in core_keys})
        manifest_path.write_text(json.dumps(legacy_manifest, ensure_ascii=False), encoding="utf-8")
        legacy_loaded = read_frozen_review_identity(
            day, clock.current.isoformat(), snapshot_root=tmp_path / "snapshots",
            request_ledger=tmp_path / "requests.jsonl",
        )
        assert legacy_loaded["status"] == "ready"
    else:
        assert manifest["coverage"]["identity_evidence_valid_n"] == 0
        assert loaded["reason"] == "selected_snapshot_not_ready"


def test_fixed_cutoff_one_microsecond_late_and_missing_identity(tmp_path, clock):
    cutoff = clock.current
    clock.current += real_dt.timedelta(microseconds=1)
    result = eod_collector.collect_eod_snapshot(
        anchor_date="20261214", batch_cutoff_at=cutoff,
        expected_roster=[{"ts_code": "600460.SH"}],
        fetch_daily=lambda day: [{"ts_code": "600460.SH", "trade_date": day, "close": 10}],
        output_root=tmp_path, source_id="sina", source_contract_id="fixture",
        source_revision="test", adjustment_version="raw", code_version="test",
        permission_status="verified", request_ledger_path=tmp_path / "requests.jsonl")
    assert result["status"] == "blocked_data"
    assert "response_received_after_explicit_cutoff" in result["manifest"]["failures"]
    assert result["manifest"]["coverage"]["identity_evidence_valid_n"] == 0


def test_scheduled_fetch_crossing_shanghai_midnight_is_rejected(tmp_path, clock):
    clock.current = real_dt.datetime.fromisoformat("2026-12-14T23:59:59+08:00")
    def rows(day):
        clock.current += real_dt.timedelta(seconds=2)
        return []
    with pytest.raises(ValueError, match="current_completed_session"):
        eod_collector.collect_eod_snapshot(
            anchor_date="20261214", batch_cutoff_at=clock.current,
            expected_roster=[], fetch_daily=rows, output_root=tmp_path,
            source_id="sina", source_contract_id="fixture", source_revision="test",
            adjustment_version="raw", code_version="test", freeze_at_fetch_completion=True)


@pytest.mark.parametrize("case", ["late", "on_time_partial", "scheduled"])
def test_real_persistence_and_publication_cutoff(tmp_path, monkeypatch, clock, case):
    from data_store import eod_knowledge_bridge, market_data_service, market_snapshot_repo
    from data_store.eod_snapshot import response_within_frozen_cutoff, read_snapshot_rows, EODSnapshotError
    calls = {"upsert": 0, "research_cache": 0, "kg": 0, "forward_gate": 0,
             "forward_write": 0, "auxiliary_processing": 0}
    day = "20261214"
    if case == "late":
        # A next-day replay keeps its original explicit cutoff. Its response
        # arriving after that cutoff must remain blocked.
        clock.current = real_dt.datetime.fromisoformat("2026-12-15T00:30:00+08:00")
    identity = {"ts_code": "600460.SH", "status": "verified_non_st", "is_st": "0",
                "identity_as_of": day, "source": "sina",
                "source_contract_id": "sina-exact-date-quote-identity-v1",
                "received_at": clock.current.isoformat(), "response_sha256": "a" * 64}
    row = {"ts_code": "600460.SH", "trade_date": day, "source_id": "sina",
           "adjustment_contract": {"adjustment_mode": "raw", "basis_reference_status": "known",
                                   "basis_reference": "unadjusted"},
           "open": 10, "high": 11, "low": 9, "close": 10, "volume": 10000, "amount": 100000}
    monkeypatch.setenv("EOD_OUTPUT_ROOT", str(tmp_path / "snapshots"))
    monkeypatch.setenv("EOD_REQUEST_LEDGER_PATH", str(tmp_path / "requests.jsonl"))
    monkeypatch.setenv("EOD_PERSIST_NORMALIZED", "1")
    monkeypatch.setattr(scheduler, "_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "read_worker_status", lambda: {})
    monkeypatch.setattr(scheduler, "resolve_expected_roster",
                        lambda day: ([{"ts_code": "600460.SH", "status": "active"}], {}))
    monkeypatch.setattr(scheduler, "collector_preflight", lambda: [])
    for name in ("_collect_full_market_daily", "_collect_eod_turnover_rate",
                 "_collect_stock_news", "_collect_unlock_schedule_eod"):
        monkeypatch.setattr(scheduler, name, lambda *a, **kw: {})
    def auxiliary(day, result):
        calls["auxiliary_processing"] += 1
        return result
    monkeypatch.setattr(scheduler, "_with_label_maturity", auxiliary)
    monkeypatch.setattr(scheduler, "_eod_retry_assessment", lambda result: {"retryable": False})
    def upsert(frame):
        calls["upsert"] += 1
        return len(frame)
    def publish(rows):
        calls["research_cache"] += 1
        return {"written_rows": len(rows)}
    def kg(path):
        calls["kg"] += 1
        return {"status": "ready"}
    original_forward = scheduler.record_forward_ledger_from_eod_result
    def forward(result):
        calls["forward_gate"] += 1
        return original_forward(result, generated_at=clock.current.isoformat())
    from analysis import forward_ledger
    def forward_write(*args, **kwargs):
        calls["forward_write"] += 1
        raise AssertionError("fixture has no complete QFQ cohort")
    monkeypatch.setattr(forward_ledger, "record_forward_snapshot", forward_write)
    monkeypatch.setattr(market_snapshot_repo, "upsert_daily_df", upsert)
    monkeypatch.setattr(market_data_service, "publish_eod_rows", publish)
    monkeypatch.setattr(eod_knowledge_bridge, "publish_to_shared_knowledge_graph", kg)
    monkeypatch.setattr(eod_knowledge_bridge, "record_scheduled_snapshot_not_attempted",
                        lambda *a, **kw: {"bridge_status": "not_attempted", "receipt": {"persisted": True}})
    monkeypatch.setattr(scheduler, "record_forward_ledger_from_eod_result", forward)
    def fetch(*a, **kw):
        def rows():
            if case == "late":
                clock.current += real_dt.timedelta(microseconds=1)
            yield row
            if case == "on_time_partial":
                yield {"ts_code": "600576.SH", "trade_date": day, "close": 10}
        return {"rows": rows(), "params": {"trade_date": day, "st_checks": [identity]},
                "source_id": "sina", "source_contract_id": "fixture-daily-v1",
                "permission_status": "verified", "required_fields_status": "ready"}
    monkeypatch.setattr(scheduler, "_fetch_daily", fetch)
    result = scheduler.dispatch_eod_attempt(day, {}, scheduled=True) if case == "scheduled" else scheduler.run_once(day)
    manifest = result["manifest"]
    assert (tmp_path / "requests.jsonl").is_file()
    assert (tmp_path / "snapshots" / day / manifest["snapshot_id"] / "raw" / "daily.json").is_file()
    assert response_within_frozen_cutoff(manifest, result["request_record"]) == (case != "late")
    if case == "late":
        assert manifest["response_cutoff_status"] == "after_cutoff"
        assert result["persistence"]["status"] == "blocked_after_cutoff"
        assert result["forward_ledger"]["inserted"] == 0
        assert calls == {"upsert": 0, "research_cache": 0, "kg": 0, "forward_gate": 0,
                         "forward_write": 0, "auxiliary_processing": 0}
        assert scheduler._persist_market_daily([row], manifest, day=day, output_root=tmp_path)["written_rows"] == 0
        with pytest.raises(EODSnapshotError):
            read_snapshot_rows(result["manifest_path"])
    else:
        assert manifest["status"] == ("partial" if case == "on_time_partial" else "ready")
        assert result["persistence"]["written_rows"] == 1
        assert calls["upsert"] == calls["research_cache"] == 1
        assert calls["kg"] == int(case == "scheduled")
        assert calls["auxiliary_processing"] == 1
        assert calls["forward_gate"] == 1 and calls["forward_write"] == 0
        assert result["forward_ledger"]["ok"] is False
