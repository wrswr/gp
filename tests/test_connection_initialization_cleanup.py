import sqlite3
import pytest
from data_store import connection, schema


def test_failed_initialization_closes_connection_and_retry_uses_fresh_one(tmp_path,monkeypatch):
    monkeypatch.setenv('KRONOS_SQLITE_PATH',str(tmp_path/'test.sqlite'))
    connection.reset_for_testing()
    original_connect=sqlite3.connect
    original_migrate=schema.migrate
    opened=[]
    def connect(*args,**kwargs):
        conn=original_connect(*args,**kwargs); opened.append(conn); return conn
    monkeypatch.setattr(connection.sqlite3,'connect',connect)
    def fail(conn):
        conn.execute('BEGIN IMMEDIATE')
        raise sqlite3.OperationalError('synthetic migration failure')
    monkeypatch.setattr(schema,'migrate',fail)
    try:
        with pytest.raises(sqlite3.OperationalError,match='synthetic migration failure'):
            connection.get_conn()
        assert not getattr(connection._local,'connections',{})
        with pytest.raises(sqlite3.ProgrammingError):
            opened[0].execute('select 1')
        # Another connection can take a write lock immediately after failure.
        probe=original_connect(str(tmp_path/'test.sqlite'),timeout=.1,isolation_level=None)
        try: probe.execute('BEGIN IMMEDIATE'); probe.rollback()
        finally: probe.close()
        monkeypatch.setattr(schema,'migrate',original_migrate)
        healthy=connection.get_conn()
        assert healthy is not opened[0]
        assert healthy.execute('select max(version) from schema_version').fetchone()[0]>0
        assert connection.get_conn() is healthy
    finally:connection.reset_for_testing()
