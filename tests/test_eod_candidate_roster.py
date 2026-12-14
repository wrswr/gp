from contextlib import nullcontext
import sqlite3

from data_store.multi_day_decision_repo import latest_collection_candidates


def test_latest_collection_candidates_prefers_largest_same_day_pool_then_latest():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE multi_day_decision_snapshot (
            snapshot_id TEXT PRIMARY KEY, trade_date TEXT, decision_cutoff_at TEXT,
            created_at TEXT, pool_type TEXT, source_run_id TEXT, member_count INTEGER,
            lineage_status TEXT
        );
        CREATE TABLE multi_day_decision_member (
            snapshot_id TEXT, code TEXT, item_rank INTEGER
        );
    """)
    conn.executemany(
        "INSERT INTO multi_day_decision_snapshot VALUES (?,?,?,?,?,?,?,?)",
        [
            ("batch", "2026-11-12", "2026-11-12T08:00:00+00:00", "2026-11-12T08:01:00+00:00", "research_observation", "run-a", 3, "partial"),
            ("single", "2026-11-12", "2026-11-12T09:00:00+00:00", "2026-11-12T09:01:00+00:00", "research_observation", "run-b", 1, "partial"),
            ("other-day", "2026-11-11", "2026-11-11T08:00:00+00:00", "2026-11-11T08:01:00+00:00", "research_observation", "run-c", 9, "complete"),
        ],
    )
    conn.executemany(
        "INSERT INTO multi_day_decision_member VALUES (?,?,?)",
        [("batch", "600001", 1), ("batch", "000002", 2), ("batch", "300003", 3), ("single", "600004", 1)],
    )

    result = latest_collection_candidates(conn, "20261112", limit=2)

    assert result["snapshot_id"] == "batch"
    assert result["snapshot_member_count"] == 3
    assert result["members"] == [{"code": "600001", "item_rank": 1}, {"code": "000002", "item_rank": 2}]
    assert latest_collection_candidates(conn, "20261110")["status"] == "no_same_day_candidate_snapshot"
    conn.close()


def test_resolve_expected_roster_uses_manual_override_then_daily_candidate_fallback(monkeypatch):
    from data_store import eod_control_state

    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE multi_day_decision_snapshot (
            snapshot_id TEXT PRIMARY KEY, trade_date TEXT, decision_cutoff_at TEXT,
            created_at TEXT, pool_type TEXT, source_run_id TEXT, member_count INTEGER,
            lineage_status TEXT
        );
        CREATE TABLE multi_day_decision_member (
            snapshot_id TEXT, code TEXT, item_rank INTEGER
        );
    """)
    conn.execute(
        "INSERT INTO multi_day_decision_snapshot VALUES (?,?,?,?,?,?,?,?)",
        ("batch", "2026-11-12", "2026-11-12T08:00:00+00:00", "2026-11-12T08:01:00+00:00", "research_observation", "run-a", 1, "partial"),
    )
    conn.execute("INSERT INTO multi_day_decision_member VALUES (?,?,?)", ("batch", "600001", 1))
    monkeypatch.setattr(eod_control_state, "read_expected_roster", lambda: [])
    monkeypatch.setattr("data_store.connection.readonly_conn", lambda: nullcontext(conn))

    rows, metadata = eod_control_state.resolve_expected_roster("20261112")

    assert rows == [{
        "ts_code": "600001.SH", "status": "active",
        "status_available_at": "2026-11-12T08:00:00+00:00",
        "status_source": "decision_snapshot:batch",
    }]
    assert metadata["source"] == "same_day_decision_snapshot"
    assert metadata["lineage_status"] == "partial"

    manual = [{"ts_code": "000001.SZ", "status": "active"}]
    monkeypatch.setattr(eod_control_state, "read_expected_roster", lambda: manual)
    rows, metadata = eod_control_state.resolve_expected_roster("20261112")
    assert rows == manual
    assert metadata["source"] == "manual_roster"
    conn.close()
