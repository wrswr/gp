"""多空评审团 panel 引擎（纯规则，无 LLM）。Phase 1。"""
from __future__ import annotations

import datetime as _dt
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return _dt.datetime.now(_CN_TZ)

from typing import Any, Dict

from analysis.panel.engine import (
    classify_panel_style, compute_consensus, compute_great_divide,
    compute_schools, evaluate_all,
)
from analysis.panel.features import extract_features
from analysis.panel.indicators import build_indicators
from analysis.panel.registry import load_personas

# 决定 panel 整体 data_status 的关键数据源段
_KEY_SECTIONS = ("main_force_deep", "chip_control", "quant_matrix")


def _overall_status(
    inputs: Dict[str, Any],
    sections: Dict[str, Any],
    analysts: list[dict[str, Any]],
    indicators: list[dict[str, Any]],
) -> str:
    frame = inputs.get("ohlcv")
    has_ohlcv = frame is not None and len(frame) >= 35
    fundamental = inputs.get("fundamental") or {}
    has_fundamental = any(value is not None for value in fundamental.values())
    statuses = [(sections.get(k) or {}).get("data_status") for k in _KEY_SECTIONS]
    has_section_evidence = any(status not in (None, "unavailable") for status in statuses)
    if not (has_ohlcv or has_fundamental or has_section_evidence):
        return "unavailable"

    sources_complete = all(status == "fresh" for status in statuses)
    analysts_complete = bool(analysts) and all(
        not analyst.get("data_insufficient", True) for analyst in analysts
    )
    indicators_complete = bool(indicators) and all(
        indicator.get("data_status") in ("fresh", "derived_unvalidated")
        for indicator in indicators
    )
    if sources_complete and analysts_complete and indicators_complete:
        return "fresh"
    if any(status == "stale" for status in statuses) and not has_ohlcv and not has_fundamental:
        return "stale"
    return "partial"


def build_panel(inputs: Dict[str, Any], sections: Dict[str, Any]) -> Dict[str, Any]:
    """从既有 inputs + 已装配 payload 段构建多空评审团 panel。"""
    inputs = inputs or {}
    sections = sections or {}
    features = extract_features(inputs, sections)
    personas = load_personas()
    analysts = evaluate_all(personas, features)
    style = classify_panel_style(features)
    indicators = build_indicators(features)
    return {
        "data_status": _overall_status(inputs, sections, analysts, indicators),
        "last_updated": _cn_now().isoformat(timespec="seconds"),
        "note": features.get("confidence_note"),  # 短历史低置信标注（E6/§6.7）
        "style": style,
        "consensus": compute_consensus(analysts, style),
        "great_divide": compute_great_divide(analysts),
        "schools": compute_schools(analysts),
        "analysts": analysts,
        "indicators": indicators,
    }
