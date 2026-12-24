"""Fetch official policy/regulatory headlines from primary government sources.

Only records linked from the publishers' own websites are counted as collected
items. This module deliberately does not ingest social posts or media summaries.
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
from urllib.parse import urljoin, urlparse

from webui.services.http_client import request_text


_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
_DATE_RE = re.compile(r"(?:20\d{2})\s*(?:[-/.年])\s*\d{1,2}\s*(?:[-/.月])\s*\d{1,2}\s*日?")
_TAG_RE = re.compile(r"<[^>]+>")
_SOURCES: tuple[dict[str, str], ...] = (
    {
        "key": "gov_cn", "name": "中国政府网", "tier": "中央政府官网 · 一级原文",
        "url": "https://www.gov.cn/zhengce/zuixin/", "feed_url": "https://www.gov.cn/zhengce/zuixin/ZUIXINZHENGCE.json",
        "format": "json", "kind": "正式政策文件",
        "record_type": "policy", "record_label": "正式政策",
        "allowed_domain": "gov.cn", "require_date": "true",
        "pattern": r"/zhengce/(?:[^/?#]+/)*content_[^/?#]+\.htm(?:l)?(?:[?#]|$)",
    },
    {
        "key": "gov_cn_economic_meetings", "name": "中国政府网·经济会议", "tier": "中央政府官网 · 会议通报",
        "url": "https://www.gov.cn/yaowen/liebiao/", "feed_url": "https://www.gov.cn/yaowen/liebiao/YAOWENLIEBIAO.json",
        "format": "json", "kind": "中央经济会议通报",
        "record_type": "macro_meeting", "record_label": "经济会议通报 · 宏观背景",
        "allowed_domain": "gov.cn", "require_date": "true",
        "pattern": r"/yaowen/liebiao/(?:[^/?#]+/)*content_[^/?#]+\.htm(?:l)?(?:[?#]|$)",
        "title_pattern": r"中央经济工作会议|中央政治局.*(?:经济|形势)|国务院.*常务会议|中央财经委员会|宏观经济|国民经济运行",
    },
    {
        "key": "ndrc", "name": "国家发展改革委", "tier": "行业主管部门官网 · 一级原文",
        "url": "https://zfxxgk.ndrc.gov.cn/web/dirlist.jsp", "kind": "发展改革政策",
        "record_type": "policy", "record_label": "发展改革政策",
        "allowed_domain": "ndrc.gov.cn",
        "pattern": r"(?:iteminfo\.jsp\?id=|/xxgk/zcfb/)",
    },
    {
        "key": "miit", "name": "工业和信息化部", "tier": "行业主管部门官网 · 一级原文",
        "url": "https://www.miit.gov.cn/zwgk/index.html", "kind": "产业与制造业政策",
        "record_type": "policy", "record_label": "产业政策",
        "allowed_domain": "miit.gov.cn",
        "pattern": r"/zwgk/(?:zcwj|wjgs)/.*(?:\.html|\.shtml)(?:[?#]|$)",
    },
    {
        "key": "csrc", "name": "中国证监会", "tier": "资本市场监管官网 · 一级原文",
        "url": "https://www.csrc.gov.cn/csrc/c100028/common_list.shtml", "kind": "资本市场监管政策/公告",
        "record_type": "policy", "record_label": "资本市场监管",
        "allowed_domain": "csrc.gov.cn",
        "pattern": r"/csrc/c\d+/c\d+/content\.shtml(?:[?#]|$)",
    },
    {
        "key": "nbs_economic_releases", "name": "国家统计局·经济数据发布", "tier": "国家统计数据官方发布",
        "url": "https://www.stats.gov.cn/sj/zxfb/", "kind": "宏观经济统计数据发布",
        "record_type": "macro_data", "record_label": "宏观统计数据 · 背景",
        "allowed_domain": "stats.gov.cn",
        "pattern": r"/sj/zxfb/(?:[^/?#]+/)*t\d{8}_\d+\.html(?:[?#]|$)",
        "title_pattern": r"国民经济|经济运行|国内生产总值|GDP|采购经理指数|工业生产|工业增加值|固定资产投资|社会消费品零售|居民消费价格|生产者价格|进出口|能源生产|规模以上工业企业",
        "require_date": "true",
    },
    {
        "key": "pbc_monetary_meetings", "name": "中国人民银行·货币政策委员会", "tier": "中央银行官网 · 货币政策委员会",
        "url": "https://www.pbc.gov.cn/zhengcehuobisi/125207/3870933/3870936/index.html", "kind": "货币政策委员会例会通报",
        "record_type": "macro_meeting", "record_label": "货币政策会议 · 宏观背景",
        "allowed_domain": "pbc.gov.cn",
        "pattern": r"/zhengcehuobisi/.+/(?:index\.html|\d+\.html)(?:[?#]|$)",
        "title_pattern": r"货币政策委员会.*(?:例会|会议)|(?:例会|会议).*货币政策委员会",
        "require_date": "true",
    },
    {
        "key": "mof_policy", "name": "财政部·政策发布", "tier": "国务院组成部门官网 · 财政政策原文",
        "url": "https://www.mof.gov.cn/zhengwuxinxi/zhengcefabu/", "kind": "财政政策与财税文件",
        "record_type": "policy", "record_label": "财政与财税政策",
        "allowed_domain": "mof.gov.cn",
        "pattern": r"/(?:[^/?#]+/)*[^/?#]+\.html?(?:[?#]|$)",
        "require_date": "true",
    },
    {
        "key": "mofcom_policy", "name": "商务部·政策发布", "tier": "国务院组成部门官网 · 商贸政策原文",
        "url": "https://www.mofcom.gov.cn/zcfb/", "kind": "内外贸与产业贸易政策",
        "record_type": "policy", "record_label": "商务与贸易政策",
        "allowed_domain": "mofcom.gov.cn",
        "pattern": r"/(?:[^/?#]+/)*[^/?#]+\.html?(?:[?#]|$)",
        "require_date": "true",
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

    def cached_snapshot(self) -> dict[str, Any]:
        """Read the last policy-feed result without requesting official sites."""
        with self._lock:
            cache = dict(self._cache)
        ts = cache.get("ts") or 0
        return {
            "payload": cache.get("payload"),
            "age_seconds": max(0, int(time.time() - float(ts))) if ts else None,
            "ttl_seconds": self.ttl_seconds,
        }

    def _fetch_source(self, source: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        checked_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        meta = {
            "key": source["key"], "platform": source["name"], "tier": source["tier"],
            "url": source["url"], "kind": source["kind"], "count": 0,
            "status": "unavailable", "checked_at": checked_at, "error": "",
        }
        try:
            fetch_url = source.get("feed_url", source["url"])
            is_json = source.get("format") == "json"
            page = request_text(
                fetch_url,
                headers={"User-Agent": _UA, "Accept": "application/json,text/html,*/*" if is_json else "text/html,*/*"},
                timeout=8, encoding="utf-8", errors="replace", retries=1,
            )
            flat_text = ""
            if is_json:
                records = json.loads(page)
                if not isinstance(records, list):
                    raise ValueError("official JSON feed is not a list")
                anchors = [
                    {"href": str(row.get("URL") or ""), "title": [str(row.get("TITLE") or "")],
                     "published": str(row.get("DOCRELPUBTIME") or ""), "position": 0}
                    for row in records if isinstance(row, dict)
                ]
            else:
                parser = _AnchorParser()
                parser.feed(page)
                # Keep raw offsets: collapsing whitespace would shift dates into neighboring rows.
                flat_text = "".join(parser.flow)
                anchors = parser.anchors
            items: list[dict[str, Any]] = []
            seen_urls: set[str] = set()
            parsed_url = urlparse(source["url"])
            for anchor in anchors:
                raw_title = anchor.get("title") or ""
                if isinstance(raw_title, list):
                    raw_title = "".join(str(part) for part in raw_title)
                title = _clean_title(str(raw_title))
                href = str(anchor.get("href") or "").strip()
                if len(title) < 9 or title in _NAV_TITLES or not href or href.lower().startswith(("javascript:", "mailto:")):
                    continue
                absolute = urljoin(source["url"], href)
                target = urlparse(absolute)
                target_host = (target.hostname or "").lower()
                allowed_domain = source.get("allowed_domain", (parsed_url.hostname or "")).lower()
                if target.scheme not in {"http", "https"} or not (target_host == allowed_domain or target_host.endswith("." + allowed_domain)):
                    continue
                target_ref = target.path + ("?" + target.query if target.query else "")
                if not re.search(source["pattern"], target_ref, re.I):
                    continue
                title_pattern = source.get("title_pattern")
                if title_pattern and not re.search(title_pattern, title, re.I):
                    continue
                dedupe_url = target._replace(fragment="").geturl().rstrip("/")
                if dedupe_url in seen_urls:
                    continue
                position = int(anchor.get("position") or 0)
                following = " ".join(flat_text[position:position + 120].split())
                nearby = " ".join(flat_text[max(0, position - 120):position + 180].split())
                published = (
                    _normalize_date(str(anchor.get("published") or ""))
                    or _normalize_date(following)
                    or _normalize_date(nearby)
                )
                if source.get("require_date") == "true" and not published:
                    continue
                seen_urls.add(dedupe_url)
                record_type = source.get("record_type", "policy")
                if record_type == "macro_meeting":
                    stage, stage_basis = "会议通报/宏观方向线索", "官方会议目录标题线索；不等于正式政策文件或已生效措施"
                elif record_type == "macro_data":
                    stage, stage_basis = "宏观统计数据发布", "统计发布元数据；需阅读原文核对口径、时期及修订，不直接映射个股涨跌"
                else:
                    stage, stage_basis = _policy_stage(title)
                verification = "官方列表原始链接；会议/数据分类按官方栏目与标题识别"
                if record_type == "policy":
                    verification = "官网列表原始链接；政策效力及适用范围待阅读原文"
                items.append({
                    "id": f"{source['key']}:{target.path}:{target.query}",
                    "title": title[:220], "summary": "",
                    "platform": source["name"], "source": source["name"],
                    "source_tier": source["tier"], "source_kind": source["kind"],
                    "record_type": record_type, "record_label": source.get("record_label", source["kind"]),
                    "source_scope": "macro_context" if record_type in {"macro_meeting", "macro_data"} else "official_policy",
                    "url": absolute, "publish_date": published,
                    "collected_at": checked_at, "stage": stage,
                    "stage_basis": stage_basis, "verification": verification,
                    "is_official_original": True,
                })
                if len(items) >= self.per_source_limit:
                    break
            meta["count"] = len(items)
            meta["status"] = "ok" if items else "empty"
            return items, meta
        except Exception as exc:  # network/source failures are surfaced, not represented as zero records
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
            "note": "条数是本次从各官网列表页实际提取的记录数，不代表官网总发布量。经济会议仅作宏观方向线索，统计发布需核对数据时期和口径；两者都不会自动作为个股利好/利空依据。正式政策的适用范围与生效时间仍需核对原文。",
        }
        with self._lock:
            self._cache = {"ts": now, "payload": payload}
        return payload
