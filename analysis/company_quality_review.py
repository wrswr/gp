"""Explainable company-quality checks for quick stock reviews.

The checks organize sourced fundamentals for human review. They deliberately
do not alter ranking scores or infer competitive advantage and management
quality from price action.
"""
from __future__ import annotations

import math
from typing import Any


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _percent(value: float | None) -> str:
    return "--" if value is None else f"{value:+.2f}%"


def build_company_quality_review(
    metrics: dict | None,
    financial_quality: dict | None = None,
    *,
    report_date: str | None = None,
) -> dict:
    """Build a non-scoring checklist from currently available company metrics.

    Growth divergence is descriptive rather than a threshold-based warning.
    Missing indicators stay unavailable, and single-period observations are
    never described as a proven trend.
    """
    metrics = metrics if isinstance(metrics, dict) else {}
    financial_quality = financial_quality if isinstance(financial_quality, dict) else {}
    revenue_growth = _number(metrics.get("revenue_yoy_pct"))
    profit_growth = _number(metrics.get("net_profit_yoy_pct"))
    roe = _number(metrics.get("roe_pct"))
    gross_margin = _number(metrics.get("gross_margin_pct"))
    debt_ratio = _number(metrics.get("debt_ratio_pct"))

    if revenue_growth is None or profit_growth is None:
        growth = {
            "status": "data_limited",
            "summary": f"营收同比 {_percent(revenue_growth)}；净利润同比 {_percent(profit_growth)}。缺少一项，无法比较两者是否同向。",
            "follow_up": "补齐同一报告期的营收与归母净利润同比，并查看原始报告。",
        }
    else:
        revenue_sign = (revenue_growth > 0) - (revenue_growth < 0)
        profit_sign = (profit_growth > 0) - (profit_growth < 0)
        diverged = revenue_sign != profit_sign
        growth = {
            "status": "review" if diverged else "observed",
            "summary": f"营收同比 {_percent(revenue_growth)}；净利润同比 {_percent(profit_growth)}。"
                       + ("两者方向分化，属于需解释的线索，不等同于经营恶化。" if diverged
                          else "当前报告期方向一致；单个报告期不足以证明持续趋势。"),
            "follow_up": "核对销量/价格、产品结构、成本费用、并表变化及非经常性损益；再与往期和同行比较。",
        }

    profitability_values = []
    if roe is not None:
        profitability_values.append(f"ROE {roe:.2f}%")
    if gross_margin is not None:
        profitability_values.append(f"毛利率 {gross_margin:.2f}%")
    profitability_status = "review" if roe is not None and roe < 0 else (
        "observed" if profitability_values else "data_limited"
    )
    profitability = {
        "status": profitability_status,
        "summary": "；".join(profitability_values) if profitability_values else "ROE和毛利率数据缺失。",
        "follow_up": ("ROE为负，核对亏损原因、净资产变化和报告附注；不据此单项下结论。"
                      if profitability_status == "review"
                      else "与公司历史和同行比较；毛利率/ROE的单期水平不能代表长期竞争优势。"),
    }

    cash_status = str(financial_quality.get("status") or "unavailable")
    if cash_status == "review":
        cashflow = {
            "status": "review",
            "summary": "同报告期利润与经营现金流触发了核查提示。",
            "follow_up": "检查应收回款、存货/预付款、季节性、应付变化和一次性项目；不是造假结论。",
        }
    elif cash_status == "checked":
        cashflow = {
            "status": "observed",
            "summary": "已按相同报告期对照净利润与经营现金流；当前仅未触发“正利润、负经营现金流”这一项规则。",
            "follow_up": "这不代表现金盈利质量全面通过；仍需看多期现金转化和现金流量表附注。",
        }
    else:
        cashflow = {
            "status": "data_limited",
            "summary": "同报告期利润与经营现金流无法完成对照。",
            "follow_up": "需要相同报告期的利润表和现金流量表数据；缺失不按利好或利空处理。",
        }

    debt = {
        "status": "observed" if debt_ratio is not None else "data_limited",
        "summary": f"资产负债率 {debt_ratio:.2f}%。" if debt_ratio is not None else "资产负债率数据缺失。",
        "follow_up": "结合行业商业模式、历史变化、短期债务与经营现金流判断；不使用跨行业统一警戒线。",
    }

    governance = {
        "status": "not_structured",
        "summary": "本次结构化数据未核验管理层披露一致性、关联交易、核心客户依赖、竞争优势持续性或潜在股本稀释。",
        "follow_up": "查阅定期报告、问询回复和再融资/股东变动公告；客户、供应商及海外代工关系须有原文证据。",
    }

    return {
        "version": "company-quality-review-v1",
        "score_effect": 0,
        "report_date": report_date or metrics.get("financial_report_date"),
        "data_source": metrics.get("financial_report_source") or metrics.get("data_source"),
        "checks": [
            {"key": "growth", "label": "营收与利润增长", **growth},
            {"key": "profitability", "label": "盈利能力", **profitability},
            {"key": "cashflow", "label": "利润与现金流", **cashflow},
            {"key": "leverage", "label": "财务杠杆", **debt},
            {"key": "governance", "label": "竞争力、治理与股本变化", **governance},
        ],
        "disclaimer": "公司质量核查按当前可用数据整理，单期数据和定性线索不等于趋势或结论；本模块不计入研判分，不替代原始报告核验。",
    }
