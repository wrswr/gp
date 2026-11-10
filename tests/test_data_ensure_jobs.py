from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

import pytest

from webui.services.data_ensure_jobs import DataEnsureRequestError, submit_data_ensure
from webui.services.job_store import JobStore


class FakeJobs:
    def __init__(self, *, run_inline=True):
        self.jobs = {}
        self.run_inline = run_inline
        self.started = 0
        self.updates = []

    @staticmethod
    def _now():
        return "2026-10-25T10:00:00+08:00"

    def list_recent(self, limit=20):
        return list(self.jobs.values())[-limit:]

    def get(self, job_id):
        return self.jobs.get(job_id)

    def start(self, job_type, params, worker):
        self.started += 1
        job = {"id": f"job{self.started}", "type": job_type, "status": "queued", "params": params,
               "logs": [], "result": None, "error": None}
        self.jobs[job["id"]] = job
        if self.run_inline:
            worker(job["id"], params)
        return self.jobs[job["id"]]

    def update(self, job_id, **updates):
        self.updates.append((job_id, dict(updates)))
        self.jobs[job_id].update(updates)
        return self.jobs[job_id]

    def append_log(self, job_id, message):
        self.jobs[job_id]["logs"].append(message)
        return self.jobs[job_id]


def _payload(**changes):
    return {
        "dataset": "ohlcv", "instrument": "000001", "start": "20261020", "end": "2026-10-25",
        "frequency": "1d", "purpose": "historical_research", "idempotency_key": "ensure-test-001",
        **changes,
    }


def test_data_ensure_daily_job_persists_coverage_summary_without_returning_analysis():
    jobs = FakeJobs()
    calls = []

    def ensure(code, start, end, *, purpose):
        calls.append((code, start, end, purpose))
        return [1, 2, 3], {"coverage": {"coverage_complete": True}, "coverage_status": "complete",
                            "source": "test_source", "received_at": "2026-10-25T09:59:00+08:00",
                            "fill_status": "gaps_filled", "unresolved_ranges": [],
                            "sources": ["test_source"], "fetched_ranges": [["2026-10-20", "2026-10-25"]],
                            "permission_state": "allowed", "calendar_coverage_known": True}

    submitted, status = submit_data_ensure(jobs, _payload(), ensure_fn=ensure)
    job = jobs.get(submitted["job"]["id"])
    assert status == 202
    assert submitted["reused"] is False
    assert calls == [("000001", "2026-10-20", "2026-10-25", "historical_research")]
    assert job["status"] == "completed"
    assert job["result"]["availability"] == "available"
    assert job["result"]["row_count"] == 3
    assert job["result"]["sources"] == ["test_source"]
    assert job["result"]["fetched_ranges"] == [["2026-10-20", "2026-10-25"]]
    assert job["progress"] == {"phase": "complete", "state": "available"}
    assert any(
        update.get("progress") == {"phase": "checking_coverage_and_fetching", "state": "running"}
        for _, update in jobs.updates
    )
    assert "analysis" not in job["result"]


def test_data_ensure_idempotency_reuses_same_request_and_rejects_key_reuse():
    jobs = FakeJobs(run_inline=False)
    first, _ = submit_data_ensure(jobs, _payload(), ensure_fn=lambda *a, **k: ([], {}))
    second, _ = submit_data_ensure(jobs, _payload(), ensure_fn=lambda *a, **k: ([], {}))
    assert jobs.started == 1
    assert first["job"]["id"] == second["job"]["id"]
    assert second["reused"] is True

    with pytest.raises(DataEnsureRequestError) as error:
        submit_data_ensure(jobs, _payload(end="2026-10-24"), ensure_fn=lambda *a, **k: ([], {}))
    assert error.value.code == "idempotency_conflict"
    assert jobs.started == 1


def test_job_store_idempotent_create_is_atomic_across_instances(tmp_path):
    db_path = Path(tmp_path) / "jobs.sqlite3"
    stores = [JobStore(db_path) for _ in range(2)]
    barrier = threading.Barrier(2)
    def create(store, job_id):
        barrier.wait(timeout=2)
        params = {**_payload(idempotency_key="cross-proc-key-001"), "request_sha256": "same-request"}
        job = {"id": job_id, "type": "data_ensure", "params": params}
        return store.create_or_get_idempotent(
            job, key_name="idempotency_key", key_value="cross-proc-key-001",
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda args: create(*args), zip(stores, ("job-a", "job-b"))))

    assert sorted(created for _, created in results) == [False, True]
    assert results[0][0]["id"] == results[1][0]["id"]


def test_data_ensure_rejects_minute_request_without_creating_job():
    jobs = FakeJobs()
    with pytest.raises(DataEnsureRequestError) as error:
        submit_data_ensure(jobs, _payload(frequency="5m"), ensure_fn=lambda *a, **k: ([], {}))
    assert error.value.code == "provider_capability_unavailable"
    assert jobs.started == 0


def test_data_ensure_rights_block_is_structured_and_does_not_leak_provider_error():
    class SourceRightsBlocked(PermissionError):
        pass

    jobs = FakeJobs()
    def ensure(*args, **kwargs):
        raise SourceRightsBlocked("license secret https://provider.invalid/token=secret")

    submitted, _ = submit_data_ensure(jobs, _payload(), ensure_fn=ensure)
    job = jobs.get(submitted["job"]["id"])
    assert job["status"] == "failed"
    assert job["result"]["availability"] == "blocked"
    assert job["result"]["reason_code"] == "source_rights_blocked"
    assert job["progress"] == {"phase": "complete", "state": "blocked"}
    assert "secret" not in str(job["result"])


@pytest.mark.parametrize("payload", [
    _payload(instrument="1"), _payload(idempotency_key="x"), _payload(purpose=""),
    _payload(start="2026-10-26", end="2026-10-25"),
])
def test_data_ensure_validates_request_before_creating_job(payload):
    jobs = FakeJobs()
    with pytest.raises(DataEnsureRequestError):
        submit_data_ensure(jobs, payload, ensure_fn=lambda *a, **k: ([], {}))
    assert jobs.started == 0
