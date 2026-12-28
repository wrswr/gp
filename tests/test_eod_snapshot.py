from __future__ import annotations

import datetime as dt
import hashlib
import json

import pytest

from data_store.eod_collector import collect_eod_snapshot
from data_store.eod_history_reader import read_daily_snapshot_history
from data_store.eod_snapshot import (
    EODSnapshotConflict,
    append_request_record,
    build_eod_manifest,
    build_request_record,
    read_manifest,
    read_snapshot_rows,
    validate_expected_roster,
    write_immutable_manifest,
)


UTC = dt.timezone.utc


@pytest.fixture
def historical_receipt_clock(monkeypatch):
    """Synthetic responses are received at the fixture's historical cutoff."""
    from data_store import eod_collector

    class FixtureClock(dt.datetime):
        current = dt.datetime(2026, 11, 10, 8, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)

    monkeypatch.setattr(eod_collector, "datetime", FixtureClock)
    return FixtureClock


def _expected(*statuses: tuple[str, str, str], identity_as_of: str | None = None):
    rows = []
    for code, status, asof in statuses:
        evidence_day = identity_as_of or (str(asof or "")[:10].replace("-", ""))
        identity_status = {
            "active": "verified_non_st",
            "tradable": "verified_non_st",
            "normal": "verified_non_st",
            "suspended": "suspended",
            "delisted": "delisted",
            "not_listed": "not_listed",
            "st_excluded": "excluded_st",
        }.get(status, "unknown")
        rows.append({
            "ts_code": code,
            "status": status,
            "identity_status": identity_status,
            "security_status": status if status in {"active", "suspended", "delisted", "not_listed"} else "",
            "is_st": "1" if status == "st_excluded" else "0" if identity_status == "verified_non_st" else "",
            "identity_as_of": evidence_day,
            "received_at": asof,
            "status_source": "fixture_source" if asof else "",
            "status_contract_id": "fixture-identity-v1" if asof else "",
            "response_sha256": "a" * 64 if asof else "",
        })
    return rows


def _rows(*codes: str, day: str = "20261110"):
    return [{"ts_code": code, "trade_date": day, "close": 10.0} for code in codes]


def _identity_check(code: str, day: str, received_at: str):
    return {
        "ts_code": code, "status": "verified_non_st", "is_st": "0",
        "source": "tushare", "source_contract_id": "tushare-pro-stock-st-dated-v1",
        "identity_as_of": day, "received_at": received_at,
        "response_sha256": "c" * 64,
    }


def test_roster_ready_uses_expected_status_not_fixed_1000_threshold():
    result = validate_expected_roster(
        _expected(("000001.SZ", "active", "2026-11-10T08:00:00Z"), ("000002.SZ", "suspended", "2026-11-10T08:00:00Z")),
        _rows("000001.SZ"),
        anchor_date="2026-11-10",
        batch_cutoff_at="2026-11-10T16:00:00+08:00",
    )
    assert result["status"] == "ready"
    assert result["expected_n"] == 2 and result["known_excluded_n"] == 1


def test_missing_active_is_partial_and_never_ready():
    result = validate_expected_roster(
        _expected(("000001.SZ", "active", "2026-11-10T08:00:00Z"), ("000002.SZ", "active", "2026-11-10T08:00:00Z"), identity_as_of="20261110"),
        _rows("000001.SZ"),
        anchor_date="20261110",
        batch_cutoff_at="2026-11-10T08:00:00Z",
    )
    assert result["status"] == "partial"
    assert result["missing_active_codes"] == ["000002.SZ"]


def test_unknown_status_blocks_data_even_if_row_exists():
    result = validate_expected_roster(
        _expected(("000001.SZ", "unknown", "")),
        _rows("000001.SZ"),
        anchor_date="20261110",
        batch_cutoff_at="2026-11-10T08:00:00Z",
    )
    assert result["status"] == "blocked_data"
    assert result["unknown_status_n"] == 1


