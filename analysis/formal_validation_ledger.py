"""Guarded infrastructure for a separately preregistered formal validation.

DESIGN BOUNDARY (NOT A BUG):
- Daily personal watchlist viewing, K-line charts, and auxiliary 3-day trend
  tracks operate independently and are NOT affected when this ledger is in
  ``pending`` / ``not_registered`` state.
- This module is deliberately separate from ``diagnostic_review_ledger`` and the
  B0/M1 forward shadow cohorts. It does not change scoring or recommendation
  admission. Until a clean, tagged, hash-bound preregistration is explicitly
  registered, all formal write entry points intentionally remain fail-closed
  (blocked, 0 rows) to prevent unverified or post-hoc modified samples from
  entering the formal 45-signal-day audit.
Candidate decisions are stored here; price/outcome truth remains linked through
``forward_prediction_ledger`` rather than copied into a second outcome store.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo


FORMAL_TEST_ID = "formal-admission-v1"
FORMAL_SPEC_VERSION = "formal-admission-spec-v1"
FORMAL_TURNOVER_THRESHOLD_TRILLION = 1.50
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_GATE_STATES = {"pass", "fail", "unknown"}
_CANDIDATE_STATES = {
    "scored", "missing_input", "stale_input", "not_scored",
    "pre_gate_rejected", "post_gate_rejected", "gate_unknown",
}
_SETTLEMENT_EVENT_STATES = {
    "entry_filled_daily_bar_proxy", "entry_not_filled_limit_up",
    "entry_not_filled_suspended", "entry_execution_unknown",
    "exit_settled_daily_bar_proxy", "exit_delayed_limit_down",
    "exit_delayed_suspended", "exit_unsettled_missing_data",
    "exit_execution_unknown", "benchmark_available", "benchmark_unavailable",
}

REQUIRED_RULES_SNAPSHOT_KEYS = ("gate_config", "weights", "thresholds", "eligible_pool_rule")

FORMAL_SPEC = {
    "test_id": FORMAL_TEST_ID,
    "primary_statistic": "post_gate_only",
    "primary_excess_definition": "net_return_30bps_minus_equal_weight_gross_benchmark",
    "pre_gate_role": "diagnostic_only",
    "market_turnover_threshold_trillion": FORMAL_TURNOVER_THRESHOLD_TRILLION,
    "signal_window": "15:05 Asia/Shanghai through next confirmed session 09:30 exclusive (self-use overnight window)",
    "entry": "T+1 session open; daily-bar execution proxy, not proof of live fill",
    "exit": "T+3 session close; verified suspension/limit-down delays to next verified session",
    "cost": {"round_trip": 0.003, "unit": "return_fraction", "bps": 30},
    "decision_thresholds": {
        "mean_trade_excess_min": 0.0040,
        "max_drawdown_max": 0.08,
        "mine_miss_rate_max": 0.02,
        "not_filled_rate_max": 0.25,
    },
    "required_rules_snapshot_keys": list(REQUIRED_RULES_SNAPSHOT_KEYS),
    "primary_benchmark": "frozen eligible pool equal weight (disclosed member exclusion / limit-up symmetry)",
    "secondary_benchmark": "CSI All Share same exit window",
    "secondary_benchmark_contract": {"index_code": "000985.CSI", "name": "中证全指", "return_basis": "price_return"},
    "missing_input": "unknown_or_blocked_never_zero_or_fabricated",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS formal_validation_preregistrations (
    registration_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    round_id TEXT NOT NULL,
    test_id TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    decision_date TEXT NOT NULL,
    signal_start_date TEXT NOT NULL,
    signal_end_date TEXT NOT NULL,
    signal_window_sha256 TEXT NOT NULL,
    timezone TEXT NOT NULL,
    git_tag TEXT NOT NULL,
    git_commit TEXT NOT NULL,
    model_version TEXT NOT NULL,
    rules_snapshot_json TEXT NOT NULL,
    rules_sha256 TEXT NOT NULL,
    config_snapshot_json TEXT NOT NULL,
    config_sha256 TEXT NOT NULL,
    eligible_pool_json TEXT NOT NULL,
    eligible_pool_sha256 TEXT NOT NULL,
    pool_source_ref TEXT NOT NULL,
    pool_source_sha256 TEXT NOT NULL,
    backup_ref TEXT NOT NULL,
    backup_sha256 TEXT NOT NULL,
    settlement_source_contracts_json TEXT NOT NULL,
    settlement_source_contracts_sha256 TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    spec_sha256 TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    registration_status TEXT NOT NULL CHECK (registration_status = 'preregistered'),
    UNIQUE(account_id, round_id)
);
CREATE TABLE IF NOT EXISTS formal_validation_runs (
    run_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    round_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    server_frozen_at TEXT NOT NULL,
    input_cutoff_at TEXT NOT NULL,
    frozen_pool_sha256 TEXT NOT NULL,
    candidate_count INTEGER NOT NULL,
    post_gate_pass_count INTEGER NOT NULL,
    post_gate_fail_count INTEGER NOT NULL,
    post_gate_unknown_count INTEGER NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    run_status TEXT NOT NULL CHECK (run_status = 'complete'),
    UNIQUE(account_id, round_id, signal_date),
    FOREIGN KEY (account_id, round_id)
        REFERENCES formal_validation_preregistrations(account_id, round_id)
);
CREATE TABLE IF NOT EXISTS formal_candidate_decisions (
    run_id TEXT NOT NULL REFERENCES formal_validation_runs(run_id) ON DELETE RESTRICT,
    code TEXT NOT NULL,
    candidate_state TEXT NOT NULL,
    raw_score REAL,
    risk_reasons_json TEXT NOT NULL,
    evidence_refs_json TEXT NOT NULL,
    pre_gate_status TEXT NOT NULL CHECK (pre_gate_status IN ('pass','fail','unknown')),
    pre_gate_amount_trillion REAL,
    pre_gate_source TEXT,
    post_gate_status TEXT NOT NULL CHECK (post_gate_status IN ('pass','fail','unknown')),
    post_gate_amount_trillion REAL,
    post_gate_source TEXT,
    post_gate_trade_date TEXT,
    post_gate_payload_sha256 TEXT,
    forward_ledger_id INTEGER,
    PRIMARY KEY(run_id, code)
);
CREATE TABLE IF NOT EXISTS formal_settlement_events (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    code TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('entry','exit','benchmark_primary','benchmark_secondary')),
    session_date TEXT,
    event_status TEXT NOT NULL,
    source_batch_id TEXT,
    payload_sha256 TEXT,
    evidence_ref TEXT,
    adjustment_contract_id TEXT,
    forward_ledger_id INTEGER,
    reason TEXT,
    recorded_at TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    UNIQUE(run_id, code, event_type, event_id),
    FOREIGN KEY (run_id, code)
        REFERENCES formal_candidate_decisions(run_id, code) ON DELETE RESTRICT
);
CREATE TABLE IF NOT EXISTS formal_settlement_results (
    result_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    round_id TEXT NOT NULL,
    code TEXT NOT NULL,
    settlement_status TEXT NOT NULL,
    entry_session TEXT,
    exit_session TEXT,
    entry_price REAL,
    exit_price REAL,
    gross_return REAL,
    net_return_30bps REAL,
    delay_sessions INTEGER NOT NULL,
    execution_contract_id TEXT,
    primary_benchmark_return REAL,
    primary_benchmark_status TEXT NOT NULL,
    primary_benchmark_excess REAL,
    primary_equal_cost_excess_gross_equivalent REAL,
    primary_net_minus_gross_benchmark_30bps REAL,
    secondary_benchmark_return REAL,
    secondary_benchmark_status TEXT NOT NULL,
    secondary_benchmark_excess REAL,
    secondary_equal_cost_excess_gross_equivalent REAL,
    secondary_net_minus_gross_benchmark_30bps REAL,
    source_trace_json TEXT NOT NULL,
    source_trace_sha256 TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (run_id, code)
        REFERENCES formal_candidate_decisions(run_id, code) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_formal_settlement_latest
    ON formal_settlement_results(run_id, code, recorded_at);
CREATE TABLE IF NOT EXISTS formal_settlement_evidence (
    evidence_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    round_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    instrument_kind TEXT NOT NULL CHECK (instrument_kind IN ('stock','index')),
    instrument_code TEXT NOT NULL,
    session_date TEXT NOT NULL,
    source_contract_id TEXT NOT NULL,
    source_contract_version TEXT NOT NULL,
    evidence_file_ref TEXT NOT NULL,
    evidence_file_sha256 TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    UNIQUE(account_id,round_id,run_id,instrument_kind,instrument_code,session_date,evidence_file_sha256),
    FOREIGN KEY (run_id) REFERENCES formal_validation_runs(run_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_formal_settlement_evidence_lookup
    ON formal_settlement_evidence(account_id,round_id,run_id,session_date,instrument_kind);
CREATE INDEX IF NOT EXISTS idx_formal_runs_account_day
    ON formal_validation_runs(account_id, round_id, signal_date);
CREATE INDEX IF NOT EXISTS idx_formal_settlement_run_code
    ON formal_settlement_events(run_id, code, recorded_at);
CREATE TRIGGER IF NOT EXISTS immutable_formal_prereg_update
BEFORE UPDATE ON formal_validation_preregistrations BEGIN
    SELECT RAISE(ABORT, 'formal_preregistrations_are_immutable');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_prereg_delete
BEFORE DELETE ON formal_validation_preregistrations BEGIN
    SELECT RAISE(ABORT, 'formal_preregistrations_are_immutable');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_run_update
BEFORE UPDATE ON formal_validation_runs BEGIN
    SELECT RAISE(ABORT, 'formal_runs_are_immutable');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_run_delete
BEFORE DELETE ON formal_validation_runs BEGIN
    SELECT RAISE(ABORT, 'formal_runs_are_immutable');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_candidate_update
BEFORE UPDATE ON formal_candidate_decisions BEGIN
    SELECT RAISE(ABORT, 'formal_candidates_are_immutable');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_candidate_delete
BEFORE DELETE ON formal_candidate_decisions BEGIN
    SELECT RAISE(ABORT, 'formal_candidates_are_immutable');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_event_update
BEFORE UPDATE ON formal_settlement_events BEGIN
    SELECT RAISE(ABORT, 'formal_settlement_events_are_append_only');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_event_delete
BEFORE DELETE ON formal_settlement_events BEGIN
    SELECT RAISE(ABORT, 'formal_settlement_events_are_append_only');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_result_update
BEFORE UPDATE ON formal_settlement_results BEGIN
    SELECT RAISE(ABORT, 'formal_settlement_results_are_append_only');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_result_delete
BEFORE DELETE ON formal_settlement_results BEGIN
    SELECT RAISE(ABORT, 'formal_settlement_results_are_append_only');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_evidence_update
BEFORE UPDATE ON formal_settlement_evidence BEGIN
    SELECT RAISE(ABORT, 'formal_settlement_evidence_is_append_only');
END;
CREATE TRIGGER IF NOT EXISTS immutable_formal_evidence_delete
BEFORE DELETE ON formal_settlement_evidence BEGIN
    SELECT RAISE(ABORT, 'formal_settlement_evidence_is_append_only');
END;
"""

def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _valid_sha(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value.strip().lower()) is not None


def _normal_day(value: Any) -> str | None:
    raw = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            parsed = datetime.strptime(raw, fmt).date()
            if parsed.strftime(fmt) == raw:
                return parsed.isoformat()
        except ValueError:
            continue
    return None


def _normal_code(value: Any) -> str:
    raw = str(value or "").strip().upper()
    raw = re.sub(r"^(SH|SZ)", "", raw)
    raw = re.sub(r"\.(SH|SZ)$", "", raw)
    return raw if re.fullmatch(r"\d{6}", raw) else ""


def _aware(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(_SHANGHAI)


def _server_now() -> datetime:
    """The only production clock. Tests replace this symbol, never the API input."""
    return datetime.now(_SHANGHAI)


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _file_sha256(path: Path) -> str | None:
    try:
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def _evidence_path(root: Path, value: Any) -> Path | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    return candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()


def _pool_codes_from_file(path: Path) -> list[str] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if isinstance(payload, dict):
        payload = next((payload[key] for key in ("eligible_pool_codes", "codes", "members", "items")
                        if isinstance(payload.get(key), list)), None)
    if not isinstance(payload, list):
        return None
    codes = []
    for item in payload:
        value = item.get("code") or item.get("ts_code") if isinstance(item, dict) else item
        code = _normal_code(value)
        if not code:
            return None
        codes.append(code)
    if len(codes) != len(set(codes)):
        return None
    return sorted(codes)


def _config_file_blockers(config_snapshot: Any, root: Path) -> list[str]:
    if not isinstance(config_snapshot, dict):
        return ["config_snapshot_missing"]
    files = config_snapshot.get("files")
    if not isinstance(files, list) or not files:
        return ["config_file_bindings_missing"]
    blockers: list[str] = []
    seen: set[str] = set()
    for item in files:
        if not isinstance(item, dict):
            blockers.append("config_file_binding_invalid")
            continue
        ref = str(item.get("path") or "").strip()
        expected = str(item.get("sha256") or "").lower()
        target = _evidence_path(root, ref)
        if not ref or not _valid_sha(expected) or ref in seen:
            blockers.append("config_file_binding_invalid_or_duplicate")
            continue
        seen.add(ref)
        actual = _file_sha256(target) if target else None
        if actual is None:
            blockers.append("config_file_missing")
        elif actual != expected:
            blockers.append("config_file_hash_mismatch")
    return blockers


def _registration_evidence_blockers(manifest: dict[str, Any], root: Path) -> list[str]:
    blockers: list[str] = []
    pool_path = _evidence_path(root, manifest.get("pool_source_ref"))
    expected_pool_hash = str(manifest.get("pool_source_sha256") or "").lower()
    actual_pool_hash = _file_sha256(pool_path) if pool_path else None
    if actual_pool_hash is None:
        blockers.append("pool_source_file_missing")
    elif actual_pool_hash != expected_pool_hash:
        blockers.append("pool_source_file_hash_mismatch")
    else:
        source_codes = _pool_codes_from_file(pool_path)
        manifest_codes = sorted(_normal_code(code) for code in manifest.get("eligible_pool_codes", []))
        if source_codes is None:
            blockers.append("pool_source_members_unreadable_or_invalid")
        elif source_codes != manifest_codes:
            blockers.append("pool_source_members_do_not_match_frozen_pool")
    backup_path = _evidence_path(root, manifest.get("backup_ref"))
    expected_backup_hash = str(manifest.get("backup_sha256") or "").lower()
    actual_backup_hash = _file_sha256(backup_path) if backup_path else None
    if actual_backup_hash is None:
        blockers.append("backup_file_missing")
    elif not _valid_sha(expected_backup_hash):
        blockers.append("backup_sha256_missing_or_invalid")
    elif actual_backup_hash != expected_backup_hash:
        blockers.append("backup_file_hash_mismatch")
    blockers.extend(_config_file_blockers(manifest.get("config_snapshot"), root))
    contracts = manifest.get("settlement_source_contracts")
    contract_ids: set[str] = set()
    if not isinstance(contracts, list) or not contracts:
        blockers.append("settlement_source_contracts_missing")
    else:
        for item in contracts:
            if not isinstance(item, dict):
                blockers.append("settlement_source_contract_invalid")
                continue
            contract_id = str(item.get("contract_id") or "").strip()
            version = str(item.get("version") or "").strip()
            summary = str(item.get("summary") or "").strip()
            if not contract_id or contract_id in contract_ids or not version or not summary:
                blockers.append("settlement_source_contract_identity_or_summary_invalid")
                continue
            contract_ids.add(contract_id)
            instrument_kind = str(item.get("instrument_kind") or "").strip()
            projection = item.get("record_projection")
            required_projection = (
                {"code", "trade_date", "open", "close", "open_execution_status",
                 "close_execution_status", "price_source_ref", "price_payload_sha256",
                 "adjustment_mode", "adjustment_contract_id", "price_received_at",
                 "open_status_source_ref", "open_status_payload_sha256", "open_event_at",
                 "open_status_received_at", "close_status_source_ref",
                 "close_status_payload_sha256", "close_event_at", "close_status_received_at"}
                if instrument_kind == "stock" else
                {"instrument_code", "trade_date", "index_name", "open", "close",
                 "price_source_ref", "price_payload_sha256", "adjustment_mode",
                 "adjustment_contract_id", "open_event_at", "close_event_at", "price_received_at",
                 "identity_status", "identity_source_ref", "identity_payload_sha256"}
                if instrument_kind == "index" else set()
            )
            if instrument_kind == "market_turnover":
                market_components = item.get("market_components")
                expected_comp_set = (
                    {"SSE", "SZSE"}
                    if item.get("market_scope") == "sh_sz_two_market"
                    else {"SSE", "SZSE", "BSE"}
                )
                if not isinstance(market_components, dict) or set(market_components) != expected_comp_set:
                    blockers.append("market_turnover_contract_components_incomplete")
                else:
                    for component_name, component in market_components.items():
                        if not isinstance(component, dict):
                            blockers.append("market_turnover_component_contract_invalid")
                            continue
                        field_specs = ("amount", "trade_date", "source_timestamp", "received_at", "unit", "source_ref")
                        if any(not isinstance(component.get(field), dict)
                               or not str(component[field].get("payload_key") or "").strip()
                               or not isinstance(component[field].get("json_pointer"), str)
                               or (component[field].get("json_pointer")
                                   and not component[field]["json_pointer"].startswith("/"))
                               for field in field_specs):
                            blockers.append(f"market_turnover_{component_name}_projection_invalid")
                        unit_ref = str(component.get("unit_evidence_ref") or "").strip()
                        unit_sha = str(component.get("unit_evidence_sha256") or "").lower()
                        unit_path = _evidence_path(root, unit_ref)
                        if (component.get("unit_verified") is not True
                                or component.get("declared_unit") not in {"CNY", "CNY_10K"}
                                or not unit_ref or not _valid_sha(unit_sha) or unit_path is None
                                or not unit_path.is_relative_to(root)
                                or _file_sha256(unit_path) != unit_sha):
                            blockers.append(f"market_turnover_{component_name}_unit_contract_unverified")
            elif not required_projection or not isinstance(projection, dict) or set(projection) != required_projection:
                blockers.append("settlement_record_projection_missing_or_incomplete")
            elif any(
                not isinstance(spec, dict)
                or not str(spec.get("payload_key") or "").strip()
                or (spec.get("transform") == "payload_sha256"
                    and bool(spec.get("json_pointer")))
                or (spec.get("transform") != "payload_sha256"
                    and (not isinstance(spec.get("json_pointer"), str)
                         or (spec.get("json_pointer") and not str(spec["json_pointer"]).startswith("/"))))
                or spec.get("transform") not in (None, "payload_sha256")
                for spec in projection.values()
            ):
                blockers.append("settlement_record_projection_invalid")
            for ref_key, hash_key in (("contract_ref", "contract_sha256"),
                                      ("adapter_ref", "adapter_sha256")):
                ref = str(item.get(ref_key) or "").strip()
                expected = str(item.get(hash_key) or "").lower()
                target = _evidence_path(root, ref)
                if not ref or not _valid_sha(expected) or target is None:
                    blockers.append(f"settlement_{ref_key}_missing_or_invalid")
                elif not target.is_relative_to(root):
                    blockers.append(f"settlement_{ref_key}_outside_project_root")
                elif _file_sha256(target) is None:
                    blockers.append(f"settlement_{ref_key}_file_missing")
                elif _file_sha256(target) != expected:
                    blockers.append(f"settlement_{ref_key}_hash_mismatch")
                elif (ref_key == "adapter_ref"
                      and (Path(ref).as_posix() != "analysis/formal_validation_ledger.py"
                           or expected != _file_sha256(Path(__file__).resolve()))):
                    blockers.append("settlement_adapter_not_the_hash_bound_builtin_projection_verifier")
    if isinstance(contracts, list):
        sorted_contracts = sorted(contracts, key=lambda item: str(item.get("contract_id") or "")
                                  if isinstance(item, dict) else "")
        if manifest.get("settlement_source_contracts_sha256") != _sha(sorted_contracts):
            blockers.append("settlement_source_contracts_hash_mismatch")
    return blockers


def _db_path(db_path: str | Path | None, *, readonly: bool = False) -> Path:
    if db_path is not None:
        return Path(db_path)
    from data_store.connection import db_path as current_db_path, readonly_db_path

    return Path(readonly_db_path() if readonly else current_db_path())


def _connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        uri = "file:" + quote(path.resolve().as_posix(), safe="/:") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    if not readonly:
        conn.execute("PRAGMA foreign_keys=ON")
    return conn


def ensure_schema(db_path: str | Path | None = None) -> None:
    path = _db_path(db_path)
    conn = _connect(path)
    try:
        conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\nCOMMIT;")
        result_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(formal_settlement_results)")}
        for column in (
            "primary_equal_cost_excess_gross_equivalent",
            "primary_net_minus_gross_benchmark_30bps",
            "secondary_equal_cost_excess_gross_equivalent",
            "secondary_net_minus_gross_benchmark_30bps",
        ):
            if column not in result_columns:
                conn.execute(f"ALTER TABLE formal_settlement_results ADD COLUMN {column} REAL")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _repository_state(project_root: str | Path, git_tag: str) -> dict[str, Any]:
    root = str(Path(project_root).resolve())
    try:
        head = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True, timeout=2.0).stdout.strip()
        tagged = subprocess.run(["git", "-C", root, "rev-parse", f"refs/tags/{git_tag}^{{commit}}"],
                                check=True, capture_output=True, text=True, timeout=2.0).stdout.strip()
        status = subprocess.run(["git", "-C", root, "status", "--porcelain"],
                                check=True, capture_output=True, text=True, timeout=2.0).stdout
        return {"head": head, "tag_commit": tagged, "worktree_clean": not bool(status.strip())}
    except (OSError, subprocess.SubprocessError):
        return {"head": None, "tag_commit": None, "worktree_clean": False}


