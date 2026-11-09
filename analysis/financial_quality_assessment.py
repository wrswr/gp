"""Conservative, period-aligned financial statement cross-checks.

These diagnostics are explanatory evidence only. They do not modify a stock's
score because the signal has not been calibrated against point-in-time A-share
history in this project.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _date_key(value: Any) -> str | None:
    if value in (None, "", "N/A", "-", "None"):
        return None
    text = str(value).strip()[:10].replace("/", "-")
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def assess_financial_quality(reports: dict | None) -> dict:
    """Flag positive reported profit alongside negative operating cash flow.

    Only compares income and cash-flow values from the same report period.
    Missing/mismatched dates are explicitly treated as unavailable.
    """
    reports = reports if isinstance(reports, dict) else {}
    income_date = _date_key(reports.get("report_date"))
    cash_date = _date_key(reports.get("cash_flow_report_date"))
    profit = _number(reports.get("net_profit"))
    operating_cash_flow = _number(reports.get("cash_flow"))

    result = {
        "status": "unavailable",
        "score_effect": 0,
        "report_date": income_date,
        "cash_flow_report_date": cash_date,
        "net_profit_yi": profit,
        "operating_cash_flow_yi": operating_cash_flow,
        "signals": [],
    }
    if not income_date or not cash_date or income_date != cash_date:
        result["reason"] = "利润与经营现金流的报告期缺失或不一致，暂不比较。"
        return result
    if profit is None or operating_cash_flow is None:
        result["reason"] = "同报告期利润或经营现金流数据缺失，暂不比较。"
        return result

    result["status"] = "checked"
    if profit > 0 and operating_cash_flow < 0:
        result["status"] = "review"
        result["signals"].append(
            "同报告期净利润为正、经营现金流为负：核查应收回款、存货/预付款变化、季节性及一次性项目；这不是造假结论。"
        )
    result["reason"] = "已按相同报告期对照净利润与经营现金流。"
    return result
