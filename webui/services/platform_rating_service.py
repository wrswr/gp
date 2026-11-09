"""Public, source-linked analyst ratings, research metadata, and filings.

Provider data is presented in its original source context. The service does not
turn different providers' ratings into one synthetic score or scrape gated
report contents.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode

from webui.services.http_client import request_form_json, request_text


_CACHE_TTL_SECONDS = 15 * 60
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_cache_lock = threading.Lock()


class _SinaRows(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(" ".join(" ".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None
            self._cell = None


class _TableRows(HTMLParser):
    """Collect visible table-cell text from static public provider pages."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(" ".join(" ".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None
            self._cell = None


def _clean(value: Any, limit: int = 240) -> str:
    text = html.unescape(re.sub(r"\s+", " ", str(value or ""))).strip()
    return text[:limit]


def _sina_code(stock_code: str) -> str:
    if stock_code.startswith(("6", "9")):
        return f"sh{stock_code}"
    if stock_code.startswith(("4", "8")):
        return f"bj{stock_code}"
    return f"sz{stock_code}"


def _fetch_sina(code: str) -> dict[str, Any]:
    url = f"https://stock.finance.sina.com.cn/stock/go.php/vIR_StockSearch/key/{code}.phtml"
    try:
        page = request_text(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"},
            timeout=12,
            encoding="gbk",
            errors="replace",
            retries=1,
        )
        parser = _SinaRows()
        parser.feed(page)
        items = []
        for cells in parser.rows:
            if len(cells) < 9 or not re.fullmatch(r"\d{6}", cells[0]):
                continue
            if cells[0] != code:
                continue
            items.append({
                "date": _clean(cells[7], 24),
                "rating": _clean(cells[3], 40),
                "institution": _clean(cells[4], 80),
                "analyst": _clean(cells[5], 120),
                "industry": _clean(cells[6], 80),
                "target_price": _clean(cells[2], 40),
            })
        visible_items = items[:20]
        return {
            "provider": "新浪财经",
            "kind": "券商机构评级",
            "status": "ok" if items else "no_data",
            "count": len(visible_items),
            "total_count": len(items),
            "items": visible_items,
            "source_url": url,
            "message": f"公开页面按股票代码查询；展示最近 {len(visible_items)} 条券商原始评级，不是新浪自有综合分。" if items else "新浪公开评级页未列出该股票的机构评级。",
        }
    except Exception as exc:  # noqa: BLE001 - return provider-specific failure to the UI
        return {
            "provider": "新浪财经", "kind": "券商机构评级", "status": "unavailable", "count": 0, "total_count": 0, "items": [],
            "source_url": url, "message": f"暂时无法读取新浪公开评级页（{type(exc).__name__}）。",
        }


def _fetch_eastmoney(code: str) -> dict[str, Any]:
    now = dt.date.today()
    begin = now - dt.timedelta(days=180)
    params = {
        "cb": "ratingCallback", "pageSize": 30, "industryCode": "*", "industry": "*",
        "rating": "*", "ratingChange": "*", "beginTime": begin.isoformat(),
        "endTime": now.isoformat(), "fields": "", "qType": 0, "code": code,
        "pageNo": 1, "orgCode": "",
    }
    url = "https://reportapi.eastmoney.com/report/list?" + urlencode(params)
    source_page = "https://data.eastmoney.com/report/"
    try:
        payload = request_text(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36", "Referer": source_page},
            timeout=12,
            retries=1,
        )
        match = re.search(r"\((\{.*\})\)\s*;?\s*$", payload, re.S)
        if not match:
            raise ValueError("东方财富返回内容格式无法识别")
        result = json.loads(match.group(1))
        items = []
        for item in result.get("data") or []:
            if str(item.get("stockCode") or "").zfill(6) != code:
                continue
            items.append({
                "date": _clean(str(item.get("publishDate") or "")[:10], 24),
                "rating": _clean(item.get("sRatingName") or item.get("emRatingName"), 50),
                "rating_change": _clean(item.get("ratingChange"), 30),
                "institution": _clean(item.get("orgSName") or item.get("orgName"), 100),
                "analyst": _clean(item.get("researcher"), 120),
                "target_price": _clean(item.get("indvAimPriceT") or item.get("indvAimPriceL"), 40),
                "title": _clean(item.get("title"), 220),
                "report_url": f"https://data.eastmoney.com/report/info/{_clean(item.get('infoCode'), 50)}.html" if item.get("infoCode") else source_page,
            })
        return {
            "provider": "东方财富",
            "kind": "券商研报及原文评级",
            "status": "ok" if items else "no_data",
            "count": len(items),
            "total_count": len(items),
            "items": items,
            "source_url": source_page,
            "message": f"公开研报接口检索近180天，返回 {len(items)} 条；评级来自研报原文字段，未转换为平台分。" if items else "近180天公开研报接口未返回该股票记录。",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "provider": "东方财富", "kind": "券商研报及原文评级", "status": "unavailable", "count": 0, "total_count": 0, "items": [],
            "source_url": source_page, "message": f"暂时无法读取东方财富公开研报数据（{type(exc).__name__}）。",
        }


