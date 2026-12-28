from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from analysis import formal_validation_ledger as ledger


SH = ZoneInfo("Asia/Shanghai")
COMMIT = "a" * 40


def _sha_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _projection(kind: str = "stock") -> dict:
    if kind == "stock":
        fields = {
            "code": "price:/code", "trade_date": "price:/trade_date",
            "open": "price:/open", "close": "price:/close",
            "open_execution_status": "open_status:/status",
            "close_execution_status": "close_status:/status",
            "price_source_ref": "price:/source_ref",
            "price_payload_sha256": "price#sha256",
            "adjustment_mode": "price:/adjustment_mode",
            "adjustment_contract_id": "price:/adjustment_contract_id",
            "price_received_at": "price:/received_at",
            "open_status_source_ref": "open_status:/source_ref",
            "open_status_payload_sha256": "open_status#sha256",
            "open_event_at": "open_status:/event_at",
            "open_status_received_at": "open_status:/received_at",
            "close_status_source_ref": "close_status:/source_ref",
            "close_status_payload_sha256": "close_status#sha256",
            "close_event_at": "close_status:/event_at",
            "close_status_received_at": "close_status:/received_at",
        }
    else:
        fields = {
            "instrument_code": "price:/instrument_code", "trade_date": "price:/trade_date",
            "index_name": "identity:/index_name", "open": "price:/open", "close": "price:/close",
            "price_source_ref": "price:/source_ref", "price_payload_sha256": "price#sha256",
            "adjustment_mode": "price:/adjustment_mode",
            "adjustment_contract_id": "price:/adjustment_contract_id",
            "open_event_at": "price:/open_event_at", "close_event_at": "price:/close_event_at",
            "price_received_at": "price:/received_at",
            "identity_status": "identity:/status",
            "identity_source_ref": "identity:/source_ref",
            "identity_payload_sha256": "identity#sha256",
        }
    projection = {}
    for field, encoded in fields.items():
        if encoded.endswith("#sha256"):
            payload_key = encoded[:-7]
            projection[field] = {"payload_key": payload_key, "json_pointer": "", "transform": "payload_sha256"}
        else:
            payload_key, pointer = encoded.split(":", 1)
            projection[field] = {"payload_key": payload_key, "json_pointer": pointer}
    return projection


def _make_project(tmp_path: Path, *, account="acct-a", round_id="round-a") -> tuple[Path, dict]:
    root = tmp_path / "project"
    (root / "analysis").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "config").mkdir()
    (root / "data").mkdir()
    shutil.copyfile(ledger.__file__, root / "analysis" / "formal_validation_ledger.py")
    (root / "data" / "pool.json").write_text(json.dumps(["000001"], separators=(",", ":")), encoding="utf-8")
    (root / "data" / "backup.sqlite").write_bytes(b"isolated-test-backup-reference")
    (root / "config" / "formal.json").write_text('{"fixture":true}', encoding="utf-8")
    contract_path = root / "docs" / "stock-source-contract.json"
    contract_path.write_text(json.dumps({"fixture_contract": "raw payload field projection v1"}), encoding="utf-8")
    contract = {
        "contract_id": "test-stock-bars-v1",
        "version": "1",
        "summary": "Isolated test fixture; not a production provider contract.",
        "instrument_kind": "stock",
        "record_projection": _projection("stock"),
        "contract_ref": "docs/stock-source-contract.json",
        "contract_sha256": _sha_bytes(contract_path),
        "adapter_ref": "analysis/formal_validation_ledger.py",
        "adapter_sha256": _sha_bytes(root / "analysis" / "formal_validation_ledger.py"),
    }
    unit_path = root / "docs" / "market-unit-evidence.txt"
    unit_path.write_text("Isolated fixture only: the test contract declares CNY; not a provider claim.", encoding="utf-8")
    market_components = {}
    for name in ("SSE", "SZSE", "BSE"):
        market_components[name] = {
            field: {"payload_key": name.lower(), "json_pointer": f"/{field}"}
            for field in ("amount", "trade_date", "source_timestamp", "received_at", "unit", "source_ref")
        }
        market_components[name].update({
            "declared_unit": "CNY", "unit_verified": True,
            "unit_evidence_ref": "docs/market-unit-evidence.txt",
            "unit_evidence_sha256": _sha_bytes(unit_path),
        })
    market_contract_path = root / "docs" / "market-turnover-contract.json"
    market_contract_path.write_text(json.dumps({"fixture_contract": "3 market components"}), encoding="utf-8")
    market_contract = {
        "contract_id": "test-market-turnover-v1", "version": "1",
        "summary": "Isolated test fixture; not a production provider contract.",
        "instrument_kind": "market_turnover", "market_components": market_components,
        "contract_ref": "docs/market-turnover-contract.json",
        "contract_sha256": _sha_bytes(market_contract_path),
        "adapter_ref": "analysis/formal_validation_ledger.py",
        "adapter_sha256": _sha_bytes(root / "analysis" / "formal_validation_ledger.py"),
    }
    index_contract_path = root / "docs" / "csi-index-contract.json"
    index_contract_path.write_text(json.dumps({"fixture_contract": "CSI All Share raw payload projection"}), encoding="utf-8")
    index_contract = {
        "contract_id": "test-csi-index-v1", "version": "1",
        "summary": "Isolated test fixture; not a production provider contract.",
        "instrument_kind": "index", "record_projection": _projection("index"),
        "contract_ref": "docs/csi-index-contract.json",
        "contract_sha256": _sha_bytes(index_contract_path),
        "adapter_ref": "analysis/formal_validation_ledger.py",
        "adapter_sha256": _sha_bytes(root / "analysis" / "formal_validation_ledger.py"),
    }
    codes = ["000001"]
    pool_path = root / "data" / "pool.json"
    backup_path = root / "data" / "backup.sqlite"
    config_path = root / "config" / "formal.json"
    config = {"files": [{"path": "config/formal.json", "sha256": _sha_bytes(config_path)}]}
    rules = {"primary_statistic": "post_gate_only", "gate_trillion": 1.50}
    manifest = {
        "account_id": account,
        "round_id": round_id,
        "model_version": f"{COMMIT}:{ledger._sha(config)}",
        "git_tag": "formal-test-fixture",
        "git_commit": COMMIT,
        "registered_at": "2020-01-01T00:00:00+08:00",  # caller supplied, must be ignored
        "decision_date": "2026-12-20",
        "signal_start_date": "2026-12-01",
        "signal_end_date": "2026-12-10",
        "timezone": "Asia/Shanghai",
        "rules_snapshot": rules,
        "rules_sha256": ledger._sha(rules),
        "config_snapshot": config,
        "config_sha256": ledger._sha(config),
        "eligible_pool_codes": codes,
        "eligible_pool_sha256": ledger._sha(codes),
        "pool_source_ref": "data/pool.json",
        "pool_source_sha256": _sha_bytes(pool_path),
        "backup_ref": "data/backup.sqlite",
        "backup_sha256": _sha_bytes(backup_path),
        "settlement_source_contracts": [contract, market_contract, index_contract],
        "settlement_source_contracts_sha256": ledger._sha(sorted(
            [contract, market_contract, index_contract], key=lambda item: item["contract_id"])),
    }
    return root, manifest


