"""Storage contract tests use synthetic metadata only, never stock outcomes."""
import sqlite3

from analysis.diagnostic_review_ledger import record_review_run


def _run(db, *, candidates=None, cutoff="2026-12-26T07:00:00+00:00", requested_codes=None):
    rows = [
        {"code": "600000", "candidate_state": "scored", "current_admission_state": "pass",
         "reasons": [], "evidence_refs": {"admission_policy_version": "policy-v1"}, "ledger_id": None},
        {"code": "000001", "candidate_state": "missing_input", "current_admission_state": "unknown",
         "reasons": ["qfq_snapshot_missing"], "evidence_refs": {"qfq_status": "missing",
         "anchor_close": 99.5}, "ledger_id": None},
    ] if candidates is None else candidates
    return record_review_run(
        db, run_id="job-abc", review_date="2026-12-26",
        created_at="2026-12-26T07:05:00+00:00", input_cutoff_at=cutoff,
        scope_id="account-a", review_mode="batch", request_scope="watchlist",
        code_fingerprint={"git_commit": "d32b4791e4998fc7c99bb3e6b9cc22090d069332",
                          "decision_code_sha256": "a" * 64,
                          "code_fingerprint_scope": "listed_direct_dependencies_only"},
        config={"enabled": True, "min_rank_percentile": 70}, candidates=rows,
        requested_codes=requested_codes,
    )


def test_record_real_candidate_rows_as_diagnostic_and_idempotent(tmp_path):
    db = tmp_path / "diag.sqlite"
    first = _run(db)
    second = _run(db)
    assert first["ok"] is True and first["status"] == "diagnostic"
    assert first["candidate_count"] == 2
    assert first["registration_status"] == "not_preregistered"
    assert second["idempotent"] is True
    with sqlite3.connect(db) as conn:
        run = conn.execute("SELECT candidate_count,run_status,registration_status FROM diagnostic_review_runs").fetchone()
        rows = conn.execute("SELECT code,candidate_state,current_admission_state,ledger_id,evidence_refs_json "
                            "FROM diagnostic_review_candidates ORDER BY code").fetchall()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(diagnostic_review_candidates)")}
    assert run == (2, "diagnostic", "not_preregistered")
    assert rows[0][:4] == ("000001", "missing_input", "unknown", None)
    assert "anchor_close" not in rows[0][4]
    assert not any("price" in column or "return" in column or "outcome" in column for column in columns)


def test_same_job_id_with_changed_actual_inputs_is_conflict(tmp_path):
    db = tmp_path / "diag.sqlite"
    _run(db)
    changed = [
        {"code": "600000", "candidate_state": "scored", "current_admission_state": "fail",
         "reasons": ["existing_admission_rejected"], "evidence_refs": {}, "ledger_id": None},
        {"code": "000001", "candidate_state": "missing_input", "current_admission_state": "unknown",
         "reasons": ["qfq_snapshot_missing"], "evidence_refs": {}, "ledger_id": None},
    ]
    result = _run(db, candidates=changed)
    assert result == {"ok": False, "status": "conflict", "reason": "same_run_id_manifest_conflict"}
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM diagnostic_review_runs").fetchone()[0] == 1


def test_missing_cutoff_stays_unknown_and_never_starts_formal_registration(tmp_path):
    result = _run(tmp_path / "diag.sqlite", cutoff=None)
    assert result["ok"] is True
    assert result["status"] == "incomplete"
    assert result["registration_status"] == "not_preregistered"


