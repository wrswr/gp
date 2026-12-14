"""Synthetic SQLite lock regression for the daily evidence reader.

This test uses only a temporary database. It does not access the shared runtime
database or call any market-data provider.
"""
from __future__ import annotations

from contextlib import contextmanager
import sqlite3

import pandas as pd
import pytest

from data_store import connection, data_coverage_repo
from data_store import daily_market_data_service as service
from data_store.ohlcv_fetch import DailyRangeUnavailableError


CONTRACT = {
    "provider": "sina_daily_kline",
    "adjustment_mode": "raw",
    "basis_reference_status": "known",
    "basis_reference": "unadjusted",
}
DATES = ("20261109", "20261110", "20261111", "20261112")


def test_locked_observation_read_fails_closed_and_releases_reader(
    monkeypatch, tmp_path,
):
    db_path = tmp_path / "daily-lock.sqlite"
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("KRONOS_SQLITE_JOURNAL_MODE", "DELETE")
    connection.reset_for_testing()
    monkeypatch.setattr(
        "data_store.source_rights_gate.require_source_rights",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "data_store.ohlcv_fetch._daily_calendar_days",
        lambda *args: (list(DATES), True),
    )

    try:
        writer_setup = connection.get_conn()
        writer_setup.executemany(
            "INSERT INTO trade_calendar(cal_date, is_open) VALUES (?, 1)",
            [(day,) for day in DATES],
        )
        frame = pd.DataFrame(
            [
                {
                    "timestamps": f"{day[:4]}-{day[4:6]}-{day[6:]} 00:00:00",
                    "open": 10.0,
                    "high": 11.0,
                    "low": 9.0,
                    "close": 10.0,
                    "volume": 100.0,
                    "amount": None,
                }
                for day in DATES
            ]
        )
        data_coverage_repo.record_observation_only(
            code="600036",
            frequency="1d",
            source="sina",
            adjustment_contract=CONTRACT,
            requested_start=DATES[0],
            requested_end=DATES[-1],
            received_at="2026-11-12T08:30:00Z",
            frame=frame,
        )

        # Use a second SQLite connection to take a real rollback-journal write
        # lock exactly when the reader moves from batch headers to bar rows.
        lock_writer = sqlite3.connect(str(db_path), timeout=0, isolation_level=None)
        locked = {"started": False}
        reader_refs = []
        reader_closed = []
        original_readonly_conn = connection.readonly_conn

        class LockingReader:
            def __init__(self, reader):
                self.reader = reader

            def execute(self, sql, parameters=()):
                normalized = " ".join(str(sql).lower().split())
                if (
                    not locked["started"]
                    and "from ohlcv_observation_bar" in normalized
                    and "join ohlcv_observation_batch" in normalized
                ):
                    lock_writer.execute("BEGIN EXCLUSIVE")
                    locked["started"] = True
                return self.reader.execute(sql, parameters)

        @contextmanager
        def interleaved_readonly_conn():
            try:
                with original_readonly_conn() as reader:
                    reader_refs.append(reader)
                    yield LockingReader(reader)
            finally:
                # The underlying readonly_conn context must close even when a
                # SELECT fails while a concurrent writer owns the DB lock.
                reader_closed.append(True)

        monkeypatch.setattr(connection, "readonly_conn", interleaved_readonly_conn)
        monkeypatch.setattr(
            service,
            "fetch_source_daily",
            lambda *args, **kwargs: pytest.fail("locked local read must not fetch a provider"),
        )

        try:
            with pytest.raises(DailyRangeUnavailableError, match="SQLite.*锁|覆盖状态未知"):
                service.get_daily(
                    "600036", "2026-11-09", "2026-11-12", allow_fetch=True
                )

            assert locked["started"] is True
            assert reader_closed == [True]
            with pytest.raises(sqlite3.ProgrammingError):
                reader_refs[0].execute("SELECT 1")
        finally:
            if lock_writer.in_transaction:
                lock_writer.rollback()
            lock_writer.close()

        # Once the synthetic writer releases its lock, a fresh read can return
        # the full observation stream. No partial frame was returned as complete.
        loaded, metadata = service.get_daily(
            "600036", "2026-11-09", "2026-11-12", allow_fetch=False
        )
        assert len(loaded) == 4
        assert metadata["coverage_status"] == "complete"
        assert metadata["cache_status"] == "hit"
    finally:
        connection.reset_for_testing()
