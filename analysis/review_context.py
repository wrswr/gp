"""Unweighted review context for risk, evidence, heat, and market regime."""
from __future__ import annotations

from typing import Any

from analysis.risk_opportunity_engine import score_stock_risk
from analysis.review_evidence import build_review_evidence
from analysis.short_heat_assessment import assess_short_heat


REGIME_LABEL = {
    "risk_on": "偏多", "neutral": "中性", "caution": "谨慎",
    "risk_off": "偏空", "unknown": "未知",
}
REGIME_SCORE = {"risk_on": 80.0, "neutral": 55.0, "caution": 35.0, "risk_off": 15.0}
REGIME_RISK = {"risk_on": 25.0, "neutral": 40.0, "caution": 65.0, "risk_off": 85.0}


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _verified_limit_up_evidence(details: dict) -> dict:
    from analysis.limit_up_evidence import verify_limit_up_streak_evidence

    return verify_limit_up_streak_evidence(details.get("limit_up_streak_evidence"))


def _risk_signals(scores: dict, details: dict, limit_up_evidence: dict | None = None) -> dict:
    tech = details.get("technical") or {}
    momentum = details.get("momentum") or {}
    quant = details.get("quantitative") or {}
    changes = details.get("price_changes") or {}
    fundamental = details.get("fundamental") or {}
    limit_up = limit_up_evidence if isinstance(limit_up_evidence, dict) else _verified_limit_up_evidence(details)
    return {
        "rsi": tech.get("RSI", tech.get("rsi")),
        "chase": momentum.get("chase_risk_score"),
        "change_3d": changes.get("change_3d"),
        "sell_signals": quant.get("sell_count"),
        "quant_score": scores.get("quantitative"),
        "limit_up_streak": limit_up.get("streak_count") if limit_up.get("status") == "available" else None,
        "limit_up_streak_status": limit_up.get("status"),
        "is_st": fundamental.get("is_st", False),
        "halt": fundamental.get("halt", False),
    }


def build_review_context(score_data: dict, market_pulse: dict | None = None) -> dict:
    """Return independent context only; never synthesize an overall review score."""
    score_data = score_data if isinstance(score_data, dict) else {}
    scores = score_data.get("scores") or {}
    details = score_data.get("details") or {}
    pulse = market_pulse if isinstance(market_pulse, dict) else {}
    regime = str(pulse.get("level") or pulse.get("style_regime") or "unknown")
    calendar = pulse.get("calendar_effect") if isinstance(pulse.get("calendar_effect"), dict) else {}

    evidence = score_data.get("review_evidence")
    if not isinstance(evidence, dict):
        evidence = build_review_evidence(score_data.get("stock_code"), score_data)

    short_heat = assess_short_heat(score_data)
    limit_up_evidence = _verified_limit_up_evidence(details)
    stock_risk = score_stock_risk(_risk_signals(scores, details, limit_up_evidence))
    risk = _finite(stock_risk.get("risk"))
    risk_factors = list(stock_risk.get("factors") or [])
    if limit_up_evidence.get("status") != "available":
        risk_factors.append({
            "name": "连续涨停板状态未核验",
            "contrib": None,
            "detail": f"没有可用的逐日未复权涨停价/权威标记证据（{limit_up_evidence.get('reason_code') or 'unknown'}）；普通收盘连涨不计作连板。",
        })

    adjustment = _finite(short_heat.get("price_action_risk_adjustment"))
    adjustment = min(15.0, max(0.0, adjustment)) if adjustment is not None else None
    if adjustment and risk is not None:
        risk = min(100.0, risk + adjustment)
        risk_factors.append({
            "name": "高开回落/高振幅盘面风险", "contrib": adjustment,
            "detail": "；".join(short_heat.get("price_action_evidence") or [])
                      or short_heat.get("summary", "日线形态提示短线不确定性上升"),
        })
    if short_heat.get("level") == "退潮高风险":
        if risk is not None:
            risk = min(100.0, risk + 18.0)
        risk_factors.append({
            "name": "短线热度退潮高风险", "contrib": 18.0 if risk is not None else None,
            "detail": "；".join([
                *(short_heat.get("heat_evidence") or []),
                *(item.get("detail", "") for item in short_heat.get("fade_evidence", [])),
            ]),
        })

    financial_quality = (details.get("fundamental") or {}).get("financial_quality") or {}
    if financial_quality.get("status") == "review":
        risk_factors.append({
            "name": "利润与经营现金流背离（核查项）", "contrib": 0,
            "detail": "；".join(financial_quality.get("signals", [])),
        })
    if (short_heat.get("chase_high_guard") or {}).get("triggered"):
        risk_factors.append({
            "name": "反马后炮/反追高拦截", "contrib": 0,
            "detail": short_heat.get("block_reason") or "近3日累计急涨触发防追高拦截，禁止事后翻多",
        })
    if (short_heat.get("level") in ("退潮观察", "短线偏热", "转弱观察", "高波动观察", "重复高开低走风险")
            and not adjustment):
        risk_factors.append({
            "name": f"短线{short_heat['level']}", "contrib": 0,
            "detail": "；".join([
                *(short_heat.get("heat_evidence") or []),
                *(item.get("detail", "") for item in short_heat.get("fade_evidence", [])),
            ]) or short_heat.get("summary", ""),
        })
    if regime in ("caution", "risk_off"):
        reasons = pulse.get("reasons") or []
        risk_factors.append({
            "name": "市场周期偏谨慎", "contrib": 0,
            "detail": "；".join(str(reason) for reason in reasons[:2]) or f"指数风格状态：{regime}",
        })

    return {
        "evidence": evidence,
        "risk": round(risk, 1) if risk is not None else None,
        "risk_band": ("高" if risk is not None and risk >= 65 else
                      "中" if risk is not None and risk >= 40 else
                      "低" if risk is not None else "未知"),
        "risk_factors": risk_factors,
        "limit_up_evidence": limit_up_evidence,
        "short_heat": short_heat,
        "market_regime": regime,
        "market_regime_label": REGIME_LABEL.get(regime, "未知"),
        "calendar_effect": calendar,
        "market_cycle_detail": "；".join(str(value) for value in (
            calendar.get("summary"), calendar.get("event_window"),
        ) if value),
        "market_as_of": (pulse.get("as_of") or {}).get("index")
            if isinstance(pulse.get("as_of"), dict) else pulse.get("as_of"),
        "status": "available" if risk is not None or regime != "unknown" or evidence else "unavailable",
    }