def test_compact_production_review_date_is_validated_and_normalized(tmp_path):
    db = tmp_path / "diag.sqlite"
    result = record_review_run(
        db, run_id="compact-date", review_date="20261226",
        created_at="2026-12-26T07:05:00+00:00", input_cutoff_at="2026-12-26T07:00:00+00:00",
        scope_id="account-a", review_mode="batch", request_scope="watchlist",
        code_fingerprint={"git_commit": "d32b4791e4998fc7c99bb3e6b9cc22090d069332",
                          "decision_code_sha256": "a" * 64,
                          "code_fingerprint_scope": "listed_direct_dependencies_only"},
        config={"enabled": True}, candidates=[{"code": "600000", "candidate_state": "scored",
                                                "current_admission_state": "pass", "reasons": [],
                                                "evidence_refs": {}, "ledger_id": None}],
        requested_codes=["600000"],
    )
    assert result["status"] == "diagnostic"
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT review_date FROM diagnostic_review_runs").fetchone()[0] == "2026-12-26"


def test_candidate_set_gap_persists_only_observed_rows_and_is_incomplete(tmp_path):
    db = tmp_path / "diag.sqlite"
    result = _run(db, candidates=[{"code": "600000", "candidate_state": "scored",
                                   "current_admission_state": "pass", "reasons": [],
                                   "evidence_refs": {}, "ledger_id": None}],
                  requested_codes=["600000", "000001"])
    assert result["ok"] is True and result["status"] == "incomplete"
    with sqlite3.connect(db) as conn:
        run = conn.execute("SELECT candidate_count,requested_count,requested_codes_json,run_status,reason "
                           "FROM diagnostic_review_runs").fetchone()
        codes = conn.execute("SELECT code FROM diagnostic_review_candidates").fetchall()
    assert run[0:2] == (1, 2)
    assert '"000001"' in run[2] and "candidate_coverage_incomplete" in run[4]
    assert codes == [("600000",)]


def test_zero_requested_and_observed_codes_are_not_fabricated(tmp_path):
    result = _run(tmp_path / "diag.sqlite", candidates=[], requested_codes=[])
    assert result == {"ok": False, "status": "incomplete", "reason": "no_actual_candidates"}


def test_official_database_path_respects_env_and_account_scope(tmp_path, monkeypatch):
    from data_store.connection import db_path
    from webui.services.user_context import user_scope

    explicit = tmp_path / "explicit.sqlite"
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(explicit))
    monkeypatch.delenv("KRONOS_DATA_DIR", raising=False)
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "users"))
    with user_scope(None):
        assert db_path() == explicit
    with user_scope("account-a", base_root=tmp_path / "accounts-root"):
        assert db_path() == tmp_path / "users" / "accounts" / "account-a" / "data" / "lumo_data.sqlite"
    with user_scope("legacy", base_root=tmp_path / "legacy-root"):
        assert db_path() == explicit


def test_default_ledger_database_path_uses_official_scoped_resolver(tmp_path, monkeypatch):
    from analysis.diagnostic_review_ledger import default_db_path
    from webui.services.user_context import user_scope

    monkeypatch.setenv("LUMO_DB_PATH", str(tmp_path / "wrong-unscoped.sqlite"))
    monkeypatch.delenv("KRONOS_SQLITE_PATH", raising=False)
    monkeypatch.delenv("KRONOS_DATA_DIR", raising=False)
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path / "user-data"))
    with user_scope("account-b"):
        assert default_db_path() == tmp_path / "user-data" / "accounts" / "account-b" / "data" / "lumo_data.sqlite"


def test_frozen_run_and_candidate_rows_reject_update_and_delete(tmp_path):
    db = tmp_path / "diag.sqlite"
    _run(db)
    with sqlite3.connect(db) as conn:
        try:
            conn.execute("UPDATE diagnostic_review_runs SET run_status='diagnostic' WHERE run_id='job-abc'")
            raise AssertionError("run update should be rejected")
        except sqlite3.IntegrityError as exc:
            assert "immutable" in str(exc)
        try:
            conn.execute("DELETE FROM diagnostic_review_candidates WHERE run_id='job-abc'")
            raise AssertionError("candidate delete should be rejected")
        except sqlite3.IntegrityError as exc:
            assert "immutable" in str(exc)

