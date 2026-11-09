"""Durable, fenced task storage for the standalone intraday capture monitor.

This repository owns its tables and bootstraps them idempotently. It does not
edit or import the shared schema migration. SQLite stores run membership and
task state; forecast payloads remain in the existing forecast journal.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable


UTC = dt.timezone.utc
ACTIVE_RUN_STATES = ("running", "paused", "finalizing")
CLAIMABLE_TASK_STATES = ("scheduled", "retry_wait")
LEASED_TASK_STATES = ("leased", "fetched", "validated", "persisted")
TERMINAL_TASK_STATES = ("completed", "deadline_expired", "permission_denied", "unsupported", "invalid_payload", "no_observation")


def _now(value: dt.datetime | None = None) -> dt.datetime:
    value = value or dt.datetime.now(UTC)
    if value.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return value.astimezone(UTC)


def _stamp(value: dt.datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return _now(parsed).isoformat(timespec="microseconds")
    return _now(value).isoformat(timespec="microseconds")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


class CaptureTaskRepository:
    """SQLite repository with atomic claims, leases, and fencing tokens."""

    def __init__(self, db_path: str | Path, *, busy_timeout_ms: int = 5000):
        self.db_path = Path(db_path)
        self.busy_timeout_ms = int(busy_timeout_ms)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=max(1, self.busy_timeout_ms / 1000), isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
        return conn

    def connection_matches_db(self, conn: sqlite3.Connection) -> bool:
        """Verify an application connection resolves to this repository's DB file."""
        expected = self.db_path.resolve()
        rows = conn.execute("PRAGMA database_list").fetchall()
        main = next((item for item in rows if (
            item["name"] if isinstance(item, sqlite3.Row) else item[1]
        ) == "main"), None)
        if main is None:
            return False
        database_file = main["file"] if isinstance(main, sqlite3.Row) else main[2]
        return bool(database_file) and Path(str(database_file)).resolve() == expected

    def ensure_schema(self) -> None:
        """Create only this repository's tables/indexes; safe to call on resume."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS intraday_capture_run (
                        run_id TEXT PRIMARY KEY,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        trade_date TEXT NOT NULL,
                        status TEXT NOT NULL,
                        selection_seed INTEGER NOT NULL,
                        selection_version TEXT NOT NULL,
                        pool_json TEXT NOT NULL,
                        pool_sha256 TEXT NOT NULL,
                        selection_meta_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL,
                        started_at TEXT,
                        finished_at TEXT,
                        last_error TEXT
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS intraday_capture_task (
                        task_id TEXT PRIMARY KEY,
                        run_id TEXT NOT NULL REFERENCES intraday_capture_run(run_id) ON DELETE CASCADE,
                        instrument_id TEXT NOT NULL,
                        frequency TEXT NOT NULL,
                        slot_end TEXT NOT NULL,
                        due_at TEXT NOT NULL,
                        deadline_at TEXT NOT NULL,
                        status TEXT NOT NULL,
                        attempt_count INTEGER NOT NULL DEFAULT 0,
                        next_due_at TEXT,
                        lease_owner TEXT,
                        lease_expires_at TEXT,
                        fencing_token INTEGER NOT NULL DEFAULT 0,
                        started_at TEXT,
                        completed_at TEXT,
                        result_ref TEXT,
                        last_error TEXT,
                        error_class TEXT,
                        UNIQUE(run_id, instrument_id, frequency, slot_end)
                    )
                """)
                run_columns = {row[1] for row in conn.execute("PRAGMA table_info(intraday_capture_run)")}
                if "selection_meta_json" not in run_columns:
                    conn.execute("ALTER TABLE intraday_capture_run ADD COLUMN selection_meta_json TEXT NOT NULL DEFAULT '{}'")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_intraday_capture_task_due ON intraday_capture_task(run_id,status,due_at,next_due_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_intraday_capture_task_lease ON intraday_capture_task(status,lease_expires_at)")
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS intraday_capture_repo_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                """)
                conn.execute(
                    "INSERT INTO intraday_capture_repo_meta(key,value) VALUES('schema_version','1') "
                    "ON CONFLICT(key) DO NOTHING"
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    @staticmethod
    def _pool_payload(pool: Iterable[dict[str, Any]]) -> tuple[str, str]:
        items = []
        seen: set[str] = set()
        for raw in pool:
            item = dict(raw)
            code = str(item.get("code") or "").zfill(6)
            if not code.strip("0") or code in seen:
                continue
            seen.add(code)
            item["code"] = code
            items.append(item)
        payload = _json(items)
        return payload, hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _run_dict(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["pool"] = json.loads(result.pop("pool_json"))
        result["selection_metadata"] = json.loads(result.pop("selection_meta_json") or "{}")
        return result

    def get_or_create_active_run(
        self,
        *,
        idempotency_key: str,
        trade_date: str,
        pool: Iterable[dict[str, Any]],
        seed: int,
        selection_version: str,
        selection_metadata: dict[str, Any] | None = None,
        now: dt.datetime | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Return the existing run (never replace its pool), or create exactly one.

        Callers that intentionally need another run must use a new explicit
        idempotency key. Reusing a key after a terminal run raises ValueError.
        """
        stamp = _stamp(now) or _stamp(None)
        pool_json, pool_hash = self._pool_payload(pool)
        metadata_json = _json(selection_metadata or {})
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM intraday_capture_run WHERE idempotency_key=?", (idempotency_key,)).fetchone()
                if row:
                    if row["trade_date"] != trade_date:
                        raise ValueError("idempotency key already belongs to a different trade date")
                    if row["status"] not in ACTIVE_RUN_STATES:
                        raise ValueError("idempotency key belongs to a terminal run; provide an explicit new run key")
                    # The candidate pool is intentionally ignored on resume. The frozen row is truth.
                    conn.execute("UPDATE intraday_capture_run SET status='running', last_error=NULL WHERE run_id=?", (row["run_id"],))
                    updated = conn.execute("SELECT * FROM intraday_capture_run WHERE run_id=?", (row["run_id"],)).fetchone()
                    conn.commit()
                    return self._run_dict(updated), False
                run_id = str(uuid.uuid4())
                conn.execute(
                    """INSERT INTO intraday_capture_run
                       (run_id,idempotency_key,trade_date,status,selection_seed,selection_version,pool_json,pool_sha256,selection_meta_json,created_at,started_at)
                       VALUES(?,?,?,'running',?,?,?,?,?,?,?)""",
                    (run_id, idempotency_key, trade_date, int(seed), str(selection_version), pool_json, pool_hash, metadata_json, stamp, stamp),
                )
                row = conn.execute("SELECT * FROM intraday_capture_run WHERE run_id=?", (run_id,)).fetchone()
                conn.commit()
                return self._run_dict(row), True
            except Exception:
                conn.rollback()
                raise

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM intraday_capture_run WHERE run_id=?", (run_id,)).fetchone()
            return self._run_dict(row) if row else None

    def get_run_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM intraday_capture_run WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            return self._run_dict(row) if row else None

    def set_run_status(self, run_id: str, status: str, *, last_error: str | None = None, now: dt.datetime | None = None) -> bool:
        allowed = {"running", "paused", "finalizing", "finished", "failed"}
        if status not in allowed:
            raise ValueError(f"unsupported run status: {status}")
        stamp = _stamp(now) or _stamp(None)
        finish = stamp if status in {"finished", "failed"} else None
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE intraday_capture_run SET status=?,last_error=?,finished_at=COALESCE(?,finished_at) WHERE run_id=?",
                (status, last_error, finish, run_id),
            )
            return cur.rowcount == 1

    def ensure_tasks(self, run_id: str, tasks: Iterable[dict[str, Any]]) -> int:
        """Insert calendar-derived task rows without changing existing task state."""
        rows = []
        for task in tasks:
            code = str(task.get("instrument_id") or task.get("code") or "").zfill(6)
            if not code.strip("0"):
                continue
            slot_end = _stamp(task["slot_end"])
            due_at = _stamp(task.get("due_at") or task["slot_end"])
            deadline_at = _stamp(task.get("deadline_at") or task["slot_end"])
            frequency = str(task.get("frequency") or "5m")
            key = f"{run_id}|{code}|{frequency}|{slot_end}"
            rows.append((str(uuid.uuid5(uuid.NAMESPACE_URL, key)), run_id, code, frequency, slot_end, due_at, deadline_at))
        if not rows:
            return 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                before = conn.total_changes
                for task_id, task_run_id, code, frequency, slot_end, due_at, deadline_at in rows:
                    conn.execute(
                        """INSERT INTO intraday_capture_task
                           (task_id,run_id,instrument_id,frequency,slot_end,due_at,deadline_at,status)
                           VALUES(?,?,?,?,?,?,?,'scheduled') ON CONFLICT(run_id,instrument_id,frequency,slot_end) DO NOTHING""",
                        (task_id, task_run_id, code, frequency, slot_end, due_at, deadline_at),
                    )
                    existing = conn.execute(
                        """SELECT task_id,due_at,deadline_at FROM intraday_capture_task
                           WHERE run_id=? AND instrument_id=? AND frequency=? AND slot_end=?""",
                        (task_run_id, code, frequency, slot_end),
                    ).fetchone()
                    if (existing is None or existing["task_id"] != task_id
                            or existing["due_at"] != due_at or existing["deadline_at"] != deadline_at):
                        raise ValueError("相同 run/股票/频率/时槽已存在不同任务内容；不可覆盖冻结任务")
                inserted = conn.total_changes - before
                conn.commit()
                return inserted
            except Exception:
                conn.rollback()
                raise

    def claim_due_tasks(self, run_id: str, worker_id: str, *, now: dt.datetime | None = None, lease_seconds: int = 300, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = _now(now)
                current_text = _stamp(current)
                expires = _stamp(current + dt.timedelta(seconds=max(1, int(lease_seconds))))
                conn.execute(
                    """UPDATE intraday_capture_task SET status='deadline_expired',lease_owner=NULL,lease_expires_at=NULL,
                       last_error=COALESCE(last_error,'task deadline elapsed before a worker claimed it'),error_class='deadline'
                       WHERE run_id=? AND status IN ('scheduled','retry_wait','leased','fetched','validated','persisted') AND deadline_at<=?""",
                    (run_id, current_text),
                )
                rows = conn.execute(
                    """SELECT * FROM intraday_capture_task
                       WHERE run_id=? AND deadline_at>? AND (
                         (status IN ('scheduled','retry_wait') AND COALESCE(next_due_at,due_at)<=?) OR
                         (status IN ('leased','fetched','validated','persisted') AND lease_expires_at<=?)
                       ) ORDER BY slot_end,instrument_id LIMIT ?""",
                    (run_id, current_text, current_text, current_text, max(1, int(limit))),
                ).fetchall()
                claimed = []
                for row in rows:
                    token = int(row["fencing_token"] or 0) + 1
                    conn.execute(
                        """UPDATE intraday_capture_task SET status='leased',lease_owner=?,lease_expires_at=?,
                           fencing_token=?,attempt_count=attempt_count+1,started_at=COALESCE(started_at,?),
                           last_error=NULL,error_class=NULL,next_due_at=NULL WHERE task_id=?""",
                        (worker_id, expires, token, current_text, row["task_id"]),
                    )
                    item = dict(row)
                    item.update(status="leased", lease_owner=worker_id, lease_expires_at=expires, fencing_token=token, attempt_count=int(row["attempt_count"] or 0) + 1)
                    claimed.append(item)
                conn.commit()
                return claimed
            except Exception:
                conn.rollback()
                raise

    def _owned_lease(self, conn: sqlite3.Connection, task_id: str, worker_id: str, fencing_token: int, now: dt.datetime) -> sqlite3.Row | None:
        return conn.execute(
            """SELECT * FROM intraday_capture_task WHERE task_id=? AND lease_owner=? AND fencing_token=?
               AND lease_expires_at>? AND deadline_at>? AND status IN ('leased','fetched','validated','persisted')""",
            (task_id, worker_id, int(fencing_token), _stamp(now), _stamp(now)),
        ).fetchone()

    def lease_is_current(self, task_id: str, worker_id: str, fencing_token: int, *, now: dt.datetime | None = None) -> bool:
        with self._connect() as conn:
            return self._owned_lease(conn, task_id, worker_id, fencing_token, _now(now)) is not None

    def transition(self, task_id: str, worker_id: str, fencing_token: int, status: str, *, result_ref: str | None = None, now: dt.datetime | None = None) -> bool:
        allowed_next = {"fetched", "validated", "persisted", "completed"}
        if status not in allowed_next:
            raise ValueError(f"unsupported leased transition: {status}")
        current = _now(now)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._owned_lease(conn, task_id, worker_id, fencing_token, current)
                order = {"leased": 0, "fetched": 1, "validated": 2, "persisted": 3, "completed": 4}
                if row is None or order.get(status, -1) != order.get(row["status"], -2) + 1:
                    conn.rollback()
                    return False
                completed = _stamp(current) if status == "completed" else None
                cur = conn.execute(
                    """UPDATE intraday_capture_task SET status=?,result_ref=COALESCE(?,result_ref),completed_at=COALESCE(?,completed_at)
                       WHERE task_id=? AND lease_owner=? AND fencing_token=? AND lease_expires_at>? AND status=?""",
                    (status, result_ref, completed, task_id, worker_id, int(fencing_token), _stamp(current), row["status"]),
                )
                conn.commit()
                return cur.rowcount == 1
            except Exception:
                conn.rollback()
                raise

    def commit_capture_result(
        self,
        task_id: str,
        worker_id: str,
        fencing_token: int,
        persist: Callable[[sqlite3.Connection], dict[str, Any]],
        *,
        clock: Callable[[], dt.datetime] | None = None,
    ) -> dict[str, Any]:
        """Atomically fence and persist capture-owned data plus its task receipt.

        The callback must use only the supplied connection and must not perform
        network access, model inference, schema DDL, or commit/rollback.
        """
        read_clock = clock or (lambda: dt.datetime.now(UTC))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Read time only after acquiring the SQLite writer lock. A wait
                # behind another writer must not use the stale pre-lock time.
                current = _now(read_clock())
                row = conn.execute("SELECT * FROM intraday_capture_task WHERE task_id=?", (task_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return {"committed": False, "reason": "task_missing"}
                if row["status"] == "completed":
                    if row["lease_owner"] == worker_id and int(row["fencing_token"] or 0) == int(fencing_token):
                        receipt = row["result_ref"]
                        conn.commit()
                        return {"committed": True, "duplicate": True, "result_ref": receipt}
                    conn.rollback()
                    return {"committed": False, "reason": "task_already_completed"}
                if (
                    row["lease_owner"] != worker_id
                    or int(row["fencing_token"] or 0) != int(fencing_token)
                    or row["status"] not in {"validated", "persisted"}
                    or not row["lease_expires_at"] or row["lease_expires_at"] <= _stamp(current)
                    or row["deadline_at"] <= _stamp(current)
                ):
                    conn.rollback()
                    return {"committed": False, "reason": "stale_lease"}

                def callback_authorizer(action, arg1, arg2, _database, _trigger):
                    if action == sqlite3.SQLITE_TRANSACTION:
                        return sqlite3.SQLITE_DENY
                    if hasattr(sqlite3, "SQLITE_SAVEPOINT") and action == sqlite3.SQLITE_SAVEPOINT:
                        return sqlite3.SQLITE_DENY
                    if action in {getattr(sqlite3, "SQLITE_ATTACH", -1), getattr(sqlite3, "SQLITE_DETACH", -2)}:
                        return sqlite3.SQLITE_DENY
                    if action == getattr(sqlite3, "SQLITE_PRAGMA", -3) and arg2 is not None:
                        return sqlite3.SQLITE_DENY
                    ddl_actions = {
                        getattr(sqlite3, name) for name in (
                            "SQLITE_CREATE_INDEX", "SQLITE_CREATE_TABLE", "SQLITE_CREATE_TEMP_INDEX",
                            "SQLITE_CREATE_TEMP_TABLE", "SQLITE_CREATE_TEMP_TRIGGER", "SQLITE_CREATE_TEMP_VIEW",
                            "SQLITE_CREATE_TRIGGER", "SQLITE_CREATE_VIEW", "SQLITE_DROP_INDEX",
                            "SQLITE_DROP_TABLE", "SQLITE_DROP_TEMP_INDEX", "SQLITE_DROP_TEMP_TABLE",
                            "SQLITE_DROP_TEMP_TRIGGER", "SQLITE_DROP_TEMP_VIEW", "SQLITE_DROP_TRIGGER",
                            "SQLITE_DROP_VIEW", "SQLITE_ALTER_TABLE", "SQLITE_REINDEX", "SQLITE_ANALYZE",
                        ) if hasattr(sqlite3, name)
                    }
                    if action in ddl_actions:
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK

                conn.set_authorizer(callback_authorizer)
                try:
                    receipt_payload = persist(conn)
                finally:
                    conn.set_authorizer(None)
                if not conn.in_transaction:
                    raise RuntimeError("capture persist callback ended the repository transaction")
                if not isinstance(receipt_payload, dict):
                    raise TypeError("capture persist callback must return a receipt dictionary")

                # Check the injected clock again after writes. Expiry/deadline
                # during the callback aborts every business and task write.
                before_state_commit = _now(read_clock())
                if before_state_commit >= _now(dt.datetime.fromisoformat(row["lease_expires_at"])) or before_state_commit >= _now(dt.datetime.fromisoformat(row["deadline_at"])):
                    conn.rollback()
                    return {"committed": False, "reason": "lease_expired_during_persist"}

                encoded_receipt = _json(receipt_payload)
                if row["status"] == "validated":
                    persisted = conn.execute(
                        """UPDATE intraday_capture_task SET status='persisted'
                           WHERE task_id=? AND lease_owner=? AND fencing_token=? AND status='validated'
                             AND lease_expires_at>? AND deadline_at>?""",
                        (task_id, worker_id, int(fencing_token), _stamp(before_state_commit), _stamp(before_state_commit)),
                    )
                    if persisted.rowcount != 1:
                        conn.rollback()
                        return {"committed": False, "reason": "fence_conflict"}

                before_commit = _now(read_clock())
                if before_commit >= _now(dt.datetime.fromisoformat(row["lease_expires_at"])) or before_commit >= _now(dt.datetime.fromisoformat(row["deadline_at"])):
                    conn.rollback()
                    return {"committed": False, "reason": "lease_expired_before_commit"}
                completed = conn.execute(
                    """UPDATE intraday_capture_task SET status='completed',result_ref=?,completed_at=?
                       WHERE task_id=? AND lease_owner=? AND fencing_token=? AND status='persisted'
                         AND lease_expires_at>? AND deadline_at>?""",
                    (encoded_receipt, _stamp(before_commit), task_id, worker_id, int(fencing_token), _stamp(before_commit), _stamp(before_commit)),
                )
                if completed.rowcount != 1:
                    conn.rollback()
                    return {"committed": False, "reason": "fence_conflict"}

                # Final clock read is immediately before COMMIT; the held
                # BEGIN IMMEDIATE lock prevents another worker taking the task
                # between this check and transaction completion.
                commit_at = _now(read_clock())
                if commit_at >= _now(dt.datetime.fromisoformat(row["lease_expires_at"])) or commit_at >= _now(dt.datetime.fromisoformat(row["deadline_at"])):
                    conn.rollback()
                    return {"committed": False, "reason": "lease_expired_at_commit"}
                conn.commit()
                return {"committed": True, "duplicate": False, "result_ref": encoded_receipt, "receipt": receipt_payload}
            except Exception:
                conn.rollback()
                raise

    def renew_lease(self, task_id: str, worker_id: str, fencing_token: int, *, lease_seconds: int = 300, now: dt.datetime | None = None) -> bool:
        current = _now(now)
        expires = _stamp(current + dt.timedelta(seconds=max(1, int(lease_seconds))))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._owned_lease(conn, task_id, worker_id, fencing_token, current)
                if row is None:
                    conn.rollback()
                    return False
                cur = conn.execute(
                    """UPDATE intraday_capture_task SET lease_expires_at=? WHERE task_id=? AND lease_owner=?
                       AND fencing_token=? AND lease_expires_at>?""",
                    (expires, task_id, worker_id, int(fencing_token), _stamp(current)),
                )
                conn.commit()
                return cur.rowcount == 1
            except Exception:
                conn.rollback()
                raise

    def fail_task(self, task_id: str, worker_id: str, fencing_token: int, *, error: str, error_class: str, retryable: bool, next_due_at: dt.datetime | str | None = None, now: dt.datetime | None = None) -> bool:
        current = _now(now)
        status = "retry_wait" if retryable else error_class
        if status not in {"retry_wait", "permission_denied", "unsupported", "invalid_payload", "deadline_expired", "no_observation"}:
            status = "invalid_payload"
        next_due = _stamp(next_due_at) if retryable and next_due_at else None
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._owned_lease(conn, task_id, worker_id, fencing_token, current)
                if row is None:
                    conn.rollback()
                    return False
                cur = conn.execute(
                    """UPDATE intraday_capture_task SET status=?,lease_owner=NULL,lease_expires_at=NULL,
                       next_due_at=?,last_error=?,error_class=? WHERE task_id=? AND lease_owner=? AND fencing_token=? AND lease_expires_at>?""",
                    (status, next_due, str(error)[:2000], error_class[:64], task_id, worker_id, int(fencing_token), _stamp(current)),
                )
                conn.commit()
                return cur.rowcount == 1
            except Exception:
                conn.rollback()
                raise

    def list_run_tasks(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM intraday_capture_task WHERE run_id=? ORDER BY slot_end,instrument_id", (run_id,))]

    def task_counts(self, run_id: str) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT status,COUNT(*) AS count FROM intraday_capture_task WHERE run_id=? GROUP BY status", (run_id,)).fetchall()
            return {str(row["status"]): int(row["count"]) for row in rows}

    def next_retry_due_at(self, run_id: str, *, now: dt.datetime | None = None) -> dt.datetime | None:
        """Return the earliest retry time that is still strictly before its deadline.

        A due-but-not-expired retry is returned as-is so the monitor can poll it
        immediately instead of sleeping until the next five-minute boundary.
        """
        current = _stamp(_now(now))
        with self._connect() as conn:
            row = conn.execute(
                """SELECT MIN(next_due_at) AS next_due_at FROM intraday_capture_task
                   WHERE run_id=? AND status='retry_wait' AND next_due_at IS NOT NULL
                     AND deadline_at>? AND next_due_at<deadline_at""",
                (run_id, current),
            ).fetchone()
        value = row["next_due_at"] if row else None
        return dt.datetime.fromisoformat(value) if value else None

    def expire_overdue_tasks(
        self, run_id: str, *, now: dt.datetime | None = None,
        clock: Callable[[], dt.datetime] | None = None,
    ) -> int:
        """Fence every nonterminal task at its observation deadline.

        The write lock serializes expiry with atomic result commits. Production callers
        may supply a trusted clock so deadline eligibility is checked after acquiring
        that lock; deterministic callers can pass ``now``.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = _stamp(_now(clock() if clock is not None else now))
                cur = conn.execute(
                    """UPDATE intraday_capture_task
                       SET status='deadline_expired', lease_owner=NULL, lease_expires_at=NULL,
                           last_error=COALESCE(last_error,'capture deadline elapsed'),
                           error_class=CASE WHEN status IN ('scheduled','retry_wait') THEN 'deadline' ELSE 'deadline_expired' END
                       WHERE run_id=? AND deadline_at<=?
                         AND status IN ('scheduled','retry_wait','leased','fetched','validated','persisted')""",
                    (run_id, current),
                )
                conn.commit()
                return cur.rowcount
            except Exception:
                conn.rollback()
                raise
