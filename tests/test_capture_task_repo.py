from __future__ import annotations

import datetime as dt

import pytest

from data_store.capture_task_repo import CaptureTaskRepository


UTC = dt.timezone.utc


def _time(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value).replace(tzinfo=UTC)


def _repo(tmp_path):
    return CaptureTaskRepository(tmp_path / "capture.sqlite")


def _run(repo, *, key="run:2026-10-24:v1", pool=None):
    return repo.get_or_create_active_run(
        idempotency_key=key,
        trade_date="2026-10-24",
        pool=pool or [{"code": "600000", "name": "浦发银行"}],
        seed=42,
        selection_version="fixture-v1",
        selection_metadata={"requested_count": 1},
        now=_time("2026-10-24T01:00:00+00:00"),
    )


def test_active_run_restores_original_frozen_pool_and_terminal_requires_new_key(tmp_path):
    repo = _repo(tmp_path)
    first, created = _run(repo)
    assert created is True
    assert first["run_id"]
    assert first["pool"] == [{"code": "600000", "name": "浦发银行"}]
    assert first["pool_sha256"]

    resumed, created = _run(repo, pool=[{"code": "000001", "name": "平安银行"}])
    assert created is False
    assert resumed["run_id"] == first["run_id"]
    assert resumed["pool"] == first["pool"]
    assert resumed["pool_sha256"] == first["pool_sha256"]

    assert repo.set_run_status(first["run_id"], "finished", now=_time("2026-10-24T08:00:00+00:00"))
    with pytest.raises(ValueError, match="explicit new run key"):
        _run(repo)
    second, created = _run(repo, key="run:2026-10-24:v1:new:2")
    assert created is True
    assert second["run_id"] != first["run_id"]


def test_duplicate_ensure_tasks_are_idempotent(tmp_path):
    repo = _repo(tmp_path)
    run, _ = _run(repo)
    task = {
        "instrument_id": "600000",
        "frequency": "5m",
        "slot_end": "2026-10-24T09:35:00+08:00",
        "due_at": "2026-10-24T09:35:10+08:00",
        "deadline_at": "2026-10-24T09:37:00+08:00",
    }
    assert repo.ensure_tasks(run["run_id"], [task]) == 1
    assert repo.ensure_tasks(run["run_id"], [task, task]) == 0
    rows = repo.list_run_tasks(run["run_id"])
    assert len(rows) == 1
    assert rows[0]["status"] == "scheduled"


def test_expired_lease_fences_stale_worker_and_new_owner_can_complete(tmp_path):
    repo = _repo(tmp_path)
    run, _ = _run(repo)
    task = {
        "instrument_id": "600000",
        "frequency": "5m",
        "slot_end": "2026-10-24T09:35:00+08:00",
        "due_at": "2026-10-24T09:35:10+08:00",
        "deadline_at": "2026-10-24T10:00:00+08:00",
    }
    repo.ensure_tasks(run["run_id"], [task])
    initial = repo.claim_due_tasks(
        run["run_id"], "worker-a", now=_time("2026-10-24T01:36:00+00:00"), lease_seconds=30,
    )[0]
    assert initial["fencing_token"] == 1
    assert repo.transition(initial["task_id"], "worker-a", 1, "fetched", now=_time("2026-10-24T01:36:10+00:00"))

    reclaimed = repo.claim_due_tasks(
        run["run_id"], "worker-b", now=_time("2026-10-24T01:36:31+00:00"), lease_seconds=60,
    )[0]
    assert reclaimed["task_id"] == initial["task_id"]
    assert reclaimed["fencing_token"] == 2
    assert reclaimed["status"] == "leased"

    assert repo.lease_is_current(reclaimed["task_id"], "worker-b", 2, now=_time("2026-10-24T01:36:32+00:00"))
    assert not repo.lease_is_current(initial["task_id"], "worker-a", 1, now=_time("2026-10-24T01:36:32+00:00"))
    assert not repo.transition(initial["task_id"], "worker-a", 1, "validated", now=_time("2026-10-24T01:36:32+00:00"))
    assert not repo.renew_lease(initial["task_id"], "worker-a", 1, now=_time("2026-10-24T01:36:32+00:00"))

    assert repo.transition(reclaimed["task_id"], "worker-b", 2, "fetched", now=_time("2026-10-24T01:36:33+00:00"))
    assert repo.transition(reclaimed["task_id"], "worker-b", 2, "validated", now=_time("2026-10-24T01:36:34+00:00"))
    assert repo.transition(reclaimed["task_id"], "worker-b", 2, "persisted", result_ref="fixture-result", now=_time("2026-10-24T01:36:35+00:00"))
    assert repo.transition(reclaimed["task_id"], "worker-b", 2, "completed", now=_time("2026-10-24T01:36:36+00:00"))
    assert repo.list_run_tasks(run["run_id"])[0]["status"] == "completed"


