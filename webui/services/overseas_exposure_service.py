"""Disclosure-led overseas revenue and customer-dependency review.

This is an evidence panel, not a predictive score. Geographic revenue is read
from Eastmoney's annual/semiannual segment table (via AKShare); company-specific
news is only surfaced as a lead and must be checked against the original filing.
"""

from __future__ import annotations

import datetime as dt
import re
import threading
import time
from typing import Any


_CACHE_TTL = 3600
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_lock = threading.Lock()

_OVERSEAS_TERMS = ("海外", "境外", "外销", "出口", "国际市场", "海外市场", "海外收入")
_CUSTOMER_TERMS = ("客户", "代工", "加工", "OEM", "ODM", "供应链", "订单", "采购")
_RISK_TERMS = (
    "关税", "制裁", "出口管制", "砍单", "订单取消", "取消订单", "库存", "去库存",
    "转单", "供应链调整", "汇率", "海外工厂", "贸易限制", "禁令",
)


def _exchange_symbol(code: str) -> str:
    if code.startswith(("6", "900")):
        return f"SH{code}"
    if code.startswith(("8", "4", "92")):
        return f"BJ{code}"
    return f"SZ{code}"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _float(value: Any) -> float | None:
    try:
        result = float(value)
        return result if result == result else None
    except (TypeError, ValueError):
        return None


def _news_leads(code: str, limit: int = 4) -> list[dict[str, str]]:
    import akshare as ak

    frame = ak.stock_news_em(symbol=code)
    if frame is None or getattr(frame, "empty", True):
        return []
    leads: list[dict[str, str]] = []
    for _, row in frame.head(40).iterrows():
        item = row.to_dict() if hasattr(row, "to_dict") else dict(row)
        title = _text(item.get("新闻标题") or item.get("title") or item.get("标题"))
        content = _text(item.get("新闻内容") or item.get("content") or item.get("摘要"))
        text = f"{title} {content}"
        overseas = any(term.lower() in text.lower() for term in _OVERSEAS_TERMS)
        customer = any(term.lower() in text.lower() for term in _CUSTOMER_TERMS)
        risk_terms = [term for term in _RISK_TERMS if term.lower() in text.lower()]
        if not title or not overseas or not (customer or risk_terms):
            continue
        leads.append({
            "title": title[:180],
            "time": _text(item.get("发布时间") or item.get("publish_time") or item.get("date")),
            "source": _text(item.get("文章来源") or item.get("source")) or "东方财富个股新闻搜索",
            "url": _text(item.get("新闻链接") or item.get("url") or item.get("链接")),
            "clue": "风险线索：" + "、".join(risk_terms[:3]) if risk_terms else "海外客户/业务线索，待核对原文",
        })
        if len(leads) >= limit:
            break
    return leads


