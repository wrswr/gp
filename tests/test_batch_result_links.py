"""批量复核候选保留完整输入，不再按已退役旧分排序或截断。"""
import pandas as pd

from analysis.batch_processor import BatchProcessor
import webui.core as core


def _make_rows():
    # Scores intentionally conflict with input order: legacy score must not
    # influence which candidates reach the review detail pipeline.
    return pd.DataFrame([
        {"股票代码": "600519", "综合评分": 20.0, "评级": "C", "过滤状态": "未通过",
         "未通过原因": "等级C不在通过列表中"},
        {"股票代码": "000001", "综合评分": 99.0, "评级": "A", "过滤状态": "观察"},
        {"股票代码": "600001", "综合评分": None, "评级": None, "过滤状态": "评分异常"},
    ])


def _patch_review_detail_dependencies(monkeypatch):
    monkeypatch.setattr(core.STOCK_PUSH_SERVICE, "config", lambda: {})
    monkeypatch.setattr(
        core.STOCK_PUSH_SERVICE, "admission_for_result",
        lambda _stock, _config, **_kwargs: {
            "eligible": False, "label": "候选模型未确认",
            "reasons": ["candidate_model_not_supplied"],
        },
    )
    monkeypatch.setattr(core, "_latest_stock_quote", lambda _code: {})
    monkeypatch.setattr(core, "_read_local_unlock_supply", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(core, "_load_local_pit_bars_for_short_term", lambda *_args, **_kwargs: ([], None, "unavailable"))
    monkeypatch.setattr(core, "_review_source_counts", lambda *_args, **_kwargs: {})
    import data_store.stock_universe as stock_universe
    monkeypatch.setattr(stock_universe, "current_stock_universe_rejection", lambda *_args, **_kwargs: None)

    import analysis.review_evidence as review_evidence
    monkeypatch.setattr(review_evidence, "build_review_evidence", lambda *_args, **_kwargs: {"items": []})

    import analysis.company_quality_review as company_quality_review
    monkeypatch.setattr(company_quality_review, "build_company_quality_review", lambda *_args, **_kwargs: {})

    import analysis.short_heat_assessment as short_heat_assessment
    monkeypatch.setattr(short_heat_assessment, "assess_short_heat", lambda *_args, **_kwargs: {"level": "unknown"})

    import analysis.short_term_data_driven_engine as short_engine
    monkeypatch.setattr(short_engine, "build_short_term_data_driven_review", lambda **_kwargs: {})

    import webui.services.quick_review_observability as observability
    monkeypatch.setattr(observability, "build_quick_review_observability", lambda *_args, **_kwargs: {})


def test_review_candidates_keep_input_order_and_ignore_display_limit(monkeypatch):
    _patch_review_detail_dependencies(monkeypatch)
    stocks, passed_count = core._stocks_from_result_df(
        _make_rows(), limit=1, stock_names={"600519": "贵州茅台", "000001": "平安银行", "600001": "邯郸钢铁"},
    )

    assert [stock["code"] for stock in stocks] == ["600519", "000001", "600001"]
    assert all("decision_score" not in stock for stock in stocks)
    assert stocks[0]["filter_status"] == "候选模型未确认"
    assert stocks[0]["filter_reason"] == "candidate_model_not_supplied"
    assert "等级C" not in stocks[0]["filter_reason"]
    assert passed_count == 0


def test_missing_code_or_empty_input_returns_empty():
    assert core._stocks_from_result_df(None) == ([], 0)
    assert core._stocks_from_result_df(pd.DataFrame()) == ([], 0)
    assert core._stocks_from_result_df(pd.DataFrame([{"综合评分": 88.5}])) == ([], 0)


def test_batch_processor_merges_score_states_in_requested_order(monkeypatch):
    import analysis.review_evidence as review_evidence
    import analysis.stock_health as stock_health
    import data_store.market_data_service as market_data_service
    import data_store.pingan_capital_flow_source as pingan_flow
    import data_store.stock_related_news_repo as stock_news

    monkeypatch.setattr(stock_health, "extract_health_metrics", lambda _data: {
        "available_count": 0, "total_count": 15, "data_quality_warnings": [],
    })
    monkeypatch.setattr(review_evidence, "build_review_evidence", lambda *_args, **_kwargs: {
        "valid_count": 0, "support_count": 0, "oppose_count": 0,
        "status": "insufficient", "gap": 5, "support_gap": 5,
        "recommendation_eligible": False,
    })
    monkeypatch.setattr(market_data_service, "get_latest_security_status", lambda _code: {})
    monkeypatch.setattr(stock_news, "latest_acquisition_for_code", lambda _code: None)
    def deny_pingan_access():
        raise PermissionError("test_scope")

    monkeypatch.setattr(pingan_flow, "require_current_review_access", deny_pingan_access)

    rows, _details = BatchProcessor(enable_progress_bar=False)._aggregate_results(
        collected_data={},
        passed_stocks={"600519": {"total_score": 20.0}},
        failed_stocks={"000001": {"reason": "legacy filter", "full_result": {"total_score": 99.0}}},
        scoring_errors=[],
        requested_codes=["000001", "600519", "600001"],
        collection_failed=["600001"],
    )

    assert rows["股票代码"].tolist() == ["000001", "600519", "600001"]
    assert rows["综合评分"].iloc[:2].tolist() == [99.0, 20.0]
    assert pd.isna(rows["综合评分"].iloc[2])
