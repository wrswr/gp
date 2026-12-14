"""Historical calendar effects for the market-cycle score.

Seasonality is reported only from completed calendar months and only when there
are enough prior-year observations. It is descriptive evidence, not a claim that
a particular month must rise or fall.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from statistics import mean, median
from typing import Any


_SYMBOLS = {
    "sh000001": "上证指数",
    "sh000300": "沪深300",
    "sh000852": "中证1000",
}
_LOOKBACK_BARS = 2600
_CACHE_TTL = 24 * 60 * 60
_lock = threading.Lock()
_cached_bars: tuple[float, dict[str, list[dict[str, Any]]]] | None = None


def _event_window(month: int) -> str:
    if month in (1, 2, 3, 4):
        season = "年报/一季报集中披露窗口"
    elif month in (7, 8):
        season = "半年报集中披露窗口"
    elif month == 10:
        season = "三季报集中披露窗口"
    else:
        season = "非主要定期报告集中披露窗口"
    return f"时点提示：{season}；个股预约披露日和业绩方向需查公司/交易所公告。加息、降息等只按央行正式公告核验，不按月份预设涨跌。"


def _load_history() -> dict[str, list[dict[str, Any]]]:
    global _cached_bars
    now = time.time()
    with _lock:
        if _cached_bars and now - _cached_bars[0] < _CACHE_TTL:
            return _cached_bars[1]

    from analysis.market_regime import fetch_index_daily, load_index_bars_from_db, persist_index_bars

    def load(symbol: str) -> tuple[str, list[dict[str, Any]]]:
        bars = fetch_index_daily(symbol, datalen=_LOOKBACK_BARS, timeout=10)
        if bars:
            persist_index_bars(symbol, bars)
        else:
            # Reuse the same persisted index history used by the market-regime
            # service when the live provider is temporarily unavailable.
            bars = load_index_bars_from_db(symbol, limit=_LOOKBACK_BARS)
        return symbol, bars

    with ThreadPoolExecutor(max_workers=len(_SYMBOLS)) as pool:
        rows = dict(pool.map(load, _SYMBOLS))
    with _lock:
        _cached_bars = (now, rows)
    return rows


def _monthly_returns(bars: list[dict[str, Any]], as_of: dt.date) -> dict[tuple[int, int], float]:
    grouped: dict[tuple[int, int], list[tuple[str, float]]] = {}
    for bar in bars or []:
        day_text = str(bar.get("day") or bar.get("date") or "")[:10]
        try:
            day = dt.date.fromisoformat(day_text)
            close = float(bar.get("close"))
        except (TypeError, ValueError):
            continue
        if day > as_of or close <= 0:
            continue
        grouped.setdefault((day.year, day.month), []).append((day_text, close))

    result = {}
    previous_month_close: float | None = None
    previous_month: tuple[int, int] | None = None
    for (year, month), values in sorted(grouped.items()):
        # Do not use a partial current month as a completed seasonal observation.
        if year == as_of.year and month == as_of.month:
            continue
        values.sort(key=lambda row: row[0])
        if len(values) < 10:
            previous_month_close = values[-1][1]
            previous_month = (year, month)
            continue
        # Use the prior completed trading month's close as the denominator.
        # Starting from the first close inside the month drops the first-session
        # overnight gap and biases event-heavy months (e.g. holiday reopenings).
        has_adjacent_prior_month = (
            previous_month is not None
            and (year * 12 + month) - (previous_month[0] * 12 + previous_month[1]) == 1
            and previous_month_close is not None
        )
        if has_adjacent_prior_month and previous_month_close > 0:
            result[(year, month)] = (values[-1][1] / previous_month_close - 1) * 100
        previous_month_close = values[-1][1]
        previous_month = (year, month)
    return result


def _month_profile(per_symbol: dict[str, dict[tuple[int, int], float]]) -> dict[str, Any]:
    by_month_year: dict[int, dict[int, list[float]]] = {month: {} for month in range(1, 13)}
    for symbol_returns in per_symbol.values():
        for (year, month), value in symbol_returns.items():
            by_month_year[month].setdefault(year, []).append(value)
    profile = []
    for month in range(1, 13):
        yearly_values = [mean(values) for _year, values in sorted(by_month_year[month].items()) if len(values) >= 2]
        if len(yearly_values) < 8:
            continue
        avg_return = mean(yearly_values)
        up_rate = sum(value > 0 for value in yearly_values) / len(yearly_values) * 100
        score = max(35.0, min(65.0, 50 + avg_return * 3 + (up_rate - 50) * 0.15))
        label = "偏强" if score >= 53 else "偏弱" if score <= 47 else "中性"
        profile.append({"month": month, "sample_years": len(yearly_values),
                        "avg_return_pct": round(avg_return, 2), "up_rate_pct": round(up_rate, 1),
                        "score": round(score, 1), "label": label})

    ranges = []
    for direction in ("偏强", "偏弱"):
        selected = [row["month"] for row in profile if row["label"] == direction]
        run = []
        for month in selected:
            if run and month != run[-1] + 1:
                ranges.append(f"{run[0]}–{run[-1]}月{direction}" if len(run) > 1 else f"{run[0]}月{direction}")
                run = []
            run.append(month)
        if run:
            ranges.append(f"{run[0]}–{run[-1]}月{direction}" if len(run) > 1 else f"{run[0]}月{direction}")
    return {"months": profile, "historical_windows": ranges}


def _historical_index_regime(bars_by_symbol, cutoff, *, require_observations=False):
    from analysis.market_regime import classify_index_level, merge_regime_levels, trailing_changes
    from data_store.official_calendar import calendar_rows

    schedule, _ = calendar_rows((cutoff - dt.timedelta(days=60)).isoformat(), cutoff.isoformat())
    expected = [dt.date.fromisoformat(day) for day, opened in schedule if opened]
    expected_day = expected[-1] if expected else None
    latest_by_index = {}
    levels = {}
    evidence_ids = set()
    sources = set()
    for symbol, rows in bars_by_symbol.items():
        closes = {}
        observations = {}
        for bar in rows:
            try:
                day = dt.date.fromisoformat(str(bar.get("day") or "")[:10])
                close = float(bar.get("close"))
            except (TypeError, ValueError):
                continue
            if day <= cutoff and close > 0:
                if require_observations and (bar.get("source_conflict") or not bar.get("source")
                                             or not bar.get("payload_hash")):
                    continue
                closes[day] = close
                observations[day] = bar
        if not closes:
            continue
        label = _SYMBOLS.get(symbol, symbol)
        latest = max(closes)
        latest_by_index[label] = latest.isoformat()
        required_sessions = expected[-21:]
        if len(required_sessions) != 21 or not all(day in closes for day in required_sessions):
            continue
        ordered = [closes[day] for day in required_sessions]
        level = classify_index_level(trailing_changes(ordered, horizons=(5, 20)))
        if level != "unknown":
            levels[label] = level
            if require_observations:
                for day in required_sessions:
                    evidence_ids.add(observations[day]["payload_hash"])
                    sources.add(observations[day]["source"])
    actual = max(latest_by_index.values(), default=None)
    ready = len(levels) >= 2
    return {
        "level": merge_regime_levels(levels.values()) if ready else "unknown",
        "levels": levels,
        "as_of": expected_day.isoformat() if ready else actual,
        "expected_as_of": expected_day.isoformat() if expected_day else None,
        "latest_by_index": latest_by_index,
        "status": "available" if ready else "insufficient_current_indices",
        **({"evidence_ids": sorted(evidence_ids), "sources": sorted(sources)} if require_observations else {}),
    }


def read_local_index_regime(as_of: str) -> dict[str, Any]:
    from analysis.market_regime import load_index_bars_from_observations

    cutoff = dt.date.fromisoformat(as_of)
    bars = {
        symbol: load_index_bars_from_observations(symbol, limit=42, as_of=as_of)
        for symbol in _SYMBOLS
    }
    return _historical_index_regime(bars, cutoff, require_observations=True)


def market_calendar_context(as_of: str | None = None) -> dict[str, Any]:
    """Return historical same-month market statistics, using only data <= as_of."""
    try:
        cutoff = dt.date.fromisoformat(str(as_of)[:10]) if as_of else dt.date.today()
    except ValueError:
        raise ValueError("Invalid historical review cutoff") from None

    historical_regime = None
    regime_bars_by_symbol = None
    try:
        if as_of:
            from analysis.market_regime import (
                load_index_bars_from_db,
                load_index_bars_from_observations,
            )

            # Keep the long history used for monthly seasonality separate from
            # the source-labelled recent bars used to classify the requested
            # review date. The legacy market_daily table can lag the immutable
            # index observations and must not hide a newer completed session.
            bars_by_symbol = {
                symbol: load_index_bars_from_db(
                    symbol, limit=_LOOKBACK_BARS, as_of=cutoff.isoformat()
                )
                for symbol in _SYMBOLS
            }
            regime_bars_by_symbol = {}
            for symbol in _SYMBOLS:
                try:
                    recent = load_index_bars_from_observations(
                        symbol, limit=160, as_of=cutoff.isoformat(),
                    )
                except Exception:  # noqa: BLE001 — legacy fallback remains explicit
                    recent = []
                if not recent:
                    recent = load_index_bars_from_db(
                        symbol, limit=160, as_of=cutoff.isoformat()
                    )
                regime_bars_by_symbol[symbol] = recent
        else:
            bars_by_symbol = _load_history()
    except Exception as exc:  # noqa: BLE001 - missing calendar data must be explicit
        return {
            "available": False, "month": cutoff.month, "as_of": cutoff.isoformat(),
            "sample_years": 0, "score": None, "summary": f"历史月份数据暂不可用（{type(exc).__name__}）。",
            "evidence": [], "missing": ["多年度指数月度行情"], "event_window": _event_window(cutoff.month),
            "return_method": "月末收盘相对上一个交易月末收盘；当前未完成月份不入样本。",
            "historical_regime": historical_regime,
        }

    per_symbol = {
        symbol: _monthly_returns(bars, cutoff)
        for symbol, bars in bars_by_symbol.items()
    }
    annual_profile = _month_profile(per_symbol)
    historical_windows = annual_profile["historical_windows"]
    if as_of:
        historical_regime = _historical_index_regime(
            regime_bars_by_symbol or bars_by_symbol, cutoff
        )
    yearly_returns: dict[int, list[float]] = {}
    for symbol_returns in per_symbol.values():
        for (year, month), value in symbol_returns.items():
            if month != cutoff.month:
                continue
            yearly_returns.setdefault(year, []).append(value)

    # A year counts only with at least two indices, reducing single-index noise.
    values = [mean(returns) for year, returns in sorted(yearly_returns.items())
              if len(returns) >= 2]
    sample_years = len(values)
    if sample_years < 8:
        return {
            "available": False, "month": cutoff.month, "as_of": cutoff.isoformat(),
            "sample_years": sample_years, "score": None,
            "summary": f"{cutoff.month}月历史季节性样本仅 {sample_years} 年，至少需要8年才纳入评分。",
            "evidence": [], "missing": ["至少8年同月指数样本"], "event_window": _event_window(cutoff.month),
            "return_method": "月末收盘相对上一个交易月末收盘；当前未完成月份不入样本。",
            "historical_regime": historical_regime,
            "monthly_profile": annual_profile["months"],
            "historical_windows": historical_windows,
        }

    avg_return = mean(values)
    up_rate = sum(value > 0 for value in values) / sample_years * 100
    # Keep the adjustment modest: seasonal evidence may move the cycle subscore
    # only within 35–65, regardless of a small sample's extreme historical month.
    seasonal_score = max(35.0, min(65.0, 50 + avg_return * 3 + (up_rate - 50) * 0.15))
    direction = "偏强" if seasonal_score >= 53 else "偏弱" if seasonal_score <= 47 else "接近中性"
    evidence = [
        f"{cutoff.month}月同月历史：{sample_years}年样本，上涨占比 {up_rate:.0f}%",
        f"同月指数平均涨跌 {avg_return:+.2f}%（上证、沪深300、中证1000可用指数等权）",
    ]
    annual_text = "；往年窗口：" + "、".join(historical_windows) if historical_windows else "；跨年月份窗口样本仍不足"
    return {
        "available": True, "month": cutoff.month, "as_of": cutoff.isoformat(),
        "sample_years": sample_years, "avg_return_pct": round(avg_return, 2),
        "up_rate_pct": round(up_rate, 1), "score": round(seasonal_score, 1),
        "label": direction,
        "summary": f"{cutoff.month}月季节性{direction}：{sample_years}年样本，上涨占比 {up_rate:.0f}%，同月平均 {avg_return:+.2f}%{annual_text}。",
        "evidence": evidence, "missing": [], "event_window": _event_window(cutoff.month),
        "return_method": "月末收盘相对上一个交易月末收盘；当前未完成月份不入样本。",
        "historical_regime": historical_regime,
        "monthly_profile": annual_profile["months"],
        "historical_windows": historical_windows,
    }