def test_user_roster_active_flag_without_source_evidence_is_not_accepted():
    result = validate_expected_roster(
        [{"ts_code": "000001.SZ", "status": "active", "source": "portfolio_screenshot"}],
        _rows("000001.SZ"),
        anchor_date="20261110",
        batch_cutoff_at="2026-11-10T08:00:00Z",
    )
    assert result["status"] == "blocked_data"
    assert result["unknown_status_codes"] == ["000001.SZ"]
    assert result["identity_evidence_errors_by_code"]["000001.SZ"] == ["identity_evidence_missing"]
    assert result["identity_evidence_retryability_by_code"]["000001.SZ"] == {
        "retryable_with_new_batch": True,
        "retryable_reasons": ["identity_evidence_missing"],
        "integrity_reasons": [],
    }


def test_identity_evidence_after_cutoff_blocks_snapshot():
    result = validate_expected_roster(
        _expected(("000001.SZ", "active", "2026-11-10T08:00:01Z"), identity_as_of="20261110"),
        _rows("000001.SZ"),
        anchor_date="20261110",
        batch_cutoff_at="2026-11-10T08:00:00Z",
    )
    assert result["status"] == "blocked_data"
    assert result["identity_evidence_errors_by_code"]["000001.SZ"] == ["identity_evidence_received_after_cutoff"]
    assert result["identity_evidence_retryability_by_code"]["000001.SZ"]["retryable_with_new_batch"] is True


def test_identity_evidence_code_date_and_hash_are_bound_to_expected_security():
    evidence = _expected(("000002.SZ", "active", "2026-11-10T07:00:00Z"), identity_as_of="20261109")[0]
    evidence["ts_code"] = "000001.SZ"
    evidence["status_evidence_ts_code"] = "000002.SZ"
    evidence["response_sha256"] = "bad"
    result = validate_expected_roster(
        [{"ts_code": "000001.SZ", "status": "active"}],
        _rows("000001.SZ"),
        anchor_date="20261110",
        batch_cutoff_at="2026-11-10T08:00:00Z",
        identity_evidence=[evidence],
    )
    assert result["status"] == "blocked_data"
    assert set(result["identity_evidence_errors_by_code"]["000001.SZ"]) == {
        "identity_evidence_code_mismatch", "identity_evidence_date_mismatch", "identity_evidence_hash_invalid",
    }
    retryability = result["identity_evidence_retryability_by_code"]["000001.SZ"]
    assert retryability["retryable_with_new_batch"] is False
    assert retryability["integrity_reasons"] == [
        "identity_evidence_code_mismatch", "identity_evidence_date_mismatch", "identity_evidence_hash_invalid",
    ]


def test_duplicate_or_unexpected_rows_block_or_partial():
    result = validate_expected_roster(
        _expected(("000001.SZ", "active", "2026-11-10T08:00:00Z")),
        _rows("000001.SZ", "000001.SZ", "000003.SZ"),
        anchor_date="20261110",
        batch_cutoff_at="2026-11-10T08:00:00Z",
    )
    assert result["status"] == "blocked_data"
    assert result["duplicate_observed_n"] == 1 and result["unexpected_n"] == 1


def test_request_ledger_is_idempotent_and_conflict_safe(tmp_path):
    path = tmp_path / "requests.jsonl"
    args = dict(
        provider="tushare", endpoint="daily", params={"trade_date": "20261110"},
        started_at="2026-11-10T08:00:00Z", finished_at="2026-11-10T08:00:01Z", status="success",
    )
    first = build_request_record(**args)
    assert append_request_record(path, first) is True
    assert append_request_record(path, first) is False
    changed = dict(first, returned_rows=99)
    with pytest.raises(EODSnapshotConflict):
        append_request_record(path, changed)

    retry_args = dict(args)
    retry_args["started_at"] = "2026-11-10T08:00:02Z"
    retry_args["finished_at"] = "2026-11-10T08:00:03Z"
    retry_args["status"] = "success"
    retry_args["returned_rows"] = 1
    retry = build_request_record(**retry_args)
    assert retry["request_key"] != first["request_key"]
    assert append_request_record(path, retry) is True
    assert append_request_record(path, retry) is False

    same_start_retry_args = dict(args)
    same_start_retry_args["finished_at"] = "2026-11-10T08:00:04Z"
    same_start_retry_args["status"] = "not_ready"
    same_start_retry_args["returned_rows"] = 0
    same_start_retry = build_request_record(**same_start_retry_args)
    assert same_start_retry["request_key"] != first["request_key"]
    assert append_request_record(path, same_start_retry) is True


