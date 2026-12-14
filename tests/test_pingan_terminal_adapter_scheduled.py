from __future__ import annotations

import hashlib
import json
from pathlib import Path

from data_store.pingan_terminal_adapter import PingAnTerminalDataAdapter


def test_adapter_finds_dated_flat_intake_export_and_rejects_ambiguous_roots(tmp_path, monkeypatch):
    inbox = tmp_path / "scheduled"
    intake = tmp_path / "data" / "intake" / "pingan_terminal"
    intake.mkdir(parents=True)
    (intake / "pingan_flow_20261123.xls").write_bytes(b"dated export")
    legacy = inbox / "20261123" / "capital_flow" / "batch-1"
    legacy.mkdir(parents=True)
    (legacy / "rank.xls").write_bytes(b"legacy export")
    monkeypatch.setenv("PINGAN_TERMINAL_INBOX_ROOT", str(inbox))
    monkeypatch.setenv("PINGAN_TERMINAL_INTAKE_ROOT", str(intake))

    candidates, _roots = PingAnTerminalDataAdapter._candidate_batches("20261123")

    assert [item["source"] for item in candidates] == ["scheduled_inbox", "data_intake"]
    assert len(candidates) == 2


def test_finalize_deletes_only_hash_verified_source_after_complete_persistence(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    intake = tmp_path / "intake"
    source = intake / "pingan_flow_20261123.xls"
    intake.mkdir(parents=True)
    source.write_bytes(b"verified raw export")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setenv("PINGAN_TERMINAL_INBOX_ROOT", str(inbox))
    monkeypatch.setenv("PINGAN_TERMINAL_INTAKE_ROOT", str(intake))
    batch = {
        "status": "ready",
        "metadata": {
            "trade_date": "2026-11-23",
            "input_source": "data_intake",
            "source_paths": [str(source)],
            "files": [{"path": str(source), "sha256": digest, "bytes": source.stat().st_size}],
            "scope": "shanghai_shenzhen_mainboard_non_st",
            "file_reports": [{"rejected_rows_by_reason": {"outside_shanghai_shenzhen_mainboard": 2, "st_stock": 1}}],
        },
    }
    persistence = {
        "status": "ready", "rows_processed": 2,
        "conflicting_existing_count": 0,
    }

    result = PingAnTerminalDataAdapter.finalize_imported_exports(batch, persistence, expected_rows=2)

    assert result["status"] == "deleted"
    assert result["deleted_count"] == 1
    assert not source.exists()
    manifest = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
    assert manifest["status"] == "completed"
    assert manifest["source_cleanup"]["deleted"] == [str(source)]


def test_finalize_retains_export_when_in_scope_rows_were_rejected(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    intake = tmp_path / "intake"
    source = intake / "pingan_flow_20261123.xls"
    intake.mkdir(parents=True)
    source.write_bytes(b"keep rejected in-scope rows for review")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setenv("PINGAN_TERMINAL_INBOX_ROOT", str(inbox))
    monkeypatch.setenv("PINGAN_TERMINAL_INTAKE_ROOT", str(intake))
    batch = {
        "status": "ready",
        "metadata": {
            "trade_date": "2026-11-23",
            "source_paths": [str(source)],
            "files": [{"path": str(source), "sha256": digest}],
            "file_reports": [{"file": source.name, "rejected_rows_by_reason": {
                "no_local_quote_for_trade_date": 1,
                "missing_quote_fields": 5,
                "outside_shanghai_shenzhen_mainboard": 2032,
                "st_stock": 141,
            }}],
        },
    }

    result = PingAnTerminalDataAdapter.finalize_imported_exports(
        batch,
        {"status": "ready", "rows_processed": 3047, "conflicting_existing_count": 0},
        expected_rows=3047,
    )

    assert result["status"] == "retained"
    assert result["reason"] == "unresolved_in_scope_row_rejections"
    assert source.exists()
    manifest = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
    assert manifest["status"] == "partial_rows_retained"
    assert manifest["source_cleanup"]["deleted"] == []
    assert {item["reason"] for item in manifest["unresolved_in_scope_row_rejections"]} == {
        "no_local_quote_for_trade_date", "missing_quote_fields",
    }


def test_finalize_retains_export_when_persistence_has_conflicts(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    intake = tmp_path / "intake"
    source = intake / "pingan_flow_20261123.xls"
    intake.mkdir(parents=True)
    source.write_bytes(b"keep until conflict is reviewed")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setenv("PINGAN_TERMINAL_INBOX_ROOT", str(inbox))
    monkeypatch.setenv("PINGAN_TERMINAL_INTAKE_ROOT", str(intake))
    batch = {
        "status": "ready",
        "metadata": {
            "trade_date": "2026-11-23",
            "source_paths": [str(source)],
            "files": [{"path": str(source), "sha256": digest}],
        },
    }

    result = PingAnTerminalDataAdapter.finalize_imported_exports(
        batch,
        {"status": "ready", "rows_processed": 2, "conflicting_existing_count": 1},
        expected_rows=2,
    )

    assert result == {"status": "retained", "reason": "database_import_not_fully_verified"}
    assert source.exists()
