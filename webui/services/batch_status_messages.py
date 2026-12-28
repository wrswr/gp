"""Pure text formatters for batch progress/status records."""
from __future__ import annotations


def qfq_preflight_status_text(summary):
    summary = summary if isinstance(summary, dict) else {}
    market = int(summary.get("market_verified_count") or 0)
    identity = int(summary.get("identity_verified_count") or 0)
    ready = int(summary.get("ready_count") or 0)
    blocked = int(summary.get("blocked_count") or 0)
    return (
        f"行情单独核验 {market}，身份单独核验 {identity}，"
        f"行情与身份联合就绪 {ready}，联合阻断 {blocked}。"
    )


def batch_review_completion_message(market_scan, result_row_count):
    count = max(0, int(result_row_count or 0))
    scan = market_scan if isinstance(market_scan, dict) else {}
    if scan:
        return (
            f"本次市场筛选候选研判结束：初筛候选 {int(scan.get('candidate_count') or 0)} 只，"
            f"本批实际返回结果 {count} 行；评分与准入另行核对。"
        )
    return f"本批个股研判结束：实际返回结果 {count} 行；评分与准入另行核对。"
