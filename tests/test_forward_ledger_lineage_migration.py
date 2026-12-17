import sqlite3

import pytest

from scripts.migrate_forward_ledger_lineage import apply_migration, preflight


def _legacy_db(path):
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE forward_prediction_ledger (
            id INTEGER PRIMARY KEY, signal_date TEXT, code TEXT, legacy_note TEXT)""")
        conn.executemany("INSERT INTO forward_prediction_ledger VALUES (?,?,?,?)", [
            (1, "2026-12-11", "600460", "old-unverified"),
            (2, "2026-12-12", "600576", "keep-exactly"),
        ])


def _snapshot(path):
    with sqlite3.connect(path) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(forward_prediction_ledger)")]
        rows = conn.execute("SELECT " + ",".join(columns[:4]) +
                            " FROM forward_prediction_ledger ORDER BY id").fetchall()
        new_values = {name: [row[0] for row in conn.execute(
            f"SELECT {name} FROM forward_prediction_ledger ORDER BY id")]
                      for name in columns[4:]}
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        return columns, rows, new_values, version


def test_migration_preflight_is_read_only_and_apply_preserves_legacy_rows(tmp_path):
    db = tmp_path / "v48.sqlite"
    _legacy_db(db)
    before = _snapshot(db)
    plan = preflight(db)
    after_check = _snapshot(db)
    assert plan["status"] == "ready_to_migrate"
    assert len(plan["missing_nullable_columns"]) == 15
    assert before == after_check

    result = apply_migration(db)
    after = _snapshot(db)
    assert result["status"] == "migrated"
    assert result["old_rows_unchanged"] is True
    assert after[1] == before[1]
    assert after[3] == before[3]
    assert all(values == [None, None] for values in after[2].values())
    assert preflight(db)["status"] == "already_compatible"
    assert apply_migration(db)["status"] == "already_compatible"


def test_interrupted_additive_migration_rolls_back_every_column_and_row(tmp_path):
    db = tmp_path / "interrupted.sqlite"
    _legacy_db(db)
    before = _snapshot(db)
    with pytest.raises(RuntimeError, match="injected_migration_interruption"):
        apply_migration(db, fail_after=4)
    assert _snapshot(db) == before


def test_implicit_runtime_guard_never_migrates_existing_legacy_ledger(tmp_path):
    from analysis.forward_ledger import (
        LedgerSchemaUnavailable, ensure_ledger_schema, get_ledger_summary,
    )
    db = tmp_path / "no_implicit_upgrade.sqlite"
    _legacy_db(db)
    before = _snapshot(db)
    with pytest.raises(LedgerSchemaUnavailable, match="ledger_lineage_schema_unavailable"):
        ensure_ledger_schema(db)
    assert get_ledger_summary(db)["reason"] == "ledger_lineage_schema_unavailable"
    assert _snapshot(db) == before
