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
MEDIA_SOURCE_MARKERS = (
    "新华社", "证券时报", "中国证券报", "上海证券报", "证券日报", "中国经营网",
    "财新", "第一财经", "财联社", "央广网", "每日经济新闻", "21世纪经济报道",
)
SOCIAL_SOURCE_MARKERS = ("雪球", "股吧", "微博", "贴吧", "抖音", "小红书", "论坛", "微信群", "群聊")
RUMOR_MARKERS = ("网传", "传闻", "据传", "小道消息", "小作文", "网曝", "网友称", "未经核实", "疑似")


def classify_news_evidence(title: str = "", summary: str = "", source: str = "", url: str = "", *, record_kind: str = "news", official_original_verified: bool = False) -> dict:
    """Return a source tier and a cautious claim status for one news item."""
    title = str(title or "")
    summary = str(summary or "")
    source = str(source or "")
    url = str(url or "")
    text = " ".join((title, summary))
    host = (urlparse(url).hostname or "").lower()

    official_host = any(host == suffix or host.endswith("." + suffix) for suffix in OFFICIAL_HOST_SUFFIXES)

    # The collector's "announcement" category is not proof that an item came
    # from the issuer or a statutory disclosure site. Require an official host
    # and extracted original text before it can support a directional claim.
    if record_kind == "announcement":
        if official_host and official_original_verified and len(summary.strip()) >= 120:
            return {
                "source_level": "官方/法定披露来源",
                "verification_status": "官方原文已提取并核验发行代码",
                "is_verified": True,
                "can_drive_directional_conclusion": True,
                "reason": "官方披露 PDF 原文可读，正文含目标证券代码并保留来源链接。",
            }
        return {
            "source_level": "官方/法定披露来源" if official_host else "未验证公告聚合来源",
            "verification_status": "官方原文待复核" if official_host else "公告来源待核",
            "is_verified": official_host,
            "can_drive_directional_conclusion": False,
            "reason": (
                "链接指向官方披露域名，但当前没有通过发行代码核验的公告原文；不能据标题判断方向。"
                if official_host else
                "公告分类本身不能证明来源；链接不是已识别的官方披露域名，不能作为方向性依据。"
            ),
        }

    if any(marker in text for marker in RUMOR_MARKERS) or any(marker in source for marker in SOCIAL_SOURCE_MARKERS):
        return {
            "source_level": "民间/社交来源",
            "verification_status": "传闻待核",
            "is_verified": False,
            "can_drive_directional_conclusion": False,
            "reason": "当前材料含传闻措辞或来自社交/论坛渠道，尚无独立核实证据。",
        }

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
