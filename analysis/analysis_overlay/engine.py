"""overlay 引擎：调用 LLM（依赖注入）→ 抽 JSON → 校验 → 重试/回退；merge 叠加到 panel。"""
from __future__ import annotations

import copy
import datetime as _dt
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return _dt.datetime.now(_CN_TZ)

from typing import Any, Callable, Dict, List, Optional, Tuple

from analysis.analysis_overlay.prompt import build_overlay_prompt, extract_overlay_json
from analysis.analysis_overlay.schema import TIERS, validate_overlay
from analysis.report_quality import evaluate_overlay

LlmCaller = Callable[[str], Tuple[bool, str]]

# overlay 产物里需要透传给前端/合并的字段
_PASS_FIELDS = ("great_divide_override", "risks", "panel_insights", "buy_zones", "narrative_override")


def _default_llm_caller(prompt: str) -> Tuple[bool, str]:
    """默认 caller：薄封装既有 LLMAnalyzer（用 requests 调 DeepSeek）。无 key 时返回 (False, 原因)。"""
    from analysis.llm_service import LLMAnalyzer
    ok, text, _tokens = LLMAnalyzer().interpret_stock_markdown({
        "prompt": prompt,
        "max_tokens": 900,
        "response_format": {"type": "json_object"},
    })
    return bool(ok), str(text)


def _now_iso(now_iso: Optional[str]) -> str:
    return now_iso if now_iso else _cn_now().isoformat(timespec="seconds")


def _unavailable(tier: str, reason: str, now_iso: Optional[str]) -> Dict[str, Any]:
    return {
        "data_status": "unavailable",
        "last_updated": _now_iso(now_iso),
        "reviewed": False,
        "tier": tier,
        "great_divide_override": None,
        "risks": [],
        "panel_insights": {},
        "buy_zones": None,
        "narrative_override": None,
        "reason": reason,
    }


def _looks_unconfigured(text: str) -> bool:
    t = text or ""
    return ("未配置" in t) or ("API Key" in t) or ("api key" in t.lower())


def _success(obj: Dict[str, Any], tier: str, now_iso: Optional[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "data_status": "fresh",
        "last_updated": _now_iso(now_iso),
        "reviewed": True,
        "tier": tier,
        "reason": None,
    }
    for f in _PASS_FIELDS:
        out[f] = obj.get(f)
    if out.get("risks") is None:
        out["risks"] = []
    if out.get("panel_insights") is None:
        out["panel_insights"] = {}
    return out


def build_overlay(
    panel: Dict[str, Any],
    payload: Dict[str, Any],
    tier: str,
    *,
    llm_caller: Optional[LlmCaller] = None,
    retries: int = 1,
    now_iso: Optional[str] = None,
) -> Dict[str, Any]:
    """生成 overlay。lite 不调 LLM；medium/deep 调用 + 校验 + 至多 retries 次重试，全失败回退。"""
    return _unavailable(tier if tier in TIERS else "medium", "third_party_ai_judgment_disabled", now_iso)


def merge_overlay(panel: Dict[str, Any], overlay: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """返回 panel 深拷贝，叠加已审阅 overlay 的 agent 字段（punchline 覆盖 + 逐人 insight）。"""
    merged = copy.deepcopy(panel or {})
    if not overlay or not overlay.get("reviewed"):
        return merged
    gd_override = overlay.get("great_divide_override") or {}
    punchline = gd_override.get("punchline")
    if punchline and isinstance(merged.get("great_divide"), dict):
        merged["great_divide"]["punchline"] = punchline
    insights = overlay.get("panel_insights") or {}
    for analyst in merged.get("analysts", []) or []:
        if analyst.get("id") in insights:
            analyst["insight"] = insights[analyst["id"]]
    return merged
