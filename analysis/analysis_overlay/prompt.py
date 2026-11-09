"""overlay 提示构造 + LLM 返回的 JSON 抽取。"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional

# 各档要求 LLM 产出的字段说明（提示里展示，也与 schema.validate_overlay 对齐）
_TIER_FIELDS = {
    "medium": (
        '  "great_divide_override": {"punchline": "<一句可传播的多空金句，<=40 字>"},\n'
        '  "risks": ["<风险点1>", "<风险点2>", "<风险点3>"]'
    ),
    "deep": (
        '  "great_divide_override": {"punchline": "<一句可传播的多空金句，<=40 字>"},\n'
        '  "risks": ["<风险点1>", "<风险点2>", "<风险点3>"],\n'
        '  "panel_insights": {"<persona_id>": "<该投资人视角的一句点评>"},\n'
        '  "buy_zones": {"value": [], "growth": [], "technical": [], "youzi": []},\n'
        '  "narrative_override": "<2-3 句操盘总览：先给多空倾向，再给关键理由与买卖区间/仓位建议——必填，不可省略>"'
    ),
}


def _panel_digest(panel: Dict[str, Any]) -> str:
    """把 panel 关键信息压成提示用的紧凑摘要。"""
    c = panel.get("consensus") or {}
    gd = panel.get("great_divide") or {}
    bull = gd.get("bull") or {}
    bear = gd.get("bear") or {}
    lines = [
        f"- 共识温度：{c.get('score', '—')} / 100（{c.get('label', '—')}）；"
        f"多 {c.get('bull', 0)} · 观望 {c.get('neutral', 0)} · 空 {c.get('bear', 0)}",
        f"- 最强多头：{bull.get('name', '—')}（{bull.get('score', '—')}）；"
        f"最强空头：{bear.get('name', '—')}（{bear.get('score', '—')}）",
    ]
    analysts = panel.get("analysts") or []
    ordered = sorted(analysts, key=lambda a: a.get("score", 0))
    bot = ordered[:1]
    top = ordered[-1:] if ordered and ordered[-1].get("id") != (bot[0].get("id") if bot else None) else []
    lines.append("- 旗舰多头观点：" + "；".join(
        f"{a.get('name')}({a.get('id')})：{a.get('headline', '')}" for a in top) or "- 旗舰多头观点：无")
    lines.append("- 旗舰空头/谨慎观点：" + "；".join(
        f"{a.get('name')}({a.get('id')})：{a.get('headline', '')}" for a in bot) or "- 旗舰空头观点：无")
    inds = panel.get("indicators") or []
    fresh = [i for i in inds if i.get("data_status") != "unavailable"][:8]
    if fresh:
        lines.append("- 量化指标：" + "；".join(
            f"{i.get('label')} {i.get('value_text')}({i.get('signal')})" for i in fresh))
    return "\n".join(lines)


def build_overlay_prompt(panel: Dict[str, Any], payload: Dict[str, Any], tier: str) -> str:
    """构造"只返回 JSON"的覆盖层提示。tier ∈ {medium, deep}（lite 不调 LLM，不会进这里）。"""
    stock = (payload or {}).get("stock") or {}
    fields = _TIER_FIELDS.get(tier, _TIER_FIELDS["medium"])
    digest = _panel_digest(panel or {})
    reqs = [
        "只能依据上面给出的规则引擎数据；不得补充外部事实、行情、公告、产业链信息或未提供的数字。",
        "区分已给出的事实与推断；不确定时明确写‘现有数据不足，无法判断’，不得把推断写成事实。",
        "punchline 要短、有传播力，体现最强多头与最强空头的核心分歧。",
    ]
    if tier == "deep":
        reqs.append("panel_insights 的键必须用上面出现过的 persona_id（如 zhao / graham / buffett）。")
        reqs.append("narrative_override 必填、2-3 句，作为「AI 点评」正文先行展示：先概括多空倾向，再引用给定指标说明理由；不得给出数据中不存在的具体买卖价位、目标价、止损价或仓位建议。数据不足时明确说明不足。")
    reqs.append("**只返回 JSON，不要任何额外文字、不要 markdown 说明**。JSON 结构如下：")
    req_block = "\n".join(f"{i}. {r}" for i, r in enumerate(reqs, 1))
    return (
        f"你是一位资深 A 股操盘手。下面是「{stock.get('name', '')}（{stock.get('code', '')}）」"
        "的多空评审团规则引擎结论，请基于这些数据写一层点评覆盖。\n\n"
        f"【规则引擎结论】\n{digest}\n\n"
        "【要求】\n"
        f"{req_block}\n"
        "{\n"
        f"{fields}\n"
        "}\n"
    )


def extract_overlay_json(text: str) -> Optional[Dict[str, Any]]:
    """Extract the first complete overlay JSON object, tolerating prose and fences.

    Reasoning models sometimes wrap their final object in a ```JSON block or add
    a short preface. Scan balanced objects instead of greedily matching from the
    first opening brace to the last closing brace; invalid candidates are ignored.
    """
    if not text or not isinstance(text, str):
        return None
    candidates = []
    for block in re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.I):
        candidates.extend(_balanced_json_objects(block))
    candidates.extend(_balanced_json_objects(text))
    seen = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            result = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(result, dict) and (
            "great_divide_override" in result or "risks" in result
        ):
            return result
    return None


def _balanced_json_objects(text: str) -> list[str]:
    """Return complete top-level brace spans while respecting JSON strings."""
    objects = []
    start = None
    depth = 0
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                objects.append(text[start:index + 1])
                start = None
    return objects