def test_manifest_permission_and_immutable_write(tmp_path):
    coverage = {"status": "ready", "expected_n": 1, "observed_n": 1}
    manifest = build_eod_manifest(
        "20261110", "2026-11-10T08:00:00Z", source_id="tushare", source_contract_id="tushare-daily-v1",
        source_revision="2026-11-01", adjustment_version="none",
        calendar_sha256=hashlib.sha256(b"calendar-fixture").hexdigest(),
        expected_roster_sha256="1" * 64, input_sha256="2" * 64, coverage=coverage, request_keys=["r1"],
        code_version="test", permission_status="unknown", required_fields_status="ready",
    )
    assert manifest["status"] == "blocked_permission"
    path = write_immutable_manifest(tmp_path, manifest)
    assert read_manifest(path)["snapshot_id"] == manifest["snapshot_id"]
    assert write_immutable_manifest(tmp_path, manifest) == path
    changed = dict(manifest, failures=["different"])
    with pytest.raises(EODSnapshotConflict):
        write_immutable_manifest(tmp_path, changed)


def test_collector_writes_raw_manifest_and_ledger(tmp_path, historical_receipt_clock):
    from data_store import official_calendar

    result = collect_eod_snapshot(
        anchor_date="20261110", batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=_expected(("000001.SZ", "active", "2026-11-10T07:00:00Z"), identity_as_of="20261110"),
        fetch_daily=lambda day: _rows("000001.SZ", day=day), output_root=tmp_path / "snapshots",
        source_id="synthetic", source_contract_id="synthetic-daily-v1", source_revision="test-1",
        adjustment_version="none", code_version="test", permission_status="verified",
        request_ledger_path=tmp_path / "ledger" / "requests.jsonl",
        persist_daily=lambda rows, manifest: {"status": "written", "written_rows": len(rows)},
    )
    assert result["status"] == "ready"
    manifest = read_manifest(result["manifest_path"])
    assert manifest["formal_chain_touched"] is False
    assert manifest["calendar_sha256"] != "0" * 64
    schedule = json.loads(official_calendar.SCHEDULE.read_text(encoding="utf-8"))
    assert manifest["calendar_version"] == schedule["version"]
    assert manifest["calendar_file_sha256"] == hashlib.sha256(
        official_calendar.SCHEDULE.read_bytes()
    ).hexdigest()
    assert manifest["persistence"]["written_rows"] == 1
    assert (tmp_path / "ledger" / "requests.jsonl").read_text(encoding="utf-8").count("\n") == 1
    assert json.loads((tmp_path / "snapshots" / "20261110" / result["manifest"]["snapshot_id"] / "raw" / "daily.json").read_text(encoding="utf-8"))[0]["ts_code"] == "000001.SZ"
    loaded = read_snapshot_rows(result["manifest_path"])
    assert loaded["read_only"] is True and loaded["rows"][0]["ts_code"] == "000001.SZ"


def test_current_calendar_config_does_not_rewrite_historical_manifest(tmp_path, historical_receipt_clock):
    from data_store import official_calendar

    old = build_eod_manifest(
        "20261110", "2026-11-10T08:00:00Z", source_id="synthetic",
        source_contract_id="synthetic-daily-v1", source_revision="test-old",
        adjustment_version="none", calendar_sha256=hashlib.sha256(b"old-calendar-row").hexdigest(),
        expected_roster_sha256="1" * 64, input_sha256="2" * 64,
        coverage={"status": "ready", "expected_n": 1, "observed_n": 1},
        request_keys=["old-request"], code_version="test-old",
        permission_status="verified", required_fields_status="ready",
    )
    old["calendar_version"] = "sse-announced-2024-2027-partial-v1"
    old_path = write_immutable_manifest(tmp_path / "old", old)
    original_bytes = old_path.read_bytes()

    current = collect_eod_snapshot(
        anchor_date="20261110", batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=_expected(("000001.SZ", "active", "2026-11-10T07:00:00Z"), identity_as_of="20261110"),
        fetch_daily=lambda day: _rows("000001.SZ", day=day), output_root=tmp_path / "current",
        source_id="synthetic", source_contract_id="synthetic-daily-v1", source_revision="test-new",
        adjustment_version="none", code_version="test-new", permission_status="verified",
    )

    read_back = read_manifest(old_path)
    current_manifest = read_manifest(current["manifest_path"])
    assert current_manifest["calendar_version"] == json.loads(
        official_calendar.SCHEDULE.read_text(encoding="utf-8")
    )["version"]
    assert read_back["calendar_version"] == "sse-announced-2024-2027-partial-v1"
    assert read_back["calendar_sha256"] == hashlib.sha256(b"old-calendar-row").hexdigest()
    assert old_path.read_bytes() == original_bytes


