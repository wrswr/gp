"""SQLite-backed idempotent polling-slot tasks for the intraday monitor."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone


def _utc(value: datetime | None = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("task timestamps must be timezone-aware")
    return current.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return _utc(value).isoformat(timespec="seconds")


def schedule_and_claim(conn: sqlite3.Connection, *, run_id: str, codes: list[str],
                       slot_at: datetime, owner: str, lease_seconds: int = 120,
                       max_attempts: int = 2, now: datetime | None = None) -> dict[str, int]:
    """Create missing tasks and atomically claim due/unexpired rows.

    Network access is intentionally outside this transaction. `fencing_token`
    advances on every claim; completion must present the token and owner.
    """
    if not run_id or not owner:
        raise ValueError("run_id and owner are required")
    instant = _utc(now)
    slot = _iso(slot_at)
    now_text = _iso(instant)
    lease_until = _iso(instant + timedelta(seconds=max(1, int(lease_seconds))))
    normalized = list(dict.fromkeys(str(code).strip().zfill(6) for code in codes if str(code).strip()))
    claims: dict[str, int] = {}
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.executemany(
            """INSERT OR IGNORE INTO intraday_collection_task
               (run_id, code, slot_at, status, updated_at)
               VALUES (?, ?, ?, 'scheduled', ?)""",
            [(run_id, code, slot, now_text) for code in normalized],
        )
        for code in normalized:
            row = conn.execute(
                """SELECT status, attempt_count, lease_until, fencing_token
                   FROM intraday_collection_task WHERE run_id=? AND code=? AND slot_at=?""",
                (run_id, code, slot),
            ).fetchone()
            if not row or row[1] >= max_attempts:
                continue
            is_claimable = row[0] in {"scheduled", "error"} or (
                row[0] == "leased" and row[2] and row[2] <= now_text
            )
            if not is_claimable:
                continue
            token = int(row[3]) + 1
            conn.execute(
                """UPDATE intraday_collection_task SET status='leased', attempt_count=attempt_count+1,
                   lease_owner=?, lease_until=?, fencing_token=?, updated_at=?
                   WHERE run_id=? AND code=? AND slot_at=?""",
                (owner, lease_until, token, now_text, run_id, code, slot),
            )
            claims[code] = token
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return claims


def complete_task(conn: sqlite3.Connection, *, run_id: str, code: str,
                  slot_at: datetime, owner: str, fencing_token: int,
                  status: str, source_id: str | None = None,
                  received_at: str | None = None, bar_event_at: str | None = None,
                  snapshot_saved: bool = False, result: dict | None = None,
                  error_class: str | None = None,
                  now: datetime | None = None) -> bool:
    """Complete only the currently leased generation; stale workers are ignored."""
    if status not in {"snapshot_saved", "bar_observed", "forecast_refused", "no_data",
                      "stale_data", "error", "permission_denied", "unsupported",
                      "deadline_expired"}:
        raise ValueError("invalid terminal task status")
    digest = hashlib.sha256(json.dumps(result or {}, sort_keys=True, ensure_ascii=False,
                                       separators=(",", ":"), default=str).encode("utf-8")).hexdigest()
    cursor = conn.execute(
        """UPDATE intraday_collection_task SET status=?, lease_owner=NULL, lease_until=NULL,
           source_id=?, received_at=?, bar_event_at=?, snapshot_saved=?, result_hash=?,
           error_class=?, updated_at=?
           WHERE run_id=? AND code=? AND slot_at=? AND status='leased'
             AND lease_owner=? AND fencing_token=?""",
        (status, source_id, received_at, bar_event_at, int(snapshot_saved), digest,
         error_class, _iso(_utc(now)), run_id, str(code).strip().zfill(6),
         _iso(slot_at), owner, int(fencing_token)),
    )
    return cursor.rowcount == 1


def expire_open_tasks(conn: sqlite3.Connection, *, run_id: str,
                      before: datetime, now: datetime | None = None) -> int:
    """Mark unfinished slots before a resume time as deadline-expired.

    They remain in the denominator; later historical backfill must not create
    a live forecast for a missed slot.
    """
    cursor = conn.execute(
        """UPDATE intraday_collection_task SET status='deadline_expired', lease_owner=NULL,
           lease_until=NULL, error_class='monitor_resumed_after_slot', updated_at=?
           WHERE run_id=? AND slot_at<? AND status IN ('scheduled','leased')""",
        (_iso(_utc(now)), run_id, _iso(before)),
    )
    return cursor.rowcount