def _repository_state(*_args, **_kwargs):
    return {"head": COMMIT, "tag_commit": COMMIT, "worktree_clean": True}


def _candidate(day="2026-12-01"):
    digest = "b" * 64
    return {
        "code": "000001", "candidate_state": "scored", "raw_score": 71.0,
        "risk_reasons": [],
        "evidence_refs": {
            "identity_ref": {"snapshot": "fixture-snapshot", "code": "000001"},
            "identity_sha256": digest,
            "qfq_snapshot_ref": {"code": "000001", "day": day, "source": "isolated fixture"},
            "qfq_payload_sha256": digest,
            "input_batch_id": "fixture-batch",
            "input_received_at": f"{day}T15:02:00+08:00",
            "adjustment_contract_id": "fixture-qfq-v1",
            "adjustment_anchor_date": day,
            "input_payload_sha256": digest,
            "anchor_bar_ref": {"batch_id": "fixture-batch", "payload_sha256": digest},
        },
        "pre_gate_status": "unknown", "pre_gate_reason": "no fixture pre-gate input",
        "pre_gate_amount_trillion": None, "pre_gate_source": None,
        "post_gate_status": "pass", "post_gate_amount_trillion": 1.60,
        "post_gate_source": "isolated test payload", "post_gate_trade_date": day,
        "post_gate_payload_sha256": digest,
        "forward_ledger_id": None,
    }


def _write_stock_evidence(root: Path, *, account: str, round_id: str, run_id: str,
                          day: str, open_price: float, close_price: float,
                          open_status: str = "tradable", close_status: str = "tradable") -> Path:
    contract_path = root / "docs" / "stock-source-contract.json"
    adapter_path = root / "analysis" / "formal_validation_ledger.py"
    price = {
        "code": "000001", "trade_date": day, "open": open_price, "close": close_price,
        "source_ref": f"fixture://stock-price/{day}", "adjustment_mode": "qfq",
        "adjustment_contract_id": "fixture-qfq-v1",
        "received_at": f"{day}T15:10:00+08:00",
    }
    opened = {
        "status": open_status, "source_ref": f"fixture://open-status/{day}",
        "event_at": f"{day}T09:30:00+08:00", "received_at": f"{day}T09:31:00+08:00",
    }
    closed = {
        "status": close_status, "source_ref": f"fixture://close-status/{day}",
        "event_at": f"{day}T15:00:00+08:00", "received_at": f"{day}T15:01:00+08:00",
    }
    payloads = {"price": price, "open_status": opened, "close_status": closed}
    record = {
        "code": "000001", "trade_date": day,
        "open": open_price, "close": close_price,
        "open_execution_status": opened["status"],
        "close_execution_status": closed["status"],
        "price_source_ref": price["source_ref"],
        "price_payload_sha256": ledger._payload_digest(price),
        "adjustment_mode": price["adjustment_mode"],
        "adjustment_contract_id": price["adjustment_contract_id"],
        "price_received_at": price["received_at"],
        "open_status_source_ref": opened["source_ref"],
        "open_status_payload_sha256": ledger._payload_digest(opened),
        "open_event_at": opened["event_at"],
        "open_status_received_at": opened["received_at"],
        "close_status_source_ref": closed["source_ref"],
        "close_status_payload_sha256": ledger._payload_digest(closed),
        "close_event_at": closed["event_at"],
        "close_status_received_at": closed["received_at"],
    }
    document = {
        "schema_version": "formal-settlement-evidence-v1",
        "account_id": account, "round_id": round_id, "run_id": run_id,
        "instrument_kind": "stock", "instrument_code": "000001", "session_date": day,
        "source_contract_id": "test-stock-bars-v1", "source_contract_version": "1",
        "contract_sha256": _sha_bytes(contract_path),
        "adapter_sha256": _sha_bytes(adapter_path),
        "source_payloads": payloads,
        "source_payload_sha256": {key: ledger._payload_digest(value) for key, value in payloads.items()},
        "record": record,
    }
    evidence_dir = root / "data" / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    output = evidence_dir / f"{day}.json"
    output.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")
    return output


def _write_index_evidence(root: Path, *, account: str, round_id: str, run_id: str,
                          day: str, open_price: float, close_price: float) -> Path:
    index_contract_path = root / "docs" / "csi-index-contract.json"
    adapter_path = root / "analysis" / "formal_validation_ledger.py"
    price = {
        "instrument_code": "000985", "trade_date": day,
        "open": open_price, "close": close_price,
        "source_ref": f"fixture://csi-all-share-price/{day}",
        "adjustment_mode": "qfq", "adjustment_contract_id": "fixture-csi-qfq-v1",
        "open_event_at": f"{day}T09:30:00+08:00", "close_event_at": f"{day}T15:00:00+08:00",
        "received_at": f"{day}T15:10:00+08:00",
    }
    identity = {
        "index_name": "中证全指", "status": "verified",
        "source_ref": f"fixture://csi-all-share-identity/{day}",
    }
    payloads = {"price": price, "identity": identity}
    record = {
        "instrument_code": "000985", "trade_date": day, "index_name": "中证全指",
        "open": open_price, "close": close_price,
        "price_source_ref": price["source_ref"],
        "price_payload_sha256": ledger._payload_digest(price),
        "adjustment_mode": price["adjustment_mode"],
        "adjustment_contract_id": price["adjustment_contract_id"],
        "open_event_at": price["open_event_at"], "close_event_at": price["close_event_at"],
        "price_received_at": price["received_at"],
        "identity_status": identity["status"],
        "identity_source_ref": identity["source_ref"],
        "identity_payload_sha256": ledger._payload_digest(identity),
    }
    doc = {
        "schema_version": "formal-settlement-evidence-v1",
        "account_id": account, "round_id": round_id, "run_id": run_id,
        "instrument_kind": "index", "instrument_code": "000985", "session_date": day,
        "source_contract_id": "test-csi-index-v1", "source_contract_version": "1",
        "contract_sha256": _sha_bytes(index_contract_path),
        "adapter_sha256": _sha_bytes(adapter_path),
        "source_payloads": payloads,
        "source_payload_sha256": {key: ledger._payload_digest(value) for key, value in payloads.items()},
        "record": record,
    }
    output = root / "data" / f"csi-{day}.json"
    output.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
    return output