def _fetch_stockstar(code: str) -> dict[str, Any]:
    url = f"https://stock.stockstar.com/report/data_all_s{code}.html"
    try:
        page = request_text(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"},
            timeout=15,
            encoding="gb18030",
            errors="replace",
            retries=1,
        )
        parser = _SinaRows()
        parser.feed(page)
        items = []
        for cells in parser.rows:
            if len(cells) < 12 or not re.fullmatch(r"\d{6}", cells[1] if len(cells) > 1 else ""):
                continue
            if cells[1] != code:
                continue
            items.append({
                "date": _clean(cells[11], 24),
                "rating": _clean(cells[4], 40),
                "institution": _clean(cells[3], 100),
                "target_price": _clean(cells[5], 40),
                "title": "证券之星公开评级/研报记录",
                "report_url": url,
            })
        items = items[:20]
        return {
            "provider": "证券之星", "kind": "券商评级、目标价与研报目录",
            "status": "ok" if items else "no_data", "count": len(items), "total_count": len(items),
            "items": items, "source_url": url,
            "message": f"读取证券之星公开评级列表，展示 {len(items)} 条；字段来自来源页面，未合成为本平台评分。" if items else "证券之星公开评级列表暂未返回该股票记录。",
        }
    except Exception as exc:  # noqa: BLE001 - preserve provider-specific availability
        return {"provider": "证券之星", "kind": "券商评级、目标价与研报目录", "status": "unavailable", "count": 0, "total_count": 0, "items": [], "source_url": url, "message": f"暂时无法读取证券之星公开评级（{type(exc).__name__}）。"}


def _fetch_ths(code: str) -> dict[str, Any]:
    url = f"https://basic.10jqka.com.cn/mobile/{code}/ratingn.html"
    try:
        page = request_text(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"},
            timeout=15,
            encoding="utf-8",
            errors="replace",
            retries=1,
        )
        parser = _TableRows()
        parser.feed(page)
        items = []
        seen: set[tuple[str, str, str]] = set()
        for cells in parser.rows:
            if len(cells) < 2 or not re.search(r"\d{4}/\d{2}/\d{2}", cells[0]):
                continue
            date_match = re.search(r"(\d{4}/\d{2}/\d{2})", cells[0])
            date = date_match.group(1).replace("/", "-") if date_match else ""
            institution = _clean(cells[0][:date_match.start()] if date_match else cells[0], 100)
            rating = _clean(cells[1], 40)
            key = (institution, date, rating)
            if key in seen:
                continue
            seen.add(key)
            items.append({
                "date": date, "rating": rating, "institution": institution,
                "eps": _clean(cells[2], 40) if len(cells) > 2 else "",
                "profit_forecast": _clean(cells[3], 40) if len(cells) > 3 else "",
                "title": "同花顺机构评级明细",
                "report_url": f"https://basic.10jqka.com.cn/mobile/{code}/worth.html",
            })
        items = items[:20]
        return {
            "provider": "同花顺（网页版）", "kind": "机构评级及业绩预测明细",
            "status": "ok" if items else "no_data", "count": len(items), "total_count": len(items),
            "items": items, "source_url": url,
            "message": f"读取同花顺公开网页的机构评级明细，展示 {len(items)} 条；业绩预测字段保留来源口径。" if items else "同花顺公开评级页暂未返回可解析记录。",
        }
    except Exception as exc:  # noqa: BLE001
        return {"provider": "同花顺（网页版）", "kind": "机构评级及业绩预测明细", "status": "unavailable", "count": 0, "total_count": 0, "items": [], "source_url": url, "message": f"暂时无法读取同花顺公开评级页（{type(exc).__name__}）。"}