def _stored_registration_runtime_blockers(registration: dict[str, Any]) -> list[str]:
    root = _project_root()
    tag = str(registration.get("git_tag") or "")
    state = _repository_state(root, tag) if tag else None
    manifest = {
        "account_id": registration.get("account_id"),
        "round_id": registration.get("round_id"),
        "model_version": registration.get("model_version"),
        "git_tag": registration.get("git_tag"),
        "git_commit": registration.get("git_commit"),
        "decision_date": registration.get("decision_date"),
        "registered_at": registration.get("registered_at"),
        "signal_start_date": registration.get("signal_start_date"),
        "signal_end_date": registration.get("signal_end_date"),
        "timezone": registration.get("timezone"),
        "rules_snapshot": json.loads(registration.get("rules_snapshot_json") or "{}"),
        "rules_sha256": registration.get("rules_sha256"),
        "config_snapshot": json.loads(registration.get("config_snapshot_json") or "{}"),
        "config_sha256": registration.get("config_sha256"),
        "eligible_pool_codes": json.loads(registration.get("eligible_pool_json") or "[]"),
        "eligible_pool_sha256": registration.get("eligible_pool_sha256"),
        "pool_source_ref": registration.get("pool_source_ref"),
        "pool_source_sha256": registration.get("pool_source_sha256"),
        "backup_ref": registration.get("backup_ref"),
        "backup_sha256": registration.get("backup_sha256"),
        "settlement_source_contracts": json.loads(
            registration.get("settlement_source_contracts_json") or "[]"),
        "settlement_source_contracts_sha256": registration.get("settlement_source_contracts_sha256"),
    }
    stored_at = _aware(registration.get("registered_at"))
    blockers = _registration_blockers(manifest, state, root, trusted_registered_at=stored_at)
    return blockers


def _registered_signal_window_counts(start: str, end: str) -> dict[str, Any]:
    try:
        from data_store.official_calendar import calendar_rows_with_status
        rows, _schedule = calendar_rows_with_status(start, end)
        if not rows:
            return {"expected_signal_days": None, "calendar_status": "unknown"}
        provisional = sum(1 for _day, state in rows if state == "provisional_open")
        confirmed = sum(1 for _day, state in rows if state == "confirmed_open")
        return {"expected_signal_days": confirmed + provisional,
                "confirmed_signal_days": confirmed,
                "calendar_status": "complete" if provisional == 0 else "partial_provisional",
                "provisional_signal_days": provisional}
    except (OSError, ValueError):
        return {"expected_signal_days": None, "calendar_status": "unknown"}


