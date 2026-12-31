"""Stock Analysis Suite orchestrator — single entry per stock code, 5-min LRU cache."""

from __future__ import annotations

import datetime as _dt
from zoneinfo import ZoneInfo as _ZoneInfo

_CN_TZ = _ZoneInfo("Asia/Shanghai")

def _cn_now():
    return _dt.datetime.now(_CN_TZ)

import json
import logging
import math
import os
import time
from pathlib import Path
from threading import RLock
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from analysis.advanced_analysis import ChipAnalyzer, CapitalFlowAnalyzer
from analysis import fundamental_data_collector
from analysis.fundamental_data_collector import FundamentalDataCollector
from analysis.investor_sentiment import InvestorSentimentAnalyzer
from analysis.llm_service import LLMAnalyzer
from analysis.technical_analysis import QuantitativeModels, TechnicalAnalysis
from analysis.analysis_overlay import build_overlay, merge_overlay
from analysis.limit_up_patterns import RECENT_DAYS, backtest_all, bars_from_dataframe, detect_all
from analysis import outcome_markers
from data_store import kv_repo
from data_store.data_coverage_repo import AdjustmentBasisConflictError
from data_store.ohlcv_fetch import DailyRangeUnavailableError


logger = logging.getLogger(__name__)

_DEFAULT_TTL_SECONDS = 300  # 5 minutes per spec §3
_OVERLAY_NS = "analysis_overlay"


def _unavailable_overlay(tier: str, reason: str) -> dict:
    return {"data_status": "unavailable", "last_updated": None, "reviewed": False,
            "tier": tier, "great_divide_override": None, "risks": [],
            "panel_insights": {}, "buy_zones": None, "narrative_override": None,
            "reason": reason}
# 按需补偿日线时的回溯窗口（~2 年）。覆盖 MA60 / 120 日回撤 / 60 日年化波动率所需历史，
# Eastmoney 一次请求即返回，命中后写库缓存，后续读取不再触网。
_FETCH_LOOKBACK_DAYS = 730
# 新股/次新股自动拉取成功但历史天然不足 min_rows 时的放行下限：
# 上市不足 35 个交易日的股票（如 688825 仅 13 天）也能进入下游降级计算，
# 量化模型基于短历史仍可产出信号，面板标注低置信而非整页「数据不足」。
_NEW_IPO_MIN_ROWS = 5

# 行数够但最后一根 K 线过期时的补偿退避窗口(秒)。停牌/退市/长假补不动是常态,
# 没有退避就会每次打开个股分析都空打一次网络。
_STALE_REFRESH_TTL = 1800


def _related_news_freshness(fetched_at: Any, *, now: Optional[_dt.datetime] = None) -> tuple[str, Optional[str]]:
    """Evaluate snapshot age without treating timezone parse errors as fresh."""
    try:
        raw = str(fetched_at or "").strip()
        if not raw:
            raise ValueError("missing fetched_at")
        captured = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if captured.tzinfo is None:
            captured = captured.astimezone()
        current = now or _dt.datetime.now(_dt.timezone.utc)
        if current.tzinfo is None:
            current = current.astimezone()
        age_seconds = (current.astimezone(captured.tzinfo) - captured).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return "stale", "抓取时间戳缺失或无法解析，无法确认资讯新鲜度"
    if age_seconds < 0:
        return "stale", "抓取时间晚于当前时间，无法确认资讯新鲜度"
    if age_seconds < 6 * 3600:
        return "fresh", None
    return "stale", "最近一次抓取已超过 6 小时"


_REGIME_BASE = {"bull": 50, "sideways": 35, "bear": 15}

# 「入选后表现标记」本地推导用的评分器:懒加载 + 全局缓存(构造要读运行时评分配置,
# 每次个股分析都新建纯属浪费)。失败只降级为"技术分/追高风险缺失",绝不影响套件装配。
_MARKER_SCORER: Any = None
_MARKER_SCORER_UNAVAILABLE = False
_MARKER_SCORER_LOCK = RLock()


def _marker_scorer():
    """返回共享的 OpportunityScorer 实例;不可用时返回 None。"""
    global _MARKER_SCORER, _MARKER_SCORER_UNAVAILABLE
    if _MARKER_SCORER is not None or _MARKER_SCORER_UNAVAILABLE:
        return _MARKER_SCORER
    with _MARKER_SCORER_LOCK:
        if _MARKER_SCORER is not None or _MARKER_SCORER_UNAVAILABLE:
            return _MARKER_SCORER
        try:
            from analysis.opportunity_scorer import OpportunityScorer
            _MARKER_SCORER = OpportunityScorer()
        except Exception as exc:  # noqa: BLE001
            _MARKER_SCORER_UNAVAILABLE = True
            logger.warning("标记因子评分器不可用，技术分/追高风险按缺失处理: %s", exc)
        return _MARKER_SCORER


def compute_main_force_phase_score(
    control_degree: float,
    recent_main_positive_days: int,
    main_net: float,
    retail_net: float,
) -> int:
    """5维评分①. Spec §4 ①.

    0.5 * control_degree + 0.3 * continuity_score + 0.2 * retail_normalized
    """
    continuity = min(100.0, recent_main_positive_days * 20.0)
    # NOTE: Symmetric formula `abs(retail/main)` instead of spec §4 ① prose
    # `max(0, -retail/|main|)`. Symmetric form captures both 吸筹 and 派发 phases
    # (spec design-doc §4 ① to be amended in follow-up doc commit).
    if main_net == 0:
        retail_norm = 0.0
    else:
        retail_norm = abs(retail_net) / abs(main_net) * 100.0
    score = 0.5 * control_degree + 0.3 * continuity + 0.2 * min(100.0, retail_norm)
    return int(round(score))


def compute_market_cycle_score(regime: str, capital_flow_ratio: float) -> int:
    """5维评分②. Spec §4 ②. regime ∈ {bull, sideways, bear}."""
    base = _REGIME_BASE.get(regime, 35)
    score = base + 30.0 * max(0.0, min(1.0, capital_flow_ratio))
    return int(round(min(100.0, score)))


def compute_volume_price_game_score(
    buy_signal_count: int,
    total_models: int,
    sell_signal_count: int,
) -> int:
    """5维评分③. Spec §4 ③.

    量化模型经常以「观望」为主。旧实现只看买入票数，4 多 / 5 空 / 21 观望
    会被压成 13 分并误标「空头占优」。这里改用多空净差归一到 0–100：
    50 为多空均衡，大量观望不会天然等同于空头。
    """
    if (total_models <= 0 or min(buy_signal_count, sell_signal_count) < 0
            or buy_signal_count + sell_signal_count > total_models):
        raise ValueError("量化模型投票计数缺失或不一致")
    net = (buy_signal_count - sell_signal_count) / total_models
    score = 50.0 + net * 50.0
    return int(round(max(0.0, min(100.0, score))))


def count_quant_signals(df: "pd.DataFrame") -> Dict[str, Any]:
    """在一段 OHLCV 行情上跑 30 个量化模型，统计末根 K 的多/空/观望票数。

    与 ``StockAnalysisSuite._run_quant_models`` 同口径（信号末值 1→多 / -1→空 /
    其余→观望），抽成模块级纯函数，便于投资机会挖掘等链路在不实例化完整套件
    （及其网络/缓存依赖）的前提下复用。``df`` 至少需 ``open/high/low/close/volume``
    五列，其余指标由 ``QuantitativeModels`` 自行派生。
    """
    models = QuantitativeModels(df)
    models.run_all_models()
    perf = getattr(models, "models_performance", {}) or {}
    signals = getattr(models, "signals", {}) or {}
    expected_total = len(perf) if isinstance(perf, dict) and perf else len(signals)
    buy = sell = hold = 0
    per_model: list = []
    missing_models: list[str] = []
    for name, signal_series in signals.items():
        try:
            if hasattr(signal_series, "iloc"):
                if len(signal_series) == 0:
                    raise ValueError("empty signal series")
                last = signal_series.iloc[-1]
            elif hasattr(signal_series, "__len__") and not isinstance(signal_series, (str, bytes)):
                if len(signal_series) == 0:
                    raise ValueError("empty signal series")
                last = signal_series[-1]
            else:
                last = signal_series
            numeric = float(last)
            if not np.isfinite(numeric) or numeric not in (-1.0, 0.0, 1.0):
                raise ValueError("signal is not a finite -1/0/1 value")
            last_val = int(numeric)
        except Exception:  # noqa: BLE001 — missing/invalid signal is not an observed hold vote
            last_val = None
            missing_models.append(str(name))
        if last_val == 1:
            buy += 1
        elif last_val == -1:
            sell += 1
        elif last_val == 0:
            hold += 1
        name_cn = (perf.get(name) or {}).get("中文名称")
        per_model.append({
            "model": str(name),
            "name_cn": str(name_cn) if name_cn else None,
            "signal": last_val,
        })
    missing_models.extend(str(name) for name in perf if name not in signals)
    total = buy + sell + hold
    coverage_complete = expected_total > 0 and total == expected_total and not missing_models
    return {
        "buy_signal_count": buy,
        "sell_signal_count": sell,
        "hold_signal_count": hold,
        "total": total,
        "expected_total": expected_total,
        "coverage_complete": coverage_complete,
        "signal_coverage": {
            "evaluated": total,
            "expected": expected_total,
            "missing_models": sorted(set(missing_models)),
        },
        "per_model": per_model,
    }


