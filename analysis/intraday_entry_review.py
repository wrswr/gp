"""Explainable intraday price/volume diagnostics, separate from the three-day outlook.

The annual replay found that the former bullish pattern candidate underperformed
the unconditional direction baseline, including in the time holdout. It remains
a diagnostic pattern only and cannot be promoted to an actionable entry signal.
This module does not predict the next five-minute bar.
"""
from __future__ import annotations

import datetime as dt
import statistics
from typing import Any
from zoneinfo import ZoneInfo


_MARKET_TZ = ZoneInfo("Asia/Shanghai")
_BAR_MINUTES = 5
_MAX_BAR_AGE_MINUTES = 10
_MIN_SLOT_BASELINE_SESSIONS = 3


def attach_probability_assessment(review: dict[str, Any], forecast: dict[str, Any]) -> dict[str, Any]:
    """Explain pattern/probability conflicts without inventing a trading signal.

    The annual replay rejected the bullish breakout rule. Independently tested
    probability distributions may add downside context, but cannot turn that
    rule into an entry instruction or into a calibrated 70/20/10 total score.
    """
    rows = []
    for horizon, item in (forecast.get("horizons") or {}).items():
        if item.get("state") != "estimated":
            continue
        p = item.get("probability") or {}
        up, down = float(p.get("up") or 0), float(p.get("down") or 0)
        rows.append({"minutes": int(horizon), "up": up, "down": down,
                     "neutral": float(p.get("neutral") or 0), "direction": item.get("direction", "uncertain")})
    conflicts = []
    if review.get("pattern_state") == "candidate":
        for item in rows:
            if item["minutes"] <= 15 and item["down"] > item["up"]:
                conflicts.append(f"{item['minutes']}分钟模型的下跌概率高于上涨概率，不能将突破形态解释为上涨确认")
    result = dict(review)
    result["quantitative_assessment"] = {"horizons": rows, "pattern_conflicts": conflicts,
                                         "entry_actionable": False, "scope": "量价概率背景，不改写综合研判权重"}
    result["risks"] = list(review.get("risks") or []) + conflicts
    return result


def _num(value: Any) -> float:
    try:
        result = float(value)
        return result if result == result and abs(result) != float("inf") else 0.0
    except (TypeError, ValueError):
        return 0.0


def _bar_timestamp(value: Any) -> dt.datetime | None:
    text = str(value or "").strip().replace("T", " ")
    if len(text) <= 10:
        return None
    try:
        stamp = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=_MARKET_TZ)
    return stamp.astimezone(_MARKET_TZ)


def _bar_date(value: Any) -> str:
    stamp = _bar_timestamp(value)
    if stamp:
        return stamp.date().isoformat()
    text = str(value or "").strip().replace("T", " ")
    return text[:10] if len(text) >= 10 else ""


def _closed_at(row: dict[str, Any], convention: str = "unknown") -> dt.datetime | None:
    stamp = _bar_timestamp(row.get("date"))
    # Provider timestamps may label the bar start or its boundary. Requiring
    # one full interval after the timestamp is conservative across both forms.
    if stamp is None:
        return None
    return stamp + (dt.timedelta(seconds=10) if convention == "end" else dt.timedelta(minutes=_BAR_MINUTES))


def _same_slot_baseline(
    records: list[dict[str, Any]], current_bar: dict[str, Any], current_date: str,
) -> tuple[float | None, int]:
    current_stamp = _bar_timestamp(current_bar.get("date"))
    if current_stamp is None:
        return None, 0
    slot = current_stamp.strftime("%H:%M")
    by_session: dict[str, float] = {}
    for row in records:
        stamp = _bar_timestamp(row.get("date"))
        if stamp is None or stamp.date().isoformat() >= current_date:
            continue
        if stamp.strftime("%H:%M") != slot:
            continue
        closed_at = stamp + dt.timedelta(minutes=_BAR_MINUTES)
        volume = _num(row.get("volume"))
        if closed_at <= current_stamp and volume > 0:
            by_session[stamp.date().isoformat()] = volume
    samples = [by_session[day] for day in sorted(by_session)[-5:]]
    if len(samples) < _MIN_SLOT_BASELINE_SESSIONS:
        return None, len(samples)
    return statistics.median(samples), len(samples)


