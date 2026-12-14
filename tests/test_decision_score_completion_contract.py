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
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "score-contract.sqlite"))
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    from data_store import connection
    connection.reset_for_testing()
    sys.modules.pop("analysis.opportunity_scorer", None)
    sys.modules.pop("analysis.batch_processor", None)
    scorer_module = importlib.import_module("analysis.opportunity_scorer")
    batch_module = importlib.import_module("analysis.batch_processor")
    yield scorer_module, batch_module
    connection.reset_for_testing()
    sys.modules.pop("analysis.opportunity_scorer", None)
    sys.modules.pop("analysis.batch_processor", None)


def _build_scorer(module, monkeypatch, *, buy_count, sell_count):
    scorer = module.OpportunityScorer.__new__(module.OpportunityScorer)
    scorer.RATING_THRESHOLDS = dict(module.OpportunityScorer.RATING_THRESHOLDS)
    scorer.DIMENSION_WEIGHTS = dict(module.OpportunityScorer.DIMENSION_WEIGHTS)
    scorer.DYNAMIC_WEIGHT_PROFILES = {"test": {"sentiment": 0.05}}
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
    scorer._score_investor_sentiment = lambda code, momentum_details, **kwargs: (0.0, {})
    scorer._score_sector_sentiment = lambda code, **kwargs: (0.0, {})
    scorer._score_events = lambda code, global_hot_news=None, **kwargs: (0.0, {})
    scorer._score_dragon_tiger = lambda code, sentiment_details, **kwargs: (0.0, {})
    scorer._check_low_position_start = lambda code, historical_data: (0.0, {})
    scorer._check_exclusion_rules = lambda result, historical_data, low_pos_bonus: []
    scorer._select_dynamic_weights = lambda result: (
        {
            "quantitative": 0.10, "technical": 0.10, "position_timing": 0.20,
            "volume_health": 0.20, "sentiment": 0.05, "sector": 0.10,
            "fundamental": 0.05, "events": 0.05, "dragon_tiger": 0.05,
            "liquidity": 0.10,
        },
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


def test_002617_weak_quant_signal_continues_and_zero_score_remains_valid(
    scoring_modules, tmp_path, monkeypatch
):
    scorer_module, batch_module = scoring_modules
    # Exercise the actual current_review cache path with an isolated, synthetic
    # PingAn QFQ contract. The rows and W0 approval are test-only; keep the
    # production contract validation in the call path and forbid adapter fetches.
    from data_store import calendar_repo, data_coverage_repo, ohlcv_fetch
    from data_store.source_rights_gate import RightsDecision

    now = pd.Timestamp.now(tz="Asia/Shanghai")
    market_cutoff = now.date() if now.hour >= 16 else (now - pd.Timedelta(days=1)).date()
    while market_cutoff.weekday() >= 5:
        market_cutoff -= pd.Timedelta(days=1)
    target_date = pd.Timestamp(market_cutoff)
    target_key = target_date.strftime("%Y%m%d")
    target_iso = target_date.strftime("%Y-%m-%d")
    start = target_date - pd.Timedelta(days=752)
    calendar_dates = pd.date_range(start=start, end=target_date, freq="D")
    calendar_repo.upsert([day.strftime("%Y%m%d") for day in calendar_dates], is_open=0)
    open_dates = [day for day in calendar_dates if day.weekday() < 5]
    calendar_repo.upsert([day.strftime("%Y%m%d") for day in open_dates], is_open=1)
    bars = [day for day in open_dates if day <= target_date]
    daily_rows = pd.DataFrame({
        "timestamps": [day.strftime("%Y-%m-%d 00:00:00") for day in bars],
        "open": [10.0 + i * 0.01 for i in range(len(bars))],
        "high": [10.1 + i * 0.01 for i in range(len(bars))],
        "low": [9.9 + i * 0.01 for i in range(len(bars))],
        "close": [10.02 + i * 0.01 for i in range(len(bars))],
        "volume": [1000.0 + i for i in range(len(bars))],
        "amount": [(1000.0 + i) * (10.02 + i * 0.01) for i in range(len(bars))],
    })
    pingan_qfq_contract = {
        "provider": "pingan_desktop_terminal", "adjustment_mode": "qfq",
        "parameters": {
            "adjustment_anchor_date": target_iso,
            "included_completed_session": target_iso,
            "requested_end": target_iso,
            "frequency": "1d",
            "adjustment_label": "前复权",
            "export_interface": "平安证券日线数据导出",
        },
        "basis_reference_status": "known",
        "basis_reference": f"front_adjusted_as_of_{target_iso}",
    }
    data_coverage_repo.record_observation_and_merge(
        code="002617", frequency="1d", source="pingan_terminal",
        adjustment_contract=pingan_qfq_contract,
        requested_start=start.strftime("%Y%m%d"), requested_end=target_key,
        received_at=now.isoformat(), frame=daily_rows,
    )

    approved_w0_checks = []

    def synthetic_w0_approval(source_id, dataset, purpose, *, frequency,
                              requested_source_contract_version=None, **_kwargs):
        allowed = (source_id, dataset, frequency, purpose) == (
            "pingan_terminal", "ohlcv", "1d", "current_review",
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
    monkeypatch.setattr(
        scorer_module.OpportunityScorer,
        "_latest_completed_review_day_key",
        staticmethod(lambda: target_key),
    )
    monkeypatch.setattr(
        ohlcv_fetch, "ensure_daily_with_meta",
        lambda *args, **kwargs: pytest.fail("cache hit must not start adapter collection"),
    )
    # Fixed stock and locally controlled, contract-qualified inputs avoid all
    # customer exports, client sessions, and network dependencies.
    code = "002617"

    # The controlled inputs use buy=1 / sell=7. Non-scoring collaborators stay local.
    early = _build_scorer(scorer_module, monkeypatch, buy_count=1, sell_count=7)
    early_result = early.calculate_comprehensive_score(code)
    assert approved_w0_checks
    assert early_result["score_status"] == "full"
    assert early_result["total_score"] == 0.0
    assert early_result["rating"] == "C"
    assert early_result["stock_code"] == code
    assert early_result["scoring_logic_version"] == scorer_module.SCORING_LOGIC_VERSION
    assert "买入信号少于卖出信号；继续分析" in early_result["details"]["quantitative"]["review_warning"]
    assert early_result["recommendation"] == "完整评分为零"
    assert early_result["degraded"] is False
    assert early_result["exclusion_flags"] == []
    assert early_result["score_coverage"]["coverage_pct"] == 100.0
    assert early_result["scores"] == {
        "quantitative": 0.0, "technical": 0.0, "momentum": 0.0,
        "volume_health": 0.0, "liquidity": 0.0, "sentiment": 0.0,
        "sector": 0.0, "fundamental": 0.0, "events": 0.0,
        "dragon_tiger": 0.0,
    }
    assert early_result["market_data_provenance"]["adjustment_mode"] == "qfq"
    assert early_result["market_data_provenance"]["source"] == "pingan_terminal"

    # With equal buy/sell counts the unchanged scoring path completes; all
    # stubbed dimensions sum to a genuine numeric zero and retain C rating.
    complete = _build_scorer(scorer_module, monkeypatch, buy_count=0, sell_count=0)
    complete_result = complete.calculate_comprehensive_score(code)
    assert len(approved_w0_checks) >= 2
    assert complete_result["score_status"] == "full"
    assert complete_result["total_score"] == 0.0
    assert complete_result["rating"] == "C"
    assert complete_result["scores"] == early_result["scores"]

    # Verify batch/API export preserves a legitimate numeric zero and contract status.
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
    assert early_row["综合评分"] == 0.0
    assert early_row["评级"] == "C"
    assert early_row["原模型评分状态"] == "full"
    assert complete_row["综合评分"] == 0.0
    assert complete_row["评级"] == "C"
    assert complete_row["原模型评分状态"] == "full"
    assert early_row["过滤状态"] == complete_row["过滤状态"] == "通过"
    assert early_row["量化"] == complete_row["量化"] == 0.0

    sidecar = scorer_module.write_signals_sidecar(
        [early_result, complete_result], tmp_path / "scores.md"
    )
    sidecar_rows = json.loads(sidecar.read_text(encoding="utf-8"))
    assert sidecar_rows[0]["total_score"] == 0.0
    assert sidecar_rows[1]["total_score"] == 0.0


def test_review_payload_and_ui_keep_incomplete_distinct_from_complete_zero(
    tmp_path, monkeypatch
):
    from webui import core
    from analysis import review_evidence
    from analysis import company_quality_review

    monkeypatch.setattr(core.STOCK_PUSH_SERVICE, "config", lambda: {})
    monkeypatch.setattr(
        core.STOCK_PUSH_SERVICE, "admission_for_result",
        lambda *args, **kwargs: {"eligible": True},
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
    assert stocks[0]["legacy_score_status"] == "incomplete"
    assert stocks[1]["score"] == 0.0
    assert stocks[1]["rating"] == "C"
    assert stocks[1]["legacy_score_status"] == "complete"

    template_path = Path(core.__file__).resolve().parent / "templates" / "stock_analysis_home.html"
    template = template_path.read_text(encoding="utf-8")
    assert "stock.score == null ? '--' : Number(stock.score).toFixed(1)" in template


def test_latest_completed_bar_gap_is_distinct_in_batch_and_review_payload(
    scoring_modules, monkeypatch
):
    _scorer_module, batch_module = scoring_modules
    from data_store import stock_related_news_repo
    from analysis import review_evidence
    from webui import core

    assert core._decision_coverage_display({}) == (None, "未计算")
    assert core._decision_coverage_display({"coverage_pct": {}}) == (None, "覆盖数据缺失")
    measured_coverage = {
        "information_sentiment": 0,
        "technical": 0,
        "market_cycle": 0,
    }
    assert core._decision_coverage_display({"coverage_pct": measured_coverage}) == (
        0.0, "信息0%/技术0%/周期0%"
    )

    monkeypatch.setattr(stock_related_news_repo, "latest_for_code", lambda _code: {})
    monkeypatch.setattr(review_evidence, "build_review_evidence", lambda *a, **k: {
        "recommendation_eligible": False,
        "support_gap": 5,
        "valid_count": 0,
        "support_count": 0,
        "oppose_count": 0,
        "status": "insufficient",
        "gap": 5,
        "items": [],
    })
    monkeypatch.setattr(core.STOCK_PUSH_SERVICE, "config", lambda: {})
    monkeypatch.setattr(core.STOCK_PUSH_SERVICE, "admission_for_result", lambda *_a, **_k: {})
    monkeypatch.setattr(core, "_latest_stock_quote", lambda _code: {"name": "士兰微"})

    processor = batch_module.BatchProcessor.__new__(batch_module.BatchProcessor)
    processor.stats = SimpleNamespace(to_dict=lambda: {"total_stocks": 1})
    frame, _details = processor._aggregate_results(
        collected_data={"600460": {}},
        passed_stocks={},
        failed_stocks={},
        scoring_errors=[{
            "stock_code": "600460",
            "phase": "评分",
            "error_type": "LatestCompletedDailyBarMissingError",
            "message": "600460: 最新有效前复权日线为 2026-11-12，请求区间缺 6 个交易日",
        }],
        requested_codes=["600460"],
    )

    row = frame.iloc[0]
    assert row["研判处理状态"] == "最新日线缺失"
    assert "缺少最新已完成交易日行情" in row["未通过原因"]

    stocks, _passed_count = core._stocks_from_result_df(frame, details={})
    assert stocks[0]["processing_status"] == "最新日线缺失"
    assert "最新已完成交易日行情缺失" in stocks[0]["decision_score_status_note"]


def test_directional_history_projection_keeps_maturity_counts_and_reason(tmp_path, monkeypatch):
    for key, value in {
        "KRONOS_USER_DIR": str(tmp_path),
        "KRONOS_DATA_DIR": str(tmp_path / "data"),
        "KRONOS_RESULTS_DIR": str(tmp_path / "results"),
        "KRONOS_DISABLE_TORCH": "1",
        "KRONOS_DISABLE_QUANT_RADAR_AUTOSAVE": "1",
    }.items():
        monkeypatch.setenv(key, value)

    from webui import core

    rows = [{
        "code": "600460",
        "up_probability_5d": None,
        "down_probability_5d": None,
        "flat_probability_5d": None,
        "forecast_sample_count": None,
        "directional_history": {},
    }]
    history = {
        "available": False,
        "up_pct": None,
        "down_pct": None,
        "flat_pct": None,
        "direction_hit_pct": None,
        "sample_count": 0,
        "basis": "同评分合同历史",
        "message": "没有评分合同版本与评分器清单摘要均匹配的历史记录；方向频率不可比。身份核对排除 4/4 条记录。",
        "reason": "no_matching_score_identity",
        "history_input_count": 4,
        "identity_input_count": 4,
        "matching_identity_count": 0,
        "mature_matching_count": 0,
        "mature_candidate_count": 4,
        "identity_filter_applied": True,
        "excluded_count": 4,
        "excluded_by_reason": {"score_identity_mismatch": 4},
    }

    result = core._attach_directional_history_to_review_rows(
        rows, {"600460": history},
    )

    assert result is rows
    assert rows[0]["forecast_sample_count"] == 0
    assert rows[0]["forecast_mature_candidate_count"] == 4
    assert rows[0]["forecast_matching_identity_count"] == 0
    assert rows[0]["up_probability_5d"] is None
    assert rows[0]["directional_history"]["reason"] == "no_matching_score_identity"
    assert rows[0]["directional_history"]["excluded_by_reason"] == {
        "score_identity_mismatch": 4,
    }
