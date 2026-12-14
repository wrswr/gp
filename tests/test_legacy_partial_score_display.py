"""Legacy partial scores stay a separate, display-only evidence channel."""
from pathlib import Path

import pandas as pd

from analysis.batch_processor import _legacy_partial_score_export_fields
from webui.core import _legacy_original_model_score_fields
from webui import core


def test_complete_legacy_score_export_does_not_change_full_score():
    result = {
        "total_score": 72.5,
        "partial_score": None,
        "score_status": "full",
        "score_coverage": {"coverage_pct": 100.0},
        "effective_weights_used": {"momentum": 0.5, "value": 0.5},
        "rating": "B",
    }

    exported = _legacy_partial_score_export_fields(result)
    serialized = _legacy_original_model_score_fields(result, exported)

    assert result["total_score"] == 72.5
    assert exported["原模型部分参考分"] is None
    assert serialized["legacy_partial_score"] is None
    assert serialized["legacy_model_score_status"] == "full"
    assert "decision_score" not in serialized
    assert "rating" not in serialized


def test_partial_legacy_score_keeps_coverage_and_never_becomes_decision_score():
    result = {
        "total_score": None,
        "partial_score": 61.25,
        "score_status": "partial",
        "score_coverage": {
            "coverage_pct": 75.0,
            "available_dimensions": ["momentum", "value"],
            "missing_dimensions": ["quality"],
        },
        "effective_weights_used": {"momentum": 0.6, "value": 0.4},
        "rating": None,
        "recommendation": "评分数据不完整；暂不评级/推荐",
    }

    exported = _legacy_partial_score_export_fields(result)
    serialized = _legacy_original_model_score_fields(result, exported)

    assert exported["原模型部分参考分"] == 61.25
    assert serialized["legacy_partial_score"] == 61.25
    assert serialized["legacy_model_score_coverage_pct"] == 75.0
    assert serialized["legacy_model_score_available_dimensions"] == ["momentum", "value"]
    assert serialized["legacy_model_score_missing_dimensions"] == ["quality"]
    assert serialized["legacy_model_effective_weights"] == {"momentum": 0.6, "value": 0.4}
    assert result["total_score"] is None
    assert result["rating"] is None
    assert "decision_score" not in serialized
    assert "recommendation" not in serialized


def test_failed_full_result_reaches_stock_payload_without_admission(monkeypatch):
    from analysis import company_quality_review, review_evidence
    from data_store import stock_universe
    from webui.services import quick_review_observability

    monkeypatch.setattr(stock_universe, "current_stock_universe_rejection", lambda *_args: None)
    monkeypatch.setattr(core.STOCK_PUSH_SERVICE, "config", lambda: {})
    monkeypatch.setattr(
        core.STOCK_PUSH_SERVICE,
        "admission_policy_shadow_for_result",
        lambda *_args: {},
    )
    monkeypatch.setattr(core.STOCK_FEEDBACK_SERVICE, "decorate_stock", lambda stock: stock)
    monkeypatch.setattr(review_evidence, "build_review_evidence", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        company_quality_review,
        "build_company_quality_review",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(
        quick_review_observability,
        "build_quick_review_observability",
        lambda *_args, **_kwargs: {},
    )

    score = {
        "total_score": None,
        "rating": None,
        "recommendation": "评分数据不完整；暂不评级/推荐",
        "partial_score": 0.0,
        "score_status": "partial",
        "score_coverage": {
            "coverage_pct": 75.0,
            "available_dimensions": ["momentum", "value"],
            "missing_dimensions": ["quality"],
        },
        "effective_weights_used": {"momentum": 0.6, "value": 0.4},
        "scores": {},
        "details": {},
    }
    rows = pd.DataFrame([{
        "股票代码": "600000",
        "股票名称": "测试股票",
        "综合评分": None,
        **_legacy_partial_score_export_fields(score),
        "评级": None,
        "建议": score["recommendation"],
        "过滤状态": "未通过",
        "未通过原因": "原模型筛选未通过",
    }])
    details = {"failed": {"600000": {"full_result": score}}}
    admissions = {"600000": {"eligible": False, "label": "未通过", "reasons": ["原模型筛选未通过"]}}

    stocks, passed_count = core._stocks_from_result_df(
        rows, details=details, admissions=admissions,
    )

    assert passed_count == 0
    assert len(stocks) == 1
    stock = stocks[0]
    assert stock["legacy_partial_score"] == 0.0
    assert stock["legacy_model_score_status"] == "partial"
    assert stock["legacy_model_score_coverage_pct"] == 75.0
    assert stock["legacy_model_score_missing_dimensions"] == ["quality"]
    assert stock["legacy_model_effective_weights"] == {"momentum": 0.6, "value": 0.4}
    assert stock["score"] is None
    assert stock["rating"] is None
    assert stock["decision_score"] is None
    assert stock["admission"]["eligible"] is False


def test_missing_partial_score_evidence_stays_unknown_not_zero():
    result = {"total_score": None, "partial_score": None, "score_status": "unavailable"}

    exported = _legacy_partial_score_export_fields(result)
    serialized = _legacy_original_model_score_fields(result, exported)

    assert exported["原模型部分参考分"] is None
    assert exported["原模型评分覆盖"] is None
    assert exported["原模型有效权重"] is None
    assert serialized["legacy_partial_score"] is None
    assert serialized["legacy_model_score_coverage_pct"] is None
    assert serialized["legacy_model_score_missing_dimensions"] is None
    assert serialized["legacy_model_effective_weights"] is None
    assert serialized["legacy_model_score_status"] == "unavailable"


def test_retired_legacy_scores_are_reported_as_not_used_in_current_short_review():
    from webui.services.quick_review_observability import build_quick_review_observability

    result = build_quick_review_observability({
        "score": None,
        "decision_score": None,
        "partial_score": None,
        "legacy_score_status": "retired_from_live_review",
        "score_validation_status": "research_only",
        "short_term_data_driven": {"schema_version": "short-term-data-driven-v1"},
    }, None, None)

    rows = {item["field"]: item for item in result["scores"]}
    assert rows["原模型评分"]["status"] == "not_evaluated"
    assert rows["70/20/10完整研判分"]["status"] == "not_evaluated"
    assert rows["可用分项部分参考分"]["status"] == "not_evaluated"
    assert "已退出本轮实时研判" in rows["70/20/10完整研判分"]["note"]


def test_template_renders_legacy_partial_as_reference_only():
    template = Path(__file__).resolve().parents[1] / "webui" / "templates" / "stock_analysis_home.html"
    source = template.read_text(encoding="utf-8")

    assert "原模型部分参考分" in source
    assert "stock.legacy_partial_score" in source
    assert "stock.legacy_model_score_coverage_pct" in source
    assert "stock.legacy_model_score_missing_dimensions" in source
    assert "不参与正式分、评级、排序或推荐" in source
    assert "stock.decision_score != null" in source
    assert "stock.partial_score != null && Number.isFinite(Number(stock.partial_score))" in source
    assert "部分参考 ${Number(stock.partial_score).toFixed(1)}" in source


def test_batch_result_order_still_uses_only_the_formal_composite_column():
    source = (Path(__file__).resolve().parents[1] / "analysis" / "batch_processor.py").read_text(encoding="utf-8")

    assert 'df.sort_values("综合评分", ascending=False)' in source
    assert '"综合评分": score_data.get("total_score")' in source
    assert '"原模型部分参考分": partial_score' in source
