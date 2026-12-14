"""Temporary SQLite attribution regression; no runtime DB or network."""
import logging
import re
import sqlite3

import pytest

from data_store import connection, kline_cache_repo, kv_repo
from data_store.multi_day_decision_repo import save_decision_snapshot
from data_store.schema import migrate


@pytest.mark.parametrize("operation", ["kline_cache_set", "decision_snapshot_save"])
def test_lock_failure_attribution_and_complete_retry(tmp_path, monkeypatch, caplog, operation):
    path = tmp_path / "temporary.sqlite"
    writer = sqlite3.connect(path, isolation_level=None, timeout=0.05)
    holder = sqlite3.connect(path, isolation_level=None, timeout=0.05)
    try:
        migrate(writer)
        monkeypatch.setattr(kline_cache_repo, "get_conn", lambda: writer)
        monkeypatch.setattr(kv_repo, "get_conn", lambda: writer)
        secret = "SENSITIVE_PAYLOAD_MUST_NOT_BE_LOGGED"

        def write():
            if operation == "kline_cache_set":
                kline_cache_repo.set_("600460", "240", {"schema_version": 1, "records": [], "secret": secret})
            else:
                save_decision_snapshot(
                    writer, trade_date="2026-11-16", decision_cutoff_at="2026-11-16T16:00:00+08:00",
                    pool_type="research_observation", source_run_id=None, universe_version=None,
                    framework_version=None, ruleset_version=None, config_hash=None,
                    source_metadata={"secret": secret}, members=[{"code": "600460"}, {"code": "600699"}],
                    snapshot_id="retry-snapshot",
                )

        with caplog.at_level(logging.INFO), connection.sqlite_write_scope(holder, operation="test_holder"):
            holder.execute("BEGIN IMMEDIATE")
            try:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    write()
                assert not writer.in_transaction
                failures = [r.getMessage() for r in caplog.records if "sqlite_write_scope failed" in r.getMessage()]
                assert len(failures) == 1
                failure = failures[0]
                assert "operation=" + operation in failure
                assert "sqlite_code=5" in failure
                assert "pid=" in failure and "tid=" in failure and "elapsed_ms=" in failure
                alias = re.search(r"db_alias=([0-9a-f]{12})", failure).group(1)
                assert any("operation=test_holder" in r.getMessage() and "db_alias=" + alias in r.getMessage() for r in caplog.records)
            finally:
                holder.rollback()
        write()
        assert not writer.in_transaction
        if operation == "kline_cache_set":
            assert kline_cache_repo.get("600460", "240")[0]["secret"] == secret
        else:
            assert writer.execute("SELECT COUNT(*) FROM multi_day_decision_snapshot").fetchone()[0] == 1
            assert writer.execute("SELECT COUNT(*) FROM multi_day_decision_member").fetchone()[0] == 2
        assert secret not in caplog.text
        assert str(path) not in caplog.text
        assert "BEGIN IMMEDIATE" not in caplog.text
    finally:
        holder.close()
        writer.close()


def test_scope_does_not_commit_caller_transaction(tmp_path, caplog):
    conn = sqlite3.connect(tmp_path / "outer.sqlite", isolation_level=None)
    try:
        conn.execute("CREATE TABLE sample(value INTEGER)")
        conn.execute("BEGIN IMMEDIATE")
        with caplog.at_level(logging.INFO), connection.sqlite_write_scope(conn, operation="test_nested"):
            conn.execute("INSERT INTO sample VALUES (1)")
        assert conn.in_transaction
        assert "outer_transaction=True" in caplog.text
        assert "transaction_open=True" in caplog.text
        conn.rollback()
        assert conn.execute("SELECT COUNT(*) FROM sample").fetchone()[0] == 0
    finally:
        conn.close()


def test_snapshot_job_id_does_not_leak_to_independent_cache_write(tmp_path, monkeypatch, caplog):
    conn = sqlite3.connect(tmp_path / "correlation.sqlite", isolation_level=None)
    try:
        migrate(conn)
        monkeypatch.setattr(kline_cache_repo, "get_conn", lambda: conn)
        monkeypatch.setattr(kv_repo, "get_conn", lambda: conn)
        with caplog.at_level(logging.INFO):
            save_decision_snapshot(
                conn, trade_date="2026-11-16", decision_cutoff_at="2026-11-16T16:00:00+08:00",
                pool_type="research_observation", source_run_id="job-opaque-123",
                universe_version=None, framework_version=None, ruleset_version=None,
                config_hash=None, source_metadata={}, members=[{"code": "600460"}],
            )
            kline_cache_repo.set_("600460", "240", {"schema_version": 1, "records": []})
        messages = [r.getMessage() for r in caplog.records if "sqlite_write_scope" in r.getMessage()]
        snapshot = [m for m in messages if "operation=decision_snapshot_save" in m]
        cache = [m for m in messages if "operation=kline_cache_set" in m]
        assert len(snapshot) == 2 and len(cache) == 2
        assert all("correlation_id=job-opaque-123" in m for m in snapshot)
        assert all("correlation_id=-" in m and "job-opaque-123" not in m for m in cache)
        assert not conn.in_transaction
    finally:
        conn.close()
