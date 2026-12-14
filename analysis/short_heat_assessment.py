"""Rule-based short-term heat and fade-risk review.

This module only describes observable price/volume/model signals. It cannot
identify a trader or prove that a large account is accumulating/distributing.
Thresholds are explicit heuristics and are not a calibrated return forecast.
"""
from __future__ import annotations

from typing import Any


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def assess_short_heat(score_data: dict | None) -> dict:
    """Summarize heat-up and fade clues from the existing scoring payload."""
    payload = score_data if isinstance(score_data, dict) else {}
    details = _mapping(payload.get("details"))
    scores = _mapping(payload.get("scores"))
    momentum = _mapping(details.get("momentum"))
    technical = _mapping(details.get("technical"))
    quantitative = _mapping(details.get("quantitative"))
    volume_health = _mapping(details.get("volume_health"))
    price_changes = _mapping(details.get("price_changes"))

    change_1d = _number(price_changes.get("change_1d"))
    change_3d = _number(price_changes.get("change_3d"))
    change_5d = _number(momentum.get("change_5d"))
    chase = _number(momentum.get("chase_risk_score"))
    up_days = _number(momentum.get("consecutive_up_days"))
    rsi = _number(technical.get("RSI", technical.get("rsi")))
    close_strength = _number(momentum.get("close_strength"))
    upper_shadow = _number(momentum.get("upper_shadow_ratio"))
    volume_ratio = _number(technical.get("volume_ratio", volume_health.get("volume_ratio")))
    buy_count = _number(quantitative.get("buy_count"))
    sell_count = _number(quantitative.get("sell_count"))
    price_action = _mapping(momentum.get("price_action"))
    price_action_latest = _mapping(price_action.get("latest"))
    price_action_counts = _mapping(price_action.get("counts"))
    price_action_evidence = [str(item) for item in (price_action.get("signals") or []) if str(item).strip()]
    gap_fade_days = int(_number(price_action_counts.get("gap_up_fade_3d")) or 0)
    wide_neutral_days = int(_number(price_action_counts.get("wide_neutral_5d")) or 0)
    repeated_gap_fade = gap_fade_days >= 2
    data_quality_warnings = []
    # Three consecutive rising closes necessarily imply a positive three-session
    # change. If the collector's fields disagree, don't call the stock crowded
    # or print the rising-streak claim; keep the conflict visible for review.
    if up_days is not None and up_days >= 3 and change_3d is not None and change_3d <= 0:
        data_quality_warnings.append(
            f"连涨天数({up_days:.0f})与近3日涨跌({change_3d:+.2f}%)矛盾；本次不采用连涨信号，需核对行情时点"
        )
        up_days = None

    # Price run-up and momentum crowding are separate groups. A lone high
    # turnover or a single strong candle is deliberately insufficient.
    fast_runup = ((change_3d is not None and change_3d >= 10)
                  or (change_5d is not None and change_5d >= 15))
    crowded_momentum = ((chase is not None and chase >= 70)
                        or (up_days is not None and up_days >= 3)
                        or (rsi is not None and rsi >= 75))
    extreme_runup = ((change_3d is not None and change_3d >= 18)
                     or (change_5d is not None and change_5d >= 25))
    is_hot = extreme_runup or (fast_runup and crowded_momentum)

    heat_evidence = []
    if change_3d is not None and change_3d >= 10:
        heat_evidence.append(f"近3日涨幅 +{change_3d:.1f}%")
    if change_5d is not None and change_5d >= 15:
        heat_evidence.append(f"近5日涨幅 +{change_5d:.1f}%")
    if chase is not None and chase >= 70:
        heat_evidence.append(f"追高风险分 {chase:.0f}")
    if up_days is not None and up_days >= 3:
        heat_evidence.append(f"连续上涨 {up_days:.0f} 日")
    if rsi is not None and rsi >= 75:
        heat_evidence.append(f"RSI {rsi:.0f} ≥75")

    fade_groups: list[dict] = []
    # Price deterioration after a recent run-up; do not call an ordinary
    # pullback a distribution signal.
    if ((change_5d is not None and change_5d >= 8 and change_3d is not None and change_3d <= -1)
            or (change_5d is not None and change_5d >= 12 and change_3d is not None and change_3d <= 0)):
        fade_groups.append({"group": "price", "detail": f"近5日 +{change_5d:.1f}%，近3日转为 {change_3d:+.1f}%"})
    elif (close_strength is not None and upper_shadow is not None
          and close_strength <= 0.35 and upper_shadow >= 0.55
          and volume_ratio is not None and volume_ratio >= 1.5):
        fade_groups.append({
            "group": "price",
            "detail": f"放量冲高回落线索（收盘位置 {close_strength:.2f}，上影占比 {upper_shadow:.2f}，量比 {volume_ratio:.2f}）",
        })

    # Add the more specific gap-open evidence to the price group. Wide,
    # directionless ranges are reported separately as uncertainty, not labeled
    # as bearish distribution by themselves.
    gap_evidence = [item for item in price_action_evidence if "高开低走线索" in item or "高开回落" in item]
    if gap_evidence:
        existing_price = next((item for item in fade_groups if item.get("group") == "price"), None)
        if existing_price:
            existing_price["detail"] = "；".join([existing_price.get("detail", ""), *gap_evidence]).strip("；")
        else:
            fade_groups.append({"group": "price", "detail": "；".join(gap_evidence)})

    patterns = _mapping(volume_health.get("volume_price_patterns"))
    up_volume_down_price = _mapping(patterns.get("vol_up_price_down"))
    pattern_days = _number(up_volume_down_price.get("consecutive_days"))
    if up_volume_down_price.get("detected") and (pattern_days is None or pattern_days >= 2):
        ratio = _number(up_volume_down_price.get("avg_volume_ratio"))
        detail = "连续放量下跌"
        if pattern_days is not None:
            detail += f" {pattern_days:.0f} 日"
        if ratio is not None:
            detail += f"，量比 {ratio:.2f}"
        fade_groups.append({"group": "volume", "detail": detail})
    elif str(technical.get("vol_price_status") or "") == "放量下跌":
        fade_groups.append({"group": "volume", "detail": "技术量价状态：放量下跌"})

    if (buy_count is not None and sell_count is not None and sell_count >= 3
            and sell_count >= buy_count + 2):
        fade_groups.append({"group": "models", "detail": f"量化模型卖出信号 {sell_count:.0f} 个，多于买入 {buy_count:.0f} 个"})

    # Optional candidate structure evidence (daily-p1-structure-v1).
    # Only surfaces empirically verified risk clues; never fabricates values when absent.
    structure = _mapping(details.get("structure_factors"))
    if structure:
        if structure.get("tpo60_position") == "above_va":
            dist_va = _number(structure.get("tpo60_dist_to_va_high_pct"))
            suffix = f"（高出上沿 {dist_va:+.1f}%）" if dist_va is not None else ""
            heat_evidence.append(f"处于60日价值中枢上方高位区{suffix}")
        if structure.get("resistance_low_vol_stall") is True:
            vol_r = _number(structure.get("volume_ratio_20"))
            stall_detail = (
                f"逼近20日前高且缩量滞涨（量比 {vol_r:.2f}）" if vol_r is not None
                else "逼近20日前高且缩量滞涨"
            )
            # 同源去重：前高缩量滞涨归入 structure 组（与 volume 组或顶部结构同源时不重复计 2 票）
            existing_struct = next((item for item in fade_groups if item.get("group") == "structure"), None)
            if existing_struct:
                existing_struct["detail"] = "；".join([existing_struct.get("detail", ""), stall_detail]).strip("；")
            else:
                fade_groups.append({"group": "structure", "evidence_id": "resistance_low_vol_stall", "detail": stall_detail})
        top_state = str(structure.get("top_structure_state") or "")
        if top_state in ("left_passivation", "structure_confirmed"):
            label = "顶部结构确认警示" if top_state == "structure_confirmed" else "顶部九转钝化警示"
            existing_struct = next((item for item in fade_groups if item.get("group") == "structure"), None)
            if existing_struct:
                existing_struct["detail"] = "；".join([existing_struct.get("detail", ""), label]).strip("；")
            else:
                fade_groups.append({"group": "structure", "evidence_id": f"top_{top_state}", "detail": label})

    # Empirically validated chip-distribution fade clue (60-stock causal ablation:
    # profit_ratio >= 85% + 5d peak upward shift >= +5% averaged -1.09% / -3.48% /
    # -6.52% over 5d/10d/20d; linear profit_ratio is NOT used as a buy score).
    chip_dist = _mapping(details.get("chip_distribution"))
    chip_fade_triggered = bool(chip_dist.get("available") and chip_dist.get("distribution_fade_risk"))
    if chip_fade_triggered:
        p_pct = _number(chip_dist.get("profit_ratio_pct"))
        s_pct = _number(chip_dist.get("peak_shift_5d_pct"))
        chip_detail = (
            f"高位筹码上移松动（盈利 {p_pct:.1f}%，近5日主峰上移 {s_pct:+.1f}%）"
            if p_pct is not None and s_pct is not None
            else "高位筹码上移松动（筹码派发退潮线索）"
        )
        fade_groups.append({"group": "chip_distribution", "detail": chip_detail})

    # Remove duplicate clues within a group so correlated features do not
    # inflate the apparent number of independent confirmations.
    grouped = {}
    for item in fade_groups:
        grouped.setdefault(item["group"], item)
    fade_groups = list(grouped.values())

    # Pure price-gain thresholds (1d >= 5% or 3d >= 9%) are disabled:
    # strong trend stocks with intact capital/volume flow should not be
    # hard-blocked by gain size alone; blocking relies on repeated_gap_fade
    # and is_hot + multi-group fade (退潮高风险) above.
    spike_reasons: list[str] = []
    chase_high_triggered = False
    chase_high_guard = {
        "triggered": chase_high_triggered,
        "change_1d": change_1d,
        "change_3d": change_3d,
        "change_5d": change_5d,
        "reasons": spike_reasons,
    }

    available = any(value is not None for value in (
        change_1d, change_3d, change_5d, chase, up_days, rsi, close_strength, upper_shadow,
        volume_ratio, buy_count, sell_count,
    )) or bool(price_action.get("available"))

    # A risk adjustment changes the review risk estimate, not a predicted
    # probability. A repeated fade or repeated wide/indecisive sessions carry
    # more weight than one isolated candle.
    price_action_risk_adjustment = 0
    if gap_fade_days >= 2:
        price_action_risk_adjustment = 12
    elif price_action_latest.get("high_open_fade"):
        latest_volume_ratio = _number(price_action_latest.get("volume_ratio"))
        price_action_risk_adjustment = 10 if latest_volume_ratio is not None and latest_volume_ratio >= 1.5 else 7
    if wide_neutral_days >= 2:
        price_action_risk_adjustment = max(price_action_risk_adjustment, 8)
    elif price_action_latest.get("wide_neutral"):
        price_action_risk_adjustment = max(price_action_risk_adjustment, 5)
    if chase_high_triggered:
        price_action_risk_adjustment = max(price_action_risk_adjustment, 10)
    if chip_fade_triggered:
        price_action_risk_adjustment = max(price_action_risk_adjustment, 8)
    if not available:
        level = "数据不足"
        block = False
        block_reason = ""
        summary = "短线热度数据不足，无法判断是否过热或退潮。"
    elif repeated_gap_fade:
        level = "重复高开低走风险"
        block = True
        block_reason = f"近3个交易日出现{gap_fade_days}次高开低走，短线承接反复偏弱，暂缓进入推荐"
        summary = f"{block_reason}；这是日线形态风控规则，不代表已证明主力出货或未来必跌。"
    elif is_hot and len(fade_groups) >= 2:
        level = "退潮高风险"
        block = True
        block_reason = "短线热度退潮高风险：过热后出现多组转弱线索，暂缓进入推荐"
        summary = "短期过热且价格、量能或量化卖出信号中至少两组转弱；按规则暂缓推荐。"
    elif chase_high_triggered:
        level = "脉冲拉升防追高"
        block = True
        block_reason = f"反马后炮/反追高拦截：{'；'.join(spike_reasons)}，突发拉升已过潜伏位，禁止事后翻多追高"
        summary = f"{block_reason}；等待回踩均线企稳后再评估。"
    elif is_hot and len(fade_groups) == 1:
        level = "退潮观察"
        block = False
        block_reason = ""
        summary = "短期偏热并出现一组转弱线索，继续观察；尚未达到暂缓推荐的组合条件。"
    elif is_hot:
        level = "短线偏热"
        block = False
        block_reason = ""
        summary = "短期涨幅/动量偏热，当前未见足够的退潮组合信号。"
    elif fade_groups:
        level = "转弱观察"
        block = False
        block_reason = ""
        summary = "观察到价格、量能或量化信号转弱，但缺少此前过热条件，不能归类为热度退潮。"
    elif price_action_latest.get("wide_neutral") or wide_neutral_days >= 2:
        level = "高波动观察"
        block = False
        block_reason = ""
        summary = "日线出现高振幅但收盘方向不明的情况，当前归为不确定性上升；不按微涨或微跌直接判强弱。"
    else:
        level = "未触发组合"
        block = False
        block_reason = ""
        summary = "现有规则未同时发现短期过热与多组转弱信号；不代表未来不会下跌。"

    if price_action_evidence:
        summary += " 盘面形态依据已单独列出；日线无法还原盘中波动先后顺序。"

    return {
        "available": available,
        "level": level,
        "is_hot": is_hot,
        "fade_group_count": len(fade_groups),
        "heat_evidence": heat_evidence,
        "fade_evidence": fade_groups,
        "price_action_evidence": price_action_evidence,
        "data_quality_warnings": data_quality_warnings,
        "price_action_risk_adjustment": price_action_risk_adjustment,
        "chase_high_guard": chase_high_guard,
        "chip_distribution": chip_dist if chip_dist.get("available") else None,
        "block_recommendation": block,
        "block_reason": block_reason,
        "summary": summary,
        "basis": "日线规则线索，未做历史校准；不还原盘中路径，不识别账户或真实主力，不是未来涨跌概率。",
    }