def _write_turnover_evidence(root: Path, *, account: str, round_id: str, job_id: str,
                             cutoff="2026-12-01T15:05:00+08:00", amounts=None) -> Path:
    contract = next(item for item in _manifest_contracts_from_root(root)
                    if item["instrument_kind"] == "market_turnover")
    payloads = {}
    for name, amount in zip(("SSE", "SZSE", "BSE"), amounts or (500_000_000_000,) * 3):
        payloads[name.lower()] = {
            "amount": amount, "trade_date": "2026-12-01",
            "source_timestamp": "2026-12-01T15:04:00+08:00",
            "received_at": "2026-12-01T15:05:00+08:00",
            "unit": "CNY", "source_ref": f"fixture://turnover/{name}/2026-12-01",
        }
    doc = {
        "schema_version": "formal-market-turnover-evidence-v1",
        "account_id": account, "round_id": round_id, "review_job_id": job_id,
        "signal_date": "2026-12-01", "input_cutoff_at": cutoff,
        "source_contract_id": contract["contract_id"],
        "source_contract_version": contract["version"],
        "contract_sha256": contract["contract_sha256"],
        "adapter_sha256": contract["adapter_sha256"],
        "source_payloads": payloads,
        "source_payload_sha256": {key: ledger._payload_digest(value) for key, value in payloads.items()},
    }
    output = root / "data" / "market-turnover-evidence.json"
    output.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
    return output


def _manifest_contracts_from_root(root: Path) -> list[dict]:
    # Reconstruct the exact contracts from their frozen files for the isolated test helper.
    # The production path reads these from the immutable preregistration row.
    adapter_sha = _sha_bytes(root / "analysis" / "formal_validation_ledger.py")
    market_contract_path = root / "docs" / "market-turnover-contract.json"
    unit_path = root / "docs" / "market-unit-evidence.txt"
    components = {}
    for name in ("SSE", "SZSE", "BSE"):
        components[name] = {
            field: {"payload_key": name.lower(), "json_pointer": f"/{field}"}
            for field in ("amount", "trade_date", "source_timestamp", "received_at", "unit", "source_ref")
        }
        components[name].update({
            "declared_unit": "CNY", "unit_verified": True,
            "unit_evidence_ref": "docs/market-unit-evidence.txt",
            "unit_evidence_sha256": _sha_bytes(unit_path),
        })
    market = {
        "contract_id": "test-market-turnover-v1", "version": "1",
        "instrument_kind": "market_turnover", "market_components": components,
        "contract_ref": "docs/market-turnover-contract.json",
        "contract_sha256": _sha_bytes(market_contract_path),
        "adapter_ref": "analysis/formal_validation_ledger.py", "adapter_sha256": adapter_sha,
    }
    # The source contract summary is part of the registered manifest, not used by the file verifier.
    market["summary"] = "Isolated test fixture; not a production provider contract."
    return [market]


def test_due_signal_days_use_2200_reconciliation_and_next_session_0930_deadline(monkeypatch):
    from data_store import official_calendar

    monkeypatch.setattr(official_calendar, "calendar_rows_with_status", lambda *_args: ([
        ("20261201", "confirmed_open"),
    ], {}))
    due, provisional, pending = ledger._due_signal_days(
        "2026-12-01", "2026-12-01", datetime(2026, 12, 1, 15, 4, tzinfo=SH),
    )
    assert (due, provisional, pending) == ([], [], [])
    due, provisional, pending = ledger._due_signal_days(
        "2026-12-01", "2026-12-01", datetime(2026, 12, 1, 15, 5, tzinfo=SH),
    )
    assert (due, provisional, pending) == ([], [], ["2026-12-01"])
    due, provisional, pending = ledger._due_signal_days(
        "2026-12-01", "2026-12-01", datetime(2026, 12, 1, 21, 59, tzinfo=SH),
    )
    assert (due, provisional, pending) == ([], [], ["2026-12-01"])
    due, provisional, pending = ledger._due_signal_days(
        "2026-12-01", "2026-12-01", datetime(2026, 12, 1, 22, 0, tzinfo=SH),
    )
    assert (due, provisional, pending) == (["2026-12-01"], [], [])

    monkeypatch.setattr(official_calendar, "calendar_rows_with_status", lambda *_args: ([
        ("20261201", "provisional_open"),
    ], {}))
    due, provisional, pending = ledger._due_signal_days(
        "2026-12-01", "2026-12-01", datetime(2026, 12, 1, 22, 0, tzinfo=SH),
    )
    assert (due, provisional, pending) == ([], ["2026-12-01"], [])


def test_status_reports_missing_signal_as_retryable_until_next_session_open(tmp_path, monkeypatch):
    _root, db = _registered_status_fixture(
        tmp_path, monkeypatch, signal_end="2026-12-01", decision="2026-12-10",
    )
    monkeypatch.setattr(ledger, "_registered_signal_window_counts", lambda *_args: {
        "expected_signal_days": 1, "confirmed_signal_days": 1,
        "provisional_signal_days": 0, "calendar_status": "complete",
    })
    monkeypatch.setattr(ledger, "_confirmed_sessions_after", lambda *_args, **_kwargs: ["2026-12-02"])

    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 1, 21, 59, tzinfo=SH))
    during_window = ledger.get_status(db, account_id="acct-a")
    assert during_window["signal_day_audit_status"] == "pending"
    assert during_window["pending_signal_dates"] == ["2026-12-01"]
    assert during_window["missing_due_signal_days"] == 0

    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 1, 22, 0, tzinfo=SH))
    retry_window = ledger.get_status(db, account_id="acct-a")
    assert retry_window["signal_day_audit_status"] == "error"
    assert retry_window["missing_due_signal_dates"] == ["2026-12-01"]
    assert retry_window["signal_day_retry_window_dates"] == ["2026-12-01"]
    assert retry_window["expired_signal_day_dates"] == []
    assert retry_window["missing_due_signal_reasons"][0]["reason"] == "no_complete_frozen_run_at_22_00_reconciliation"

    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 2, 9, 29, tzinfo=SH))
    before_final_cutoff = ledger.get_status(db, account_id="acct-a")
    assert before_final_cutoff["signal_day_retry_window_dates"] == ["2026-12-01"]
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 2, 9, 30, tzinfo=SH))
    at_final_cutoff = ledger.get_status(db, account_id="acct-a")
    assert at_final_cutoff["expired_signal_day_dates"] == ["2026-12-01"]
    assert at_final_cutoff["missing_due_signal_reasons"][0]["deadline_expired"] is True


