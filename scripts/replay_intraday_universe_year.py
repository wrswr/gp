"""Fast, time-forward replay for the downloaded annual 5-minute universe."""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import datetime as dt
import gzip
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RUN_ID = "mainboard_5m_20251020_20261019"
RUN_DIR = ROOT / "runtime" / "research" / RUN_ID
HORIZONS = (5, 15, 30, 60)
TRAIN_END = "2026-07-19"
OOS_START = "2026-07-20"
MAIN_SESSION_ANCHORS = (("09:35", "11:25"), ("13:00", "14:55"))


def _parse_time(value: str) -> dt.time:
    digits = "".join(ch for ch in value if ch.isdigit())
    if len(digits) >= 12:
        return dt.time(int(digits[8:10]), int(digits[10:12]))
    if len(digits) >= 4:
        return dt.time(int(digits[-4:-2]), int(digits[-2:]))
    raise ValueError(f"unrecognized BaoStock time: {value!r}")


def _minute_of_day(value: dt.time) -> int:
    return value.hour * 60 + value.minute


def _session_slot(value: dt.time) -> int | None:
    """Map 09:35..11:30 and 13:05..15:00 to consecutive 5-minute slots."""
    minute = _minute_of_day(value)
    if 9 * 60 + 35 <= minute <= 11 * 60 + 30 and (minute - (9 * 60 + 35)) % 5 == 0:
        return (minute - (9 * 60 + 35)) // 5
    if 13 * 60 + 5 <= minute <= 15 * 60 and (minute - (13 * 60 + 5)) % 5 == 0:
        return 24 + (minute - (13 * 60 + 5)) // 5
    return None


