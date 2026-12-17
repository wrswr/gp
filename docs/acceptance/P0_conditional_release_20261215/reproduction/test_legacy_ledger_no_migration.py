import sqlite3
from analysis.forward_ledger import record_forward_snapshot, backfill_matured_outcomes

def test_existing_legacy_ledger_is_not_migrated(tmp_path):
    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE forward_prediction_ledger (id INTEGER PRIMARY KEY, code TEXT)")
        conn.execute("INSERT INTO forward_prediction_ledger VALUES (1,'600171')")
    before = path.read_bytes()
    assert record_forward_snapshot(path)["reason"] == "ledger_lineage_schema_unavailable"
    assert backfill_matured_outcomes(path)["reason"] == "ledger_lineage_schema_unavailable"
    assert path.read_bytes() == before
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT * FROM forward_prediction_ledger").fetchall() == [(1,"600171")]
        assert [r[1] for r in conn.execute("PRAGMA table_info(forward_prediction_ledger)")] == ["id","code"]