def test_status_is_read_only_and_no_formal_database_is_created(tmp_path):
    db = tmp_path / "missing.sqlite"
    status = ledger.get_status(db, account_id="acct-a")
    assert status["registration_status"] == "not_registered"
    assert status["formal_writes_enabled"] is False
    assert not db.exists()


def _registered_status_fixture(tmp_path, monkeypatch, *, signal_end="2026-12-07", decision="2026-12-20"):
    root, manifest = _make_project(tmp_path)
    manifest["signal_end_date"] = signal_end
    manifest["decision_date"] = decision
    db = tmp_path / "formal-status.sqlite"
    monkeypatch.setattr(ledger, "_project_root", lambda: root)
    monkeypatch.setattr(ledger, "_repository_state", _repository_state)
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 11, 30, 16, 0, tzinfo=SH))
    registered = ledger.register_preregistration(manifest, db_path=db, project_root=root)
    assert registered["status"] == "preregistered", registered
    return root, db


def _freeze_status_candidate(monkeypatch, db, day, *, gate="pass"):
    monkeypatch.setattr(
        ledger, "_server_now",
        lambda: datetime.fromisoformat(day + "T15:10:00+08:00"),
    )
    candidate = _candidate(day)
    if gate == "fail":
        candidate.update({
            "candidate_state": "post_gate_rejected",
            "post_gate_status": "fail",
            "post_gate_amount_trillion": 1.20,
            "post_gate_reason": "test_turnover_below_frozen_threshold",
        })
    result = ledger.freeze_daily_batch(
        account_id="acct-a", round_id="round-a", signal_date=day,
        input_cutoff_at=day + "T15:05:00+08:00", candidates=[candidate], db_path=db,
    )
    assert result["status"] == "frozen", result
    return result["run_id"]


def test_status_uses_post_gate_days_and_latest_settlement_append_for_real_denominators(
        tmp_path, monkeypatch):
    root, db = _registered_status_fixture(tmp_path, monkeypatch)
    run_ids = {
        day: _freeze_status_candidate(monkeypatch, db, day, gate="fail" if day == "2026-12-01" else "pass")
        for day in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07")
    }
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 16, 16, 0, tzinfo=SH))
    initial_settlement = {
        "settlement_status": "settled", "entry_session": "2026-12-03", "exit_session": "2026-12-07",
        "entry_price": 10.0, "exit_price": 10.4, "gross_return": 0.04,
        "net_return_30bps": 0.037, "delay_sessions": 1,
        "execution_contract_id": "fixture-qfq-v1", "primary_benchmark_status": "unavailable",
        "secondary_benchmark_status": "unavailable", "source_trace": [],
    }
    assert ledger._persist_derived_settlement(
        account_id="acct-a", round_id="round-a", run_id=run_ids["2026-12-02"],
        code="000001", derived=initial_settlement, db_path=db,
    )["status"] == "appended"
    benchmark_upgrade = {
        **initial_settlement,
        "primary_benchmark_status": "available", "primary_benchmark_return": 0.01,
        "secondary_benchmark_status": "available", "secondary_benchmark_return": -0.02,
    }
    assert ledger._persist_derived_settlement(
        account_id="acct-a", round_id="round-a", run_id=run_ids["2026-12-02"],
        code="000001", derived=benchmark_upgrade, db_path=db,
    )["status"] == "appended"
    assert ledger._persist_derived_settlement(
        account_id="acct-a", round_id="round-a", run_id=run_ids["2026-12-03"],
        code="000001", derived={
            "settlement_status": "unsettled", "entry_session": "2026-12-04",
            "entry_price": 10.0, "exit_price": None, "delay_sessions": 0,
            "primary_benchmark_status": "unavailable",
            "secondary_benchmark_status": "unavailable", "source_trace": [],
        }, db_path=db,
    )["status"] == "appended"
    assert ledger._persist_derived_settlement(
        account_id="acct-a", round_id="round-a", run_id=run_ids["2026-12-04"],
        code="000001", derived={
            "settlement_status": "not_filled", "entry_session": "2026-12-07",
            "entry_price": None, "exit_price": None, "delay_sessions": 0,
            "primary_benchmark_status": "unavailable",
            "secondary_benchmark_status": "unavailable", "source_trace": [],
        }, db_path=db,
    )["status"] == "appended"

    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 21, 16, 0, tzinfo=SH))
    status = ledger.get_status(db, account_id="acct-a")
    assert status["complete_signal_days"] == 5
    assert status["effective_signal_days"] == 4
    assert status["no_post_gate_signal_days"] == 1
    assert status["candidate_count"] == 5
    assert status["post_gate_admitted_candidate_count"] == 4
    assert status["missing_due_signal_days"] == 0
    assert status["settlement_result_count"] == 4
    assert status["settled_candidate_count"] == 1
    assert status["not_filled_candidate_count"] == 1
    assert status["filled_entry_candidate_count"] == 2
    assert status["filled_not_exited_candidate_count"] == 1
    assert status["entry_outcome_denominator"] == 3
    assert status["unknown_entry_candidate_count"] == 1
    assert status["not_filled_rate"] == pytest.approx(1 / 3)
    assert status["benchmark_complete_candidate_count"] == 1
    assert status["benchmark_pending_candidate_count"] == 0
    assert status["missing_settlement_candidate_count"] == 1
    assert status["unsettled_or_missing_candidate_count"] == 2
    assert status["delayed_candidate_count"] == 1
    assert status["criteria_checks"]["not_filled_rate_at_most_25_percent"]["status"] == "not_met"
    assert status["criteria_checks"]["effective_signal_days_at_least_45"]["actual"] == 4
    assert status["criteria_checks"]["filled_entry_trades_at_least_80"]["actual"] == 2
    assert status["decision_status"] == "insufficient_evidence"
    assert status["evidence_status"] == "insufficient_evidence"

    # A later registered round in the same account has an adjacent, non-overlapping
    # window. Its status includes only its own run and candidate rows.
    other_root, other_manifest = _make_project(
        tmp_path / "round-b", account="acct-a", round_id="round-b",
    )
    other_manifest["signal_start_date"] = "2026-12-21"
    other_manifest["signal_end_date"] = "2026-12-21"
    other_manifest["decision_date"] = "2026-12-30"
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 1, 16, 0, tzinfo=SH))
    other_registration = ledger.register_preregistration(
        other_manifest, db_path=db, project_root=other_root,
    )
    assert other_registration["status"] == "preregistered", other_registration
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 21, 15, 10, tzinfo=SH))
    other_run = ledger.freeze_daily_batch(
        account_id="acct-a", round_id="round-b", signal_date="2026-12-21",
        input_cutoff_at="2026-12-21T15:05:00+08:00",
        candidates=[_candidate("2026-12-21")], db_path=db,
    )
    assert other_run["status"] == "frozen", other_run
    other_status = ledger.get_status(db, account_id="acct-a")
    assert other_status["active_round_id"] == "round-b"
    assert other_status["complete_signal_days"] == 1
    assert other_status["candidate_count"] == 1
    assert other_status["effective_signal_days"] == 1


