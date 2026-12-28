"""Best-effort append-only records of actual review jobs and candidate states.

The ledger does not calculate or modify admission. It stores the result emitted
by the current pipeline, leaves unavailable facts unknown, and has no outcome or
price columns. Records are diagnostic until a separately preregistered study is
approved and started.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY: set[str] = set()
_CANDIDATE_STATES = {
    "scored", "missing_input", "stale_input", "not_scored",
    "excluded_by_existing_policy", "gate_unknown",
}
_ADMISSION_STATES = {"pass", "fail", "unknown"}
_SAFE_EVIDENCE_KEYS = {
    "identity_snapshot_id", "qfq_status", "qfq_reason", "admission_policy_version",
    "input_batch_id", "input_payload_sha256",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS diagnostic_review_runs (
    run_id TEXT PRIMARY KEY,
    review_date TEXT,
    created_at TEXT NOT NULL,
    input_cutoff_at TEXT,
    scope_id TEXT,
    review_mode TEXT NOT NULL,
    request_scope TEXT NOT NULL,
    model_git_commit TEXT,
    decision_code_sha256 TEXT,
    code_fingerprint_scope TEXT NOT NULL,
    config_sha256 TEXT,
    candidate_count INTEGER NOT NULL,
    requested_count INTEGER NOT NULL,
    candidate_set_sha256 TEXT NOT NULL,
    requested_codes_json TEXT NOT NULL,
    requested_codes_sha256 TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    registration_status TEXT NOT NULL DEFAULT 'not_preregistered',
    run_status TEXT NOT NULL,
    reason TEXT
);
CREATE TABLE IF NOT EXISTS diagnostic_review_candidates (
    run_id TEXT NOT NULL REFERENCES diagnostic_review_runs(run_id) ON DELETE RESTRICT,
    code TEXT NOT NULL,
    candidate_state TEXT NOT NULL,
    current_admission_state TEXT NOT NULL,
    reasons_json TEXT NOT NULL,
    evidence_refs_json TEXT NOT NULL,
    ledger_id INTEGER,
    PRIMARY KEY(run_id, code)
);
CREATE INDEX IF NOT EXISTS idx_diagnostic_review_runs_date
    ON diagnostic_review_runs(review_date DESC, created_at DESC);
CREATE TRIGGER IF NOT EXISTS immutable_diagnostic_review_runs_update
BEFORE UPDATE ON diagnostic_review_runs BEGIN
    SELECT RAISE(ABORT, 'diagnostic_review_runs_are_immutable');
END;
CREATE TRIGGER IF NOT EXISTS immutable_diagnostic_review_runs_delete
BEFORE DELETE ON diagnostic_review_runs BEGIN
    SELECT RAISE(ABORT, 'diagnostic_review_runs_are_immutable');
END;
CREATE TRIGGER IF NOT EXISTS immutable_diagnostic_review_candidates_update
BEFORE UPDATE ON diagnostic_review_candidates BEGIN
    SELECT RAISE(ABORT, 'diagnostic_review_candidates_are_immutable');
END;
CREATE TRIGGER IF NOT EXISTS immutable_diagnostic_review_candidates_delete
BEFORE DELETE ON diagnostic_review_candidates BEGIN
    SELECT RAISE(ABORT, 'diagnostic_review_candidates_are_immutable');
END;
"""


def default_db_path() -> Path:
    # Keep all callers on the application's canonical request/account scope.
    # In particular, never fall back to a second unscoped LUMO_DB_PATH.
    from data_store.connection import db_path

    return Path(db_path())


def _connect(db_path: str | Path | None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=0.35)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=350")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def ensure_schema(db_path: str | Path | None = None) -> None:
    path = str(Path(db_path) if db_path is not None else default_db_path())
    if path in _SCHEMA_READY:
        return
    with _SCHEMA_LOCK:
        if path in _SCHEMA_READY:
            return
        conn = _connect(path)
        try:
            conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\nCOMMIT;")
            _SCHEMA_READY.add(path)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _aware_timestamp(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def _code(value: Any) -> str:
    raw = str(value or "").strip().upper()
    raw = re.sub(r"^(SH|SZ)", "", raw)
    raw = re.sub(r"\.(SH|SZ)$", "", raw)
    if re.fullmatch(r"\d{6}", raw):
        return raw
    if raw and len(raw) <= 32 and re.fullmatch(r"[A-Z0-9._-]+", raw):
        return raw
    return ""


def decision_code_fingerprint(project_root: str | Path | None = None) -> dict[str, str | None]:
    """Fingerprint code files and bounded git identity without network access."""
    root = Path(project_root) if project_root else Path(__file__).resolve().parent.parent
    commit = str(os.environ.get("LUMO_GIT_COMMIT") or os.environ.get("GIT_COMMIT") or "").strip()
    if not commit:
        try:
            result = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                check=True, capture_output=True, text=True, timeout=1.5,
            )
            commit = result.stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            commit = None
    digest = hashlib.sha256()
    for relative in (
        "analysis/batch_processor.py", "analysis/forecast_track_service.py",
        "analysis/market_turnover_gate.py", "webui/services/stock_push_service.py",
        "webui/core.py", "analysis/review_evidence.py",
        "analysis/point_in_time_contract.py", "data_store/security_identity_adapter.py",
        "data_store/stock_universe.py", "data_store/review_qfq_fallback.py",
        "data_store/connection.py", "webui/services/paths.py",
    ):
        digest.update(relative.encode("utf-8") + b"\0")
        try:
            digest.update((root / relative).read_bytes())
        except OSError:
            digest.update(b"unavailable")
        digest.update(b"\0")
    return {
        "git_commit": commit,
        "decision_code_sha256": digest.hexdigest(),
        "code_fingerprint_scope": "listed_direct_dependencies_only",
    }


