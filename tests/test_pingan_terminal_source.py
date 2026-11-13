from __future__ import annotations

import csv
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from data_store.pingan_terminal_source import (
    PingAnExportError,
    fetch_daily_pingan_terminal,
    import_pending_eod_batches,
    parse_terminal_exports,
    _resolve_volume_and_amount,
)
from data_store import pingan_terminal_source
from data_store import daily_source_preferences
from data_store.eod_control_state import configured_collection_sources


def _export(path: Path, rows: list[list[str]]) -> Path:
    headers = [
        "代码", "名称", "涨幅%", "现价", "总手", "昨收", "开盘", "最高", "最低", "金额",
    ]
    with path.open("w", encoding="gbk", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)
    return path


def test_parse_terminal_export_filters_to_mainboard_non_st_and_normalizes_units(tmp_path):
    path = _export(tmp_path / "sample.xls", [
        ["SH600000", "浦发银行", "1.2", "10.5", "10000", "10.4", "10.3", "10.6", "10.2", "104000"],
        ["SZ000001", "平安银行", "-1", "12.0", "10000", "12.2", "12.1", "12.2", "11.9", "120000"],
        ["SH688001", "华兴源创", "1", "20", "5000", "19", "19", "21", "18", "100000"],
        ["SZ300001", "特锐德", "1", "20", "5000", "19", "19", "21", "18", "100000"],
        ["SZ002001", "*ST新股", "-1", "10", "10000", "11", "10.5", "10.5", "9.8", "100000"],
    ])
    rows, report = parse_terminal_exports([path], "2026-11-12")

    assert [row["ts_code"] for row in rows] == ["000001", "600000"]
    assert all(row["trade_date"] == "20261112" for row in rows)
    assert rows[0]["volume"] == 10_000
    assert rows[0]["amount"] == 120_000
    assert rows[0]["timestamps"] == "2026-11-12 00:00:00"
    assert report["accepted_unique_codes"] == 2
    assert report["rejected_rows_by_reason"]["outside_shanghai_shenzhen_mainboard"] == 2
    assert report["rejected_rows_by_reason"]["st_stock"] == 1


def test_rejects_unverifiable_volume_units():
    with pytest.raises(PingAnExportError):
        _resolve_volume_and_amount(100, 10_000_000_000, 10, 11)


def test_conflicting_duplicate_rows_are_not_silently_overwritten(tmp_path):
    first = _export(tmp_path / "one.xls", [
        ["SH600000", "浦发银行", "1", "10.5", "10000", "10.4", "10.3", "10.6", "10.2", "104000"],
    ])
    second = _export(tmp_path / "two.xls", [
        ["SH600000", "浦发银行", "1", "11.0", "10000", "10.4", "10.3", "11.0", "10.2", "108000"],
    ])
    rows, report = parse_terminal_exports([first, second], "20261112")

    assert rows == []
    assert report["duplicate_conflict_count"] == 1
    assert report["rejected_rows_by_reason"]["conflicting_duplicate_code"] == 1


def test_scheduled_inbox_import_stages_only_the_dated_official_export_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(pingan_terminal_source, "_rights_check", lambda purpose: None)
    inbox = tmp_path / "inbox"
    batch_dir = inbox / "20261112" / "rank_page_01"
    batch_dir.mkdir(parents=True)
    export = _export(batch_dir / "rank.xls", [
        ["SH600000", "浦发银行", "1.2", "10.5", "10000", "10.4", "10.3", "10.6", "10.2", "104000"],
    ])
    captured_at = datetime(2026, 11, 12, 16, 10, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
    export.touch()
    os.utime(export, (captured_at, captured_at))

    result = import_pending_eod_batches(
        "2026-11-12", inbox_root=inbox, output_root=tmp_path / "staged",
    )

    assert result["status"] == "ready"
    assert result["accepted_batch_count"] == 1
    assert result["file_count"] == 1
    staged_manifest = Path(result["batches"][0]["batch_path"]) / "manifest.json"
    manifest = json.loads(staged_manifest.read_text(encoding="utf-8"))
    bars = json.loads((staged_manifest.parent / "bars.json").read_text(encoding="utf-8"))
    assert manifest["source_id"] == "pingan_terminal"
    assert manifest["accepted_unique_codes"] == 1
    assert manifest["market_data_date_independently_verified"] is False
    assert bars[0]["ts_code"] == "600000"
    assert bars[0]["volume"] == 10_000
    assert bars[0]["source_id"] == "pingan_terminal"

    monkeypatch.setenv("PINGAN_TERMINAL_BATCH_ROOT", str(tmp_path / "staged"))
    frame = fetch_daily_pingan_terminal("600000", "20261112", "20261112", purpose="current_review")
    assert list(frame.columns) == ["timestamps", "open", "high", "low", "close", "volume", "amount"]
    assert frame.iloc[0]["timestamps"] == "2026-11-12 00:00:00"
    assert frame.iloc[0]["close"] == 10.5


def test_scheduled_inbox_import_is_blocked_before_reading_when_rights_are_pending(tmp_path, monkeypatch):
    def blocked(_purpose):
        raise PermissionError("source rights pending")

    monkeypatch.setattr(pingan_terminal_source, "_rights_check", blocked)
    inbox = tmp_path / "inbox" / "20261112"
    inbox.mkdir(parents=True)
    (inbox / "not-read.xls").write_bytes(b"not inspected")

    result = import_pending_eod_batches("2026-11-12", inbox_root=inbox.parent)

    assert result["status"] == "blocked_source_rights"
    assert result["reason_code"] == "SOURCE_RIGHTS_BLOCKED"
    assert result["file_count"] == 0


def test_scheduled_inbox_import_rejects_more_than_one_logical_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(pingan_terminal_source, "_rights_check", lambda purpose: None)
    day_root = tmp_path / "inbox" / "20261112"
    for batch_name in ("batch-001", "batch-002"):
        batch_dir = day_root / batch_name
        batch_dir.mkdir(parents=True)
        _export(batch_dir / f"{batch_name}.xls", [
            ["SH600000", "浦发银行", "1.2", "10.5", "10000", "10.4", "10.3", "10.6", "10.2", "104000"],
        ])

    result = import_pending_eod_batches("20261112", inbox_root=day_root.parent)

    assert result["status"] == "ambiguous_multiple_batches"
    assert result["batch_count"] == 2
    assert result["file_count"] == 2


def test_eod_source_chain_includes_ping_an_by_default_and_allows_explicit_opt_out(monkeypatch):
    monkeypatch.delenv("EOD_COLLECTION_SOURCES", raising=False)
    monkeypatch.delenv("EOD_PINGAN_TERMINAL_ENABLED", raising=False)
    monkeypatch.setattr(daily_source_preferences, "load_daily_priority", lambda: ("eastmoney", "sina"))

    default_sources = configured_collection_sources()
    assert default_sources[-1] == "pingan_terminal"

    monkeypatch.setenv("EOD_PINGAN_TERMINAL_ENABLED", "0")
    disabled_sources = configured_collection_sources()
    assert "pingan_terminal" not in disabled_sources


def test_explicit_eod_source_order_is_not_expanded_by_ping_an_default(monkeypatch):
    monkeypatch.setenv("EOD_COLLECTION_SOURCES", "sina,eastmoney")
    monkeypatch.setenv("EOD_PINGAN_TERMINAL_ENABLED", "1")

    assert configured_collection_sources() == ("sina", "eastmoney")
