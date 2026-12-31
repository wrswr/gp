"""Background job orchestration for WebUI tasks.

This keeps framework routes from depending directly on threads or the job
storage backend. A future Robyn migration can replace this runner with an
async implementation without changing every route.
"""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo as _ZoneInfo

_CN_TZ = _ZoneInfo("Asia/Shanghai")

def _cn_now():
    return datetime.datetime.now(_CN_TZ)

import hashlib
import json
import os
import threading
import uuid
from collections.abc import Callable
from typing import Any

from webui.services.job_store import JobStore
from webui.services.user_context import current_user_id, user_scope


JobWorker = Callable[[str, dict[str, Any]], None]
Sanitizer = Callable[[Any], Any]


def _identity(value: Any) -> Any:
    return value


class BackgroundJobService:
    def __init__(self, store: JobStore, sanitizer: Sanitizer | None = None):
        self.store = store
        self.sanitize = sanitizer or _identity
        self._lease_local = threading.local()

    @staticmethod
    def _scope_id() -> str:
        # The local single-user WebUI keeps the legacy filesystem root while
        # reusing the historical shared-job scope. This preserves pre-login
        # jobs saved as either ``anonymous`` or NULL without exposing any
        # account-scoped job rows.
        user_id = current_user_id()
        return "anonymous" if user_id in {None, "legacy"} else str(user_id)

    @staticmethod
    def _lease_seconds() -> int:
        try:
            return max(60, min(int(os.environ.get("LUMO_JOB_LEASE_SECONDS", "3600")), 24 * 60 * 60))
        except (TypeError, ValueError):
            return 3600

    @staticmethod
    def _now() -> str:
        return _cn_now().isoformat()

    @staticmethod
    def _format_datetime(ts: datetime.datetime | float | int | None = None) -> str:
        if ts is None:
            dt = _cn_now()
        elif isinstance(ts, (int, float)):
            dt = datetime.datetime.fromtimestamp(ts)
        elif isinstance(ts, datetime.datetime):
            dt = ts
        else:
            return str(ts)
        return dt.strftime('%Y-%m-%d %H:%M:%S')

    def create(self, job_type: str, params: dict[str, Any]) -> dict[str, Any]:
        job = self._new_job(job_type, params)
        return self.store.create(self.sanitize(job))

    def _new_job(self, job_type: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            'id': uuid.uuid4().hex[:12],
            'type': job_type,
            'status': 'queued',
            'created_at': self._now(),
            'started_at': None,
            'finished_at': None,
            'params': params,
            'logs': ['任务已进入队列'],
            'result': None,
            'error': None,
            'scope_id': self._scope_id(),
        }

    def update(self, job_id: str, **updates: Any) -> dict[str, Any] | None:
        lease = getattr(self._lease_local, "claim", None)
        if isinstance(lease, dict) and lease.get("job_id") == job_id:
            return self.store.update_owned(
                job_id,
                owner=str(lease["owner"]),
                fence=int(lease["fence"]),
                **self.sanitize(updates),
            )
        return self.store.update(job_id, **self.sanitize(updates))

    def append_log(self, job_id: str, message: str) -> dict[str, Any] | None:
        entry = f"{self._format_datetime()} {str(message).strip()}"
        lease = getattr(self._lease_local, "claim", None)
        if isinstance(lease, dict) and lease.get("job_id") == job_id:
            current = self.store.get(job_id)
            if not current:
                return None
            logs = list(current.get("logs") or [])
            logs.append(entry)
            return self.store.update_owned(
                job_id,
                owner=str(lease["owner"]),
                fence=int(lease["fence"]),
                logs=logs,
            )
        return self.store.append_log(job_id, entry)

    def get(self, job_id: str) -> dict[str, Any] | None:
        return self.sanitize(self.store.get(job_id, scope_id=self._scope_id()))

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.sanitize(self.store.list_recent(limit=limit, scope_id=self._scope_id()))

    def list_recent_summaries(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.sanitize(self.store.list_recent_summaries(
            limit=limit, scope_id=self._scope_id(),
        ))

    def snapshot(self, job_id: str | None = None, limit: int = 20) -> Any:
        if job_id:
            return self.get(job_id)
        return self.list_recent(limit=limit)

    def mark_interrupted_jobs(self, reason: str = '后台进程已重启，任务已中断') -> int:
        interrupted = 0
        finished_at = self._now()
        for job in self.store.list_by_status(('queued', 'running'), limit=200, scope_id=None):
            logs = list(job.get('logs') or [])
            logs.append(f"{self._format_datetime()} {reason}")
            updated = self.update(
                job['id'],
                status='failed',
                finished_at=finished_at,
                logs=logs,
                error=reason,
            )
            if updated:
                interrupted += 1
        return interrupted

    def start(self, job_type: str, params: dict[str, Any], worker: JobWorker) -> dict[str, Any]:
        job = self.create(job_type, params)

        self._launch_worker(job, params, worker)
        return job

    def start_idempotent(self, job_type: str, params: dict[str, Any], worker: JobWorker,
                         *, key_name: str, key_value: str) -> tuple[dict[str, Any], bool]:
        """Atomically reuse a persisted job or launch exactly one new worker."""
        candidate = self.sanitize(self._new_job(job_type, params))
        job, created = self.store.create_or_get_idempotent(
            candidate, key_name=key_name, key_value=key_value,
        )
        if created or self._job_can_be_reclaimed(job):
            self._launch_worker(job, params, worker)
        return job, created

    def start_active_idempotent(self, job_type: str, params: dict[str, Any],
                                worker: JobWorker) -> tuple[dict[str, Any], bool]:
        """Start one worker for equivalent inputs while an earlier run is active."""
        stable_params = self.sanitize(params)
        # This timestamp is intentionally retained in the persisted job contract,
        # but it is server receipt metadata, so two identical submissions across
        # seconds must still resolve to the same active run.
        if isinstance(stable_params, dict):
            stable_params = dict(stable_params)
            stable_params.pop("candidate_query_received_at", None)
        canonical = json.dumps(
            {"type": str(job_type), "params": stable_params},
            sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str,
        )
        request_key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        persisted_params = dict(params)
        persisted_params["_active_request_key"] = request_key
        candidate = self.sanitize(self._new_job(job_type, persisted_params))
        job, created = self.store.create_or_get_active(
            candidate, key_name="_active_request_key", key_value=request_key,
        )
        if created:
            self._launch_worker(job, params, worker)
        return job, created

    @staticmethod
    def _job_can_be_reclaimed(job: dict[str, Any]) -> bool:
        status = str(job.get("status") or "")
        if status == "queued":
            return True
        if status != "running":
            return False
        lease_until = job.get("lease_until")
        if not isinstance(lease_until, str) or not lease_until.strip():
            return False
        try:
            expiry = datetime.datetime.fromisoformat(lease_until.replace("Z", "+00:00"))
        except ValueError:
            return False
        if expiry.tzinfo is None:
            return False
        return expiry <= datetime.datetime.now(datetime.timezone.utc)

    def _launch_worker(self, job: dict[str, Any], params: dict[str, Any],
                       worker: JobWorker) -> None:

        owner = uuid.uuid4().hex
        lease_seconds = self._lease_seconds()
        claimed = self.store.claim(
            job["id"], owner=owner,
            lease_seconds=lease_seconds,
            scope_id=job.get("scope_id") or self._scope_id(),
        )
        if not claimed:
            return
        claim = {
            "job_id": claimed["id"],
            "owner": owner,
            "fence": claimed["fence"],
        }
        stop_heartbeat = threading.Event()
        heartbeat_interval = max(1, min(60, lease_seconds // 3))

        def heartbeat() -> None:
            while not stop_heartbeat.wait(heartbeat_interval):
                if not self.store.renew(
                    claimed["id"], owner=owner, fence=int(claimed["fence"]),
                    lease_seconds=lease_seconds,
                ):
                    return

        # Python threads do not inherit ContextVars. Keep every async result and
        # DB write inside the account that launched the job.
        user_id = current_user_id()

        def run() -> None:
            with user_scope(user_id):
                self._lease_local.claim = claim
                try:
                    worker(job['id'], params)
                finally:
                    stop_heartbeat.set()
                    self._lease_local.claim = None

        threading.Thread(target=heartbeat, daemon=True).start()
        thread = threading.Thread(
            target=run,
            daemon=True,
        )
        thread.start()
