from __future__ import annotations

import pandas as pd

from analysis.opportunity_scorer import OpportunityScorer
import data_store.market_data_service as market_data_service


def test_liquidity_score_preserves_daily_bar_and_adapter_lineage(monkeypatch):
    dates = pd.bdate_range("2026-11-09", periods=20)
    by_date = {d.strftime("%Y-%m-%d"): 2.5 for d in dates}
    monkeypatch.setattr(
        market_data_service,
        "get_historical_turnover_rate",
        lambda code, start, end, allow_fetch=False, required_dates=None: {
            "status": "ready",
            "code": code,
            "source": "baostock",
            "unit": "pct",
            "as_of": dates[-1].strftime("%Y-%m-%d"),
            "by_date": by_date,
        },
    )
    frame = pd.DataFrame({
        "timestamps": dates,
        "open": [24.0] * 20,
        "high": [25.0] * 20,
        "low": [23.5] * 20,
        "close": [24.2] * 20,
        "volume": [1_000_000.0] * 20,
        "amount": [2.4e8] * 20,
    })

    score, details = OpportunityScorer.__new__(OpportunityScorer)._score_liquidity(
        "600460", frame, {}
    )

    assert score is not None
    assert details["data_status"] == "available"
    assert details["amount_source"] == "input_daily_bars"
    assert details["turnover_source"] == "baostock"
    assert details["data_sources"] == {
        "amount": "input_daily_bars",
        "turnover_rate": "baostock",
    }
    assert details["data_source"] == "input_daily_bars / baostock"
    assert details["amount_data_as_of"] == dates[-1].strftime("%Y-%m-%d 00:00:00")
    assert details["turnover_data_as_of"] == dates[-1].strftime("%Y-%m-%d")
    assert details["circulation_market_cap"] is None


def test_liquidity_score_reads_amount_source_from_market_data_contract(monkeypatch):
    dates = pd.bdate_range("2026-11-09", periods=20)
    by_date = {d.strftime("%Y-%m-%d"): 2.5 for d in dates}
    monkeypatch.setattr(
        market_data_service,
        "get_historical_turnover_rate",
        lambda code, start, end, allow_fetch=False, required_dates=None: {
            "status": "ready", "code": code, "source": "baostock", "unit": "pct",
            "as_of": dates[-1].strftime("%Y-%m-%d"), "by_date": by_date,
        },
    )
    frame = pd.DataFrame({
        "timestamps": dates, "open": [24.0] * 20, "high": [25.0] * 20,
        "low": [23.5] * 20, "close": [24.2] * 20,
        "volume": [1_000_000.0] * 20, "amount": [2.4e8] * 20,
    })
    frame.attrs["market_data"] = {
        "source": "tencent",
        "adjustment_contract": {
            "parameters": {"amount_source": "sohu_daily_raw"},
        },
    }

    _, details = OpportunityScorer.__new__(OpportunityScorer)._score_liquidity(
        "600460", frame, {}
    )

    assert details["amount_source"] == "sohu_daily_raw"
    assert details["turnover_source"] == "baostock"
    assert details["data_source"] == "sohu_daily_raw / baostock"


def test_liquidity_partial_keeps_verified_amount_but_not_composite_score(monkeypatch):
    dates = pd.bdate_range("2026-11-09", periods=20)
    by_date = {
        d.strftime("%Y-%m-%d"): 2.5
        for d in dates[1:]
    }
    monkeypatch.setattr(
        market_data_service,
        "get_historical_turnover_rate",
        lambda code, start, end, allow_fetch=False, required_dates=None: {
            "status": "partial",
            "code": code,
            "source": "baostock",
            "unit": "pct",
            "as_of": dates[-1].strftime("%Y-%m-%d"),
            "by_date": by_date,
        },
    )
    frame = pd.DataFrame({
        "timestamps": dates,
        "open": [24.0] * 20,
        "high": [25.0] * 20,
        "low": [23.5] * 20,
        "close": [24.2] * 20,
        "volume": [1_000_000.0] * 20,
        "amount": [2.4e8] * 20,
    })

    score, details = OpportunityScorer.__new__(OpportunityScorer)._score_liquidity(
        "600460", frame, {}
    )

    assert score is None
    assert details["data_status"] == "partial"
    assert details["avg_amount_20d_wan"] == 24000.0
    assert details["avg_turnover_20d"] is None
    assert details["missing_inputs"] == ["20日换手率"]
