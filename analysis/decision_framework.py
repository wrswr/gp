"""Evidence-aware 70/20/10 stock review framework.

This supplements (and does not replace) the legacy opportunity score.  Scores
are normalized only across dimensions with usable details; coverage is returned
so a partial score cannot masquerade as a complete analysis.  The output is a
ranking aid, not a probability forecast or a validated trading signal.
"""
from __future__ import annotations

from typing import Any

from analysis.risk_opportunity_engine import score_stock_risk
from analysis.review_evidence import build_review_evidence
from analysis.short_heat_assessment import assess_short_heat

FRAMEWORK_VERSION = "70-20-10-short-heat-v9-research-only-until-oos-validation"
# This composite has not passed a point-in-time, net-of-cost, out-of-sample
# return test. Keep this status explicit so downstream recommendation gates
# cannot mistake a rule score for a validated prediction.
SCORE_VALIDATION_STATUS = "research_only"
SCORE_VALIDATION_NOTE = (
    "70/20/10及组内权重是研究假设；目前缺少足以证明其样本外选股收益的"
    "逐时点资讯数据与扣除交易成本的验证。分数仅用于研究排序，不是预测概率。"
)

INFO_WEIGHTS = {
    "events": 0.35,
    "sentiment": 0.30,
    "sector": 0.15,
    "fundamental": 0.10,
    "dragon_tiger": 0.10,
}
TECH_WEIGHTS = {
    "technical": 0.40,
    "quantitative": 0.20,
    "momentum": 0.20,
    "volume_health": 0.15,
    "liquidity": 0.05,
}
TECH_LABELS = {
    "technical": "技术指标", "quantitative": "量化信号",
    "momentum": "位置与动量", "volume_health": "量价健康", "liquidity": "流动性",
}
REGIME_SCORE = {"risk_on": 80.0, "neutral": 55.0, "caution": 35.0, "risk_off": 15.0}
REGIME_RISK = {"risk_on": 25.0, "neutral": 40.0, "caution": 65.0, "risk_off": 85.0}
REGIME_LABEL = {"risk_on": "偏多", "neutral": "中性", "caution": "谨慎", "risk_off": "偏空", "unknown": "未知"}


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and 0 <= result <= 100 else None


def _finite_number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _group(scores: dict, details: dict, weights: dict) -> dict:
    present = []
    missing = []
    for key, weight in weights.items():
        value = _number(scores.get(key))
        detail = details.get(key)
        if (value is None or not isinstance(detail, dict) or detail.get("skipped")
                or detail.get("degraded") or detail.get("error")
                or detail.get("available") is False):
            missing.append(key)
            continue
        present.append((key, value, weight))

    coverage = round(sum(weight for _, _, weight in present) * 100, 1)
    denominator = sum(weight for _, _, weight in present)
    value = (sum(score * weight for _, score, weight in present) / denominator
             if denominator >= 0.40 else None)
    return {
        "score": round(value, 1) if value is not None else None,
        "coverage_pct": coverage,
        "dimensions": {key: round(score, 1) for key, score, _ in present},
        "missing": missing,
    }


def _risk_signals(scores: dict, details: dict) -> dict:
    tech = details.get("technical") or {}
    momentum = details.get("momentum") or {}
    quant = details.get("quantitative") or {}
    changes = details.get("price_changes") or {}
    fundamental = details.get("fundamental") or {}
    return {
        "rsi": tech.get("RSI", tech.get("rsi")),
        "chase": momentum.get("chase_risk_score"),
        "change_3d": changes.get("change_3d"),
        "sell_signals": quant.get("sell_count"),
        "quant_score": scores.get("quantitative"),
        "limit_up_streak": momentum.get("consecutive_up_days"),
        "is_st": fundamental.get("is_st", False),
        "halt": fundamental.get("halt", False),
    }


