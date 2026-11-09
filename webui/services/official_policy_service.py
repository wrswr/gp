"""Fetch official policy/regulatory headlines from primary government sources.

Only records linked from the publishers' own websites are counted as collected
items. This module deliberately does not ingest social posts or media summaries.
"""
from __future__ import annotations

import datetime as dt
import html
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

from webui.services.http_client import request_text


_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
_DATE_RE = re.compile(r"(?:20\d{2})\s*(?:[-/.年])\s*\d{1,2}\s*(?:[-/.月])\s*\d{1,2}\s*日?")
_TAG_RE = re.compile(r"<[^>]+>")
_SOURCES: tuple[dict[str, str], ...] = (
    {
        "key": "gov_cn", "name": "中国政府网", "tier": "中央政府官网 · 一级原文",
        "url": "https://www.gov.cn/zhengce/zuixin/", "kind": "政策原文",
        # Restrict matches to the policy section; the homepage contains old
        # legal notices and social-media links that are not current policies.
        "pattern": r"/zhengce/(?:[^/?#]+/)*content_[^/?#]+\.htm(?:l)?(?:[?#]|$)",
    },
    {
        "key": "ndrc", "name": "国家发展改革委", "tier": "行业主管部门官网 · 一级原文",
        "url": "https://zfxxgk.ndrc.gov.cn/web/dirlist.jsp", "kind": "政策原文",
        "pattern": r"(?:iteminfo\.jsp\?id=|/xxgk/zcfb/)",
    },
    {
        "key": "miit", "name": "工业和信息化部", "tier": "行业主管部门官网 · 一级原文",
        "url": "https://www.miit.gov.cn/zwgk/index.html", "kind": "政策原文",
        "pattern": r"/zwgk/(?:zcwj|wjgs)/.*(?:\.html|\.shtml)(?:[?#]|$)",
    },
    {
        "key": "csrc", "name": "中国证监会", "tier": "资本市场监管官网 · 一级原文",
        "url": "https://www.csrc.gov.cn/csrc/c100028/common_list.shtml", "kind": "监管政策/公告",
        "pattern": r"/csrc/c\d+/c\d+/content\.shtml(?:[?#]|$)",
    },
)
_NAV_TITLES = {"首页", "网站首页", "更多", "下一页", "上一页", "English", "无障碍", "适老版"}