def test_same_day_explicit_pit_cutoff_is_never_extended_for_late_identity(tmp_path, historical_receipt_clock):
    from zoneinfo import ZoneInfo

    now = historical_receipt_clock.current.astimezone(ZoneInfo("Asia/Shanghai"))
    day = now.strftime("%Y%m%d")
    received_at = (now - dt.timedelta(seconds=1)).isoformat()
    cutoff = now - dt.timedelta(seconds=2)
    result = collect_eod_snapshot(
        anchor_date=day, batch_cutoff_at=cutoff,
        expected_roster=[{"ts_code": "000001.SZ", "status": "active", "source": "portfolio_screenshot"}],
        fetch_daily=lambda target: {
            "rows": _rows("000001.SZ", day=target),
            "params": {"st_checks": [_identity_check("000001.SZ", day, received_at)]},
            "source_id": "tushare", "source_contract_id": "tushare-pro-daily-batch-v1",
            "permission_status": "verified", "required_fields_status": "ready",
        },
        output_root=tmp_path / "snapshots", source_id="synthetic", source_contract_id="unverified",
        source_revision="test", adjustment_version="raw", code_version="test",
        permission_status="verified",
    )
    assert result["status"] == "blocked_data"
    assert result["manifest"]["coverage"]["identity_evidence_errors_by_code"]["000001.SZ"] == [
        "identity_evidence_received_after_cutoff",
    ]
    assert result["manifest"]["batch_cutoff_at"] == cutoff.astimezone(UTC).isoformat().replace("+00:00", "Z")


def test_identity_from_source_details_is_persisted_verbatim_for_replay(tmp_path, historical_receipt_clock):
    day = "20261110"
    evidence = _identity_check("000001.SZ", day, "2026-11-10T07:00:00Z")
    result = collect_eod_snapshot(
        anchor_date=day, batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=[{"ts_code": "000001.SZ", "status": "active"}],
        fetch_daily=lambda target: {
            "rows": _rows("000001.SZ", day=target),
            "params": {"trade_date": target},
            "source_details": {"security_identity_checks": [evidence]},
            "source_id": "tushare_batch", "source_contract_id": "tushare-pro-daily-batch-v1",
            "permission_status": "verified", "required_fields_status": "ready",
        },
        output_root=tmp_path / "snapshots", source_id="multi_source",
        source_contract_id="unverified", source_revision="test", adjustment_version="raw",
        code_version="test", permission_status="verified",
    )
    assert result["status"] == "ready"
    params = result["request_record"]["params"]
    assert params["st_checks"] == [evidence]
    assert params["security_identity_checks"] == [evidence]
    assert params["source_details_security_identity_checks"] == [evidence]
    assert result["manifest"]["coverage"]["identity_evidence_valid_n"] == 1


def test_conflicting_identity_aliases_block_and_remain_in_request_record(tmp_path):
    day = "20261110"
    non_st = _identity_check("000001.SZ", day, "2026-11-10T07:00:00Z")
    st = {
        **non_st, "status": "excluded_st", "is_st": "1",
        "source": "tushare", "source_contract_id": "tushare-pro-stock-st-dated-v1",
        "response_sha256": "d" * 64,
    }
    result = collect_eod_snapshot(
        anchor_date=day, batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=[{"ts_code": "000001.SZ", "status": "active"}],
        fetch_daily=lambda target: {
            "rows": _rows("000001.SZ", day=target),
            "params": {"trade_date": target, "st_checks": [non_st],
                       "security_identity_checks": [st]},
        },
        output_root=tmp_path / "snapshots", source_id="tushare_batch",
        source_contract_id="tushare-pro-daily-batch-v1", source_revision="test",
        adjustment_version="raw", code_version="test", permission_status="verified",
        required_fields_status="ready",
    )
    assert result["status"] == "blocked_data"
    assert result["manifest"]["coverage"]["identity_evidence_conflict_codes"] == ["000001.SZ"]
    assert result["request_record"]["params"]["st_checks"] == [non_st]
    assert result["request_record"]["params"]["security_identity_checks"] == [st]