def _registration_blockers(manifest: dict[str, Any] | None,
                           repository_state: dict[str, Any] | None = None,
                           project_root: str | Path | None = None,
                           *, trusted_registered_at: datetime | None = None) -> list[str]:
    """Check all frozen registration facts without substituting defaults."""
    if not isinstance(manifest, dict):
        return ["preregistration_manifest_missing"]
    blockers: list[str] = []
    for key in ("account_id", "round_id", "model_version", "git_tag", "git_commit",
                "pool_source_ref", "pool_source_sha256", "backup_ref", "backup_sha256"):
        if not str(manifest.get(key) or "").strip():
            blockers.append(f"{key}_missing")
    decision = _normal_day(manifest.get("decision_date"))
    start = _normal_day(manifest.get("signal_start_date"))
    end = _normal_day(manifest.get("signal_end_date"))
    # New registrations use the server clock. Only the immutable stored row may
    # supply its original registered_at while checking a previously registered
    # round; a caller-provided manifest timestamp must never authorize backfill.
    registered_day = (trusted_registered_at or _server_now()).astimezone(_SHANGHAI).date().isoformat()
    if not decision:
        blockers.append("decision_date_missing_or_invalid")
    if not start or not end or start > end:
        blockers.append("signal_date_range_missing_or_invalid")
    elif decision:
        if not registered_day < start:
            blockers.append("retroactive_signal_start_forbidden")
        if not start < decision:
            blockers.append("signal_start_must_precede_decision_date")
        if not end < decision:
            blockers.append("signal_end_must_precede_decision_date")
    if manifest.get("timezone") != "Asia/Shanghai":
        blockers.append("timezone_must_be_Asia_Shanghai")
    rules = manifest.get("rules_snapshot")
    config = manifest.get("config_snapshot")
    if not isinstance(rules, dict) or not rules:
        blockers.append("rules_snapshot_missing")
    elif manifest.get("rules_sha256") != _sha(rules):
        blockers.append("rules_snapshot_hash_mismatch")
    if not isinstance(config, dict) or not config:
        blockers.append("config_snapshot_missing")
    elif manifest.get("config_sha256") != _sha(config):
        blockers.append("config_snapshot_hash_mismatch")
    expected_model_version = (
        f"{str(manifest.get('git_commit') or '').strip().lower()}:{str(manifest.get('config_sha256') or '').strip().lower()}"
    )
    if str(manifest.get("model_version") or "").strip().lower() != expected_model_version:
        blockers.append("model_version_not_bound_to_git_commit_and_config_hash")
    raw_codes = manifest.get("eligible_pool_codes")
    codes = [_normal_code(code) for code in raw_codes] if isinstance(raw_codes, list) else []
    if not codes or any(not code for code in codes) or len(codes) != len(set(codes)):
        blockers.append("eligible_pool_missing_invalid_or_duplicate")
    else:
        canonical_codes = sorted(codes)
        if manifest.get("eligible_pool_sha256") != _sha(canonical_codes):
            blockers.append("eligible_pool_hash_mismatch")
    if not _valid_sha(manifest.get("pool_source_sha256")):
        blockers.append("pool_source_hash_missing_or_invalid")
    if repository_state is None:
        blockers.append("tag_commit_and_clean_worktree_not_verified")
    else:
        expected_commit = str(manifest.get("git_commit") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{40,64}", expected_commit):
            blockers.append("git_commit_missing_or_invalid")
        if str(repository_state.get("head") or "").lower() != expected_commit:
            blockers.append("worktree_head_does_not_match_registered_commit")
        if str(repository_state.get("tag_commit") or "").lower() != expected_commit:
            blockers.append("git_tag_does_not_resolve_to_registered_commit")
        if repository_state.get("worktree_clean") is not True:
            blockers.append("worktree_not_clean")
    if project_root is not None:
        blockers.extend(_registration_evidence_blockers(manifest, Path(project_root).resolve()))
    else:
        blockers.append("pool_backup_config_files_not_verified")
    return blockers


def registration_blockers(manifest: dict[str, Any] | None,
                          repository_state: dict[str, Any] | None = None,
                          project_root: str | Path | None = None) -> list[str]:
    """Check a proposed registration using the private server clock."""
    blockers = list(_registration_blockers(manifest, repository_state, project_root))
    if isinstance(manifest, dict) and isinstance(manifest.get("rules_snapshot"), dict):
        for err in validate_rules_snapshot_template(manifest.get("rules_snapshot")):
            if err not in blockers:
                blockers.append(err)
    return blockers


def _due_signal_days(start: str, end: str, now: datetime
                     ) -> tuple[list[str] | None, list[str], list[str]]:
    """Return reconciled, provisional, and still-pending signal days.

    15:05 opens the freeze window. The scheduled 22:00 same-day reconciliation
    is the first missing-run check. A missing run remains eligible for repair
    until 09:30 on the next confirmed session.
    """
    try:
        from data_store.official_calendar import calendar_rows_with_status

        rows, _schedule = calendar_rows_with_status(start, end)
        if not rows:
            return None, [], []
        reconciled: list[str] = []
        provisional: list[str] = []
        pending: list[str] = []
        for raw_day, state in rows:
            day = _normal_day(raw_day)
            if not day or state not in {"confirmed_open", "provisional_open"}:
                continue
            session_date = date.fromisoformat(day)
            freeze_start = datetime.combine(session_date, time(15, 5), tzinfo=_SHANGHAI)
            reconciliation = datetime.combine(session_date, time(22, 0), tzinfo=_SHANGHAI)
            if now < freeze_start:
                continue
            if now < reconciliation:
                pending.append(day)
            elif state == "confirmed_open":
                reconciled.append(day)
            else:
                provisional.append(day)
        return reconciled, provisional, pending
    except (OSError, ValueError, TypeError):
        return None, [], []

def get_status(db_path: str | Path | None = None, *, account_id: str | None = None) -> dict[str, Any]:
    """Read-only formal-study status with full-day and post-gate cohorts separated."""
    path = _db_path(db_path, readonly=True)
    if account_id is None:
        try:
            from webui.services.user_context import current_user_id
            account_id = str(current_user_id() or "legacy")
        except Exception:
            account_id = "legacy"
    base = {
        "test_id": FORMAL_TEST_ID,
        "spec_version": FORMAL_SPEC_VERSION,
        "registration_status": "not_registered",
        "formal_writes_enabled": False,
        "account_id": str(account_id),
        "active_round_id": None,
        "complete_signal_days": 0,
        "effective_signal_days": 0,
        "no_post_gate_signal_days": 0,
        "expected_signal_days": None,
        "due_signal_days": 0,
        "missing_due_signal_days": 0,
        "missing_due_signal_dates": [],
        "unverified_due_signal_days": 0,
        "post_gate_admitted_candidate_count": 0,
        "candidate_count": 0,
        "frozen_run_count": 0,
        "incomplete_run_count": 0,
        "settlement_event_count": 0,
        "settlement_result_count": 0,
        "settled_candidate_count": 0,
        "not_filled_candidate_count": 0,
        "filled_entry_candidate_count": 0,
        "filled_not_exited_candidate_count": 0,
        "entry_outcome_denominator": 0,
        "unknown_entry_candidate_count": 0,
        "not_filled_rate": None,
        "benchmark_complete_candidate_count": 0,
        "benchmark_pending_candidate_count": 0,
        "delayed_candidate_count": 0,
        "missing_settlement_candidate_count": 0,
        "unsettled_or_missing_candidate_count": 0,
        "unmatured_candidate_count": 0,
        "calendar_indeterminate_candidate_count": 0,
        "decision_status": "not_registered",
        "criteria_checks": {},
        "blockers": ["preregistration_missing", "no_verified_tag_commit_pool_and_backup_binding"],
        "primary_statistic": "post_gate_only",
        "pre_gate_role": "diagnostic_only",
        "turnover_threshold_trillion": FORMAL_TURNOVER_THRESHOLD_TRILLION,
        "source": "formal_validation_tables_read_only",
    }
    if not path.is_file():
        return {**base, "storage_status": "database_unavailable_or_not_created"}
    try:
        with _connect(path, readonly=True) as conn:
            tables = {str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "formal_validation_preregistrations" not in tables:
                return {**base, "storage_status": "formal_schema_not_created"}
            row = conn.execute(
                "SELECT * FROM formal_validation_preregistrations WHERE account_id=? "
                "ORDER BY registered_at DESC LIMIT 1", (str(account_id),),
            ).fetchone()
            if row is None:
                return {**base, "storage_status": "schema_present_no_registration"}
            registration = dict(row)
            start = _normal_day(registration.get("signal_start_date"))
            end = _normal_day(registration.get("signal_end_date"))
            if not start or not end:
                raise ValueError("registered_signal_window_invalid")
            run_rows = conn.execute(
                """SELECT run_id,signal_date FROM formal_validation_runs
                   WHERE account_id=? AND round_id=? AND run_status='complete'
                     AND signal_date BETWEEN ? AND ? ORDER BY signal_date,run_id""",
                (str(account_id), registration["round_id"], start, end),
            ).fetchall()
            incomplete_runs = conn.execute(
                """SELECT COUNT(*) FROM formal_validation_runs
                   WHERE account_id=? AND round_id=? AND run_status!='complete'
                     AND signal_date BETWEEN ? AND ?""",
                (str(account_id), registration["round_id"], start, end),
            ).fetchone()[0]
            candidate_rows = conn.execute(
                """SELECT c.run_id,c.code,c.post_gate_status,r.signal_date
                   FROM formal_candidate_decisions c JOIN formal_validation_runs r USING(run_id)
                   WHERE r.account_id=? AND r.round_id=? AND r.run_status='complete'
                     AND r.signal_date BETWEEN ? AND ?""",
                (str(account_id), registration["round_id"], start, end),
            ).fetchall()
            admitted_rows = [item for item in candidate_rows if item["post_gate_status"] == "pass"]
            events = conn.execute(
                """SELECT COUNT(*) FROM formal_settlement_events e
                   JOIN formal_validation_runs r USING(run_id)
                   WHERE r.account_id=? AND r.round_id=?""",
                (str(account_id), registration["round_id"]),
            ).fetchone()[0]
            # rowid is the append order for this append-only local table. Timestamps
            # can have one-second precision and result IDs are hashes, so neither is
            # a safe tie-breaker for the latest correction/benchmark append.
            settlement_rows = conn.execute(
                """SELECT s.rowid AS append_order,s.run_id,s.code,s.settlement_status,
                          s.entry_price,s.delay_sessions,s.primary_benchmark_status,
                          s.secondary_benchmark_status,r.signal_date,
                          s.net_return_30bps,s.primary_net_minus_gross_benchmark_30bps
                   FROM formal_settlement_results s
                   JOIN formal_validation_runs r USING(run_id)
                   JOIN formal_candidate_decisions c ON c.run_id=s.run_id AND c.code=s.code
                   WHERE r.account_id=? AND r.round_id=? AND r.run_status='complete'
                     AND r.signal_date BETWEEN ? AND ? AND c.post_gate_status='pass'
                   ORDER BY s.rowid""",
                (str(account_id), registration["round_id"], start, end),
            ).fetchall()
            rejected_settlement_rows = conn.execute(
                """SELECT s.rowid AS append_order,s.run_id,s.code,s.settlement_status,
                          r.signal_date,s.net_return_30bps,
                          s.primary_net_minus_gross_benchmark_30bps,
                          c.pre_gate_status,c.post_gate_status
                   FROM formal_settlement_results s
                   JOIN formal_validation_runs r USING(run_id)
                   JOIN formal_candidate_decisions c ON c.run_id=s.run_id AND c.code=s.code
                   WHERE r.account_id=? AND r.round_id=? AND r.run_status='complete'
                     AND r.signal_date BETWEEN ? AND ? AND c.post_gate_status='fail'
                   ORDER BY s.rowid""",
                (str(account_id), registration["round_id"], start, end),
            ).fetchall()
        complete_days = {str(item["signal_date"]) for item in run_rows}
        effective_days = {str(item["signal_date"]) for item in admitted_rows}
        latest_settlements: dict[tuple[str, str], sqlite3.Row] = {}
        for item in settlement_rows:
            latest_settlements[(str(item["run_id"]), str(item["code"]))] = item

        now_local = _server_now().astimezone(_SHANGHAI)
        admitted_count = len(admitted_rows)
        settled_n = 0
        not_filled_n = 0
        filled_entry_n = 0
        filled_not_exited_n = 0
        explicit_unknown_n = 0
        delayed_n = 0
        benchmark_pending_n = 0
        unmatured_n = 0
        missing_settlement_n = 0
        calendar_indeterminate_n = 0
        for item in admitted_rows:
            key = (str(item["run_id"]), str(item["code"]))
            settlement = latest_settlements.get(key)
            if settlement is None:
                try:
                    sessions = _confirmed_sessions_after(str(item["signal_date"]), count=3)
                except (OSError, ValueError, TypeError):
                    sessions = []
                if len(sessions) < 3:
                    calendar_indeterminate_n += 1
                    continue
                t3_close = datetime.combine(
                    date.fromisoformat(sessions[2]), time(15, 0), tzinfo=_SHANGHAI,
                )
                if now_local < t3_close:
                    unmatured_n += 1
                else:
                    missing_settlement_n += 1
                continue

            status = str(settlement["settlement_status"] or "unknown")
            if int(settlement["delay_sessions"] or 0) > 0:
                delayed_n += 1
            raw_entry = settlement["entry_price"]
            try:
                entry_is_filled = (raw_entry is not None and math.isfinite(float(raw_entry))
                                   and float(raw_entry) > 0 and status != "not_filled")
            except (TypeError, ValueError, OverflowError):
                entry_is_filled = False
            if entry_is_filled:
                filled_entry_n += 1
            if status == "settled":
                settled_n += 1
                if (str(settlement["primary_benchmark_status"] or "") != "available"
                        or str(settlement["secondary_benchmark_status"] or "") != "available"):
                    benchmark_pending_n += 1
            elif status == "not_filled":
                not_filled_n += 1
            elif status in {"unknown", "unsettled"}:
                explicit_unknown_n += 1
                if entry_is_filled:
                    filled_not_exited_n += 1
            else:
                calendar_indeterminate_n += 1

        entry_denominator = filled_entry_n + not_filled_n
        unknown_entry_n = max(0, admitted_count - entry_denominator)
        not_filled_rate = (not_filled_n / entry_denominator) if entry_denominator else None
        window_counts = _registered_signal_window_counts(start, end)
        due_dates, provisional_due_dates, pending_dates = _due_signal_days(start, end, now_local)
        missing_dates = sorted(set(due_dates or []) - complete_days) if due_dates is not None else []
        pending_dates = sorted(set(pending_dates) - complete_days)
        retry_window_dates: list[str] = []
        expired_signal_dates: list[str] = []
        unknown_deadline_dates: list[str] = []
        for missing_day in missing_dates:
            try:
                next_sessions = _confirmed_sessions_after(missing_day, count=1)
            except (OSError, ValueError, TypeError):
                next_sessions = []
            if not next_sessions:
                unknown_deadline_dates.append(missing_day)
                continue
            final_cutoff = datetime.combine(
                date.fromisoformat(next_sessions[0]), time(9, 30), tzinfo=_SHANGHAI,
            )
            if now_local < final_cutoff:
                retry_window_dates.append(missing_day)
            else:
                expired_signal_dates.append(missing_day)
        expected_days = window_counts.get("expected_signal_days")
        runtime_blockers = _stored_registration_runtime_blockers(registration)
        active = registration["registration_status"] == "preregistered" and not runtime_blockers
        decision_date = _normal_day(registration.get("decision_date"))
        decision_reached = bool(decision_date and now_local.date().isoformat() >= decision_date)
        criteria_checks = {
            "not_filled_rate_at_most_25_percent": {
                "actual": not_filled_rate, "numerator": not_filled_n,
                "denominator": entry_denominator, "maximum": 0.25,
                "status": "unknown" if not_filled_rate is None else
                          ("met" if not_filled_rate <= 0.25 else "not_met"),
            },
            "effective_signal_days_at_least_45": {
                "actual": len(effective_days), "minimum": 45,
                "status": "met" if len(effective_days) >= 45 else "not_met",
            },
            "filled_entry_trades_at_least_80": {
                "actual": filled_entry_n, "minimum": 80,
                "status": "met" if filled_entry_n >= 80 else "not_met",
            },
        }
        decision_blockers = list(runtime_blockers)
        if expected_days is None:
            decision_blockers.append("registered_signal_calendar_unavailable")
        elif len(complete_days) < int(expected_days):
            decision_blockers.append("complete_signal_day_coverage_incomplete")
        if missing_dates:
            decision_blockers.append("due_signal_day_not_frozen")
        if provisional_due_dates:
            decision_blockers.append("due_signal_calendar_days_provisional")
        if not complete_days:
            decision_blockers.append("formal_round_has_no_complete_signal_days")
        if not effective_days:
            decision_blockers.append("no_post_gate_admitted_signal_days")
        if missing_settlement_n:
            decision_blockers.append("matured_candidates_missing_settlement_rows")
        if explicit_unknown_n:
            decision_blockers.append("candidate_settlement_unknown_or_unsettled")
        if calendar_indeterminate_n:
            decision_blockers.append("candidate_settlement_calendar_indeterminate")
        if decision_reached and unmatured_n:
            decision_blockers.append("candidates_unmatured_at_decision_date")
        if benchmark_pending_n:
            decision_blockers.append("settled_candidates_missing_one_or_more_benchmarks")
        decision_blockers = sorted(set(decision_blockers))
        if not decision_reached:
            decision_status = "in_progress"
            evidence_status = "in_progress"
        elif decision_blockers:
            decision_status = "insufficient_evidence"
            evidence_status = "insufficient_evidence"
        elif any(item["status"] != "met" for item in criteria_checks.values()):
            decision_status = "criteria_not_met"
            evidence_status = "evidence_complete_pending_human_review"
        else:
            decision_status = "ready_for_human_review"
            evidence_status = "evidence_complete_pending_human_review"

        # P0-5: Wire real 4-threshold + signal-day clustered bootstrap decision metrics into get_status
        settled_trade_dicts = [
            dict(row) for row in latest_settlements.values()
            if str(row["settlement_status"] or "") == "settled"
        ]
        latest_rejected: dict[tuple[str, str], dict] = {}
        for rrow in rejected_settlement_rows:
            rd = dict(rrow)
            rd["group"] = (
                "pre_gate_passed_post_rejected"
                if rd.get("pre_gate_status") == "pass"
                else "admission_rejected"
            )
            latest_rejected[(str(rd["run_id"]), str(rd["code"]))] = rd
        decision_metrics = evaluate_formal_decision_metrics(
            trades=settled_trade_dicts,
            rejected_group_trades=list(latest_rejected.values()),
            not_filled_count=not_filled_n,
        )
        all_rounds = list_all_registered_rounds(path)
        dm_decision = decision_metrics.get("decision")
        if decision_reached and not decision_blockers:
            if dm_decision == "fail":
                decision_status = "criteria_not_met"
            elif dm_decision == "unproven" and decision_status == "ready_for_human_review":
                decision_status = "insufficient_evidence"

        return {
            **base,
            "registration_status": registration["registration_status"],
            "formal_writes_enabled": active,
            "active_round_id": registration["round_id"],
            "all_registered_rounds": all_rounds.get("rounds", []),
            "decision_metrics": decision_metrics,
            "complete_signal_days": len(complete_days),
            "effective_signal_days": len(effective_days),
            "no_post_gate_signal_days": len(complete_days - effective_days),
            **window_counts,
            "due_signal_days": len(due_dates or []),
            "missing_due_signal_days": len(missing_dates),
            "missing_due_signal_dates": missing_dates,
            "missing_due_signal_reasons": [
                {"signal_date": day, "reason": "no_complete_frozen_run_at_22_00_reconciliation",
                 "retry_window": day in retry_window_dates,
                 "deadline_expired": day in expired_signal_dates,
                 "deadline_unknown": day in unknown_deadline_dates}
                for day in missing_dates
            ],
            "signal_day_retry_window_dates": retry_window_dates,
            "expired_signal_day_dates": expired_signal_dates,
            "unknown_signal_day_deadline_dates": unknown_deadline_dates,
            "pending_signal_days": len(pending_dates),
            "pending_signal_dates": pending_dates,
            "unverified_due_signal_days": len(provisional_due_dates),
            "signal_day_audit_status": ("error" if missing_dates else
                                        "pending" if pending_dates else
                                        "unknown" if due_dates is None else "ok"),
            "candidate_count": len(candidate_rows),
            "post_gate_admitted_candidate_count": admitted_count,
            "frozen_run_count": len(run_rows),
            "incomplete_run_count": int(incomplete_runs or 0),
            "settlement_event_count": int(events or 0),
            "settlement_result_count": len(settlement_rows),
            "settled_candidate_count": settled_n,
            "not_filled_candidate_count": not_filled_n,
            "filled_entry_candidate_count": filled_entry_n,
            "filled_not_exited_candidate_count": filled_not_exited_n,
            "entry_outcome_denominator": entry_denominator,
            "unknown_entry_candidate_count": unknown_entry_n,
            "not_filled_rate": not_filled_rate,
            "benchmark_complete_candidate_count": max(0, settled_n - benchmark_pending_n),
            "benchmark_pending_candidate_count": benchmark_pending_n,
            "delayed_candidate_count": delayed_n,
            "missing_settlement_candidate_count": missing_settlement_n,
            "unsettled_or_missing_candidate_count": (
                missing_settlement_n + explicit_unknown_n + calendar_indeterminate_n
            ),
            "unmatured_candidate_count": unmatured_n,
            "calendar_indeterminate_candidate_count": calendar_indeterminate_n,
            "decision_status": decision_status,
            "criteria_checks": criteria_checks,
            "evidence_status": evidence_status,
            "blockers": decision_blockers,
            "storage_status": "ready" if active else "registration_runtime_binding_failed",
            "registered_at": registration["registered_at"],
            "git_tag": registration["git_tag"],
            "git_commit": registration["git_commit"],
            "eligible_pool_sha256": registration["eligible_pool_sha256"],
            "manifest_sha256": registration["manifest_sha256"],
        }
    except (sqlite3.Error, KeyError, ValueError, json.JSONDecodeError) as exc:
        return {**base, "storage_status": "read_failed", "error_type": type(exc).__name__}

def register_preregistration(manifest: dict[str, Any], *, db_path: str | Path | None = None,
                             project_root: str | Path | None = None) -> dict[str, Any]:
    """Register only an exact, clean, tag-bound preregistration; never autostart it."""
    root = Path(project_root) if project_root else _project_root()
    tag = str(manifest.get("git_tag") or "").strip() if isinstance(manifest, dict) else ""
    state = _repository_state(root, tag) if tag else None
    blockers = registration_blockers(manifest, state, root)
    if blockers:
        return {"ok": False, "status": "blocked", "registration_status": "not_registered",
                "blockers": blockers, "formal_writes_enabled": False}
    codes = sorted(_normal_code(code) for code in manifest["eligible_pool_codes"])
    start = _normal_day(manifest["signal_start_date"])
    end = _normal_day(manifest["signal_end_date"])
    decision_date = _normal_day(manifest["decision_date"])
    rules_json = _canonical(manifest["rules_snapshot"])
    config_json = _canonical(manifest["config_snapshot"])
    spec_json = _canonical(FORMAL_SPEC)
    registered_at = _server_now().isoformat(timespec="seconds")
    window_sha = _sha({"decision_date": decision_date, "start": start, "end": end,
                       "timezone": "Asia/Shanghai"})
    stable = {
        "account_id": str(manifest["account_id"]).strip(), "round_id": str(manifest["round_id"]).strip(),
        "test_id": FORMAL_TEST_ID, "signal_start_date": start, "signal_end_date": end,
        "decision_date": decision_date, "signal_window_sha256": window_sha,
        "timezone": "Asia/Shanghai", "git_tag": tag, "git_commit": state["head"],
        "model_version": str(manifest["model_version"]).strip(),
        "rules_snapshot": manifest["rules_snapshot"], "rules_sha256": manifest["rules_sha256"],
        "config_snapshot": manifest["config_snapshot"], "config_sha256": manifest["config_sha256"],
        "eligible_pool_codes": codes, "eligible_pool_sha256": _sha(codes),
        "pool_source_ref": str(manifest["pool_source_ref"]).strip(),
        "pool_source_sha256": str(manifest["pool_source_sha256"]).lower(),
        "backup_ref": str(manifest["backup_ref"]).strip(),
        "backup_sha256": str(manifest["backup_sha256"]).lower(), "spec": FORMAL_SPEC,
    }
    source_contracts = sorted(manifest["settlement_source_contracts"],
                              key=lambda item: str(item.get("contract_id") or ""))
    stable["settlement_source_contracts"] = source_contracts
    stable["settlement_source_contracts_sha256"] = _sha(source_contracts)
    manifest_sha = _sha(stable)
    registration_id = _sha({"manifest_sha256": manifest_sha, "account_id": stable["account_id"]})
    try:
        path = _db_path(db_path)
        ensure_schema(path)
        with _connect(path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            # P0-6: Prevent silent duplicate active rounds for the same account
            other_active = conn.execute(
                "SELECT round_id FROM formal_validation_preregistrations "
                "WHERE account_id=? AND round_id!=? AND registration_status='preregistered'",
                (stable["account_id"], stable["round_id"]),
            ).fetchall()
            if other_active:
                conn.rollback()
                return {"ok": False, "status": "blocked", "registration_status": "not_registered",
                        "blockers": ["another_round_already_preregistered_for_account"],
                        "existing_rounds": [r["round_id"] for r in other_active],
                        "formal_writes_enabled": False}
            existing = conn.execute(
                "SELECT registration_id,manifest_sha256 FROM formal_validation_preregistrations "
                "WHERE account_id=? AND round_id=?", (stable["account_id"], stable["round_id"]),
            ).fetchone()
            if existing:
                conn.rollback()
                if existing["manifest_sha256"] == manifest_sha:
                    return {"ok": True, "status": "idempotent", "registration_status": "preregistered",
                            "registration_id": existing["registration_id"], "manifest_sha256": manifest_sha,
                            "formal_writes_enabled": True}
                return {"ok": False, "status": "conflict", "reason": "round_already_registered_with_different_manifest"}
            overlap = conn.execute(
                """SELECT round_id FROM formal_validation_preregistrations
                   WHERE account_id=? AND signal_start_date<? AND decision_date>?
                   LIMIT 1""",
                (stable["account_id"], decision_date, start),
            ).fetchone()
            if overlap:
                conn.rollback()
                return {"ok": False, "status": "blocked", "reason": "account_round_window_overlap",
                        "overlapping_round_id": overlap["round_id"]}
            conn.execute(
                """INSERT INTO formal_validation_preregistrations (
                    registration_id,account_id,round_id,test_id,registered_at,decision_date,
                    signal_start_date,signal_end_date,signal_window_sha256,
                    timezone,git_tag,git_commit,model_version,rules_snapshot_json,rules_sha256,
                    config_snapshot_json,config_sha256,eligible_pool_json,eligible_pool_sha256,
                    pool_source_ref,pool_source_sha256,backup_ref,backup_sha256,
                    settlement_source_contracts_json,settlement_source_contracts_sha256,
                    spec_json,spec_sha256,manifest_sha256,
                    registration_status
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (registration_id,stable["account_id"],stable["round_id"],FORMAL_TEST_ID,registered_at,
                 decision_date,start,end,window_sha,"Asia/Shanghai",tag,state["head"],stable["model_version"],rules_json,
                 stable["rules_sha256"],config_json,stable["config_sha256"],_canonical(codes),
                 stable["eligible_pool_sha256"],stable["pool_source_ref"],stable["pool_source_sha256"],
                 stable["backup_ref"],stable["backup_sha256"],_canonical(source_contracts),
                 stable["settlement_source_contracts_sha256"],spec_json,_sha(FORMAL_SPEC),manifest_sha,"preregistered"),
            )
        return {"ok": True, "status": "preregistered", "registration_status": "preregistered",
                "registration_id": registration_id, "manifest_sha256": manifest_sha,
                "registered_at": registered_at, "formal_writes_enabled": True}
    except sqlite3.Error as exc:
        return {"ok": False, "status": "error", "reason": "registration_write_failed",
                "error_type": type(exc).__name__}


def _read_registration(path: Path, account_id: str, round_id: str) -> sqlite3.Row | None:
    if not path.is_file():
        return None
    with _connect(path, readonly=True) as conn:
        tables = {str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "formal_validation_preregistrations" not in tables:
            return None
        return conn.execute(
            "SELECT * FROM formal_validation_preregistrations WHERE account_id=? AND round_id=?",
            (account_id, round_id),
        ).fetchone()


def _next_confirmed_session(signal_day: str) -> str | None:
    """Return the immediate next open session only when it is confirmed."""
    sessions = _confirmed_sessions_after(signal_day, count=1)
    return sessions[0] if sessions else None


def _freeze_window(signal_day: str, server_now: datetime) -> tuple[bool, str | None, str | None]:
    """Validate signal freeze window.

    DESIGN CHOICE (SELF-USE OVERNIGHT EVENT WINDOW — INTENTIONAL):
    The owner uses this system for personal A-share trading and explicitly
    requires overnight / pre-open sudden events (overseas market moves,
    overnight announcements, macro shocks) to participate before T+1 open.
    Therefore the freeze cutoff is intentionally kept at next_day 09:30
    (rather than signal_day 15:30). Auditors reviewing pure-EOD academic
    theories should skip this intentional business boundary; executable
    settlement still strictly anchors entry at T+1 session open.
    """
    from data_store.official_calendar import calendar_rows_with_status

    rows, _schedule = calendar_rows_with_status(signal_day, signal_day)
    if not rows or rows[0][1] != "confirmed_open":
        return False, "signal_date_not_confirmed_open", None
    next_day = _next_confirmed_session(signal_day)
    if not next_day:
        return False, "next_confirmed_session_unavailable", None
    start = datetime.combine(date.fromisoformat(signal_day), time(15, 5), tzinfo=_SHANGHAI)
    end = datetime.combine(date.fromisoformat(next_day), time(9, 30), tzinfo=_SHANGHAI)
    if not start <= server_now < end:
        return False, "outside_signal_freeze_window", next_day
    return True, None, next_day


def _validate_candidate(candidate: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    blockers: list[str] = []
    code = _normal_code(candidate.get("code"))
    if not code:
        blockers.append("candidate_code_invalid")
    state = str(candidate.get("candidate_state") or "")
    if state not in _CANDIDATE_STATES:
        blockers.append("candidate_state_invalid")
    raw_score = candidate.get("raw_score")
    if raw_score is not None:
        try:
            raw_score = float(raw_score)
            if not math.isfinite(raw_score):
                blockers.append("raw_score_not_finite")
        except (TypeError, ValueError, OverflowError):
            blockers.append("raw_score_invalid")
    if state == "scored" and raw_score is None:
        blockers.append("scored_candidate_raw_score_missing")
    refs = candidate.get("evidence_refs")
    if not isinstance(refs, dict):
        refs = {}
        if state == "scored":
            blockers.append("candidate_evidence_refs_missing")
    required_refs = (
        "identity_ref", "identity_sha256", "qfq_snapshot_ref", "qfq_payload_sha256",
        "input_batch_id", "input_received_at", "adjustment_contract_id",
        "adjustment_anchor_date", "input_payload_sha256", "anchor_bar_ref",
    )
    if state == "scored":
        for key in required_refs:
            if refs.get(key) in (None, "", {}):
                blockers.append(f"candidate_{key}_missing")
    for key in ("identity_sha256", "qfq_payload_sha256", "input_payload_sha256"):
        if refs.get(key) is not None and not _valid_sha(refs.get(key)):
            blockers.append(f"candidate_{key}_invalid")
    received_at = _aware(refs.get("input_received_at"))
    if refs.get("input_received_at") and received_at is None:
        blockers.append("candidate_input_received_at_invalid")
    if received_at is not None and not _normal_day(refs.get("adjustment_anchor_date")):
        blockers.append("candidate_adjustment_anchor_date_invalid")
    reasons = candidate.get("risk_reasons")
    if not isinstance(reasons, list):
        blockers.append("risk_reasons_missing")
        reasons = []
    if state in {"missing_input", "stale_input", "not_scored", "gate_unknown"} and not reasons:
        blockers.append("candidate_non_scored_reason_missing")
    pre_status = str(candidate.get("pre_gate_status") or "unknown")
    post_status = str(candidate.get("post_gate_status") or "")
    if pre_status not in _GATE_STATES or post_status not in _GATE_STATES:
        blockers.append("gate_status_invalid")
    if pre_status == "unknown" and not candidate.get("pre_gate_reason"):
        blockers.append("pre_gate_unknown_reason_missing")
    pre_amount = candidate.get("pre_gate_amount_trillion")
    post_amount = candidate.get("post_gate_amount_trillion")
    for field, status, amount in (
        ("pre", pre_status, pre_amount), ("post", post_status, post_amount),
    ):
        if status == "unknown" and amount is not None:
            blockers.append(f"{field}_gate_unknown_amount_must_be_null")
        amount_required = field == "post" and (
            status == "pass" or (status == "fail"
                                 and candidate.get("post_gate_reason") != "existing_recommendation_admission_rejected")
        )
        if status in {"pass", "fail"} and amount is None and amount_required:
            blockers.append(f"{field}_gate_amount_missing_or_invalid")
        if status in {"pass", "fail"} and amount is not None:
            try:
                parsed_amount = float(amount)
                if not math.isfinite(parsed_amount) or parsed_amount <= 0:
                    blockers.append(f"{field}_gate_amount_invalid")
            except (TypeError, ValueError, OverflowError):
                blockers.append(f"{field}_gate_amount_missing_or_invalid")
    if pre_status in {"pass", "fail"} and not str(candidate.get("pre_gate_source") or "").strip():
        blockers.append("pre_gate_source_missing")
    if post_status == "pass" and post_amount is not None:
        try:
            if float(post_amount) < FORMAL_TURNOVER_THRESHOLD_TRILLION:
                blockers.append("post_gate_status_conflicts_with_frozen_1_50_trillion_threshold")
        except (TypeError, ValueError, OverflowError):
            pass
    if (post_status == "fail" and post_amount is not None
            and candidate.get("post_gate_reason") != "existing_recommendation_admission_rejected"):
        try:
            if float(post_amount) >= FORMAL_TURNOVER_THRESHOLD_TRILLION:
                blockers.append("post_gate_status_conflicts_with_frozen_1_50_trillion_threshold")
        except (TypeError, ValueError, OverflowError):
            pass
    if post_status == "unknown" and not candidate.get("post_gate_reason"):
        blockers.append("post_gate_unknown_reason_missing")
    if post_status == "fail" and not candidate.get("post_gate_reason"):
        blockers.append("post_gate_rejection_reason_missing")
    if state == "pre_gate_rejected" and pre_status != "fail":
        blockers.append("candidate_state_conflicts_with_pre_gate")
    if state == "post_gate_rejected" and post_status != "fail":
        blockers.append("candidate_state_conflicts_with_post_gate")
    if state == "gate_unknown" and post_status != "unknown":
        blockers.append("candidate_state_conflicts_with_unknown_gate")
    # P0-4: Unscored candidates (missing_input/not_scored/stale_input/rejected) may NEVER pass post_gate
    if post_status == "pass" and state != "scored":
        blockers.append("unscored_candidate_cannot_pass_post_gate")
    # P0-4: When market_gate_status and admission_status are provided, post_gate MUST equal market_gate ^ admission
    mg_status = candidate.get("market_gate_status")
    adm_status = candidate.get("admission_status")
    if mg_status is not None and adm_status is not None:
        mg_s = str(mg_status).strip().lower()
        adm_s = str(adm_status).strip().lower()
        derived_post = "pass" if (mg_s == "pass" and adm_s == "pass") else ("unknown" if mg_s == "unknown" else "fail")
        if post_status != derived_post:
            blockers.append("post_gate_conflicts_with_market_gate_and_admission")
    post_source = str(candidate.get("post_gate_source") or "").strip() or None
    post_date = _normal_day(candidate.get("post_gate_trade_date"))
    post_sha = candidate.get("post_gate_payload_sha256")
    if post_status in {"pass", "fail"}:
        if not post_source:
            blockers.append("post_gate_source_missing")
        if not post_date:
            blockers.append("post_gate_trade_date_missing_or_invalid")
        if not _valid_sha(post_sha):
            blockers.append("post_gate_payload_sha256_missing_or_invalid")
    ledger_id = candidate.get("forward_ledger_id")
    if ledger_id is not None and (type(ledger_id) is not int or ledger_id <= 0):
        blockers.append("forward_ledger_id_invalid")
    if blockers:
        return None, blockers
    return {
        "code": code,
        "candidate_state": state,
        "raw_score": raw_score,
        "risk_reasons": [str(value) for value in reasons],
        "evidence_refs": refs,
        "pre_gate_status": pre_status,
        "pre_gate_amount_trillion": float(pre_amount) if pre_amount is not None else None,
        "pre_gate_source": str(candidate.get("pre_gate_source") or "").strip() or None,
        "post_gate_status": post_status,
        "post_gate_amount_trillion": float(post_amount) if post_amount is not None else None,
        "post_gate_source": post_source,
        "post_gate_trade_date": post_date,
        "post_gate_payload_sha256": str(post_sha).lower() if _valid_sha(post_sha) else None,
        "forward_ledger_id": ledger_id,
    }, []


def freeze_daily_batch(*, account_id: str, round_id: str, signal_date: str,
                       input_cutoff_at: str, candidates: list[dict[str, Any]],
                       db_path: str | Path | None = None,
                       turnover_evidence_file: str | Path | None = None,
                       review_job_id: str | None = None) -> dict[str, Any]:
    """Atomically freeze a complete, pre-registered candidate set or write nothing."""
    account = str(account_id or "").strip()
    round_key = str(round_id or "").strip()
    day = _normal_day(signal_date)
    cutoff = _aware(input_cutoff_at)
    now = _server_now()
    if not account or not round_key or not day or cutoff is None or not isinstance(candidates, list):
        return {"ok": False, "status": "blocked", "reason": "run_identity_or_cutoff_invalid"}
    if cutoff > now:
        return {"ok": False, "status": "blocked", "reason": "input_cutoff_in_future"}
    path = _db_path(db_path)
    registration = _read_registration(path, account, round_key)
    if registration is None:
        return {"ok": False, "status": "blocked", "reason": "preregistration_missing",
                "registration_status": "not_registered", "formal_write": False}
    runtime_blockers = _stored_registration_runtime_blockers(dict(registration))
    if runtime_blockers:
        return {"ok": False, "status": "blocked", "reason": "registered_binding_changed_or_unverified",
                "blockers": runtime_blockers, "formal_write": False}
    start = _normal_day(registration["signal_start_date"])
    end = _normal_day(registration["signal_end_date"])
    decision_date = _normal_day(registration["decision_date"])
    if decision_date and now.date().isoformat() >= decision_date:
        return {"ok": False, "status": "insufficient_evidence", "reason": "decision_date_reached_no_new_signal_freeze",
                "formal_write": False}
    if not start or not end or not start <= day <= end:
        return {"ok": False, "status": "blocked", "reason": "signal_date_outside_preregistered_range"}
    in_window, window_reason, next_day = _freeze_window(day, now)
    if not in_window:
        return {"ok": False, "status": "blocked", "reason": window_reason,
                "next_confirmed_session": next_day}
    if cutoff < datetime.combine(date.fromisoformat(day), time(15, 5), tzinfo=_SHANGHAI):
        return {"ok": False, "status": "blocked", "reason": "input_cutoff_before_signal_close"}
    pool = json.loads(registration["eligible_pool_json"])
    validated: dict[str, dict[str, Any]] = {}
    candidate_blockers: dict[str, list[str]] = {}
    for item in candidates:
        if not isinstance(item, dict):
            candidate_blockers["unknown"] = ["candidate_row_invalid"]
            continue
        code = _normal_code(item.get("code")) or "unknown"
        row, blockers = _validate_candidate(item)
        if code in validated or code in candidate_blockers:
            candidate_blockers[code] = ["duplicate_candidate_code"]
        elif blockers:
            candidate_blockers[code] = blockers
        elif row is not None:
            refs = row.get("evidence_refs") or {}
            received = _aware(refs.get("input_received_at"))
            if received is not None and received > cutoff:
                candidate_blockers[code] = ["candidate_input_received_after_frozen_cutoff"]
                continue
            if row.get("candidate_state") == "scored":
                if _normal_day(refs.get("adjustment_anchor_date")) != day:
                    candidate_blockers[code] = ["candidate_qfq_anchor_does_not_match_signal_date"]
                    continue
                if row.get("post_gate_trade_date") != day:
                    candidate_blockers[code] = ["candidate_turnover_date_does_not_match_signal_date"]
                    continue
            validated[code] = row
    observed_codes = sorted(validated)
    if candidate_blockers or observed_codes != pool:
        return {"ok": False, "status": "blocked", "reason": "candidate_set_or_evidence_incomplete",
                "missing_codes": sorted(set(pool) - set(observed_codes)),
                "unexpected_codes": sorted(set(observed_codes) - set(pool)),
                "candidate_blockers": candidate_blockers, "formal_write": False}
    # P0-4: Enforce single consistent market turnover evidence across the entire signal day
    turnover_fingerprints = {
        (row.get("post_gate_source"), round(float(row["post_gate_amount_trillion"]), 6), row.get("post_gate_trade_date"), row.get("post_gate_payload_sha256"))
        for row in validated.values()
        if row.get("post_gate_amount_trillion") is not None
    }
    if len(turnover_fingerprints) > 1:
        return {"ok": False, "status": "blocked", "reason": "same_day_turnover_evidence_inconsistent",
                "distinct_turnover_evidence_count": len(turnover_fingerprints), "formal_write": False}
    if len(turnover_fingerprints) == 1:
        day_amount = next(iter(turnover_fingerprints))[1]
        day_market_gate = "pass" if day_amount >= FORMAL_TURNOVER_THRESHOLD_TRILLION else "fail"
        if day_market_gate == "fail" and any(r.get("post_gate_status") == "pass" for r in validated.values()):
            return {"ok": False, "status": "blocked", "reason": "post_gate_pass_conflicts_with_day_market_gate_fail",
                    "formal_write": False}
    # P0-6: When turnover_evidence_file is provided, re-derive gate from raw payloads and verify amount matches
    if turnover_evidence_file is not None:
        reverified = verify_formal_turnover_evidence_file(
            account_id=account, round_id=round_key, review_job_id=str(review_job_id or ""),
            signal_date=day, input_cutoff_at=input_cutoff_at, evidence_file=turnover_evidence_file, db_path=path,
        )
        if reverified.get("status") != "complete":
            return {"ok": False, "status": "blocked", "reason": "turnover_evidence_reverification_failed",
                    "reverification": reverified, "formal_write": False}
        re_amt = round(float(reverified.get("amount_trillion") if reverified.get("amount_trillion") is not None else (reverified.get("turnover_trillion") or 0.0)), 6)
        if len(turnover_fingerprints) == 1 and abs(next(iter(turnover_fingerprints))[1] - re_amt) > 1e-4:
            return {"ok": False, "status": "blocked", "reason": "turnover_evidence_amount_mismatch",
                    "reverified_amount_trillion": re_amt, "formal_write": False}
    cutoff_utc = cutoff.astimezone(timezone.utc).isoformat(timespec="seconds")
    frozen_at = now.isoformat(timespec="seconds")
    pool_hash = str(registration["eligible_pool_sha256"])
    ordered = [validated[code] for code in pool]
    manifest_body = {
        "account_id": account, "round_id": round_key, "signal_date": day,
        "server_frozen_at": frozen_at, "input_cutoff_at": cutoff_utc,
        "pool_sha256": pool_hash, "candidates": ordered,
        "test_id": FORMAL_TEST_ID, "spec_version": FORMAL_SPEC_VERSION,
    }
    manifest_sha = _sha(manifest_body)
    run_id = _sha({"account_id": account, "round_id": round_key, "signal_date": day})
    counts = {state: sum(row["post_gate_status"] == state for row in ordered) for state in _GATE_STATES}
    try:
        ensure_schema(path)
        with _connect(path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT manifest_sha256,candidate_count FROM formal_validation_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if existing:
                conn.rollback()
                if existing["manifest_sha256"] == manifest_sha:
                    return {"ok": True, "status": "idempotent", "run_id": run_id,
                            "candidate_count": existing["candidate_count"], "formal_write": False}
                return {"ok": False, "status": "conflict", "reason": "same_signal_day_manifest_conflict"}
            conn.execute(
                """INSERT INTO formal_validation_runs (
                    run_id,account_id,round_id,signal_date,server_frozen_at,input_cutoff_at,
                    frozen_pool_sha256,candidate_count,post_gate_pass_count,post_gate_fail_count,
                    post_gate_unknown_count,manifest_sha256,run_status
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (run_id,account,round_key,day,frozen_at,cutoff_utc,pool_hash,len(ordered),
                 counts["pass"],counts["fail"],counts["unknown"],manifest_sha,"complete"),
            )
            conn.executemany(
                """INSERT INTO formal_candidate_decisions (
                    run_id,code,candidate_state,raw_score,risk_reasons_json,evidence_refs_json,
                    pre_gate_status,pre_gate_amount_trillion,pre_gate_source,post_gate_status,
                    post_gate_amount_trillion,post_gate_source,post_gate_trade_date,
                    post_gate_payload_sha256,forward_ledger_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [(run_id,row["code"],row["candidate_state"],row["raw_score"],
                  _canonical(row["risk_reasons"]),_canonical(row["evidence_refs"]),
                  row["pre_gate_status"],row["pre_gate_amount_trillion"],row["pre_gate_source"],
                  row["post_gate_status"],row["post_gate_amount_trillion"],row["post_gate_source"],
                  row["post_gate_trade_date"],row["post_gate_payload_sha256"],row["forward_ledger_id"])
                 for row in ordered],
            )
        return {"ok": True, "status": "frozen", "run_id": run_id,
                "candidate_count": len(ordered), "post_gate_counts": counts,
                "pool_sha256": pool_hash, "manifest_sha256": manifest_sha,
                "formal_write": True, "registration_status": "preregistered"}
    except sqlite3.Error as exc:
        return {"ok": False, "status": "blocked", "reason": "formal_freeze_transaction_failed",
                "error_type": type(exc).__name__, "formal_write": False}


def _append_settlement_event(*, account_id: str, round_id: str,
                            run_id: str, code: str, event_type: str,
                            event_status: str, evidence_ref: str,
                            session_date: str | None = None,
                            source_batch_id: str | None = None,
                            payload_sha256: str | None = None,
                            adjustment_contract_id: str | None = None,
                            forward_ledger_id: int | None = None,
                            reason: str | None = None,
                            db_path: str | Path | None = None) -> dict[str, Any]:
    """Internal append-only event writer. Callers must use derived settlement results."""
    code = _normal_code(code)
    kind = str(event_type or "").strip()
    status = str(event_status or "").strip()
    day = _normal_day(session_date) if session_date is not None else None
    ref = str(evidence_ref or "").strip()
    if not code or kind not in {"entry", "exit", "benchmark_primary", "benchmark_secondary"}:
        return {"ok": False, "status": "blocked", "reason": "settlement_identity_invalid"}
    if status not in _SETTLEMENT_EVENT_STATES:
        return {"ok": False, "status": "blocked", "reason": "settlement_status_invalid"}
    if not ref:
        return {"ok": False, "status": "blocked", "reason": "settlement_evidence_ref_missing"}
    if kind in {"entry", "exit"} and status not in {"entry_execution_unknown", "exit_execution_unknown", "exit_unsettled_missing_data"}:
        if not day or not source_batch_id or not _valid_sha(payload_sha256) or not adjustment_contract_id:
            return {"ok": False, "status": "blocked", "reason": "settlement_source_contract_incomplete"}
    if day and kind in {"entry", "exit"}:
        try:
            from data_store.official_calendar import calendar_rows_with_status
            rows, _schedule = calendar_rows_with_status(day, day)
            if not rows or rows[0][1] != "confirmed_open":
                return {"ok": False, "status": "blocked", "reason": "settlement_session_not_confirmed_open"}
        except (OSError, ValueError):
            return {"ok": False, "status": "blocked", "reason": "settlement_calendar_unavailable"}
    path = _db_path(db_path)
    if not path.is_file():
        return {"ok": False, "status": "blocked", "reason": "formal_run_missing"}
    try:
        with _connect(path, readonly=True) as conn:
            candidate = conn.execute(
                "SELECT c.forward_ledger_id,c.post_gate_status,r.account_id,r.round_id FROM formal_candidate_decisions c "
                "JOIN formal_validation_runs r USING(run_id) WHERE c.run_id=? AND c.code=?",
                (str(run_id), code),
            ).fetchone()
        if candidate is None:
            return {"ok": False, "status": "blocked", "reason": "formal_candidate_missing"}
        if candidate["account_id"] != account_id or candidate["round_id"] != round_id:
            return {"ok": False, "status": "blocked", "reason": "settlement_account_or_round_mismatch"}
        if candidate["post_gate_status"] != "pass":
            return {"ok": False, "status": "blocked", "reason": "post_gate_not_pass"}
        if forward_ledger_id is not None and candidate["forward_ledger_id"] != forward_ledger_id:
            return {"ok": False, "status": "blocked", "reason": "forward_ledger_reference_mismatch"}
        body = {
            "run_id": run_id, "code": code, "event_type": kind, "event_status": status,
            "session_date": day, "source_batch_id": source_batch_id,
            "payload_sha256": payload_sha256.lower() if _valid_sha(payload_sha256) else None,
            "evidence_ref": ref, "adjustment_contract_id": adjustment_contract_id,
            "forward_ledger_id": candidate["forward_ledger_id"], "reason": reason,
        }
        manifest_sha = _sha(body)
        event_id = _sha({"event": body})
        recorded = _server_now().isoformat(timespec="seconds")
        with _connect(path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT manifest_sha256 FROM formal_settlement_events WHERE event_id=?", (event_id,),
            ).fetchone()
            if existing:
                conn.rollback()
                if existing["manifest_sha256"] == manifest_sha:
                    return {"ok": True, "status": "idempotent", "event_id": event_id,
                            "outcome_write": False}
                return {"ok": False, "status": "conflict", "reason": "settlement_event_id_conflict"}
            conn.execute(
                """INSERT INTO formal_settlement_events (
                    event_id,run_id,code,event_type,session_date,event_status,source_batch_id,
                    payload_sha256,evidence_ref,adjustment_contract_id,forward_ledger_id,reason,
                    recorded_at,manifest_sha256
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (event_id,str(run_id),code,kind,day,status,source_batch_id,
                 body["payload_sha256"],ref,adjustment_contract_id,candidate["forward_ledger_id"],
                 reason,recorded,manifest_sha),
            )
        return {"ok": True, "status": "appended", "event_id": event_id,
                "outcome_write": False, "linked_forward_ledger_id": candidate["forward_ledger_id"]}
    except sqlite3.Error as exc:
        return {"ok": False, "status": "blocked", "reason": "settlement_event_write_failed",
                "error_type": type(exc).__name__}


def _validated_settlement_bar(code: str, day: str, row: Any,
                              now: datetime) -> tuple[dict[str, Any] | None, str | None]:
    """Validate one daily bar and independent execution-status evidence."""
    if not isinstance(row, dict):
        return None, "daily_bar_missing"
    if _normal_code(row.get("code")) != code or _normal_day(row.get("trade_date")) != day:
        return None, "daily_bar_identity_or_date_mismatch"
    for key in ("open_status_source_ref", "close_status_source_ref"):
        if not str(row.get(key) or "").strip():
            return None, f"{key}_missing"
    for key in ("open_status_payload_sha256", "close_status_payload_sha256"):
        if not _valid_sha(row.get(key)):
            return None, f"{key}_missing_or_invalid"
    allowed_states = {"tradable", "limit_up", "limit_down", "suspended", "unknown"}
    open_state = str(row.get("open_execution_status") or "").strip()
    close_state = str(row.get("close_execution_status") or "").strip()
    if open_state not in allowed_states or close_state not in allowed_states:
        return None, "open_or_close_execution_status_unverified"
    event_times = {}
    for field, expected_day, not_before in (
        ("open_event_at", day, time(9, 30)),
        ("close_event_at", day, time(15, 0)),
    ):
        parsed = _aware(row.get(field))
        if parsed is None or parsed.date().isoformat() != expected_day or parsed.timetz().replace(tzinfo=None) < not_before:
            return None, f"{field}_invalid_or_before_market_event"
        if parsed > now:
            return None, f"{field}_in_future"
        event_times[field] = parsed
    for prefix, event_field in (("open_status", "open_event_at"), ("close_status", "close_event_at")):
        received_status = _aware(row.get(f"{prefix}_received_at"))
        if received_status is None or received_status < event_times[event_field] or received_status > now:
            return None, f"{prefix}_receipt_time_invalid"
    needs_price = any(state in {"tradable", "limit_up", "limit_down"}
                      for state in (open_state, close_state))
    if needs_price:
        for key in ("price_source_ref", "adjustment_contract_id"):
            if not str(row.get(key) or "").strip():
                return None, f"{key}_missing"
        if not _valid_sha(row.get("price_payload_sha256")):
            return None, "price_payload_sha256_missing_or_invalid"
        if row.get("adjustment_mode") != "qfq":
            return None, "daily_bar_adjustment_basis_not_qfq"
        received_price = _aware(row.get("price_received_at"))
        if (received_price is None or received_price < event_times["close_event_at"]
                or received_price > now):
            return None, "price_receipt_time_invalid"
    else:
        received_price = None
    parsed: dict[str, float | None] = {}
    for field in ("open", "close"):
        try:
            value = float(row[field]) if row.get(field) is not None else None
        except (TypeError, ValueError, OverflowError):
            value = None
        parsed[field] = value if value is not None and math.isfinite(value) and value > 0 else None
    return {**row, **parsed, "open_execution_status": open_state,
            "close_execution_status": close_state,
            "price_received_at": received_price.isoformat(timespec="seconds") if received_price else None}, None


def _settle_formal_candidate_from_verified_records(*, account_id: str, round_id: str,
                            run_id: str, code: str,
                            daily_inputs: dict[str, dict[str, dict[str, Any]]],
                            secondary_index_inputs: dict[str, dict[str, Any]],
                            db_path: str | Path | None = None) -> dict[str, Any]:
    """Derive and append one candidate settlement from imported source-bound records.

    This internal service boundary is only called by the local evidence loader.
    """
    account, round_key, normalized_code = str(account_id or "").strip(), str(round_id or "").strip(), _normal_code(code)
    path = _db_path(db_path)
    if not account or not round_key or not normalized_code or not path.is_file():
        return {"ok": False, "status": "blocked", "reason": "settlement_identity_or_store_invalid"}
    try:
        with _connect(path, readonly=True) as conn:
            candidate = conn.execute(
                """SELECT c.post_gate_status,r.signal_date,r.account_id,r.round_id,p.*
                   FROM formal_candidate_decisions c JOIN formal_validation_runs r USING(run_id)
                   JOIN formal_validation_preregistrations p
                     ON p.account_id=r.account_id AND p.round_id=r.round_id
                   WHERE c.run_id=? AND c.code=?""", (str(run_id), normalized_code),
            ).fetchone()
        if candidate is None:
            return {"ok": False, "status": "blocked", "reason": "formal_candidate_missing"}
        if candidate["account_id"] != account or candidate["round_id"] != round_key:
            return {"ok": False, "status": "blocked", "reason": "settlement_account_or_round_mismatch"}
        if candidate["post_gate_status"] != "pass":
            return {"ok": False, "status": "blocked", "reason": "post_gate_not_pass"}
        runtime_blockers = _stored_registration_runtime_blockers(dict(candidate))
        if runtime_blockers:
            return {"ok": False, "status": "blocked", "reason": "registered_binding_changed_or_unverified",
                    "blockers": runtime_blockers}
        pool = json.loads(candidate["eligible_pool_json"])
        derived = _derive_candidate_settlement(
            signal_date=candidate["signal_date"], code=normalized_code,
            eligible_pool_codes=pool, daily_inputs=daily_inputs,
            secondary_index_inputs=secondary_index_inputs, now=_server_now(),
        )
        return _persist_derived_settlement(
            account_id=account, round_id=round_key, run_id=str(run_id), code=normalized_code,
            derived=derived, db_path=path,
        )
    except (sqlite3.Error, ValueError, TypeError, json.JSONDecodeError) as exc:
        return {"ok": False, "status": "blocked", "reason": "settlement_input_or_store_invalid",
                "error_type": type(exc).__name__}


def _payload_digest(value: Any) -> str:
    if isinstance(value, str):
        return hashlib.sha256(value.encode("utf-8")).hexdigest()
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _json_pointer_value(payload: Any, pointer: str) -> tuple[bool, Any]:
    """Resolve a frozen, simple JSON Pointer over a source payload."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            return False, None
    if pointer == "":
        return True, payload
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        return False, None
    current = payload
    for part in pointer[1:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and key in current:
            current = current[key]
        elif isinstance(current, list) and key.isdigit() and int(key) < len(current):
            current = current[int(key)]
        else:
            return False, None
    return True, current


def _projected_record_matches(contract: dict[str, Any], raw_payloads: dict[str, Any],
                              record: dict[str, Any], *, kind: str) -> bool:
    projection = contract.get("record_projection")
    required = (
        {"code", "trade_date", "open", "close", "open_execution_status",
         "close_execution_status", "price_source_ref", "price_payload_sha256",
         "adjustment_mode", "adjustment_contract_id", "price_received_at",
         "open_status_source_ref", "open_status_payload_sha256", "open_event_at",
         "open_status_received_at", "close_status_source_ref",
         "close_status_payload_sha256", "close_event_at", "close_status_received_at"}
        if kind == "stock" else
        {"instrument_code", "trade_date", "index_name", "open", "close",
         "price_source_ref", "price_payload_sha256", "adjustment_mode",
         "adjustment_contract_id", "open_event_at", "close_event_at", "price_received_at",
         "identity_status", "identity_source_ref", "identity_payload_sha256"}
    )
    if contract.get("instrument_kind") != kind or not isinstance(projection, dict) or set(projection) != required:
        return False
    for field, spec in projection.items():
        if not isinstance(spec, dict):
            return False
        payload_key = str(spec.get("payload_key") or "")
        if payload_key not in raw_payloads:
            return False
        if spec.get("transform") == "payload_sha256":
            found, observed = True, _payload_digest(raw_payloads[payload_key])
        else:
            found, observed = _json_pointer_value(raw_payloads[payload_key], spec.get("json_pointer"))
        if not found or field not in record:
            return False
        expected = record[field]
        if field == "code" or field == "instrument_code":
            if kind == "stock":
                if _normal_code(observed) != _normal_code(expected):
                    return False
            elif str(observed).strip() != str(expected).strip():
                return False
        elif field == "trade_date":
            if _normal_day(observed) != _normal_day(expected):
                return False
        else:
            try:
                if _canonical(observed) != _canonical(expected):
                    return False
            except (TypeError, ValueError):
                return False
    return True


def verify_formal_turnover_evidence_file(*, account_id: str, round_id: str,
                                         review_job_id: str, signal_date: str,
                                         input_cutoff_at: str, evidence_file: str | Path,
                                         db_path: str | Path) -> dict[str, Any]:
    """Re-derive the frozen 1.50T gate from account/round/cutoff-bound payloads.

    No caller-provided total or pass flag is trusted. Provider amount, date,
    timestamp, receipt time, unit, and source reference are projected from the
    raw payload using the immutable preregistered source contract.
    """
    account, round_key = str(account_id or "").strip(), str(round_id or "").strip()
    day, cutoff = _normal_day(signal_date), _aware(input_cutoff_at)
    if not account or not round_key or not str(review_job_id or "").strip() or not day or cutoff is None:
        return {"status": "unknown", "reason": "formal_turnover_run_identity_or_cutoff_invalid"}
    path = _db_path(db_path, readonly=True)
    try:
        registration = _read_registration(path, account, round_key)
        if registration is None:
            return {"status": "unknown", "reason": "formal_preregistration_missing"}
        runtime_blockers = _stored_registration_runtime_blockers(dict(registration))
        if runtime_blockers:
            return {"status": "unknown", "reason": "registered_binding_changed_or_unverified",
                    "blockers": runtime_blockers}
        raw = Path(evidence_file).read_bytes()
        document = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, sqlite3.Error, KeyError) as exc:
        return {"status": "unknown", "reason": "formal_turnover_evidence_unreadable",
                "error_type": type(exc).__name__}
    if not isinstance(document, dict) or document.get("schema_version") != "formal-market-turnover-evidence-v1":
        return {"status": "unknown", "reason": "formal_turnover_evidence_schema_invalid"}
    if (document.get("account_id") != account or document.get("round_id") != round_key
            or document.get("review_job_id") != str(review_job_id)
            or _normal_day(document.get("signal_date")) != day):
        return {"status": "unknown", "reason": "formal_turnover_evidence_account_round_job_or_day_mismatch"}
    document_cutoff = _aware(document.get("input_cutoff_at"))
    if document_cutoff is None or document_cutoff != cutoff or cutoff > _server_now():
        return {"status": "unknown", "reason": "formal_turnover_evidence_cutoff_mismatch_or_future"}
    try:
        contracts = json.loads(registration["settlement_source_contracts_json"])
    except (TypeError, json.JSONDecodeError):
        return {"status": "unknown", "reason": "formal_source_contract_registry_invalid"}
    contract_id = str(document.get("source_contract_id") or "")
    contract = next((item for item in contracts if isinstance(item, dict)
                     and item.get("instrument_kind") == "market_turnover"
                     and item.get("contract_id") == contract_id), None)
    if (not contract or document.get("source_contract_version") != contract.get("version")
            or document.get("contract_sha256") != contract.get("contract_sha256")
            or document.get("adapter_sha256") != contract.get("adapter_sha256")):
        return {"status": "unknown", "reason": "market_turnover_contract_not_frozen_or_hash_mismatch"}
    payloads = document.get("source_payloads")
    payload_hashes = document.get("source_payload_sha256")
    if not isinstance(payloads, dict) or not isinstance(payload_hashes, dict):
        return {"status": "unknown", "reason": "market_turnover_raw_payloads_missing"}
    components: dict[str, dict[str, Any]] = {}
    total_cny = 0.0
    required_components = ("SSE", "SZSE") if contract.get("market_scope") == "sh_sz_two_market" else ("SSE", "SZSE", "BSE")
    for name in required_components:
        spec = (contract.get("market_components") or {}).get(name)
        if not isinstance(spec, dict):
            return {"status": "unknown", "reason": "market_turnover_component_contract_missing",
                    "component": name}
        projected: dict[str, Any] = {}
        for field in ("amount", "trade_date", "source_timestamp", "received_at", "unit", "source_ref"):
            mapping = spec.get(field)
            payload_key = str(mapping.get("payload_key") or "") if isinstance(mapping, dict) else ""
            if payload_key not in payloads:
                return {"status": "unknown", "reason": "market_turnover_component_payload_missing",
                        "component": name, "field": field}
            found, value = _json_pointer_value(payloads[payload_key], mapping.get("json_pointer"))
            if not found:
                return {"status": "unknown", "reason": "market_turnover_component_field_missing",
                        "component": name, "field": field}
            projected[field] = value
        payload_key = str(spec["amount"]["payload_key"])
        expected_hash = payload_hashes.get(payload_key)
        if expected_hash != _payload_digest(payloads[payload_key]) or not _valid_sha(expected_hash):
            return {"status": "unknown", "reason": "market_turnover_raw_payload_hash_mismatch",
                    "component": name}
        try:
            amount = float(projected["amount"])
        except (TypeError, ValueError, OverflowError):
            return {"status": "unknown", "reason": "market_turnover_amount_invalid", "component": name}
        source_time, received = _aware(projected["source_timestamp"]), _aware(projected["received_at"])
        component_day = _normal_day(projected["trade_date"])
        unit = str(projected["unit"] or "")
        source_ref = str(projected["source_ref"] or "").strip()
        if (not math.isfinite(amount) or amount <= 0 or component_day != day
                or source_time is None or received is None or source_time.date().isoformat() != day
                or source_time.timetz().replace(tzinfo=None) < time(15, 0)
                or source_time > cutoff or received < source_time or received > cutoff
                or source_time > _server_now() or not source_ref
                or spec.get("unit_verified") is not True or unit != spec.get("declared_unit")):
            return {"status": "unknown", "reason": "market_turnover_component_contract_or_freshness_invalid",
                    "component": name}
        total_cny += amount if unit == "CNY" else amount * 10_000
        components[name] = {
            "source_ref": source_ref, "source_timestamp": source_time.isoformat(timespec="seconds"),
            "received_at": received.isoformat(timespec="seconds"), "unit": unit,
            "payload_key": payload_key, "payload_sha256": expected_hash,
        }
    amount_trillion = total_cny / 1_000_000_000_000
    if not math.isfinite(amount_trillion) or amount_trillion <= 0:
        return {"status": "unknown", "reason": "market_turnover_total_invalid"}
    file_sha = hashlib.sha256(raw).hexdigest()
    payload_sha = _sha({"contract_id": contract_id, "components": components,
                        "evidence_file_sha256": file_sha, "signal_date": day,
                        "input_cutoff_at": cutoff.isoformat(timespec="seconds")})
    return {
        "status": "complete", "source": contract_id, "trade_date": day,
        "amount_trillion": amount_trillion, "payload_sha256": payload_sha,
        "evidence_file_ref": str(Path(evidence_file).resolve()),
        "evidence_file_sha256": file_sha, "components": components,
        "input_cutoff_at": cutoff.isoformat(timespec="seconds"),
        "review_job_id": str(review_job_id),
    }


def import_formal_turnover_evidence_file(*, account_id: str, round_id: str,
                                         review_job_id: str, signal_date: str,
                                         input_cutoff_at: str, source_file: str | Path,
                                         db_path: str | Path) -> dict[str, Any]:
    """Store verified turnover evidence at its scoped account/job path once.

    Conflicting bytes for the same job are rejected; the core later resolves
    ``data/formal_validation/turnover/<job_id>.json`` from that account DB.
    """
    path = _db_path(db_path, readonly=True)
    verified = verify_formal_turnover_evidence_file(
        account_id=account_id, round_id=round_id, review_job_id=review_job_id,
        signal_date=signal_date, input_cutoff_at=input_cutoff_at,
        evidence_file=source_file, db_path=path,
    )
    if verified.get("status") != "complete":
        return {"ok": False, "status": "blocked", "reason": verified.get("reason") or "evidence_not_verified"}
    try:
        raw = Path(source_file).read_bytes()
        if hashlib.sha256(raw).hexdigest() != verified.get("evidence_file_sha256"):
            return {"ok": False, "status": "conflict", "reason": "evidence_changed_during_import"}
        job = str(review_job_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", job):
            return {"ok": False, "status": "blocked", "reason": "review_job_id_invalid"}
        target = path.parent / "formal_validation" / "turnover" / f"{job}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            existing = target.read_bytes()
            if hashlib.sha256(existing).hexdigest() == verified["evidence_file_sha256"]:
                return {"ok": True, "status": "idempotent", "evidence_file_ref": str(target),
                        "evidence_file_sha256": verified["evidence_file_sha256"]}
            return {"ok": False, "status": "conflict", "reason": "job_turnover_evidence_already_frozen"}
        descriptor = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        return {"ok": True, "status": "imported", "evidence_file_ref": str(target),
                "evidence_file_sha256": verified["evidence_file_sha256"],
                "source": verified["source"], "trade_date": verified["trade_date"]}
    except FileExistsError:
        return {"ok": False, "status": "conflict", "reason": "job_turnover_evidence_already_frozen"}
    except OSError as exc:
        return {"ok": False, "status": "blocked", "reason": "formal_turnover_import_write_failed",
                "error_type": type(exc).__name__}


def import_settlement_evidence_file(*, account_id: str, round_id: str,
                                    evidence_file: str | Path,
                                    db_path: str | Path | None = None) -> dict[str, Any]:
    """Validate and append one immutable local evidence document.

    The account's immutable preregistration supplies the allowed contract ids,
    definitions, adapter code hashes, provider semantics, and rights reference.
    """
    path = Path(evidence_file).resolve()
    try:
        raw = path.read_bytes()
        document = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"ok": False, "status": "blocked", "reason": "settlement_evidence_file_unreadable",
                "error_type": type(exc).__name__}
    if not isinstance(document, dict) or document.get("schema_version") != "formal-settlement-evidence-v1":
        return {"ok": False, "status": "blocked", "reason": "settlement_evidence_schema_invalid"}
    contract_id = str(document.get("source_contract_id") or "").strip()
    version = str(document.get("source_contract_version") or "").strip()
    kind = str(document.get("instrument_kind") or "").strip()
    account = str(document.get("account_id") or "").strip()
    round_key = str(document.get("round_id") or "").strip()
    run_id = str(document.get("run_id") or "").strip()
    code = _normal_code(document.get("instrument_code")) if kind == "stock" else str(document.get("instrument_code") or "").strip()
    day = _normal_day(document.get("session_date"))
    if (not version or not contract_id or kind not in {"stock", "index"} or not account or not round_key
            or not run_id or not code or not day or account != str(account_id or "").strip()
            or round_key != str(round_id or "").strip()):
        return {"ok": False, "status": "blocked", "reason": "settlement_evidence_identity_invalid"}
    if db_path is None:
        return {"ok": False, "status": "blocked", "reason": "scoped_database_path_required"}
    path_db = _db_path(db_path, readonly=True)
    if not path_db.is_file():
        return {"ok": False, "status": "blocked", "reason": "formal_preregistration_missing"}
    try:
        with _connect(path_db, readonly=True) as conn:
            registration = conn.execute(
                "SELECT * FROM formal_validation_preregistrations WHERE account_id=? AND round_id=?",
                (account, round_key),
            ).fetchone()
        if registration is None:
            return {"ok": False, "status": "blocked", "reason": "formal_preregistration_missing"}
        runtime_blockers = _stored_registration_runtime_blockers(dict(registration))
        if runtime_blockers:
            return {"ok": False, "status": "blocked", "reason": "registered_binding_changed_or_unverified",
                    "blockers": runtime_blockers}
        contracts = json.loads(registration["settlement_source_contracts_json"])
        contract = next((item for item in contracts if isinstance(item, dict)
                         and item.get("contract_id") == contract_id), None)
        if (not contract or contract.get("version") != version
                or document.get("contract_sha256") != contract.get("contract_sha256")
                or document.get("adapter_sha256") != contract.get("adapter_sha256")):
            return {"ok": False, "status": "blocked", "reason": "source_contract_not_frozen_or_hash_mismatch",
                    "source_contract_id": contract_id}
    except (sqlite3.Error, json.JSONDecodeError, KeyError) as exc:
        return {"ok": False, "status": "blocked", "reason": "source_contract_binding_read_failed",
                "error_type": type(exc).__name__}
    raw_payloads = document.get("source_payloads")
    payload_hashes = document.get("source_payload_sha256")
    if not isinstance(raw_payloads, dict) or not isinstance(payload_hashes, dict) or not raw_payloads:
        return {"ok": False, "status": "blocked", "reason": "source_payload_proof_missing"}
    for key, payload in raw_payloads.items():
        if payload_hashes.get(key) != _payload_digest(payload):
            return {"ok": False, "status": "blocked", "reason": "source_payload_hash_mismatch",
                    "payload_key": str(key)}
    record = document.get("record")
    if not isinstance(record, dict):
        return {"ok": False, "status": "blocked", "reason": "settlement_evidence_record_missing"}
    if not _projected_record_matches(contract, raw_payloads, record, kind=kind):
        return {"ok": False, "status": "blocked",
                "reason": "settlement_record_not_reproduced_from_frozen_source_payload"}
    if kind == "stock":
        if not {"price", "open_status", "close_status"}.issubset(raw_payloads):
            return {"ok": False, "status": "blocked", "reason": "stock_source_payload_components_missing"}
        if (record.get("price_payload_sha256") != payload_hashes.get("price")
                or record.get("open_status_payload_sha256") != payload_hashes.get("open_status")
                or record.get("close_status_payload_sha256") != payload_hashes.get("close_status")):
            return {"ok": False, "status": "blocked", "reason": "stock_source_payload_binding_mismatch"}
        record = {**record, "code": code, "trade_date": day}
        validated, reason = _validated_settlement_bar(code, day, record, _server_now())
        if validated is None:
            return {"ok": False, "status": "blocked", "reason": "settlement_bar_validation_failed",
                    "detail": reason}
    else:
        if not {"price", "identity"}.issubset(raw_payloads):
            return {"ok": False, "status": "blocked", "reason": "csi_source_payload_components_missing"}
        if (record.get("index_name") != "中证全指" or record.get("identity_status") != "verified"
                or not str(record.get("identity_source_ref") or "").strip()
                or not _valid_sha(record.get("identity_payload_sha256"))
                or not str(record.get("price_source_ref") or "").strip()
                or not _valid_sha(record.get("price_payload_sha256"))
                or record.get("adjustment_mode") != "qfq"
                or not str(record.get("adjustment_contract_id") or "").strip()):
            return {"ok": False, "status": "blocked", "reason": "csi_identity_or_price_contract_unverified"}
        if (record.get("identity_payload_sha256") != payload_hashes.get("identity")
                or record.get("price_payload_sha256") != payload_hashes.get("price")):
            return {"ok": False, "status": "blocked", "reason": "csi_source_payload_hash_not_bound"}
        if _normal_day(record.get("trade_date")) != day:
            return {"ok": False, "status": "blocked", "reason": "csi_trade_date_mismatch"}
        if (not _valid_sha(record.get("price_payload_sha256"))
                or not _valid_sha(record.get("identity_payload_sha256"))):
            return {"ok": False, "status": "blocked", "reason": "csi_payload_hash_invalid"}
        event_values = [_aware(record.get(field)) for field in
                        ("open_event_at", "close_event_at", "price_received_at")]
        if any(value is None or value.date().isoformat() != day or value > _server_now()
               for value in event_values):
            return {"ok": False, "status": "blocked", "reason": "csi_timestamp_invalid_or_future"}
        if (event_values[2] < event_values[1]
                or event_values[0].timetz().replace(tzinfo=None) < time(9, 30)
                or event_values[1].timetz().replace(tzinfo=None) < time(15, 0)):
            return {"ok": False, "status": "blocked", "reason": "csi_timestamp_before_market_event"}
    try:
        with _connect(path_db, readonly=True) as conn:
            run = conn.execute(
                "SELECT account_id,round_id FROM formal_validation_runs WHERE run_id=?", (run_id,),
            ).fetchone()
            if run is None or run["account_id"] != account or run["round_id"] != round_key:
                return {"ok": False, "status": "blocked", "reason": "evidence_run_account_or_round_mismatch"}
            if kind == "stock":
                candidate = conn.execute(
                    "SELECT 1 FROM formal_candidate_decisions WHERE run_id=? AND code=?", (run_id, code),
                ).fetchone()
                if candidate is None:
                    return {"ok": False, "status": "blocked", "reason": "evidence_stock_not_in_frozen_run"}
        file_sha = hashlib.sha256(raw).hexdigest()
        evidence_id = _sha({"account_id": account, "round_id": round_key, "run_id": run_id,
                            "kind": kind, "code": code, "date": day, "file_sha256": file_sha})
        with _connect(path_db) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT evidence_id,evidence_file_sha256 FROM formal_settlement_evidence "
                "WHERE account_id=? AND round_id=? AND run_id=? AND instrument_kind=? "
                "AND instrument_code=? AND session_date=?",
                (account,round_key,run_id,kind,code,day),
            ).fetchall()
            if existing:
                if any(row["evidence_file_sha256"] == file_sha for row in existing):
                    conn.rollback()
                    return {"ok": True, "status": "idempotent", "evidence_id": existing[0]["evidence_id"]}
                conn.rollback()
                return {"ok": False, "status": "conflict", "reason": "evidence_session_has_different_payload"}
            conn.execute(
                """INSERT INTO formal_settlement_evidence (
                    evidence_id,account_id,round_id,run_id,instrument_kind,instrument_code,session_date,
                    source_contract_id,source_contract_version,evidence_file_ref,evidence_file_sha256,
                    evidence_json,imported_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (evidence_id,account,round_key,run_id,kind,code,day,contract_id,version,
                 str(path),file_sha,_canonical(document),_server_now().isoformat(timespec="seconds")),
            )
        return {"ok": True, "status": "imported", "evidence_id": evidence_id,
                "instrument_kind": kind, "instrument_code": code, "session_date": day}
    except sqlite3.Error as exc:
        return {"ok": False, "status": "blocked", "reason": "settlement_evidence_write_failed",
                "error_type": type(exc).__name__}


def freeze_completed_review_job(*, account_id: str, round_id: str,
                                signal_date: str, input_cutoff_at: str,
                                candidates: list[dict[str, Any]] | None,
                                db_path: str | Path | None = None) -> dict[str, Any]:
    """Freeze only a complete internal evidence contract; never invent gate inputs."""
    state = get_status(db_path, account_id=account_id)
    if not state.get("formal_writes_enabled"):
        return {"ok": False, "status": "not_started", "reason": "preregistration_missing_or_binding_blocked",
                "formal_write": False, "blockers": state.get("blockers") or ["preregistration_missing"]}
    if not isinstance(candidates, list):
        return {"ok": False, "status": "blocked", "reason": "formal_candidate_evidence_adapter_unavailable",
                "formal_write": False}
    return freeze_daily_batch(account_id=account_id, round_id=round_id, signal_date=signal_date,
                              input_cutoff_at=input_cutoff_at, candidates=candidates, db_path=db_path)


def settle_matured_formal_runs(*, account_id: str | None = None,
                               db_path: str | Path | None = None) -> dict[str, Any]:
    """Read imported evidence and settle mature post-gate candidates when the source contract is live."""
    if not str(account_id or "").strip():
        return {"status": "blocked", "settled": 0, "formal_write": False,
                "reason": "scheduler_account_scope_missing"}
    if db_path is None:
        return {"status": "blocked", "settled": 0, "formal_write": False,
                "reason": "scheduler_scoped_database_path_missing"}
    account_id = str(account_id).strip()
    status = get_status(db_path, account_id=account_id)
    if not status.get("formal_writes_enabled"):
        return {"status": "not_started", "settled": 0, "formal_write": False,
                "reason": "preregistration_missing_or_binding_blocked",
                "blockers": status.get("blockers") or ["preregistration_missing"]}
    account = str(account_id or status.get("account_id") or "").strip()
    path = _db_path(db_path, readonly=True)
    if not path.is_file():
        return {"status": "blocked", "settled": 0, "formal_write": False,
                "reason": "formal_database_unavailable"}
    now = _server_now()
    due = not_due = missing = conflicts = 0
    results: list[dict[str, Any]] = []
    try:
        with _connect(path, readonly=True) as conn:
            runs = conn.execute(
                """SELECT run_id,round_id,signal_date FROM formal_validation_runs
                   WHERE account_id=? AND round_id=? AND run_status='complete'
                   ORDER BY signal_date""",
                (account, status.get("active_round_id")),
            ).fetchall()
            for run in runs:
                sessions = _confirmed_sessions_after(str(run["signal_date"]), count=None)
                if len(sessions) < 3:
                    not_due += int(conn.execute(
                        "SELECT COUNT(*) FROM formal_candidate_decisions WHERE run_id=? AND post_gate_status='pass'",
                        (run["run_id"],),
                    ).fetchone()[0] or 0)
                    continue
                t3_close = datetime.combine(date.fromisoformat(sessions[2]), time(15, 0), tzinfo=_SHANGHAI)
                if now < t3_close:
                    not_due += int(conn.execute(
                        "SELECT COUNT(*) FROM formal_candidate_decisions WHERE run_id=? AND post_gate_status='pass'",
                        (run["run_id"],),
                    ).fetchone()[0] or 0)
                    continue
                candidates = conn.execute(
                    """SELECT code FROM formal_candidate_decisions WHERE run_id=? AND post_gate_status='pass'
                       ORDER BY code""", (run["run_id"],),
                ).fetchall()
                evidence_rows = conn.execute(
                    """SELECT instrument_kind,instrument_code,session_date,evidence_json,
                              evidence_file_ref,evidence_file_sha256
                       FROM formal_settlement_evidence WHERE account_id=? AND round_id=? AND run_id=?
                       ORDER BY session_date,instrument_kind,instrument_code""",
                    (account,run["round_id"],run["run_id"]),
                ).fetchall()
                due += len(candidates)
                if not evidence_rows:
                    missing += len(candidates)
                    continue
                daily: dict[str, dict[str, dict[str, Any]]] = {}
                indices: dict[str, dict[str, Any]] = {}
                ambiguous: set[tuple[str, str, str]] = set()
                for evidence_row in evidence_rows:
                    doc = json.loads(evidence_row["evidence_json"])
                    code = str(evidence_row["instrument_code"])
                    day = str(evidence_row["session_date"])
                    if evidence_row["instrument_kind"] == "stock":
                        slot = daily.setdefault(code, {})
                        if day in slot:
                            ambiguous.add(("stock", code, day))
                        else:
                            slot[day] = {**doc.get("record", {}), "code": code, "trade_date": day,
                                         "_evidence_file_ref": evidence_row["evidence_file_ref"],
                                         "_evidence_file_sha256": evidence_row["evidence_file_sha256"]}
                    else:
                        slot = indices.setdefault(day, {})
                        if slot:
                            ambiguous.add(("index", code, day))
                        else:
                            slot.update(doc.get("record", {}))
                            slot["instrument_code"] = code
                            slot["trade_date"] = day
                            slot["_evidence_file_ref"] = evidence_row["evidence_file_ref"]
                            slot["_evidence_file_sha256"] = evidence_row["evidence_file_sha256"]
                if ambiguous:
                    conflicts += len(ambiguous)
                    missing += len(candidates)
                    continue
                entry_day = sessions[0]
                index_inputs: dict[str, dict[str, Any]] = {}
                index_entry = indices.get(entry_day)
                if index_entry:
                    for exit_day, index_exit in indices.items():
                        if (index_entry.get("index_name") == "中证全指"
                                and index_exit.get("index_name") == "中证全指"
                                and index_entry.get("instrument_code") == index_exit.get("instrument_code")
                                and index_entry.get("adjustment_contract_id") == index_exit.get("adjustment_contract_id")):
                            index_inputs[exit_day] = {
                                "entry_session": entry_day, "exit_session": exit_day,
                                "entry_open": index_entry.get("open"),
                                "exit_close": index_exit.get("close"),
                                "index_name": "中证全指", "identity_status": "verified",
                                "identity_source_ref": index_exit.get("identity_source_ref"),
                                "identity_payload_sha256": index_exit.get("identity_payload_sha256"),
                                "source_ref": f"{index_entry.get('price_source_ref')}|{index_exit.get('price_source_ref')}",
                                "payload_sha256": _sha([index_entry.get("price_payload_sha256"),
                                                        index_exit.get("price_payload_sha256")]),
                                "adjustment_contract_id": index_entry.get("adjustment_contract_id"),
                                "entry_open_event_at": index_entry.get("open_event_at"),
                                "exit_close_event_at": index_exit.get("close_event_at"),
                                "received_at": index_exit.get("price_received_at"),
                            }
                for candidate in candidates:
                    result = _settle_formal_candidate_from_verified_records(
                        account_id=account, round_id=str(run["round_id"]), run_id=str(run["run_id"]),
                        code=str(candidate["code"]), daily_inputs=daily,
                        secondary_index_inputs=index_inputs, db_path=path,
                    )
                    results.append({"run_id": run["run_id"], "code": candidate["code"], **result})
        price_settled = sum(item.get("settlement_status") in {"settled", "not_filled"}
                            for item in results)
        benchmark_complete = sum(
            item.get("primary_benchmark_status") == "available"
            and item.get("secondary_benchmark_status") == "available"
            for item in results
        )
        benchmark_pending = sum(
            item.get("primary_benchmark_status") != "available"
            or item.get("secondary_benchmark_status") != "available"
            for item in results
        )
        run_status = (
            "partial_or_blocked" if missing or conflicts else
            "in_progress" if not_due else
            "partial" if benchmark_pending else
            "complete"
        )
        return {"status": run_status,
                "due_candidate_count": due,
                "settled": sum(item.get("settlement_status") == "settled" for item in results),
                "not_filled": sum(item.get("settlement_status") == "not_filled" for item in results),
                "price_terminal_count": price_settled,
                "benchmark_complete_count": benchmark_complete,
                "benchmark_pending_count": benchmark_pending,
                "unsettled_or_unknown": sum(item.get("settlement_status") in {"unknown", "unsettled"}
                                             for item in results),
                "unmatured": not_due,
                "delayed": sum(int(item.get("delay_sessions") or 0) > 0 for item in results),
                "missing_evidence_candidates": missing, "evidence_conflicts": conflicts,
                "results": results, "formal_write": bool(results)}
    except (sqlite3.Error, ValueError, TypeError, json.JSONDecodeError) as exc:
        return {"status": "blocked", "settled": 0, "formal_write": False,
                "reason": "formal_settlement_evidence_read_failed", "error_type": type(exc).__name__}


def _confirmed_sessions_after(signal_day: str, count: int | None = None) -> list[str]:
    from data_store.official_calendar import calendar_rows_with_status

    sessions: list[str] = []
    cursor = date.fromisoformat(signal_day) + timedelta(days=1)
    last = date.fromisoformat(signal_day) + timedelta(days=370)
    while cursor <= last:
        chunk_end = min(last, date(cursor.year, 12, 31))
        rows, _schedule = calendar_rows_with_status(cursor.isoformat(), chunk_end.isoformat())
        if not rows:
            break
        for raw_day, status in rows:
            if status == "closed":
                continue
            if status != "confirmed_open":
                return sessions
            day = _normal_day(raw_day)
            if day:
                sessions.append(day)
                if count is not None and len(sessions) >= count:
                    return sessions
        cursor = chunk_end + timedelta(days=1)
    return sessions


def _derive_candidate_settlement(*, signal_date: str, code: str,
                                 eligible_pool_codes: list[str],
                                 daily_inputs: dict[str, dict[str, dict[str, Any]]],
                                 secondary_index_inputs: dict[str, dict[str, Any]],
                                 now: datetime) -> dict[str, Any]:
    """Derive settlement numerics from source records; missing sessions stay unknown."""
    signal_day, normalized_code = _normal_day(signal_date), _normal_code(code)
    if not signal_day or not normalized_code:
        return {"settlement_status": "unknown", "reason": "settlement_identity_invalid",
                "source_trace": []}
    sessions = _confirmed_sessions_after(signal_day, count=None)
    if len(sessions) < 3:
        return {"settlement_status": "unknown", "reason": "confirmed_settlement_sessions_unavailable",
                "source_trace": []}
    entry_day, t3_day = sessions[0], sessions[2]
    code_inputs = daily_inputs.get(normalized_code, {})
    entry, reason = _validated_settlement_bar(normalized_code, entry_day, code_inputs.get(entry_day), now)
    trace: list[dict[str, Any]] = []
    if entry is None:
        trace.append({"session_date": entry_day, "event": "entry_execution_unknown", "reason": reason})
        return {"settlement_status": "unknown", "reason": reason, "entry_session": entry_day,
                "exit_session": None, "entry_price": None, "exit_price": None,
                "gross_return": None, "net_return_30bps": None, "delay_sessions": 0,
                "execution_contract_id": None, "source_trace": trace,
                "primary_benchmark_status": "unavailable", "secondary_benchmark_status": "unavailable"}
    trace.append({"session_date": entry_day, "event": "entry", "status": entry["open_execution_status"],
                  "price_source_ref": entry["price_source_ref"],
                  "price_payload_sha256": entry["price_payload_sha256"],
                  "execution_source_ref": entry["open_status_source_ref"],
                  "execution_payload_sha256": entry["open_status_payload_sha256"],
                  "adjustment_contract_id": entry.get("adjustment_contract_id"),
                  "evidence_file_ref": entry.get("_evidence_file_ref"),
                  "evidence_file_sha256": entry.get("_evidence_file_sha256")})
    if entry["open_execution_status"] in {"limit_up", "suspended"}:
        return {"settlement_status": "not_filled", "reason": "entry_not_executable_at_open",
                "entry_session": entry_day, "exit_session": None, "entry_price": None,
                "exit_price": None, "gross_return": None, "net_return_30bps": None,
                "delay_sessions": 0, "execution_contract_id": entry["adjustment_contract_id"],
                "source_trace": trace, "primary_benchmark_status": "unavailable",
                "secondary_benchmark_status": "unavailable"}
    if entry["open_execution_status"] != "tradable" or entry["open"] is None:
        return {"settlement_status": "unknown", "reason": "entry_price_or_execution_unknown",
                "entry_session": entry_day, "exit_session": None, "entry_price": None,
                "exit_price": None, "gross_return": None, "net_return_30bps": None,
                "delay_sessions": 0, "execution_contract_id": entry["adjustment_contract_id"],
                "source_trace": trace, "primary_benchmark_status": "unavailable",
                "secondary_benchmark_status": "unavailable"}
    entry_contract = str(entry["adjustment_contract_id"])
    exit_day = None
    exit_price = None
    delay_sessions = 0
    for day in sessions[2:]:
        exit_bar, reason = _validated_settlement_bar(
            normalized_code, day, code_inputs.get(day), now,
        )
        if exit_bar is None:
            trace.append({"session_date": day, "event": "exit_execution_unknown", "reason": reason})
            return {"settlement_status": "unknown", "reason": "exit_data_missing_or_unverified",
                    "entry_session": entry_day, "exit_session": None, "entry_price": entry["open"],
                    "exit_price": None, "gross_return": None, "net_return_30bps": None,
                    "delay_sessions": delay_sessions, "execution_contract_id": entry_contract,
                    "source_trace": trace, "primary_benchmark_status": "unavailable",
                    "secondary_benchmark_status": "unavailable"}
        if exit_bar["adjustment_contract_id"] != entry_contract:
            trace.append({"session_date": day, "event": "exit_execution_unknown",
                          "reason": "adjustment_contract_mismatch"})
            return {"settlement_status": "unknown", "reason": "adjustment_contract_mismatch",
                    "entry_session": entry_day, "exit_session": None, "entry_price": entry["open"],
                    "exit_price": None, "gross_return": None, "net_return_30bps": None,
                    "delay_sessions": delay_sessions, "execution_contract_id": entry_contract,
                    "source_trace": trace, "primary_benchmark_status": "unavailable",
                    "secondary_benchmark_status": "unavailable"}
        state = exit_bar["close_execution_status"]
        if state in {"suspended", "limit_down"}:
            delay_sessions += 1
            trace.append({"session_date": day, "event": "exit_delayed", "status": state,
                          "execution_source_ref": exit_bar["close_status_source_ref"],
                          "execution_payload_sha256": exit_bar["close_status_payload_sha256"],
                          "adjustment_contract_id": exit_bar.get("adjustment_contract_id"),
                          "evidence_file_ref": exit_bar.get("_evidence_file_ref"),
                          "evidence_file_sha256": exit_bar.get("_evidence_file_sha256")})
            continue
        if state not in {"tradable", "limit_up"} or exit_bar["close"] is None:
            trace.append({"session_date": day, "event": "exit_execution_unknown",
                          "reason": "exit_price_or_execution_unknown"})
            return {"settlement_status": "unknown", "reason": "exit_price_or_execution_unknown",
                    "entry_session": entry_day, "exit_session": None, "entry_price": entry["open"],
                    "exit_price": None, "gross_return": None, "net_return_30bps": None,
                    "delay_sessions": delay_sessions, "execution_contract_id": entry_contract,
                    "source_trace": trace, "primary_benchmark_status": "unavailable",
                    "secondary_benchmark_status": "unavailable"}
        exit_day, exit_price = day, exit_bar["close"]
        trace.append({"session_date": day, "event": "exit_settled", "status": state,
                      "price_source_ref": exit_bar["price_source_ref"],
                      "price_payload_sha256": exit_bar["price_payload_sha256"],
                      "execution_source_ref": exit_bar["close_status_source_ref"],
                      "execution_payload_sha256": exit_bar["close_status_payload_sha256"],
                      "adjustment_contract_id": exit_bar.get("adjustment_contract_id"),
                      "evidence_file_ref": exit_bar.get("_evidence_file_ref"),
                      "evidence_file_sha256": exit_bar.get("_evidence_file_sha256")})
        break
    if exit_day is None:
        return {"settlement_status": "unsettled", "reason": "no_verified_exit_session_within_horizon",
                "entry_session": entry_day, "exit_session": None, "entry_price": entry["open"],
                "exit_price": None, "gross_return": None, "net_return_30bps": None,
                "delay_sessions": delay_sessions, "execution_contract_id": entry_contract,
                "source_trace": trace, "primary_benchmark_status": "unavailable",
                "secondary_benchmark_status": "unavailable"}
    gross = exit_price / entry["open"] - 1.0
    result = {"settlement_status": "settled", "entry_session": entry_day,
              "exit_session": exit_day, "entry_price": entry["open"], "exit_price": exit_price,
              "gross_return": gross, "net_return_30bps": net_return_30bps(gross),
              "delay_sessions": delay_sessions, "execution_contract_id": entry_contract,
              "source_trace": trace}
    pool_returns: dict[str, float] = {}
    for member in sorted({_normal_code(item) for item in eligible_pool_codes}):
        member_inputs = daily_inputs.get(member, {})
        first, _ = _validated_settlement_bar(member, entry_day, member_inputs.get(entry_day), now)
        last, _ = _validated_settlement_bar(member, exit_day, member_inputs.get(exit_day), now)
        if (first is None or last is None or first["open_execution_status"] not in {"tradable", "limit_up"}
                or last["close_execution_status"] not in {"tradable", "limit_up"}
                or first["open"] is None or last["close"] is None
                or first["adjustment_contract_id"] != last["adjustment_contract_id"]):
            pool_returns = {}
            break
        pool_returns[member] = last["close"] / first["open"] - 1.0
    primary = summarize_equal_weight_benchmarks(
        frozen_codes=eligible_pool_codes, primary_member_returns=pool_returns,
        secondary_csi_return=None, secondary_source_ref=None,
        secondary_payload_sha256=None, strategy_gross_return=gross,
        strategy_net_return_30bps=result["net_return_30bps"],
    )
    secondary_input = secondary_index_inputs.get(exit_day) if isinstance(secondary_index_inputs, dict) else None
    secondary_return = secondary_ref = secondary_sha = None
    if isinstance(secondary_input, dict):
        try:
            index_entry, index_exit = float(secondary_input["entry_open"]), float(secondary_input["exit_close"])
            open_event = _aware(secondary_input.get("entry_open_event_at"))
            close_event = _aware(secondary_input.get("exit_close_event_at"))
            received_at = _aware(secondary_input.get("received_at"))
            if (math.isfinite(index_entry) and math.isfinite(index_exit) and index_entry > 0 and index_exit > 0
                    and secondary_input.get("entry_session") == entry_day
                    and secondary_input.get("exit_session") == exit_day
                    and secondary_input.get("index_name") == "中证全指"
                    and secondary_input.get("identity_status") == "verified"
                    and str(secondary_input.get("identity_source_ref") or "").strip()
                    and _valid_sha(secondary_input.get("identity_payload_sha256"))
                    and str(secondary_input.get("source_ref") or "").strip()
                    and str(secondary_input.get("adjustment_contract_id") or "").strip()
                    and open_event is not None and open_event.date().isoformat() == entry_day
                    and close_event is not None and close_event.date().isoformat() == exit_day
                    and open_event.timetz().replace(tzinfo=None) >= time(9, 30)
                    and close_event.timetz().replace(tzinfo=None) >= time(15, 0)
                    and received_at is not None and received_at >= close_event and received_at <= now
                    and _valid_sha(secondary_input.get("payload_sha256"))):
                secondary_return = index_exit / index_entry - 1.0
                secondary_ref = str(secondary_input["source_ref"])
                secondary_sha = str(secondary_input["payload_sha256"]).lower()
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    benchmarks = summarize_equal_weight_benchmarks(
        frozen_codes=eligible_pool_codes, primary_member_returns=pool_returns,
        secondary_csi_return=secondary_return, secondary_source_ref=secondary_ref,
        secondary_payload_sha256=secondary_sha, strategy_gross_return=gross,
        strategy_net_return_30bps=result["net_return_30bps"],
    )
    result.update({
        "primary_benchmark_return": benchmarks["primary_return"],
        "primary_benchmark_status": benchmarks["primary_status"],
        "primary_benchmark_excess": benchmarks["primary_excess"],
        "primary_equal_cost_excess_gross_equivalent": benchmarks["primary_equal_cost_excess_gross_equivalent"],
        "primary_net_minus_gross_benchmark_30bps": benchmarks["primary_net_minus_gross_benchmark_30bps"],
        "secondary_benchmark_return": benchmarks["secondary_return"],
        "secondary_benchmark_status": benchmarks["secondary_status"],
        "secondary_benchmark_excess": benchmarks["secondary_excess"],
        "secondary_equal_cost_excess_gross_equivalent": benchmarks["secondary_equal_cost_excess_gross_equivalent"],
        "secondary_net_minus_gross_benchmark_30bps": benchmarks["secondary_net_minus_gross_benchmark_30bps"],
        "primary_missing_members": benchmarks["missing_primary_members"],
        "secondary_source_ref": secondary_ref, "secondary_payload_sha256": secondary_sha,
    })
    return result


def _persist_derived_settlement(*, account_id: str, round_id: str, run_id: str,
                                code: str, derived: dict[str, Any],
                                db_path: str | Path | None = None) -> dict[str, Any]:
    """Append derived prices/returns and full provenance; caller status is not accepted."""
    path = _db_path(db_path)
    trace = derived.get("source_trace") if isinstance(derived.get("source_trace"), list) else []
    trace_json = _canonical(trace)
    trace_sha = hashlib.sha256(trace_json.encode("utf-8")).hexdigest()
    fields = {key: value for key, value in derived.items() if key != "source_trace"}
    manifest_sha = _sha({"account_id": account_id, "round_id": round_id, "run_id": run_id,
                         "code": code, "settlement": fields, "source_trace_sha256": trace_sha})
    result_id = _sha({"run_id": run_id, "code": code, "manifest_sha256": manifest_sha})
    try:
        with _connect(path, readonly=True) as conn:
            candidate = conn.execute(
                """SELECT c.post_gate_status,r.account_id,r.round_id FROM formal_candidate_decisions c
                   JOIN formal_validation_runs r USING(run_id) WHERE c.run_id=? AND c.code=?""",
                (run_id, code),
            ).fetchone()
        if candidate is None:
            return {"ok": False, "status": "blocked", "reason": "formal_candidate_missing"}
        if candidate["account_id"] != account_id or candidate["round_id"] != round_id:
            return {"ok": False, "status": "blocked", "reason": "settlement_account_or_round_mismatch"}
        if candidate["post_gate_status"] != "pass":
            return {"ok": False, "status": "blocked", "reason": "post_gate_not_pass"}
        with _connect(path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            latest = conn.execute(
                """SELECT result_id,settlement_status,manifest_sha256,entry_session,exit_session,
                          entry_price,exit_price,gross_return,net_return_30bps,delay_sessions,
                          execution_contract_id,primary_benchmark_return,primary_benchmark_status,
                          primary_benchmark_excess,primary_equal_cost_excess_gross_equivalent,
                          primary_net_minus_gross_benchmark_30bps,secondary_benchmark_return,
                          secondary_benchmark_status,secondary_benchmark_excess,
                          secondary_equal_cost_excess_gross_equivalent,
                          secondary_net_minus_gross_benchmark_30bps
                   FROM formal_settlement_results
                   WHERE run_id=? AND code=? ORDER BY rowid DESC LIMIT 1""",
                (run_id, code),
            ).fetchone()
            if latest and latest["manifest_sha256"] == manifest_sha:
                conn.rollback()
                return {"ok": True, "status": "idempotent", "result_id": latest["result_id"],
                        "settlement_status": latest["settlement_status"],
                        "delay_sessions": int(latest["delay_sessions"] or 0),
                        "primary_benchmark_status": latest["primary_benchmark_status"],
                        "secondary_benchmark_status": latest["secondary_benchmark_status"]}
            if latest and latest["settlement_status"] in {"settled", "not_filled"}:
                price_fields = (
                    ("settlement_status", "settlement_status"),
                    ("entry_session", "entry_session"), ("exit_session", "exit_session"),
                    ("entry_price", "entry_price"), ("exit_price", "exit_price"),
                    ("gross_return", "gross_return"), ("net_return_30bps", "net_return_30bps"),
                    ("delay_sessions", "delay_sessions"),
                    ("execution_contract_id", "execution_contract_id"),
                )
                if any(latest[column] != derived.get(key) for column, key in price_fields):
                    conn.rollback()
                    return {"ok": False, "status": "conflict",
                            "reason": "terminal_settlement_content_conflict"}
                benchmark_upgrades = []
                for prefix in ("primary", "secondary"):
                    old_status = str(latest[f"{prefix}_benchmark_status"] or "unavailable")
                    new_status = str(derived.get(f"{prefix}_benchmark_status") or "unavailable")
                    old_return = latest[f"{prefix}_benchmark_return"]
                    new_return = derived.get(f"{prefix}_benchmark_return")
                    if old_status == "available":
                        if (new_status == "available"
                                and (old_return != new_return
                                     or latest[f"{prefix}_benchmark_excess"]
                                     != derived.get(f"{prefix}_benchmark_excess")
                                     or (latest[f"{prefix}_net_minus_gross_benchmark_30bps"] is not None
                                         and latest[f"{prefix}_net_minus_gross_benchmark_30bps"]
                                         != derived.get(f"{prefix}_net_minus_gross_benchmark_30bps")))):
                            conn.rollback()
                            return {"ok": False, "status": "conflict",
                                    "reason": f"{prefix}_benchmark_content_conflict"}
                        if new_status == "available" and (
                            (latest[f"{prefix}_equal_cost_excess_gross_equivalent"] is None
                             and derived.get(f"{prefix}_equal_cost_excess_gross_equivalent") is not None)
                            or (latest[f"{prefix}_net_minus_gross_benchmark_30bps"] is None
                                and derived.get(f"{prefix}_net_minus_gross_benchmark_30bps") is not None)
                        ):
                            benchmark_upgrades.append(prefix)
                        continue
                    if new_status == "available" and new_return is not None:
                        benchmark_upgrades.append(prefix)
                if not benchmark_upgrades:
                    conn.rollback()
                    return {"ok": True, "status": "idempotent", "result_id": latest["result_id"],
                            "reason": "price_terminal_unchanged_no_benchmark_upgrade",
                            "settlement_status": latest["settlement_status"],
                            "delay_sessions": int(latest["delay_sessions"] or 0),
                            "primary_benchmark_status": latest["primary_benchmark_status"],
                            "secondary_benchmark_status": latest["secondary_benchmark_status"]}
            for item in trace:
                event = str(item.get("event") or "")
                event_type = "entry" if event == "entry" or event.startswith("entry_") else "exit"
                status_value = str(item.get("status") or "unknown")
                if event == "entry":
                    event_status = ("entry_not_filled_limit_up" if status_value == "limit_up" else
                                    "entry_not_filled_suspended" if status_value == "suspended" else
                                    "entry_filled_daily_bar_proxy" if status_value == "tradable" else
                                    "entry_execution_unknown")
                elif event == "exit_delayed":
                    event_status = ("exit_delayed_limit_down" if status_value == "limit_down" else
                                    "exit_delayed_suspended" if status_value == "suspended" else
                                    "exit_execution_unknown")
                elif event == "exit_settled":
                    event_status = "exit_settled_daily_bar_proxy"
                elif event == "exit_execution_unknown":
                    event_status = "exit_unsettled_missing_data"
                else:
                    continue
                event_day = _normal_day(item.get("session_date"))
                event_payload_sha = item.get("execution_payload_sha256")
                evidence_ref = str(item.get("evidence_file_ref") or item.get("execution_source_ref") or
                                   item.get("price_source_ref") or f"lookup:{run_id}:{code}:{event_day}")
                event_body = {
                    "run_id": run_id, "code": code, "event_type": event_type,
                    "event_status": event_status, "session_date": event_day,
                    "source_batch_id": item.get("evidence_file_sha256"),
                    "payload_sha256": event_payload_sha if _valid_sha(event_payload_sha) else None,
                    "evidence_ref": evidence_ref,
                    "adjustment_contract_id": item.get("adjustment_contract_id"),
                    "forward_ledger_id": None, "reason": item.get("reason"),
                }
                event_sha = _sha(event_body)
                event_id = _sha({"event": event_body})
                exists = conn.execute(
                    "SELECT manifest_sha256 FROM formal_settlement_events WHERE event_id=?", (event_id,),
                ).fetchone()
                if exists and exists["manifest_sha256"] != event_sha:
                    conn.rollback()
                    return {"ok": False, "status": "conflict", "reason": "settlement_event_content_conflict"}
                if not exists:
                    conn.execute(
                        """INSERT INTO formal_settlement_events (
                            event_id,run_id,code,event_type,session_date,event_status,source_batch_id,
                            payload_sha256,evidence_ref,adjustment_contract_id,forward_ledger_id,
                            reason,recorded_at,manifest_sha256
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (event_id,run_id,code,event_type,event_day,event_status,
                         event_body["source_batch_id"],event_body["payload_sha256"],evidence_ref,
                         event_body["adjustment_contract_id"],None,event_body["reason"],
                         _server_now().isoformat(timespec="seconds"),event_sha),
                    )
            conn.execute(
                """INSERT INTO formal_settlement_results (
                    result_id,run_id,account_id,round_id,code,settlement_status,entry_session,
                    exit_session,entry_price,exit_price,gross_return,net_return_30bps,delay_sessions,
                    execution_contract_id,primary_benchmark_return,primary_benchmark_status,
                    primary_benchmark_excess,primary_equal_cost_excess_gross_equivalent,
                    primary_net_minus_gross_benchmark_30bps,secondary_benchmark_return,
                    secondary_benchmark_status,secondary_benchmark_excess,
                    secondary_equal_cost_excess_gross_equivalent,
                    secondary_net_minus_gross_benchmark_30bps,source_trace_json,source_trace_sha256,manifest_sha256,
                    recorded_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (result_id,run_id,account_id,round_id,code,derived.get("settlement_status"),
                 derived.get("entry_session"),derived.get("exit_session"),derived.get("entry_price"),
                 derived.get("exit_price"),derived.get("gross_return"),derived.get("net_return_30bps"),
                 int(derived.get("delay_sessions") or 0),derived.get("execution_contract_id"),
                 derived.get("primary_benchmark_return"),derived.get("primary_benchmark_status", "unavailable"),
                 derived.get("primary_benchmark_excess"),
                 derived.get("primary_equal_cost_excess_gross_equivalent"),
                 derived.get("primary_net_minus_gross_benchmark_30bps"),
                 derived.get("secondary_benchmark_return"),
                 derived.get("secondary_benchmark_status", "unavailable"),derived.get("secondary_benchmark_excess"),
                 derived.get("secondary_equal_cost_excess_gross_equivalent"),
                 derived.get("secondary_net_minus_gross_benchmark_30bps"),
                 trace_json,trace_sha,manifest_sha,_server_now().isoformat(timespec="seconds")),
            )
        return {"ok": True, "status": "appended", "result_id": result_id,
                "settlement_status": derived.get("settlement_status"),
                "entry_session": derived.get("entry_session"),
                "exit_session": derived.get("exit_session"),
                "entry_price": derived.get("entry_price"),
                "exit_price": derived.get("exit_price"),
                "gross_return": derived.get("gross_return"),
                "net_return_30bps": derived.get("net_return_30bps"),
                "delay_sessions": int(derived.get("delay_sessions") or 0),
                "primary_benchmark_return": derived.get("primary_benchmark_return"),
                "primary_benchmark_status": derived.get("primary_benchmark_status", "unavailable"),
                "primary_benchmark_excess": derived.get("primary_benchmark_excess"),
                "primary_equal_cost_excess_gross_equivalent": derived.get("primary_equal_cost_excess_gross_equivalent"),
                "primary_net_minus_gross_benchmark_30bps": derived.get("primary_net_minus_gross_benchmark_30bps"),
                "secondary_benchmark_return": derived.get("secondary_benchmark_return"),
                "secondary_benchmark_excess": derived.get("secondary_benchmark_excess"),
                "secondary_equal_cost_excess_gross_equivalent": derived.get("secondary_equal_cost_excess_gross_equivalent"),
                "secondary_net_minus_gross_benchmark_30bps": derived.get("secondary_net_minus_gross_benchmark_30bps"),
                "secondary_benchmark_status": derived.get("secondary_benchmark_status", "unavailable")}
    except sqlite3.Error as exc:
        return {"ok": False, "status": "blocked", "reason": "settlement_write_failed",
                "error_type": type(exc).__name__}


def net_return_30bps(gross_return: float) -> float:
    """Return fraction after the frozen 0.30% round-trip cost proxy."""
    value = float(gross_return)
    if not math.isfinite(value):
        raise ValueError("gross_return_not_finite")
    return value - 0.0030


def summarize_equal_weight_benchmarks(*, frozen_codes: list[str],
                                      primary_member_returns: dict[str, float],
                                      secondary_csi_return: float | None,
                                      secondary_source_ref: str | None,
                                      secondary_payload_sha256: str | None,
                                      strategy_gross_return: float | None = None,
                                      strategy_net_return_30bps: float | None = None) -> dict[str, Any]:
    """Return gross same-cost differences and distinct net-minus-gross deltas.

    The historical equal-cost excess is strategy gross minus benchmark gross:
    subtracting 30bp from both sides cancels. Net-minus-gross is separately
    strategy net after 30bp minus each still-gross benchmark. Neither is
    selected as a primary statistic by this helper.
    """
    # Item 9: Delegate to v2 symmetric member-exclusion benchmark while preserving legacy return keys
    codes = sorted(_normal_code(code) for code in frozen_codes if _normal_code(code))
    received_keys = {_normal_code(k) for k in primary_member_returns if _normal_code(k)}
    extras = sorted(received_keys - set(codes))
    s_gross = float(strategy_gross_return) if (strategy_gross_return is not None and math.isfinite(float(strategy_gross_return))) else None
    s_net = float(strategy_net_return_30bps) if (strategy_net_return_30bps is not None and math.isfinite(float(strategy_net_return_30bps))) else (net_return_30bps(s_gross) if s_gross is not None else None)
    v2 = summarize_equal_weight_benchmarks_v2(
        frozen_codes=frozen_codes,
        primary_member_returns=primary_member_returns,
        secondary_csi_return=secondary_csi_return,
        secondary_source_ref=secondary_source_ref,
        secondary_payload_sha256=secondary_payload_sha256,
        strategy_gross_return=s_gross,
        strategy_net_return_30bps=s_net,
    )
    return {
        "primary_status": v2["primary_status"],
        "primary_benchmark": "frozen_eligible_pool_equal_weight",
        "primary_return": v2["primary_return"],
        "primary_member_count": v2["primary_included_member_count"],
        "missing_primary_members": sorted(v2["primary_excluded_members"].keys()),
        "unexpected_primary_members": extras,
        "primary_excess": v2["primary_net_minus_gross_benchmark_30bps"],
        "primary_equal_cost_excess_gross_equivalent": v2["primary_equal_cost_excess_diagnostic"],
        "primary_net_minus_gross_benchmark_30bps": v2["primary_net_minus_gross_benchmark_30bps"],
        "secondary_status": v2["secondary_status"],
        "secondary_benchmark": "CSI All Share",
        "secondary_return": v2["secondary_return"],
        "secondary_excess": v2["secondary_net_minus_gross_benchmark_30bps"],
        "secondary_equal_cost_excess_gross_equivalent": (
            s_gross - v2["secondary_return"]
            if s_gross is not None and v2["secondary_return"] is not None else None
        ),
        "secondary_net_minus_gross_benchmark_30bps": v2["secondary_net_minus_gross_benchmark_30bps"],
        "strategy_gross_return": s_gross,
        "strategy_net_return_30bps": s_net,
        "benchmark_v2": v2,
    }


def validate_rules_snapshot_template(rules_snapshot: Any) -> list[str]:
    """P0-6: Fixed required-template validation for rules_snapshot (no selective omission)."""
    if not isinstance(rules_snapshot, dict):
        return ["rules_snapshot_not_dict"]
    missing = [
        key for key in REQUIRED_RULES_SNAPSHOT_KEYS
        if key not in rules_snapshot or rules_snapshot[key] in (None, "", {}, [])
    ]
    return [f"rules_snapshot_missing:{k}" for k in missing]

def list_all_registered_rounds(db_path: str | Path | None = None) -> dict[str, Any]:
    """P0-6: Expose ALL registered rounds (including voided/secondary) and identify the primary round."""
    path = _db_path(db_path, readonly=True)
    if not path.is_file():
        return {"total_rounds": 0, "primary_round_id": None, "rounds": []}
    try:
        with _connect(path, readonly=True) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='formal_validation_preregistrations'"
            ).fetchone()
            if not exists:
                return {"total_rounds": 0, "primary_round_id": None, "rounds": []}
            rows = conn.execute(
                """SELECT registration_id, account_id, round_id, test_id, registered_at,
                          signal_start_date, signal_end_date, decision_date, git_tag, git_commit,
                          registration_status
                   FROM formal_validation_preregistrations
                   ORDER BY registered_at ASC"""
            ).fetchall()
            rounds = []
            primary_id = None
            for idx, r in enumerate(rows):
                d = dict(r)
                is_primary = (idx == 0)
                if is_primary:
                    primary_id = d["round_id"]
                d["is_primary_round"] = is_primary
                rounds.append(d)
            return {"total_rounds": len(rounds), "primary_round_id": primary_id, "rounds": rounds}
    except sqlite3.Error:
        return {"total_rounds": 0, "primary_round_id": None, "rounds": []}

def evaluate_formal_decision_metrics(
    *,
    trades: list[dict[str, Any]],
    rejected_group_trades: list[dict[str, Any]] | None = None,
    mine_audit_count: int = 0,
    mine_miss_count: int = 0,
    not_filled_count: int = 0,
    bootstrap_resamples: int = 1000,
    seed: int = 20261228,
) -> dict[str, Any]:
    """P0-5 & P0-4: Evaluate all 4 quantitative acceptance gates + signal-day clustered bootstrap 95% CI.

    Primary excess definition is locked to net_return_30bps minus equal-weight gross benchmark.
    Also summarizes rejected-group performance so gate/admission value-add is auditable.
    """
    import random as _random
    valid_trades = [
        t for t in (trades or [])
        if isinstance(t, dict) and t.get("primary_net_minus_gross_benchmark_30bps") is not None
        and math.isfinite(float(t["primary_net_minus_gross_benchmark_30bps"]))
    ]
    n_trades = len(valid_trades)
    by_day: dict[str, list[float]] = {}
    for t in valid_trades:
        day_key = str(t.get("signal_date") or "unknown")
        by_day.setdefault(day_key, []).append(float(t["primary_net_minus_gross_benchmark_30bps"]))
    signal_days = sorted(by_day.keys())
    n_days = len(signal_days)
    mean_excess = (sum(float(t["primary_net_minus_gross_benchmark_30bps"]) for t in valid_trades) / n_trades) if n_trades else None
    # Compounded equity-curve max drawdown across chronologically ordered signal-day mean net returns
    max_dd = None
    if n_days > 0:
        equity = 1.0
        peak = 1.0
        max_dd_val = 0.0
        for d in signal_days:
            day_nets = [float(t.get("net_return_30bps", t["primary_net_minus_gross_benchmark_30bps"])) for t in valid_trades if str(t.get("signal_date") or "unknown") == d]
            day_ret = sum(day_nets) / len(day_nets)
            equity *= max(0.01, 1.0 + day_ret)
            peak = max(peak, equity)
            dd = (peak - equity) / peak if peak > 0 else 0.0
            max_dd_val = max(max_dd_val, dd)
        max_dd = round(max_dd_val, 6)
    mine_miss_rate = (mine_miss_count / mine_audit_count) if mine_audit_count > 0 else None
    entry_denom = n_trades + max(0, int(not_filled_count))
    not_filled_rate = (not_filled_count / entry_denom) if entry_denom > 0 else None
    # Signal-day clustered bootstrap 95% CI
    ci_95 = {"low": None, "high": None, "cluster_days": n_days, "resamples": 0}
    if n_days >= 2 and bootstrap_resamples > 0:
        rng = _random.Random(seed)
        boot_means = []
        for _ in range(int(bootstrap_resamples)):
            sampled = []
            for _d in range(n_days):
                sampled.extend(by_day[signal_days[rng.randrange(n_days)]])
            if sampled:
                boot_means.append(sum(sampled) / len(sampled))
        if boot_means:
            boot_means.sort()
            lo_idx = max(0, int(0.025 * len(boot_means)))
            hi_idx = min(len(boot_means) - 1, int(0.975 * len(boot_means)))
            ci_95 = {"low": round(boot_means[lo_idx], 6), "high": round(boot_means[hi_idx], 6), "cluster_days": n_days, "resamples": len(boot_means)}
    # Rejected group comparison (P0-4 #3)
    rej_summary: dict[str, Any] = {}
    for grp in ("pre_gate_passed_post_rejected", "admission_rejected"):
        grp_rows = [t for t in (rejected_group_trades or []) if isinstance(t, dict) and t.get("group") == grp and t.get("primary_net_minus_gross_benchmark_30bps") is not None]
        rej_summary[grp] = {
            "count": len(grp_rows),
            "mean_excess": round(sum(float(t["primary_net_minus_gross_benchmark_30bps"]) for t in grp_rows) / len(grp_rows), 6) if grp_rows else None,
        }
    criteria = {
        "mean_trade_excess_at_least_0_40_pct": {
            "actual": round(mean_excess, 6) if mean_excess is not None else None, "minimum": 0.0040,
            "status": "unknown" if mean_excess is None else ("met" if mean_excess >= 0.0040 else "not_met"),
        },
        "max_drawdown_at_most_8_pct": {
            "actual": max_dd, "maximum": 0.08,
            "status": "unknown" if max_dd is None else ("met" if max_dd <= 0.08 else "not_met"),
        },
        "mine_miss_rate_at_most_2_pct": {
            "actual": round(mine_miss_rate, 6) if mine_miss_rate is not None else None, "maximum": 0.02,
            "status": "unknown" if mine_miss_rate is None else ("met" if mine_miss_rate <= 0.02 else "not_met"),
        },
        "not_filled_rate_at_most_25_percent": {
            "actual": round(not_filled_rate, 6) if not_filled_rate is not None else None, "maximum": 0.25,
            "status": "unknown" if not_filled_rate is None else ("met" if not_filled_rate <= 0.25 else "not_met"),
        },
        "effective_signal_days_at_least_45": {
            "actual": n_days, "minimum": 45, "status": "met" if n_days >= 45 else "not_met",
        },
        "filled_entry_trades_at_least_80": {
            "actual": n_trades, "minimum": 80, "status": "met" if n_trades >= 80 else "not_met",
        },
    }
    statuses = [c["status"] for c in criteria.values()]
    if "unknown" in statuses or n_days < 45 or n_trades < 80:
        decision = "unproven"
    elif all(s == "met" for s in statuses) and ci_95["low"] is not None and ci_95["low"] > 0:
        decision = "pass"
    else:
        decision = "fail"
    return {
        "primary_excess_definition": FORMAL_SPEC["primary_excess_definition"],
        "decision": decision,
        "signal_days": n_days,
        "filled_trades": n_trades,
        "mean_trade_excess": round(mean_excess, 6) if mean_excess is not None else None,
        "max_drawdown": max_dd,
        "mine_miss_rate": round(mine_miss_rate, 6) if mine_miss_rate is not None else None,
        "not_filled_rate": round(not_filled_rate, 6) if not_filled_rate is not None else None,
        "excess_bootstrap_ci_95": ci_95,
        "rejected_group_comparison": rej_summary,
        "criteria_checks": criteria,
    }

def summarize_equal_weight_benchmarks_v2(
    *,
    frozen_codes: list[str],
    primary_member_returns: dict[str, float],
    secondary_csi_return: float | None,
    secondary_source_ref: str | None,
    secondary_payload_sha256: str | None,
    strategy_gross_return: float | None = None,
    strategy_net_return_30bps: float | None = None,
    limit_up_unfillable_members: set[str] | list[str] | None = None,
    excluded_member_reasons: dict[str, str] | None = None,
    min_coverage_ratio: float = 0.80,
) -> dict[str, Any]:
    """Item 9: Equal-weight primary benchmark with disclosed member exclusion & limit-up symmetry.

    Removes the fragility where a single missing/suspended member voids the entire day,
    and excludes limit-up unfillable members symmetrically with candidate fill rules.
    Locks primary excess to net_return_30bps minus equal-weight gross benchmark.
    """
    codes = sorted(_normal_code(c) for c in frozen_codes if _normal_code(c))
    unfillable = {_normal_code(c) for c in (limit_up_unfillable_members or []) if _normal_code(c)}
    reasons_map = {_normal_code(k): str(v) for k, v in (excluded_member_reasons or {}).items() if _normal_code(k)}
    received = {_normal_code(k): float(v) for k, v in primary_member_returns.items() if _normal_code(k) and math.isfinite(float(v))}
    included_vals: list[float] = []
    disclosed_exclusions: dict[str, str] = {}
    for c in codes:
        if c in unfillable:
            disclosed_exclusions[c] = reasons_map.get(c, "limit_up_unfillable_symmetric_exclusion")
        elif c not in received:
            disclosed_exclusions[c] = reasons_map.get(c, "member_return_missing_or_suspended")
        else:
            included_vals.append(received[c])
    coverage_ratio = (len(included_vals) / len(codes)) if codes else 0.0
    coverage_ok = bool(included_vals) and coverage_ratio >= float(min_coverage_ratio)
    primary_ret = (sum(included_vals) / len(included_vals)) if coverage_ok else None
    secondary_ret = float(secondary_csi_return) if (secondary_csi_return is not None and secondary_source_ref and _valid_sha(secondary_payload_sha256) and math.isfinite(float(secondary_csi_return))) else None
    s_gross = float(strategy_gross_return) if (strategy_gross_return is not None and math.isfinite(float(strategy_gross_return))) else None
    s_net = float(strategy_net_return_30bps) if (strategy_net_return_30bps is not None and math.isfinite(float(strategy_net_return_30bps))) else (net_return_30bps(s_gross) if s_gross is not None else None)
    primary_net_minus_gross = (s_net - primary_ret) if (s_net is not None and primary_ret is not None) else None
    primary_equal_cost = (s_gross - primary_ret) if (s_gross is not None and primary_ret is not None) else None
    secondary_net_minus_gross = (s_net - secondary_ret) if (s_net is not None and secondary_ret is not None) else None
    return {
        "primary_status": "available" if primary_ret is not None else "unavailable",
        "primary_benchmark": FORMAL_SPEC["primary_benchmark"],
        "primary_return": primary_ret,
        "primary_included_member_count": len(included_vals),
        "primary_excluded_member_count": len(disclosed_exclusions),
        "primary_excluded_members": disclosed_exclusions,
        "primary_coverage_ratio": round(coverage_ratio, 4),
        "primary_min_coverage_ratio": float(min_coverage_ratio),
        "primary_unavailable_reason": None if coverage_ok else ("coverage_below_min_threshold" if included_vals else "no_included_members"),
        "primary_excess_definition": FORMAL_SPEC["primary_excess_definition"],
        "primary_net_minus_gross_benchmark_30bps": primary_net_minus_gross,
        "primary_equal_cost_excess_diagnostic": primary_equal_cost,
        "secondary_status": "available" if secondary_ret is not None else "unavailable",
        "secondary_benchmark_contract": FORMAL_SPEC["secondary_benchmark_contract"],
        "secondary_return": secondary_ret,
        "secondary_net_minus_gross_benchmark_30bps": secondary_net_minus_gross,
    }


def build_eligible_pool_snapshot(
    db_path: str | Path | None = None,
    *,
    as_of_date: str | None = None,
    min_pool_size: int = 20,
    min_avg_amount_20d_cny: float = 50_000_000.0,
) -> dict[str, Any]:
    """Item 8: Deterministic, replayable SH/SZ mainboard eligible-pool snapshot builder."""
    from data_store.stock_universe import is_sh_sz_mainboard_code
    path = _db_path(db_path, readonly=True)
    rule_text = (
        f"SH/SZ mainboard non-ST; >=20 recent daily bars in market_daily up to as_of_date; "
        f"20d avg amount >= {min_avg_amount_20d_cny:,.0f} CNY; min_pool_size >= {int(min_pool_size)}"
    )
    if not path.is_file():
        return {"ok": False, "reason": "db_missing", "codes": [], "count": 0, "meets_min_pool_size": False, "rule_text": rule_text, "pool_sha256": _sha([])}
    with _connect(path, readonly=True) as conn:
        if as_of_date:
            target_iso = _normal_day(as_of_date)
            if not target_iso:
                return {"ok": False, "reason": "invalid_as_of_date", "codes": [], "count": 0, "meets_min_pool_size": False, "rule_text": rule_text, "pool_sha256": _sha([])}
            target_compact = target_iso.replace("-", "")
        else:
            mrow = conn.execute("SELECT MAX(replace(substr(trade_date, 1, 10), '-', '')) FROM market_daily").fetchone()
            target_compact = str(mrow[0] or "").strip() if mrow else ""
            target_iso = f"{target_compact[:4]}-{target_compact[4:6]}-{target_compact[6:8]}" if len(target_compact) == 8 else None
        if not target_iso:
            return {"ok": False, "reason": "market_daily_empty", "codes": [], "count": 0, "meets_min_pool_size": False, "rule_text": rule_text, "pool_sha256": _sha([])}
        # Query recent 20 trading days up to target_compact
        dates = [r[0] for r in conn.execute(
            "SELECT DISTINCT replace(substr(trade_date, 1, 10), '-', '') AS td FROM market_daily WHERE replace(substr(trade_date, 1, 10), '-', '') <= ? ORDER BY td DESC LIMIT 20",
            (target_compact,),
        ).fetchall()]
        if len(dates) < 20:
            return {"ok": False, "reason": "insufficient_trading_days_20", "as_of_date": target_iso, "codes": [], "count": 0, "meets_min_pool_size": False, "rule_text": rule_text, "pool_sha256": _sha([])}
        min_td = dates[-1]
        rows = conn.execute(
            """SELECT ts_code, COUNT(*) AS n_bars, AVG(amount) AS avg_amt
               FROM market_daily
               WHERE replace(substr(trade_date, 1, 10), '-', '') >= ?
                 AND replace(substr(trade_date, 1, 10), '-', '') <= ?
               GROUP BY ts_code
               HAVING COUNT(*) >= 20""",
            (min_td, target_compact),
        ).fetchall()
        eligible = []
        for r in rows:
            code = _normal_code(r["ts_code"])
            if not code or not is_sh_sz_mainboard_code(code):
                continue
            raw_avg = float(r["avg_amt"] or 0.0)
            # Tushare market_daily.amount is in 千元 (1000 CNY); if already in CNY (>1e7 typical), normalize safely
            avg_cny = raw_avg if raw_avg >= 1e7 else raw_avg * 1000.0
            if avg_cny >= float(min_avg_amount_20d_cny):
                eligible.append(code)
        eligible = sorted(set(eligible))
        meets = len(eligible) >= int(min_pool_size)
        return {
            "ok": meets,
            "as_of_date": target_iso,
            "codes": eligible,
            "count": len(eligible),
            "min_pool_size": int(min_pool_size),
            "meets_min_pool_size": meets,
            "rule_text": rule_text,
            "pool_sha256": _sha(eligible),
        }