class _AnchorParser(HTMLParser):
    """Extract anchors plus nearby list text without adding an HTML dependency."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.flow: list[str] = []
        self.active: dict[str, Any] | None = None
        self.anchors: list[dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"li", "tr", "p", "div"}:
            self.flow.append(" ")
        if tag == "a":
            self.active = {"href": dict(attrs).get("href") or "", "title": []}

    def handle_data(self, data: str) -> None:
        if not data:
            return
        self.flow.append(data)
        if self.active is not None:
            self.active["title"].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.active is not None:
            self.active["position"] = len("".join(self.flow))
            self.active["title"] = " ".join("".join(self.active["title"]).split())
            self.anchors.append(self.active)
            self.active = None
        elif tag in {"li", "tr", "p", "div"}:
            self.flow.append(" ")


def _normalize_date(value: str) -> str | None:
    match = _DATE_RE.search(value or "")
    if not match:
        return None
    digits = re.findall(r"\d+", match.group(0))
    if len(digits) < 3:
        return None
    try:
        return dt.date(int(digits[0]), int(digits[1]), int(digits[2])).isoformat()
    except ValueError:
        return None


def _policy_stage(title: str) -> tuple[str, str]:
    text = title or ""
    if any(word in text for word in ("征求意见", "公开征求", "意见稿", "草案")):
        return "征求意见阶段", "由标题关键词识别；需打开原文核对"
    if any(word in text for word in ("实施细则", "配套细则", "实施办法", "实施方案", "申报指南", "操作指南", "名单", "清单")):
        return "配套/执行信息", "由标题关键词识别；不等同于政策已产生经营效果"
    if any(word in text for word in ("常务会议", "会议审议", "会议部署", "会议指出", "会议强调")):
        return "会议/方向信号", "会议标题线索；不等同于正式文件"
    if any(word in text for word in ("条例", "办法", "规定", "通知", "意见", "规划", "决定", "公告", "规章")):
        return "正式文件/公告候选", "由标题关键词识别；以原文的成文与施行信息为准"
    return "官方信息（阶段待核）", "需打开原文确认文件性质、施行时间和适用对象"


def _clean_title(value: str) -> str:
    title = html.unescape(_TAG_RE.sub(" ", value or ""))
    return " ".join(title.replace("\u3000", " ").split()).strip(" ·|—-：:")


class OfficialPolicyService:
    """Cached, source-labelled snapshots from official policy list pages."""

    def __init__(self, ttl_seconds: int = 300, per_source_limit: int = 12) -> None:
        self.ttl_seconds = max(30, int(ttl_seconds))
        self.per_source_limit = max(1, min(int(per_source_limit), 30))
        self._lock = threading.RLock()
        self._cache: dict[str, Any] = {"ts": 0.0, "payload": None}

    def _fetch_source(self, source: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        checked_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        meta = {
            "key": source["key"], "platform": source["name"], "tier": source["tier"],
            "url": source["url"], "kind": source["kind"], "count": 0,
            "status": "unavailable", "checked_at": checked_at, "error": "",
        }
        try:
            page = request_text(
                source["url"], headers={"User-Agent": _UA, "Accept": "text/html,*/*"},
                timeout=8, encoding="utf-8", errors="replace", retries=1,
            )
            parser = _AnchorParser()
            parser.feed(page)
            # Keep the raw character offsets: anchor positions were measured
            # against this uncollapsed stream. Collapsing whitespace first can
            # shift the slice into a neighboring list row and mislabel dates.
            flat_text = "".join(parser.flow)
            items: list[dict[str, Any]] = []
            seen: set[str] = set()
            parsed_url = urlparse(source["url"])
            for anchor in parser.anchors:
                title = _clean_title(str(anchor.get("title") or ""))
                href = str(anchor.get("href") or "").strip()
                if len(title) < 9 or title in _NAV_TITLES or not href or href.lower().startswith(("javascript:", "mailto:")):
                    continue
                absolute = urljoin(source["url"], href)
                target = urlparse(absolute)
                if target.scheme not in {"http", "https"} or target.netloc.lower() != parsed_url.netloc.lower():
                    continue
                if not re.search(source["pattern"], target.path + ("?" + target.query if target.query else ""), re.I):
                    continue
                if title in seen:
                    continue
                seen.add(title)
                position = int(anchor.get("position") or 0)
                nearby = " ".join(flat_text[max(0, position - 120):position + 180].split())
                published = _normalize_date(nearby)
                stage, stage_basis = _policy_stage(title)
                items.append({
                    "id": f"{source['key']}:{target.path}:{target.query}",
                    "title": title[:220], "summary": "",
                    "platform": source["name"], "source": source["name"],
                    "source_tier": source["tier"], "source_kind": source["kind"],
                    "url": absolute, "publish_date": published,
                    "collected_at": checked_at, "stage": stage,
                    "stage_basis": stage_basis,
                    "verification": "官网列表原始链接；政策效力及适用范围待阅读原文",
                    "is_official_original": True,
                })
                if len(items) >= self.per_source_limit:
                    break
            meta["count"] = len(items)
            meta["status"] = "ok" if items else "empty"
            return items, meta
        except Exception as exc:  # network source failures are surfaced, not represented as zero records
            meta["error"] = str(exc)[:240]
            return [], meta

    def load(self, force_refresh: bool = False) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            cached = self._cache.get("payload")
            if not force_refresh and cached and now - float(self._cache.get("ts") or 0) < self.ttl_seconds:
                return cached
        items: list[dict[str, Any]] = []
        statuses: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=len(_SOURCES)) as pool:
            for source_items, status in pool.map(self._fetch_source, _SOURCES):
                items.extend(source_items)
                statuses.append(status)
        items.sort(key=lambda item: (item.get("publish_date") or "", item.get("collected_at") or ""), reverse=True)
        payload = {
            "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "items": items, "sources": statuses,
            "total_count": len(items),
            "official_link_count": sum(1 for item in items if item.get("is_official_original")),
            "note": "条数是本次从各官网列表页实际提取的记录数；不代表该官网总发布量。阶段由标题规则初标，需以原文核实。",
        }
        with self._lock:
            self._cache = {"ts": now, "payload": payload}
        return payload
