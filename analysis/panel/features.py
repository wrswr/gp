"""从既有 inputs + 已装配 payload 段抽标准化特征。所有特征 Optional。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from analysis.panel.backtest_winrate import compute_backtest_winrate
from analysis.technical_analysis import TechnicalAnalysis as TA


def _num(v: Any) -> Optional[float]:
    """转 float；None/NaN/不可转 → None。"""
    if v is None:
        return None
    try:
        out = float(v)
    except (TypeError, ValueError):
        return None
    if isinstance(out, float) and (np.isnan(out) or np.isinf(out)):
        return None
    return out


def _last(series: Any) -> Optional[float]:
    """pandas Series 最后一个非 NaN 值 → float，否则 None。"""
    if series is None:
        return None
    try:
        s = series.dropna() if hasattr(series, "dropna") else pd.Series(series).dropna()
        if len(s) == 0:
            return None
        return float(s.iloc[-1])
    except Exception:  # noqa: BLE001
        return None


def _parse_day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return None


def _verified_empty_lhb_window(data: Dict[str, Any], required_days: int) -> bool:
    """Only treat absent LHB fields as zero when a complete, same-anchor window proves it."""
    if (data.get("data_status") != "verified_empty"
            or data.get("has_records") is not False
            or data.get("query_complete") is not True):
        return False
    start = _parse_day(data.get("query_start"))
    end = _parse_day(data.get("query_end"))
    if start is None or end is None or start > end:
        return False
    if start > end - timedelta(days=required_days):
        return False
    providers = data.get("provider_status") or []
    return any(
        isinstance(item, dict)
        and str(item.get("source_id") or "") in {"eastmoney_lhb", "sina_lhb"}
        and item.get("status") == "empty"
        and isinstance(item.get("metadata"), dict)
        and item["metadata"].get("query_complete") is True
        for item in providers
    )


def _verified_local_market_regime(inputs: Dict[str, Any]) -> str | None:
    """Use local index state only when all included indices are current and sourced."""
    snapshot = inputs.get("local_index_regime") or {}
    if not isinstance(snapshot, dict) or snapshot.get("status") != "available":
        return None
    as_of = str(snapshot.get("as_of") or "")[:10]
    expected = str(snapshot.get("expected_as_of") or "")[:10]
    latest = snapshot.get("latest_by_index") or {}
    evidence_ids = snapshot.get("evidence_ids") or []
    level = str(snapshot.get("level") or "").strip()
    if (not as_of or as_of != expected or not latest
            or any(str(value or "")[:10] != as_of for value in latest.values())
            or not evidence_ids
            or level not in {"risk_off", "caution", "neutral", "risk_on"}):
        return None
    return level


def _technical_features(df: Optional[pd.DataFrame]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "rsi": None, "macd_hist": None, "kdj_j": None,
        "ma_alignment": None, "boll_position": None, "volume_ratio": None,
        "history_days": None, "low_confidence": None, "confidence_note": None,
    }
    n = len(df) if df is not None else 0
    if df is not None:
        out["history_days"] = n
    if df is None or n < 35:  # 整体不可用：<35 给具体原因（E6/§6.7）
        if df is not None:
            out["confidence_note"] = f"历史仅 {n} 日（需 ≥35 日），技术指标暂不可用"
        return out
    close = df["close"]
    out["rsi"] = _last(TA.calculate_rsi(close, 14))
    try:
        _, _, hist = TA.calculate_macd(close)
        out["macd_hist"] = _last(hist)
    except Exception:  # noqa: BLE001
        pass
    try:
        _, _, j = TA.calculate_kdj(df["high"], df["low"], close)
        out["kdj_j"] = _last(j)
    except Exception:  # noqa: BLE001
        pass
    ma5, ma10, ma20 = (_last(TA.calculate_ma(close, p)) for p in (5, 10, 20))
    if None not in (ma5, ma10, ma20):
        if ma5 > ma10 > ma20:
            out["ma_alignment"] = "bull"
        elif ma5 < ma10 < ma20:
            out["ma_alignment"] = "bear"
        else:
            out["ma_alignment"] = "mixed"
    try:
        upper, _, lower = TA.calculate_bollinger_bands(close)
        u, lo, c = _last(upper), _last(lower), _last(close)
        if None not in (u, lo, c) and u > lo:
            out["boll_position"] = max(0.0, min(1.0, (c - lo) / (u - lo)))
    except Exception:  # noqa: BLE001
        pass
    vma = _last(TA.calculate_ma(df["volume"], 20))
    cur_vol = _last(df["volume"])
    if vma and vma > 0 and cur_vol is not None:
        out["volume_ratio"] = cur_vol / vma
    if n < 60:  # 35–59：短历史降级，指标已算但标注低置信（E6/§6.7）
        out["low_confidence"] = True
        out["confidence_note"] = f"历史 {n} 日（<60），部分指标置信度低"
    else:
        out["low_confidence"] = False
    return out


def extract_features(inputs: Dict[str, Any], sections: Dict[str, Any]) -> Dict[str, Any]:
    inputs = inputs or {}
    sections = sections or {}
    f: Dict[str, Any] = {}

    fundam = inputs.get("fundamental") or {}
    f["pe"] = _num(fundam.get("pe"))
    f["pb"] = _num(fundam.get("pb"))
    f["roe"] = _num(fundam.get("roe"))
    f["pe_industry_rank"] = _num(fundam.get("pe_industry_rank"))
    f["net_profit_yoy"] = _num(fundam.get("net_profit_yoy"))

    cf_details = (inputs.get("capital_flow") or {}).get("details") or {}
    order = cf_details.get("order_analysis") or {}
    if order.get("available") is False:
        order = {}
    f["main_net_inflow"] = _num(order.get("main_net_inflow"))
    f["super_large_net"] = _num(order.get("super_large_net"))
    f["retail_net_inflow"] = _num(order.get("retail_net_inflow"))
    f["capital_flow_source"] = order.get("data_source")
    f["capital_flow_data_as_of"] = order.get("data_as_of")
    f["capital_flow_source_url"] = order.get("source_url")
    f["capital_flow_basis"] = order.get("order_size_basis") or order.get("main_flow_basis")
    f["capital_flow_formal_usable"] = order.get("formal_usable_for_prediction") is True
    f["main_positive_days_5d"] = _num(cf_details.get("positive_days_5d"))

    mfd = sections.get("main_force_deep") or {}
    hsgt = mfd.get("hsgt") or {}
    f["north_delta_30d"] = _num(hsgt.get("delta_30d_pct"))
    dt = mfd.get("dragon_tiger") or {}
    seats = _num(dt.get("quant_seat_appearances"))
    lhb_net = _num(dt.get("net_inst_buy_30d"))
    if seats is None and _verified_empty_lhb_window(dt, 90):
        seats = 0.0
    if lhb_net is None and _verified_empty_lhb_window(dt, 30):
        lhb_net = 0.0
    f["quant_seat_appearances"] = seats
    f["lhb_net_inst_buy"] = lhb_net
    f["dragon_tiger_data_status"] = dt.get("data_status") or dt.get("status") or "unavailable"
    f["dragon_tiger_has_records"] = dt.get("has_records")
    f["dragon_tiger_source_ids"] = dt.get("source_ids") or []
    f["dragon_tiger_provider_status"] = dt.get("provider_status") or []
    f["dragon_tiger_query_complete"] = dt.get("query_complete") is True
    f["dragon_tiger_window_start"] = dt.get("query_start")
    f["dragon_tiger_window_end"] = dt.get("query_end") or dt.get("last_date")

    f.update(_technical_features(inputs.get("ohlcv")))

    cc = sections.get("chip_control") or {}
    f["control_degree"] = _num(cc.get("control_degree"))
    ih = sections.get("institutional_holdings") or {}
    hn = ih.get("holder_number") or {}
    # 户数 QoQ 变化：<0 = 户数减少（筹码集中, 多）→ "down"，>0 → "up"，0 → "flat"
    qoq = _num(hn.get("pct_change_qoq"))
    if qoq is None:
        f["holder_number_trend"] = None
    elif qoq < 0:
        f["holder_number_trend"] = "down"
    elif qoq > 0:
        f["holder_number_trend"] = "up"
    else:
        f["holder_number_trend"] = "flat"
    # 基金持仓 provider 仅返回单期（latest period），无上一期数据无法算增减持趋势，
    # 故 fund_hold_trend 暂留 None；改用「重仓家数 + 持仓市值」作为机构关注度信号
    # （见 indicators.build_indicators 的「重仓基金」卡）。趋势派生待后续补上一期再启用。
    fund_holds = ih.get("fund_holds") or {}
    fund_rows = fund_holds.get("rows") or []
    f["fund_hold_count"] = len(fund_rows) or None
    mv_total = 0.0
    for fr in fund_rows:
        mv = _num(fr.get("market_value"))
        if mv:
            mv_total += mv
    f["fund_hold_mv"] = mv_total or None
    f["fund_hold_trend"] = None

    qm = sections.get("quant_matrix") or {}
    reso = qm.get("multi_period_resonance") or {}
    bull, bear, neu = (_num(reso.get(k)) for k in ("bull", "bear", "neutral"))
    f["model_bull"] = bull
    f["model_bear"] = bear
    if bull is not None and bear is not None and neu is not None:
        total = bull + bear + neu
        f["model_total"] = total if total > 0 else None
        f["model_bull_ratio"] = bull / total if total > 0 else None
    else:
        f["model_total"] = None
        f["model_bull_ratio"] = None

    regime = inputs.get("market_regime")
    if regime in (None, "", "unknown", "unavailable"):
        regime = _verified_local_market_regime(inputs)
    f["market_regime"] = regime

    # ★ 差异化两项：Kronos 运行时 Phase 2（暂留 None）；回测胜率 Phase 3 已接入（纯 OHLCV）。
    f["kronos_direction"] = None
    f["backtest_winrate"] = compute_backtest_winrate(inputs.get("ohlcv"))
    return f
