"""Multi-source, provider-neutral company and market-message adapter.

Only existing project collectors are used here. The adapter preserves provider
and publication-time provenance, keeps undated items explicitly undated, and
does not attach generic market headlines to a stock without a name/sector hit.
"""
from __future__ import annotations

import hashlib
import io
import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from data_store.data_acquisition_adapter import AcquisitionBatch
from analysis.news_data_cleaner import normalize_record_date


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _local_direction_from_facts(code: str, title: Any, summary: Any) -> str | None:
    """Do not infer stock direction from prose keywords or provider labels.

    Article facts remain available for display and future structured rules.
    Until a separately reviewed fact-to-direction contract exists, prose alone
    cannot create a score.
    """
    return None


def _sentiment_audit_metadata(provider_label: Any) -> dict[str, Any]:
    """Retain the provider's raw label for audit, without treating it as fact."""
    return {
        "sentiment_provenance": "direction_not_inferred_from_prose",
        "provider_sentiment_raw": _clean(provider_label) or None,
    }


def _publication_time(row: dict[str, Any]) -> tuple[str | None, str]:
    invalid_status = None
    for key in ("published_at", "publish_time", "date", "notice_date", "raw_date", "time", "post_time"):
        value = _clean(row.get(key))
        if not value:
            continue
        normalized, status, _error = normalize_record_date(value)
        if status == "valid":
            return normalized, "reported"
        if status in {"invalid", "future"}:
            invalid_status = status
    return None, invalid_status or "missing"


_MAX_AGE_DAYS = {
    "performance": 220,
    "risk_regulatory": 45,
    "shareholder_capital": 45,
    "restructuring": 45,
    "dividend_financing": 45,
    "industry_policy": 45,
    "order_operations": 45,
    "research": 45,
    "general": 45,
}