def test_status_zero_post_gate_is_not_a_missing_day_and_decision_is_not_in_progress(
        tmp_path, monkeypatch):
    _root, db = _registered_status_fixture(
        tmp_path, monkeypatch, signal_end="2026-12-01", decision="2026-12-10",
    )
    _freeze_status_candidate(monkeypatch, db, "2026-12-01", gate="fail")
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 1, 16, 0, tzinfo=SH))
    already_frozen = ledger.get_status(db, account_id="acct-a")
    assert already_frozen["signal_day_audit_status"] == "ok"
    assert already_frozen["pending_signal_dates"] == []

    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 11, 16, 0, tzinfo=SH))
    status = ledger.get_status(db, account_id="acct-a")

    assert status["complete_signal_days"] == 1
    assert status["effective_signal_days"] == 0
    assert status["no_post_gate_signal_days"] == 1
    assert status["post_gate_admitted_candidate_count"] == 0
    assert status["missing_due_signal_days"] == 0
    assert status["not_filled_rate"] is None
    assert status["entry_outcome_denominator"] == 0
    assert status["decision_status"] == "insufficient_evidence"
    assert status["evidence_status"] == "insufficient_evidence"
    assert "due_signal_day_not_frozen" not in status["blockers"]


def test_status_keeps_unmatured_and_calendar_unknown_separate_from_overdue_missing(
        tmp_path, monkeypatch):
    _root, db = _registered_status_fixture(
        tmp_path, monkeypatch, signal_end="2026-12-01", decision="2026-12-10",
    )
    _freeze_status_candidate(monkeypatch, db, "2026-12-01")
    monkeypatch.setattr(ledger, "_due_signal_days", lambda *_args: (["2026-12-01"], [], []))
    monkeypatch.setattr(ledger, "_registered_signal_window_counts", lambda *_args: {
        "expected_signal_days": 1, "confirmed_signal_days": 1,
        "provisional_signal_days": 0, "calendar_status": "complete",
    })
    monkeypatch.setattr(ledger, "_confirmed_sessions_after", lambda *_args, **_kwargs: [
        "2026-12-02", "2026-12-03", "2026-12-04",
    ])
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 2, 10, 0, tzinfo=SH))
    before_maturity = ledger.get_status(db, account_id="acct-a")
    assert before_maturity["unmatured_candidate_count"] == 1
    assert before_maturity["missing_settlement_candidate_count"] == 0
    assert before_maturity["calendar_indeterminate_candidate_count"] == 0
    assert before_maturity["decision_status"] == "in_progress"

    monkeypatch.setattr(ledger, "_confirmed_sessions_after", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 11, 16, 0, tzinfo=SH))
    after_unknown_calendar = ledger.get_status(db, account_id="acct-a")
    assert after_unknown_calendar["unmatured_candidate_count"] == 0
    assert after_unknown_calendar["missing_settlement_candidate_count"] == 0
    assert after_unknown_calendar["calendar_indeterminate_candidate_count"] == 1
    assert after_unknown_calendar["decision_status"] == "insufficient_evidence"


def test_formal_watchdog_reports_read_only_threshold_denominators(monkeypatch):
    from analysis import research_health_watchdog as watchdog

    state = {
        "registration_status": "preregistered", "formal_writes_enabled": False,
        "active_round_id": "round-a", "expected_signal_days": 45,
        "complete_signal_days": 45, "effective_signal_days": 0,
        "no_post_gate_signal_days": 45, "due_signal_days": 45,
        "missing_due_signal_days": 0, "missing_due_signal_dates": [],
        "unverified_due_signal_days": 0, "frozen_run_count": 45,
        "incomplete_run_count": 0, "candidate_count": 120,
        "post_gate_admitted_candidate_count": 0,
        "settled_candidate_count": 0, "not_filled_candidate_count": 0,
        "filled_entry_candidate_count": 0, "filled_not_exited_candidate_count": 0,
        "entry_outcome_denominator": 0, "unknown_entry_candidate_count": 0,
        "not_filled_rate": None, "benchmark_complete_candidate_count": 0,
        "benchmark_pending_candidate_count": 0, "unmatured_candidate_count": 0,
        "delayed_candidate_count": 0, "missing_settlement_candidate_count": 0,
        "unsettled_or_missing_candidate_count": 0,
        "calendar_indeterminate_candidate_count": 0,
        "calendar_status": "complete", "evidence_status": "insufficient_evidence",
        "decision_status": "insufficient_evidence", "criteria_checks": {},
        "blockers": ["no_post_gate_admitted_signal_days"],
    }
    monkeypatch.setattr(ledger, "get_status", lambda: state)
    report = watchdog._check_formal_validation_status()

    assert report["status"] == "warn"
    assert report["details"]["complete_signal_days"] == 45
    assert report["details"]["effective_signal_days"] == 0
    assert report["details"]["missing_due_signal_days"] == 0
    assert report["details"]["entry_outcome_denominator"] == 0
    assert report["details"]["not_filled_rate"] is None
    assert "完整落盘 45/45 日" in report["summary"]
    assert "其中有后置准入的有效信号日 0 日" in report["summary"]
    assert "未知" in report["summary"]

    state["missing_due_signal_dates"] = ["2026-12-01"]
    state["missing_due_signal_reasons"] = [{
        "signal_date": "2026-12-01", "reason": "no_complete_frozen_run_at_22_00_reconciliation",
        "retry_window": True, "deadline_expired": False, "deadline_unknown": False,
    }]
    state["signal_day_retry_window_dates"] = ["2026-12-01"]
    report = watchdog._check_formal_validation_status()
    assert report["status"] == "error"
    assert "2026-12-01（待补）" in report["summary"]
    assert "22:00 对账时未见完整冻结记录" in report["summary"]


