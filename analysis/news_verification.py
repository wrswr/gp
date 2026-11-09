"""Conservative source and claim-status labels for stock-related news.

These labels describe the evidence available to the application. They do not
claim to determine whether a rumor is true, and they do not create a trade
recommendation by themselves.
"""
from __future__ import annotations

from urllib.parse import urlparse


OFFICIAL_HOST_SUFFIXES = (
    "gov.cn", "csrc.gov.cn", "sse.com.cn", "szse.cn", "bse.cn",
    "cninfo.com.cn",
)
OFFICIAL_SOURCE_MARKERS = ("交易所公告", "监管公告", "证监会公告", "公司正式公告", "官方公告")
MEDIA_SOURCE_MARKERS = ("新华社", "证券时报", "中国证券报", "上海证券报", "财新", "第一财经", "财联社", "央广网")
SOCIAL_SOURCE_MARKERS = ("雪球", "股吧", "微博", "贴吧", "抖音", "小红书", "论坛", "微信群", "群聊")
RUMOR_MARKERS = ("网传", "传闻", "据传", "小道消息", "小作文", "网曝", "网友称", "未经核实", "疑似")


def classify_news_evidence(title: str = "", summary: str = "", source: str = "", url: str = "", *, record_kind: str = "news") -> dict:
    """Return a source tier and a cautious claim status for one news item."""
    title = str(title or "")
    summary = str(summary or "")
    source = str(source or "")
    url = str(url or "")
    text = " ".join((title, summary))
    host = (urlparse(url).hostname or "").lower()

    # Only rows from the structured company-announcement collector receive
    # this label; general news articles never use this shortcut.
    if record_kind == "announcement":
        return {
            "source_level": "上市公司公告采集源",
            "verification_status": "公告原文待核",
            "is_verified": True,
            "can_drive_directional_conclusion": True,
            "reason": "来自上市公司公告采集通道；仍需阅读公告原文，确认影响范围和实际金额。",
        }

    if any(marker in text for marker in RUMOR_MARKERS) or any(marker in source for marker in SOCIAL_SOURCE_MARKERS):
        return {
            "source_level": "民间/社交来源",
            "verification_status": "传闻待核",
            "is_verified": False,
            "can_drive_directional_conclusion": False,
            "reason": "当前材料含传闻措辞或来自社交/论坛渠道，尚无独立核实证据。",
        }

    official_host = any(host == suffix or host.endswith("." + suffix) for suffix in OFFICIAL_HOST_SUFFIXES)
    if official_host or any(marker in source for marker in OFFICIAL_SOURCE_MARKERS):
        return {
            "source_level": "官方/法定披露来源",
            "verification_status": "官方材料可核",
            "is_verified": True,
            "can_drive_directional_conclusion": True,
            "reason": "来源属于监管、交易所、法定信息披露平台或明确标注的官方公告。",
        }

    if any(marker in source for marker in MEDIA_SOURCE_MARKERS):
        return {
            "source_level": "专业媒体",
            "verification_status": "媒体单源报道",
            "is_verified": False,
            "can_drive_directional_conclusion": False,
            "reason": "专业媒体报道可作为线索；未找到官方材料或独立来源交叉印证前，不视为已证实事实。",
        }

    if not source and not url:
        return {
            "source_level": "来源缺失",
            "verification_status": "无法核验",
            "is_verified": False,
            "can_drive_directional_conclusion": False,
            "reason": "缺少来源名称和原文链接，无法核对消息。",
        }

    return {
        "source_level": "单一/未识别来源",
        "verification_status": "待交叉核实",
        "is_verified": False,
        "can_drive_directional_conclusion": False,
        "reason": "目前只有单一或未识别来源；官方未发布信息不等于消息为真或为假。",
    }