def _fetch_cninfo(code: str) -> dict[str, Any]:
    endpoint = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
    search_url = f"https://www.cninfo.com.cn/new/fulltextSearch?keyWord={code}"
    market = "bse" if code.startswith(("4", "8")) else ("sse" if code.startswith(("6", "9")) else "szse")
    params = {
        "pageNum": "1", "pageSize": "30", "column": market,
        "tabName": "fulltext", "plate": "", "stock": "", "searchkey": code,
        "secid": "", "category": "", "trade": "", "seDate": "",
        "sortName": "", "sortType": "", "isHLtitle": "true",
    }
    try:
        payload = request_form_json(
            endpoint, params,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
                "Referer": search_url,
                "Accept": "application/json, text/plain, */*",
            },
            timeout=15,
            retries=1,
        )
        items = []
        for record in payload.get("announcements") or []:
            if str(record.get("secCode") or "").zfill(6) != code:
                continue
            title = re.sub(r"<[^>]+>", "", str(record.get("announcementTitle") or ""))
            adjunct = str(record.get("adjunctUrl") or "").lstrip("/")
            report_url = f"https://static.cninfo.com.cn/{adjunct}" if adjunct else search_url
            raw_time = record.get("announcementTime")
            try:
                date = dt.datetime.fromtimestamp(float(raw_time) / 1000, tz=dt.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
            except (TypeError, ValueError, OSError):
                date = _clean(raw_time, 24)
            items.append({
                "date": date, "rating": "公告原文", "institution": _clean(record.get("secName"), 80),
                "title": _clean(title, 220), "report_url": report_url,
            })
        items = items[:10]
        return {
            "provider": "巨潮资讯网", "kind": "交易所信息披露原文（非券商评级）",
            "status": "ok" if items else "no_data", "count": len(items), "total_count": len(items),
            "items": items, "source_url": search_url,
            "message": f"按代码从巨潮公开公告检索并核对证券代码，展示最近 {len(items)} 条原文。这里是公司披露事实，不是买入/增持评级。" if items else "巨潮公开公告检索暂未返回可核验记录；可打开官方检索页手动查询。",
        }
    except Exception as exc:  # noqa: BLE001
        return {"provider": "巨潮资讯网", "kind": "交易所信息披露原文（非券商评级）", "status": "unavailable", "count": 0, "total_count": 0, "items": [], "source_url": search_url, "message": f"暂时无法读取巨潮公开公告（{type(exc).__name__}）；可打开官方检索页手动查询。"}


def _hibor_search(code: str) -> dict[str, Any]:
    # Hibor's public pages are searchable, but report content and some records
    # are account/licence gated. Keep it as a transparent search entry unless a
    # public, permitted feed is available; do not imitate a logged-in session.
    url = "https://www.hibor.com.cn/"
    return {
        "provider": "慧博投研资讯", "kind": "研报检索入口（可能需要登录/授权）",
        "status": "external_only", "count": 0, "total_count": 0, "items": [], "source_url": url,
        "message": "提供慧博站内研报搜索入口。本项目不抓取登录或授权内容，也不把搜索入口算作已取得研报或评级；请在打开页面后按股票代码/简称检索并核对原文。",
    }


def get_platform_ratings(stock_code: str, *, refresh: bool = False) -> dict[str, Any]:
    code = str(stock_code or "").strip()
    if not re.fullmatch(r"\d{1,6}", code):
        raise ValueError("请输入有效的A股股票代码")
    code = code.zfill(6)
    now = time.time()
    with _cache_lock:
        cached = _cache.get(code)
        if not refresh and cached and now - cached[0] < _CACHE_TTL_SECONDS:
            return cached[1]

    # Queries are on-demand; run the independent public sources together so the
    # slower endpoint does not add its full timeout after the other one finishes.
    with ThreadPoolExecutor(max_workers=5) as pool:
        sina_future = pool.submit(_fetch_sina, code)
        eastmoney_future = pool.submit(_fetch_eastmoney, code)
        star_future = pool.submit(_fetch_stockstar, code)
        ths_future = pool.submit(_fetch_ths, code)
        cninfo_future = pool.submit(_fetch_cninfo, code)
        sina = sina_future.result()
        eastmoney = eastmoney_future.result()
        stockstar = star_future.result()
        ths = ths_future.result()
        cninfo = cninfo_future.result()
    providers = [
        sina,
        eastmoney,
        stockstar,
        _hibor_search(code),
        ths,
        cninfo,
    ]
    payload = {
        "success": True,
        "code": code,
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "providers": providers,
        "notice": "评级和研报保留来源原始口径，不合成为统一评分；巨潮卡片展示公司公告原文，不是券商评级。空结果表示未检索到或来源暂不可访问，慧博入口也不代表系统已取得其研报内容。",
    }
    with _cache_lock:
        _cache[code] = (now, payload)
    return payload