def _validated_model_counts(models: Any) -> Optional[Dict[str, int]]:
    """Return complete, internally consistent model vote counts; never infer missing votes."""
    if not isinstance(models, dict) or models.get("coverage_complete") is not True:
        return None
    try:
        buy = int(models["buy_signal_count"])
        sell = int(models["sell_signal_count"])
        hold = int(models["hold_signal_count"])
        total = int(models["total"])
        expected = int(models["expected_total"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if min(buy, sell, hold) < 0 or total <= 0 or expected <= 0:
        return None
    if buy + sell + hold != total or total != expected:
        return None
    return {"buy": buy, "sell": sell, "hold": hold, "total": total}


def compute_chip_structure_score(concentration_pct: float, profit_ratio_pct: float) -> int:
    """5维评分④. Spec §4 ④.

    clip(100 - concentration*2, 0, 100) * 0.5 + (100 - |profit_ratio - 50|) * 0.5
    """
    a = max(0.0, min(100.0, 100.0 - concentration_pct * 2.0)) * 0.5
    b = (100.0 - abs(profit_ratio_pct - 50.0)) * 0.5
    return int(round(a + b))


def build_chip_supply_pressure(chip_control: dict, ohlcv: pd.DataFrame | None) -> dict:
    """Build a descriptive, non-scored chip-supply snapshot from vendor estimates.

    The winner ratio and cost percentiles are provider estimates for the whole
    market float; they do not identify retail/institutional account cost bases.
    No interpretation is emitted when the provider snapshot is stale or its
    as-of date differs from the latest quote date.
    """
    chip_control = chip_control if isinstance(chip_control, dict) else {}
    vendor_distribution = chip_control.get("cyq_distribution")
    vendor_distribution = vendor_distribution if isinstance(vendor_distribution, dict) else {}
    derived = chip_control.get("price_volume_distribution_estimate")
    is_derived = not vendor_distribution and isinstance(derived, dict) and derived.get("available")
    if is_derived:
        distribution = {
            "data_source": derived.get("data_source"), "as_of": derived.get("as_of"),
            "retrieved_at": None,
            "profit_ratio_pct": derived.get("profit_ratio_estimate_pct"),
            "cost_90_low": derived.get("cost_90_low_estimate"),
            "cost_90_high": derived.get("cost_90_high_estimate"),
            "cost_70_low": derived.get("cost_70_low_estimate"),
            "cost_70_high": derived.get("cost_70_high_estimate"),
            "avg_cost": derived.get("average_traded_price_estimate"),
        }
        provider_status = "derived_estimate"
    else:
        distribution = vendor_distribution
        provider_status = chip_control.get("cyq_data_status") or "unavailable"

    def number(value):
        try:
            result = float(value)
            return result if np.isfinite(result) else None
        except (TypeError, ValueError):
            return None

    def date_text(value):
        if value in (None, ""):
            return None
        try:
            parsed = pd.to_datetime(str(value), errors="coerce")
            return None if pd.isna(parsed) else parsed.date().isoformat()
        except (TypeError, ValueError, OverflowError):
            return None

    quote_as_of = None
    current_price = None
    if isinstance(ohlcv, pd.DataFrame) and not ohlcv.empty:
        latest = ohlcv.iloc[-1]
        current_price = number(latest.get("close"))
        quote_as_of = date_text(
            latest.get("timestamps", latest.get("ts", latest.get("date")))
        )

    chip_as_of = date_text(distribution.get("as_of"))
    winner_pct = number(distribution.get("profit_ratio_pct"))
    if winner_pct is not None and not 0 <= winner_pct <= 100:
        winner_pct = None
    cost_90_low = number(distribution.get("cost_90_low"))
    cost_90_high = number(distribution.get("cost_90_high"))
    cost_70_low = number(distribution.get("cost_70_low"))
    cost_70_high = number(distribution.get("cost_70_high"))
    avg_cost = number(distribution.get("avg_cost"))

    base = {
        "signal_status": "unavailable",
        "data_status": provider_status,
        "data_source": distribution.get("data_source"),
        # Keep the real upstream failure visible beside any non-scored local
        # diagnostic estimate; otherwise the page only says "unavailable".
        "provider_diagnostic": str(chip_control.get("reason") or "").strip() or None,
        "chip_as_of": chip_as_of or distribution.get("as_of"),
        "quote_as_of": quote_as_of,
        "retrieved_at": distribution.get("retrieved_at"),
        "reference_close": current_price,
        "estimated_winner_pct": winner_pct,
        "estimated_not_winning_pct": round(100.0 - winner_pct, 2) if winner_pct is not None else None,
        "avg_cost": avg_cost,
        "cost_70_low": cost_70_low,
        "cost_70_high": cost_70_high,
        "cost_90_low": cost_90_low,
        "cost_90_high": cost_90_high,
        "distance_to_avg_cost_pct": (
            round((current_price / avg_cost - 1.0) * 100.0, 2)
            if current_price is not None and avg_cost is not None and avg_cost > 0 else None
        ),
        "cost_band_position": "unknown",
        "interpretation": "筹码分布数据不可用，本次不判断抛压。",
        "caveat": "筹码成本和获利比例是全市场模型估算，不识别散户或机构账户成本；该提示不计入综合评分。",
    }
    if not distribution or (provider_status == "unavailable" and not is_derived):
        return base

    if is_derived:
        if not chip_as_of or not quote_as_of or chip_as_of != quote_as_of:
            base.update({
                "signal_status": "date_mismatch" if chip_as_of and quote_as_of else "date_unknown",
                "interpretation": "本地量价估算与行情截止日不一致，只展示原值，不生成抛压提示。",
            })
            return base
        if (current_price is None or current_price <= 0 or cost_90_low is None
                or cost_90_high is None or cost_90_low <= 0 or cost_90_high < cost_90_low):
            base.update({
                "signal_status": "incomplete",
                "interpretation": "本地价量分布区间无效，不生成抛压提示。",
            })
            return base
        if current_price < cost_90_low:
            position = "below_cost_band"
            interpretation = "本地成交价量估算显示收盘价低于90%成本带下沿；仅是历史成交分布代理，不能代表当前持仓或确认抛压。"
        elif current_price > cost_90_high:
            position = "above_cost_band"
            interpretation = "本地成交价量估算显示收盘价高于90%成本带上沿；仅是历史成交分布代理，不能代表当前持仓或确认抛压。"
        else:
            position = "inside_cost_band"
            interpretation = "本地成交价量估算显示收盘价位于90%成本带内；不能据此确认当前持仓成本或抛压方向。"
        base.update({
            "signal_status": "derived_estimate",
            "cost_band_position": position,
            "interpretation": interpretation,
            "caveat": distribution.get("caveat") or "按近60个交易日QFQ OHLCV成交量衰减分布估算；不是供应商筹码快照，不识别股东/主力账户。",
        })
        return base

    if provider_status == "stale":
        base.update({
            "signal_status": "stale",
            "interpretation": "筹码数据来自旧缓存，只展示指标，不生成当前抛压判断。",
        })
        return base

    source = str(distribution.get("data_source") or "").strip()
    retrieved_at = pd.to_datetime(distribution.get("retrieved_at"), errors="coerce")
    if (not source or source.lower() in {"unknown", "来源未知", "来源未记录"}
            or pd.isna(retrieved_at)):
        base.update({
            "signal_status": "provenance_incomplete",
            "interpretation": "筹码来源或接收时间未记录，只展示快照，不生成当前抛压判断。",
        })
        return base

    if provider_status != "fresh":
        base.update({
            "signal_status": "unconfirmed",
            "interpretation": "筹码数据状态未确认，只展示快照，不生成当前抛压判断。",
        })
        return base

    if not chip_as_of or not quote_as_of:
        base.update({
            "signal_status": "date_unknown",
            "interpretation": "筹码日期或行情日期缺失，只展示指标，不生成抛压判断。",
        })
        return base

    if chip_as_of and quote_as_of and chip_as_of != quote_as_of:
        base.update({
            "signal_status": "date_mismatch",
            "interpretation": "筹码快照日期与行情日期不一致，只展示指标，不生成当前抛压判断。",
        })
        return base

    if (current_price is None or current_price <= 0
            or cost_90_low is None or cost_90_high is None
            or cost_90_low <= 0 or cost_90_high < cost_90_low):
        base.update({
            "signal_status": "incomplete",
            "interpretation": "最新收盘价或90%成本区间缺失/无效，无法定位潜在供给区。",
        })
        return base

    if current_price < cost_90_low:
        position = "below_cost_band"
        interpretation = "最新收盘价低于估算的90%成本带下沿，上方可能有解套供给；需结合接近成本区时的换手和资金流验证。"
    elif current_price > cost_90_high:
        position = "above_cost_band"
        interpretation = "最新收盘价高于估算的90%成本带上沿，估算多数筹码处于盈利状态；需观察放量和资金流出是否确认兑现压力。"
    else:
        position = "inside_cost_band"
        interpretation = "最新收盘价处于估算的90%成本带内，单凭成本分布无法确定抛压方向；需结合换手和资金流观察。"

    base.update({
        "signal_status": "ready",
        "cost_band_position": position,
        "interpretation": interpretation,
    })
    return base


def compute_performance_score(
    pe_percentile_rank: Optional[float],
    roe_pct: Optional[float],
    yoy_growth_pct: Optional[float],
) -> Optional[int]:
    """Score only observed fundamental components; never neutral-fill missing factors."""
    components = []
    if pe_percentile_rank is not None:
        components.append((100.0 - max(0.0, min(100.0, float(pe_percentile_rank))), 0.35))
    if roe_pct is not None:
        roe = float(roe_pct)
        components.append((100.0 if roe >= 15 else (0.0 if roe <= 5 else (roe - 5.0) * 10.0), 0.35))
    if yoy_growth_pct is not None:
        growth = float(yoy_growth_pct)
        growth_score = 100.0 if growth >= 50 else (max(0.0, 50.0 + growth) if growth <= 0 else 50.0 + growth)
        components.append((growth_score, 0.30))
    if not components:
        return None
    weight = sum(w for _, w in components)
    return int(round(sum(value * w for value, w in components) / weight))


def compute_industry_prosperity_score(
    sector_chg_pct: "float | None",
    sector_moneyflow_net: "float | None",
    pe_industry_percentile: "float | None",
    rank_in_industry_pct: "float | None",
) -> "int | None":
    """行业景气度 0-100；全 None 返回 None。
    板块涨跌 0.30 + 板块资金 0.30 + PE便宜度 0.20 + 行业排名 0.20。"""
    components = []
    if sector_chg_pct is not None:
        components.append((max(0.0, min(100.0, 50.0 + float(sector_chg_pct) * 5.0)), 0.30))
    if sector_moneyflow_net is not None:
        # ±3亿元映射到±50分，封顶；无来源数据时不填 0。
        mf = float(sector_moneyflow_net) / 3.0e8
        components.append((max(0.0, min(100.0, 50.0 + mf * 50.0)), 0.30))
    if pe_industry_percentile is not None:
        components.append((100.0 - max(0.0, min(100.0, float(pe_industry_percentile))), 0.20))
    if rank_in_industry_pct is not None:
        components.append((max(0.0, min(100.0, float(rank_in_industry_pct))), 0.20))
    if not components:
        return None
    weight = sum(w for _, w in components)
    score = sum(value * w for value, w in components) / weight
    return int(round(max(0.0, min(100.0, score))))


def compute_business_prosperity_score(
    revenue_yoy_pct: "float | None",
    profit_yoy_pct: "float | None",
    gross_margin_trend: "float | None",
    roe_pct: "float | None",
) -> "int | None":
    """个股业务景气度 0-100；全 None 返回 None。
    营收YoY 0.30 + 净利YoY 0.35 + 毛利率趋势 0.15 + ROE 0.20。"""
    components = []
    if revenue_yoy_pct is not None:
        components.append((max(0.0, min(100.0, 50.0 + float(revenue_yoy_pct))), 0.30))
    if profit_yoy_pct is not None:
        components.append((max(0.0, min(100.0, 50.0 + float(profit_yoy_pct))), 0.35))
    if gross_margin_trend is not None:
        components.append((max(0.0, min(100.0, 50.0 + float(gross_margin_trend) * 10.0)), 0.15))
    if roe_pct is not None:
        roe = float(roe_pct)
        components.append((100.0 if roe >= 15 else (0.0 if roe <= 0 else roe / 15.0 * 100.0), 0.20))
    if not components:
        return None
    weight = sum(w for _, w in components)
    score = sum(value * w for value, w in components) / weight
    return int(round(max(0.0, min(100.0, score))))


def _unavailable_section(reason: str) -> dict:
    return {
        "data_status": "unavailable",
        "last_updated": None,
        "reason": reason,
    }


def _missing(label: str = "数据不足", reason: str = "数据采集失败") -> Dict[str, Any]:
    return {"score": None, "label": label, "reason": reason}


def _to_optional_float(v) -> Optional[float]:
    """把 'N/A'/None/非数值统一成 None，数值（含纯数字字符串）转 float、NaN 也归 None。

    radar 各维度评分函数签名均为 Optional[float]，但真实采集器常回 'N/A' 字符串；
    不归一会让 `'N/A' >= 15` 等比较抛 TypeError 被 except 吞成「数据不足」（E4 假阴性）。
    """
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return None if f != f else f  # NaN → None
    try:
        f = float(str(v).strip())
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def _latest_match(base: Path, patterns: list) -> "Path | None":
    if not base.exists():
        return None
    candidates: list = []
    for pattern in patterns:
        candidates.extend(base.glob(pattern))
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def _report_entry(path: "Path | None") -> Dict[str, Any]:
    if path is None:
        return {"found": False, "path": None, "updated_at": None}
    return {
        "found": True,
        "path": str(path),
        "updated_at": _dt.datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
    }


class StockAnalysisSuite:
    """Orchestrates per-stock analysis (overview / risk_control / AI payload).

    Thread-safe in-memory TTL cache keyed by stock_code. Cache value is the full
    suite payload as a JSON-serializable dict.
    """

    def __init__(
        self,
        ttl_seconds: float = _DEFAULT_TTL_SECONDS,
        reports_root: Optional[Path] = None,
        institutional_providers: Optional[Dict[str, Any]] = None,
        auto_fetch: bool = True,
    ) -> None:
        self._ttl = float(ttl_seconds)
        self._cache: Dict[str, tuple[float, Dict[str, Any]]] = {}
        self._lock = RLock()
        self._compute_locks = tuple(RLock() for _ in range(64))
        self._reports_root = Path(reports_root) if reports_root else Path("reports/stock_suite")
        self._inst_providers = institutional_providers or {}
        # 本地 OHLCV 不足时是否按需向数据源补偿（spec §6.7 + 用户「立马补偿数据」要求）。
        # 生产默认开启；单测验证纯本地降级阶梯时关闭以保持离线/幂等。
        self._auto_fetch = bool(auto_fetch)
        # code → 上次补偿尝试的 monotonic 时刻，失败时避免逐请求反复打网络。
        self._fetch_attempts: Dict[str, float] = {}
        # Keep the last strict current-review fetch failure per code so a
        # stale local snapshot cannot silently masquerade as a fresh result.
        self._daily_fetch_errors: Dict[str, Exception] = {}
        # code → 上次「因数据陈旧」发起补偿的时刻。行数够但日期旧时也要补，
        # 但停牌/退市/长假会永远补不动，故按 _STALE_REFRESH_TTL 退避，避免每次
        # 打开个股分析都空打一次网络。
        self._stale_refreshes: Dict[str, float] = {}

    def get_full_payload(self, code: str) -> Dict[str, Any]:
        with self._compute_locks[hash(code) % len(self._compute_locks)]:
            now = time.monotonic()
            with self._lock:
                cached = self._cache.get(code)
                if cached and now - cached[0] < self._ttl:
                    return cached[1]
            payload = self._compute_full_payload(code)
            with self._lock:
                self._cache[code] = (now, payload)
            return payload

    def invalidate(self, code: str) -> None:
        with self._compute_locks[hash(code) % len(self._compute_locks)], self._lock:
            self._cache.pop(code, None)

    def trigger_ai_interpretation(
        self,
        code: str,
        name: str = "",
        model_full_key: Optional[str] = None,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """Block third-party directional interpretation for stock research."""
        return {"success": False, "status": "disabled", "reason": "third_party_ai_judgment_disabled", "message": "股票研判只使用 Lumo 自有逻辑。"}
        if force_refresh:
            self.invalidate(code)
        suite_data = self.get_full_payload(code)
        payload = self.build_llm_payload(code, name or code, suite_data)
        analyzer = LLMAnalyzer()
        ok, text, tokens = analyzer.interpret_stock_markdown(payload, model_full_key)
        now_iso = _cn_now().isoformat(timespec="seconds")
        if not ok:
            return {
                "success": False,
                "status": "failed",
                "error": text,
                "generated_at": now_iso,
            }
        self._reports_root.mkdir(parents=True, exist_ok=True)
        ts = _cn_now().strftime("%Y%m%d_%H%M%S")
        path = self._reports_root / f"{code}_{ts}.md"
        path.write_text(text, encoding="utf-8")
        return {
            "success": True,
            "status": "ready",
            "report": text,
            "token_usage": tokens,
            "generated_at": now_iso,
            "cached_path": str(path),
        }

    def trigger_panel_overlay(
        self,
        code: str,
        tier: str = "deep",
        *,
        llm_caller=None,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """Block third-party panel judgments before data fetch or cache access."""
        overlay = _unavailable_overlay(str(tier or "lite"), "third_party_ai_judgment_disabled")
        return {"success": False, "overlay": overlay, "merged_panel": {}}
        if force_refresh:
            self.invalidate(code)
        suite_data = self.get_full_payload(code)
        panel = suite_data.get("panel") or {}
        overlay = build_overlay(panel, suite_data, tier, llm_caller=llm_caller)
        try:
            kv_repo.set_(_OVERLAY_NS, str(code), overlay)
        except Exception:  # noqa: BLE001
            pass
        return {
            "success": bool(overlay.get("reviewed")),
            "overlay": overlay,
            "merged_panel": merge_overlay(panel, overlay),
        }

    def _compute_full_payload(self, code: str) -> Dict[str, Any]:
        """Assemble overview / risk_control / cached_reports + AI stub. Spec §5.1."""
        warnings_: list = []
        inputs: Dict[str, Any] = {}
        chip_control: dict | None = None
        try:
            inputs = self._collect_inputs(code)
            # Collect the adapter snapshot before computing the overview. The
            # former order scored the local OHLCV estimate first, then fetched
            # CYQ only for the detail tab, so a real adapter result never
            # reached the chip_structure radar dimension.
            try:
                chip_control = self._collect_chip_control(code, chip=inputs.get("chip"))
            except Exception as exc:  # noqa: BLE001
                warnings_.append(f"chip_control 装配失败：{exc}")
                chip_control = {
                    "data_status": "unavailable",
                    "cyq_data_status": "unavailable",
                    "reason": f"筹码适配器装配失败：{exc}",
                    "cyq_distribution": None,
                }
            inputs["chip_control"] = chip_control
            overview = self.compute_overview(code, inputs=inputs)
        except (AdjustmentBasisConflictError, DailyRangeUnavailableError):
            raise
        except Exception as exc:  # noqa: BLE001
            overview = None
            warnings_.append(f"overview 装配失败：{exc}")
        try:
            if inputs.get("ohlcv") is not None:
                risk = self._risk_control_from_frame(inputs["ohlcv"])
            elif inputs.get("ohlcv_error"):
                risk = {"available": False, "reason": inputs["ohlcv_error"]}
            else:
                risk = self.compute_risk_control(code)
        except (AdjustmentBasisConflictError, DailyRangeUnavailableError):
            raise
        except Exception as exc:  # noqa: BLE001
            risk = {"available": False, "reason": str(exc)}
            warnings_.append(f"risk_control 装配失败：{exc}")
        try:
            cached = self.collect_cached_reports(code)
        except Exception as exc:  # noqa: BLE001
            cached = {"opportunity": _report_entry(None), "batch_analysis": _report_entry(None)}
            warnings_.append(f"cached_reports 读取失败：{exc}")
        # 机构深度挖掘顶层 key。chip_control 透传本地已算的控盘度（spec §0.1）；
        # main_force_deep / institutional_holdings 经 provider 自动拉取 akshare 写库。
        # 逐块隔离：任一 section 取数失败只降级它自己并在 warnings 留痕，不能把整个
        # 套件打成 success=False —— 那样用户在默认的「综合总览」tab 上只剩一条报错
        # （实测 300684：机构调研 provider 遇 Tushare NaN 抛 AttributeError 吃掉整页）。
        def _section(key: str, fn, *args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                warnings_.append(f"{key} 装配失败：{exc}")
                return _unavailable_section(f"{key} 装配失败：{exc}")

        from analysis.review_risk_scenarios import load_review_risk_scenarios

        risk_scenarios = _section("risk_scenarios", load_review_risk_scenarios, code)
        main_force_deep = _section("main_force_deep", self._collect_main_force_deep, code)
        # Deep/holder evidence is assembled after the overview inputs. Attach its real
        # freshness to the same coverage signal so old records are not mislabeled missing or fresh.
        if isinstance(overview, dict):
            for signal in overview.get("key_signals") or []:
                if signal.get("label") != "数据覆盖/时效":
                    continue
                sources = dict(signal.get("sources") or {})
                status = str(main_force_deep.get("data_status") or "unavailable")
                sources["main_force_deep"] = {
                    "status": status,
                    "complete": status == "fresh",
                    "as_of": main_force_deep.get("last_updated"),
                    "reason": main_force_deep.get("reason"),
                }
                signal["sources"] = sources
                available_count = sum(
                    1 for item in sources.values()
                    if isinstance(item, dict) and item.get("status") != "unavailable"
                )
                complete_count = sum(
                    1 for item in sources.values()
                    if isinstance(item, dict) and item.get("complete")
                )
                signal["value"] = "完整" if complete_count == len(sources) else (
                    "部分" if available_count else "数据不足"
                )
                signal["tone"] = "info" if signal["value"] == "完整" else "warn"
                break
        institutional_holdings = _section(
            "institutional_holdings", self._collect_institutional_holdings, code)
        if chip_control is None:
            chip_control = _section(
                "chip_control", self._collect_chip_control, code, chip=inputs.get("chip"))
        supply_pressure = _section(
            "supply_pressure", build_chip_supply_pressure, chip_control, inputs.get("ohlcv"))
        chip_control = {**chip_control, "supply_pressure": supply_pressure}
        quant_matrix = _section(
            "quant_matrix", self._collect_quant_matrix, code, models=inputs.get("models"))
        limit_up_screening = _section(
            "limit_up_screening", self._collect_limit_up_patterns, code, inputs)
        panel = _section("panel", self._collect_panel, code, inputs, {
            "main_force_deep": main_force_deep,
            "institutional_holdings": institutional_holdings,
            "chip_control": chip_control,
            "quant_matrix": quant_matrix,
            "limit_up_screening": limit_up_screening,
            "overview": overview,
        })
        return {
            "overview": overview,
            "risk_control": risk,
            "daily_ohlcv_input": self._daily_ohlcv_input_summary(inputs.get("ohlcv")),
            "risk_scenarios": risk_scenarios,
            "cached_reports": cached,
            "ai_interpretation": {
                "status": "disabled",
                "report": None,
                "token_usage": None,
                "generated_at": None,
                "reason": "third_party_ai_judgment_disabled",
            },
            "stub_tabs": [
                "market_cycle", "main_force_phase", "volume_price_game",
                "chip_structure", "performance", "probability", "limit_up_screening",
                "related_news",
            ],
            "warnings": warnings_,
            "main_force_deep": main_force_deep,
            "institutional_holdings": institutional_holdings,
            "chip_control": chip_control,
            "supply_pressure": supply_pressure,
            "quant_matrix": quant_matrix,
            "limit_up_screening": limit_up_screening,
            "related_news": _section("related_news", self._collect_related_news, code),
            "outcome_markers": _section(
                "outcome_markers", self._collect_outcome_markers, code, inputs),
            "panel": panel,
            "analysis_overlay": _section(
                "analysis_overlay", self._collect_analysis_overlay, code),
        }

    def _collect_outcome_markers(self, code: str, inputs: dict | None) -> dict:
        """入选后表现标记(见 analysis/outcome_markers.py)。

        取数优先级:
        1. 该股**上一次机会挖掘入选**时已入库的标记 —— 与报告口径逐字一致, 不重算;
        2. 从未入选(或旧版 run 未存标记)时, 用个股分析本地可得的因子现场计算。
           技术分/追高风险由机会挖掘评分链路产出, 不在本链路, 故按缺失处理并在
           ``missing_factors`` 中显式列出, 避免"没触发"被误读成"没风险"。

        有入库标记时**不止回放历史**: 同时按当前数据现场推导一份挂在 ``current``,
        并给出两份之间的标记增减(``current['gained']`` / ``current['lost']``),
        让"上次入选那天什么样"和"现在什么样"并排可比。顶层各字段仍是那次入选当天
        的口径, 以保持与当时的机会挖掘报告逐字一致。

        「上一次」的边界取 ``current`` 的截止日(最后一根 K 线): 挖掘几乎每个交易日
        都跑, 拿不带边界的"最近一次入选"会命中**当天**那行, 两侧就是同一天的数据,
        gained/lost 恒空、体质分毫厘不差 —— 比较退化成自己跟自己比。当天入选且再无
        更早记录时, 只回放当天那份, 不再并排一份同日的自己。
        """
        current = self._current_marker_block(code, inputs)
        boundary = current.get("as_of") or _cn_now().date().isoformat()

        previous = self._stored_item(code, before_date=boundary)
        block = self._stored_marker_block(previous) if previous else None
        if block:
            stored_keys = {m.get("key") for m in block["markers"] if isinstance(m, dict)}
            current_keys = {m.get("key") for m in (current["markers"] or [])}
            current["gained"] = [m for m in current["markers"]
                                 if m.get("key") not in stored_keys]
            current["lost"] = [m for m in block["markers"]
                               if isinstance(m, dict) and m.get("key") not in current_keys]
            block["current"] = current
            block["note"] = (f"复用 {block['as_of']} 该股上一次入选机会挖掘时的标记，"
                             f"与当日报告口径一致；"
                             f"另附截至 {current['as_of'] or '最新'} 的现时标记对照")
            return block

        # 没有更早的入选可对照: 当天那次就只回放一份, 不跟同日的自己并排。
        latest = self._stored_item(code)
        block = self._stored_marker_block(latest) if latest else None
        if block and (not current.get("as_of") or block["as_of"] == current["as_of"]):
            block["note"] = (f"该股于 {block['as_of']} 当日入选机会挖掘，"
                             f"复用当日报告口径的标记；此前无入选记录，暂无可对照的上一次")
            return block
        if block:
            # 入选记录全都晚于当前数据截止日(日线滞后时会这样), 无从对照;
            # 此时套 _current_marker_block 的"从未入选"说辞是谎报, 得改口。
            current["note"] = (f"该股最近入选为 {block['as_of']}，晚于当前数据截止日 "
                               f"{current['as_of'] or '未知'}，暂无可对照的上一次入选；"
                               f"以下为按机会挖掘同口径现算的现时标记")
        return current

    @staticmethod
    def _stored_item(code: str, before_date: Optional[str] = None) -> Optional[dict]:
        """该股入选行(``before_date`` 限定只看早于该日的)。读不到一律 None ——
        标记是增值信息, 任何库层异常都不该拖垮整个套件。"""
        try:
            from data_store import opportunity_repo
            return opportunity_repo.latest_item_for_code(code, before_date=before_date)
        except Exception as exc:  # noqa: BLE001
            logger.debug("读取 %s 入选标记失败(before_date=%s): %s", code, before_date, exc)
            return None

    @staticmethod
    def _stored_marker_block(stored: dict) -> Optional[dict]:
        """入库那次入选的标记块(不含 ``current`` 对照与 ``note``)。

        旧版 run 的 signals_json 没有 markers 键 / JSON 损坏 → None, 由调用方兜底。
        """
        try:
            signals = json.loads(stored.get("signals_json") or "{}")
        except Exception:  # noqa: BLE001
            signals = {}
        markers = signals.get("markers")
        if markers is None or signals.get("marker_inputs_complete") is not True:
            # Older snapshots did not store coverage of the six required inputs;
            # an absent hit could mean either "no trigger" or "factor missing".
            return None
        description = signals.get("marker_description") or ""
        constitution = signals.get("constitution")
        if not isinstance(constitution, dict) or constitution.get("available") is False:
            return None
        return {
            "available": True,
            "source": "opportunity_run",
            "as_of": stored.get("run_date"),
            "partial": False,
            "missing_factors": [],
            "version": signals.get("markers_version") or outcome_markers.MARKERS_VERSION,
            "markers": markers,
            "constitution": constitution,
            "description": description,
            "narrative": signals.get("marker_narrative") or description,
            "baseline": outcome_markers.BASELINE,
        }

    def _current_marker_block(self, code: str, inputs: dict | None) -> dict:
        """按**当前**可得因子现场推导的一份标记(与入库历史标记同结构)。

        ``as_of`` 取 OHLCV 最后一根 K 线的日期(拿不到才退回今天), 因为标记讲的是
        这只票"到那根 K 线为止"的状态, 写今天会把停牌/数据滞后说成实时。
        """
        factors, context = self._local_marker_inputs(code, inputs)
        missing = [label for label, key in (("技术分", "tech_score"), ("追高风险", "chase_risk"),
                                            ("RSI", "rsi"), ("板块情绪分", "sector_score"),
                                            ("卖出信号", "sell_signals"), ("5日涨幅", "change_5d"))
                   if factors.get(key) is None]
        payload = outcome_markers.marker_payload(factors, context)
        base_note = "该股无机会挖掘入选记录，标记由个股分析本地因子按机会挖掘同口径推导"
        return {
            "available": bool(payload["markers"]) or payload["inputs_complete"],
            "source": "local",
            "as_of": self._marker_as_of(inputs),
            "partial": bool(missing),
            "missing_factors": missing,
            "version": payload["version"],
            "markers": payload["markers"],
            "constitution": payload["constitution"],
            "description": payload["description"],
            "narrative": payload["narrative"],
            "baseline": outcome_markers.BASELINE if payload["inputs_complete"] else None,
            "note": (f"{base_note}；缺失因子：{'、'.join(missing)}" if missing
                     else f"{base_note}（因子完整）"),
        }

    @staticmethod
    def _marker_as_of(inputs: dict | None) -> Optional[str]:
        """现时标记的截止日期:最后一根日线的日期,取不到返回 None(不编造今天)。"""
        df = (inputs or {}).get("ohlcv")
        if df is None or getattr(df, "empty", True) or "timestamps" not in getattr(df, "columns", []):
            return None
        try:
            return pd.to_datetime(df["timestamps"].iloc[-1]).strftime("%Y-%m-%d")
        except Exception:  # noqa: BLE001
            return None

    def _local_marker_inputs(self, code: str, inputs: dict | None) -> tuple[dict, dict]:
        """本地可得的标记因子 + 这只票的走势上下文(拿不到的一律留 None, 不伪造)。

        技术分/追高风险/RSI/5日涨幅 与位置、涨幅、连涨节奏等走势明细都走
        ``OpportunityScorer.marker_inputs_from_ohlcv``, 与机会挖掘同一套代码
        同一套口径(标记阈值就是按那套分布标定的); 板块情绪分/卖出信号/板块名
        沿用本链路已经取到的结果。
        """
        inputs = inputs or {}
        factors: dict = {"tech_score": None, "chase_risk": None, "rsi": None,
                         "sector_score": None, "sell_signals": None, "change_5d": None}
        context: dict = {}

        sector = inputs.get("sector") or {}
        if sector.get("sentiment_score") is not None:
            factors["sector_score"] = sector.get("sentiment_score")
        sector_name = sector.get("name") or sector.get("sector") or inputs.get("industry")
        if sector_name:
            context["sector_name"] = sector_name
        models = inputs.get("models") or {}
        if models.get("total"):
            factors["sell_signals"] = models.get("sell_signal_count")

        df = inputs.get("ohlcv")
        scorer = _marker_scorer()
        if scorer is not None and df is not None and not getattr(df, "empty", True):
            try:
                derived = scorer.marker_inputs_from_ohlcv(code, df)
                for key, value in (derived.get("factors") or {}).items():
                    if value is not None:
                        factors[key] = value
                for key, value in (derived.get("context") or {}).items():
                    if value is not None:
                        context.setdefault(key, value)
            except Exception as exc:  # noqa: BLE001
                logger.debug("%s: 标记因子(评分器口径)计算失败: %s", code, exc)

        # 评分器不可用/数据不足时的最后兜底: RSI 与 5 日涨幅本链路自己也能算。
        if factors["rsi"] is None or factors["change_5d"] is None:
            self._fallback_price_factors(factors, df)
        context.setdefault("change_5d", factors.get("change_5d"))
        return factors, context

    def _local_marker_factors(self, code: str, inputs: dict | None) -> dict:
        """只要因子时的薄封装, 见 ``_local_marker_inputs``。"""
        return self._local_marker_inputs(code, inputs)[0]

    def _fallback_price_factors(self, factors: dict, df) -> None:
        """评分器拿不到时,用本链路自己的收盘价序列补 RSI / 5 日涨幅。"""
        if df is None or "close" not in getattr(df, "columns", []) or len(df) < 15:
            return
        try:
            close = df["close"]
            if factors["rsi"] is None:
                factors["rsi"] = self._last_indicator_value(
                    TechnicalAnalysis.calculate_rsi(close))
            if factors["change_5d"] is None:
                base = float(close.iloc[-6])
                if base > 0:
                    factors["change_5d"] = (float(close.iloc[-1]) - base) / base * 100.0
        except Exception as exc:  # noqa: BLE001
            logger.debug("本地标记因子计算失败: %s", exc)

    def _collect_limit_up_patterns(self, code: str, inputs: dict | None) -> dict:
        """Rule-based strong limit-up pattern section for the stock suite."""
        inputs = inputs or {}
        df = inputs.get("ohlcv")
        if df is None or getattr(df, "empty", True):
            return {
                **_unavailable_section(inputs.get("ohlcv_error") or "OHLCV 数据不足，无法识别涨停强势形态"),
                "matches": [],
                "pattern_stats": {},
                "summary": {"detected_count": 0, "best": None},
            }
        try:
            bars = bars_from_dataframe(df)
            matches = inputs.get("lp_matches")
            if matches is None:
                matches = detect_all(bars, code=code, recent_days=RECENT_DAYS)
            stats = backtest_all(bars, code=code)
            best = None
            for match in matches:
                horizons = (stats.get(match.get("pattern")) or {}).get("horizons") or {}
                for horizon, row in horizons.items():
                    win_rate = row.get("win_rate")
                    count = row.get("count") or 0
                    if win_rate is None or count <= 0:
                        continue
                    if best is None or win_rate > best["win_rate"]:
                        best = {"name": match.get("name"), "win_rate": win_rate, "horizon": horizon}
            return {
                "data_status": "fresh",
                "last_updated": _cn_now().isoformat(timespec="seconds"),
                "reason": None,
                "matches": matches,
                "pattern_stats": stats,
                "summary": {"detected_count": len(matches), "best": best},
            }
        except Exception as exc:  # noqa: BLE001
            return {
                **_unavailable_section(f"涨停强势形态识别失败：{exc}"),
                "matches": [],
                "pattern_stats": {},
                "summary": {"detected_count": 0, "best": None},
            }

    def _collect_panel(self, code: str, inputs: dict | None, sections: dict) -> dict:
        """多空评审团：60 persona 规则裁决 + 16 指标 + 共识/大分歧（spec §0/§11 Phase 1）。
        纯规则，无 LLM。任何异常降级 unavailable，不影响其它 Tab。"""
        try:
            from analysis.panel import build_panel
            return build_panel(inputs or {}, sections)
        except Exception as exc:  # noqa: BLE001
            return {
                **_unavailable_section(f"panel 计算失败：{exc}"),
                "consensus": None, "great_divide": None,
                "schools": [], "analysts": [], "indicators": [],
            }

    def _collect_analysis_overlay(self, code: str) -> dict:
        """Exclude historical third-party judgments from current stock analysis."""
        return {"data_status": "unavailable", "last_updated": None, "reviewed": False,
                "tier": "lite", "great_divide_override": None, "risks": [],
                "panel_insights": {}, "buy_zones": None, "narrative_override": None,
                "reason": "third_party_ai_judgment_disabled; historical output retained but excluded"}
        try:
            hit = kv_repo.get(_OVERLAY_NS, str(code))
        except Exception:  # noqa: BLE001
            hit = None
        if not hit:
            return {
                "data_status": "unavailable", "last_updated": None, "reviewed": False,
                "tier": "lite", "great_divide_override": None, "risks": [],
                "panel_insights": {}, "buy_zones": None, "narrative_override": None,
                "reason": "尚未生成 AI 覆盖层（点击「AI 深度点评」生成）",
            }
        overlay, _epoch = hit
        if isinstance(overlay, dict):
            overlay = {**overlay, "data_status": "stale"}  # 读历史 → stale
        return overlay

    def _collect_main_force_deep(self, ts_code: str) -> dict:
        """主力深度：龙虎榜 + 陆股通。provider 查库为空时自动经 akshare 拉取写库，仍无则降级 unavailable。"""
        lhb = self._inst_providers.get("lhb")
        hsgt = self._inst_providers.get("hsgt")
        if not lhb and not hsgt:
            return _unavailable_section("no provider configured")
        lhb_res = lhb.get(ts_code, allow_fetch=self._auto_fetch) if lhb else None
        hsgt_res = hsgt.get(ts_code, allow_fetch=self._auto_fetch) if hsgt else None
        results = [r for r in (lhb_res, hsgt_res) if r is not None]
        if not results:
            return _unavailable_section("no provider configured")
        statuses = [r.data_status for r in results]
        overall = "unavailable" if all(s == "unavailable" for s in statuses) else "stale"
        last_updated = max((r.last_updated or "" for r in results), default=None) or None
        reasons = [r.reason for r in results if r.reason]
        dragon_tiger_data = lhb_res.data if (lhb_res and lhb_res.data) else None
        # The per-stock seat repository stores positive rows only, so an empty
        # lookup is ambiguous. A separate adapter coverage row can establish
        # that the complete dated source window was checked and this stock was
        # not listed, without inventing seat counts or net amounts.
        if not dragon_tiger_data:
            try:
                from data_store import dragon_tiger_coverage_repo

                review_day = self._expected_latest_trading_day().isoformat()
                coverage = dragon_tiger_coverage_repo.get_for_review_day(ts_code, review_day)
                if coverage:
                    dragon_tiger_data = {
                        "data_status": coverage.get("status") or "unavailable",
                        "has_records": int(coverage.get("record_count") or 0) > 0,
                        "records": [],
                        "source_ids": coverage.get("source_ids") or [],
                        "provider_status": coverage.get("provider_status") or [],
                        "query_complete": bool(coverage.get("query_complete")),
                        "query_start": coverage.get("window_start"),
                        "query_end": coverage.get("window_end"),
                        "last_date": coverage.get("window_end"),
                        "freshness_status": (
                            "query_complete_no_records"
                            if coverage.get("status") == "verified_empty"
                            else "incomplete_provider_responses"
                            if coverage.get("status") in {"partial", "unavailable"}
                            else "source_date_available"
                        ),
                    }
                    if coverage.get("status") == "verified_empty":
                        reasons = [reason for reason in reasons if "龙虎榜" not in reason]
                        reasons.append(
                            f"龙虎榜完整窗口已由适配器核验未上榜（{coverage.get('window_start')} 至 {coverage.get('window_end')}）"
                        )
                    elif coverage.get("status") in {"partial", "unavailable"}:
                        reasons.append(
                            f"龙虎榜来源窗口未完成核验（{coverage.get('window_start')} 至 {coverage.get('window_end')}）"
                        )
            except Exception as exc:  # noqa: BLE001
                logger.debug("读取龙虎榜完整空榜快照失败 %s: %s", ts_code, type(exc).__name__)
        return {
            "data_status": overall,
            "last_updated": last_updated,
            "reason": "; ".join(reasons) if reasons else None,
            "dragon_tiger": dragon_tiger_data,
            "hsgt": hsgt_res.data if (hsgt_res and hsgt_res.data) else None,
            "stage_timeline": None,        # M3 填充
            "quant_signature": None,       # M3 填充
        }

    def _collect_institutional_holdings(self, ts_code: str) -> dict:
        """机构持仓：Top10 股东 + 股东户数（akshare 自动拉取）+ 调研/基金（留待批量导入）。"""
        holders = self._inst_providers.get("holders")
        survey = self._inst_providers.get("survey")
        fund = self._inst_providers.get("fund")
        providers = [(name, p) for name, p in
                     (("holders", holders), ("survey", survey), ("fund", fund)) if p]
        if not providers:
            return _unavailable_section("no provider configured")
        results = [(name, p.get(ts_code, allow_fetch=self._auto_fetch)) for name, p in providers]
        statuses = [r.data_status for _, r in results]
        overall = "unavailable" if all(s == "unavailable" for s in statuses) else "stale"
        last_updated = max((r.last_updated or "" for _, r in results), default=None) or None
        component_labels = {
            "holders": "股东数据",
            "survey": "机构调研",
            "fund": "基金持仓",
        }
        reasons = [
            f"{component_labels.get(name, name)}：{r.reason}"
            for name, r in results if r.reason
        ]
        out = {
            "data_status": overall,
            "last_updated": last_updated,
            "reason": "; ".join(reasons) if reasons else None,
            "top10_floatholders": None,
            "holder_number": None,
            "surveys": None,
            "fund_holds": None,
        }
        for name, r in results:
            if r.data:
                if name == "holders":
                    out["top10_floatholders"] = r.data.get("top10_floatholders")
                    out["holder_number"] = r.data.get("holder_number")
                elif name == "survey":
                    out["surveys"] = r.data
                elif name == "fund":
                    out["fund_holds"] = r.data
        return out

    def _collect_related_news(self, code: str) -> dict:
        from analysis.stock_relation_news import RELATION_TIERS
        from data_store import stock_related_news_repo
        try:
            snap = stock_related_news_repo.latest_for_code(code)
        except Exception as exc:  # noqa: BLE001 — 表缺失/DB 异常不应拖垮整页
            return {"data_status": "unavailable", "last_updated": None,
                    "reason": f"关联新闻读取失败：{exc}", "tiers": {}}
        if not snap.get("fetched_at"):
            return {"data_status": "unavailable", "last_updated": None,
                    "reason": "未抓取，点击「刷新关联新闻」", "tiers": {}}
        status, freshness_reason = _related_news_freshness(snap["fetched_at"])
        tiers: dict = {}
        for it in snap["items"]:
            tiers.setdefault(it.get("tier"), []).append(it)
        return {"data_status": status, "last_updated": snap["fetched_at"],
                "reason": freshness_reason, "tiers": tiers,
                "tier_order": list(RELATION_TIERS)}

    def _collect_chip_control(self, ts_code: str, chip: dict | None = None) -> dict:
        """透传本地控盘度与供应商筹码分布；筹码供给提示单独展示，不进入核心评分。"""
        details = (chip or {}).get("details") if chip else None
        control = details.get("main_force_control") if details else None
        cyq = self._inst_providers.get("cyq")
        cyq_res = cyq.get(ts_code, allow_fetch=self._auto_fetch) if cyq else None
        cyq_data = cyq_res.data if (cyq_res and cyq_res.data) else None
        if control is not None:
            conc_90 = details.get("concentration_90")
            return {
                "data_status": "fresh",
                "cyq_data_status": cyq_res.data_status if cyq_res else "unavailable",
                "last_updated": _cn_now().isoformat(timespec="seconds"),
                "reason": None,
                "control_degree": int(round(control)) if control is not None else None,
                "control_label": self._label_control(control),
                "concentration_90": conc_90,
                "concentration_70": (cyq_data or {}).get("concentration_70_pct"),  # 供应商筹码分布补充
                "concentration_50": None,   # cyq_em 无 50 集中度
                "top10_concentration": None,
                "cyq_distribution": cyq_data,
            }
        # Prefer a real supplier snapshot when available. The local price/volume
        # distribution is a separate estimate and must not shadow the adapter.
        if cyq_data:
            return {
                "data_status": cyq_res.data_status,
                "cyq_data_status": cyq_res.data_status,
                "last_updated": cyq_res.last_updated,
                "reason": cyq_res.reason,
                "control_degree": None,
                "control_label": None,
                "concentration_90": cyq_data.get("concentration_90_pct"),
                "concentration_70": cyq_data.get("concentration_70_pct"),
                "concentration_50": None,
                "top10_concentration": None,
                "cyq_distribution": cyq_data,
            }
        # 无本地控盘度。若供应商已被限流/未授权，就透传本地可复核估算，
        # 不重复请求受限源，也绝不把量价估算写成真实持仓控制度。
        estimate = (details or {}).get("price_volume_distribution_estimate") if details else None
        if isinstance(estimate, dict) and estimate.get("available"):
            provider_status = cyq_res.data_status if cyq_res else "unavailable"
            provider_reason = cyq_res.reason if cyq_res else "未配置供应商筹码分布适配器"
            return {
                "data_status": "derived_estimate",
                "cyq_data_status": provider_status,
                "last_updated": None,
                "reason": (
                    "未取得可用的独立供应商筹码快照；已展示本地前复权成交价量估算，"
                    f"不推断真实控盘度。供应商状态：{provider_status}；原因：{provider_reason or '未提供'}"
                ),
                "control_degree": None, "control_label": "无法确认真实持仓控制度",
                "concentration_90": (details or {}).get("concentration_90"),
                "concentration_70": None, "concentration_50": None,
                "top10_concentration": None, "cyq_distribution": None,
                "price_volume_distribution_estimate": estimate,
            }
        if not cyq:
            return {**_unavailable_section("no provider configured"),
                    "cyq_data_status": "unavailable",
                    "control_degree": None, "control_label": None,
                    "concentration_90": None, "concentration_70": None,
                    "concentration_50": None, "top10_concentration": None,
                    "cyq_distribution": None}
        # The provider was already queried above. Reusing that result avoids a
        # second upstream request on the unavailable/no-estimate path.
        if cyq_res is None:
            return {**_unavailable_section("chip provider returned no result"),
                    "cyq_data_status": "unavailable",
                    "control_degree": None, "control_label": None,
                    "concentration_90": None, "concentration_70": None,
                    "concentration_50": None, "top10_concentration": None,
                    "cyq_distribution": None}
        return {
            "data_status": cyq_res.data_status,
            "cyq_data_status": cyq_res.data_status,
            "last_updated": cyq_res.last_updated,
            "reason": cyq_res.reason,
            "control_degree": None,
            "control_label": None,
            "concentration_90": None,
            "concentration_70": None,
            "concentration_50": None,
            "top10_concentration": None,
            "cyq_distribution": None,
        }

    def _collect_quant_matrix(self, ts_code: str, models: dict | None = None) -> dict:
        """量化矩阵：30 模型投票本地已算（spec §0.1/§3.6）。本期产出日线信号矩阵 +
        多周期共振计数 + 当前态势；多周期热力列(3/10/30 日)与 30 日历史命中率需回测
        数据，留 M4。models 为 _run_quant_models 输出；缺失时降级 unavailable。"""
        counts = _validated_model_counts(models)
        if counts is None:
            evaluated = int((models or {}).get("total") or 0)
            expected = (models or {}).get("expected_total")
            status = "partial" if evaluated > 0 else "unavailable"
            return {
                "data_status": status,
                "last_updated": None,
                "reason": "量化模型投票未完整核验，禁止补0后生成共振评分",
                "coverage": (models or {}).get("signal_coverage"),
                "signals_matrix": [
                    {"model": m.get("name_cn") or m.get("model"),
                     "model_key": m.get("model"), "period": "daily",
                     "signal": m.get("signal"), "confidence": None}
                    for m in ((models or {}).get("per_model") or [])
                ],
                "hit_rate_30d": None,
                "multi_period_resonance": None,
                "current_posture": None,
            }
        buy, sell, hold, total = counts["buy"], counts["sell"], counts["hold"], counts["total"]
        signals_matrix = [
            {"model": m.get("name_cn") or m.get("model"),
             "model_key": m.get("model"),
             "period": "daily", "signal": m.get("signal"),
             "confidence": None}
            for m in (models.get("per_model") or [])
        ]
        return {
            "data_status": "fresh",
            "last_updated": _cn_now().isoformat(timespec="seconds"),
            "reason": None,
            "signals_matrix": signals_matrix,
            "hit_rate_30d": None,       # M4: 需回测历史命中率
            "multi_period_resonance": {"bull": buy, "bear": sell, "neutral": hold},
            "coverage": (models or {}).get("signal_coverage"),
            "current_posture": self._label_posture(buy, sell, total),
        }

    @staticmethod
    def _label_posture(buy: int, sell: int, total: int) -> str:
        """当前态势（spec §3.6）。按多空净差分 5 档，并识别观望主导。"""
        if total <= 0:
            return "震荡"
        score = compute_volume_price_game_score(buy, total, sell)
        neutral_ratio = max(0.0, (total - buy - sell) / total)
        if neutral_ratio >= 0.6 and 40 <= score <= 60:
            return "观望主导"
        if score >= 80: return "强势多头"
        if score >= 60: return "震荡偏多"
        if score > 40: return "震荡"
        if score > 20: return "震荡偏空"
        return "强势空头"

    def _build_payload_with_institutional(self, code: str) -> dict:
        """Build only the institutional portion of the payload (for testing)."""
        mfd = self._collect_main_force_deep(code)
        ih = self._collect_institutional_holdings(code)
        cc = self._collect_chip_control(code)
        qm = self._collect_quant_matrix(code)
        return {
            "main_force_deep": mfd,
            "institutional_holdings": ih,
            "chip_control": cc,
            "quant_matrix": qm,
            "panel": self._collect_panel(code, {}, {
                "main_force_deep": mfd, "institutional_holdings": ih,
                "chip_control": cc, "quant_matrix": qm, "overview": None,
            }),
        }

    def _compute_radar(self, inputs: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Compute 5 radar dimensions from pre-fetched analyzer outputs.

        `inputs` is a dict with optional keys: chip, capital_flow, market_regime,
        capital_flow_ratio, models, fundamental, sentiment, quality. Each entry
        may be absent if its analyzer failed.
        """
        radar: Dict[str, Dict[str, Any]] = {}
        try:
            chip = inputs["chip"]["details"]
            cap = inputs["capital_flow"]["details"]["order_analysis"]
            positive_days = inputs["capital_flow"]["details"]["positive_days_5d"]
            if positive_days is None:
                raise ValueError("missing five-day flow continuity")
            score = compute_main_force_phase_score(
                control_degree=chip["main_force_control"],
                recent_main_positive_days=positive_days,
                main_net=cap["main_net_inflow"],
                retail_net=cap["retail_net_inflow"],
            )
            radar["main_force_phase"] = {
                "score": score,
                "label": self._label_main_force(score),
                "reason": f"主力近5日{positive_days}日净流入",
            }
        except (KeyError, TypeError, ValueError):
            radar["main_force_phase"] = _missing(
                "无法确认", "缺少可核验的持仓控制或同口径连续订单资金流数据；不推断机构/主力身份"
            )
        try:
            regime = inputs["market_regime"]
            ratio = inputs.get("capital_flow_ratio")
            if (
                regime not in ("bull", "sideways", "bear") or ratio is None
                or not inputs.get("market_data_as_of")
                or not inputs.get("market_data_source")
            ):
                raise ValueError("market regime data unavailable")
            score = compute_market_cycle_score(regime, ratio)
            radar["market_cycle"] = {
                "score": score,
                "label": self._label_regime(regime),
                "reason": (
                    f"主指数日涨跌 {float(inputs.get('market_primary_change_pct')):+.2f}%；"
                    f"指数情绪归一值 {ratio:.2f}；{inputs.get('market_data_source')}，"
                    f"数据日 {inputs.get('market_data_as_of')}"
                ) if inputs.get("market_primary_change_pct") is not None else (
                    f"指数情绪归一值 {ratio:.2f}；{inputs.get('market_data_source')}，"
                    f"数据日 {inputs.get('market_data_as_of')}"
                ),
                "data_as_of": inputs.get("market_data_as_of"),
                "data_source": inputs.get("market_data_source"),
            }
        except (KeyError, TypeError, ValueError):
            radar["market_cycle"] = _missing(
                "无法评分", "缺少可核验的大盘周期或全市场资金流入比例；不以中性值代填"
            )
        local_regime = inputs.get("local_index_regime") or {}
        current_market_cycle = radar.get("market_cycle") or {}
        if (local_regime.get("status") == "available"
                and current_market_cycle.get("score") is None):
            from analysis.review_context import REGIME_LABEL, REGIME_SCORE

            level = local_regime.get("level")
            if level in REGIME_SCORE:
                radar["market_cycle"] = {
                    "score": REGIME_SCORE[level],
                    "label": REGIME_LABEL[level],
                    "reason": "已核验指数近 21 个连续交易日的收盘趋势。季节性和资金流未纳入此项。",
                    "data_status": "partial",
                    "data_as_of": local_regime["as_of"],
                    "source": " / ".join(local_regime["sources"]),
                    "evidence_ids": local_regime["evidence_ids"],
                    "reason_codes": ["index_trend_only"],
                }
        try:
            counts = _validated_model_counts(inputs["models"])
            if counts is None:
                raise ValueError("incomplete model votes")
            buy_count, sell_count, total = counts["buy"], counts["sell"], counts["total"]
            score = compute_volume_price_game_score(buy_count, total, sell_count)
            radar["volume_price_game"] = {
                "score": score,
                "label": self._label_vp(score),
                "reason": f"{total} 模型中 {buy_count} 个买入信号、{sell_count} 个卖出信号",
            }
            frame = inputs.get("ohlcv")
            market_data = getattr(frame, "attrs", {}).get("market_data") or {}
            contract = market_data.get("adjustment_contract") or {}
            if contract.get("adjustment_mode") == "qfq" and contract.get("basis_reference_status") == "known":
                batches = contract.get("_observation_batches") or []
                radar["volume_price_game"].update({
                    "data_status": "fresh" if market_data.get("coverage_status") == "complete" else "partial",
                    "source": contract.get("source"),
                    "data_as_of": market_data.get("data_as_of"),
                    "evidence_ids": sorted({item["batch_id"] for item in batches
                                            if isinstance(item, dict) and isinstance(item.get("batch_id"), str)
                                            and item["batch_id"].strip()}),
                })
        except (KeyError, TypeError, ValueError):
            radar["volume_price_game"] = _missing("模型信号不可用", "没有可核验的本次日线模型投票")
        try:
            chip_details = inputs["chip"]["details"]
            chip_snapshot = (inputs.get("chip_control") or {}).get("cyq_distribution") or {}
            chip_control = inputs.get("chip_control") or {}
            provider_status = chip_control.get("cyq_data_status") or "unavailable"
            estimate = chip_details.get("price_volume_distribution_estimate") or {}
            frame = inputs.get("ohlcv")
            quote_as_of = None
            if frame is not None and not getattr(frame, "empty", True):
                date_value = frame.iloc[-1].get("timestamps", frame.iloc[-1].get("date"))
                parsed_date = pd.to_datetime(date_value, errors="coerce")
                if not pd.isna(parsed_date):
                    quote_as_of = parsed_date.strftime("%Y-%m-%d")
            chip_as_of = str(chip_snapshot.get("as_of") or "")[:10] or None
            concentration = _to_optional_float(chip_snapshot.get("concentration_90_pct"))
            profit_ratio = _to_optional_float(chip_snapshot.get("profit_ratio_pct"))
            valid_snapshot = (
                bool(chip_snapshot.get("data_source"))
                and provider_status == "fresh"
                and chip_as_of is not None
                and chip_as_of == quote_as_of
                and concentration is not None and 0 <= concentration <= 100
                and profit_ratio is not None and 0 <= profit_ratio <= 100
            )
            if valid_snapshot:
                score = compute_chip_structure_score(concentration, profit_ratio)
                radar["chip_structure"] = {
                    "score": score,
                    "label": self._label_chip(score),
                    "reason": (
                        f"{chip_snapshot.get('data_source')} 供应商筹码估算：数据日 {chip_as_of}，"
                        f"90%成本区间宽度 {concentration:.1f}%，获利比例 {profit_ratio:.1f}%；"
                        "属于供应商模型估算，不代表真实账户持仓"
                    ),
                    "score_basis": "vendor_cyq_estimate",
                    "data_status": "fresh",
                    "data_source": chip_snapshot.get("data_source"),
                    "data_as_of": chip_as_of,
                    "available": True,
                    "formal_score_eligible": False,
                }
            else:
                reasons = []
                if provider_status != "fresh":
                    reasons.append(f"供应商状态 {provider_status}")
                if not chip_as_of:
                    reasons.append("供应商快照缺少数据日期")
                elif chip_as_of != quote_as_of:
                    reasons.append(f"供应商日期 {chip_as_of} 与行情日期 {quote_as_of or '未知'} 不一致")
                if concentration is None or profit_ratio is None:
                    reasons.append("供应商快照缺少有效的90%集中度或获利比例")
                if not chip_snapshot.get("data_source"):
                    reasons.append("供应商来源未注明")
                if estimate.get("available"):
                    reasons.append("本地成交价量估算仅作诊断，不计入筹码评分")
                radar["chip_structure"] = {
                    "score": None,
                    "label": "数据不足",
                    "reason": "；".join(reasons) or "没有同日、可核验的供应商筹码快照",
                    "score_basis": None,
                    "data_status": "unavailable",
                    "diagnostic_status": "derived_estimate" if estimate.get("available") else "unavailable",
                    "data_source": chip_snapshot.get("data_source"),
                    "data_as_of": chip_as_of,
                    "available": False,
                    "formal_score_eligible": False,
                }
        except (KeyError, TypeError, ValueError):
            radar["chip_structure"] = _missing(
                "筹码评分不可用", "没有同日、可核验的供应商筹码快照；本地成交价量估算不计入评分"
            )
        try:
            fundam = inputs["fundamental"]
            # E4：'N/A'/字符串等非数值强制为 None，避免流进 compute_performance_score
            # 触发 `'N/A' >= 15` 之类 TypeError 被吞成「数据不足」（假阴性）。
            roe = _to_optional_float(fundam.get("roe"))
            score = compute_performance_score(
                pe_percentile_rank=_to_optional_float(fundam.get("pe_industry_rank")),
                roe_pct=roe,
                yoy_growth_pct=_to_optional_float(fundam.get("net_profit_yoy")),
            )
            if score is None:
                radar["performance"] = _missing(
                    "数据不足", "PE行业分位、ROE、净利润同比均无可核验的有效数值，未计算业绩分"
                )
            else:
                pe = _to_optional_float(fundam.get("pe"))
                fundamental_components = {
                    "PE行业分位": _to_optional_float(fundam.get("pe_industry_rank")),
                    "ROE": roe,
                    "净利润同比": _to_optional_float(fundam.get("net_profit_yoy")),
                }
                observed = [f"{name} {value}%" for name, value in fundamental_components.items()
                            if value is not None]
                missing = [name for name, value in fundamental_components.items() if value is None]
                coverage = len(observed)
                reason = (f"实际因子覆盖 {coverage}/3：{'、'.join(observed)}；"
                          f"按已取得因子重新归一化，不给缺项补中性分"
                          + (f"；缺少：{'、'.join(missing)}" if missing else ""))
                complete = coverage == 3
                radar["performance"] = {
                    "score": score if complete else None,
                    "partial_score": score if not complete else None,
                    "label": self._label_perf(score) if complete else f"部分因子 {coverage}/3",
                    "reason": reason,
                    "data_status": "fresh" if complete else "partial",
                    "input_coverage": {"available": coverage, "total": 3, "missing": missing},
                    "industry_prosperity": self._build_industry_prosperity(inputs),
                    "business_prosperity": self._build_business_prosperity(fundam),
                }
        except (KeyError, TypeError, ValueError):
            radar["performance"] = _missing()
        # 控盘度：透传 ChipAnalyzer.main_force_control（spec §0.1/§3.6）。
        # 无 chip 数据时回落 0（向后兼容空 inputs 调用）。
        try:
            control = inputs["chip"]["details"]["main_force_control"]
            radar["control_degree"] = {
                "score": int(round(control)) if control is not None else None,
                "label": self._label_control(control),
            }
        except (KeyError, TypeError, ValueError):
            radar["control_degree"] = {
                "score": None, "label": "无法确认",
                "reason": "成交价量不能证明真实持仓集中或机构控制；缺少可核验的持仓/筹码供应商数据",
            }
        counts = _validated_model_counts(inputs.get("models"))
        if counts is not None:
            buy, sell, total = counts["buy"], counts["sell"], counts["total"]
            active = buy + sell
            activity = int(round(active / total * 100.0))
            label = "活跃" if activity >= 70 else ("中等" if activity >= 40 else "观望为主")
            radar["quant_activity"] = {
                "score": activity,
                "label": label,
                "reason": f"{total}个日线量化模型中{active}个给出多空信号（买入{buy}、卖出{sell}），其余观望；该分数是信号活跃度，不是预测概率或胜率",
                "score_basis": "non_neutral_daily_model_votes_pct",
                "data_as_of": self._marker_as_of(inputs),
            }
        else:
            radar["quant_activity"] = _missing("模型信号不可用", "本次没有可核验的日线模型投票")
        return radar

    def _collect_inputs(self, code: str) -> Dict[str, Any]:
        """Fetch raw analyzer outputs from chip / capital_flow / quant / market / fundamental."""
        out: Dict[str, Any] = {}
        try:
            df = self._load_ohlcv(code)
            out["ohlcv"] = df
        except (AdjustmentBasisConflictError, DailyRangeUnavailableError):
            # Current-review provenance/coverage failures are safety gates;
            # never turn them into a partial payload or stale-cache success.
            raise
        except Exception as exc:  # noqa: BLE001
            out["ohlcv_error"] = str(exc)
            df = None
        if df is not None:
            try:
                out["chip"] = ChipAnalyzer().analyze(code, df)
            except Exception as exc:  # noqa: BLE001
                out["chip_error"] = str(exc)
            try:
                out["capital_flow"] = CapitalFlowAnalyzer().analyze(code, df)
            except Exception as exc:  # noqa: BLE001
                out["capital_flow_error"] = str(exc)
            try:
                out["models"] = self._run_quant_models(code, df)
            except Exception as exc:  # noqa: BLE001
                out["models_error"] = str(exc)
            try:
                bars = bars_from_dataframe(df)
                out["lp_matches"] = detect_all(bars, code=code, recent_days=RECENT_DAYS)
            except Exception as exc:  # noqa: BLE001
                out["lp_matches"] = []
                out["lp_error"] = str(exc)
        try:
            regime, ratio = self._classify_market_regime(code)
            market_meta = getattr(self, "_market_regime_metadata", {}) or {}
            out["market_regime"] = regime
            out["capital_flow_ratio"] = ratio
            out["market_data_as_of"] = market_meta.get("data_as_of")
            out["market_data_source"] = market_meta.get("data_source")
            out["market_primary_change_pct"] = market_meta.get("primary_change_pct")
            if not out["market_data_as_of"] or not out["market_data_source"]:
                out["market_regime"] = "unknown"
                out["capital_flow_ratio"] = None
        except Exception as exc:  # noqa: BLE001
            out["market_error"] = str(exc)
        market_cycle_inputs_ready = (
            out.get("market_regime") in ("bull", "sideways", "bear")
            and out.get("capital_flow_ratio") is not None
            and bool(out.get("market_data_as_of"))
            and bool(out.get("market_data_source"))
        )
        # Read-only PIT fallback over source-labelled local index observations.
        # Adapter permission must not hide an already complete local snapshot.
        if not market_cycle_inputs_ready:
            try:
                from webui.services.market_seasonality_service import read_local_index_regime

                out["local_index_regime"] = read_local_index_regime(self._expected_latest_trading_day().isoformat())
            except Exception as exc:  # noqa: BLE001
                out["market_error"] = str(exc)
        try:
            fundam_raw = (
                FundamentalDataCollector(code, minimal_api_mode=True).get_comprehensive_data() or {}
                if self._auto_fetch else {}
            )
            fi = fundam_raw.get("financial_indicators") or {}
            fr = fundam_raw.get("financial_reports") or {}
            ic = fundam_raw.get("industry_comparison") or {}
            normalize_source_time = fundamental_data_collector.FundamentalDataCollector._normalize_data_as_of
            published_at = normalize_source_time(fr.get("published_at"))
            report_period = normalize_source_time(fr.get("report_date"))
            gross_margin_prev_published_at = normalize_source_time(
                fr.get("gross_margin_prev_published_at")
            )
            gross_margin_prev_report_date = normalize_source_time(
                fr.get("gross_margin_prev_report_date")
            )
            if published_at and report_period and published_at[:10] < report_period[:10]:
                published_at = None
            cutoff_day = self._expected_latest_trading_day().isoformat()
            gross_margin_prev = fr.get("gross_margin_prev")
            if (
                not gross_margin_prev_published_at
                or not gross_margin_prev_report_date
                or gross_margin_prev_published_at[:10] > cutoff_day
                or gross_margin_prev_report_date[:10] >= (report_period or "9999-12-31")[:10]
            ):
                gross_margin_prev = None
            roe_value = fi.get("roe")
            roe_from_report = False
            if roe_value is None or str(roe_value).strip().lower() in {
                "", "n/a", "na", "-", "none", "null", "nan",
            }:
                # Some statement providers expose ROE in the report section
                # while the daily-indicator endpoint contains only a placeholder.
                roe_value = fr.get("roe")
                roe_from_report = roe_value is not None and str(roe_value).strip().lower() not in {
                    "", "n/a", "na", "-", "none", "null", "nan",
                }
            out["fundamental"] = {
                "pe": fi.get("pe"),
                "pe_ttm": fi.get("pe_ttm"),
                "pe_basis": fi.get("pe_basis"),
                "pe_data_source": fi.get("pe_data_source"),
                "pe_data_as_of": fi.get("pe_data_as_of"),
                "pe_source_url": fi.get("pe_source_url"),
                "pe_source_payload_sha256": fi.get("pe_source_payload_sha256"),
                "pe_contract_version": fi.get("pe_contract_version"),
                "pb": fi.get("pb"),  # panel features 消费 pb,此前漏传导致估值类 persona「数据不足」
                "roe": roe_value,
                "pe_industry_rank": ic.get("pe_rank"),
                "net_profit_yoy": fr.get("net_profit_yoy"),
                "revenue_yoy": fr.get("revenue_yoy"),
                "gross_margin": fr.get("gross_margin"),
                "gross_margin_prev": gross_margin_prev,
                "gross_margin_prev_report_date": gross_margin_prev_report_date,
                "gross_margin_prev_published_at": gross_margin_prev_published_at,
                "industry_rank_pct": ic.get("industry_rank"),
                "data_source": fr.get("data_source") or fi.get("data_source"),
                "data_as_of": published_at,
                "published_at": published_at,
                "report_period": report_period,
                "roe_source": fr.get("data_source") if roe_from_report else fi.get("data_source"),
            }
        except Exception as exc:  # noqa: BLE001
            out["fundamental_error"] = str(exc)
        if self._auto_fetch:
            try:
                from analysis.sector_api import get_sector_sentiment
                sec = get_sector_sentiment(code) or {}
                out["sector"] = {
                    "change_pct": sec.get("change_pct") if sec.get("change_pct") is not None else sec.get("avg_change_pct"),
                    "moneyflow_net": sec.get("moneyflow_net") if sec.get("moneyflow_net") is not None else sec.get("main_net_inflow"),
                    "sentiment_score": sec.get("sentiment_score"),
                    "sector_name": sec.get("sector_name"),
                    "data_source": sec.get("data_source"),
                    "data_as_of": sec.get("trade_date") or sec.get("data_as_of"),
                }
            except Exception as exc:  # noqa: BLE001
                out["sector_error"] = str(exc)
        else:
            # The page does not fetch sector data online. It may still consume a
            # local sector aggregate only when the saved lineage verifies the
            # same-day QFQ anchor, historical industry mapping, and minimum
            # member coverage. Never score a one-stock "sector" as an industry.
            local_sector = None
            try:
                from analysis.sector_series import verified_sector_sentiment_for_stock

                local_sector = verified_sector_sentiment_for_stock(
                    code, as_of=self._expected_latest_trading_day().isoformat(),
                )
            except Exception as exc:  # noqa: BLE001
                out["sector_error"] = type(exc).__name__
            if isinstance(local_sector, dict) and local_sector.get("available") is True:
                net_amount = local_sector.get("net_amount")
                try:
                    net_amount_cny = float(net_amount) * 10_000 if net_amount is not None else None
                except (TypeError, ValueError):
                    net_amount_cny = None
                out["sector"] = {
                    "change_pct": local_sector.get("change_pct"),
                    "moneyflow_net": net_amount_cny,
                    "sentiment_score": local_sector.get("sentiment_score"),
                    "sector_name": local_sector.get("sector_name"),
                    "data_source": local_sector.get("data_source"),
                    "data_as_of": local_sector.get("data_as_of"),
                    "data_status": "available",
                    "member_count": local_sector.get("member_count"),
                    "adjustment_mode": local_sector.get("adjustment_mode"),
                    "adjustment_anchor_date": local_sector.get("adjustment_anchor_date"),
                    "lineage_status": local_sector.get("lineage_status"),
                }
            else:
                out["sector"] = {
                    "change_pct": None, "moneyflow_net": None, "sentiment_score": None,
                    "sector_name": None, "data_source": None, "data_as_of": None,
                    "data_status": "unavailable",
                    "reason": (
                        "页面未在线补采；本地没有满足评分契约的板块聚合，"
                        "需同日 QFQ 锚点、匹配的历史行业映射和至少 5 个有效成分股"
                    ),
                }
        self._augment_fundamental_from_local(
            code, out, as_of_date=self._expected_latest_trading_day().isoformat(),
        )
        return out

    @staticmethod
    def _augment_fundamental_from_local(
        code: str, out: Dict[str, Any], *, as_of_date: Optional[str] = None,
        received_at_cutoff: Optional[str] = None,
    ) -> None:
        """Fill missing fundamentals from source-aware local snapshots.

        ``key_indicators`` rows are consumed only when their report period and
        provider publication date are no later than the review cutoff, and the
        row carries its expected source contract. Industry PE rank is filled
        only from a complete, same-date Tencent PE cohort tied to a dated
        PingAn industry mapping; unrelated or partial peer snapshots stay out.
        """
        fundam = out.get("fundamental")
        fundam = fundam if isinstance(fundam, dict) else {}
        try:
            normalize_date = fundamental_data_collector.FundamentalDataCollector._normalize_data_as_of
            cutoff = normalize_date(as_of_date or StockAnalysisSuite._expected_latest_trading_day().isoformat())
            cutoff_day = cutoff[:10] if cutoff else None
            if cutoff_day:
                from data_store.connection import readonly_conn

                with readonly_conn() as conn:
                    if conn is not None:
                        from datetime import datetime, timezone
                        from data_store.financial_report_pit_repo import read_financial_observations
                        # This method serves the current review. Historical callers
                        # without a precise receipt cutoff cannot verify availability.
                        current_day = StockAnalysisSuite._expected_latest_trading_day().isoformat()
                        observations = read_financial_observations(
                            conn, str(code).zfill(6), "key_indicators",
                            received_at_cutoff or datetime.now(timezone.utc).isoformat()
                        ) if received_at_cutoff or cutoff_day == current_day else []
                        rows = [{
                            "evidence_rowid": item["payload_sha256"],
                            "report_date": item["report_date"], "source": item["source"],
                            "items_json": json.dumps({**item["payload"], "source_url": item["source_url"],
                                "published_at": item["published_at"], "received_at": item["received_at"]}),
                        } for item in observations]
                        for row in rows:
                            try:
                                items = json.loads(row["items_json"] or "{}")
                            except (TypeError, ValueError, KeyError):
                                continue
                            if not isinstance(items, dict):
                                continue
                            source = str(row["source"] or "").strip()
                            source_url = str(items.get("source_url") or "").strip()
                            report_date = normalize_date(row["report_date"])
                            published_at = normalize_date(items.get("published_at"))
                            if (
                                source != "eastmoney_f10_zyzb"
                                or not source_url.startswith("https://data.eastmoney.com/")
                                or not report_date
                                or not published_at
                                or report_date[:10] > cutoff_day
                                or published_at[:10] > cutoff_day
                            ):
                                continue

                            provenance = fundam.get("field_provenance")
                            provenance = provenance if isinstance(provenance, dict) else {}
                            fields_added = False
                            matched_fields = []
                            evidence_id = f"financial_report_observation:{row['evidence_rowid']}"
                            row_matches_active_report = (
                                str(fundam.get("data_source") or "").strip() == source
                                and normalize_date(fundam.get("report_period")) == report_date[:10]
                                and normalize_date(fundam.get("published_at")) == published_at[:10]
                            )
                            for field in ("roe", "revenue_yoy", "net_profit_yoy", "gross_margin"):
                                value = _to_optional_float(items.get(field))
                                if value is None:
                                    continue
                                current_value = _to_optional_float(fundam.get(field))
                                if current_value is None:
                                    fundam[field] = value
                                    provenance[field] = {
                                        "source": source,
                                        "source_url": source_url,
                                        "report_date": report_date[:10],
                                        "published_at": published_at,
                                        "received_at": items.get("received_at"),
                                        "evidence_id": evidence_id,
                                    }
                                    fields_added = True
                                elif row_matches_active_report and math.isclose(
                                    current_value, value, rel_tol=0.0, abs_tol=0.01,
                                ):
                                    field_provenance = provenance.get(field)
                                    if not isinstance(field_provenance, dict):
                                        field_provenance = {
                                            "source": source,
                                            "source_url": source_url,
                                            "report_date": report_date[:10],
                                            "published_at": published_at,
                                            "received_at": items.get("received_at"),
                                        }
                                        provenance[field] = field_provenance
                                    if (field_provenance.get("source") == source
                                            and field_provenance.get("source_url") == source_url
                                            and str(field_provenance.get("report_date") or "")[:10] == report_date[:10]):
                                        field_provenance["evidence_id"] = evidence_id
                                        matched_fields.append(field)
                            current_margin = _to_optional_float(fundam.get("gross_margin"))
                            current_report_day = report_date[:10]
                            if (
                                current_margin is not None
                                and _to_optional_float(fundam.get("gross_margin_prev")) is None
                                and (not fundam.get("report_period")
                                     or str(fundam.get("report_period"))[:10] == current_report_day)
                            ):
                                expected_previous_report_day = (
                                    f"{int(current_report_day[:4]) - 1}{current_report_day[4:10]}"
                                )
                                for previous_row in rows:
                                    previous_report_date = normalize_date(previous_row["report_date"])
                                    if (
                                        not previous_report_date
                                        or previous_report_date[:10] != expected_previous_report_day
                                        or str(previous_row["source"] or "").strip() != source
                                    ):
                                        continue
                                    try:
                                        previous_items = json.loads(previous_row["items_json"] or "{}")
                                    except (TypeError, ValueError, KeyError):
                                        continue
                                    if not isinstance(previous_items, dict):
                                        continue
                                    previous_url = str(previous_items.get("source_url") or "").strip()
                                    previous_published_at = normalize_date(previous_items.get("published_at"))
                                    previous_margin = _to_optional_float(previous_items.get("gross_margin"))
                                    if (
                                        not previous_url.startswith("https://data.eastmoney.com/")
                                        or previous_margin is None
                                        or not previous_published_at
                                        or previous_published_at[:10] > cutoff_day
                                    ):
                                        continue
                                    fundam["gross_margin_prev"] = previous_margin
                                    fundam["gross_margin_prev_report_date"] = previous_report_date[:10]
                                    fundam["gross_margin_prev_published_at"] = previous_published_at
                                    provenance["gross_margin_prev"] = {
                                        "source": source,
                                        "source_url": previous_url,
                                        "report_date": previous_report_date[:10],
                                        "published_at": previous_published_at,
                                        "received_at": previous_items.get("received_at"),
                                    }
                                    fields_added = True
                                    break
                            if fields_added or matched_fields:
                                fundam["field_provenance"] = provenance
                                evidence_ids = {
                                    str(item).strip() for item in (fundam.get("evidence_ids") or [])
                                    if str(item).strip()
                                }
                                evidence_ids.add(evidence_id)
                                fundam["evidence_ids"] = sorted(evidence_ids)
                                source_ids = {
                                    str(item).strip() for item in (fundam.get("source_ids") or [])
                                    if str(item).strip()
                                }
                                source_ids.add(source)
                                fundam["source_ids"] = sorted(source_ids)
                                if not fundam.get("report_period"):
                                    fundam["report_period"] = report_date[:10]
                                if not fundam.get("published_at"):
                                    fundam["published_at"] = published_at
                                if not fundam.get("data_as_of"):
                                    fundam["data_as_of"] = published_at
                                if not fundam.get("data_source"):
                                    fundam["data_source"] = source
                                fundam["local_key_indicators_status"] = "available"
                                break
        except Exception as exc:  # noqa: BLE001 — preserve the other local inputs on read failure
            logger.debug("local key-indicator read skipped for %s: %s", code, exc)

        # A same-source, same-session peer cohort is required for PE rank.
        # A single-stock daily_basic value cannot establish an industry
        # percentile, and the provider's current industry-comparison endpoint
        # does not return one. Keep the entire factor missing unless the stored
        # cohort is complete and its source/time/mapping lineage agrees.
        if cutoff_day:
            try:
                from data_store.connection import readonly_conn

                with readonly_conn() as conn:
                    if conn is not None:
                        independent_count = conn.execute(
                            """SELECT COUNT(*) FROM financial_statement
                                WHERE statement_type='key_indicators' AND report_date=?
                                  AND source='tencent' AND period='industry_peer_pe_snapshot_v2'""",
                            (cutoff_day,),
                        ).fetchone()[0]
                        peer_period = (
                            "industry_peer_pe_snapshot_v2" if int(independent_count or 0) > 0
                            else "industry_peer_pe_snapshot_v1"
                        )
                        cohort_rows = conn.execute(
                            """
                            SELECT rowid AS evidence_rowid, code, report_date, source, period, items_json
                            FROM financial_statement
                            WHERE statement_type='key_indicators'
                              AND report_date=?
                              AND source='tencent'
                              AND period=?
                            ORDER BY code
                            """,
                            (cutoff_day, peer_period),
                        ).fetchall()
                parsed = []
                for row in cohort_rows:
                    try:
                        item = json.loads(row["items_json"] or "{}")
                    except (TypeError, ValueError, KeyError):
                        parsed = []
                        break
                    if isinstance(item, dict):
                        parsed.append((row, item))
                target = str(code).zfill(6)
                target_pair = next(
                    ((row, item) for row, item in parsed if str(row["code"]).zfill(6) == target),
                    None,
                )
                if target_pair and parsed:
                    target_items = target_pair[1]
                    expected_industry = str(
                        ((out.get("sector") or {}).get("sector_name")
                         or (out.get("sector") or {}).get("industry") or "")
                    ).strip()
                    manifests = {str(item.get("cohort_manifest_sha256") or "") for _, item in parsed}
                    cohort_periods = {str(row["period"] or "") for row, _ in parsed}
                    mapping_hashes = {
                        str(item.get("industry_mapping_source_file_sha256") or "") for _, item in parsed
                    }
                    industries = {str(item.get("industry") or "").strip() for _, item in parsed}
                    peer_counts = {int(item.get("peer_count_total", -1)) for _, item in parsed}
                    eligible_rows = [
                        item for _, item in parsed
                        if item.get("eligibility_status") == "eligible"
                        and _to_optional_float(item.get("pe_ttm")) is not None
                        and _to_optional_float(item.get("pe_ttm")) > 0
                    ]
                    positive_pe_values = [float(item["pe_ttm"]) for item in eligible_rows]
                    target_percentile = _to_optional_float(target_items.get("pe_industry_percentile"))
                    target_pe = _to_optional_float(target_items.get("pe_ttm"))
                    target_below = sum(value < target_pe for value in positive_pe_values) if target_pe else -1
                    target_equal = sum(value == target_pe for value in positive_pe_values) if target_pe else 0
                    independent_identity_valid = True
                    if peer_period == "industry_peer_pe_snapshot_v2":
                        expected_identity_day = cutoff_day.replace("-", "")
                        independent_identity_valid = all(
                            item.get("industry_identity_method") == "dated_quote_identity_adapter"
                            and item.get("industry_identity_source_id") in {"tencent", "sina"}
                            and item.get("industry_identity_as_of") == expected_identity_day
                            and len(str(item.get("industry_identity_response_sha256") or "")) == 64
                            and all(char in "0123456789abcdef" for char in str(item.get("industry_identity_response_sha256") or ""))
                            and int(item.get("industry_identity_member_count", -1)) == int(item.get("industry_mapped_member_count", -2))
                            and int(item.get("industry_mapped_member_count", -1)) >= len(parsed)
                            and str(item.get("industry_mapping_source_version") or "").endswith(f"|{expected_identity_day}")
                            and len(str(item.get("industry_mapping_source_file_sha256") or "")) == 64
                            and all(char in "0123456789abcdef" for char in str(item.get("industry_mapping_source_file_sha256") or ""))
                            for _, item in parsed
                        )
                    expected_target_percentile = (
                        (target_below + 0.5 * target_equal) / len(positive_pe_values) * 100.0
                        if positive_pe_values and target_pe is not None else None
                    )
                    member_lineage_valid = all(
                        row["report_date"] == cutoff_day
                        and row["source"] == "tencent"
                        and row["period"] == peer_period
                        and item.get("source_id") == "tencent"
                        and item.get("source_contract_version") == "tencent_gtimg_qt_fields_v1"
                        and item.get("pe_basis") == "ttm"
                        and str(item.get("source_data_as_of") or "").startswith(cutoff_day)
                        and str(item.get("source_url") or "").startswith("http://qt.gtimg.cn/q=")
                        and len(str(item.get("source_payload_sha256") or "")) == 64
                        and all(char in "0123456789abcdef" for char in str(item.get("source_payload_sha256") or ""))
                        and item.get("formula_version") == (
                            "same_day_positive_ttm_pe_midrank-v2"
                            if peer_period == "industry_peer_pe_snapshot_v2"
                            else "same_day_positive_ttm_pe_midrank-v1"
                        )
                        and item.get("industry_mapping_snapshot_date") == cutoff_day
                        and item.get("industry_mapping_source_id") == "pingan_terminal"
                        for row, item in parsed
                    )
                    valid_cohort = (
                        len(parsed) >= 5
                        and member_lineage_valid
                        and independent_identity_valid
                        and len(cohort_periods) == 1
                        and peer_period in {"industry_peer_pe_snapshot_v1", "industry_peer_pe_snapshot_v2"}
                        and len(manifests) == 1
                        and bool(next(iter(manifests), ""))
                        and len(next(iter(manifests), "")) == 64
                        and len(mapping_hashes) == 1
                        and bool(next(iter(mapping_hashes), ""))
                        and len(next(iter(mapping_hashes), "")) == 64
                        and len(industries) == 1
                        and bool(next(iter(industries), ""))
                        and (not expected_industry or expected_industry in industries)
                        and len(peer_counts) == 1
                        and next(iter(peer_counts), -1) == len(parsed)
                        and len(eligible_rows) >= 5
                        and int(target_items.get("peer_count_eligible_positive_pe", -1)) == len(eligible_rows)
                        and int(target_items.get("peer_count_excluded_nonpositive_pe", -1)) == len(parsed) - len(eligible_rows)
                        and target_items.get("industry_mapping_snapshot_date") == cutoff_day
                        and target_items.get("industry_mapping_source_id") == "pingan_terminal"
                        and target_items.get("source_id") == "tencent"
                        and target_items.get("source_contract_version") == "tencent_gtimg_qt_fields_v1"
                        and target_items.get("pe_basis") == "ttm"
                        and str(target_items.get("source_data_as_of") or "").startswith(cutoff_day)
                        and str(target_items.get("source_url") or "").startswith("http://qt.gtimg.cn/q=")
                        and len(str(target_items.get("source_payload_sha256") or "")) == 64
                        and target_pe is not None
                        and target_pe > 0
                        and target_percentile is not None
                        and 0 <= target_percentile <= 100
                        and expected_target_percentile is not None
                        and abs(target_percentile - expected_target_percentile) < 0.0001
                    )
                    if valid_cohort:
                        cohort_evidence_ids = sorted({
                            f"financial_statement:{int(row['evidence_rowid'])}"
                            for row, _ in parsed
                        })
                        previous_pe = _to_optional_float(fundam.get("pe"))
                        previous_pe_source = fundam.get("pe_data_source") or "local_daily_basic_source_unattributed"
                        provenance = fundam.get("field_provenance")
                        provenance = provenance if isinstance(provenance, dict) else {}
                        if previous_pe is not None and abs(previous_pe - target_pe) > 0.01:
                            fundam["pe_alternative_observation"] = {
                                "value": previous_pe,
                                "source": previous_pe_source,
                                "data_as_of": fundam.get("pe_data_as_of"),
                                "status": "retained_as_unmatched_observation",
                            }
                        fundam.update({
                            "pe": target_pe,
                            "pe_ttm": target_pe,
                            "pe_basis": "ttm",
                            "pe_data_source": "tencent",
                            "pe_data_as_of": target_items["source_data_as_of"],
                            "pe_source_url": target_items["source_url"],
                            "pe_source_payload_sha256": target_items["source_payload_sha256"],
                            "pe_contract_version": target_items["source_contract_version"],
                            "pe_industry_rank": target_percentile,
                            "pe_industry_rank_status": "available",
                        })
                        provenance["pe"] = {
                            "source": "tencent",
                            "source_url": target_items["source_url"],
                            "source_payload_sha256": target_items["source_payload_sha256"],
                            "data_as_of": target_items["source_data_as_of"],
                            "contract_version": target_items["source_contract_version"],
                            "basis": "ttm",
                        }
                        provenance["pe_industry_rank"] = {
                            "source": "tencent_same_day_peer_cohort",
                            "formula_version": target_items.get("formula_version"),
                            "percentile_method": target_items.get("percentile_method"),
                            "positive_peer_count": len(eligible_rows),
                            "total_peer_count": len(parsed),
                            "industry": target_items.get("industry"),
                            "industry_mapping_source": "pingan_terminal",
                            "industry_mapping_snapshot_date": cutoff_day,
                            "industry_mapping_sha256": target_items.get("industry_mapping_source_file_sha256"),
                            "cohort_manifest_sha256": target_items.get("cohort_manifest_sha256"),
                            "data_as_of": target_items.get("source_data_as_of"),
                            "evidence_ids": cohort_evidence_ids,
                        }
                        fundam["field_provenance"] = provenance
                        evidence_ids = {
                            str(item).strip() for item in (fundam.get("evidence_ids") or [])
                            if str(item).strip()
                        }
                        evidence_ids.update(cohort_evidence_ids)
                        fundam["evidence_ids"] = sorted(evidence_ids)
                        source_ids = {
                            str(item).strip() for item in (fundam.get("source_ids") or [])
                            if str(item).strip()
                        }
                        source_ids.add("tencent")
                        fundam["source_ids"] = sorted(source_ids)
            except Exception as exc:  # noqa: BLE001 — PE factor remains missing on any lineage error
                logger.debug("local peer PE cohort read skipped for %s: %s", code, exc)
        out["fundamental"] = fundam

    def compute_overview(self, code: str, inputs: Dict[str, Any] | None = None) -> Dict[str, Any]:
        if inputs is None:
            inputs = self._collect_inputs(code)
        radar = self._compute_radar(inputs)
        overview = {
            "radar": radar,
            "key_signals": self._build_key_signals(inputs, radar),
            "deep_signals": self._build_deep_signals(inputs),
            "scenario_probability": self._build_scenario_probability(inputs),
        }
        overview["strong_patterns"] = self._build_strong_patterns_summary(inputs)
        return overview

    def _build_strong_patterns_summary(self, inputs: Dict[str, Any]) -> dict:
        matches = inputs.get("lp_matches") or []
        items = []
        for match in matches[:5]:
            items.append({
                "name": match.get("name"),
                "strength": match.get("strength"),
                "tone": match.get("tone"),
                "days_ago": match.get("days_ago"),
                "best_win_rate": None,
            })
        return {"items": items, "detected_count": len(matches)}

    def build_llm_payload(
        self, code: str, name: str, suite_data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Assemble LLM prompt covering 7 sections per spec §5.2."""
        overview = (suite_data or {}).get("overview") or {}
        radar = overview.get("radar") or {}
        risk = (suite_data or {}).get("risk_control") or {}

        def _compact(value: Any, depth: int = 0) -> Any:
            """Bound nested model context while retaining representative signals."""
            if depth >= 2:
                return str(value)[:100]
            if isinstance(value, dict):
                return {str(key)[:40]: _compact(item, depth + 1)
                        for key, item in list(value.items())[:8]}
            if isinstance(value, (list, tuple)):
                return [_compact(item, depth + 1) for item in list(value)[:4]]
            if isinstance(value, str):
                return value[:120]
            return value

        def _fmt_radar(key: str) -> str:
            entry = radar.get(key) or {}
            score = entry.get("score")
            label = entry.get("label", "—")
            if score is None:
                reason = entry.get("reason")
                return f"{label}（未评分：{reason}）" if reason else f"{label}（未评分）"
            return f"{label}({score if score is not None else '—'}分)"

        lines = [
            f"# 股票深度分析任务：{name}（{code}）",
            "",
            "按以下 7 个小节输出精简 Markdown，每节最多 1 段、约 2 句；只解释输入数据，不复述清单：",
            "## 1. 核心定性",
            "## 2. 价值与安全边际",
            "## 3. 主力博弈解析",
            "## 4. 多因子量化评估",
            "## 5. 情绪周期与市场定位",
            "## 6. 预期差挖掘",
            "## 7. 操盘建议",
            "",
            "## 输入数据",
            (
                f"- 5维评分：主力阶段 {_fmt_radar('main_force_phase')}；"
                f"市场周期 {_fmt_radar('market_cycle')}；"
                f"量价博弈 {_fmt_radar('volume_price_game')}；"
                f"筹码结构 {_fmt_radar('chip_structure')}；"
                f"业绩预期 {_fmt_radar('performance')}"
            ),
            f"- 关键信号：{json.dumps(_compact(overview.get('key_signals')), ensure_ascii=False, separators=(',', ':'))}",
            f"- 深度信号：{json.dumps(_compact(overview.get('deep_signals')), ensure_ascii=False, separators=(',', ':'))}",
            f"- 模型信号票数占比（非预测概率）：{json.dumps(_compact(overview.get('scenario_probability')), ensure_ascii=False, separators=(',', ':'))}",
            f"- 风控数据：{json.dumps(_compact(risk), ensure_ascii=False, separators=(',', ':'))}",
        ]

        # spec §4.3.4: 仅纳入 data_status=fresh/stale 的深度字段，unavailable 跳过避免编造。
        chip = (suite_data or {}).get("chip_control") or {}
        if chip.get("data_status") in ("fresh", "stale") and chip.get("control_degree") is not None:
            lines.append(
                f"- 控盘度：{chip.get('control_label')}（{chip.get('control_degree')}），"
                f"90% 筹码集中度 {chip.get('concentration_90')}"
            )
        supply_pressure = (suite_data or {}).get("supply_pressure") or chip.get("supply_pressure") or {}
        if supply_pressure.get("signal_status") in (
                "ready", "stale", "date_mismatch", "date_unknown",
                "provenance_incomplete", "unconfirmed", "incomplete"):
            lines.append(
                "- 筹码供给/抛压（模型估算、辅助参考）："
                f"{json.dumps(_compact(supply_pressure), ensure_ascii=False, separators=(',', ':'))}"
            )
        qm = (suite_data or {}).get("quant_matrix") or {}
        if qm.get("data_status") in ("fresh", "stale") and qm.get("current_posture"):
            reso = qm.get("multi_period_resonance") or {}
            lines.append(
                f"- 量化矩阵：当前态势 {qm.get('current_posture')}，"
                f"多空共振 看多{reso.get('bull', 0)}/看空{reso.get('bear', 0)}/观望{reso.get('neutral', 0)}"
            )

        prompt = "\n".join(lines)
        return {"prompt": prompt, "model_full_key": None, "max_tokens": 1500}

    def _build_key_signals(self, inputs: Dict[str, Any], radar: Dict[str, Any]) -> list:
        result = []
        regime = inputs.get("market_regime")
        if regime == "bull":
            tone = "info"
        elif regime in ("sideways", "bear"):
            tone = "warn"
        else:  # missing or unknown
            tone = "neutral"
        result.append({
            "label": "大盘周期",
            "value": (radar.get("market_cycle") or {}).get("label")
            if (inputs.get("local_index_regime") or {}).get("status") == "available"
            else self._label_regime(regime or "unknown"),
            "tone": tone,
        })
        cap_ratio = inputs.get("capital_flow_ratio")
        if cap_ratio is None:
            result.append({"label": "仓位上限", "value": "数据不足", "tone": "neutral"})
        else:
            position_cap = max(20, min(80, int(cap_ratio * 100)))
            result.append({"label": "仓位上限", "value": f"{position_cap}%", "tone": "warn"})
        mf = radar.get("main_force_phase") or {}
        mf_label = mf.get("label", "—")
        result.append({"label": "控盘/连续资金流", "value": mf_label, "tone": "info",
                       "reason": mf.get("reason")})
        # 模型信号票数不是经过未来结果校准的预测概率。除非本股已有同口径、已成熟
        # 的预测快照验证，否则不能因“输入字段存在”就给出高可信度。
        result.append({
            "label": "预测有效性",
            "value": self._data_confidence_label(inputs),
            "tone": "warn",
            "reason": (
                "当前展示的是规则模型信号和历史形态统计；本股尚无同口径已成熟预测快照的"
                "独立校准结果，模型票数不代表明日涨跌概率或胜率。"
            ),
        })
        quality = inputs.get("quality") or {}
        vp_label = (radar.get("volume_price_game") or {}).get("label")
        vol_label = quality.get("volume_label") or (vp_label if vp_label and vp_label != "未知" else "—")
        result.append({"label": "量能质量", "value": vol_label, "tone": "info"})
        chip_inputs = inputs.get("chip") or {}
        chip_details = chip_inputs.get("details") or {}
        chip_estimate = chip_details.get("price_volume_distribution_estimate")
        chip_vendor_data = chip_details.get("cyq_distribution")
        chip_label = quality.get("chip_label") or self._chip_concentration_label(inputs)
        # 该指标实为 90% 成本分布宽度((p95-p5)/mid)，可 >100%，越小越集中。
        # 旧标签「筹码集中度」会让 >100% 被误读成「极度分散=出货」。
        if (isinstance(chip_estimate, dict) and chip_estimate.get("available")
                and not isinstance(chip_vendor_data, dict)):
            result.append({
                "label": "价量估算成本带宽度",
                "value": f"{chip_label}（仅诊断，不计评分）",
                "tone": "warn",
                "reason": chip_estimate.get("caveat") or (
                    "由历史成交价量推算，不代表真实持仓筹码或账户成本"
                ),
            })
        else:
            result.append({"label": "筹码分布宽度", "value": chip_label, "tone": "neutral"})
        # 数据覆盖/时效必须独立于情绪或模型投票输出；缺失、partial、stale
        # 不能因为某个派生标签很高就伪装成高置信度。
        coverage_sources = {
            key: self._coverage_source_status(key, inputs.get(key))
            for key in ("chip", "capital_flow", "models", "fundamental", "main_force_deep")
        }
        performance = radar.get("performance") or {}
        for source_key, factor_block in (
            ("fundamental", performance),
            ("industry_prosperity", performance.get("industry_prosperity")),
            ("business_prosperity", performance.get("business_prosperity")),
        ):
            if not isinstance(factor_block, dict):
                coverage_sources[source_key] = {"status": "unavailable", "complete": False}
                continue
            factor_coverage = factor_block.get("input_coverage") or {}
            factor_status = str(factor_block.get("data_status") or "unavailable")
            missing = list(factor_coverage.get("missing") or [])
            coverage_entry = {
                "status": factor_status,
                "complete": factor_status == "fresh" and not missing,
                "available_factors": factor_coverage.get("available"),
                "required_factors": factor_coverage.get("total"),
                "missing": missing,
                "reason": factor_block.get("reason"),
            }
            if source_key == "fundamental":
                raw_fundamental = inputs.get("fundamental") or {}
                source_ids = raw_fundamental.get("source_ids")
                if isinstance(source_ids, list) and source_ids:
                    coverage_entry["source"] = " + ".join(sorted({str(item) for item in source_ids if item}))
                    coverage_entry["source_ids"] = source_ids
                else:
                    coverage_entry["source"] = raw_fundamental.get("data_source")
                coverage_entry["as_of"] = raw_fundamental.get("data_as_of")
                coverage_entry["published_at"] = raw_fundamental.get("published_at")
                coverage_entry["report_period"] = raw_fundamental.get("report_period")
                evidence_ids = raw_fundamental.get("evidence_ids")
                coverage_entry["evidence_ids"] = evidence_ids if isinstance(evidence_ids, list) else []
            coverage_sources[source_key] = coverage_entry
        prediction_validation = radar.get("scenario_probability") or {}
        if prediction_validation:
            coverage_sources["historical_prediction_validation"] = {
                "status": "calibrated" if prediction_validation.get("calibrated") is True else "uncalibrated",
                "complete": prediction_validation.get("calibrated") is True,
                "reason": prediction_validation.get("interpretation"),
            }
        complete_count = sum(1 for item in coverage_sources.values() if item["complete"])
        available_count = sum(1 for item in coverage_sources.values() if item["status"] != "unavailable")
        coverage_value = "完整" if complete_count == len(coverage_sources) else (
            "部分" if available_count > 0 else "数据不足"
        )
        result.append({
            "label": "数据覆盖/时效",
            "value": coverage_value,
            "tone": "info" if coverage_value == "完整" else "warn",
            "sources": coverage_sources,
        })
        tech = self._build_technical_trend_signal(inputs)
        if tech:
            result.append(tech)
        return result

    @staticmethod
    def _coverage_source_status(key: str, section: Any) -> dict[str, Any]:
        """Describe actual per-input coverage without treating estimates as complete."""
        if not isinstance(section, dict):
            return {"status": "unavailable", "complete": False}
        if key == "chip":
            details = section.get("details") or {}
            estimate = details.get("price_volume_distribution_estimate")
            if estimate or details.get("concentration_90") is not None:
                return {
                    "status": "derived_estimate",
                    "complete": False,
                    "reason": "本地成交价量估算，不是供应商筹码快照或真实持仓控制数据",
                }
            return {"status": "unavailable", "complete": False}
        elif key == "capital_flow":
            details = section.get("details") or {}
            if details.get("available"):
                order = details.get("order_analysis") or {}
                flow_date = details.get("data_as_of") or order.get("data_as_of")
                source = details.get("data_source") or order.get("data_source") or "未注明来源"
                return {
                    "status": "partial",
                    "complete": False,
                    "as_of": flow_date,
                    "source": source,
                    "reason": "存在单日资金流观测；未形成已核验的同口径连续窗口",
                }
            return {"status": "unavailable", "complete": False}
        elif key == "models":
            try:
                total = int(section.get("total") or 0)
            except (TypeError, ValueError):
                total = 0
            if total > 0:
                return {
                    "status": "available",
                    "complete": False,
                    "model_count": total,
                    "reason": "当前模型票数可计算，但尚无本股已成熟结果校准胜率",
                }
            return {"status": "unavailable", "complete": False}
        elif key == "fundamental":
            required = ("net_profit_yoy", "pe_industry_rank", "roe")
            available = [name for name in required if section.get(name) is not None]
            missing = [name for name in required if section.get(name) is None]
            if available:
                return {
                    "status": "fresh" if not missing else "partial",
                    "complete": not missing,
                    "available_factors": len(available),
                    "required_factors": len(required),
                    "missing": missing,
                }
            return {"status": "unavailable", "complete": False, "missing": list(required)}
        # _collect_inputs 不包含主力/机构深度；不能因页面另有陈旧披露字段而误标为新鲜。
        return {"status": "unavailable", "complete": False}

    @staticmethod
    def _data_confidence_label(inputs: Dict[str, Any]) -> str:
        """A data dictionary cannot establish forecast accuracy without matured outcomes."""
        validation = inputs.get("matured_forecast_validation")
        if isinstance(validation, dict) and validation.get("calibrated") is True:
            label = validation.get("label")
            if label:
                return str(label)
        return "未校准"

    @staticmethod
    def _chip_concentration_label(inputs: Dict[str, Any]) -> str:
        """筹码集中度:由 90% 成本集中度派生(越小越集中)。无数据回落「—」。"""
        try:
            c = float(((inputs.get("chip") or {}).get("details") or {}).get("concentration_90"))
        except (TypeError, ValueError):
            return "—"
        if c <= 0:
            return "—"
        if c < 10:
            return f"高度集中({c:.0f}%)"
        if c < 20:
            return f"较集中({c:.0f}%)"
        if c < 30:
            return f"适中({c:.0f}%)"
        return f"分散({c:.0f}%)"

    @staticmethod
    def _last_indicator_value(series: Any) -> Optional[float]:
        """Return the latest non-NaN numeric value from a pandas-like series."""
        if series is None:
            return None
        try:
            work = series.dropna() if hasattr(series, "dropna") else pd.Series(series).dropna()
            if len(work) == 0:
                return None
            return float(work.iloc[-1])
        except Exception:  # noqa: BLE001
            return None

    def _build_technical_trend_signal(self, inputs: Dict[str, Any]) -> Optional[dict]:
        """Expose MA alignment in overview key signals when enough OHLCV exists."""
        df = inputs.get("ohlcv")
        if df is None or "close" not in getattr(df, "columns", []) or len(df) < 20:
            return None
        try:
            close = df["close"]
            ma5 = self._last_indicator_value(TechnicalAnalysis.calculate_ma(close, 5))
            ma10 = self._last_indicator_value(TechnicalAnalysis.calculate_ma(close, 10))
            ma20 = self._last_indicator_value(TechnicalAnalysis.calculate_ma(close, 20))
        except Exception:  # noqa: BLE001
            return None
        if None in (ma5, ma10, ma20):
            return None
        if ma5 > ma10 > ma20:
            return {"label": "技术趋势", "value": "多头排列", "tone": "info"}
        if ma5 < ma10 < ma20:
            return {"label": "技术趋势", "value": "空头排列", "tone": "warn"}
        return {"label": "技术趋势", "value": "均线交织", "tone": "neutral"}

    def _build_deep_signals(self, inputs: Dict[str, Any]) -> list:
        signals: list = []
        chip_sigs = ((inputs.get("chip") or {}).get("signals")) or []
        for sig in chip_sigs[:3]:
            signals.append({"text": str(sig), "tone": "info", "tag": "筹码"})
        capital_flow = inputs.get("capital_flow") or {}
        cap_sigs = capital_flow.get("signals") or []
        order_analysis = ((capital_flow.get("details") or {}).get("order_analysis") or {})
        flow_day = str(order_analysis.get("data_as_of") or "").strip()
        flow_source = str(order_analysis.get("data_source") or "").strip()
        for sig in cap_sigs[:3]:
            text = str(sig)
            if flow_day:
                provenance = f"数据日 {flow_day}"
                if flow_source:
                    provenance += f" / {flow_source}"
            else:
                provenance = "数据日期未提供，时点不可核验"
                if flow_source:
                    provenance += f" / {flow_source}"
            signals.append({
                "text": f"{text}（{provenance}）",
                "tone": "info",
                "tag": "资金",
                "data_as_of": flow_day or None,
                "data_source": flow_source or None,
            })
        return signals

    def _build_scenario_probability(self, inputs: Dict[str, Any]) -> Dict[str, Any]:
        counts = _validated_model_counts(inputs.get("models"))
        if counts is None:
            return {
                "bullish": None,
                "bearish": None,
                "sideways": None,
                "source": "数据不足 — 模型投票字段不完整或未通过核验",
                "score_type": "model_vote_share_not_probability",
                "calibrated": False,
                "data_status": "unavailable",
                "reason": "不将缺失模型信号代成0/观望票",
            }
        buy, sell, hold, total = counts["buy"], counts["sell"], counts["hold"], counts["total"]
        bullish = int(round(buy / total * 100))
        bearish = int(round(sell / total * 100))
        sideways = 100 - bullish - bearish
        return {
            "bullish": bullish,
            "bearish": bearish,
            "sideways": sideways,
            "source": f"{total}个已核验日线模型的多空/观望票数占比",
            "score_type": "model_vote_share_not_probability",
            "calibrated": False,
            "data_status": "complete_unvalidated",
            "interpretation": "票数占比只描述已核验模型信号构成，不是未来涨跌发生概率，也未按未来结果校准。",
        }

    def _ensure_ohlcv_daily(self, code: str) -> bool:
        """本地 OHLCV 不足 → 立即从 Eastmoney（免 token）补偿日线并写库。

        每实例按冷却窗口去重：同一 payload 内 _load_ohlcv 的两次调用、以及连续失败的
        逐请求重试都不会重复打网络（补偿成功后数据已入库，重扫即命中，不再走到此分支）。
        返回 True 仅当本次确有发起补偿且数据源回了非空数据。
        """
        now = time.monotonic()
        cooldown = max(self._ttl, 30.0)  # 即便 ttl 配得极小，也保证 payload 内双调用只补偿一次
        with self._lock:
            last = self._fetch_attempts.get(code)
            if last is not None and (now - last) < cooldown:
                return False
            self._fetch_attempts[code] = now
            self._daily_fetch_errors.pop(code, None)
        try:
            from data_store.ohlcv_fetch import DailyRangeUnavailableError
            from data_store.market_data_service import ensure_daily_with_meta

            today = _cn_now().date()
            start = (today - _dt.timedelta(days=_FETCH_LOOKBACK_DAYS)).strftime("%Y%m%d")
            end = today.strftime("%Y%m%d")
            df, _metadata = ensure_daily_with_meta(
                str(code).zfill(6), start, end, purpose="current_review"
            )
            return df is not None and not df.empty
        except Exception as exc:  # noqa: BLE001 — preserve basis conflicts, degrade other fetch failures
            from data_store.data_coverage_repo import AdjustmentBasisConflictError
            if isinstance(exc, AdjustmentBasisConflictError):
                raise
            if isinstance(exc, DailyRangeUnavailableError):
                self._daily_fetch_errors[code] = exc
                return False
            wrapped = DailyRangeUnavailableError(
                f"{code}: 当前研判日线获取/校验失败，已停止分析：{exc}"
            )
            self._daily_fetch_errors[code] = wrapped
            return False

    @staticmethod
    def _expected_latest_trading_day(now: Optional[_dt.datetime] = None) -> _dt.date:
        """最近**应该**已有日线的那个交易日。

        没有可用的交易日历（App 库里 trade_calendar 是空的），故按周末 + 收盘时间
        推：收盘（15:00）前当天的日线还没出，期望值落到上一个工作日。法定长假期间
        本地数据会被判为陈旧从而触发一次补偿，靠 ``_STALE_REFRESH_TTL`` 退避兜住。
        """
        now = now or _cn_now()
        day = now.date()
        if day.weekday() < 5 and now.hour < 15:
            day -= _dt.timedelta(days=1)
        while day.weekday() >= 5:
            day -= _dt.timedelta(days=1)
        return day

    @classmethod
    def _ohlcv_is_stale(cls, df, now: Optional[_dt.datetime] = None) -> bool:
        """最后一根 K 线是否早于最近应有的交易日（判不出来时按不陈旧处理）。"""
        if df is None or getattr(df, "empty", True) or "timestamps" not in getattr(df, "columns", []):
            return False
        try:
            last = pd.to_datetime(df["timestamps"].iloc[-1]).date()
        except Exception:  # noqa: BLE001
            return False
        return last < cls._expected_latest_trading_day(now)

    def _stale_refresh_allowed(self, code: str) -> bool:
        """陈旧数据的补偿限流：同一只票 ``_STALE_REFRESH_TTL`` 内只尝试一次。"""
        now = time.monotonic()
        with self._lock:
            last = self._stale_refreshes.get(code)
            if last is not None and (now - last) < _STALE_REFRESH_TTL:
                return False
            self._stale_refreshes[code] = now
        return True

    def _load_ohlcv(self, code: str, min_rows: int = 35) -> pd.DataFrame:
        """Read the latest verified local QFQ stream without mixing legacy bases.

        The old ``ohlcv`` table contains unversioned/older price bases for only
        part of the universe. Post-market analysis must instead read one
        source-aware QFQ contract from the immutable observation store. Missing
        sessions remain visible in ``frame.attrs['market_data']`` and are never
        filled from raw-price providers here.
        """
        from data_store.daily_market_data_service import get_daily

        end_day = self._expected_latest_trading_day()
        start_day = end_day - _dt.timedelta(days=_FETCH_LOOKBACK_DAYS)
        try:
            frame, metadata = get_daily(
                str(code).zfill(6), start_day.isoformat(), end_day.isoformat(),
                purpose="current_review", allow_fetch=False,
                required_adjustment_mode="qfq", allow_partial=True,
            )
        except DailyRangeUnavailableError as exc:
            raise FileNotFoundError(
                f"{code} 本地没有可用的已核验前复权日线：{exc}"
            ) from exc

        contract = metadata.get("adjustment_contract") if isinstance(metadata, dict) else None
        if not isinstance(contract, dict) or contract.get("adjustment_mode") != "qfq":
            raise FileNotFoundError(f"{code} 缺少可核验的前复权契约，拒绝使用其他口径替代")
        freshness = metadata.get("data_stale") if isinstance(metadata, dict) else None
        if freshness is not False:
            latest = metadata.get("data_as_of") if isinstance(metadata, dict) else None
            missing = metadata.get("missing_sessions") if isinstance(metadata, dict) else None
            missing_count = metadata.get("missing_session_count") if isinstance(metadata, dict) else None
            detail = (
                f"缺失交易日 {', '.join(str(day) for day in missing[:5])}"
                if isinstance(missing, list) and missing else
                f"缺失交易日数量 {missing_count}"
                if missing_count is not None else "缺失交易日/新鲜度无法确认"
            )
            state = "最新已完成交易日未覆盖" if freshness is True else "新鲜度未核验"
            raise DailyRangeUnavailableError(
                f"{code} 本地前复权行情{state}：数据截至 {latest or '未知'}，{detail}；"
                "不使用陈旧行情生成当前研判"
            )
        if frame is None or frame.empty or len(frame) < min_rows:
            have = 0 if frame is None else len(frame)
            missing = metadata.get("missing_session_count", "unknown") if isinstance(metadata, dict) else "unknown"
            raise FileNotFoundError(
                f"OHLCV 前复权历史不足：{code} 当前 {have} 行（需 ≥{min_rows}），"
                f"未覆盖交易日 {missing} 个；不混用未复权行情"
            )

        frame = frame.sort_values("timestamps").reset_index(drop=True)
        frame.attrs["source"] = contract.get("source", "unknown")
        frame.attrs["adjustment_basis"] = "qfq"
        frame.attrs["market_data"] = metadata
        return frame

    def _classify_market_regime(self, stock_code: Optional[str] = None) -> "tuple[str, Optional[float]]":
        """Map sentiment-analyzer overall market reading → (regime, capital_flow_ratio).

        regime ∈ {bull, sideways, bear}; ratio clamped to [0, 1].
        """
        self._market_regime_metadata = {}
        if not self._auto_fetch:
            # Offline page review must not call live sentiment providers. No
            # verified local market-regime snapshot is available here, so keep it unknown.
            return "unknown", None
        try:
            analyzer = InvestorSentimentAnalyzer(stock_code or "000001")
            overall = analyzer.get_overall_market_sentiment() or {}
            self._market_regime_metadata = {
                "data_as_of": overall.get("data_as_of"),
                "data_source": overall.get("data_source"),
                "freshness_status": overall.get("freshness_status"),
                "primary_change_pct": (overall.get("primary_index") or {}).get("change_pct"),
            }
            if not overall or overall.get("overall") == "数据不足":
                return "unknown", None
            score = float(overall.get("sentiment_score"))
            change_raw = overall.get(
                "avg_change_pct",
                overall.get("average_change_pct", overall.get("primary_change_pct")),
            )
            change_pct = float(change_raw)
            ratio = max(0.0, min(1.0, (score / 100.0) * 0.5 + (max(-2.0, min(2.0, change_pct)) + 2) / 4 * 0.5))
            if score >= 65 or change_pct >= 1.0:
                regime = "bull"
            elif score <= 35 or change_pct <= -1.0:
                regime = "bear"
            else:
                regime = "sideways"
            return regime, ratio
        except Exception:  # noqa: BLE001
            return "unknown", None

    def _run_quant_models(self, code: str, df: pd.DataFrame) -> Dict[str, int]:
        # 模型中文名来自 technical_analysis 各模型定义的 models_performance['中文名称']
        # (30 个模型全部定义),作为权威来源透传,避免在前端/Excel 各自维护一份英文→中文映射。
        # 统计逻辑抽到模块级 count_quant_signals,供机会挖掘等链路在不实例化套件时复用。
        return count_quant_signals(df)

    def collect_cached_reports(self, code: str, base_dir: "Path | None" = None) -> Dict[str, Any]:
        base = Path(base_dir) if base_dir is not None else Path("reports")
        opp = _latest_match(base, ["opportunity_top10_*.md", "opportunity_top10_*.html"])
        batch = _latest_match(base, [f"batch_analysis_{code}_*.md", f"batch_analysis_*{code}*.json"])
        return {
            "opportunity": _report_entry(opp),
            "batch_analysis": _report_entry(batch),
        }

    @staticmethod
    def _daily_ohlcv_input_summary(frame: pd.DataFrame | None) -> dict[str, Any] | None:
        if frame is None or frame.empty or "timestamps" not in frame:
            return None
        market_data = frame.attrs.get("market_data") or {}
        contract = market_data.get("adjustment_contract") or {}
        return {
            "as_of": str(frame["timestamps"].iloc[-1])[:10],
            "rows": len(frame),
            "source": contract.get("source") or market_data.get("source"),
            "coverage_status": market_data.get("coverage_status"),
            "adjustment_mode": contract.get("adjustment_mode"),
            "basis_reference": contract.get("basis_reference"),
            "basis_reference_status": contract.get("basis_reference_status"),
            "adjustment_anchor_date": (contract.get("parameters") or {}).get("adjustment_anchor_date"),
        }

    def compute_risk_control(
        self,
        code: str,
        current_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        try:
            df = self._load_ohlcv(code)
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "reason": f"数据不足，建议先补齐数据 ({exc})"}
        return self._risk_control_from_frame(df, current_price=current_price)

    def _risk_control_from_frame(self, df: pd.DataFrame, current_price: Optional[float] = None) -> Dict[str, Any]:
        if df is None or len(df) < 60:
            have = 0 if df is None else len(df)
            return {"available": False,
                    "reason": f"数据不足：风控需 ≥60 交易日，当前仅 {have} 日"}

        ohlcv_close = float(df["close"].iloc[-1])
        price_scale = 1.0
        price_source = "ohlcv"
        try:
            realtime_price = float(current_price) if current_price is not None else None
        except (TypeError, ValueError):
            realtime_price = None
        if (
            realtime_price is not None
            and np.isfinite(realtime_price)
            and realtime_price > 0
            and np.isfinite(ohlcv_close)
            and ohlcv_close > 0
        ):
            price_scale = realtime_price / ohlcv_close
            price_source = "realtime_quote"

        close_series = df["close"].astype(float) * price_scale
        high_series = df["high"].astype(float) * price_scale
        low_series = df["low"].astype(float) * price_scale
        close = close_series.to_numpy()
        current = float(realtime_price) if price_source == "realtime_quote" else float(close[-1])
        atr_series = TechnicalAnalysis.calculate_atr(high_series, low_series, close_series, period=20)
        if hasattr(atr_series, "__len__") and len(atr_series) > 0:
            last_atr = atr_series.iloc[-1] if hasattr(atr_series, "iloc") else atr_series[-1]
            try:
                atr = float(last_atr)
            except (TypeError, ValueError, OverflowError):
                atr = float('nan')
        else:
            atr = float('nan')
        if not np.isfinite(atr) or atr <= 0 or not np.isfinite(current) or current <= 0:
            return {"available": False, "reason": "ATR(20)或收盘价缺失/无效，风控价位不计算"}

        stop_price = round(current - atr * 1.5, 2)
        drop_pct = round((current - stop_price) / current * 100, 1) if current else 0.0
        recent_high = float(max(close[-60:])) if len(close) >= 60 else float(max(close))
        # 上行目标：取「近 60 日高点」与「现价 + 1.5×ATR 顺势投影」的较大者。
        # 仅用近高点会让创新高的强势股目标=现价→期望收益 0%/盈亏比 1:0.0，系统性错杀突破股。
        upside_target = round(max(recent_high, current + atr * 1.5), 2)
        expected_return_pct = round((upside_target - current) / current * 100, 1) if current else 0.0
        raw_drop_pct = (current - stop_price) / current * 100
        if not np.isfinite(raw_drop_pct) or raw_drop_pct <= 0:
            return {"available": False, "reason": "止损距离缺失/无效，盈亏比不计算"}
        rr_ratio = round(expected_return_pct / raw_drop_pct, 1)

        # 反马丁格尔纪律：严禁越跌越买向下摊平；仅允许先轻仓试错，盈利并顺势确认后再加仓，跌破止损位严格止损。
        scaled = [
            {"label": "初次试仓（轻仓）", "price": round(current, 2), "position_pct": 40},
            {"label": "顺势确认加仓（盈利突破后）", "price": round(current + atr * 0.5, 2), "position_pct": 60},
        ]
        take_profit = [
            {"label": "第一止盈(目标位)", "price": upside_target,           "sell_pct": 30},
            {"label": "第二止盈(至少+15%)", "price": round(max(current * 1.15, upside_target + 0.01), 2), "sell_pct": 30},
            {"label": "第三止盈(至少+30%)", "price": round(max(current * 1.30, max(current * 1.15, upside_target + 0.01) + 0.01), 2), "sell_pct": 25},
            {"label": "终极止盈(至少+50%)", "price": round(max(current * 1.50, max(current * 1.30, max(current * 1.15, upside_target + 0.01) + 0.01) + 0.01), 2), "sell_pct": 15},
        ]

        return {
            "available": True,
            "price_basis": {
                "source": price_source,
                "current_price": round(current, 2),
                "ohlcv_close": round(ohlcv_close, 2),
            },
            "execution_plan": {
                "stop_loss": {"price": stop_price, "drop_pct": drop_pct, "basis": "ATR(20)×1.5 下沿"},
                "risk_reward": {
                    "ratio": f"1:{rr_ratio}",
                    "scenario_upside_pct": expected_return_pct,
                    "interpretation": "基于近60日高点/ATR的规则情景，未经成熟样本校准，不代表预测概率或实际期望收益",
                    "calibration_status": "uncalibrated",
                },
            },
            "scaled_entry": scaled,
            "tiered_take_profit": take_profit,
            "plan_calibration_status": "uncalibrated_rule_parameters",
            "plan_calibration_note": "分批建仓比例与分层止盈比例/阈值为固定规则参数，尚无同合同成熟样本校准；只能作为研究情景，不能视为经验证建议。",
            "deep_signals": self._build_risk_deep_signals(close),
            "hidden_risks": None,
            "hidden_risks_status": "not_assessed",
        }

    def _build_risk_deep_signals(self, close: "np.ndarray") -> list:
        signals: list = []
        cur = float(close[-1])
        peak = float(max(close))
        cur_drawdown = round((cur - peak) / peak * 100, 1) if peak > 0 else 0.0
        signals.append({
            "text": f"最大回撤：当前 {cur_drawdown}%",
            "tone": "warn" if cur_drawdown < -15 else "info",
        })
        for window, label in ((60, "60日"), (120, "120日")):
            if len(close) >= window:
                wclose = np.asarray(close[-window:], dtype=float)
                # 真实最大回撤：峰值之后的最大跌幅（运行峰值 → 后续低点）。
                # 不能用 (min-max)/max，否则单边上涨(min 在前、max 在后)会被算成巨幅"回撤"。
                running_peak = np.maximum.accumulate(wclose)
                dd_series = np.where(running_peak > 0, (wclose - running_peak) / running_peak, 0.0)
                wdd = round(float(dd_series.min()) * 100, 1) if len(dd_series) else 0.0
                signals.append({
                    "text": f"{label}最大回撤 {wdd}%",
                    "tone": "warn" if wdd < -15 else "info",
                })
        if len(close) >= 60:
            log_returns = np.diff(np.log(close[-60:]))
            sigma = float(np.std(log_returns, ddof=1)) * np.sqrt(252)
            signals.append({
                "text": f"波动率(60日年化) {sigma*100:.1f}%",
                "tone": "info",
            })
            mean_return = float(np.mean(log_returns)) * 252
            sharpe = round(mean_return / max(0.0001, sigma), 2)
            signals.append({
                "text": f"夏普比率(60日年化) {sharpe}",
                "tone": "danger" if sharpe < 0 else "info",
            })
        return signals

    @staticmethod
    def _label_main_force(score: int) -> str:
        if score >= 70: return "强势主导"
        if score >= 50: return "中等偏强"
        if score >= 30: return "弱势承接"
        # 低分多由高波动/高换手压低 control_degree 所致，并非必然在出货。
        # 仅描述「控盘薄弱」，不断言「主力撤离」(派发)，避免下游误读成逃顶。
        return "主力控盘弱"

    @staticmethod
    def _label_regime(regime: str) -> str:
        return {"bull": "牛市趋势", "sideways": "震荡期", "bear": "熊市风险"}.get(regime, "数据不足")

    @staticmethod
    def _label_vp(score: int) -> str:
        if score >= 60: return "多头占优"
        if score >= 40: return "多空胶着"
        return "空头占优"

    @staticmethod
    def _label_chip(score: int) -> str:
        if score >= 60: return "结构健康"
        if score >= 35: return "结构一般"
        return "结构偏差"

    @staticmethod
    def _label_perf(score: int) -> str:
        if score >= 70: return "估值修复"
        if score >= 50: return "基本面稳健"
        if score >= 30: return "基本面承压"
        return "基本面恶化"

    @staticmethod
    def _label_prosperity(score: "int | None") -> str:
        if score is None:
            return "—"
        if score >= 70: return "高景气"
        if score >= 55: return "回暖"
        if score >= 40: return "平淡"
        return "退潮"

    def _build_industry_prosperity(self, inputs: dict) -> dict:
        from analysis.stock_context import _safe_float
        fundam = inputs.get("fundamental") or {}
        sector = inputs.get("sector") or {}
        chg = _safe_float(sector.get("change_pct"))
        mf = _safe_float(sector.get("moneyflow_net"))
        pe_pct = _safe_float(fundam.get("pe_industry_rank"))
        rank = _safe_float(fundam.get("industry_rank_pct"))
        score = compute_industry_prosperity_score(chg, mf, pe_pct, rank)
        if score is None:
            reason = str(sector.get("reason") or "行业景气度：无板块/行业数据")
            return _unavailable_section(reason)
        available = sum(value is not None for value in (chg, mf, pe_pct, rank))
        missing = [name for name, value in (("板块涨跌", chg), ("板块资金", mf),
                   ("PE行业分位", pe_pct), ("行业排名", rank)) if value is None]
        complete = available == 4
        return {
            "score": score if complete else None,
            "partial_score": score if not complete else None,
            "label": self._label_prosperity(score) if complete else f"部分因子 {available}/4",
            "data_status": "fresh" if complete else "partial",
            "reason": (None if complete else
                       f"行业景气因子覆盖 {available}/4；仅供部分因子观察，不作为完整行业分；缺少：{'、'.join(missing)}"),
            "input_coverage": {"available": available, "total": 4, "missing": missing},
            "rows": [
                {"label": "板块涨跌", "value": f"{chg}%" if chg is not None else "—", "tone": "info"},
                {"label": "板块资金净流入", "value": f"{mf/1e8:.2f}亿" if mf is not None else "—",
                 "tone": "danger" if (mf is not None and mf < 0) else "info"},
                {"label": "PE行业分位", "value": f"{pe_pct:.0f}%" if pe_pct is not None else "—", "tone": "neutral"},
                {"label": "行业内排名分位", "value": f"{rank:.0f}%" if rank is not None else "—", "tone": "neutral"},
            ],
        }

    def _build_business_prosperity(self, fundam: dict) -> dict:
        from analysis.stock_context import _safe_float
        rev = _safe_float(fundam.get("revenue_yoy"))
        prof = _safe_float(fundam.get("net_profit_yoy"))
        gm = _safe_float(fundam.get("gross_margin"))
        gm_prev = _safe_float(fundam.get("gross_margin_prev"))
        gm_trend = (gm - gm_prev) if (gm is not None and gm_prev is not None) else None
        roe = _safe_float(fundam.get("roe"))
        score = compute_business_prosperity_score(rev, prof, gm_trend, roe)
        if score is None:
            return _unavailable_section("业务景气度：无财报数据")
        available = sum(value is not None for value in (rev, prof, gm_trend, roe))
        missing = [name for name, value in (("营收同比", rev), ("净利润同比", prof),
                   ("毛利率变化", gm_trend), ("ROE", roe)) if value is None]
        if gm_trend is None:
            missing = [
                "毛利率变化（缺带披露时间的上年同期对照）" if name == "毛利率变化" else name
                for name in missing
            ]
        complete = available == 4
        return {
            "score": score if complete else None,
            "partial_score": score if not complete else None,
            "label": self._label_prosperity(score) if complete else f"部分因子 {available}/4",
            "data_status": "fresh" if complete else "partial",
            "reason": (None if complete else
                       f"业务景气因子覆盖 {available}/4；仅供部分因子观察，不作为完整业务分；缺少：{'、'.join(missing)}"),
            "input_coverage": {"available": available, "total": 4, "missing": missing},
            "rows": [
                {"label": "营收YoY", "value": f"{rev}%" if rev is not None else "—",
                 "tone": "danger" if (rev is not None and rev < 0) else "info"},
                {"label": "净利YoY", "value": f"{prof}%" if prof is not None else "—",
                 "tone": "danger" if (prof is not None and prof < 0) else "info"},
                {"label": "毛利率", "value": f"{gm}%" if gm is not None else "—", "tone": "neutral"},
                {"label": "ROE", "value": f"{roe}%" if roe is not None else "—", "tone": "neutral"},
            ],
        }

    @staticmethod
    def _label_control(control_degree: float) -> str:
        """控盘度标签（spec §3.6: 低控/中控/高控）。与 ChipAnalyzer 阈值一致。"""
        if control_degree > 70: return "高控"
        if control_degree > 50: return "中控"
        return "低控"
