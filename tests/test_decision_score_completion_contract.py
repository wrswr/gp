"""Completion-state contract for the 002617 scoring early exit."""

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest


@pytest.fixture
def scoring_modules(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    monkeypatch.setenv("KRONOS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KRONOS_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    sys.modules.pop("analysis.opportunity_scorer", None)
    sys.modules.pop("analysis.batch_processor", None)
    scorer_module = importlib.import_module("analysis.opportunity_scorer")
    batch_module = importlib.import_module("analysis.batch_processor")
    yield scorer_module, batch_module
    sys.modules.pop("analysis.opportunity_scorer", None)
    sys.modules.pop("analysis.batch_processor", None)


def _build_scorer(module, monkeypatch, *, buy_count, sell_count):
    scorer = module.OpportunityScorer.__new__(module.OpportunityScorer)
    scorer.RATING_THRESHOLDS = dict(module.OpportunityScorer.RATING_THRESHOLDS)
    scorer.DIMENSION_WEIGHTS = dict(module.OpportunityScorer.DIMENSION_WEIGHTS)
    scorer.DYNAMIC_WEIGHT_PROFILES = {"test": {"sentiment": 0.0}}
    scorer.EXCLUSION_RULES = dict(module.OpportunityScorer.EXCLUSION_RULES)
    scorer.advanced_analyzer = None

    scorer._calculate_price_changes = lambda historical_data, realtime_data=None: {}
    scorer._score_fundamental = lambda code, external_data=None: (
        0.0, {"market_cap_yi": 0, "financial_quality": {}}
    )
    scorer._score_liquidity = lambda code, historical_data, fundamental_data: (0.0, {})
    scorer._score_quantitative_models = lambda code, historical_data: (
        0.0,
        {"buy_count": buy_count, "sell_count": sell_count, "total_count": 8, "top_buy_models": []},
    )
    scorer._score_technical_analysis = lambda code, historical_data: (
        0.0, {"RSI": 50, "signals": [], "MA_status": "中性", "MACD_status": "中性"}
    )
    scorer._score_momentum = lambda code, historical_data: (
        0.0, {"position_pct": 0.5, "consecutive_up_days": 0, "chase_risk_score": 0}
    )
    scorer._score_volume_health = lambda code, historical_data: (
        0.0, {"volume_ratio": 1.0, "volume_health": "一般", "volume_price_patterns": {}}
    )
    scorer._score_investor_sentiment = lambda code, momentum_details: (0.0, {})
    scorer._score_sector_sentiment = lambda code: (0.0, {})
    scorer._score_events = lambda code, global_hot_news=None: (0.0, {})
    scorer._score_dragon_tiger = lambda code, sentiment_details: (0.0, {})
    scorer._check_low_position_start = lambda code, historical_data: (0.0, {})
    scorer._check_exclusion_rules = lambda result, historical_data, low_pos_bonus: []
    scorer._select_dynamic_weights = lambda result: (
        {key: 0.0 for key in (
            "quantitative", "technical", "position_timing", "momentum",
            "volume_health", "sentiment", "sector", "fundamental", "events",
            "dragon_tiger", "liquidity",
        )},
        "contract_zero",
    )
    scorer._compute_total_score_quant_buy_bonus = lambda *args: 0.0
    scorer._apply_headroom_bonus = lambda score, bonus: score + bonus
    scorer._clamp_score = lambda score: max(0.0, min(100.0, score))
    scorer._get_rating = lambda score: "C"
    scorer._get_recommendation = lambda rating: "完整评分为零"

    monkeypatch.setattr(module, "is_degraded_quant", lambda details: False)
    monkeypatch.setattr(module, "evaluate_shared_rules", lambda *args, **kwargs: [])
    factor_history = importlib.import_module("analysis.factor_history")
    monkeypatch.setattr(factor_history, "live_extra_factors", lambda code: {})
    return scorer


def test_historical_frame_normalizes_compact_integer_trading_dates(scoring_modules):
    scorer_module, _ = scoring_modules
    raw = pd.DataFrame({
        "trade_date": [20261023, 20261026, 20261340],
        "open": [10.0, 11.0, 12.0],
        "high": [10.5, 11.5, 12.5],
        "low": [9.5, 10.5, 11.5],
        "close": [10.2, 11.2, 12.2],
        "vol": [1000, 1200, 1400],
    })

    normalized = scorer_module.OpportunityScorer._normalize_historical_df(raw)

    assert normalized is not None
    assert normalized["timestamps"].tolist() == [
        pd.Timestamp("2026-10-23"),
        pd.Timestamp("2026-10-26"),
    ]
    assert normalized["volume"].tolist() == [1000, 1200]


def test_002617_early_exit_and_complete_zero_score_are_distinguishable(
    scoring_modules, tmp_path, monkeypatch
):
    scorer_module, batch_module = scoring_modules
    # Exercise the actual current_review path with a complete, synthetic local
    # calendar and OHLCV store. The provider and W0 decision are test-only; the
    # production gate and coverage assessment remain in the call path.
    from data_store import calendar_repo, data_coverage_repo, ohlcv_fetch
    from data_store.source_rights_gate import RightsDecision

    now = pd.Timestamp.now(tz="Asia/Shanghai")
    start = now.normalize() - pd.Timedelta(days=752)
    calendar_dates = pd.date_range(start=start, end=now.normalize(), freq="D")
    calendar_repo.upsert([day.strftime("%Y%m%d") for day in calendar_dates], is_open=0)
    open_dates = [day for day in calendar_dates if day.weekday() < 5]
    calendar_repo.upsert([day.strftime("%Y%m%d") for day in open_dates], is_open=1)
    daily_rows = pd.DataFrame({
        "timestamps": [day.strftime("%Y-%m-%d 00:00:00") for day in open_dates],
        "open": [10.0] * len(open_dates), "high": [10.1] * len(open_dates),
        "low": [9.9] * len(open_dates), "close": [10.0] * len(open_dates),
        "volume": [1000.0] * len(open_dates), "amount": [10000.0] * len(open_dates),
    })
    sina_contract = {
        "provider": "sina_daily_kline", "adjustment_mode": "raw",
        "parameters": {"scale": "240", "adjustment": "unadjusted"},
        "basis_reference_status": "known", "basis_reference": "unadjusted",
    }
    data_coverage_repo.record_observation_and_merge(
        code="002617", frequency="1d", source="sina",
        adjustment_contract=sina_contract,
        requested_start=start.strftime("%Y%m%d"), requested_end=now.strftime("%Y%m%d"),
        received_at=now.isoformat(), frame=daily_rows,
    )

    approved_w0_checks = []

    def synthetic_w0_approval(*, source_id, dataset, frequency, purpose,
                              requested_source_contract_version=None, **_kwargs):
        allowed = (source_id, dataset, frequency, purpose) == (
            "sina", "ohlcv", "1d", "current_review",
        )
        if allowed:
            approved_w0_checks.append((source_id, dataset, frequency, purpose))
        return RightsDecision(
            allowed,
            "SOURCE_RIGHTS_APPROVED" if allowed else "SOURCE_RIGHTS_PENDING",
            source_id, dataset, frequency, purpose, now.isoformat(),
            "synthetic-test-only" if allowed else None,
        )

    monkeypatch.setattr(
        "data_store.source_rights_gate.check_source_rights", synthetic_w0_approval,
    )
    def local_sina_fetch(code, request_start, request_end, *, purpose, deadline_at=None):
        assert str(code).zfill(6) == "002617"
        assert purpose == "current_review"
        requested_start = pd.to_datetime(request_start, format="%Y%m%d")
        requested_end = pd.to_datetime(request_end, format="%Y%m%d")
        stamps = pd.to_datetime(daily_rows["timestamps"])
        return daily_rows.loc[(stamps >= requested_start) & (stamps <= requested_end)].copy()

    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_sina", local_sina_fetch)
    fixture_path = (
        Path(__file__).resolve().parents[3]
        / "fixtures"
        / "customer_api_002617"
        / "api_stock_analysis_suite_002617.json"
    )
    frozen = json.loads(fixture_path.read_text(encoding="utf-8"))
    code = frozen["stock"]["code"]
    assert code == "002617"

    # The frozen run records buy=1 / sell=7. Non-scoring collaborators stay local.
    early = _build_scorer(scorer_module, monkeypatch, buy_count=1, sell_count=7)
    assert early._allow_historical_data_override is False
    early_result = early.calculate_comprehensive_score(code)
    assert approved_w0_checks
    assert early_result["score_status"] == "incomplete"
    assert early_result["total_score"] is None
    assert early_result["rating"] is None
    assert early_result["stock_code"] == code
    assert early_result["scoring_logic_version"] == scorer_module.SCORING_LOGIC_VERSION
    assert early_result["skip_reason"] == "quant_buy_lt_sell"
    assert early_result["recommendation"] == "量化信号不佳(买入1/卖出7)，跳过"
    assert early_result["degraded"] is False
    assert early_result["exclusion_flags"] == []
    assert early_result["score_adjustments"] == []
    assert early_result["details"] == {
        "price_changes": {},
        "fundamental": {"market_cap_yi": 0, "financial_quality": {}},
        "liquidity": {},
        "quantitative": {
            "buy_count": 1,
            "sell_count": 7,
            "total_count": 8,
            "top_buy_models": [],
        },
    }
    assert early_result["scores"] == {
        "quantitative": 0.0,
        "technical": None,
        "momentum": None,
        "volume_health": None,
        "liquidity": 0.0,
        "sentiment": None,
        "sector": None,
        "fundamental": 0.0,
        "events": None,
        "dragon_tiger": None,
    }

    # With equal buy/sell counts the unchanged scoring path completes; all
    # stubbed dimensions sum to a genuine numeric zero and retain C rating.
    complete = _build_scorer(scorer_module, monkeypatch, buy_count=0, sell_count=0)
    complete_result = complete.calculate_comprehensive_score(code)
    assert len(approved_w0_checks) >= 2
    assert complete_result["score_status"] == "complete"
    assert complete_result["total_score"] == 0.0
    assert complete_result["rating"] == "C"
    assert complete_result["scores"] == {
        **early_result["scores"],
        "technical": 0.0,
        "momentum": 0.0,
        "volume_health": 0.0,
        "sentiment": 50.0,
        "sector": 0.0,
        "events": 0.0,
        "dragon_tiger": 0.0,
    }

    # Verify the batch/API row mapping preserves null versus genuine zero and
    # exposes the new status without changing existing score columns.
    from data_store import stock_related_news_repo
    from analysis import review_evidence

    monkeypatch.setattr(stock_related_news_repo, "latest_for_code", lambda stock_code: {})
    evidence = {
        "recommendation_eligible": True,
        "support_gap": 0,
        "valid_count": 5,
        "support_count": 5,
        "oppose_count": 0,
        "status": "sufficient",
        "gap": 0,
    }
    monkeypatch.setattr(review_evidence, "build_review_evidence", lambda *args, **kwargs: dict(evidence))
    processor = batch_module.BatchProcessor.__new__(batch_module.BatchProcessor)
    processor.stats = SimpleNamespace(to_dict=lambda: {"total_stocks": 1})

    def mapped_row(result):
        frame, _ = processor._aggregate_results(
            collected_data={code: {}},
            passed_stocks={code: dict(result)},
            failed_stocks={},
        )
        return frame.iloc[0]

    early_row = mapped_row(early_result)
    complete_row = mapped_row(complete_result)
    assert pd.isna(early_row["综合评分"])
    assert pd.isna(early_row["评级"])
    assert early_row["评分状态"] == "incomplete"
    assert complete_row["综合评分"] == 0.0
    assert complete_row["评级"] == "C"
    assert complete_row["评分状态"] == "complete"
    assert early_row["过滤状态"] == complete_row["过滤状态"] == "通过"
    assert early_row["量化"] == complete_row["量化"] == 0.0

    sidecar = scorer_module.write_signals_sidecar(
        [early_result, complete_result], tmp_path / "scores.md"
    )
    sidecar_rows = json.loads(sidecar.read_text(encoding="utf-8"))
    assert sidecar_rows[0]["total_score"] is None
    assert sidecar_rows[0]["score_status"] == "incomplete"
    assert sidecar_rows[1]["total_score"] == 0.0
    assert sidecar_rows[1]["score_status"] == "complete"


def test_review_payload_and_ui_keep_incomplete_distinct_from_complete_zero(
    tmp_path, monkeypatch
):
    from webui import core
    from analysis import review_evidence
    from analysis import company_quality_review

    monkeypatch.setattr(core.STOCK_PUSH_SERVICE, "config", lambda: {})
    monkeypatch.setattr(
        core.STOCK_PUSH_SERVICE, "admission_for_result", lambda stock, config: {}
    )
    monkeypatch.setattr(
        review_evidence, "build_review_evidence", lambda *args, **kwargs: {}
    )
    monkeypatch.setattr(
        company_quality_review, "build_company_quality_review", lambda *args, **kwargs: {}
    )

    rows = pd.DataFrame([
        {
            "股票代码": "002617", "综合评分": None, "评级": None,
            "评分状态": "incomplete", "过滤状态": "通过",
        },
        {
            "股票代码": "002617", "综合评分": 0.0, "评级": "C",
            "评分状态": "complete", "过滤状态": "通过",
        },
    ])
    stocks, passed_count = core._stocks_from_result_df(rows)
    assert passed_count == 2
    assert stocks[0]["score"] is None
    assert stocks[0]["rating"] is None
    assert stocks[0]["score_status"] == "incomplete"
    assert stocks[1]["score"] == 0.0
    assert stocks[1]["rating"] == "C"
    assert stocks[1]["score_status"] == "complete"

    template_path = Path(core.__file__).resolve().parent / "templates" / "stock_analysis_home.html"
    template = template_path.read_text(encoding="utf-8")
    assert "stock.score_status === 'incomplete' ? '未完成'" in template
