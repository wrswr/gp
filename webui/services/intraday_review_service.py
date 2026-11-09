"""Cached, on-demand evidence collection for intraday review (alerts only)."""
from __future__ import annotations

import datetime as dt
import threading
import time
from pathlib import Path
from typing import Any


class IntradayReviewService:
    """Collect event evidence off the request thread and cache it briefly."""

    TTL_SECONDS = 180

    def __init__(self, project_root: Path, policy_service: Any, market_service: Any) -> None:
        self.project_root = Path(project_root)
        self.policy_service = policy_service
        self.market_service = market_service
        self._lock = threading.RLock()
        self._cache: dict[str, dict[str, Any]] = {}
        self._refreshing: set[str] = set()

    def snapshot(self, code: str, *, name: str = "", industry: str = "") -> dict[str, Any]:
        now = time.time()
        with self._lock:
            cached = self._cache.get(code)
            if not cached or now - float(cached.get("cached_at") or 0) >= self.TTL_SECONDS:
                if code not in self._refreshing:
                    self._refreshing.add(code)
                    threading.Thread(
                        target=self._refresh, args=(code, name, industry), daemon=True,
                        name=f"intraday-evidence-{code}",
                    ).start()
            if cached:
                payload = dict(cached)
                payload.pop("cached_at", None)
                payload["event_status"] = "ready" if now - float(cached.get("cached_at") or 0) < self.TTL_SECONDS else "refreshing_stale"
                return payload
        return {"event_status": "refreshing", "evidence": [], "industry_market": {}, "updated_at": None}

    def _refresh(self, code: str, name: str, industry: str) -> None:
        try:
            from analysis.news_sentiment_collector import NewsSentimentCollector

            collector = NewsSentimentCollector(code)
            announcements: list[dict[str, Any]] = []
            news: list[dict[str, Any]] = []
            errors: list[str] = []
            try:
                announcements = collector.get_latest_announcements(limit=12) or []
            except Exception as exc:  # noqa: BLE001
                errors.append(f"公告源：{str(exc)[:120]}")
            try:
                news = collector.get_latest_news(limit=15) or []
            except Exception as exc:  # noqa: BLE001
                errors.append(f"个股资讯源：{str(exc)[:120]}")

            policy_items: list[dict[str, Any]] = []
            try:
                policy_payload = self.policy_service.load()
                policy_items = policy_payload.get("items") or []
            except Exception as exc:  # noqa: BLE001
                errors.append(f"政策源：{str(exc)[:120]}")

            market_payload: dict[str, Any] = {}
            try:
                market_payload = self.market_service.load()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"行业/市场源：{str(exc)[:120]}")

            resolved_industry = industry.strip()
            boards: list[str] = []
            try:
                from analysis.sector_api import get_stock_boards, get_stock_sector_info
                info = get_stock_sector_info(code) or {}
                resolved_industry = resolved_industry or str(info.get("sector_name") or info.get("industry") or "").strip()
                boards = [str(value).strip() for value in (get_stock_boards(code, limit=8) or []) if str(value).strip()]
                name = name or str(info.get("stock_name") or "").strip()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"行业映射：{str(exc)[:120]}")

            evidence: list[dict[str, Any]] = []
            for row in announcements:
                evidence_item = self._normalize(row, "公司公告", default_source="东方财富公告")
                if evidence_item:
                    evidence_item["date_status"] = "近 14 日" if self._is_recent(evidence_item, 14) else "超出近期范围/日期待核"
                    self._tag_event_direction(evidence_item)
                    evidence.append(evidence_item)
            for row in news:
                if str(row.get("scope") or "").lower() == "market":
                    continue
                evidence_item = self._normalize(row, "公司资讯", default_source="个股资讯")
                if evidence_item:
                    if not self._is_recent(evidence_item, 7):
                        continue
                    evidence_item["date_status"] = "近 7 日"
                    self._tag_event_direction(evidence_item)
                    evidence.append(evidence_item)

            identity_terms = [code, name, resolved_industry, *boards]
            identity_terms = [term for term in identity_terms if len(term) >= 2]
            for row in policy_items:
                title = str(row.get("title") or "")
                if identity_terms and any(term in title for term in identity_terms):
                    evidence_item = self._normalize(row, "政策", default_source="政策原文")
                    if evidence_item:
                        if not self._is_recent(evidence_item, 90):
                            continue
                        evidence_item["date_status"] = "近 90 日"
                        self._tag_event_direction(evidence_item)
                        evidence.append(evidence_item)

            market = market_payload.get("eastmoney") if isinstance(market_payload.get("eastmoney"), dict) else {}
            industry_market = self._match_industry_market(market.get("industry_boards") or [], resolved_industry, boards)
            # Only include an industry news item when it explicitly names the
            # identified industry/board and contains a supply-chain/event term.
            chain_terms = ("上游", "下游", "供应链", "原材料", "涨价", "降价", "停产", "限产", "订单", "需求", "产能", "出口", "关税")
            for row in (market_payload.get("eastmoney_news") or []) + (market_payload.get("ths_news") or []) + (market_payload.get("sina_news") or []):
                title = str(row.get("title") or "")
                if (resolved_industry and resolved_industry in title or any(board in title for board in boards)) and any(term in title for term in chain_terms):
                    evidence_item = self._normalize(row, "行业/产业链线索", default_source="市场资讯")
                    if evidence_item:
                        if not self._is_recent(evidence_item, 7):
                            continue
                        evidence_item["date_status"] = "近 7 日"
                        self._tag_event_direction(evidence_item)
                        evidence_item["verification_note"] = "行业关键词关联；上下游关系需以公司公告/定期报告核对"
                        evidence.append(evidence_item)

            evidence = self._dedupe(evidence)
            payload = {
                "event_status": "ready" if evidence or industry_market else "no_matching_evidence",
                "evidence": evidence[:20],
                "industry_market": industry_market,
                "industry": resolved_industry,
                "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "source_errors": errors[:5],
                "event_note": "仅收录可追溯来源；标题相关不等于已核实因果。市场/行业消息须确认发布日期和原文。",
            }
            with self._lock:
                payload["cached_at"] = time.time()
                self._cache[code] = payload
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._cache[code] = {
                    "cached_at": time.time(), "event_status": "unavailable", "evidence": [],
                    "industry_market": {}, "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "source_errors": [str(exc)[:180]],
                }
        finally:
            with self._lock:
                self._refreshing.discard(code)

    @staticmethod
    def _normalize(row: dict[str, Any], category: str, *, default_source: str) -> dict[str, Any] | None:
        title = " ".join(str(row.get("title") or "").split())
        if not title:
            return None
        published = row.get("publish_date") or row.get("date") or row.get("publish_time") or ""
        return {
            "category": category,
            "title": title[:220],
            "summary": " ".join(str(row.get("summary") or "").split())[:300],
            "published_at": str(published)[:40],
            "source": str(row.get("source") or row.get("platform") or default_source)[:80],
            "url": str(row.get("url") or "")[:1000],
            "sentiment_hint": str(row.get("sentiment") or "")[:24],
        }

    @staticmethod
    def _tag_event_direction(item: dict[str, Any]) -> None:
        """Add a title-only screening tag; this is explicitly not NLP fact-checking."""
        if item.get("date_status") != "近 14 日" and item.get("category") == "公司公告":
            item["direction_hint"] = "日期待核，不计事件方向"
            item["direction_basis"] = "发布时间缺失或超出近期范围，不把该标题用于盘中方向校验"
            return
        title = str(item.get("title") or "")
        adverse = ("立案", "处罚", "退市", "诉讼", "仲裁", "预亏", "亏损", "下滑", "减少", "减持", "解禁", "违约", "事故", "停产", "终止", "被问询", "风险提示", "不确定性")
        favorable = ("预增", "增长", "中标", "签订合同", "重大合同", "获批", "投产", "订单", "政策支持", "补贴", "扩产", "涨价")
        neg = [word for word in adverse if word in title]
        pos = [word for word in favorable if word in title]
        if neg and pos:
            label, words = "方向冲突，需核验", neg + pos
        elif neg:
            label, words = "标题含风险词", neg
        elif pos:
            label, words = "标题含正向词", pos
        else:
            label, words = "方向待核验", []
        item["direction_hint"] = label
        item["direction_basis"] = "标题词初筛，不代表已确认事件影响" + (f"：{'、'.join(words[:4])}" if words else "")

    @staticmethod
    def _is_recent(item: dict[str, Any], days: int) -> bool:
        raw = str(item.get("published_at") or "").strip()
        if not raw:
            return False
        try:
            published = dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
        except ValueError:
            try:
                published = dt.date.fromisoformat(raw[:10])
            except ValueError:
                return False
        age = (dt.date.today() - published).days
        return 0 <= age <= days

    @staticmethod
    def _match_industry_market(rows: list[dict[str, Any]], industry: str, boards: list[str]) -> dict[str, Any]:
        terms = [industry, *boards]
        terms = [term for term in terms if len(term) >= 2]
        for row in rows:
            label = str(row.get("name") or row.get("industry") or row.get("board") or "")
            if terms and any(term in label or label in term for term in terms):
                raw = row.get("change_pct", row.get("pct_chg", row.get("change")))
                try:
                    change = float(raw)
                except (TypeError, ValueError):
                    change = None
                return {"name": label, "change_pct": change, "source": str(row.get("source") or "东方财富/腾讯行业板块")}
        return {}

    @staticmethod
    def _dedupe(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[tuple[str, str]] = set()
        result = []
        for row in rows:
            key = (row.get("category", ""), row.get("title", ""))
            if key not in seen:
                seen.add(key)
                result.append(row)
        result.sort(key=lambda row: str(row.get("published_at") or ""), reverse=True)
        return result
