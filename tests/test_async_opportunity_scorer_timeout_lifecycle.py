"""Offline regressions for timed-out scorer worker ownership and late results."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
import threading
from types import SimpleNamespace

from analysis.async_opportunity_scorer import AsyncOpportunityScorer


def test_score_batch_reports_each_completed_stock():
    scorer = AsyncOpportunityScorer.__new__(AsyncOpportunityScorer)
    scorer._error_lock = threading.Lock()
    scorer._scoring_error_details = {}
    scorer.filter = SimpleNamespace(set_strategy=lambda _strategy: None)
    progress = []
    scorer.progress_callback = progress.append

    async def empty_score(_code, _market_data):
        return None

    scorer._score_stock_with_timeout = empty_score
    asyncio.run(scorer.score_batch_stocks(["600460", "600699"], show_progress=False))

    assert [(item["processed_stock_count"], item["last_code"]) for item in progress] == [
        (1, "600460"), (2, "600699"),
    ]
    assert all(item["total_stock_count"] == 2 for item in progress)


def _scorer(run_id, worker, timeout=0.04):
    scorer = AsyncOpportunityScorer.__new__(AsyncOpportunityScorer)
    scorer.max_concurrent = 1
    scorer.timeout_per_stock = timeout
    scorer.use_v4_1 = False
    scorer.allow_market_fetch = False
    scorer.scoring_run_id = run_id
    scorer.semaphore = asyncio.Semaphore(1)
    scorer._worker_slots = threading.BoundedSemaphore(1)
    scorer._slot_wait_timeout = 0.02
    scorer._error_lock = threading.Lock()
    scorer._scoring_error_details = {}
    scorer._worker_counter = 0
    scorer._worker_counter_lock = threading.Lock()
    scorer.collected_data = {}
    scorer.executor = ThreadPoolExecutor(max_workers=1)
    scorer._score_base_sync = worker
    return scorer


def test_timeout_keeps_real_worker_capacity_and_next_batch_runs_after_release(caplog):
    started = threading.Event()
    release = threading.Event()

    def slow_worker(_code):
        started.set()
        assert release.wait(3)
        return {"total_score": 91}

    first = _scorer("batch-timeout", slow_worker)
    caplog.set_level(logging.INFO, logger="analysis.async_opportunity_scorer")
    try:
        async def first_batch():
            assert await first._score_stock_with_timeout("600460") is None
            assert started.is_set()
            # The waiter timeout does not release the slot while its thread
            # still runs, so a second item is rejected instead of piling up.
            assert await first._score_stock_with_timeout("600699") is None

        asyncio.run(first_batch())
        timeout_detail = first.get_scoring_error_details(["600460"])[0]
        assert timeout_detail["error_type"] == "TimeoutError"
        stack = timeout_detail["worker_diagnostics"]["worker_stack_at_timeout"]
        assert any(frame["function"] == "slow_worker" for frame in stack)
        assert first.get_scoring_error_details(["600699"])[0]["error_type"] == "WorkerCapacityExceeded"
        assert "worker_running=True" in caplog.text
    finally:
        release.set()
        first.executor.shutdown(wait=True)

    # The old result (91) is never consumed after the waiter timed out; its
    # error remains the terminal result even after the worker really exits.
    assert first.get_scoring_error_details(["600460"])[0]["error_type"] == "TimeoutError"
    assert "late_result_discarded=True" in caplog.text
    assert first._worker_slots.acquire(blocking=False)
    first._worker_slots.release()

    second = _scorer("next-batch", lambda _code: {"total_score": 61}, timeout=1)
    try:
        assert asyncio.run(second._score_stock_with_timeout("000001")) == {"total_score": 61}
        assert second.get_scoring_error_details(["000001"]) == []
    finally:
        second.shutdown()