def build_decision_assessment(score_data: dict, market_pulse: dict | None = None) -> dict:
    """Build a transparent supplementary score and a rule-based risk estimate."""
    score_data = score_data if isinstance(score_data, dict) else {}
    evidence = score_data.get('review_evidence') or build_review_evidence(score_data.get('stock_code'), score_data)
    scores = score_data.get("scores") or {}
    details = score_data.get("details") or {}
    info = _group(scores, details, INFO_WEIGHTS)
    technical = _group(scores, details, TECH_WEIGHTS)
    technical["labels"] = {TECH_LABELS[key]: value for key, value in technical["dimensions"].items()}
    technical["weights_pct"] = {TECH_LABELS[key]: round(TECH_WEIGHTS[key] * 100, 1)
                                for key in technical["dimensions"]}
    price_changes = details.get("price_changes") or {}
    change_5d = _finite_number(price_changes.get("change_5d"))
    change_20d = _finite_number((details.get("momentum") or {}).get("change_20d"))
    technical["audit_notes"] = []
    long_trend = ((details.get("technical") or {}).get("long_trend") or {})
    if isinstance(long_trend, dict) and long_trend:
        technical["long_trend"] = long_trend
        state_label = str(long_trend.get("state_label") or "年线状态未知")
        valid_bars = int(long_trend.get("valid_bars") or 0)
        if long_trend.get("state") == "insufficient_history":
            technical["audit_notes"].append(
                f"长期趋势：{state_label}（有效日线 {valid_bars}/250）；MA250 不足时不推断长期趋势，也不把缺失当作看空。"
            )
        elif long_trend.get("ma250") is not None:
            distance = long_trend.get("distance_pct")
            slope = long_trend.get("slope_20_sessions_pct")
            detail = f"长期趋势：{state_label}，收盘相对 MA250 {float(distance):+.2f}%" if distance is not None else f"长期趋势：{state_label}"
            if slope is not None:
                detail += f"，MA250 近20个交易日变化 {float(slope):+.2f}%"
            if long_trend.get("penalty_applied"):
                detail += "；旧技术评分已按年线下方规则扣15分"
            detail += "。年线仅作趋势背景；斜率与状态暂未完成本项目样本外消融，不代表未来涨跌概率。"
            technical["audit_notes"].append(detail)

    if (technical["score"] is not None and technical["score"] >= 75
            and change_5d is not None and change_5d < 0
            and change_20d is not None and change_20d < 0):
        technical["audit_notes"].append(
            f"技术综合分偏高({technical['score']:.1f})，但近5日({change_5d:+.2f}%)、"
            f"近20日({change_20d:+.2f}%)均下跌；请同时看分项贡献，不把综合分解读为趋势看多。"
        )

    pulse = market_pulse if isinstance(market_pulse, dict) else {}
    regime = str(pulse.get("level") or pulse.get("style_regime") or "unknown")
    regime_score = REGIME_SCORE.get(regime)
    calendar_effect = pulse.get("calendar_effect") if isinstance(pulse.get("calendar_effect"), dict) else {}
    seasonal_score = _number(calendar_effect.get("score")) if calendar_effect.get("available") else None
    # The 10% market-cycle component now combines current broad-index state with
    # a modest, evidence-gated same-month historical effect. If month history is
    # unavailable, preserve the regime score and report reduced cycle coverage.
    cycle_score = (round(regime_score * 0.75 + seasonal_score * 0.25, 1)
                   if regime_score is not None and seasonal_score is not None else regime_score)
    cycle_summary = str(calendar_effect.get("summary") or "")
    event_window = str(calendar_effect.get("event_window") or "")
    cycle_notes = [note for note in (cycle_summary, event_window) if note]
    components = {"information_sentiment": info, "technical": technical,
                  "market_cycle": {"score": cycle_score, "regime": regime,
                                   "label": REGIME_LABEL.get(regime, "未知"),
                                   "regime_score": regime_score,
                                   "seasonality": calendar_effect,
                                   "summary": "；".join(cycle_notes) or "多年度季节性样本不足；当前分项仅按指数趋势描述。",
                                   "as_of": (pulse.get("as_of") or {}).get("index")
                                   if isinstance(pulse.get("as_of"), dict) else pulse.get("as_of")}}

    final = None
    if info["score"] is not None and technical["score"] is not None and cycle_score is not None:
        final = round(info["score"] * 0.70 + technical["score"] * 0.20 + cycle_score * 0.10, 1)

    # Keep a visible, clearly marked partial reference when a required group is
    # unavailable. It is never substituted for the full 70/20/10 score or used
    # by admission; only the available top-level groups are renormalized.
    available_groups = [
        (info["score"], 0.70),
        (technical["score"], 0.20),
        (cycle_score, 0.10),
    ]
    available_groups = [(float(value), weight) for value, weight in available_groups if value is not None]
    partial_weight = sum(weight for _, weight in available_groups)
    partial_score = (
        round(sum(value * weight for value, weight in available_groups) / partial_weight, 1)
        if final is None and partial_weight > 0 else None
    )

    stock_risk = score_stock_risk(_risk_signals(scores, details))
    short_heat = assess_short_heat(score_data)
    regime_risk = REGIME_RISK.get(regime)
    price_action_adjustment = min(15.0, max(0.0, float(short_heat.get("price_action_risk_adjustment") or 0)))
    if price_action_adjustment:
        base_risk = float(stock_risk.get("risk") or 30.0)
        stock_risk["risk"] = min(100.0, base_risk + price_action_adjustment)
        action_evidence = short_heat.get("price_action_evidence") or []
        stock_risk.setdefault("factors", []).append({
            "name": "高开回落/高振幅盘面风险",
            "contrib": price_action_adjustment,
            "detail": "；".join(action_evidence) or short_heat.get("summary", "日线形态提示短线不确定性上升"),
        })
    if short_heat.get("level") == "退潮高风险":
        stock_risk["risk"] = min(100.0, float(stock_risk.get("risk") or 30.0) + 18.0)
        stock_risk.setdefault("factors", []).append({
            "name": "短线热度退潮高风险", "contrib": 18,
            "detail": "；".join([*short_heat.get("heat_evidence", []),
                               *(item.get("detail", "") for item in short_heat.get("fade_evidence", []))]),
        })
    risk_factors = list(stock_risk.get("factors", []))
    financial_quality = (details.get("fundamental") or {}).get("financial_quality") or {}
    if financial_quality.get("status") == "review":
        risk_factors.append({
            "name": "利润与经营现金流背离（核查项）",
            "contrib": 0,
            "detail": "；".join(financial_quality.get("signals", [])),
        })
    if (short_heat.get("level") in ("退潮观察", "短线偏热", "转弱观察", "高波动观察", "重复高开低走风险")
            and not price_action_adjustment):
        risk_factors.append({
            "name": f"短线{short_heat['level']}", "contrib": 0,
            "detail": "；".join([*short_heat.get("heat_evidence", []),
                               *(item.get("detail", "") for item in short_heat.get("fade_evidence", []))])
                     or short_heat.get("summary", ""),
        })
    if regime in ("caution", "risk_off"):
        reasons = pulse.get("reasons") or []
        detail = "；".join(str(reason) for reason in reasons[:2]) or f"指数风格状态：{regime}"
        risk_factors.append({"name": "市场周期偏谨慎", "contrib": 0, "detail": detail})
    if stock_risk.get("risk") is not None and regime_risk is not None:
        risk = round(stock_risk["risk"] * 0.70 + regime_risk * 0.30, 1)
    elif stock_risk.get("risk") is not None:
        risk = round(stock_risk["risk"], 1)
    elif regime_risk is not None:
        risk = round(regime_risk, 1)
    else:
        risk = None

    return {
        "framework": FRAMEWORK_VERSION,
        "score_validation_status": SCORE_VALIDATION_STATUS,
        "score_validation_note": SCORE_VALIDATION_NOTE,
        "score_type": "heuristic_ranking_not_forecast",
        "evidence": evidence,
        "score": final,
        "partial_score": partial_score,
        "partial_score_weight_pct": round(partial_weight * 100, 1),
        "components": components,
        "coverage_pct": {
            "information_sentiment": info["coverage_pct"],
            "technical": technical["coverage_pct"],
            "market_cycle": (100.0 if seasonal_score is not None else 75.0) if cycle_score is not None else 0.0,
        },
        "risk": risk,
        "risk_band": ("高" if risk is not None and risk >= 65 else
                      "中" if risk is not None and risk >= 40 else
                      "低" if risk is not None else "未知"),
        "risk_factors": risk_factors,
        "short_heat": short_heat,
        "missing": {
            "information_sentiment": info["missing"],
            "technical": technical["missing"],
            "market_cycle": (["至少8年同月指数样本"] if cycle_score is not None and seasonal_score is None
                             else [] if cycle_score is not None else ["指数环境数据"]),
        },
        "status": "complete" if final is not None else "incomplete",
        "disclaimer": "研判排序分，不是上涨概率；未完成历史校准，不作为买卖指令。",
    }
