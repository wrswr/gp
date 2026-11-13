from __future__ import annotations

import datetime as dt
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


def _expected(*statuses: tuple[str, str, str]):
    return [{"ts_code": code, "status": status, "status_available_at": asof} for code, status, asof in statuses]


def _rows(*codes: str, day: str = "20261110"):
    return [{"ts_code": code, "trade_date": day, "close": 10.0} for code in codes]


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
        _expected(("000001.SZ", "active", "2026-11-10T08:00:00Z"), ("000002.SZ", "active", "2026-11-10T08:00:00Z")),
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


def test_manifest_permission_and_immutable_write(tmp_path):
    coverage = {"status": "ready", "expected_n": 1, "observed_n": 1}
    manifest = build_eod_manifest(
        "20261110", "2026-11-10T08:00:00Z", source_id="tushare", source_contract_id="tushare-daily-v1",
        source_revision="2026-11-01", adjustment_version="none", calendar_sha256="0" * 64,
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


def test_collector_writes_raw_manifest_and_ledger(tmp_path):
    result = collect_eod_snapshot(
        anchor_date="20261110", batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=_expected(("000001.SZ", "active", "2026-11-10T07:00:00Z")),
        fetch_daily=lambda day: _rows("000001.SZ", day=day), output_root=tmp_path / "snapshots",
        source_id="synthetic", source_contract_id="synthetic-daily-v1", source_revision="test-1",
        adjustment_version="none", code_version="test", permission_status="verified",
        request_ledger_path=tmp_path / "ledger" / "requests.jsonl",
    )
    assert result["status"] == "ready"
    assert read_manifest(result["manifest_path"])["formal_chain_touched"] is False
    assert (tmp_path / "ledger" / "requests.jsonl").read_text(encoding="utf-8").count("\n") == 1
    assert json.loads((tmp_path / "snapshots" / "20261110" / result["manifest"]["snapshot_id"] / "raw" / "daily.json").read_text(encoding="utf-8"))[0]["ts_code"] == "000001.SZ"
    loaded = read_snapshot_rows(result["manifest_path"])
    assert loaded["read_only"] is True and loaded["rows"][0]["ts_code"] == "000001.SZ"


def test_daily_history_reader_prefers_immutable_snapshot_and_keeps_unverified_status(tmp_path):
    root = tmp_path / "snapshots"
    result = collect_eod_snapshot(
        anchor_date="20261110", batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=_expected(("000001.SZ", "active", "2026-11-10T07:00:00Z")),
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


def test_daily_history_reader_applies_as_of_and_deduplicates_days(tmp_path):
    root = tmp_path / "snapshots"
    for day, close in (("20261109", 9.5), ("20261110", 10.5)):
        collect_eod_snapshot(
            anchor_date=day, batch_cutoff_at=f"{day[:4]}-{day[4:6]}-{day[6:]}T08:00:00Z",
            expected_roster=_expected(("000001.SZ", "active", "2026-11-01T07:00:00Z")),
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

