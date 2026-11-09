"""News-backed A-share candidates for the quick-review homepage.

The candidate universe comes from the public Eastmoney popularity list already
used by the market-intelligence service. Per-stock headlines are fetched from
Eastmoney's individual-stock news search through AKShare. This is a discovery
queue for research, not a buy/sell recommendation or a prediction.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable


logger = logging.getLogger(__name__)

_POSITIVE_TERMS = (
    "中标", "签订合同", "重大合同", "订单", "增持", "回购", "获批", "批准", "业绩预增",
    "净利润增长", "扭亏为盈", "新高", "突破", "投产", "战略合作", "收购", "重组",
)
_NEGATIVE_TERMS = (
    "立案", "处罚", "退市", "减持", "预亏", "亏损", "净利润下降", "诉讼", "违规",
    "风险提示", "暴雷", "下修", "终止", "事故", "被调查", "质押", "违约",
)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _published_at(value: Any) -> dt.datetime | None:
    raw = _text(value)
    if not raw:
        return None
    try:
        return dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%m-%d %H:%M"):
            try:
                parsed = dt.datetime.strptime(raw, fmt)
                if fmt == "%m-%d %H:%M":
                    parsed = parsed.replace(year=dt.datetime.now().year)
                return parsed
            except ValueError:
                continue
    return None


class NewsReviewCandidatesService:
    """Build and cache a small, explainable queue of stocks with fresh news."""

    def __init__(
        self,
        market_intelligence: Any,
        *,
        ttl_seconds: int = 900,
        candidate_limit: int = 12,
        news_days: int = 7,
        news_fetcher: Callable[[str], Any] | None = None,
    ) -> None:
        self.market_intelligence = market_intelligence
        self.ttl_seconds = max(60, int(ttl_seconds))
        self.candidate_limit = max(1, min(30, int(candidate_limit)))
        self.news_days = max(1, min(30, int(news_days)))
        self.news_fetcher = news_fetcher or self._fetch_stock_news
        self._lock = threading.Lock()
        self._payload: dict[str, Any] = {
            "status": "idle", "items": [], "updated_at": None,
            "reason": "点击刷新，从人气候选股中查找近期个股消息。",
        }
        self._updated_ts = 0.0
        self._building = False

    @staticmethod
    def _fetch_stock_news(code: str) -> Any:
        import akshare as ak

        return ak.stock_news_em(symbol=code)

    def get(self, *, refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            stale = time.time() - self._updated_ts >= self.ttl_seconds
            if not self._building and (refresh or stale or self._payload.get("status") == "idle"):
                self._building = True
                self._payload = {
                    **self._payload,
                    "status": "running",
                    "reason": "正在读取公开人气榜，并查询每只候选股的个股新闻。",
                }
                threading.Thread(target=self._build, name="news-review-candidates", daemon=True).start()
            return dict(self._payload)

    def _seed_candidates(self) -> list[dict[str, Any]]:
        # Query the public ranking/quote path directly. In particular, do not
        # call MarketIntelligenceService.load(): its general-purpose dashboard
        # may attempt an optional Tushare capital-flow fallback.
        hot_rows = self.market_intelligence.fetch_hot_rank(
            limit=self.candidate_limit, include_inflow=False
        )
        gainers: list[dict[str, Any]] = []
        if len(hot_rows) < self.candidate_limit:
            try:
                gainers = self.market_intelligence.fetch_eastmoney_clist(
                    "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23", fid="f3",
                    limit=self.candidate_limit - len(hot_rows),
                )
            except Exception:
                gainers = []
        # Popularity/gainers are only discovery seeds. Any potential card still
        # needs stock-specific, fresh news returned by the separate news search.
        sources = [
            ("eastmoney.hot_stocks", hot_rows),
            ("eastmoney.top_gainers", gainers),
        ]
        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()
        for source, rows in sources:
            for row in rows:
                code = _text(row.get("code"))
                name = _text(row.get("name"))
                if len(code) != 6 or not code.isdigit() or code in seen or not name:
                    continue
                seen.add(code)
                candidates.append({
                    "code": code,
                    "name": name,
                    "seed_source": "东方财富人气榜" if source.endswith("hot_stocks") else "东方财富涨幅榜",
                    "industry": _text(row.get("industry")),
                    "change_pct": row.get("change_pct"),
                    "price": row.get("price"),
                })
                if len(candidates) >= self.candidate_limit:
                    return candidates
        return candidates

    def _read_one(self, candidate: dict[str, Any]) -> dict[str, Any]:
        code = candidate["code"]
        df = self.news_fetcher(code)
        if df is None or getattr(df, "empty", True):
            return {**candidate, "news": []}
        now = dt.datetime.now()
        cutoff = now - dt.timedelta(days=self.news_days)
        items: list[dict[str, Any]] = []
        name = re.sub(r"^(?:\*?ST|N|C)+", "", _text(candidate.get("name")), flags=re.I)
        # AKShare stock_news_em returns Chinese column labels; defensive aliases
        # allow the adapter to tolerate harmless upstream schema changes.
        aliases = {
            "title": ("新闻标题", "title", "标题"),
            "content": ("新闻内容", "content", "摘要"),
            "time": ("发布时间", "publish_time", "date"),
            "source": ("文章来源", "source", "mediaName"),
            "url": ("新闻链接", "url", "链接"),
        }
        for _, row in df.head(20).iterrows():
            record = row.to_dict() if hasattr(row, "to_dict") else dict(row)
            value = lambda key: next((_text(record.get(col)) for col in aliases[key] if _text(record.get(col))), "")
            published = value("time")
            parsed_time = _published_at(published)
            if not parsed_time or parsed_time < cutoff or parsed_time > now + dt.timedelta(days=1):
                continue
            title = value("title")
            if not title:
                continue
            content = value("content")
            # Eastmoney's search can return cross-stock tables that merely list
            # this code among dozens of symbols. Keep articles that identify the
            # company or its full code in the headline so the card is stock-led.
            code_in_title = re.search(rf"(?<!\d){re.escape(code)}(?!\d)", title) is not None
            if name not in title and not code_in_title:
                continue
            text = f"{title} {content}"
            positive = [term for term in _POSITIVE_TERMS if term in text]
            negative = [term for term in _NEGATIVE_TERMS if term in text]
            items.append({
                "title": title[:180], "summary": content[:320], "time": published,
                "source": value("source") or "东方财富新闻搜索",
                "url": value("url"),
                "positive_terms": positive[:4], "risk_terms": negative[:4],
            })
        return {**candidate, "news": items}

    @staticmethod
    def _score(candidate: dict[str, Any]) -> tuple[int, str, str]:
        news = candidate.get("news") or []
        positive = sorted({term for item in news for term in item["positive_terms"]})
        negative = sorted({term for item in news for term in item["risk_terms"]})
        newest = max((_published_at(item.get("time")) for item in news), default=None)
        age_hours = max(0, (dt.datetime.now() - newest).total_seconds() / 3600) if newest else 168
        recency = max(0, 50 - int(age_hours * 1.5))
        volume = min(20, len(news) * 5)
        evidence = min(15, (len(positive) + len(negative)) * 3)
        score = max(0, min(100, 15 + recency + volume + evidence))
        if positive and negative:
            clue = "利好与风险信号并存，需看原文"
        elif negative:
            clue = "出现风险关键词，优先核查原文"
        elif positive:
            clue = "出现积极事件关键词，需核查原文"
        else:
            clue = "有近期公司新闻，情绪未能明确判断"
        return score, clue, ("、".join(negative or positive) if (negative or positive) else "")

    def _build(self) -> None:
        started = time.monotonic()
        errors: list[str] = []
        try:
            seeds = self._seed_candidates()
            if not seeds:
                result = {
                    "status": "empty", "items": [], "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
                    "reason": "公开人气榜暂时没有返回候选股；可以稍后刷新。",
                    "source": "东方财富人气榜 + 东方财富个股新闻（AKShare）",
                }
            else:
                fetched: list[dict[str, Any]] = []
                with ThreadPoolExecutor(max_workers=3, thread_name_prefix="stock-news") as pool:
                    tasks = {pool.submit(self._read_one, row): row for row in seeds}
                    for future in as_completed(tasks):
                        candidate = tasks[future]
                        try:
                            fetched.append(future.result())
                        except Exception as exc:
                            errors.append(f"{candidate['code']}: {type(exc).__name__}")
                items = []
                for candidate in fetched:
                    if not candidate.get("news"):
                        continue
                    score, clue, keywords = self._score(candidate)
                    candidate.update({"news_score": score, "news_clue": clue, "signal_terms": keywords})
                    candidate["news"].sort(key=lambda item: _published_at(item.get("time")) or dt.datetime.min, reverse=True)
                    candidate["news"] = candidate["news"][:3]
                    items.append(candidate)
                items.sort(key=lambda item: (item["news_score"], item["news"][0].get("time", "")), reverse=True)
                result = {
                    "status": "ready" if items else "empty", "items": items,
                    "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
                    "reason": ("候选仅表示近期出现公司标题匹配的个股消息，按消息新鲜度、数量和关键词线索作透明排序；请打开原文核实，不代表买入建议。"
                               if items else "候选池里的股票近 7 天没有匹配到个股新闻。可以稍后刷新，或使用全市场快讯作背景参考。"),
                    "source": "东方财富人气榜 + 东方财富个股新闻（AKShare）",
                    "candidate_pool_size": len(seeds),
                    "news_matched_count": len(items),
                    "errors": errors[:8],
                }
            result["elapsed_seconds"] = round(time.monotonic() - started, 2)
            with self._lock:
                self._payload = result
                self._updated_ts = time.time()
        except Exception as exc:
            logger.warning("News-backed review candidate refresh failed: %s", exc)
            with self._lock:
                self._payload = {
                    "status": "error", "items": [],
                    "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
                    "reason": "消息候选暂时不可用。请检查公开行情源网络，稍后重试。",
                    "source": "东方财富人气榜 + 东方财富个股新闻（AKShare）",
                    "errors": [type(exc).__name__],
                }
                self._updated_ts = time.time()
        finally:
            with self._lock:
                self._building = False
