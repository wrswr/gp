import sqlite3
from datetime import datetime, timezone, timedelta

import pytest

from data_store.intraday_task_repo import (
    complete_task,
    expire_open_tasks,
    schedule_and_claim,
)
from data_store.schema import migrate


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    migrate(connection)
    yield connection
    connection.close()


def test_task_claim_is_idempotent_and_stale_fencing_token_cannot_complete(conn):
    slot = datetime(2026, 10, 23, 2, 0, tzinfo=timezone.utc)
    now = datetime(2026, 10, 23, 2, 0, tzinfo=timezone.utc)
    claims = schedule_and_claim(conn, run_id="r1", codes=["600001", "600001"],
                                slot_at=slot, owner="pid:1", now=now, lease_seconds=10)
    assert claims == {"600001": 1}
    assert schedule_and_claim(conn, run_id="r1", codes=["600001"], slot_at=slot,
                              owner="pid:2", now=now) == {}

    retry = schedule_and_claim(conn, run_id="r1", codes=["600001"], slot_at=slot,
                               owner="pid:2", now=now + timedelta(seconds=11))
    assert retry == {"600001": 2}
    common = dict(run_id="r1", code="600001", slot_at=slot,
                  status="snapshot_saved", snapshot_saved=True, result={"saved": True},
                  now=now + timedelta(seconds=12))
    assert not complete_task(conn, owner="pid:1", fencing_token=1, **common)
    assert complete_task(conn, owner="pid:2", fencing_token=2, **common)
    assert schedule_and_claim(conn, run_id="r1", codes=["600001"], slot_at=slot,
                              owner="pid:3", now=now + timedelta(seconds=13)) == {}


def test_resume_expires_missed_slots_without_fabricating_a_forecast(conn):
    slot = datetime(2026, 10, 23, 2, 0, tzinfo=timezone.utc)
    now = slot
    schedule_and_claim(conn, run_id="r2", codes=["000001"], slot_at=slot,
                       owner="pid:1", now=now)
    expired = expire_open_tasks(conn, run_id="r2", before=slot + timedelta(minutes=1),
                                now=slot + timedelta(minutes=2))
    assert expired == 1
    row = conn.execute("SELECT status, snapshot_saved FROM intraday_collection_task").fetchone()
    assert tuple(row) == ("deadline_expired", 0)


def test_task_times_must_be_timezone_aware(conn):
    with pytest.raises(ValueError, match="timezone-aware"):
        schedule_and_claim(conn, run_id="r", codes=["600001"],
                           slot_at=datetime(2026, 10, 23, 9, 30), owner="pid:1")