def analyze_intraday_entry(
    records: list[dict[str, Any]],
    *,
    context: dict[str, Any] | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Return a transparent watch/candidate/blocked assessment from 5m bars."""
    current = now or dt.datetime.now(_MARKET_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=_MARKET_TZ)
    else:
        current = current.astimezone(_MARKET_TZ)
    context = context if isinstance(context, dict) else {}
    convention = str(context.get("bar_timestamp_convention") or "unknown")
    today = current.date().isoformat()
    all_records = [row for row in (records or []) if isinstance(row, dict)]
    all_records.sort(key=lambda row: str(row.get("date") or ""))
    raw_today = [
        row for row in all_records
        if _bar_date(row.get("date")) == today
        and min(_num(row.get(k)) for k in ("open", "high", "low", "close")) > 0
    ]
    closed_today = [
        row for row in raw_today
        if _closed_at(row, convention) is not None and _closed_at(row, convention) <= current
    ]
    closed_today.sort(key=lambda row: str(row.get("date") or ""))
    evidence = context.get("evidence") if isinstance(context.get("evidence"), list) else []
    market = context.get("industry_market") if isinstance(context.get("industry_market"), dict) else {}
    latest_closed_at = _closed_at(closed_today[-1], convention) if closed_today else None
    age_seconds = (current - latest_closed_at).total_seconds() if latest_closed_at else None
    base = {
        "as_of": current.isoformat(timespec="seconds"),
        "bar_date": today,
        "bar_count": len(closed_today),
        "raw_bar_count": len(raw_today),
        "latest_bar_at": str(closed_today[-1].get("date") or "") if closed_today else None,
        "latest_bar_closed_at": latest_closed_at.isoformat(timespec="seconds") if latest_closed_at else None,
        "bar_age_seconds": int(age_seconds) if age_seconds is not None else None,
        "bar_timestamp_convention": convention,
        "signal_type": "rule_based_entry_watch",
        "prediction_available": False,
        "entry_signal_validated": False,
        "entry_actionable": False,
        "pattern_state": None,
        "forecast_horizon_minutes": None,
        "events": evidence[:12],
        "industry_market": market,
        "event_status": context.get("event_status", "pending"),
        "data_notes": [],
    }
    minute_of_day = current.hour * 60 + current.minute
    in_session = current.weekday() < 5 and (
        9 * 60 + 30 <= minute_of_day <= 11 * 60 + 30
        or 13 * 60 <= minute_of_day <= 15 * 60
    )
    if not in_session:
        base.update({
            "state": "outside_session", "label": "当前非连续交易时段，不发盘中买点提醒",
            "summary": "盘前、午休、收盘后或周末只展示已采集背景，不把旧分钟 K 当作实时信号。",
            "checks": [], "risks": [],
            "price": _num(closed_today[-1].get("close")) if closed_today else None,
            "data_notes": ["盘中提醒仅在工作日连续竞价时段计算；交易所休市日以实际行情为准。"],
        })
        return base

    if not closed_today:
        base.update({
            "state": "data_insufficient", "label": "没有可确认收完的 5 分钟 K，暂不判定",
            "summary": "当前数据未能确认任何一根当日 5 分钟 K 已收完，因此不产生买点候选。",
            "checks": [], "risks": ["分钟 K 缺失、时间格式不可识别或最新 K 尚未收完"],
            "price": _num(raw_today[-1].get("close")) if raw_today else None,
            "data_notes": ["只对明确带时分秒并且已收完的 5 分钟 K 计算信号。"],
        })
        return base

    if age_seconds is None or age_seconds < 0 or age_seconds > _MAX_BAR_AGE_MINUTES * 60:
        base.update({
            "state": "data_stale", "label": "分钟行情已过期，暂不判定",
            "summary": f"最近收完的 5 分钟 K 已超过 {_MAX_BAR_AGE_MINUTES} 分钟，停止生成买点候选。",
            "checks": [], "risks": ["分钟行情时间落后当前时刻，可能是行情延迟、停牌或源数据缺失"],
            "price": _num(closed_today[-1].get("close")),
            "data_notes": ["过期行情只展示时间与价格，不参与实时买点判断。"],
        })
        return base

    if len(closed_today) < 6:
        base.update({
            "state": "data_insufficient", "label": "分钟数据不足，暂不判定",
            "summary": "至少需要 6 根当日已收完的 5 分钟 K；开盘初段、停牌或数据缺失时不产生买点提醒。",
            "checks": [], "risks": ["当日已收完的有效分钟 K 不足 6 根"],
            "price": _num(closed_today[-1].get("close")),
        })
        return base

    bars = closed_today
    closes = [_num(row.get("close")) for row in bars]
    highs = [_num(row.get("high")) for row in bars]
    lows = [_num(row.get("low")) for row in bars]
    opens = [_num(row.get("open")) for row in bars]
    volumes = [_num(row.get("volume")) for row in bars]
    last = bars[-1]
    price = closes[-1]
    typical = [(_num(row.get("high")) + _num(row.get("low")) + _num(row.get("close"))) / 3 for row in bars]
    volume_sum = sum(max(0.0, volume) for volume in volumes)
    vwap = sum(value * max(0.0, volume) for value, volume in zip(typical, volumes)) / volume_sum if volume_sum else 0.0
    recent_high = max(highs[-7:-1]) if len(highs) >= 7 else max(highs[:-1])
    recent_low = min(lows[-7:-1]) if len(lows) >= 7 else min(lows[:-1])
    close_position = (closes[-1] - lows[-1]) / max(highs[-1] - lows[-1], price * 0.0001)
    day_open = opens[0]

    prior_day_bars = [
        row for row in all_records
        if _bar_date(row.get("date")) < today and _num(row.get("close")) > 0
    ]
    previous_close = _num(prior_day_bars[-1].get("close")) if prior_day_bars else 0.0
    session_change = (price / previous_close - 1) * 100 if previous_close else None
    open_to_now = (price / day_open - 1) * 100 if day_open else 0.0
    gap_pct = (day_open / previous_close - 1) * 100 if previous_close and day_open else None
    recent_drawdown = (price / max(highs[-6:]) - 1) * 100 if max(highs[-6:]) else 0.0

    baseline_volume, baseline_sessions = _same_slot_baseline(all_records, last, today)
    relative_volume = volumes[-1] / baseline_volume if baseline_volume and volumes[-1] > 0 else None

    checks: list[dict[str, Any]] = []
    checks.append({
        "name": "价格相对当日成交均价", "ok": bool(vwap and price >= vwap),
        "detail": f"收盘价 {price:.3f}；已收完分钟 K 的量加权参考价 {vwap:.3f}" if vwap else "分钟成交量缺失，无法计算",
    })
    breakout = bool(recent_high and price > recent_high and close_position >= 0.65)
    checks.append({
        "name": "短线区间突破并收在强势区", "ok": breakout,
        "detail": f"最近 6 根之前的区间高点 {recent_high:.3f}；最新已收 K 收盘位置 {close_position:.0%}",
    })
    volume_ok = bool(relative_volume is not None and relative_volume >= 1.2 and baseline_sessions >= _MIN_SLOT_BASELINE_SESSIONS)
    checks.append({
        "name": "同一盘中时段成交量确认", "ok": volume_ok,
        "detail": (f"本根量 / 过去同一时段中位量 {relative_volume:.2f} 倍；基准 {baseline_sessions} 个交易日"
                   if relative_volume is not None else
                   f"缺少至少 {_MIN_SLOT_BASELINE_SESSIONS} 个历史交易日的同一时段成交量，暂不确认"),
    })
    daily_stable = session_change is not None and session_change > -3.0 and recent_drawdown > -2.5
    checks.append({
        "name": "日内跌幅与短线回撤未触发风险线", "ok": daily_stable,
        "detail": (f"相对昨收 {session_change:+.2f}%；相对首根开盘 {open_to_now:+.2f}%；"
                   f"近 6 根相对区间高点 {recent_drawdown:.2f}%" if session_change is not None
                   else "缺少前一交易日收盘价，无法核对当日涨跌幅"),
    })
    gap_fade = bool(gap_pct is not None and gap_pct >= 1.5 and session_change is not None and session_change < gap_pct * 0.35)
    gap_ok = gap_pct is not None and not gap_fade
    checks.append({
        "name": "高开回吐与昨收基准检查", "ok": gap_ok,
        "detail": (f"相对昨收跳空 {gap_pct:+.2f}%；当前相对昨收 {session_change:+.2f}%"
                   if gap_pct is not None and session_change is not None else "前一交易日收盘价缺失，无法确认缺口和回吐"),
    })

    risks: list[str] = []
    title_risk_items = [item for item in evidence if isinstance(item, dict) and item.get("direction_hint") in {"标题含风险词", "方向冲突，需核验"}]
    title_positive_items = [item for item in evidence if isinstance(item, dict) and item.get("direction_hint") == "标题含正向词"]
    if title_risk_items:
        first_title = str(title_risk_items[0].get("title") or "")[:46]
        risks.append(f"资讯标题初筛发现风险/冲突线索（如：{first_title}）；核对原文前暂缓提示")
    if close_position < 0.35:
        risks.append("最新已收 5 分钟 K 收在本根振幅下部，存在冲高回落/卖压")
    if session_change is not None and session_change >= 5.0:
        risks.append("相对昨收日内涨幅较大，追高和回撤风险上升")
    if session_change is not None and session_change <= -3.0:
        risks.append("相对昨收日内明显走弱，不提示追入")
    if gap_fade:
        risks.append("高开涨幅明显回吐，存在高开低走风险")
    if relative_volume is not None and relative_volume >= 3.0 and close_position < 0.5:
        risks.append("同一盘中时段放量但收盘偏弱，量价背离风险")
    industry_change = _num(market.get("change_pct"))
    if market and industry_change <= -1.0:
        risks.append(f"所属行业板块偏弱（{industry_change:+.2f}%），个股信号需降级")

    passed = sum(1 for item in checks if item["ok"])
    industry_ok = not market or industry_change > -1.0
    all_price_checks_ok = all(item["ok"] for item in checks)
    if len(risks) >= 2 or (session_change is not None and session_change <= -3.0):
        pattern_state, pattern_label = "blocked", "风险偏高"
    elif breakout and volume_ok and vwap and price >= vwap and industry_ok and all_price_checks_ok and not risks:
        pattern_state, pattern_label = "candidate", "量价形态条件出现"
    else:
        pattern_state, pattern_label = "watch", "继续观察，形态条件尚未同时确认"

    # The historical candidate rule failed both the annual and chronological
    # holdout evaluations. Keep the raw pattern classification for diagnostics,
    # but downgrade it to watch until a revised rule passes a fresh holdout.
    if pattern_state == "candidate":
        state, label = "watch", "量价形态条件出现，但未通过历史预测验收"
        risks.append("该形态规则在近一年及时间留出回测中未优于全体时点基准，不构成买入信号")
    else:
        state, label = pattern_state, pattern_label

    # 突破价只作为形态观察参考。回测未验证该规则具有正向优势，因此不
    # 将它标成入场触发，也不据此伪造止损、目标价或退出指令。
    trade_levels = {
        "entry_trigger": None,
        "pattern_breakout_reference": round(recent_high, 4),
        "entry_triggered": False,
        "entry_status": "仅为观察价位；当前规则未通过历史预测验收，不提示入场",
        "stop_reference": None,
        "exit_signal": False,
        "exit_status": "本模块不提供持仓卖出指令",
        "target_reference": None,
        "risk_reward_basis": "未验证正向优势，不生成止损/目标价或风险收益比",
        "actionable": False,
    }

    base.update({
        "state": state, "label": label, "pattern_state": pattern_state,
        "entry_signal_validated": False, "entry_actionable": False,
        "price": price, "vwap": round(vwap, 4) if vwap else None,
        "day_change_pct": round(session_change, 2) if session_change is not None else None,
        "open_to_now_pct": round(open_to_now, 2),
        "relative_volume": round(relative_volume, 2) if relative_volume is not None else None,
        "volume_baseline_sessions": baseline_sessions,
        "volume_baseline_method": "过去 5 个交易日同一 5 分钟时段的成交量中位数；至少 3 日样本",
        "checks": checks, "risks": risks, "trade_levels": trade_levels,
        "event_context": {
            "risk_title_count": len(title_risk_items),
            "positive_title_count": len(title_positive_items),
            "note": "按标题词做初筛；正负向词均不是事实核验或价格影响结论。",
        },
        "summary": (
            f"量价形态检查满足 {passed}/{len(checks)}；当前形态状态：{pattern_label}。"
            "近一年及时间留出回测未验证其预测优势，因此本模块只作观察，不提供入场、止损、目标价或涨跌概率。"
        ),
        "data_notes": [
            "未收完的分钟 K 不参与买点判断；最新已收 K 超过 10 分钟则停止判定。",
            "量能基线比较过去同一盘中时段；不足 3 个历史交易日时不确认量能条件。",
            "分钟行情可能延迟或缺失；未接入逐笔/Level-2 委托队列，不能识别真实买卖盘意图。",
            "行业新闻与个股上下游关系需公告/定期报告核实；标题匹配不等于因果已证实。",
            "历史回放中，偏多量价候选未优于全体时点方向基准；只有新规则通过独立时间留出验证后才可恢复信号资格。",
        ],
    })
    return base