def _geographic_revenue(code: str) -> dict[str, Any]:
    import akshare as ak

    frame = ak.stock_zygc_em(symbol=_exchange_symbol(code))
    if frame is None or getattr(frame, "empty", True):
        return {"available": False, "reason": "数据源没有返回主营地区构成。"}
    required = {"报告日期", "分类类型", "主营构成", "主营收入", "收入比例"}
    if not required.issubset(set(frame.columns)):
        return {"available": False, "reason": "数据源字段不完整，未生成海外收入判断。"}
    rows = frame[frame["分类类型"].astype(str).str.contains("地区|地域", regex=True, na=False)].copy()
    if rows.empty:
        return {"available": False, "reason": "暂未取得按地区分类的披露数据。"}
    rows["_date"] = rows["报告日期"].astype(str).str.slice(0, 10)
    rows = rows[rows["_date"].str.fullmatch(r"\d{4}-\d{2}-\d{2}", na=False)]
    if rows.empty:
        return {"available": False, "reason": "地区构成缺少有效报告期。"}
    period = rows["_date"].max()

    def summarize(selected, report_date: str) -> dict[str, Any] | None:
        names = selected["主营构成"].astype(str)
        abroad = selected[names.str.contains("外销|境外|海外|国外|出口", regex=True, na=False)]
        if abroad.empty:
            return None
        share_values = [_float(value) for value in abroad["收入比例"].tolist()]
        share_values = [value for value in share_values if value is not None]
        revenue_values = [_float(value) for value in abroad["主营收入"].tolist()]
        revenue_values = [value for value in revenue_values if value is not None]
        share = sum(share_values) if share_values else None
        # Eastmoney returns proportions in [0, 1] on this endpoint; tolerate
        # percentage-style values in case the upstream schema changes.
        share_pct = share * 100 if share is not None and abs(share) <= 1.0001 else share
        revenue = sum(revenue_values) if revenue_values else None
        return {
            "report_date": report_date,
            "overseas_revenue_share_pct": round(share_pct, 2) if share_pct is not None else None,
            "overseas_revenue_cny": round(revenue, 2) if revenue is not None else None,
            "segments": [
                {"name": _text(row.get("主营构成")),
                 "share_pct": round((_float(row.get("收入比例")) or 0) * (100 if abs(_float(row.get("收入比例")) or 0) <= 1.0001 else 1), 2),
                 "revenue_cny": _float(row.get("主营收入"))}
                for _, row in abroad.iterrows()
            ],
        }

    latest_rows = rows[rows["_date"] == period]
    latest = summarize(latest_rows, period)
    prior_date = f"{int(period[:4]) - 1}{period[4:]}"
    prior_rows = rows[rows["_date"] == prior_date]
    prior = summarize(prior_rows, prior_date) if not prior_rows.empty else None
    if latest is None:
        domestic_parts = []
        for _, r in latest_rows.iterrows():
            nm = _text(r.get("主营构成"))
            sh = _float(r.get("收入比例"))
            if nm and sh is not None:
                pct = sh * 100 if abs(sh) <= 1.0001 else sh
                domestic_parts.append(f"{nm} {pct:.2f}%")
        prod_rows = frame[frame["分类类型"].astype(str).str.contains("产品", na=False)].copy()
        prod_parts = []
        if not prod_rows.empty:
            prod_rows["_date"] = prod_rows["报告日期"].astype(str).str.slice(0, 10)
            p_latest = prod_rows[prod_rows["_date"] == prod_rows["_date"].max()]
            for _, r in p_latest.head(3).iterrows():
                nm = _text(r.get("主营构成"))
                sh = _float(r.get("收入比例"))
                if nm and sh is not None:
                    pct = sh * 100 if abs(sh) <= 1.0001 else sh
                    prod_parts.append(f"{nm} {pct:.2f}%")
        dom_txt = "、".join(domestic_parts[:3]) if domestic_parts else ""
        prod_txt = f"；主要产品构成：{'、'.join(prod_parts)}" if prod_parts else ""
        reason = (
            f"定期报告（{period}）地区构成：{dom_txt}（未单列外销/境外收入分部，不代表境外收入为零）{prod_txt}。"
            if dom_txt
            else f"最新定期报告（{period}）地区构成中未单列外销/境外收入分部（不代表境外收入为零）{prod_txt}。"
        )
        return {
            "available": False,
            "report_date": period,
            "domestic_summary": dom_txt,
            "product_summary": "、".join(prod_parts),
            "reason": reason,
        }
    latest["year_over_year_share_change_pp"] = (
        round(latest["overseas_revenue_share_pct"] - prior["overseas_revenue_share_pct"], 2)
        if prior and latest["overseas_revenue_share_pct"] is not None
        and prior["overseas_revenue_share_pct"] is not None else None
    )
    latest["prior_year_report_date"] = prior["report_date"] if prior else None
    latest["available"] = True
    return latest


def inspect_overseas_exposure(stock_code: str, *, refresh: bool = False) -> dict[str, Any]:
    """Return reported foreign-market revenue and sourced, unverified news leads."""
    code = re.sub(r"\D", "", str(stock_code or ""))
    if not re.fullmatch(r"\d{6}", code):
        raise ValueError("股票代码须为 6 位数字")
    now = time.time()
    with _lock:
        cached = _cache.get(code)
        if cached and not refresh and now - cached[0] < _CACHE_TTL:
            return dict(cached[1])

    warnings: list[str] = []
    try:
        geography = _geographic_revenue(code)
    except Exception as exc:  # upstream outage/schema changes should be visible
        geography = {"available": False, "reason": f"主营地区数据暂不可用：{type(exc).__name__}"}
        warnings.append(str(exc)[:240])
    try:
        leads = _news_leads(code)
    except Exception as exc:
        leads = []
        warnings.append(f"个股新闻线索暂不可用：{type(exc).__name__}")

    payload = {
        "success": True,
        "code": code,
        "updated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "geography": geography,
        "news_leads": leads,
        "customer_dependency": {
            "status": "unconfirmed",
            "message": "结构化主营构成不披露具体客户身份/加工关系。请核对公司年报前五大客户、客户集中度及公告原文；新闻搜索只作为待核实线索。",
        },
        "sources": [
            {"name": "东方财富主营构成（AKShare）", "url": f"https://www.cninfo.com.cn/new/fulltextSearch?keyWord={code}",
             "note": "地区收入为公开定期报告的结构化整理；核验时以巨潮资讯公司年报原文为准。"},
            {"name": "东方财富个股新闻搜索", "url": f"https://so.eastmoney.com/news/s?keyword={code}",
             "note": "仅提供线索，标题/搜索结果不能单独证明客户关系或实际影响。"},
        ],
        "warnings": warnings,
        "disclaimer": "海外收入代表业务地域敞口，不等同于海外大客户依赖。未发现不代表不存在；不因海外业务本身加减分。客户集中与境外公司影响须以公告、年报或可靠原文确认。",
    }
    with _lock:
        _cache[code] = (now, payload)
    return dict(payload)