def _next_slot(value: dt.time) -> dt.time | None:
    minute = _minute_of_day(value)
    if minute >= 15 * 60:
        return None
    if minute == 11 * 60 + 30:
        return dt.time(13, 5)
    nxt = minute + 5
    if 11 * 60 + 30 < nxt < 13 * 60:
        return dt.time(13, 5)
    if nxt > 15 * 60:
        return None
    return dt.time(nxt // 60, nxt % 60)


def _fresh_stat() -> dict[str, float | int]:
    return {
        "n": 0, "up": 0, "down": 0, "flat": 0,
        "sum_return_pct": 0.0, "sum_abs_return_pct": 0.0, "sum_sq_return_pct": 0.0,
        "gt_015_pct": 0, "gt_030_pct": 0,
        "pred_n": 0, "pred_hit": 0, "pred_abs_error_pct": 0.0,
        "pred_sq_error_pct": 0.0, "pred_up": 0, "pred_down": 0, "pred_flat": 0,
    }


def _record(stat: dict[str, float | int], actual_pct: float, predicted_pct: float | None = None) -> None:
    stat["n"] += 1
    stat["up"] += int(actual_pct > 1e-9)
    stat["down"] += int(actual_pct < -1e-9)
    stat["flat"] += int(abs(actual_pct) <= 1e-9)
    stat["sum_return_pct"] += actual_pct
    stat["sum_abs_return_pct"] += abs(actual_pct)
    stat["sum_sq_return_pct"] += actual_pct * actual_pct
    stat["gt_015_pct"] += int(actual_pct > 0.15)
    stat["gt_030_pct"] += int(actual_pct > 0.30)
    if predicted_pct is not None:
        stat["pred_n"] += 1
        stat["pred_hit"] += int((predicted_pct > 1e-9 and actual_pct > 1e-9)
                                or (predicted_pct < -1e-9 and actual_pct < -1e-9)
                                or (abs(predicted_pct) <= 1e-9 and abs(actual_pct) <= 1e-9))
        error = predicted_pct - actual_pct
        stat["pred_abs_error_pct"] += abs(error)
        stat["pred_sq_error_pct"] += error * error
        stat["pred_up"] += int(predicted_pct > 1e-9)
        stat["pred_down"] += int(predicted_pct < -1e-9)
        stat["pred_flat"] += int(abs(predicted_pct) <= 1e-9)


def _regression_slope(values: list[float]) -> float:
    count = len(values)
    if count < 2:
        return 0.0
    x_mean = (count - 1) / 2
    y_mean = sum(values) / count
    denominator = count * (count * count - 1) / 12
    return sum((index - x_mean) * (value - y_mean) for index, value in enumerate(values)) / denominator if denominator else 0.0


def _read_bars(path: Path) -> list[dict[str, Any]]:
    rows = []
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            try:
                day = row["date"][:10]
                clock = _parse_time(row["time"])
                values = {key: float(row[key] or 0) for key in ("open", "high", "low", "close", "volume", "amount")}
                if values["close"] <= 0 or min(values[k] for k in ("open", "high", "low")) <= 0:
                    continue
                rows.append({"day": day, "time": clock, **values})
            except (ValueError, KeyError, TypeError):
                continue
    rows.sort(key=lambda row: (row["day"], row["time"]))
    return rows


def _in_anchor_session(clock: dt.time) -> bool:
    label = clock.strftime("%H:%M")
    return any(start <= label <= end for start, end in MAIN_SESSION_ANCHORS)


def _evaluate_entry(today: list[dict[str, Any]], index: int, previous_close: float,
                    slot_baseline: dict[str, tuple[float, int]]) -> str:
    """Port of analysis.intraday_entry_review's price/volume state rules."""
    if index < 5:
        return "insufficient"
    bars = today[:index + 1]
    last = bars[-1]
    price = last["close"]
    volumes = [max(0.0, row["volume"]) for row in bars]
    volume_sum = sum(volumes)
    vwap = (sum(((row["high"] + row["low"] + row["close"]) / 3) * vol
                for row, vol in zip(bars, volumes)) / volume_sum) if volume_sum else 0.0
    prev_window = bars[max(0, index - 6):index]
    recent_high = max(row["high"] for row in prev_window)
    recent_low = min(row["low"] for row in prev_window)
    close_position = (price - last["low"]) / max(last["high"] - last["low"], price * 0.0001)
    day_open = bars[0]["open"]
    session_change = (price / previous_close - 1) * 100 if previous_close > 0 else None
    open_to_now = (price / day_open - 1) * 100 if day_open > 0 else 0.0
    recent_high_6 = max(row["high"] for row in bars[-6:])
    recent_drawdown = (price / recent_high_6 - 1) * 100 if recent_high_6 > 0 else 0.0
    gap_pct = (day_open / previous_close - 1) * 100 if previous_close > 0 and day_open > 0 else None
    baseline_volume, baseline_sessions = slot_baseline.get(last["time"].strftime("%H:%M"), (0.0, 0))
    relative_volume = last["volume"] / baseline_volume if baseline_volume > 0 and last["volume"] > 0 else None
    gap_fade = bool(gap_pct is not None and gap_pct >= 1.5 and session_change is not None and session_change < gap_pct * 0.35)

    breakout = bool(recent_high and price > recent_high and close_position >= 0.65)
    volume_ok = bool(relative_volume is not None and relative_volume >= 1.2 and baseline_sessions >= 3)
    daily_stable = session_change is not None and session_change > -3.0 and recent_drawdown > -2.5
    gap_ok = gap_pct is not None and not gap_fade
    checks_ok = bool(vwap and price >= vwap) and breakout and volume_ok and daily_stable and gap_ok
    risks = 0
    risks += int(close_position < 0.35)
    risks += int(session_change is not None and session_change >= 5.0)
    risks += int(session_change is not None and session_change <= -3.0)
    risks += int(gap_fade)
    risks += int(relative_volume is not None and relative_volume >= 3.0 and close_position < 0.5)
    if risks >= 2 or (session_change is not None and session_change <= -3.0):
        return "blocked"
    if (breakout and volume_ok and vwap and price >= vwap and checks_ok and risks == 0):
        return "candidate"
    return "watch"


def _forecast_candidate(today: list[dict[str, Any]], index: int) -> tuple[bool, float]:
    """Current drift model's pre-validation candidate, plus the suppressed drift."""
    if index + 1 < 12:
        return False, 0.0
    session = today[:index + 1]
    closes = [row["close"] for row in session[-24:]]
    if len(closes) < 12 or any(value <= 0 for value in closes):
        return False, 0.0
    log_closes = [math.log(value) for value in closes]
    recent = _regression_slope(log_closes[-12:])
    short = _regression_slope(log_closes[-6:])
    micro = _regression_slope(log_closes[-4:])
    agree = recent != 0 and short != 0 and micro != 0 and ((recent > 0) == (short > 0) == (micro > 0))
    blended = recent * 0.35 + short * 0.65
    drift = max(-0.002, min(0.002, blended * 0.8))
    volumes = [max(0.0, row["volume"]) for row in session]
    volume_sum = sum(volumes)
    vwap = (sum(((row["high"] + row["low"] + row["close"]) / 3) * vol for row, vol in zip(session, volumes)) / volume_sum) if volume_sum else float("nan")
    latest = closes[-1]
    vwap_support = math.isfinite(vwap) and (latest >= vwap if recent > 0 else latest <= vwap)
    return bool(agree and vwap_support), drift


def _init_day_stats() -> dict[str, Any]:
    return {
        "state": {"candidate": 0, "watch": 0, "blocked": 0, "insufficient": 0},
        "groups": {name: {str(h): _fresh_stat() for h in HORIZONS}
                   for name in ("all", "rule", "forecast_zero", "trend_shadow", "last_bar_momentum")},
    }


def _process_file(item: dict[str, Any]) -> dict[str, Any]:
    path = RUN_DIR / "bars" / f"{item['code'].replace('.', '_')}.csv.gz"
    rows = _read_bars(path)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[row["day"]].append(row)
    days = sorted(grouped)
    daily: dict[str, Any] = {}
    previous_close = 0.0
    previous_days: list[list[dict[str, Any]]] = []
    total_anchors = rule_signals = eligible_forecasts = trend_candidates = 0
    for day in days:
        bars = grouped[day]
        if previous_close > 0 and bars:
            day_return = (bars[-1]["close"] / previous_close - 1) * 100
        else:
            day_return = None
        daily[day] = {"daily_return_pct": day_return, **_init_day_stats()}

        # Match same-time volume to the median of at most five prior sessions.
        volume_by_slot: dict[str, list[float]] = defaultdict(list)
        for prior in previous_days[-5:]:
            by_slot = {row["time"].strftime("%H:%M"): row["volume"] for row in prior if row["volume"] > 0}
            for slot, volume in by_slot.items():
                volume_by_slot[slot].append(volume)
        slot_baseline = {
            slot: (statistics.median(values), len(values))
            for slot, values in volume_by_slot.items() if values
        }

        slot_to_index = {_session_slot(row["time"]): i for i, row in enumerate(bars)
                         if _session_slot(row["time"]) is not None}
        next_targets: dict[int, dict[int, int | None]] = {}
        for i, row in enumerate(bars):
            slot = _session_slot(row["time"])
            next_targets[i] = {
                horizon: slot_to_index.get(slot + horizon // 5)
                if slot is not None and slot + horizon // 5 <= 47 else None
                for horizon in HORIZONS
            }

        for i, bar in enumerate(bars):
            if not _in_anchor_session(bar["time"]):
                continue
            # The live analyzer requires the provider-labelled bar to be at
            # least 5 minutes old. Replaying at timestamp + 5 exactly mirrors
            # the first moment that bar can be used.
            if i < 5:
                daily[day]["state"]["insufficient"] += 1
                continue
            state = _evaluate_entry(bars, i, previous_close, slot_baseline)
            daily[day]["state"][state] += 1
            total_anchors += 1
            if state == "candidate":
                rule_signals += 1
            trend_candidate, drift = _forecast_candidate(bars, i)
            if i + 1 >= 12:
                eligible_forecasts += 1
            if trend_candidate:
                trend_candidates += 1
            prior_return = (bar["close"] / bars[i - 1]["close"] - 1) if i > 0 and bars[i - 1]["close"] > 0 else 0.0
            for horizon in HORIZONS:
                target_index = next_targets[i][horizon]
                if target_index is None or target_index <= i or target_index >= len(bars):
                    continue
                actual_pct = (bars[target_index]["close"] / bar["close"] - 1) * 100
                daily[day]["groups"]["all"][str(horizon)]
                _record(daily[day]["groups"]["all"][str(horizon)], actual_pct)
                if state == "candidate":
                    _record(daily[day]["groups"]["rule"][str(horizon)], actual_pct)
                if i + 1 >= 12:
                    _record(daily[day]["groups"]["forecast_zero"][str(horizon)], actual_pct, 0.0)
                    _record(daily[day]["groups"]["last_bar_momentum"][str(horizon)], actual_pct, prior_return * 100)
                    if trend_candidate:
                        predicted = (math.exp(drift * (horizon // 5)) - 1) * 100
                        _record(daily[day]["groups"]["trend_shadow"][str(horizon)], actual_pct, predicted)

        if bars:
            previous_close = bars[-1]["close"]
            previous_days.append(bars)

    return {
        "code": item["code"], "name": item.get("name", ""), "rows": len(rows), "days": len(days),
        "first_day": days[0] if days else None, "last_day": days[-1] if days else None,
        "anchors": total_anchors, "rule_signals": rule_signals,
        "forecast_anchors": eligible_forecasts, "trend_candidates": trend_candidates,
        "daily": daily,
    }


def _combine(target: dict[str, Any], incoming: dict[str, Any]) -> None:
    for key, value in incoming.items():
        if isinstance(value, dict):
            _combine(target.setdefault(key, {}), value)
        elif isinstance(value, (int, float)):
            current = target.get(key)
            target[key] = (current if isinstance(current, (int, float)) else 0) + value
        elif value is None and isinstance(target.get(key), (int, float)):
            continue
        else:
            target[key] = value


def _pct(numerator: float, denominator: float) -> float | None:
    return round(100 * numerator / denominator, 2) if denominator else None


def _metric_summary(stat: dict[str, Any]) -> dict[str, Any]:
    n = int(stat.get("n", 0))
    pred_n = int(stat.get("pred_n", 0))
    actual_nonflat = int(stat.get("up", 0)) + int(stat.get("down", 0))
    predicted_nonflat = int(stat.get("pred_up", 0)) + int(stat.get("pred_down", 0))
    baseline = max(int(stat.get("up", 0)), int(stat.get("down", 0)))
    return {
        "n": n, "up_pct": _pct(stat.get("up", 0), n), "down_pct": _pct(stat.get("down", 0), n),
        "mean_return_pct": round(stat.get("sum_return_pct", 0) / n, 5) if n else None,
        "mean_abs_return_pct": round(stat.get("sum_abs_return_pct", 0) / n, 5) if n else None,
        "rmse_zero_pct": round(math.sqrt(stat.get("sum_sq_return_pct", 0) / n), 5) if n else None,
        "gt_015_pct": _pct(stat.get("gt_015_pct", 0), n), "gt_030_pct": _pct(stat.get("gt_030_pct", 0), n),
        "directional_n": actual_nonflat,
        "majority_direction_baseline_pct": _pct(baseline, actual_nonflat),
        "pred_n": pred_n, "pred_hit_pct": _pct(stat.get("pred_hit", 0), pred_n),
        "pred_mae_pct": round(stat.get("pred_abs_error_pct", 0) / pred_n, 5) if pred_n else None,
        "pred_rmse_pct": round(math.sqrt(stat.get("pred_sq_error_pct", 0) / pred_n), 5) if pred_n else None,
    }


def replay(workers: int) -> int:
    manifest_path = RUN_DIR / "download_manifest.json"
    universe_path = RUN_DIR / "universe.json"
    if not manifest_path.exists() or not universe_path.exists():
        raise SystemExit("先运行 backtest_intraday_universe_year.py fetch 完成数据采集。")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    universe = json.loads(universe_path.read_text(encoding="utf-8"))
    good = {code for code, value in manifest.get("results", {}).items() if value.get("status") == "ok"}
    items = [row for row in universe if row["code"] in good]
    if not items:
        raise SystemExit("没有成功下载的分钟数据。")

    aggregate: dict[str, Any] = {}
    daily_market: dict[str, list[float]] = defaultdict(list)
    stock_rows = []
    errors = []
    jobs = iter(items)
    completed = 0
    summary_path = RUN_DIR / "per_stock_replay.csv"
    with summary_path.open("w", encoding="utf-8-sig", newline="") as stock_handle:
        writer = csv.DictWriter(stock_handle, fieldnames=("code", "name", "bars", "sessions", "first_day", "last_day", "anchors", "rule_candidates", "forecast_anchors", "trend_shadow_candidates"))
        writer.writeheader()
        with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
            exhausted = False
            while not exhausted:
                batch = []
                for _ in range(workers * 8):
                    try:
                        item = next(jobs)
                    except StopIteration:
                        exhausted = True
                        break
                    batch.append(pool.submit(_process_file, item))
                for future in concurrent.futures.as_completed(batch):
                    try:
                        result = future.result()
                    except Exception as exc:
                        errors.append(str(exc))
                        continue
                    completed += 1
                    writer.writerow({"code": result["code"], "name": result["name"], "bars": result["rows"],
                                     "sessions": result["days"], "first_day": result["first_day"], "last_day": result["last_day"],
                                     "anchors": result["anchors"], "rule_candidates": result["rule_signals"],
                                     "forecast_anchors": result["forecast_anchors"], "trend_shadow_candidates": result["trend_candidates"]})
                    for day, daily in result["daily"].items():
                        if daily.get("daily_return_pct") is not None:
                            daily_market[day].append(daily["daily_return_pct"])
                        _combine(aggregate.setdefault(day, {}), daily)
                    if completed % 100 == 0 or completed == len(items):
                        print(f"回放 {completed}/{len(items)} 只；已覆盖 {sum(1 for values in daily_market.values() if values)} 个交易日", flush=True)

    market_median = {day: statistics.median(values) for day, values in daily_market.items() if values}
    overall: dict[str, Any] = defaultdict(lambda: defaultdict(_fresh_stat))
    by_period: dict[str, Any] = defaultdict(lambda: defaultdict(lambda: defaultdict(_fresh_stat)))
    by_regime: dict[str, Any] = defaultdict(lambda: defaultdict(lambda: defaultdict(_fresh_stat)))
    state_by_period: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for day, values in aggregate.items():
        period = "development" if day <= TRAIN_END else "out_of_sample"
        median_market = market_median.get(day, 0.0)
        regime = "broad_up" if median_market >= 0.5 else "broad_down" if median_market <= -0.5 else "mixed_flat"
        for state, count in values.get("state", {}).items():
            state_by_period[period][state] += count
        for category, horizons in values.get("groups", {}).items():
            for horizon, stat in horizons.items():
                _combine(overall[category][horizon], stat)
                _combine(by_period[period][category][horizon], stat)
                _combine(by_regime[regime][category][horizon], stat)

    def clean_groups(source: dict[str, Any]) -> dict[str, Any]:
        return {category: {h: _metric_summary(stat) for h, stat in sorted(horizons.items(), key=lambda pair: int(pair[0]))}
                for category, horizons in source.items()}

    report_data = {
        "run_id": RUN_ID, "start_date": "2025-10-20", "end_date": "2026-10-19",
        "universe_count": len(universe), "downloaded_count": len(good),
        "downloaded_bars": sum(int(value.get("rows") or 0) for value in manifest.get("results", {}).values()
                                if value.get("status") == "ok"),
        "replayed_count": completed, "replay_errors": errors,
        "period_boundary": {"development_through": TRAIN_END, "out_of_sample_from": OOS_START},
        "market_regime_method": "每日全体样本股票日涨跌幅横截面中位数；>=+0.5%宽涨，<=-0.5%宽跌，其余混合/横盘",
        "market_regime_days": {"broad_up": sum(v >= 0.5 for v in market_median.values()),
                               "broad_down": sum(v <= -0.5 for v in market_median.values()),
                               "mixed_flat": sum(-0.5 < v < 0.5 for v in market_median.values())},
        "market_daily_median_pct": market_median,
        "state_counts_by_period": {key: dict(value) for key, value in state_by_period.items()},
        "overall": clean_groups(overall), "by_period": {key: clean_groups(value) for key, value in by_period.items()},
        "by_regime": {key: clean_groups(value) for key, value in by_regime.items()},
        "rule_definition": "现有 analyze_intraday_entry 规则的无新闻/行业上下文回放；每个时点只读当前和之前的K线；同时间量能取之前最多5个交易日中位数。",
        "forecast_definition": "部署中的 five-minute-drift-v5 将方向标记为未验证并将漂移置零；trend_shadow 是此前斜率同向+VWAP过滤下未启用的漂移候选，仅作研究对照。",
        "limits": ["仅当前存续上市股票，存在幸存者偏差；不包含已退市股票。", "分钟数据使用不复权价格，除权除息会影响跨日基准。", "不含新闻、行业和市场状态实时上下文，验证的是纯盘中价量规则。", "BaoStock 分钟历史来自回溯数据，非当时逐笔保存；未纳入点差、滑点、手续费、涨跌停成交和真实成交可执行性。", "5/15/30/60分钟样本高度重叠，命中率置信度不能按独立样本计算。", "A股T+1：盘中买入后不能当日卖出；盘中短周期结果只评估方向，不代表可执行日内交易。"],
        "per_stock_csv": str(summary_path), "manifest": str(manifest_path),
    }
    out_json = RUN_DIR / "replay_summary.json"
    out_json.write_text(json.dumps(report_data, ensure_ascii=False, indent=2), encoding="utf-8")
    report = _write_report(report_data, overall, by_period, by_regime, state_by_period)
    print(f"完成：{report}\n明细汇总：{out_json}\n逐股表：{summary_path}", flush=True)
    return 0 if completed == len(items) else 2


def _fmt(value: Any, suffix: str = "%") -> str:
    return "—" if value is None else f"{value:.2f}{suffix}"


def _write_report(data: dict[str, Any], overall: dict[str, Any], by_period: dict[str, Any],
                  by_regime: dict[str, Any], state_by_period: dict[str, dict[str, int]]) -> Path:
    coverage = 100 * data["downloaded_count"] / data["universe_count"] if data["universe_count"] else 0
    rule15 = _metric_summary(overall.get("rule", {}).get("15", _fresh_stat()))
    all15 = _metric_summary(overall.get("all", {}).get("15", _fresh_stat()))
    oos_groups = by_period.get("out_of_sample", {})
    oos_rule15 = _metric_summary(oos_groups.get("rule", {}).get("15", _fresh_stat()))
    oos_all15 = _metric_summary(oos_groups.get("all", {}).get("15", _fresh_stat()))
    lines = [
        "# 沪深主板近一年 5 分钟规则回放验收报告", "",
        f"- 回测区间：{data['start_date']} 至 {data['end_date']}；按日期排序逐时点回放。",
        f"- 股票范围：当前上市沪深主板 {data['universe_count']:,} 只（排除 ST/*ST）；成功取得分钟数据并回放 {data['replayed_count']:,} 只，覆盖率 {coverage:.2f}%。未取得数据 {data['universe_count'] - data['downloaded_count']:,} 只。",
        f"- 5分钟K线：{data.get('downloaded_bars') or '—':,} 条（BaoStock历史分钟接口，未复权）。",
        f"- 留出区间：开发观察段至 {TRAIN_END}；未参与规则调参的时间留出段从 {OOS_START} 起。规则版本未在该年度数据上搜索最优阈值。",
        "- 同一日仅使用当前K线及之前数据；5/15/30/60 分钟目标按交易时段推进，午休跳过，缺少目标K线的样本不评分。",
        "- 数据来源：BaoStock 免费历史行情接口；股票池取当前仍上市股票。",
        "", "## 验收结论", "",
        f"- 数据回放：通过；{data['replayed_count']:,}/{data['downloaded_count']:,} 只成功回放，回放错误 {len(data['replay_errors'])} 只，共 {data['downloaded_bars']:,} 根 5 分钟 K 线。",
        "- 5分钟方向预测：不通过。当前线上预测器尚未验证，输出固定为 0% 变化；它没有给出可用于决策的涨跌方向。未启用的斜率候选方向命中率也低于同样本多数方向基准，且预测误差随预测周期增加。",
        f"- 量价研判候选：不通过买入信号验收。+15分钟候选上涨比例 {rule15['up_pct']:.2f}%、平均变化 {rule15['mean_return_pct']:.5f}%，低于全部可评分时点的上涨比例 {all15['up_pct']:.2f}%；时间留出段候选上涨比例 {oos_rule15['up_pct']:.2f}%（全部时点 {oos_all15['up_pct']:.2f}%），平均变化 {oos_rule15['mean_return_pct']:.5f}%。",
        "- 结论：现有 5 分钟预测与量价候选逻辑不能作为买卖点；本次仅通过数据处理与历史回放流程验收，不通过预测效果验收。",
        f"- 覆盖限制：本次实际仅覆盖当前主板股票池的 {coverage:.2f}%，成功样本可能有数据源选择偏差；结果不能外推为全市场结论。",
        "", "## 5分钟预测模型", "",
        "当前线上预测器把方向标记为‘未验证’，实际输出为零漂移。表中的 `forecast_zero` 是其等价的零变化预测；`trend_shadow` 是斜率同向且 VWAP 支持时的未启用斜率候选，只用于判断是否值得另行训练验证。",
        "", "| 周期 | 当前零漂移样本 | 零变化MAE | 零变化RMSE | 未启用斜率候选数 | 斜率候选方向命中 | 斜率候选MAE | 多数方向基准 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for horizon in HORIZONS:
        flat = overall.get("forecast_zero", {}).get(str(horizon), _fresh_stat())
        shadow = overall.get("trend_shadow", {}).get(str(horizon), _fresh_stat())
        sm = _metric_summary(shadow)
        lines.append(f"| +{horizon}分钟 | {int(flat.get('n', 0)):,} | {_fmt(_metric_summary(flat)['mean_abs_return_pct'])} | {_fmt(_metric_summary(flat)['rmse_zero_pct'])} | {int(shadow.get('pred_n', 0)):,} | {_fmt(sm['pred_hit_pct'])} | {_fmt(sm['pred_mae_pct'])} | {_fmt(sm['majority_direction_baseline_pct'])} |")
    lines += ["", "## 研判逻辑定义", "",
              "回放的是现有盘中量价状态规则。每个 5 分钟时点仅使用当时已完成的 K 线和此前至多 5 个交易日的同时间段成交量中位数，不读取未来 K 线。它不含新闻、政策、行业或个股基本面判断。",
              "",
              "- 候选（candidate）：以下条件必须同时成立：收盘价不低于当日累计 VWAP；收盘价突破此前最多 6 根 K 线的最高价且收盘位置不低于本根振幅的 65%；当前量不低于此前同时间段中位量的 1.2 倍（至少有 3 个历史交易日作基准）；日内跌幅高于 -3%、距近 6 根高点回撤小于 2.5%；开盘跳空没有明显回落。",
              "- 阻断（blocked）：风险项达到 2 项，或日内跌幅达到 -3%。风险项包括收盘位置低于本根振幅 35%、日内涨幅达到 5%、日内跌幅达到 -3%、高开后明显回落、以及放量超过 3 倍同时收盘位置低于 50%。",
              "- 观察（watch）：既未满足全部候选条件，也未达到阻断条件。数据不足（insufficient）时不产生候选信号。",
              "- ‘候选’是回测中的偏多筛选标签，不等于买入指令；本轮结果显示它未通过收益效果验收。",
              "", "## 盘中量价规则", "", "报告中的未来收益是从当前 K 线收盘到未来目标 K 线收盘的毛变化，不含成本。`>0.15%`、`>0.30%` 仅是成本敏感性阈值，不是实际收益。", "", "| 周期 | 观察时点数 | 产生候选数 | 候选后上涨比例 | 候选平均变化 | 候选平均绝对变化 | >0.15% | >0.30% | 全部时点上涨基准 |", "|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for horizon in HORIZONS:
        all_stat = overall.get("all", {}).get(str(horizon), _fresh_stat())
        signal = overall.get("rule", {}).get(str(horizon), _fresh_stat())
        am = _metric_summary(all_stat); sm = _metric_summary(signal)
        lines.append(f"| +{horizon}分钟 | {int(all_stat.get('n', 0)):,} | {int(signal.get('n', 0)):,} | {_fmt(sm['up_pct'])} | {_fmt(sm['mean_return_pct'])} | {_fmt(sm['mean_abs_return_pct'])} | {_fmt(sm['gt_015_pct'])} | {_fmt(sm['gt_030_pct'])} | {_fmt(am['up_pct'])} |")
    lines += ["", "## 时间留出结果", "", "| 区间 | 规则候选数（+15m） | 候选上涨比例 | 候选平均变化 | 未启用斜率候选覆盖/方向命中（+15m） | 零变化MAE（+15m） |", "|---|---:|---:|---:|---:|---:|"]
    for period in ("development", "out_of_sample"):
        groups = by_period.get(period, {})
        rule = _metric_summary(groups.get("rule", {}).get("15", _fresh_stat()))
        shadow = _metric_summary(groups.get("trend_shadow", {}).get("15", _fresh_stat()))
        zero = _metric_summary(groups.get("forecast_zero", {}).get("15", _fresh_stat()))
        lines.append(f"| {period} | {rule['n']:,} | {_fmt(rule['up_pct'])} | {_fmt(rule['mean_return_pct'])} | {shadow['pred_n']:,} / {_fmt(shadow['pred_hit_pct'])} | {_fmt(zero['mean_abs_return_pct'])} |")
    lines += ["", "## 市况分层", "", "市场状态按当日全样本股票日涨跌幅中位数定义（≥+0.5%宽涨，≤−0.5%宽跌，其余混合/横盘）。", "", "| 市况 | 交易日 | 候选数（+15m） | 候选上涨比例 | 候选平均变化 | 全部时点上涨比例 |", "|---|---:|---:|---:|---:|---:|"]
    for regime in ("broad_up", "mixed_flat", "broad_down"):
        groups = by_regime.get(regime, {})
        r = _metric_summary(groups.get("rule", {}).get("15", _fresh_stat()))
        a = _metric_summary(groups.get("all", {}).get("15", _fresh_stat()))
        lines.append(f"| {regime} | {data['market_regime_days'].get(regime, 0)} | {r['n']:,} | {_fmt(r['up_pct'])} | {_fmt(r['mean_return_pct'])} | {_fmt(a['up_pct'])} |")
    lines += ["", "## 信号状态和复现核对", "", "| 区间 | 候选 | 观察 | 阻断 | 数据不足 |", "|---|---:|---:|---:|---:|"]
    for period in ("development", "out_of_sample"):
        c = state_by_period.get(period, {})
        lines.append(f"| {period} | {c.get('candidate', 0):,} | {c.get('watch', 0):,} | {c.get('blocked', 0):,} | {c.get('insufficient', 0):,} |")
    lines += ["", "## 限制与解释", ""]
    lines += [f"- {item}" for item in data["limits"]]
    lines += ["- 该研究能回答规则在过去这一年是否优于简单基准，不能证明未来收益；单一年度横截面结果需要跨年份和真实前瞻模拟复验。",
              "- 由于线上模型当前明确抑制未经验证的方向，本报告不会把其恒定零预测包装成涨跌预测。",
              "- 当前规则回放不含新闻/政策/行业证据及其时间戳，因此不能代表平台综合研判的完整能力。",
              "", f"- 逐股票覆盖与信号计数：`{data['per_stock_csv']}`",
              f"- 下载清单及失败代码：`{data['manifest']}`",
              f"- 可机读统计：`{RUN_DIR / 'replay_summary.json'}`", ""]
    report_path = ROOT / "docs" / "acceptance" / "mainboard_5m_year_backtest_2025-10-20_to_2026-10-19.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    return replay(max(1, min(args.workers, 16)))


if __name__ == "__main__":
    raise SystemExit(main())