def test_identity_alias_order_equivalence_is_allowed_but_duplicate_and_malformed_rows_block(tmp_path):
    from data_store.eod_snapshot import resolve_identity_evidence

    first = _identity_check("000001.SZ", "20261110", "2026-11-10T07:00:00Z")
    second = _identity_check("000002.SZ", "20261110", "2026-11-10T07:00:00Z")
    equivalent = resolve_identity_evidence(
        {"st_checks": [first, second], "security_identity_checks": [second, first]},
    )
    assert equivalent["conflict_codes"] == []
    assert equivalent["duplicate_codes"] == []
    assert {row["ts_code"] for row in equivalent["rows"]} == {"000001.SZ", "000002.SZ"}

    duplicate = collect_eod_snapshot(
        anchor_date="20261110", batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=[{"ts_code": "000001.SZ", "status": "active"}],
        fetch_daily=lambda target: {
            "rows": _rows("000001.SZ", day=target),
            "params": {"trade_date": target, "st_checks": [first, first]},
        },
        output_root=tmp_path / "duplicate", source_id="tushare_batch",
        source_contract_id="tushare-pro-daily-batch-v1", source_revision="test",
        adjustment_version="raw", code_version="test", permission_status="verified",
        required_fields_status="ready",
    )
    assert duplicate["status"] == "blocked_data"
    assert duplicate["manifest"]["coverage"]["identity_evidence_duplicate_codes"] == ["000001.SZ"]
    assert len(duplicate["request_record"]["params"]["st_checks"]) == 2

    malformed = collect_eod_snapshot(
        anchor_date="20261110", batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=[{"ts_code": "000001.SZ", "status": "active"}],
        fetch_daily=lambda target: {
            "rows": _rows("000001.SZ", day=target),
            "params": {"trade_date": target, "st_checks": [first, "not-an-evidence-row"]},
        },
        output_root=tmp_path / "malformed", source_id="tushare_batch",
        source_contract_id="tushare-pro-daily-batch-v1", source_revision="test",
        adjustment_version="raw", code_version="test", permission_status="verified",
        required_fields_status="ready",
    )
    assert malformed["status"] == "blocked_data"
    assert malformed["manifest"]["coverage"]["identity_evidence_malformed_rows"]
    assert malformed["request_record"]["params"]["st_checks"][1] == "not-an-evidence-row"


def test_scheduler_freezes_today_at_real_fetch_completion_only_when_explicit(tmp_path, historical_receipt_clock):
    from zoneinfo import ZoneInfo

    now = historical_receipt_clock.current.astimezone(ZoneInfo("Asia/Shanghai"))
    day = now.strftime("%Y%m%d")
    received_at = (now - dt.timedelta(seconds=1)).isoformat()
    result = collect_eod_snapshot(
        anchor_date=day, batch_cutoff_at=now - dt.timedelta(seconds=5),
        expected_roster=[{"ts_code": "000001.SZ", "status": "active", "source": "portfolio_screenshot"}],
        fetch_daily=lambda target: {
            "rows": _rows("000001.SZ", day=target),
            "params": {"st_checks": [_identity_check("000001.SZ", day, received_at)]},
            "source_id": "tushare", "source_contract_id": "tushare-pro-daily-batch-v1",
            "permission_status": "verified", "required_fields_status": "ready",
        },
        output_root=tmp_path / "snapshots", source_id="synthetic", source_contract_id="unverified",
        source_revision="test", adjustment_version="raw", code_version="test",
        permission_status="verified", freeze_at_fetch_completion=True,
    )
    assert result["status"] == "ready"
    assert result["manifest"]["coverage"]["identity_evidence_valid_n"] == 1
    assert result["request_record"]["params"]["freeze_cutoff_policy"] == "actual_fetch_completion_for_current_session"


