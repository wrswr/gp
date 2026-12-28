"""SQLite-backed job state storage for WebUI background tasks."""

from __future__ import annotations

import datetime
import json
import os
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class JobStore:
    """Persist background job status in SQLite.

    Flask currently runs tasks in background threads, while a future Robyn
    migration may run more than one worker. Keeping job state in SQLite avoids
    depending on process-local dictionaries for user-visible task progress.
    """

    def __init__(self, db_path: Path, max_logs: int = 120):
        self.db_path = Path(db_path)
        self.max_logs = max_logs
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA synchronous=NORMAL")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def _read_connection(self):
        """Open a query-only connection without resetting the database journal mode."""
        conn = sqlite3.connect(self.db_path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA query_only=ON")
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            requested_mode = os.environ.get("KRONOS_SQLITE_JOURNAL_MODE", "WAL").strip().upper()
            if requested_mode not in {"WAL", "DELETE"}:
                requested_mode = "WAL"
            try:
                conn.execute(f"PRAGMA journal_mode={requested_mode}")
            except sqlite3.OperationalError:
                if requested_mode != "WAL":
                    raise
                conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS webui_jobs (
                    id TEXT PRIMARY KEY,
                    type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    params_json TEXT NOT NULL,
                    logs_json TEXT NOT NULL,
                    result_json TEXT,
                    error TEXT,
                    progress_json TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            for column, ddl in (
                ("owner", "owner TEXT"),
                ("fence", "fence INTEGER NOT NULL DEFAULT 0"),
                ("lease_until", "lease_until TEXT"),
                ("scope_id", "scope_id TEXT"),
            ):
                try:
                    conn.execute(f"ALTER TABLE webui_jobs ADD COLUMN {ddl}")
                except sqlite3.OperationalError:
                    pass
            try:
                conn.execute("ALTER TABLE webui_jobs ADD COLUMN progress_json TEXT")
            except sqlite3.OperationalError:
                pass  # 列已存在(新建表或已迁移)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_webui_jobs_created_at "
                "ON webui_jobs(created_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_webui_jobs_scope_created "
                "ON webui_jobs(scope_id, created_at DESC)"
            )
            # Job rows may contain large result_json payloads. Cover the compact
            # polling projections so SQLite can answer them from these indexes
            # without visiting the large table records on every UI refresh.
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_webui_jobs_recent_summary "
                "ON webui_jobs(created_at DESC, id, type, status, started_at, "
                "finished_at, scope_id, params_json, progress_json, logs_json)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_webui_jobs_scope_recent_summary "
                "ON webui_jobs(scope_id, created_at DESC, id, type, status, "
                "started_at, finished_at, params_json, progress_json, logs_json)"
            )

            # The minute poll and the idempotency check must not scan historical reports.
            conn.execute("CREATE INDEX IF NOT EXISTS idx_watch_day ON webui_jobs("
                         "type, scope_id, json_extract(params_json, '$._eod_review.day'), created_at, id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_watch_key ON webui_jobs("
                         "type, json_extract(params_json, '$.eod_review_key'), created_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_active_request ON webui_jobs("
                         "type, scope_id, status, json_extract(params_json, '$._active_request_key'), created_at DESC)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ui_action_triggers (
                    id TEXT PRIMARY KEY,
                    scope_id TEXT NOT NULL,
                    action_key TEXT NOT NULL,
                    trigger_source TEXT NOT NULL,
                    target TEXT,
                    triggered_at TEXT NOT NULL,
                    trigger_day TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ui_action_triggers_scope_time "
                "ON ui_action_triggers(scope_id, triggered_at DESC)"
            )

    @staticmethod
    def _json_dumps(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, default=str)

    @staticmethod
    def _json_loads(value: str | None, default: Any) -> Any:
        if not value:
            return default
        try:
            return json.loads(value)
        except (TypeError, json.JSONDecodeError):
            return default

    @staticmethod
    def _now() -> str:
        return datetime.datetime.now().isoformat()

    @staticmethod
    def _now_utc() -> str:
        return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

    @classmethod
    def _lease_until(cls, lease_seconds: int) -> str:
        seconds = max(1, min(int(lease_seconds), 24 * 60 * 60))
        return (
            datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(seconds=seconds)
        ).isoformat(timespec="seconds")

    def create(self, job: dict[str, Any]) -> dict[str, Any]:
        row = dict(job)
        row.setdefault("created_at", self._now())
        row.setdefault("status", "queued")
        row.setdefault("started_at", None)
        row.setdefault("finished_at", None)
        row.setdefault("params", {})
        row.setdefault("logs", [])
        row.setdefault("result", None)
        row.setdefault("error", None)
        row.setdefault("progress", None)
        row.setdefault("owner", None)
        row.setdefault("fence", 0)
        row.setdefault("lease_until", None)
        row.setdefault("scope_id", None)

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO webui_jobs (
                    id, type, status, created_at, started_at, finished_at,
                    params_json, logs_json, result_json, error, progress_json,
                    owner, fence, lease_until, scope_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["type"],
                    row["status"],
                    row["created_at"],
                    row["started_at"],
                    row["finished_at"],
                    self._json_dumps(row["params"]),
                    self._json_dumps(row["logs"]),
                    self._json_dumps(row["result"]) if row["result"] is not None else None,
                    row["error"],
                    self._json_dumps(row["progress"]) if row["progress"] is not None else None,
                    row["owner"], row["fence"], row["lease_until"], row["scope_id"],
                    self._now(),
                ),
            )
        return row

    def create_or_get_idempotent(self, job: dict[str, Any], *, key_name: str,
                                 key_value: str) -> tuple[dict[str, Any], bool]:
        """Atomically reuse or create a job by a business key.

        The lookup deliberately scans the complete persisted job history for
        the requested type while holding SQLite's write reservation.  A recent
        UI window or a process-local lock is not sufficient for two workers
        racing across processes.
        """
        if not str(key_name or "").strip():
            raise ValueError("key_name is required")
        if key_value is None:
            raise ValueError("key_value is required")
        row = dict(job)
        row.setdefault("created_at", self._now())
        row.setdefault("status", "queued")
        row.setdefault("started_at", None)
        row.setdefault("finished_at", None)
        row.setdefault("params", {})
        row.setdefault("logs", [])
        row.setdefault("result", None)
        row.setdefault("error", None)
        row.setdefault("progress", None)
        row.setdefault("owner", None)
        row.setdefault("fence", 0)
        row.setdefault("lease_until", None)
        row.setdefault("scope_id", None)

        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if row["scope_id"] is None:
                scope_clause, scope_params = "", []
            elif row["scope_id"] == "anonymous":
                scope_clause = " AND (scope_id = ? OR scope_id IS NULL OR scope_id = 'legacy')"
                scope_params = [row["scope_id"]]
            else:
                scope_clause, scope_params = " AND scope_id = ?", [row["scope_id"]]
            existing_rows = conn.execute(
                "SELECT * FROM webui_jobs WHERE type = ?" + scope_clause
                + (" AND json_extract(params_json, '$.eod_review_key') = ?" if key_name == "eod_review_key" else "")
                + " ORDER BY created_at DESC",
                [row["type"], *scope_params] + ([key_value] if key_name == "eod_review_key" else []),
            ).fetchall()
            for existing_row in existing_rows:
                existing = self._row_to_job(existing_row)
                params = existing.get("params") or {}
                if params.get(key_name) == key_value:
                    return existing, False
            conn.execute(
                """
                INSERT INTO webui_jobs (
                    id, type, status, created_at, started_at, finished_at,
                    params_json, logs_json, result_json, error, progress_json,
                    owner, fence, lease_until, scope_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"], row["type"], row["status"], row["created_at"],
                    row["started_at"], row["finished_at"], self._json_dumps(row["params"]),
                    self._json_dumps(row["logs"]),
                    self._json_dumps(row["result"]) if row["result"] is not None else None,
                    row["error"],
                    self._json_dumps(row["progress"]) if row["progress"] is not None else None,
                    row["owner"], row["fence"], row["lease_until"], row["scope_id"],
                    self._now(),
                ),
            )
        return row, True

    def create_or_get_active(self, job: dict[str, Any], *, key_name: str,
                             key_value: str) -> tuple[dict[str, Any], bool]:
        """Atomically reuse only an equivalent queued/running request.

        Unlike ``create_or_get_idempotent``, a completed request is not reused:
        an intentional later click starts a fresh run. ``BEGIN IMMEDIATE`` makes
        the active lookup and insert one transaction across worker processes.
        """
        if not re.fullmatch(r"[A-Za-z0-9_]{1,80}", str(key_name or "")):
            raise ValueError("key_name is invalid")
        if not isinstance(key_value, str) or not key_value.strip():
            raise ValueError("key_value is required")
        row = dict(job)
        row.setdefault("created_at", self._now())
        row.setdefault("status", "queued")
        row.setdefault("started_at", None)
        row.setdefault("finished_at", None)
        row.setdefault("params", {})
        row.setdefault("logs", [])
        row.setdefault("result", None)
        row.setdefault("error", None)
        row.setdefault("progress", None)
        row.setdefault("owner", None)
        row.setdefault("fence", 0)
        row.setdefault("lease_until", None)
        row.setdefault("scope_id", None)
        if not isinstance(row.get("params"), dict) or row["params"].get(key_name) != key_value:
            raise ValueError("idempotency key must match the persisted job parameters")
        json_path = f"$.{key_name}"
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if row["scope_id"] is None:
                scope_clause, scope_params = " AND scope_id IS NULL", []
            elif row["scope_id"] == "anonymous":
                scope_clause = " AND (scope_id = ? OR scope_id IS NULL OR scope_id = 'legacy')"
                scope_params = [row["scope_id"]]
            else:
                scope_clause, scope_params = " AND scope_id = ?", [row["scope_id"]]
            active_rows = conn.execute(
                f"SELECT * FROM webui_jobs WHERE type = ?{scope_clause} "
                f"AND json_extract(params_json, '{json_path}') = ? "
                "AND status IN ('queued','running') ORDER BY created_at DESC",
                [row["type"], *scope_params, str(key_value)],
            ).fetchall()
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            stale_finished_at = now_utc.isoformat(timespec="seconds")
            stale_message = "任务租约已过期，旧任务已标记失败；可重新提交。"
            for active_row in active_rows:
                existing = self._row_to_job(active_row)
                status = str(existing.get("status") or "")
                if status == "queued":
                    try:
                        created = datetime.datetime.fromisoformat(
                            str(existing.get("created_at") or "").replace("Z", "+00:00")
                        )
                        if created.tzinfo is None:
                            created = created.astimezone()
                        live = now_utc - created.astimezone(datetime.timezone.utc) < datetime.timedelta(hours=1)
                    except (TypeError, ValueError):
                        live = False
                else:
                    try:
                        lease_until = datetime.datetime.fromisoformat(
                            str(existing.get("lease_until") or "").replace("Z", "+00:00")
                        )
                        live = lease_until.tzinfo is not None and lease_until > now_utc
                    except (TypeError, ValueError):
                        live = False
                if live:
                    return existing, False
                conn.execute(
                    "UPDATE webui_jobs SET status='failed', finished_at=?, error=?, "
                    "lease_until=NULL, updated_at=? WHERE id=? AND status IN ('queued','running')",
                    (stale_finished_at, stale_message, self._now(), existing["id"]),
                )
            conn.execute(
                """INSERT INTO webui_jobs (
                    id, type, status, created_at, started_at, finished_at,
                    params_json, logs_json, result_json, error, progress_json,
                    owner, fence, lease_until, scope_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    row["id"], row["type"], row["status"], row["created_at"],
                    row["started_at"], row["finished_at"], self._json_dumps(row["params"]),
                    self._json_dumps(row["logs"]),
                    self._json_dumps(row["result"]) if row["result"] is not None else None,
                    row["error"],
                    self._json_dumps(row["progress"]) if row["progress"] is not None else None,
                    row["owner"], row["fence"], row["lease_until"], row["scope_id"], self._now(),
                ),
            )
        return row, True

    def claim(self, job_id: str, *, owner: str, lease_seconds: int = 3600,
              scope_id: str | None = None) -> dict[str, Any] | None:
        """Claim a queued or expired-running job and increment its fence."""
        if not owner:
            raise ValueError("owner is required")
        now = self._now_utc()
        lease_until = self._lease_until(lease_seconds)
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if scope_id == "anonymous":
                where_scope, scope_params = (
                    " AND (scope_id = ? OR scope_id IS NULL OR scope_id = 'legacy')",
                    [scope_id],
                )
            elif scope_id is None:
                where_scope, scope_params = "", []
            else:
                where_scope, scope_params = " AND scope_id = ?", [scope_id]
            sql = (
                "UPDATE webui_jobs "
                "SET status='running', owner=?, fence=fence+1, "
                "lease_until=?, started_at=COALESCE(started_at, ?), updated_at=? "
                "WHERE id=?"
                + where_scope
                + " AND (status='queued' OR (status='running' "
                  "AND lease_until IS NOT NULL AND lease_until <= ?))"
            )
            cursor = conn.execute(
                sql,
                [owner, lease_until, now, now, job_id, *scope_params, now],
            )
            if cursor.rowcount != 1:
                return None
            row = conn.execute("SELECT * FROM webui_jobs WHERE id=?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def update_owned(self, job_id: str, *, owner: str, fence: int,
                     **updates: Any) -> dict[str, Any] | None:
        """Publish only while the caller still owns a live lease/fence."""
        allowed_fields = {"status", "started_at", "finished_at", "params", "logs",
                          "result", "error", "progress"}
        updates = {key: value for key, value in updates.items() if key in allowed_fields}
        if not updates:
            return self.get(job_id)
        columns: list[str] = []
        values: list[Any] = []
        for key, value in updates.items():
            if key == "params":
                columns.append("params_json = ?")
                values.append(self._json_dumps(value))
            elif key == "logs":
                columns.append("logs_json = ?")
                values.append(self._json_dumps(value))
            elif key == "result":
                columns.append("result_json = ?")
                values.append(self._json_dumps(value) if value is not None else None)
            elif key == "progress":
                columns.append("progress_json = ?")
                values.append(self._json_dumps(value) if value is not None else None)
            else:
                columns.append(f"{key} = ?")
                values.append(value)
        if updates.get("status") in {"completed", "failed"}:
            columns.append("lease_until = NULL")
        columns.append("updated_at = ?")
        values.extend([self._now(), job_id, owner, int(fence), self._now_utc()])
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE webui_jobs SET {', '.join(columns)} "
                "WHERE id=? AND status='running' AND owner=? AND fence=? "
                "AND lease_until IS NOT NULL AND lease_until > ?",
                values,
            )
            if cursor.rowcount == 0:
                return None
        return self.get(job_id)

    def renew(self, job_id: str, *, owner: str, fence: int,
              lease_seconds: int = 3600) -> bool:
        """Extend a live lease without changing the published job state."""
        now = self._now_utc()
        lease_until = self._lease_until(lease_seconds)
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "UPDATE webui_jobs SET lease_until=?, updated_at=? "
                "WHERE id=? AND status='running' AND owner=? AND fence=? "
                "AND lease_until IS NOT NULL AND lease_until > ?",
                (lease_until, self._now(), job_id, owner, int(fence), now),
            )
            return cursor.rowcount == 1

    def update(self, job_id: str, **updates: Any) -> dict[str, Any] | None:
        allowed_fields = {"status", "started_at", "finished_at", "params", "logs", "result", "error", "progress"}
        updates = {key: value for key, value in updates.items() if key in allowed_fields}
        if not updates:
            return self.get(job_id)

        columns: list[str] = []
        values: list[Any] = []
        for key, value in updates.items():
            if key == "params":
                columns.append("params_json = ?")
                values.append(self._json_dumps(value))
            elif key == "logs":
                columns.append("logs_json = ?")
                values.append(self._json_dumps(value))
            elif key == "result":
                columns.append("result_json = ?")
                values.append(self._json_dumps(value) if value is not None else None)
            elif key == "progress":
                columns.append("progress_json = ?")
                values.append(self._json_dumps(value) if value is not None else None)
            else:
                columns.append(f"{key} = ?")
                values.append(value)

        columns.append("updated_at = ?")
        values.append(self._now())
        values.append(job_id)

        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE webui_jobs SET {', '.join(columns)} WHERE id = ?",
                values,
            )
            if cursor.rowcount == 0:
                return None
        return self.get(job_id)

    def append_log(self, job_id: str, message: str) -> dict[str, Any] | None:
        with self._lock:
            job = self.get(job_id)
            if not job:
                return None

            logs = list(job.get("logs") or [])
            logs.append(message)
            if len(logs) > self.max_logs:
                logs = logs[-self.max_logs:]
            return self.update(job_id, logs=logs)

    def get(self, job_id: str, *, scope_id: str | None = None) -> dict[str, Any] | None:
        where = "id = ?"
        params: list[Any] = [job_id]
        if scope_id is not None:
            if scope_id == "anonymous":
                where += " AND (scope_id = ? OR scope_id IS NULL OR scope_id = 'legacy')"
                params.append(scope_id)
            else:
                where += " AND scope_id = ?"
                params.append(scope_id)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                f"SELECT * FROM webui_jobs WHERE {where}",
                params,
            ).fetchone()
        return self._row_to_job(row) if row else None

    def watchlist_batches(self, day, scope):
        # Never deserialize multi-MB review reports when checking a day's receipts.
        scope_clause = "scope_id IS NULL"
        params: list[Any] = [day]
        if scope == "anonymous":
            scope_clause = "(scope_id = ? OR scope_id IS NULL OR scope_id = 'legacy')"
            params = [scope, day]
        elif scope is not None:
            scope_clause = "scope_id = ?"
            params = [scope, day]
        with self._read_connection() as conn:
            rows = conn.execute(f"""
                SELECT id, status, params_json, error,
                       json_extract(result_json, '$.sample_receipts') AS receipts,
                       json_extract(result_json, '$.qfq_preflight') AS qfq_preflight,
                       json_extract(result_json, '$.daily_candidate_slots') AS daily_candidate_slots,
                       progress_json
                FROM webui_jobs WHERE type='batch_analysis' AND {scope_clause}
                AND json_extract(params_json, '$._eod_review.day')=?
                ORDER BY created_at, id""", params).fetchall()
        result = []
        for row in rows:
            progress = self._json_loads(row['progress_json'], {})
            qfq_preflight = self._json_loads(row['qfq_preflight'], None)
            daily_candidate_slots = self._json_loads(row['daily_candidate_slots'], None)
            projected_result = {}
            if qfq_preflight is not None:
                projected_result['qfq_preflight'] = qfq_preflight
            if daily_candidate_slots is not None:
                projected_result['daily_candidate_slots'] = daily_candidate_slots
            result.append(dict(
                id=row['id'], status=row['status'], error=row['error'],
                plan=(self._json_loads(row['params_json'], {}).get('_eod_review') or {}),
                receipts=self._json_loads(row['receipts'], {}),
                progress=progress if isinstance(progress, dict) else {},
                result=projected_result,
            ))
        return result

    def list_recent(self, limit: int = 20, *, scope_id: str | None = None) -> list[dict[str, Any]]:
        where = ""
        params: list[Any] = []
        if scope_id is not None:
            if scope_id == "anonymous":
                where = " WHERE (scope_id = ? OR scope_id IS NULL OR scope_id = 'legacy')"
                params.append(scope_id)
            else:
                where = " WHERE scope_id = ?"
                params.append(scope_id)
        params.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM webui_jobs{where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_job(row) for row in rows]

    def list_recent_summaries(self, limit: int = 20, *, scope_id: str | None = None) -> list[dict[str, Any]]:
        """List task progress without reading multi-megabyte result_json blobs."""
        where = ""
        params: list[Any] = []
        if scope_id is not None:
            if scope_id == "anonymous":
                where = " WHERE (scope_id = ? OR scope_id IS NULL OR scope_id = 'legacy')"
                params.append(scope_id)
            else:
                where = " WHERE scope_id = ?"
                params.append(scope_id)
        params.append(limit)
        with self._lock, self._read_connection() as conn:
            rows = conn.execute(
                "SELECT id, type, status, created_at, started_at, finished_at, "
                "params_json, progress_json, logs_json FROM webui_jobs"
                + where + " ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        summaries = []
        for row in rows:
            params_value = self._json_loads(row["params_json"], {})
            if not isinstance(params_value, dict):
                params_value = {}
            params_value = {
                "manual_scan": bool(params_value.get("manual_scan")),
                "market_expansion_code_count": len(params_value.get("market_expansion_codes") or []),
                "scan_scope": str(params_value.get("scan_scope") or ""),
                "market_scan": params_value.get("market_scan") if isinstance(params_value.get("market_scan"), dict) else None,
            }
            progress_value = self._json_loads(row["progress_json"], None)
            if not isinstance(progress_value, dict):
                progress_value = None
            logs = self._json_loads(row["logs_json"], [])
            if not isinstance(logs, list):
                logs = []
            summaries.append({
                "id": row["id"],
                "type": row["type"],
                "status": row["status"],
                "created_at": row["created_at"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "params": params_value,
                "progress": progress_value,
                "logs": logs[-30:],
                "result": None,
                "error": None,
            })
        return summaries

    def record_ui_action_trigger(self, action_key: str, *, scope_id: str,
                                 trigger_source: str = "button",
                                 target: str | None = None) -> dict[str, Any]:
        """Persist one explicit UI or scheduler trigger for the activity lamps."""
        from zoneinfo import ZoneInfo

        action_key = str(action_key or "").strip()
        scope_id = str(scope_id or "").strip()
        trigger_source = str(trigger_source or "button").strip()
        if not action_key or not scope_id:
            raise ValueError("action_key and scope_id are required")
        if trigger_source not in {"button", "scheduled"}:
            raise ValueError("unsupported trigger source")
        safe_target = str(target or "").strip()[:48] or None
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        day = datetime.datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        row = {
            "id": uuid.uuid4().hex[:16],
            "scope_id": scope_id,
            "action_key": action_key,
            "trigger_source": trigger_source,
            "target": safe_target,
            "triggered_at": now,
            "trigger_day": day,
        }
        cutoff_day = (datetime.date.fromisoformat(day) - datetime.timedelta(days=30)).isoformat()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO ui_action_triggers "
                "(id, scope_id, action_key, trigger_source, target, triggered_at, trigger_day) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (row["id"], row["scope_id"], row["action_key"], row["trigger_source"],
                 row["target"], row["triggered_at"], row["trigger_day"]),
            )
            conn.execute(
                "DELETE FROM ui_action_triggers WHERE scope_id = ? AND trigger_day < ?",
                (scope_id, cutoff_day),
            )
            conn.execute(
                "DELETE FROM ui_action_triggers WHERE scope_id = ? AND id NOT IN "
                "(SELECT id FROM ui_action_triggers WHERE scope_id = ? "
                "ORDER BY triggered_at DESC, id DESC LIMIT 200)",
                (scope_id, scope_id),
            )
        return row

    def list_ui_action_triggers(self, *, scope_id: str, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        with self._lock, self._read_connection() as conn:
            if str(scope_id) == "anonymous":
                # The local single-user UI shares the legacy root. Keep named
                # account records isolated while reading old local aliases.
                rows = conn.execute(
                    "SELECT id, action_key, trigger_source, target, triggered_at, trigger_day "
                    "FROM ui_action_triggers WHERE scope_id IN ('anonymous','legacy') "
                    "OR scope_id IS NULL ORDER BY triggered_at DESC, id DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, action_key, trigger_source, target, triggered_at, trigger_day "
                    "FROM ui_action_triggers WHERE scope_id = ? "
                    "ORDER BY triggered_at DESC, id DESC LIMIT ?",
                    (str(scope_id), safe_limit),
                ).fetchall()
        return [dict(row) for row in rows]

    def list_by_status(self, statuses: list[str] | tuple[str, ...], limit: int = 100,
                       *, scope_id: str | None = None) -> list[dict[str, Any]]:
        clean_statuses = [str(status) for status in statuses if status]
        if not clean_statuses:
            return []
        placeholders = ",".join("?" for _ in clean_statuses)
        scope_sql = ""
        scope_params: list[Any] = []
        if scope_id is not None:
            if scope_id == "anonymous":
                scope_sql = " AND (scope_id = ? OR scope_id IS NULL OR scope_id = 'legacy')"
                scope_params.append(scope_id)
            else:
                scope_sql = " AND scope_id = ?"
                scope_params.append(scope_id)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM webui_jobs WHERE status IN ({placeholders}) "
                + scope_sql + " ORDER BY created_at DESC LIMIT ?",
                [*clean_statuses, *scope_params, limit],
            ).fetchall()
        return [self._row_to_job(row) for row in rows]

    def _row_to_job(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "type": row["type"],
            "status": row["status"],
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "params": self._json_loads(row["params_json"], {}),
            "logs": self._json_loads(row["logs_json"], []),
            "result": self._json_loads(row["result_json"], None),
            "error": row["error"],
            "owner": row["owner"] if "owner" in row.keys() else None,
            "fence": int(row["fence"] or 0) if "fence" in row.keys() else 0,
            "lease_until": row["lease_until"] if "lease_until" in row.keys() else None,
            "scope_id": row["scope_id"] if "scope_id" in row.keys() else None,
            "progress": self._json_loads(
                row["progress_json"] if "progress_json" in row.keys() else None, None
            ),
        }
