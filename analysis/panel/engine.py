"""panel 聚合：裁决全部 persona → 共识 / 大分歧 / 流派。纯规则。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from analysis.panel.registry import SCHOOLS
from analysis.panel.rules import eval_school_default, resolve_rule, rule_input_coverage, score_to_signal
from analysis.panel.style import (
    classify_style, load_style_weights, school_style_weight,
)


def consensus_label(score: float) -> str:
    if score >= 65:
        return "强烈看多"
    if score >= 55:
        return "偏多"
    if score >= 45:
        return "中性"
    if score >= 35:
        return "偏空"
    return "强烈看空"


def lean_label(score: float) -> str:
    if score >= 55:
        return "偏多"
    if score >= 45:
        return "中性"
    return "偏空"


def evaluate_all(personas: List[Dict[str, Any]], features: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for p in personas:
        # stub 走流派默认 + 自身 key_metrics 微调（同流派成员因此分化）；旗舰走手写规则。
        if p["rule"] == "school_default":
            verdict = eval_school_default(features, p)
        else:
            verdict = resolve_rule(p["rule"], p["school"])(features)
        candidate_score = int(verdict["score"])
        reasons = verdict.get("reasons") or []
        coverage = rule_input_coverage(features, p)
        # A rule score is publishable only when every declared input exists.
        # Partial rules keep their observed evidence but do not expose a baseline-50 score.
        complete = coverage["expected"] > 0 and coverage["observed"] == coverage["expected"]
        score = candidate_score if complete else None
        insufficient = not complete
        if insufficient:
            headline = "因子不完整 · 暂不评分"
        elif reasons:
            headline = reasons[0]
        else:
            headline = "关注指标已读取，未触发明确方向条件"
        out.append({
            "rule_key": p["rule"],
            "id": p["id"],
            "name": p["name"],
            "school": p["school"],
            "signal": score_to_signal(score) if complete else "unavailable",
            "score": score,
            "score_status": "complete" if complete else "incomplete",
            "headline": headline,
            "voice": p.get("voice", ""),  # 投资风格一句话（前端悬停展示）
            "key_metrics": p.get("key_metrics", []),  # 该 persona 关注的核心指标（前端悬停展示）
            "source": "handwritten" if p["tier"] == "flagship" else "rule",
            "data_insufficient": insufficient,
            "evidence_coverage": coverage,
            "reasons": reasons,
        })
    return out


def compute_consensus(analysts: List[Dict[str, Any]], style: str) -> Dict[str, Any]:
    weights = load_style_weights()
    num = den = 0.0
    bull = bear = neutral = 0
    eligible = [a for a in analysts if not a.get("data_insufficient", False)]
    # A school owns one weight budget; identical rule outputs are counted once.
    schools = {}
    for a in eligible:
        key = (a.get('rule_key', a.get('id')), a['score'], tuple(a.get('reasons') or []))
        schools.setdefault(a['school'], {})[key] = a['score']
        if a['signal'] == 'bull': bull += 1
        elif a['signal'] == 'bear': bear += 1
        else: neutral += 1
    for school, outputs in schools.items():
        w = school_style_weight(school, style, weights)
        num += sum(outputs.values()) / len(outputs) * w
        den += w
    candidate_score = int(round(num / den)) if den else None
    complete = bool(analysts) and len(eligible) == len(analysts) and candidate_score is not None
    score = candidate_score if complete else None
    label = consensus_label(score) if score is not None else (
        "部分数据，暂不形成完整共识" if eligible else "数据不足"
    )
    return {"score": score, "label": label,
            "data_status": "fresh" if complete else ("partial" if eligible else "unavailable"),
            "bull": bull, "neutral": neutral, "bear": bear,
            "used": len(eligible), "total": len(analysts),
            "data_insufficient": len(analysts) - len(eligible)}


def _slim(a: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if a is None:
        return None
    return {"id": a["id"], "name": a["name"], "school": a["school"], "score": a["score"]}


def compute_great_divide(analysts: List[Dict[str, Any]]) -> Dict[str, Any]:
    eligible = [a for a in analysts if not a.get("data_insufficient", False)]
    if not analysts:
        return {
            "bull": None, "bear": None,
            "punchline": "没有可用的规则角色结果，暂不形成投资风格分歧",
            "data_status": "unavailable", "used": 0, "total": 0,
        }
    if len(eligible) != len(analysts):
        return {
            "bull": None,
            "bear": None,
            "punchline": f"{len(eligible)}/{len(analysts)} 个规则角色输入完整，其余输入缺失；暂不形成完整投资风格分歧",
            "data_status": "partial" if eligible else "unavailable",
            "used": len(eligible),
            "total": len(analysts),
        }
    bulls = [a for a in eligible if a["signal"] == "bull"]
    bears = [a for a in eligible if a["signal"] == "bear"]
    top_bull = max(bulls, key=lambda a: a["score"]) if bulls else None
    top_bear = min(bears, key=lambda a: a["score"]) if bears else None
    if top_bull and top_bear:
        bull_reason = (top_bull["reasons"] or ["看多"])[0]
        bear_reason = (top_bear["reasons"] or ["看空"])[0]
        punchline = f"{top_bull['name']} 看到 {bull_reason}，{top_bear['name']} 担心 {bear_reason}"
    elif top_bull:
        punchline = f"{top_bull['name']} 领衔看多，暂无明确看空声音"
    elif top_bear:
        punchline = f"{top_bear['name']} 领衔看空，暂无明确看多声音"
    elif not eligible:
        punchline = "有效数据不足，暂不能形成多空共识"
    else:
        punchline = "多空分歧不明显，全员观望"
    return {"bull": _slim(top_bull), "bear": _slim(top_bear), "punchline": punchline,
            "data_status": "fresh", "used": len(eligible), "total": len(analysts)}


def compute_schools(analysts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for key, name in SCHOOLS.items():
        members = [a for a in analysts if a["school"] == key]
        eligible = [a for a in members if not a.get("data_insufficient", False)]
        complete = bool(members) and len(eligible) == len(members)
        if complete:
            lean_score = int(round(sum(a["score"] for a in eligible) / len(eligible)))
            lean = lean_label(lean_score)
        else:
            lean_score = None
            lean = "因子不全，暂不评分" if eligible else "数据不足"
        out.append({
            "key": key, "name": name, "count": len(members),
            "lean": lean, "lean_score": lean_score, "valid_count": len(eligible),
            "data_status": "fresh" if complete else ("partial" if eligible else "unavailable"),
            "data_insufficient": len(members) - len(eligible),
        })
    return out


def classify_panel_style(features: Dict[str, Any]) -> str:
    return classify_style(features)