def test_registration_uses_server_day_and_checks_real_file_bindings(tmp_path, monkeypatch):
    root, manifest = _make_project(tmp_path)
    repo_state = _repository_state()
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 11, 30, 16, 0, tzinfo=SH))
    assert ledger.registration_blockers(manifest, repo_state, root) == []

    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 5, 16, 0, tzinfo=SH))
    assert "retroactive_signal_start_forbidden" in ledger.registration_blockers(manifest, repo_state, root)

    pool = root / "data" / "pool.json"
    pool.write_text('["000002"]', encoding="utf-8")
    blockers = ledger.registration_blockers(manifest, repo_state, root)
    assert "pool_source_file_hash_mismatch" in blockers


def test_freeze_and_settlement_use_frozen_payload_projection_and_missing_evidence_blocks(tmp_path, monkeypatch):
    root, manifest = _make_project(tmp_path)
    db = tmp_path / "account-a.sqlite"
    monkeypatch.setattr(ledger, "_project_root", lambda: root)
    monkeypatch.setattr(ledger, "_repository_state", _repository_state)
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 11, 30, 16, 0, tzinfo=SH))
    registration = ledger.register_preregistration(manifest, db_path=db, project_root=root)
    assert registration["status"] == "preregistered"
    assert ledger.get_status(db, account_id="other-account")["active_round_id"] is None

    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 1, 15, 10, tzinfo=SH))
    frozen = ledger.freeze_daily_batch(
        account_id="acct-a", round_id="round-a", signal_date="2026-12-01",
        input_cutoff_at="2026-12-01T15:05:00+08:00", candidates=[_candidate()], db_path=db,
    )
    assert frozen["status"] == "frozen"
    conflict = ledger.freeze_daily_batch(
        account_id="acct-a", round_id="round-a", signal_date="2026-12-01",
        input_cutoff_at="2026-12-01T15:05:00+08:00", candidates=[{**_candidate(), "raw_score": 72}], db_path=db,
    )
    assert conflict["status"] == "conflict"

    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 5, 16, 0, tzinfo=SH))
    missing = ledger.settle_matured_formal_runs(account_id="acct-a", db_path=db)
    assert missing["status"] == "partial_or_blocked"
    assert missing["missing_evidence_candidates"] == 1

    for day, opn, close in (("2026-12-02", 10.0, 10.4), ("2026-12-04", 10.0, 10.8)):
        evidence = _write_stock_evidence(
            root, account="acct-a", round_id="round-a", run_id=frozen["run_id"],
            day=day, open_price=opn, close_price=close,
        )
        imported = ledger.import_settlement_evidence_file(
            account_id="acct-a", round_id="round-a", evidence_file=evidence, db_path=db,
        )
        assert imported["status"] == "imported"

    settled = ledger.settle_matured_formal_runs(account_id="acct-a", db_path=db)
    assert settled["status"] == "partial"
    assert settled["settled"] == 1
    assert settled["price_terminal_count"] == 1
    assert settled["benchmark_pending_count"] == 1
    result = settled["results"][0]
    assert result["settlement_status"] == "settled"
    assert result["entry_price"] == 10.0
    assert result["exit_price"] == 10.8
    assert abs(result["net_return_30bps"] - ((10.8 / 10.0 - 1) - 0.003)) < 1e-12
    assert result["secondary_benchmark_status"] == "unavailable"
    for day, opening, closing in (("2026-12-02", 5000.0, 5050.0), ("2026-12-04", 5000.0, 5100.0)):
        index_evidence = _write_index_evidence(
            root, account="acct-a", round_id="round-a", run_id=frozen["run_id"],
            day=day, open_price=opening, close_price=closing,
        )
        assert ledger.import_settlement_evidence_file(
            account_id="acct-a", round_id="round-a", evidence_file=index_evidence, db_path=db,
        )["status"] == "imported"
    benchmark_completed = ledger.settle_matured_formal_runs(account_id="acct-a", db_path=db)
    assert benchmark_completed["status"] == "complete"
    assert benchmark_completed["benchmark_complete_count"] == 1
    assert benchmark_completed["results"][0]["entry_price"] == 10.0
    assert benchmark_completed["results"][0]["exit_price"] == 10.8
    assert benchmark_completed["results"][0]["secondary_benchmark_status"] == "available"
    result = benchmark_completed["results"][0]
    assert result["gross_return"] == pytest.approx(0.08)
    assert result["net_return_30bps"] == pytest.approx(0.077)
    assert result["primary_equal_cost_excess_gross_equivalent"] == pytest.approx(0.0)
    assert result["primary_net_minus_gross_benchmark_30bps"] == pytest.approx(-0.003)
    assert result["secondary_equal_cost_excess_gross_equivalent"] == pytest.approx(0.06)
    assert result["secondary_net_minus_gross_benchmark_30bps"] == pytest.approx(0.057)
    with ledger._connect(db, readonly=True) as conn:
        stored = conn.execute(
            "SELECT primary_equal_cost_excess_gross_equivalent,"
            "primary_net_minus_gross_benchmark_30bps,"
            "secondary_equal_cost_excess_gross_equivalent,"
            "secondary_net_minus_gross_benchmark_30bps "
            "FROM formal_settlement_results WHERE result_id=?", (result["result_id"],),
        ).fetchone()
    assert tuple(stored) == pytest.approx((0.0, -0.003, 0.06, 0.057))
    changed_terminal = ledger._persist_derived_settlement(
        account_id="acct-a", round_id="round-a", run_id=frozen["run_id"],
        code="000001", db_path=db,
        derived={"settlement_status": "settled", "entry_price": 10.0,
                 "exit_price": 10.9, "gross_return": 0.09,
                 "net_return_30bps": 0.087, "delay_sessions": 0, "source_trace": []},
    )
    assert changed_terminal["status"] == "conflict"
    assert changed_terminal["reason"] == "terminal_settlement_content_conflict"


