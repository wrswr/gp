# -*- coding: utf-8 -*-
"""总览页「指数风向 + 板块机会与拐点」编排层。

纯编排:每个数据源都是注入的 callable,服务本身零 I/O、可离线测试。
每源独立降级(见 ``_safe``),单源失败只置对应 ``degraded`` 标志,其余面板照常。

⚠️ 未经历史校验的判据不得上线(spec §8):``rule_stats`` 缺失或没有 ``enabled``
时,``enabled`` 传空列表,「已触发 / 临界观察」两列都为空,而不是全量放行。

设计 spec: docs/superpowers/specs/2026-08-21-market-pulse-index-sector-turning-design.md
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any, Callable, Dict, List, Optional

from analysis import index_pulse as ip
from analysis.market_regime import position_advice
from analysis.operation_models import analyze_operations, normalize_bars
from analysis.sector_opportunities import sector_landscape

DISCLAIMER = ("指数状态与板块信号基于公开数据的统计描述,不构成投资建议;"
              "盘中信号随当日数据变化,收盘后方为定稿。")

# 指数状态 → market_regime 仓位建议的分级映射
_PULSE_TO_LEVEL = {
    "strong": "risk_on",
    "mild_up": "neutral",
    "range": "neutral",
    "pullback": "caution",
    "risk": "risk_off",
    "unknown": "unknown",
}
_LEVEL_SEVERITY = ("risk_off", "caution", "neutral", "risk_on")


class MarketPulseService:
    def __init__(self, *, index_bars: Callable, index_quotes: Callable,
                 sector_series: Callable, turning_rules: Callable,
                 rule_stats: Optional[Callable] = None, ttl: int = 30,
                 datalen: int = 240, series_limit: int = 60):
        self._index_bars = index_bars
        self._index_quotes = index_quotes
        self._sector_series = sector_series
        self._turning_rules = turning_rules
        self._rule_stats = rule_stats or (lambda: {})
        self._ttl = int(ttl)
        self._datalen = int(datalen)
        self._series_limit = int(series_limit)
        self._lock = threading.Lock()
        self._cache: Dict[str, Any] = {"ts": 0.0, "key": None, "payload": None}

    def cached_snapshot(self) -> Dict[str, Any]:
        """Return cached index/sector output without invoking source callables."""
        with self._lock:
            cache = dict(self._cache)
        ts = cache.get("ts") or 0
        return {
            "payload": cache.get("payload"),
            "age_seconds": max(0, int(time.time() - float(ts))) if ts else None,
            "ttl_seconds": self._ttl,
        }

    @staticmethod
    def _safe(fn, default):
        try:
            return fn(), False
        except Exception:  # noqa: BLE001 — 逐源降级是本服务的核心契约
            return default, True

    # ------------------------------------------------------------ 指数
    def _build_indices(self, as_of: Optional[str] = None) -> Dict[str, Any]:
        symbols = [s for s, _, _ in ip.DISPLAY_INDEXES + ip.STYLE_INDEXES]
        if as_of:
            bars_by_symbol, deg_index = self._safe(
                lambda: self._index_bars(
                    symbols, datalen=self._datalen, as_of=as_of
                ) or {}, {})
            # An as-of review is historical by definition; do not overlay a
            # quote from the current session onto its closed-session bars.
            quotes, deg_quote = {}, False
        else:
            bars_by_symbol, deg_index = self._safe(
                lambda: self._index_bars(symbols, datalen=self._datalen) or {}, {})
            quotes, deg_quote = self._safe(
                lambda: self._index_quotes(symbols) or {}, {})

        metrics_by_symbol: Dict[str, Dict[str, Any]] = {}
        realtime_by_symbol: Dict[str, bool] = {}
        dates_by_symbol: Dict[str, str] = {}
        charts_by_symbol: Dict[str, Any] = {}
        for symbol in symbols:
            bars = bars_by_symbol.get(symbol) or []
            quote = quotes.get(symbol)
            if quote and not quote.get("date"):
                quote = None
            merged, live = ip.overlay_realtime(bars, quote) if bars else (bars, False)
            metrics_by_symbol[symbol] = ip.index_metrics(merged)
            realtime_by_symbol[symbol] = bool(live)
            dates_by_symbol[symbol] = str((merged[-1] if merged else {}).get("day") or "")[:10]
            charts_by_symbol[symbol] = {
                "records": normalize_bars(merged),
                "operation": analyze_operations(merged),
            }

        cards: List[Dict[str, Any]] = []
        for symbol, ts_code, name in ip.DISPLAY_INDEXES:
            if not bars_by_symbol.get(symbol):
                continue
            metrics = metrics_by_symbol[symbol]
            pulse = ip.classify_pulse(metrics)
            cards.append({
                "symbol": symbol, "ts_code": ts_code, "name": name,
                "close": metrics["close"],
                "chg_5d": metrics["chg_5d"], "chg_20d": metrics["chg_20d"],
                "vol_ratio": metrics["vol_ratio"],
                "percentile_60d": metrics["percentile_60d"],
                "above_ma20": metrics["above_ma20"],
                "ma20_slope": metrics["ma20_slope"],
                "pulse": pulse, "pulse_label": ip.PULSE_LABELS[pulse],
                "realtime": realtime_by_symbol[symbol],
                "as_of": dates_by_symbol[symbol],
                **charts_by_symbol[symbol],
            })

        style = ip.style_axis(metrics_by_symbol.get("sh000300"),
                              metrics_by_symbol.get("sh000852"),
                              metrics_by_symbol.get("sz399303"))
        risk_symbols = ip.DISPLAY_INDEXES + ip.STYLE_INDEXES
        risk_indices = []
        for symbol, ts_code, name in risk_symbols:
            metrics = metrics_by_symbol.get(symbol) or {}
            pulse = ip.classify_pulse(metrics)
            risk_indices.append({
                "symbol": symbol, "ts_code": ts_code, "name": name,
                "pulse": pulse, "pulse_label": ip.PULSE_LABELS[pulse],
                "as_of": dates_by_symbol.get(symbol) or None,
                "chg_5d": metrics.get("chg_5d"),
                "chg_20d": metrics.get("chg_20d"),
            })
        risk_dates = {item["as_of"] for item in risk_indices if item["as_of"]}
        requested_index_date = str(as_of or "")[:10]
        index_date_aligned = (
            not requested_index_date
            or risk_dates == {requested_index_date}
        )
        required_style_ready = all(
            metrics_by_symbol.get(symbol, {}).get("chg_5d") is not None
            and metrics_by_symbol.get(symbol, {}).get("chg_20d") is not None
            for symbol, _, _ in ip.STYLE_INDEXES
        )
        risk_ready = (
            required_style_ready
            and index_date_aligned
            and len(risk_dates) == 1
            and len(risk_indices) == len(ip.DISPLAY_INDEXES + ip.STYLE_INDEXES)
            and all(item["as_of"] for item in risk_indices)
        )
        levels = [_PULSE_TO_LEVEL.get(item["pulse"], "unknown")
                  for item in risk_indices]
        known = [lv for lv in levels if lv in _LEVEL_SEVERITY]
        level = (
            _LEVEL_SEVERITY[min(_LEVEL_SEVERITY.index(lv) for lv in known)]
            if risk_ready and known else "unknown"
        )
        as_of = min(risk_dates) if risk_dates else None
        return {"indices": cards, "risk_indices": risk_indices,
                "style": style, "level": level,
                "position_advice": position_advice(level), "as_of": as_of,
                "benchmark": metrics_by_symbol.get("sh000300") or {},
                "degraded_index": deg_index or not risk_ready,
                "degraded_quote": deg_quote or (not quotes and not as_of)}

    # ------------------------------------------------------------ 板块
    def _build_sectors(self, as_of: Optional[str]) -> Dict[str, Any]:
        stats, stats_failed = self._safe(lambda: self._rule_stats() or {}, {})
        enabled = list(stats.get("enabled") or [])
        weights = stats.get("weights") or None

        series_by_sector, degraded = self._safe(
            lambda: self._sector_series(end_date=as_of, limit=self._series_limit) or {}, {})
        if not enabled or not series_by_sector:
            evaluated = {"fired": [], "watch": []}
            deg_rules = degraded
        else:
            latest = max((str(s[-1].get("trade_date") or "") for s in series_by_sector.values() if s), default="")
            current_series = {key: seq for key, seq in series_by_sector.items()
                              if seq and str(seq[-1].get("trade_date") or "") == latest}
            evaluated, deg_rules = self._safe(
                lambda: self._turning_rules(current_series, weights=weights,
                                            enabled=enabled),
                {"fired": [], "watch": []})
            deg_rules = deg_rules or degraded

        latest_date = ""
        provisional = False
        for series in series_by_sector.values():
            if series:
                last = series[-1]
                latest_date = max(latest_date, str(last.get("trade_date") or ""))
                provisional = provisional or bool(last.get("provisional"))
        landscape = sector_landscape(series_by_sector, reference_date=as_of or datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat())
        status = ("data_error" if degraded else "no_data" if not series_by_sector else
                  "validation_error" if stats_failed else "unvalidated" if not enabled else
                  "active" if evaluated.get("fired") or evaluated.get("watch") else "no_trigger")
        return {
            "fired": evaluated.get("fired", []),
            "watch": evaluated.get("watch", []),
            "enabled": enabled,
            "rule_stats": stats.get("rules") or {},
            "as_of": latest_date or None,
            "provisional": provisional,
            "degraded": bool(deg_rules),
            "landscape": landscape, "status": status,
            "validation_as_of": stats.get("generated_at"),
            "coverage": {"total": len(landscape), "eligible": sum(r["eligible"] for r in landscape),
                         "stale": sum(r["stale"] for r in landscape),
                         "insufficient": sum(r["history_count"] < 20 for r in landscape)},
        }

    # ------------------------------------------------------------ 对外
    def payload(self, *, as_of: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
        key = as_of or ""
        now = time.time()
        with self._lock:
            cached = self._cache
            if (not force and cached["payload"] is not None and cached["key"] == key
                    and now - cached["ts"] < self._ttl):
                return cached["payload"]

        # Index and sector snapshots are independent reads. Fetch/build them in
        # parallel so after-close reviews do not pay both source latencies in
        # series; each builder already has its own explicit degraded status.
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="market-pulse") as pool:
            index_future = pool.submit(self._build_indices, as_of=as_of)
            sector_future = pool.submit(self._build_sectors, as_of)
            index_part = index_future.result()
            sector_part = sector_future.result()
        result = {
            "as_of": {"index": index_part["as_of"], "sector": sector_part["as_of"],
                      "provisional": sector_part["provisional"]},
            "indices": index_part["indices"],
            "risk_indices": index_part.get("risk_indices", []),
            "style": index_part["style"],
            "level": index_part["level"],
            "position_advice": index_part["position_advice"],
            "benchmark": index_part["benchmark"],
            "sectors": {
                "fired": sector_part["fired"],
                "watch": sector_part["watch"],
                "enabled": sector_part["enabled"],
                "rule_stats": sector_part["rule_stats"],
                "landscape": sector_part["landscape"], "status": sector_part["status"],
                "coverage": sector_part["coverage"], "validation_as_of": sector_part["validation_as_of"],
            },
            "degraded": {
                "index": index_part["degraded_index"],
                "index_quote": index_part["degraded_quote"],
                "sector": sector_part["degraded"],
            },
            "disclaimer": DISCLAIMER,
        }
        with self._lock:
            self._cache = {"ts": now, "key": key, "payload": result}
        return result
