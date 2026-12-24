"""A batch scoring cutoff excludes observations received after the freeze point."""

import asyncio
from datetime import datetime

import pandas as pd

from analysis import batch_processor
from analysis import opportunity_scorer as scorer_module
from data_store import connection, data_coverage_repo, daily_market_data_service as service
from tests.test_daily_market_data_service import local


def test_batch_processor_captures_one_cutoff_after_collection(monkeypatch):
    captured = {}

    class FakeScorer:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.collected_data = {}
            self.progress_callback = kwargs.get("progress_callback")

        async def score_batch_stocks(self, *_args, **_kwargs):
            if self.progress_callback:
                self.progress_callback({
                    "phase": "scoring", "processed_stock_count": 1,
                    "total_stock_count": 1, "last_code": "600460",
                })
            return {}, {}, []

        def get_scoring_error_details(self, _codes):
            return []

        def shutdown(self):
            pass

    async def collect_empty(self, _codes, _data_types):
        return {}, []

    monkeypatch.setattr(batch_processor, "AsyncOpportunityScorer", FakeScorer)
    monkeypatch.setattr(
        "webui.services.capture_kline_service._expected_latest_eod_session",
        lambda _cutoff: "2026-11-12",
    )
    processor = batch_processor.BatchProcessor(
        max_concurrent=1,
        allow_market_fetch=False,
        scoring_run_id="freeze-test",
    )
    progress_messages = []
    processor.set_progress_callback(progress_messages.append)
    monkeypatch.setattr(processor, "_collect_data_phase", collect_empty.__get__(processor))

    asyncio.run(processor.process_batch(["600460"], data_types=["comprehensive"]))

    cutoff = captured["market_observation_cutoff_at"]
    parsed = datetime.fromisoformat(cutoff)
    assert parsed.tzinfo is not None
    assert captured["allow_market_fetch"] is False
    assert captured["scoring_run_id"] == "freeze-test"
    assert "自选评分进度：1/1 · 600460" in progress_messages


def test_expansion_processor_reuses_parent_batch_cutoff_and_trade_date(monkeypatch):
    captured = {}

    class FakeScorer:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.collected_data = {}

        async def score_batch_stocks(self, *_args, **_kwargs):
            return {}, {}, []

        def get_scoring_error_details(self, _codes):
            return []

        def shutdown(self):
            pass

    async def collect_empty(self, _codes, _data_types):
        return {}, []

    monkeypatch.setattr(batch_processor, "AsyncOpportunityScorer", FakeScorer)
    cutoff = "2026-11-12T09:00:00+00:00"
    processor = batch_processor.BatchProcessor(
        max_concurrent=1,
        allow_market_fetch=False,
        scoring_run_id="freeze-expansion-2",
        market_observation_cutoff_at=cutoff,
        market_observation_trade_date="2026-11-12",
    )
    monkeypatch.setattr(processor, "_collect_data_phase", collect_empty.__get__(processor))

    asyncio.run(processor.process_batch(["600460"], data_types=["comprehensive"]))

    assert captured["market_observation_cutoff_at"] == cutoff
    assert captured["market_observation_trade_date"] == "2026-11-12"


def test_current_review_frozen_read_uses_only_pre_cutoff_qfq_observation(local):
    connection.get_conn().executemany(
        "INSERT INTO trade_calendar(cal_date,is_open) VALUES(?,1)",
        [(f"202611{day}",) for day in ("09", "10", "11", "12")],
    )
    contract = {
        "provider": "baostock",
        "adjustment_mode": "qfq",
        "basis_reference_status": "known",
        "basis_reference": "front_adjusted_as_of_2026-11-12",
        "parameters": {
            "adjustment_anchor_date": "2026-11-12",
            "included_completed_session": "2026-11-12",
            "verification": "baostock-qfq-reconciled-v1",
            "adjustflag": "2",
            "frequency": "1d",
        },
    }

    def bars(close):
        return pd.DataFrame([
            {
                "timestamps": f"2026-11-{day} 00:00:00",
                "open": close,
                "high": close + 1,
                "low": close - 1,
                "close": close,
                "volume": 100,
                "amount": 1000,
            }
            for day in ("09", "10", "11", "12")
        ])

    data_coverage_repo.record_observation_only(
        code="600460",
        frequency="1d",
        source="baostock",
        adjustment_contract=contract,
        requested_start="20261109",
        requested_end="20261112",
        received_at="2026-11-12T08:00:00Z",
        frame=bars(10.0),
    )
    data_coverage_repo.record_observation_only(
        code="600460",
        frequency="1d",
        source="baostock",
        adjustment_contract=contract,
        requested_start="20261109",
        requested_end="20261112",
        received_at="2026-11-12T10:00:00Z",
        frame=bars(20.0),
    )

    frame, metadata = service.get_daily(
        "600460",
        "20261109",
        "20261112",
        purpose="current_review",
        allow_fetch=False,
        required_adjustment_mode="qfq",
        observation_cutoff_at="2026-11-12T09:00:00+00:00",
    )

    assert frame["close"].tolist() == [10.0] * 4
    assert metadata["source"] == "baostock"
    assert metadata["adjustment_contract"]["basis_reference"] == "front_adjusted_as_of_2026-11-12"
    assert metadata["observation_cutoff_at"] == "2026-11-12T09:00:00+00:00"
    assert metadata["online_observed"] is False


def test_opportunity_scorer_passes_batch_cutoff_to_local_qfq_reader(monkeypatch):
    scorer = scorer_module.OpportunityScorer()
    monkeypatch.setattr(scorer, "_latest_completed_review_day_key", lambda: "20261112")
    dates = pd.bdate_range(end="2026-11-12", periods=60)
    closes = [10.0 + index / 100 for index in range(len(dates))]
    frame = pd.DataFrame({
        "timestamps": dates,
        "open": closes,
        "high": [value + 0.1 for value in closes],
        "low": [value - 0.1 for value in closes],
        "close": closes,
        "volume": [1000.0] * len(dates),
        "amount": [10000.0] * len(dates),
    })
    captured = {}

    def fake_get_daily(*_args, **kwargs):
        captured.update(kwargs)
        return frame.copy(), {
            "adjustment_contract": {
                "source": "baostock",
                "adjustment_mode": "qfq",
                "basis_reference_status": "known",
                "basis_reference": "front_adjusted_as_of_2026-11-12",
            },
            "data_as_of": "2026-11-12",
            "data_stale": False,
            "coverage_status": "complete",
            "observation_cutoff_at": kwargs.get("observation_cutoff_at"),
        }

    monkeypatch.setattr(scorer_module, "get_daily", fake_get_daily)
    cutoff = "2026-11-12T09:00:00+00:00"
    result = scorer._fetch_historical_data(
        "600460", allow_fetch=False, observation_cutoff_at=cutoff,
        observation_trade_date="2026-11-12",
    )

    assert result is not None and len(result) == 60
    assert captured["allow_fetch"] is False
    assert captured["required_adjustment_mode"] == "qfq"
    assert captured["observation_cutoff_at"] == cutoff