def test_source_payload_projection_rejects_record_values_not_in_raw_payload(tmp_path, monkeypatch):
    root, manifest = _make_project(tmp_path)
    db = tmp_path / "account.sqlite"
    monkeypatch.setattr(ledger, "_project_root", lambda: root)
    monkeypatch.setattr(ledger, "_repository_state", _repository_state)
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 11, 30, 16, 0, tzinfo=SH))
    ledger.register_preregistration(manifest, db_path=db, project_root=root)
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 1, 15, 10, tzinfo=SH))
    frozen = ledger.freeze_daily_batch(
        account_id="acct-a", round_id="round-a", signal_date="2026-12-01",
        input_cutoff_at="2026-12-01T15:05:00+08:00", candidates=[_candidate()], db_path=db,
    )
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 5, 16, 0, tzinfo=SH))
    evidence = _write_stock_evidence(
        root, account="acct-a", round_id="round-a", run_id=frozen["run_id"],
        day="2026-12-02", open_price=10.0, close_price=10.4,
    )
    doc = json.loads(evidence.read_text(encoding="utf-8"))
    doc["record"]["open"] = 900.0
    evidence.write_text(json.dumps(doc), encoding="utf-8")
    rejected = ledger.import_settlement_evidence_file(
        account_id="acct-a", round_id="round-a", evidence_file=evidence, db_path=db,
    )
    assert rejected["status"] == "blocked"
    assert rejected["reason"] == "settlement_record_not_reproduced_from_frozen_source_payload"


def test_formal_settlement_schema_migrates_cost_metric_columns_append_only(tmp_path):
    import sqlite3

    db = tmp_path / "old-formal.sqlite"
    old_schema = ledger._SCHEMA
    for declaration in (
        "    primary_equal_cost_excess_gross_equivalent REAL,\n",
        "    primary_net_minus_gross_benchmark_30bps REAL,\n",
        "    secondary_equal_cost_excess_gross_equivalent REAL,\n",
        "    secondary_net_minus_gross_benchmark_30bps REAL,\n",
    ):
        old_schema = old_schema.replace(declaration, "")
    with sqlite3.connect(db) as conn:
        conn.executescript(old_schema)

    ledger.ensure_schema(db)

    with ledger._connect(db, readonly=True) as conn:
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(formal_settlement_results)")}
    assert {
        "primary_equal_cost_excess_gross_equivalent",
        "primary_net_minus_gross_benchmark_30bps",
        "secondary_equal_cost_excess_gross_equivalent",
        "secondary_net_minus_gross_benchmark_30bps",
    } <= columns


def test_core_candidate_projection_keeps_gate_unknown_and_all_requested_codes(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "webui-user"))
    from webui.core import _build_formal_candidate_evidence

    projected = _build_formal_candidate_evidence(
        candidate_codes=["000001", "000002"],
        result_df=pd.DataFrame([{"股票代码": "000001", "综合评分": 70.0}]),
        details={},
        qfq_preflight={"stocks": {}},
        identity_evidence_by_code={},
        identity_summary={},
        signal_date="2026-12-01",
    )
    assert [row["code"] for row in projected] == ["000001", "000002"]
    assert projected[0]["candidate_state"] == "missing_input"
    assert projected[0]["raw_score"] == 70.0
    assert projected[0]["post_gate_status"] == "unknown"
    assert projected[0]["post_gate_amount_trillion"] is None
    assert "same_day_security_identity_missing_or_unverified" in projected[0]["post_gate_reason"]
    assert projected[1]["candidate_state"] == "not_scored"
    assert projected[1]["raw_score"] is None


def test_core_entry_derives_post_gate_from_registered_raw_turnover_payload(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "webui-user"))
    from webui.core import _build_formal_candidate_evidence

    root, manifest = _make_project(tmp_path)
    db = tmp_path / "account.sqlite"
    monkeypatch.setattr(ledger, "_project_root", lambda: root)
    monkeypatch.setattr(ledger, "_repository_state", _repository_state)
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 11, 30, 16, 0, tzinfo=SH))
    assert ledger.register_preregistration(manifest, db_path=db, project_root=root)["status"] == "preregistered"
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 1, 15, 10, tzinfo=SH))
    evidence_file = _write_turnover_evidence(
        root, account="acct-a", round_id="round-a", job_id="job-123",
    )
    imported_turnover = ledger.import_formal_turnover_evidence_file(
        account_id="acct-a", round_id="round-a", review_job_id="job-123",
        signal_date="2026-12-01", input_cutoff_at="2026-12-01T15:05:00+08:00",
        source_file=evidence_file, db_path=db,
    )
    assert imported_turnover["status"] == "imported"
    assert ledger.import_formal_turnover_evidence_file(
        account_id="acct-a", round_id="round-a", review_job_id="job-123",
        signal_date="2026-12-01", input_cutoff_at="2026-12-01T15:05:00+08:00",
        source_file=evidence_file, db_path=db,
    )["status"] == "idempotent"
    conflicting_source = _write_turnover_evidence(
        root, account="acct-a", round_id="round-a", job_id="job-123",
        amounts=(400_000_000_000, 400_000_000_000, 400_000_000_000),
    )
    assert ledger.import_formal_turnover_evidence_file(
        account_id="acct-a", round_id="round-a", review_job_id="job-123",
        signal_date="2026-12-01", input_cutoff_at="2026-12-01T15:05:00+08:00",
        source_file=conflicting_source, db_path=db,
    )["status"] == "conflict"
    shared = {
        "candidate_codes": ["000001"],
        "result_df": pd.DataFrame([{"股票代码": "000001", "综合评分": 70.0}]),
        "details": {},
        "qfq_preflight": {"stocks": {"000001": {
            "status": "already_complete", "market_status": "verified",
            "source": "fixture-qfq", "adjustment_contract_id": "fixture-qfq-v1",
            "adjustment_anchor_date": "2026-12-01",
            "anchor_bar_ref": {"batch_id": "qfq-batch", "payload_sha256": "c" * 64,
                              "received_at": "2026-12-01T15:02:00+08:00"},
            "observation_batch_refs": [{"batch_id": "qfq-batch", "payload_sha256": "c" * 64}],
            "qfq_snapshot_sha256": "d" * 64,
        }}},
        "identity_evidence_by_code": {"000001": {
            "identity_status": "verified_non_st", "status_evidence_sha256": "e" * 64,
            "status_contract_id": "identity-contract-v1",
        }},
        "identity_summary": {"local_snapshot_id": "identity-snapshot-1"},
        "signal_date": "2026-12-01", "review_rows": [{"code": "000001", "admission": {
            "eligible": True, "policy_version": "existing-policy-v1", "reasons": [],
        }}],
        "account_id": "acct-a", "round_id": "round-a", "review_job_id": "job-123",
        "input_cutoff_at": "2026-12-01T15:05:00+08:00", "db_path": db,
    }
    candidate = _build_formal_candidate_evidence(**shared)[0]
    assert candidate["pre_gate_status"] == "pass"
    assert candidate["post_gate_status"] == "pass"
    assert candidate["post_gate_amount_trillion"] == 1.5
    assert candidate["post_gate_source"] == "test-market-turnover-v1"
    assert candidate["evidence_refs"]["admission_snapshot_sha256"]
    assert candidate["evidence_refs"]["market_turnover_evidence_sha256"]
    first_freeze = ledger.freeze_daily_batch(
        account_id="acct-a", round_id="round-a", signal_date="2026-12-01",
        input_cutoff_at="2026-12-01T15:05:00+08:00", candidates=[candidate], db_path=db,
    )
    assert first_freeze["status"] == "frozen", first_freeze.get("candidate_blockers") or first_freeze

    second = _write_turnover_evidence(
        root, account="acct-a", round_id="round-a", job_id="job-124",
        amounts=(400_000_000_000, 400_000_000_000, 400_000_000_000),
    )
    assert ledger.import_formal_turnover_evidence_file(
        account_id="acct-a", round_id="round-a", review_job_id="job-124",
        signal_date="2026-12-01", input_cutoff_at="2026-12-01T15:05:00+08:00",
        source_file=second, db_path=db,
    )["status"] == "imported"
    shared["review_job_id"] = "job-124"
    rejected = _build_formal_candidate_evidence(**shared)[0]
    assert rejected["post_gate_status"] == "fail"
    assert rejected["post_gate_amount_trillion"] == 1.2
    conflicting_freeze = ledger.freeze_daily_batch(
        account_id="acct-a", round_id="round-a", signal_date="2026-12-01",
        input_cutoff_at="2026-12-01T15:05:00+08:00", candidates=[rejected], db_path=db,
    )
    assert conflicting_freeze["status"] == "conflict"