def test_expired_unclaimed_task_is_retained_as_deadline_expired(tmp_path):
    repo = _repo(tmp_path)
    run, _ = _run(repo)
    repo.ensure_tasks(run["run_id"], [{
        "instrument_id": "600000", "frequency": "5m",
        "slot_end": "2026-10-24T09:35:00+08:00",
        "due_at": "2026-10-24T09:35:10+08:00",
        "deadline_at": "2026-10-24T09:37:00+08:00",
    }])
    assert repo.claim_due_tasks(run["run_id"], "worker", now=_time("2026-10-24T01:38:00+00:00")) == []
    row = repo.list_run_tasks(run["run_id"])[0]
    assert row["status"] == "deadline_expired"
    assert row["error_class"] == "deadline"



def test_overdue_unexpired_lease_is_fenced_and_late_commit_has_no_side_effect(tmp_path):
    repo = _repo(tmp_path)
    run, _ = _run(repo)
    repo.ensure_tasks(run["run_id"], [{
        "instrument_id": "600000", "frequency": "5m",
        "slot_end": "2026-10-24T09:35:00+08:00",
        "due_at": "2026-10-24T09:35:10+08:00",
        "deadline_at": "2026-10-24T09:37:00+08:00",
    }])
    task = repo.claim_due_tasks(
        run["run_id"], "worker-a", now=_time("2026-10-24T01:35:11+00:00"), lease_seconds=300,
    )[0]
    assert task["lease_expires_at"] > task["deadline_at"]
    assert repo.transition(task["task_id"], "worker-a", 1, "fetched", now=_time("2026-10-24T01:35:12+00:00"))
    assert repo.transition(task["task_id"], "worker-a", 1, "validated", now=_time("2026-10-24T01:35:13+00:00"))

    deadline_now = _time("2026-10-24T01:37:01+00:00")
    assert repo.expire_overdue_tasks(run["run_id"], now=deadline_now, clock=lambda: deadline_now) == 1
    expired = repo.list_run_tasks(run["run_id"])[0]
    assert expired["status"] == "deadline_expired"
    assert expired["error_class"] == "deadline_expired"
    assert expired["fencing_token"] == 1
    assert expired["lease_owner"] is None
    assert expired["lease_expires_at"] is None
    assert expired["last_error"]

    callback_effects = []
    late = repo.commit_capture_result(
        task["task_id"], "worker-a", 1,
        lambda _conn: callback_effects.append("must-not-run") or {"saved": True},
        clock=lambda: deadline_now,
    )
    assert late["committed"] is False
    assert callback_effects == []
    after = repo.list_run_tasks(run["run_id"])[0]
    assert after["status"] == "deadline_expired"
    assert after["result_ref"] is None


def test_deadline_expiry_preserves_completed_and_not_yet_expired_reclaimed_tasks(tmp_path):
    repo = _repo(tmp_path)
    run, _ = _run(repo)
    repo.ensure_tasks(run["run_id"], [
        {
            "instrument_id": "600000", "frequency": "5m",
            "slot_end": "2026-10-24T09:35:00+08:00",
            "due_at": "2026-10-24T09:35:10+08:00",
            "deadline_at": "2026-10-24T09:37:00+08:00",
        },
        {
            "instrument_id": "600001", "frequency": "5m",
            "slot_end": "2026-10-24T09:40:00+08:00",
            "due_at": "2026-10-24T09:40:10+08:00",
            "deadline_at": "2026-10-24T09:42:00+08:00",
        },
    ])
    first_claim = repo.claim_due_tasks(
        run["run_id"], "worker-a", now=_time("2026-10-24T01:35:11+00:00"), lease_seconds=300,
    )
    completed = first_claim[0]
    assert repo.transition(completed["task_id"], "worker-a", 1, "fetched", now=_time("2026-10-24T01:35:12+00:00"))
    assert repo.transition(completed["task_id"], "worker-a", 1, "validated", now=_time("2026-10-24T01:35:13+00:00"))
    assert repo.transition(completed["task_id"], "worker-a", 1, "persisted", result_ref="saved-receipt", now=_time("2026-10-24T01:35:14+00:00"))
    assert repo.transition(completed["task_id"], "worker-a", 1, "completed", now=_time("2026-10-24T01:35:15+00:00"))

    initial = repo.claim_due_tasks(
        run["run_id"], "worker-b", now=_time("2026-10-24T01:40:11+00:00"), lease_seconds=5,
    )[0]
    reclaimed = repo.claim_due_tasks(
        run["run_id"], "worker-c", now=_time("2026-10-24T01:40:17+00:00"), lease_seconds=300,
    )[0]
    assert reclaimed["task_id"] == initial["task_id"]
    assert reclaimed["fencing_token"] == 2

    sweep_now = _time("2026-10-24T01:41:00+00:00")
    assert repo.expire_overdue_tasks(run["run_id"], now=sweep_now, clock=lambda: sweep_now) == 0
    rows = {row["instrument_id"]: row for row in repo.list_run_tasks(run["run_id"])}
    assert rows["600000"]["status"] == "completed"
    assert rows["600000"]["result_ref"] == "saved-receipt"
    assert rows["600001"]["status"] == "leased"
    assert rows["600001"]["lease_owner"] == "worker-c"
    assert rows["600001"]["fencing_token"] == 2
    assert rows["600001"]["deadline_at"] > sweep_now.isoformat()