def _request_as_of(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw_value = _clean(value)
    if raw_value.isdigit() and len(raw_value) == 8:
        raw_value = f"{raw_value[:4]}-{raw_value[4:6]}-{raw_value[6:8]}"
    normalized, status, _error = normalize_record_date(raw_value)
    if status != "valid" or not normalized:
        return None
    try:
        return date.fromisoformat(normalized[:10])
    except ValueError:
        return None


def _category(event_type: str, title: str) -> str:
    text = title.casefold()
    groups = (
        ("risk_regulatory", ("立案", "处罚", "监管", "问询", "诉讼", "仲裁", "风险提示", "异常波动", "退市", "违规", "调查")),
        ("shareholder_capital", ("减持", "增持", "回购", "质押", "解禁", "股权转让", "员工持股", "股权激励")),
        ("performance", ("业绩预告", "业绩快报", "净利润", "扣非", "营收", "亏损", "预增", "预减", "年报", "季报")),
        ("order_operations", ("中标", "订单", "合同", "产能", "投产", "停产", "提价", "降价", "合作协议", "供货")),
        ("restructuring", ("重组", "并购", "收购", "资产注入", "控制权", "重大资产")),
        ("dividend_financing", ("分红", "派息", "定增", "配股", "可转债", "融资", "募资")),
        ("industry_policy", ("国务院", "证监会", "央行", "发改委", "工信部", "政策", "办法", "意见", "规划", "指导")),
    )
    for name, words in groups:
        if any(word.casefold() in text for word in words):
            return name
    return "research" if event_type == "research_report" else "general"


def _stable_hash(title: str, published_at: str | None, event_type: str, url: str | None) -> str:
    normalized = re.sub(r"[\W_]+", "", title).casefold()
    date_key = (published_at or "")[:10]
    # Without a publication date, keep distinct source links instead of
    # collapsing unrelated same-title items into a single undated event.
    link_key = "" if date_key else _clean(url).casefold()
    return hashlib.sha256(f"{normalized}|{date_key}|{link_key}|{event_type}".encode("utf-8")).hexdigest()


def _verified_cninfo_quarterly_metrics(title: str, text: str, code: str) -> dict[str, Any]:
    """Extract printed year-over-year cells from an issuer-verified quarterly PDF."""
    if "季度报告" not in _clean(title) or code not in str(text or ""):
        return {}
    start = str(text or "").find("主要财务数据")
    if start < 0:
        start = str(text or "").find("主要会计数据和财务指标")
    if start < 0:
        return {}
    section = str(text)[start:start + 6000]
    cell_pattern = re.compile(r"(?<![\w])(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|不适用|--|—)(?![\w])")

    def year_over_year(label_pattern: str) -> tuple[float | None, float | None]:
        match = re.search(label_pattern, section)
        if not match:
            return None, None
        cells = cell_pattern.findall(section[match.end():match.end() + 400])
        if len(cells) < 4:
            return None, None

        def numeric(value: str) -> float | None:
            if value in {"不适用", "--", "—"}:
                return None
            try:
                result = float(value.replace(",", ""))
            except (TypeError, ValueError, OverflowError):
                return None
            return result if math.isfinite(result) else None

        # Quarterly value, quarter YoY, YTD value, YTD YoY. Keep the two
        # horizons separate; these values do not themselves imply direction.
        return numeric(cells[1]), numeric(cells[3])

    quarter_revenue, ytd_revenue = year_over_year(r"营业收入")
    quarter_profit, ytd_profit = year_over_year(r"归属于上市公司股东的净\s*利润")
    _quarter_cashflow, ytd_cashflow = year_over_year(r"经营活动产生的现金流量\s*净额")
    metrics = {
        key: value for key, value in (
            ("quarter_revenue_yoy_pct", quarter_revenue),
            ("ytd_revenue_yoy_pct", ytd_revenue),
            ("quarter_net_profit_yoy_pct", quarter_profit),
            ("ytd_net_profit_yoy_pct", ytd_profit),
            ("ytd_operating_cashflow_yoy_pct", ytd_cashflow),
        ) if value is not None
    }
    period = re.search(r"(20\d{2})年(?:第)?([一二三四1-4])季度报告", _clean(title))
    if period:
        quarter = {"一": "Q1", "二": "Q2", "三": "Q3", "四": "Q4"}.get(
            period.group(2), f"Q{period.group(2)}",
        )
        metrics["report_period"] = f"{period.group(1)}-{quarter}"
    if metrics:
        metrics["basis"] = "official_cninfo_quarterly_report_pdf"
    return metrics


class PublicNewsDataAdapter:
    source_id = "public_news"
    datasets = frozenset({"stock_related_news"})

    def acquire(self, dataset: str, request: dict[str, Any]) -> AcquisitionBatch:
        if dataset != "stock_related_news":
            return AcquisitionBatch(self.source_id, dataset, "unsupported", error="dataset_not_supported")

        from data_store.stock_universe import require_current_stock_universe
        code = require_current_stock_universe(request.get("code"), request.get("name") or "")
        limit = max(1, min(30, int(request.get("per_source_limit", 20))))
        requested_sources = request.get("source_ids")
        if requested_sources is not None:
            if not isinstance(requested_sources, (list, tuple, set)) or not requested_sources:
                raise ValueError("source_ids_must_be_a_nonempty_list")
            requested_sources = {str(value).strip() for value in requested_sources if str(value).strip()}
            known_sources = {
                "sina_eastmoney_stock_news", "sina_stock_news", "eastmoney_stock_news",
                "10jqka_stock_news", "company_announcements",
                "cninfo_company_announcements", "research_reports", "market_flash",
                "sector_news", "market_hot_news",
            }
            if not requested_sources or not requested_sources <= known_sources:
                raise ValueError("source_ids_contains_unknown_provider")
        captured_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
        requested_as_of = request.get("as_of")
        as_of_date = (
            _request_as_of(requested_as_of)
            if requested_as_of is not None
            else datetime.now(ZoneInfo("Asia/Shanghai")).date()
        )
        if as_of_date is None:
            return AcquisitionBatch(self.source_id, dataset, "error", error="invalid_as_of_date")
        from analysis.news_sentiment_collector import NewsProviderAdapter

        # Use separate collector instances so its mutable normalization state is
        # not shared between parallel requests.
        def stock_call(method: str, count: int):
            collector = NewsProviderAdapter(code)
            collector.company_name = name or None
            collector._load_related_keywords()
            return getattr(collector, method)(count) or []

        sector_names = [
            _clean(value) for value in (request.get("sector_names") or [])
            if _clean(value) and _clean(value).lower() not in {"unknown", "n/a", "未知"}
        ]
        name = _clean(request.get("name") or request.get("stock_name"))
        can_fetch_sector = requested_sources is None or bool(
            requested_sources & {"sector_news", "market_hot_news", "market_flash"}
        )
        if not sector_names and request.get("include_sector", True) and can_fetch_sector:
            try:
                from analysis import sector_api
                raw_boards = sector_api.get_stock_boards(code) or []
                sector_names = [
                    _clean(item.get("name") or item.get("board_name") or item.get("sector_name"))
                    if isinstance(item, dict) else _clean(item)
                    for item in raw_boards
                ]
                sector_names = list(dict.fromkeys(item for item in sector_names if item))[:5]
            except Exception:
                sector_names = []

        # Best-effort company name lookup is isolated from all feeds.
        if not name and (requested_sources is None or "10jqka_stock_news" not in requested_sources):
            try:
                collector = NewsProviderAdapter(code)
                collector._load_company_name()
                name = _clean(collector.company_name)
            except Exception:
                name = ""

        jobs: list[tuple[str, str, str, Any]] = [
            ("sina_stock_news", "news", "direct", lambda: stock_call("_scrape_sina_news", limit)),
            ("eastmoney_stock_news", "news", "direct", lambda: stock_call("_scrape_eastmoney_news", limit)),
            ("10jqka_stock_news", "news", "direct", lambda: stock_call("_fallback_news_tonghuashun", limit)),
            ("company_announcements", "announcement", "direct", lambda: stock_call("get_latest_announcements", limit)),
            ("cninfo_company_announcements", "announcement", "direct", lambda: self._cninfo_announcements(code, limit, as_of_date)),
            ("research_reports", "research_report", "direct", lambda: stock_call("get_research_reports", min(limit, 15))),
            ("market_flash", "market_flash", "theme", lambda: stock_call("_fallback_flash_news", limit)),
        ]
        if sector_names:
            jobs.append(("sector_news", "sector_news", "board", lambda: self._sector_news(sector_names, limit)))
            jobs.append(("market_hot_news", "market_hot_news", "theme", lambda: self._market_hot_news(limit * 2)))
        if requested_sources is not None:
            # Keep the former combined source ID usable for existing callers.
            if "sina_eastmoney_stock_news" in requested_sources:
                jobs.append((
                    "sina_eastmoney_stock_news", "news", "direct",
                    lambda: stock_call("_scrape_news", limit),
                ))
            jobs = [job for job in jobs if job[0] in requested_sources]

        source_rows: list[tuple[str, str, str, list[dict[str, Any]]]] = []
        source_status: dict[str, dict[str, Any]] = {}
        source_errors: dict[str, str] = {}
        accepted_by_source: dict[str, int] = {}
        exclusions_by_source: dict[str, dict[str, int]] = {}

        def exclude(source_id: str, reason: str) -> None:
            reasons = exclusions_by_source.setdefault(source_id, {})
            reasons[reason] = reasons.get(reason, 0) + 1

        with ThreadPoolExecutor(max_workers=min(7, len(jobs)), thread_name_prefix="news-source") as pool:
            future_map = {
                pool.submit(fetch): (source_id, event_type, tier)
                for source_id, event_type, tier, fetch in jobs
            }
            for future in as_completed(future_map):
                source_id, event_type, tier = future_map[future]
                try:
                    rows = [dict(row) for row in (future.result() or []) if isinstance(row, dict)]
                    source_status[source_id] = {
                        "status": "ready" if rows else "empty",
                        "records": len(rows),
                        "fetched_records": len(rows),
                        "accepted_records": 0,
                        "excluded_records": 0,
                        "fetch_attempted": True,
                        "empty_reason": "no_matching_records" if not rows else None,
                    }
                except Exception as exc:
                    rows = []
                    source_errors[source_id] = f"{type(exc).__name__}: {exc}"
                    source_status[source_id] = {
                        "status": "error", "records": 0, "fetched_records": 0,
                        "accepted_records": 0, "excluded_records": 0,
                        "error": source_errors[source_id],
                    }
                source_rows.append((source_id, event_type, tier, rows))

        official_notice_hashes = set()
        for source_id, event_type, _tier, provider_rows in source_rows:
            if source_id != "cninfo_company_announcements":
                continue
            for raw in provider_rows:
                title = _clean(raw.get("title"))
                published_at, publication_status = _publication_time(raw)
                if title and publication_status == "reported":
                    official_notice_hashes.add(
                        _stable_hash(title, published_at, event_type, raw.get("url"))
                    )

        tokens = [token.casefold() for token in [code, name, *sector_names] if token]
        related_tokens = []
        try:
            collector = NewsProviderAdapter(code)
            collector._load_related_keywords()
            related_tokens = [
                _clean(value).casefold() for value in collector.related_keywords
                if _clean(value) and len(_clean(value)) >= 4
            ]
        except Exception:
            related_tokens = []
        merged: dict[str, dict[str, Any]] = {}
        excluded_by_validity = {
            "missing_publication_date": 0,
            "invalid_publication_date": 0,
            "future_of_requested_as_of": 0,
            "outside_category_validity_window": 0,
        }
        for source_id, event_type, tier, rows in source_rows:
            for raw in rows:
                title = _clean(raw.get("title"))
                summary = _clean(raw.get("summary") or raw.get("content") or raw.get("description"))
                if not title:
                    exclude(source_id, "missing_title")
                    continue
                text = f"{title} {summary}".casefold()
                # Search results can contain homonyms and unrelated stories.
                # Keep these two provider feeds only when the ticker, full
                # issuer name, or a configured long-form related entity is
                # explicitly present; the THS push endpoint itself is global.
                ths_page_relation = (
                    source_id == "10jqka_stock_news"
                    and raw.get("relation_evidence") == "10jqka_stock_page_company_match"
                )
                if source_id in {
                    "sina_eastmoney_stock_news", "sina_stock_news", "eastmoney_stock_news",
                    "10jqka_stock_news",
                }:
                    stock_codes = raw.get("stock_codes") or []
                    has_structured_code = any(
                        re.sub(r"\D", "", str(value))[-6:] == code
                        for value in stock_codes if value
                    ) if isinstance(stock_codes, (list, tuple, set)) else False
                    if not (
                        ths_page_relation
                        or
                        has_structured_code
                        or code.casefold() in text
                        or (name and name.casefold() in text)
                        or any(token in text for token in related_tokens)
                    ):
                        exclude(source_id, "unrelated_to_stock")
                        continue
                # General market streams are only retained when directly linked
                # to this company or one of its known sectors.
                if event_type in {"market_flash", "market_hot_news"} and not any(token in text for token in tokens):
                    exclude(source_id, "unrelated_to_stock_or_sector")
                    continue
                published_at, publication_status = _publication_time(raw)
                actual_event_type = (
                    raw.get("event_type")
                    if source_id == "10jqka_stock_news"
                    and raw.get("event_type") in {"news", "announcement", "research_report"}
                    else event_type
                )
                actual_tier = tier
                if event_type in {"market_flash", "market_hot_news"}:
                    if code.casefold() in text or (name and name.casefold() in text):
                        actual_event_type, actual_tier = "news", "direct"
                    else:
                        actual_event_type, actual_tier = "sector_news", "board"
                category = _category(actual_event_type, title)
                if publication_status == "missing":
                    excluded_by_validity["missing_publication_date"] += 1
                    exclude(source_id, "missing_publication_date")
                    continue
                if publication_status in {"invalid", "future"} or not published_at:
                    excluded_by_validity["invalid_publication_date"] += 1
                    exclude(source_id, "invalid_publication_date")
                    continue
                try:
                    publication_date = date.fromisoformat(published_at[:10])
                except ValueError:
                    excluded_by_validity["invalid_publication_date"] += 1
                    exclude(source_id, "invalid_publication_date")
                    continue
                if publication_date > as_of_date:
                    excluded_by_validity["future_of_requested_as_of"] += 1
                    exclude(source_id, "future_of_requested_as_of")
                    continue
                if (as_of_date - publication_date).days > _MAX_AGE_DAYS.get(category, 45):
                    excluded_by_validity["outside_category_validity_window"] += 1
                    exclude(source_id, "outside_category_validity_window")
                    continue
                accepted_by_source[source_id] = accepted_by_source.get(source_id, 0) + 1
                hash_title = title
                # Eastmoney prepends the ticker's short name to company notices;
                # CNINFO's official title omits it. Normalize only when an
                # issuer-code-scoped CNINFO row confirms the same dated event.
                if source_id == "company_announcements":
                    prefix = re.match(r"^[^:：]{1,32}[:：]\s*(.+)$", title)
                    if prefix:
                        candidate_title = prefix.group(1).strip()
                        candidate_hash = _stable_hash(
                            candidate_title, published_at, actual_event_type, raw.get("url")
                        )
                        if candidate_hash in official_notice_hashes:
                            hash_title = candidate_title
                normalized_hash = _stable_hash(hash_title, published_at, actual_event_type, raw.get("url"))
                item = merged.get(normalized_hash)
                provider_sentiment = raw.get("sentiment")
                sentiment = None
                relation_evidence = _clean(raw.get("relation_evidence"))
                relation_reason = f"{actual_event_type}:{category}"
                if relation_evidence:
                    relation_reason += f"; relation_evidence={relation_evidence}"
                raw_source = _clean(raw.get("source"))
                if raw_source.casefold() in {"", "unknown", "n/a", "none", "未知"}:
                    raw_source = {
                        "sina_eastmoney_stock_news": "资讯聚合源未提供原始媒体名称",
                        "sina_stock_news": "新浪财经",
                        "eastmoney_stock_news": "东方财富资讯搜索",
                        "10jqka_stock_news": "同花顺个股页",
                        "company_announcements": "东方财富公告聚合（未提供公告发布主体）",
                        "research_reports": "研报检索接口（未提供原始机构）",
                        "market_flash": "市场快讯聚合（未提供原始媒体名称）",
                        "sector_news": "板块资讯聚合（未提供原始媒体名称）",
                        "market_hot_news": "市场热点聚合（未提供原始媒体名称）",
                    }.get(source_id, f"来源未提供（{source_id}）")
                source_label = (
                    f"{raw_source} / 同花顺个股页"
                    if source_id == "10jqka_stock_news" and raw_source != "同花顺个股页"
                    else raw_source
                )
                row = {
                    "title": title,
                    "source_excerpt": summary or None,
                    "source_excerpt_kind": (
                        "cninfo_pdf_text" if source_id == "cninfo_company_announcements" and summary and raw.get("body_status") == "extracted"
                        else "eastmoney_search_excerpt_unverified" if source_id == "eastmoney_stock_news" and summary and raw.get("content_status") == "indexed_excerpt"
                        else "adapter_summary_unverified" if summary else None
                    ),
                    "url": _clean(raw.get("url")) or None,
                    "source": source_label,
                    "published_at": published_at,
                    "published_at_status": publication_status,
                    "tier": actual_tier,
                    "relation_reason": relation_reason,
                    "sentiment": sentiment,
                    "content_hash": normalized_hash,
                    "event_type": actual_event_type,
                    "event_category": category,
                    "captured_at": captured_at,
                    "source_ids": [source_id],
                    "metadata": {
                        **_sentiment_audit_metadata(provider_sentiment),
                        "scope": "direct" if actual_tier == "direct" else "sector",
                        "raw_publication_time": _clean(raw.get("raw_date") or raw.get("date") or raw.get("publish_time") or raw.get("time")) or None,
                        "captured_at": captured_at,
                        "cleaning_status": raw.get("cleaning_status"),
                        "body_status": raw.get("body_status"),
                        "body_bytes": raw.get("body_bytes"),
                        "body_text_sha256": raw.get("body_text_sha256"),
                        "body_text_chars": raw.get("body_text_chars"),
                        "issuer_stock_code": raw.get("issuer_stock_code"),
                        "report_period": raw.get("report_period"),
                        "verified_financial_metrics": raw.get("verified_financial_metrics"),
                        "official_url": _clean(raw.get("url")) if source_id == "cninfo_company_announcements" else None,
                        "issuer_name": raw.get("institution"),
                        "publisher": raw_source,
                        "index_provider": raw.get("source_platform"),
                        "content_status": raw.get("content_status"),
                        "article_id": raw.get("article_id"),
                        "as_of": as_of_date.isoformat(),
                    },
                    "source_metadata_by_id": {
                        source_id: {
                            **_sentiment_audit_metadata(provider_sentiment),
                            "raw_publication_time": _clean(raw.get("raw_date") or raw.get("date") or raw.get("publish_time") or raw.get("time")) or None,
                            "captured_at": captured_at,
                            "cleaning_status": raw.get("cleaning_status"),
                            "url": _clean(raw.get("url")) or None,
                            "official_url": _clean(raw.get("url")) if source_id == "cninfo_company_announcements" else None,
                            "title": title,
                            "body_status": raw.get("body_status"),
                            "body_bytes": raw.get("body_bytes"),
                            "body_text_sha256": raw.get("body_text_sha256"),
                            "body_text_chars": raw.get("body_text_chars"),
                            "issuer_stock_code": raw.get("issuer_stock_code"),
                            "report_period": raw.get("report_period"),
                            "verified_financial_metrics": raw.get("verified_financial_metrics"),
                            "issuer_name": raw.get("institution"),
                            "publisher": raw_source,
                            "index_provider": raw.get("source_platform"),
                            "content_status": raw.get("content_status"),
                            "article_id": raw.get("article_id"),
                        }
                    },
                    "raw": raw,
                }
                if item is None:
                    merged[normalized_hash] = row
                else:
                    if source_id not in item["source_ids"]:
                        item["source_ids"].append(source_id)
                    item.setdefault("source_metadata_by_id", {})[source_id] = {
                        "raw_publication_time": _clean(raw.get("raw_date") or raw.get("date") or raw.get("publish_time") or raw.get("time")) or None,
                        "captured_at": captured_at,
                        "cleaning_status": raw.get("cleaning_status"),
                        "url": _clean(raw.get("url")) or None,
                        "official_url": _clean(raw.get("url")) if source_id == "cninfo_company_announcements" else None,
                        "title": title,
                        # Preserve official-PDF extraction lineage when this
                        # record is merged with an aggregator duplicate. The
                        # excerpt alone is not enough to audit how the source
                        # was verified after persistence.
                        "body_status": raw.get("body_status"),
                        "body_text_sha256": raw.get("body_text_sha256"),
                        "body_text_chars": raw.get("body_text_chars"),
                        "issuer_stock_code": raw.get("issuer_stock_code"),
                        "report_period": raw.get("report_period"),
                        "verified_financial_metrics": raw.get("verified_financial_metrics"),
                        "issuer_name": raw.get("institution"),
                        "publisher": raw_source,
                        "index_provider": raw.get("source_platform"),
                        "content_status": raw.get("content_status"),
                        "article_id": raw.get("article_id"),
                    }
                    if source_id == "cninfo_company_announcements":
                        # An aggregator duplicate may have created this row first.
                        # Promote the official issuer identity and PDF lineage into
                        # the record-level metadata used by downstream verification.
                        item.setdefault("metadata", {}).update({
                            key: value for key, value in {
                                "issuer_stock_code": raw.get("issuer_stock_code"),
                                "official_url": _clean(raw.get("url")) or None,
                                "body_status": raw.get("body_status"),
                                "body_bytes": raw.get("body_bytes"),
                                "body_text_sha256": raw.get("body_text_sha256"),
                                "body_text_chars": raw.get("body_text_chars"),
                                "captured_at": captured_at,
                                "report_period": raw.get("report_period"),
                                "verified_financial_metrics": raw.get("verified_financial_metrics"),
                            }.items() if value not in (None, "")
                        })
                    if not item.get("published_at") and published_at:
                        item["published_at"] = published_at
                        item["published_at_status"] = publication_status
                    excerpt_priority = {
                        "cninfo_pdf_text": 3,
                        "eastmoney_search_excerpt_unverified": 2,
                        "adapter_summary_unverified": 1,
                    }
                    incoming_kind = row.get("source_excerpt_kind")
                    current_kind = item.get("source_excerpt_kind")
                    if excerpt_priority.get(incoming_kind, 0) > excerpt_priority.get(current_kind, 0):
                        item["source_excerpt"] = row.get("source_excerpt")
                        item["source_excerpt_kind"] = incoming_kind
                    if source_id == "cninfo_company_announcements":
                        item["url"] = row["url"] or item.get("url")
                        item["title"] = row["title"]
                    elif not item.get("url") and row["url"]:
                        item["url"] = row["url"]
                    item["source"] = " / ".join(dict.fromkeys([*item["source"].split(" / "), row["source"]]))

        for source_id, status in source_status.items():
            fetched = int(status.get("fetched_records") or 0)
            accepted = accepted_by_source.get(source_id, 0)
            status["accepted_records"] = accepted
            status["excluded_records"] = max(0, fetched - accepted)
            status["exclusion_reasons"] = exclusions_by_source.get(source_id, {})
            if fetched and not accepted and status.get("status") == "ready":
                status["status"] = "filtered_empty"
                status["empty_reason"] = "all_records_filtered"

        records = sorted(
            merged.values(),
            key=lambda item: (item.get("published_at") or "", item.get("tier") or ""),
            reverse=True,
        )[:max(80, limit * 8)]
        if records:
            status = "partial" if source_errors else "ready"
        else:
            status = "unavailable" if source_errors else "empty"
        return AcquisitionBatch(
            self.source_id, dataset, status, records,
            metadata={
                "code": code, "name": name or None, "sector_names": sector_names,
                "captured_at": captured_at, "as_of": as_of_date.isoformat(),
                "source_status": source_status, "source_errors": source_errors,
                "publication_time_missing_count": excluded_by_validity["missing_publication_date"],
                "publication_time_invalid_count": excluded_by_validity["invalid_publication_date"],
                "excluded_by_validity": excluded_by_validity,
                "dedupe_policy": "normalized_title+publication_date+event_type",
                "scope_policy": "company_or_sector_match_required_for_market_streams",
                "rumor_streams": "excluded_from_verified_news_adapter",
                "record_limit": max(80, limit * 8),
            },
            error=None if records else "all_message_sources_empty",
        )

    @staticmethod
    def _cninfo_announcements(code: str, limit: int, as_of_date: date | None = None) -> list[dict[str, Any]]:
        """Fetch issuer-code-verified disclosures from the official CNINFO endpoint."""
        from webui.services.platform_rating_service import _fetch_cninfo

        payload = _fetch_cninfo(code)
        if not isinstance(payload, dict):
            raise RuntimeError("cninfo_response_invalid")
        if payload.get("status") == "unavailable":
            raise RuntimeError("cninfo_public_endpoint_unavailable")
        if payload.get("status") != "ok":
            return []
        records: list[dict[str, Any]] = []
        requested_limit = max(1, int(limit))
        for item in payload.get("items") or []:
            if not isinstance(item, dict):
                continue
            title = _clean(item.get("title"))
            if not title:
                continue
            published_at, publication_status = _publication_time(item)
            if publication_status != "reported" or not published_at:
                continue
            if as_of_date and date.fromisoformat(published_at[:10]) > as_of_date:
                continue
            records.append({
                "title": title,
                "date": published_at,
                "url": item.get("report_url"),
                "source": "巨潮资讯网",
                "institution": item.get("institution"),
                "issuer_stock_code": code,
                "event_type": "announcement",
                "relation_evidence": "cninfo_exact_issuer_code",
            })
            if len(records) >= requested_limit:
                break
        if not records:
            return records

        # Fetch only issuer-scoped official PDFs, in parallel and only when
        # their publication date is within the requested point-in-time cutoff.
        def enrich(record: dict[str, Any]) -> dict[str, Any]:
            result = dict(record)
            result["body_status"] = "unavailable"
            published, status = _publication_time(result)
            if as_of_date and published and date.fromisoformat(published[:10]) > as_of_date:
                result["body_status"] = "after_as_of_not_fetched"
                return result
            url = _clean(result.get("url"))
            host = (urlparse(url).hostname or "").lower()
            if host != "static.cninfo.com.cn":
                result["body_status"] = "non_official_pdf_host"
                return result
            try:
                import requests
                from pypdf import PdfReader

                response = requests.get(url, timeout=(2, 6), headers={"User-Agent": "Mozilla/5.0"})
                response.raise_for_status()
                result["body_bytes"] = len(response.content)
                if not response.content.startswith(b"%PDF"):
                    result["body_status"] = "non_pdf_payload"
                    return result
                if len(response.content) > 15 * 1024 * 1024:
                    result["body_status"] = "pdf_over_size_limit"
                    return result
                reader = PdfReader(io.BytesIO(response.content), strict=False)
                text = " ".join((page.extract_text() or "") for page in reader.pages[:12])
                text = _clean(text)[:12000]
                result["body_text_chars"] = len(text)
                if len(text) < 120:
                    result["body_status"] = "pdf_text_layer_unavailable"
                    return result
                if code not in text:
                    result["body_status"] = "text_extracted_but_ticker_not_in_pdf"
                    result["body_text_chars"] = len(text)
                    return result
                result["summary"] = text[:4000]
                result["body_status"] = "extracted"
                result["body_text_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
                metrics = _verified_cninfo_quarterly_metrics(result.get("title") or "", text, code)
                if metrics:
                    result["verified_financial_metrics"] = metrics
                    result["report_period"] = metrics.get("report_period")
            except Exception as exc:
                result["body_status"] = f"fetch_or_parse_error:{type(exc).__name__}"
            return result

        with ThreadPoolExecutor(max_workers=min(6, len(records)), thread_name_prefix="cninfo-pdf") as pool:
            records = list(pool.map(enrich, records))
        return records

    @staticmethod
    def _sector_news(sectors: list[str], limit: int) -> list[dict[str, Any]]:
        from analysis.sector_hot_news_collector import SectorNewsCollector
        return SectorNewsCollector().get_top_news_by_sectors(
            sectors, per_sector_limit=min(12, limit), total_limit=min(40, len(sectors) * limit),
        ) or []

    @staticmethod
    def _market_hot_news(limit: int) -> list[dict[str, Any]]:
        from analysis.global_hot_news_collector import GlobalHotNewsCollector
        rows = GlobalHotNewsCollector().get_top_news(limit=min(60, limit)) or []
        # The project has no verification workflow for user-generated forum
        # posts; do not mix Xueqiu community items into factual news evidence.
        return [row for row in rows if _clean(row.get("source")) not in {"雪球", "xueqiu"}]