def test_formal_turnover_evidence_rejects_cross_account_job_and_wrong_cutoff(tmp_path, monkeypatch):
    root, manifest = _make_project(tmp_path)
    db = tmp_path / "account.sqlite"
    monkeypatch.setattr(ledger, "_project_root", lambda: root)
    monkeypatch.setattr(ledger, "_repository_state", _repository_state)
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 11, 30, 16, 0, tzinfo=SH))
    ledger.register_preregistration(manifest, db_path=db, project_root=root)
    monkeypatch.setattr(ledger, "_server_now", lambda: datetime(2026, 12, 1, 15, 10, tzinfo=SH))
    evidence = _write_turnover_evidence(
        root, account="acct-a", round_id="round-a", job_id="job-123",
    )
    cross_account = ledger.verify_formal_turnover_evidence_file(
        account_id="acct-b", round_id="round-a", review_job_id="job-123",
        signal_date="2026-12-01", input_cutoff_at="2026-12-01T15:05:00+08:00",
        evidence_file=evidence, db_path=db,
    )
    wrong_job = ledger.verify_formal_turnover_evidence_file(
        account_id="acct-a", round_id="round-a", review_job_id="job-other",
        signal_date="2026-12-01", input_cutoff_at="2026-12-01T15:05:00+08:00",
        evidence_file=evidence, db_path=db,
    )
    late_cutoff = ledger.verify_formal_turnover_evidence_file(
        account_id="acct-a", round_id="round-a", review_job_id="job-123",
        signal_date="2026-12-01", input_cutoff_at="2026-12-01T15:06:00+08:00",
        evidence_file=evidence, db_path=db,
    )
    assert cross_account["status"] == wrong_job["status"] == late_cutoff["status"] == "unknown"


def test_settlement_derivation_keeps_entry_limit_up_not_filled_and_delays_exit_limit_down():
    def bar(day, *, open_status="tradable", close_status="tradable", open_price=10.0, close_price=10.5):
        return {
            "code": "000001", "trade_date": day,
            "open": open_price, "close": close_price,
            "open_execution_status": open_status, "close_execution_status": close_status,
            "open_status_source_ref": f"fixture://open/{day}",
            "open_status_payload_sha256": "a" * 64,
            "open_event_at": f"{day}T09:30:00+08:00",
            "open_status_received_at": f"{day}T09:31:00+08:00",
            "close_status_source_ref": f"fixture://close/{day}",
            "close_status_payload_sha256": "b" * 64,
            "close_event_at": f"{day}T15:00:00+08:00",
            "close_status_received_at": f"{day}T15:01:00+08:00",
            "price_source_ref": f"fixture://price/{day}",
            "price_payload_sha256": "c" * 64,
            "adjustment_contract_id": "fixture-qfq-v1", "adjustment_mode": "qfq",
            "price_received_at": f"{day}T15:02:00+08:00",
        }

    day_inputs = {
        "000001": {
            "2026-12-02": bar("2026-12-02"),
            "2026-12-04": bar("2026-12-04", close_status="limit_down"),
            "2026-12-07": bar("2026-12-07", close_price=10.8),
        }
    }
    delayed = ledger._derive_candidate_settlement(
        signal_date="2026-12-01", code="000001", eligible_pool_codes=["000001"],
        daily_inputs=day_inputs, secondary_index_inputs={},
        now=datetime(2026, 12, 8, 16, 0, tzinfo=SH),
    )
    assert delayed["settlement_status"] == "settled"
    assert delayed["exit_session"] == "2026-12-07"
    assert delayed["delay_sessions"] == 1

    day_inputs["000001"]["2026-12-02"] = bar("2026-12-02", open_status="limit_up")
    not_filled = ledger._derive_candidate_settlement(
        signal_date="2026-12-01", code="000001", eligible_pool_codes=["000001"],
        daily_inputs=day_inputs, secondary_index_inputs={},
        now=datetime(2026, 12, 8, 16, 0, tzinfo=SH),
    )
    assert not_filled["settlement_status"] == "not_filled"
    assert not_filled["entry_price"] is None

def test_core_skips_formal_candidate_projection_without_valid_registration(monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", "isolated-formal-user")
    from webui.core import _formal_validation_round_is_registered

    assert not _formal_validation_round_is_registered({})
    assert not _formal_validation_round_is_registered({"active_round_id": "round-a"})
    assert not _formal_validation_round_is_registered({
        "formal_writes_enabled": False, "active_round_id": "round-a",
    })
    assert _formal_validation_round_is_registered({
        "formal_writes_enabled": True, "active_round_id": "round-a",
    })