def test_build_manifest_rejects_placeholder_calendar_fingerprint():
    with pytest.raises(ValueError, match="calendar_sha256_missing_or_placeholder"):
        build_eod_manifest(
            "20261110", "2026-11-10T08:00:00Z", source_id="tushare",
            source_contract_id="tushare-daily-v1", source_revision="2026-11-01",
            adjustment_version="raw", calendar_sha256="0" * 64,
            expected_roster_sha256="1" * 64, input_sha256="2" * 64,
            coverage={"status": "ready"}, request_keys=["r1"], code_version="test",
            permission_status="verified", required_fields_status="ready",
        )


def test_empty_unverified_batch_is_classified_as_data_blocked():
    manifest = build_eod_manifest(
        "20261110", "2026-11-10T08:00:00Z", source_id="multi_source",
        source_contract_id="unverified", source_revision="test", adjustment_version="unknown",
        calendar_sha256=hashlib.sha256(b"calendar-fixture").hexdigest(),
        expected_roster_sha256="1" * 64, input_sha256="2" * 64,
        coverage={"status": "blocked_data", "expected_n": 1, "observed_n": 0},
        request_keys=["r1"], code_version="test", permission_status="unknown",
        required_fields_status="unavailable",
    )
    assert manifest["status"] == "blocked_data"


def test_daily_history_reader_prefers_immutable_snapshot_and_keeps_unverified_status(tmp_path, historical_receipt_clock):
    root = tmp_path / "snapshots"
    result = collect_eod_snapshot(
        anchor_date="20261110", batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=_expected(("000001.SZ", "active", "2026-11-10T07:00:00Z"), identity_as_of="20261110"),
        fetch_daily=lambda day: [{"ts_code": "000001.SZ", "trade_date": day,
                                  "open": 10, "high": 11, "low": 9, "close": 10.5}],
        output_root=root, source_id="synthetic", source_contract_id="synthetic-daily-v1",
        source_revision="test-1", adjustment_version="none", code_version="test",
        permission_status="unknown",
    )
    assert result["status"] == "blocked_permission"
    loaded = read_daily_snapshot_history("000001.SZ", root=root)
    assert loaded is not None
    assert loaded["records"][0]["close"] == 10.5
    assert loaded["records"][0]["volume"] is None
    assert loaded["records"][0]["amount"] is None
    assert loaded["records"][0]["pct_chg"] is None
    assert loaded["source"] == "eod_snapshot"
    assert loaded["formal_usable_for_prediction"] is False
    assert loaded["provenance_status"] == "daily_snapshot_unverified"


def test_daily_history_reader_applies_as_of_and_deduplicates_days(tmp_path, historical_receipt_clock):
    root = tmp_path / "snapshots"
    for day, close in (("20261109", 9.5), ("20261110", 10.5)):
        historical_receipt_clock.current = dt.datetime.strptime(day, "%Y%m%d").replace(
            hour=8, tzinfo=UTC
        )
        collect_eod_snapshot(
            anchor_date=day, batch_cutoff_at=f"{day[:4]}-{day[4:6]}-{day[6:]}T08:00:00Z",
            expected_roster=_expected(("000001.SZ", "active", f"{day[:4]}-{day[4:6]}-{day[6:]}T07:00:00Z"), identity_as_of=day),
            fetch_daily=lambda anchor, close=close: [{
                "ts_code": "000001.SZ", "trade_date": anchor, "open": close,
                "high": close + 1, "low": close - 1, "close": close,
            }],
            output_root=root, source_id="synthetic", source_contract_id="synthetic-daily-v1",
            source_revision="test-1", adjustment_version="none", code_version="test",
            permission_status="verified",
        )
    loaded = read_daily_snapshot_history("000001.SZ", root=root, as_of="2026-11-09")
    assert loaded is not None
    assert [row["date"] for row in loaded["records"]] == ["2026-11-09"]
    assert loaded["formal_usable_for_prediction"] is True