def record_review_run(db_path: str | Path | None, *, run_id: str,
                      review_date: str | None, created_at: str | None,
                      input_cutoff_at: str | None, scope_id: str | None,
                      review_mode: str, request_scope: str,
                      code_fingerprint: dict[str, Any], config: dict[str, Any],
                      candidates: list[dict[str, Any]],
                      requested_codes: list[str] | None = None) -> dict[str, Any]:
    """Atomically save one real job and one diagnostic row per input code.

    A missing source fact is stored as NULL/unknown. The write is bounded to a
    short SQLite busy timeout; callers should treat failures as diagnostics and
    continue the existing review result unchanged.
    """
    run_id = str(run_id or "").strip()
    if not run_id or not isinstance(candidates, list):
        return {"ok": False, "status": "error", "reason": "run_identity_or_candidate_list_invalid"}
    created = _aware_timestamp(created_at) or datetime.now(timezone.utc).isoformat(timespec="seconds")
    cutoff = _aware_timestamp(input_cutoff_at)
    raw_day = str(review_date or "").strip()
    day = None
    if re.fullmatch(r"\d{8}", raw_day):
        try:
            day = datetime.strptime(raw_day, "%Y%m%d").date().isoformat()
        except ValueError:
            day = None
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_day):
        try:
            parsed_day = datetime.strptime(raw_day, "%Y-%m-%d").date()
            if parsed_day.isoformat() == raw_day:
                day = raw_day
        except ValueError:
            day = None
    rows_by_code: dict[str, dict[str, Any]] = {}
    for raw in candidates:
        if not isinstance(raw, dict):
            return {"ok": False, "status": "error", "reason": "candidate_row_invalid"}
        code = _code(raw.get("code"))
        state = str(raw.get("candidate_state") or "not_scored")
        admission = str(raw.get("current_admission_state") or "unknown")
        if not code or code in rows_by_code or state not in _CANDIDATE_STATES or admission not in _ADMISSION_STATES:
            return {"ok": False, "status": "error", "reason": "candidate_state_or_code_invalid"}
        reasons = raw.get("reasons") if isinstance(raw.get("reasons"), list) else []
        reasons = [str(item).strip() for item in reasons if str(item).strip()]
        raw_refs = raw.get("evidence_refs") if isinstance(raw.get("evidence_refs"), dict) else {}
        refs = {key: raw_refs[key] for key in _SAFE_EVIDENCE_KEYS if key in raw_refs and raw_refs[key] is not None}
        ledger_id = raw.get("ledger_id")
        if ledger_id is not None and (type(ledger_id) is not int or ledger_id <= 0):
            return {"ok": False, "status": "error", "reason": "ledger_reference_invalid"}
        rows_by_code[code] = {
            "code": code, "candidate_state": state, "current_admission_state": admission,
            "reasons": reasons, "evidence_refs": refs, "ledger_id": ledger_id,
        }
    candidate_rows = [rows_by_code[code] for code in sorted(rows_by_code)]
    candidate_set_sha = _digest([row["code"] for row in candidate_rows])
    raw_requested_codes = requested_codes if isinstance(requested_codes, list) else [row["code"] for row in candidate_rows]
    canonical_requested_codes = [_code(code) for code in raw_requested_codes]
    requested_count = len(canonical_requested_codes)
    if any(not code for code in canonical_requested_codes) or len(canonical_requested_codes) != len(set(canonical_requested_codes)):
        return {"ok": False, "status": "error", "reason": "requested_codes_invalid_or_duplicate"}
    if not canonical_requested_codes and not candidate_rows:
        return {"ok": False, "status": "incomplete", "reason": "no_actual_candidates"}
    requested_codes_sha = _digest(sorted(canonical_requested_codes))
    fingerprint = code_fingerprint if isinstance(code_fingerprint, dict) else {}
    git_commit = str(fingerprint.get("git_commit") or "").strip() or None
    code_sha = str(fingerprint.get("decision_code_sha256") or "").strip().lower() or None
    code_fingerprint_scope = str(fingerprint.get("code_fingerprint_scope") or "unknown").strip()
    has_config = isinstance(config, dict) and bool(config)
    config_sha = _digest(config) if has_config else None
    coverage_complete = (requested_count == len(candidate_rows)
                         and set(canonical_requested_codes) == set(rows_by_code))
    complete = bool(
        coverage_complete and day and cutoff and git_commit and code_sha
        and code_fingerprint_scope == "listed_direct_dependencies_only"
        and re.fullmatch(r"[0-9a-f]{64}", code_sha) and config_sha
    )
    run_status = "diagnostic" if complete else "incomplete"
    incomplete_reasons = []
    if not coverage_complete:
        incomplete_reasons.append("candidate_coverage_incomplete")
    if not day:
        incomplete_reasons.append("review_date_unknown")
    if not cutoff:
        incomplete_reasons.append("input_cutoff_unknown")
    if not git_commit:
        incomplete_reasons.append("git_commit_unknown")
    if not code_sha:
        incomplete_reasons.append("decision_code_hash_unknown")
    if code_fingerprint_scope != "listed_direct_dependencies_only":
        incomplete_reasons.append("code_fingerprint_scope_unknown")
    if not config_sha:
        incomplete_reasons.append("effective_config_hash_unknown")
    manifest = {
        "run_id": run_id, "review_date": day, "created_at": created,
        "input_cutoff_at": cutoff, "scope_id": scope_id,
        "review_mode": str(review_mode or "unknown"), "request_scope": str(request_scope or "unknown"),
        "git_commit": git_commit, "decision_code_sha256": code_sha,
        "code_fingerprint_scope": code_fingerprint_scope,
        "config_sha256": config_sha, "candidate_set_sha256": candidate_set_sha,
        "requested_codes_sha256": requested_codes_sha,
        "requested_codes": sorted(canonical_requested_codes),
        "requested_count": requested_count,
        "registration_status": "not_preregistered", "run_status": run_status,
        "candidates": candidate_rows,
    }
    manifest_sha = _digest(manifest)
    try:
        ensure_schema(db_path)
        with _connect(db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT manifest_sha256,run_status,candidate_count FROM diagnostic_review_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if existing:
                if existing["manifest_sha256"] == manifest_sha:
                    conn.rollback()
                    return {"ok": True, "status": existing["run_status"], "run_id": run_id,
                            "idempotent": True, "candidate_count": existing["candidate_count"],
                            "candidate_set_sha256": candidate_set_sha}
                conn.rollback()
                return {"ok": False, "status": "conflict", "reason": "same_run_id_manifest_conflict"}
            conn.execute(
                """INSERT INTO diagnostic_review_runs (
                    run_id,review_date,created_at,input_cutoff_at,scope_id,review_mode,request_scope,
                    model_git_commit,decision_code_sha256,code_fingerprint_scope,config_sha256,candidate_count,requested_count,
                    candidate_set_sha256,requested_codes_json,requested_codes_sha256,manifest_sha256,
                    registration_status,run_status,reason
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (run_id,day,created,cutoff,scope_id,str(review_mode or "unknown"),str(request_scope or "unknown"),
                 git_commit,code_sha,code_fingerprint_scope,config_sha,len(candidate_rows),requested_count,candidate_set_sha,
                 json.dumps(sorted(canonical_requested_codes),ensure_ascii=False),requested_codes_sha,
                 manifest_sha,"not_preregistered",run_status,None if complete else ";".join(incomplete_reasons)),
            )
            conn.executemany(
                """INSERT INTO diagnostic_review_candidates (
                    run_id,code,candidate_state,current_admission_state,reasons_json,
                    evidence_refs_json,ledger_id
                ) VALUES (?,?,?,?,?,?,?)""",
                [(run_id,row["code"],row["candidate_state"],row["current_admission_state"],
                  json.dumps(row["reasons"],ensure_ascii=False),
                  json.dumps(row["evidence_refs"],ensure_ascii=False,sort_keys=True),row["ledger_id"])
                 for row in candidate_rows],
            )
        return {"ok": True, "status": run_status, "run_id": run_id,
                "idempotent": False, "candidate_count": len(candidate_rows),
                "requested_count": requested_count, "candidate_set_sha256": candidate_set_sha,
                "requested_codes_sha256": requested_codes_sha,
                "registration_status": "not_preregistered"}
    except sqlite3.Error as exc:
        message = str(exc).lower()
        return {"ok": False, "status": "error",
                "reason": "sqlite_busy" if "busy" in message or "locked" in message else "sqlite_write_failed",
                "error_type": type(exc).__name__}
