#!/usr/bin/env python3
"""Research-only, idempotent monitor for the fixed 1,000-stock B2 sample.

The monitor checks one liquid sentinel on each invocation. It downloads the
fixed sample only when a new completed daily session is available; otherwise
it reuses immutable local bars and reports that inputs are unchanged. Forecasts
are recorded once per (model version, stock, anchor date), then scored only
after the third subsequent valid provider bar exists.

This is deliberately separate from formal P3 and recommendation/score paths.
"""
from __future__ import annotations

import csv
import datetime as dt
import gzip
import hashlib
import json
import math
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASELINE_ROOT = PROJECT_ROOT / "lab_tmp" / "three_day_b2_1000_20261104"
SAMPLE_PATH = BASELINE_ROOT / "sample_2026-09-01.json"
BASELINE_BARS = BASELINE_ROOT / "raw_bars"
MONITOR_ROOT = BASELINE_ROOT / "live_monitor"
BAR_CACHE = MONITOR_ROOT / "raw_bars"
STATE_PATH = MONITOR_ROOT / "state.json"
FORECASTS_PATH = MONITOR_ROOT / "forecasts.jsonl"
LABELS_PATH = MONITOR_ROOT / "labels.jsonl"
REPORTS_DIR = MONITOR_ROOT / "reports"
LATEST_REPORT = MONITOR_ROOT / "latest_report.md"
LATEST_SUMMARY = MONITOR_ROOT / "latest_summary.json"
LATEST_FORECASTS = MONITOR_ROOT / "latest_forecasts.csv"

PROVIDER = "BaoStock"
MODEL_VERSION = "B2-shrinkage-candidate-v1"
SAMPLE_SIZE = 1000
SENTINEL_CODE = "sh.600000"
ADJUST_FLAG = "3"
START_DATE = "2026-07-01"
DAILY_CALL_CAP = 5000
MIN_CALL_INTERVAL_SECONDS = 0.5
LARGE_ERROR_PP = 10.0
REVERSAL_ACTUAL_PP = 5.0
BAR_FIELDS = (
    "date,code,open,high,low,close,preclose,volume,amount,adjustflag,"
    "turn,tradestatus,pctChg,isST"
)
SHANGHAI = ZoneInfo("Asia/Shanghai")


def now_shanghai() -> dt.datetime:
    return dt.datetime.now(SHANGHAI)


def iso_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def canonical_hash(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".partial-{uuid.uuid4().hex}")
    with temp.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def append_jsonl(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":"), allow_nan=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                value = json.loads(line)
                if isinstance(value, dict):
                    rows.append(value)
    return rows


class RunLock:
    def __enter__(self):
        MONITOR_ROOT.mkdir(parents=True, exist_ok=True)
        self.path = MONITOR_ROOT / ".run.lock"
        try:
            self.fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise RuntimeError("monitor_already_running; refusing overlapping run") from exc
        os.write(self.fd, f"pid={os.getpid()} started={iso_utc()}\n".encode("ascii"))
        os.fsync(self.fd)
        return self

    def __exit__(self, exc_type, exc, tb):
        os.close(self.fd)
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class BaoStockSession:
    def __init__(self, bs):
        self.bs = bs
        self.last_call: float | None = None
        self.local_date = now_shanghai().date().isoformat()
        self.counter_path = MONITOR_ROOT / "api_calls" / f"{self.local_date}.json"
        self.calls_today = 0
        if self.counter_path.exists():
            self.calls_today = int(json.loads(self.counter_path.read_text("utf-8")).get("calls", 0))

    def call(self, label: str, callback):
        if self.calls_today >= DAILY_CALL_CAP:
            raise RuntimeError(f"local_daily_provider_call_cap_reached:{DAILY_CALL_CAP}")
        if self.last_call is not None:
            remaining = MIN_CALL_INTERVAL_SECONDS - (time.monotonic() - self.last_call)
            if remaining > 0:
                time.sleep(remaining)
        self.calls_today += 1
        self.last_call = time.monotonic()
        atomic_json(self.counter_path, {
            "local_date": self.local_date,
            "calls": self.calls_today,
            "daily_cap": DAILY_CALL_CAP,
            "last_call_at_utc": iso_utc(),
            "last_label": label,
        })
        return callback()


def unpack_result(result, label: str) -> tuple[list[str], list[dict[str, str]]]:
    code = str(getattr(result, "error_code", ""))
    message = str(getattr(result, "error_msg", ""))
    if code == "10001011":
        raise RuntimeError(f"provider_access_limited:{code}:{message}; stopped without retry")
    if code != "0":
        raise RuntimeError(f"provider_error:{label}:{code}:{message}")
    fields = [str(item) for item in getattr(result, "fields", [])]
    rows: list[dict[str, str]] = []
    while result.next():
        values = [str(item) for item in result.get_row_data()]
        if len(values) != len(fields):
            raise RuntimeError(f"provider_row_schema_mismatch:{label}")
        rows.append(dict(zip(fields, values)))
    return fields, rows


def query_bars(session: BaoStockSession, code: str, start: str, end: str) -> list[dict[str, str]]:
    result = session.call(
        f"daily-bars:{code}:{start}:{end}",
        lambda: session.bs.query_history_k_data_plus(
            code, BAR_FIELDS, start_date=start, end_date=end,
            frequency="d", adjustflag=ADJUST_FLAG,
        ),
    )
    _, rows = unpack_result(result, f"bars:{code}")
    return rows


def valid_rows(rows: list[dict[str, str]], today: dt.date, *, allow_today: bool) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row in rows:
        try:
            day = dt.date.fromisoformat(row["date"])
            close = float(row["close"])
            high = float(row["high"])
            low = float(row["low"])
            opened = float(row["open"])
        except (KeyError, ValueError):
            continue
        if day > today or (day == today and not allow_today):
            continue
        if row.get("tradestatus", "1") != "1":
            continue
        if not all(math.isfinite(x) and x > 0 for x in (close, high, low, opened)):
            continue
        if high < low or not low <= min(opened, close) <= max(opened, close) <= high:
            continue
        result.append({**row, "_date": day.isoformat(), "_close": close})
    result.sort(key=lambda item: item["_date"])
    deduped: dict[str, dict[str, Any]] = {row["_date"]: row for row in result}
    return [deduped[day] for day in sorted(deduped)]


def read_gzip_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def code_filename(code: str) -> str:
    return code.replace(".", "_") + ".csv.gz"


def load_stock_rows(code: str) -> tuple[list[dict[str, str]], str]:
    live_path = BAR_CACHE / code_filename(code)
    receipt_path = live_path.with_name(live_path.name + ".receipt.json")
    if live_path.exists() and receipt_path.exists():
        receipt = json.loads(receipt_path.read_text("utf-8"))
        if receipt.get("sha256") != file_hash(live_path) or receipt.get("code") != code:
            raise RuntimeError(f"live_bar_cache_hash_mismatch:{code}")
        return read_gzip_rows(live_path), str(receipt.get("source_id") or PROVIDER)

    base_path = BASELINE_BARS / code_filename(code)
    if base_path.exists():
        receipt_path = base_path.with_name(base_path.name + ".receipt.json")
        source = PROVIDER
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text("utf-8"))
            if receipt.get("sha256") != file_hash(base_path) or receipt.get("code") != code:
                raise RuntimeError(f"baseline_bar_cache_hash_mismatch:{code}")
        return read_gzip_rows(base_path), source
    return [], "missing"


def write_live_rows(code: str, rows: list[dict[str, str]], retrieved_at: str) -> None:
    BAR_CACHE.mkdir(parents=True, exist_ok=True)
    path = BAR_CACHE / code_filename(code)
    temp = path.with_name(path.name + f".partial-{uuid.uuid4().hex}")
    fields = BAR_FIELDS.split(",")
    with gzip.open(temp, "wt", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temp, path)
    atomic_json(path.with_name(path.name + ".receipt.json"), {
        "provider": PROVIDER,
        "source_id": PROVIDER,
        "code": code,
        "start_date": START_DATE,
        "end_date": now_shanghai().date().isoformat(),
        "frequency": "d",
        "adjustflag": ADJUST_FLAG,
        "row_count": len(rows),
        "retrieved_at": retrieved_at,
        "sha256": file_hash(path),
        "source_publication_time": "not supplied by provider",
    })


def sample_codes() -> tuple[list[str], dict[str, Any]]:
    if not SAMPLE_PATH.exists():
        raise RuntimeError(f"fixed_sample_manifest_missing:{SAMPLE_PATH}")
    manifest = json.loads(SAMPLE_PATH.read_text("utf-8"))
    codes = manifest.get("selected_codes")
    if not isinstance(codes, list) or len(codes) != SAMPLE_SIZE or len(set(codes)) != SAMPLE_SIZE:
        raise RuntimeError("fixed_sample_must_contain_exactly_1000_unique_codes")
    return [str(code) for code in codes], manifest


def load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {"schema": "three-day-1000-monitor-state-v1", "last_refresh_session": None,
                "failed_codes": [], "last_forecast_anchor": None}
    state = json.loads(STATE_PATH.read_text("utf-8"))
    if state.get("schema") != "three-day-1000-monitor-state-v1":
        raise RuntimeError("monitor_state_schema_unsupported")
    return state


def baseline_global_date(codes: list[str], today: dt.date) -> str | None:
    latest: list[str] = []
    for code in codes:
        rows, _ = load_stock_rows(code)
        valid = valid_rows(rows, today, allow_today=False)
        if valid:
            latest.append(valid[-1]["_date"])
    return max(latest) if latest else None


def estimate_b2(closes: list[float]) -> tuple[float, float] | None:
    if len(closes) < 21:
        return None
    log_returns = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    tail5, tail20 = log_returns[-5:], log_returns[-20:]
    raw_mean = (sum(tail5) / 5 + sum(tail20) / 20) / 2
    center = sum(tail20) / 20
    volatility = math.sqrt(sum((value - center) ** 2 for value in tail20) / 19)
    if not math.isfinite(volatility) or volatility <= 0:
        return None
    z = raw_mean / (volatility * math.sqrt(7 / 80))
    shrinkage = z * z / (1 + z * z)
    drift = min(max(raw_mean * shrinkage, -0.5 * volatility), 0.5 * volatility)
    return drift, shrinkage


def estimate_b1(closes: list[float]) -> float | None:
    simple = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    if len(simple) < 20:
        return None
    tail5, tail20 = simple[-5:], simple[-20:]
    drift = (sum(tail5) / 5 + sum(tail20) / 20) / 2
    avg20 = sum(tail20) / 20
    vol = math.sqrt(sum((value - avg20) ** 2 for value in tail20) / 19)
    return min(max(drift, -0.5 * vol), 0.5 * vol)


def build_forecasts(codes: list[str], today: dt.date, anchor_date: str, run_id: str,
                    sample_hash: str, existing_keys: set[str]) -> tuple[list[dict[str, Any]], int, list[str]]:
    created: list[dict[str, Any]] = []
    stale = 0
    failures: list[str] = []
    generated = iso_utc()
    for index, code in enumerate(codes, 1):
        try:
            rows, source_id = load_stock_rows(code)
            bars = valid_rows(rows, today, allow_today=False)
            if not bars or bars[-1]["_date"] != anchor_date:
                stale += 1
                continue
            closes = [float(row["_close"]) for row in bars]
            if len(closes) < 21:
                stale += 1
                continue
            b2 = estimate_b2(closes)
            b1 = estimate_b1(closes)
            if b2 is None or b1 is None:
                stale += 1
                continue
            input_values = [(row["_date"], float(row["_close"])) for row in bars[-21:]]
            input_hash = canonical_hash(input_values)
            key = f"{MODEL_VERSION}|{code}|{anchor_date}"
            if key in existing_keys:
                continue
            b2_drift, shrinkage = b2
            last = closes[-1]
            record = {
                "schema": "three-day-1000-forecast-v1",
                "forecast_key": key,
                "run_id": run_id,
                "generated_at": generated,
                "provider": source_id,
                "price_adjustment": f"BaoStock adjustflag={ADJUST_FLAG}",
                "sample_date": "2026-09-01",
                "sample_sha256": sample_hash,
                "model_version": MODEL_VERSION,
                "code": code,
                "anchor_date": anchor_date,
                "anchor_close": last,
                "input_hash_21_closes": input_hash,
                "target": "third subsequent valid provider daily bar",
                "horizon_bars": 3,
                "b0_predicted_return_pct": 0.0,
                "b1_predicted_return_pct": math.expm1(float(b1) * 3) * 100,
                "b2_predicted_return_pct": math.expm1(b2_drift * 3) * 100,
                "b2_shrinkage": shrinkage,
                "target_date": None,
                "label_state": "pending",
            }
            created.append(record)
            existing_keys.add(key)
        except Exception as exc:  # retain a per-code audit instead of hiding the failure
            failures.append(f"{code}:{type(exc).__name__}:{str(exc)[:160]}")
        if index % 250 == 0:
            print(f"forecast scan {index}/{len(codes)}; new={len(created)}; stale={stale}", flush=True)
    return created, stale, failures


def score_new_labels(codes: list[str], today: dt.date, forecasts: list[dict[str, Any]],
                     scored_keys: set[str]) -> tuple[list[dict[str, Any]], list[str]]:
    by_code: dict[str, list[dict[str, Any]]] = {}
    for code in codes:
        rows, _ = load_stock_rows(code)
        by_code[code] = valid_rows(rows, today, allow_today=False)
    new_labels: list[dict[str, Any]] = []
    failures: list[str] = []
    for forecast in forecasts:
        key = str(forecast["forecast_key"])
        if key in scored_keys:
            continue
        bars = by_code.get(str(forecast["code"]), [])
        after = [row for row in bars if row["_date"] > forecast["anchor_date"]]
        if len(after) < 3:
            continue
        actual = (float(after[2]["_close"]) / float(forecast["anchor_close"]) - 1) * 100
        label = {
            "schema": "three-day-1000-label-v1",
            "forecast_key": key,
            "code": forecast["code"],
            "anchor_date": forecast["anchor_date"],
            "target_date": after[2]["_date"],
            "actual_return_pct": actual,
            "b0_abs_error_pp": abs(actual),
            "b1_abs_error_pp": abs(float(forecast["b1_predicted_return_pct"]) - actual),
            "b2_abs_error_pp": abs(float(forecast["b2_predicted_return_pct"]) - actual),
            "b0_predicted_return_pct": 0.0,
            "b1_predicted_return_pct": forecast["b1_predicted_return_pct"],
            "b2_predicted_return_pct": forecast["b2_predicted_return_pct"],
            "scored_at": iso_utc(),
            "large_gap_trigger": (
                abs(float(forecast["b2_predicted_return_pct"]) - actual) > LARGE_ERROR_PP
                or (float(forecast["b2_predicted_return_pct"]) * actual < 0
                    and abs(actual) >= REVERSAL_ACTUAL_PP)
            ),
            "large_gap_rule": f"error>{LARGE_ERROR_PP:.0f}pp or opposite sign with |actual|>={REVERSAL_ACTUAL_PP:.0f}pp",
        }
        new_labels.append(label)
        scored_keys.add(key)
    return new_labels, failures


def summarize(labels: list[dict[str, Any]], model: str) -> dict[str, Any]:
    error_key = f"{model}_abs_error_pp"
    errors = [float(row[error_key]) for row in labels if row.get(error_key) is not None]
    if not errors:
        return {"samples": 0}
    ordered = sorted(errors)
    n = len(ordered)
    return {
        "samples": n,
        "mae_pp": sum(errors) / n,
        "median_abs_error_pp": ordered[n // 2],
        "p90_abs_error_pp": ordered[math.ceil(0.90 * n) - 1],
        "p95_abs_error_pp": ordered[math.ceil(0.95 * n) - 1],
        "max_abs_error_pp": ordered[-1],
        "error_gt_2pp_count": sum(error > 2 for error in errors),
        "error_gt_2pp_pct": sum(error > 2 for error in errors) / n * 100,
    }


def write_latest_forecasts(forecasts: list[dict[str, Any]], anchor_date: str) -> int:
    fields = [
        "code", "anchor_date", "target", "horizon_bars", "anchor_close",
        "b0_predicted_return_pct", "b1_predicted_return_pct",
        "b2_predicted_return_pct", "b2_shrinkage", "model_version",
        "provider", "price_adjustment", "generated_at", "input_hash_21_closes",
    ]
    rows = [row for row in forecasts if row.get("anchor_date") == anchor_date]
    rows.sort(key=lambda row: str(row.get("code", "")))
    temp = LATEST_FORECASTS.with_name(LATEST_FORECASTS.name + f".partial-{uuid.uuid4().hex}")
    with temp.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, LATEST_FORECASTS)
    return len(rows)


def write_report(run_id: str, codes: list[str], sample_manifest: dict[str, Any],
                 run_summary: dict[str, Any], new_labels: list[dict[str, Any]],
                 cumulative_labels: list[dict[str, Any]]) -> str:
    models = {model: summarize(cumulative_labels, model)
              for model in ("b0", "b1", "b2")}
    current_labels = [row for row in cumulative_labels
                      if str(row.get("scored_at", ""))[:10] == now_shanghai().date().isoformat()]
    large = [row for row in new_labels if row.get("large_gap_trigger")]
    large.sort(key=lambda row: float(row["b2_abs_error_pp"]), reverse=True)
    lines = [
        f"# 1000只股票三根有效日线预测监控 · {now_shanghai().strftime('%Y-%m-%d %H:%M:%S')}（上海）",
        "",
        f"- 运行编号：`{run_id}`",
        f"- 样本名单日期：{sample_manifest.get('as_of_date')}；股票池成员：{len(codes)}；候选名单数：{sample_manifest.get('eligible_count')}。",
        f"- 最新完整行情锚点：{run_summary.get('latest_complete_session') or '暂无'}；来源：{PROVIDER}；复权参数：`adjustflag={ADJUST_FLAG}`。",
        f"- 本轮新增预测：{run_summary.get('new_forecasts', 0)}；有效预测累计：{run_summary.get('forecast_count', 0)}；本轮新成熟标签：{len(new_labels)}；累计成熟标签：{len(cumulative_labels)}。",
        f"- 本轮行情更新：{run_summary.get('refresh_status')}；供应商调用：{run_summary.get('provider_calls_today')} / {DAILY_CALL_CAP} 次（日内本脚本上限）。",
        "- 目标是锚点之后第 3 根有效供应商日线；自然日跨度可能超过 3 天。仅用完整日线，盘中未完成数据不入模。",
        "- B2 是研究候选；此监控不接入综合评分、推荐资格或交易执行。",
        "",
        "## 累计成熟样本指标",
        "",
        "| 模型 | 样本 | MAE(pp) | 中位误差(pp) | P90(pp) | P95(pp) | 误差>2pp比例 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for model, title in (("b0", "零收益 B0"), ("b1", "旧规则 B1"), ("b2", "收缩候选 B2")):
        metric = models[model]
        if metric.get("samples"):
            lines.append(
                f"| {title} | {metric['samples']} | {metric['mae_pp']:.4f} | "
                f"{metric['median_abs_error_pp']:.4f} | {metric['p90_abs_error_pp']:.4f} | "
                f"{metric['p95_abs_error_pp']:.4f} | {metric['error_gt_2pp_pct']:.2f}% |"
            )
        else:
            lines.append(f"| {title} | 0 | — | — | — | — | — |")
    lines.extend(["", "## 本轮大误差排查触发", ""])
    lines.append(
        f"异常触发规则：B2 绝对误差 >{LARGE_ERROR_PP:.0f}pp，或预测与实际反向且实际变动绝对值 ≥{REVERSAL_ACTUAL_PP:.0f}pp。"
        "这是排查提醒，不是准确率验收线。"
    )
    lines.append("")
    lines.append(f"本轮新触发 {len(large)} 条。")
    if large:
        lines.extend(["", "| 股票代码 | 锚点 | 目标日 | 实际涨跌 | B2预测 | 绝对误差 |", "|---|---|---|---:|---:|---:|"])
        for row in large[:30]:
            lines.append(
                f"| {row['code']} | {row['anchor_date']} | {row['target_date']} | "
                f"{float(row['actual_return_pct']):+.2f}% | {float(row['b2_predicted_return_pct']):+.2f}% | "
                f"{float(row['b2_abs_error_pp']):.2f}pp |"
            )
        if len(large) > 30:
            lines.append(f"| … | … | … | … | … | 另有 {len(large) - 30} 条，详见 `latest_summary.json` |")
    else:
        lines.append("本轮没有新成熟标签触发排查；旧成熟样本不重复列为新异常。")
    lines.extend([
        "",
        "## 数据完整性与解释限制",
        "",
        f"- 股票池 SHA-256：`{sample_manifest.get('selected_sha256')}`；历史名单的点时完整性、数据修订与数据使用权未独立确认。",
        "- 每 30 分钟检查一次，但预测只在新的完整日线或初次建档时新增；没有新收盘数据时复用同一输入并明确标记未变化，避免重复预测记录。",
        "- 只有成熟后三根有效日线的记录才参与误差统计；预测窗口逐日生成时互相重叠，累计统计不能当成独立观测置信度。",
        "- `adjustflag=3` 使用不复权原始收盘价；预测是价格变化，不含分红送转等公司行动总回报，公司行动可能造成机械跳变。",
        "- 大误差先核查数据、目标日期、停复牌、复权和公司行动，再区分市场尾部与模型偏差；单次异常不触发参数拟合。",
        "- 单次回放没有交易成本、T+1、涨跌停成交与容量评估，不是可交易策略收益。",
        "",
        "## 本轮执行摘要",
        "",
        run_summary.get("message", "本轮完成。"),
        "",
        f"机器汇总：`{LATEST_SUMMARY}`",
        f"逐股预测明细 CSV：`{LATEST_FORECASTS}`",
    ])
    report = "\n".join(lines) + "\n"
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = now_shanghai().strftime("%Y%m%d_%H%M%S")
    archive = REPORTS_DIR / f"{stamp}_{run_id}.md"
    archive.write_text(report, encoding="utf-8")
    temp = LATEST_REPORT.with_name(LATEST_REPORT.name + f".partial-{uuid.uuid4().hex}")
    temp.write_text(report, encoding="utf-8")
    os.replace(temp, LATEST_REPORT)
    return report


def main() -> int:
    MONITOR_ROOT.mkdir(parents=True, exist_ok=True)
    with RunLock():
        try:
            import baostock as bs
        except ImportError as exc:
            raise RuntimeError("BaoStock SDK unavailable in the configured project venv") from exc

        codes, sample_manifest = sample_codes()
        if len(codes) != SAMPLE_SIZE:
            raise RuntimeError("sample_size_mismatch")
        state = load_state()
        run_id = now_shanghai().strftime("run-%Y%m%dT%H%M%S") + f"-{uuid.uuid4().hex[:8]}"
        today = now_shanghai().date()
        allow_today = now_shanghai().hour >= 18
        login = bs.login()
        if str(getattr(login, "error_code", "")) != "0":
            raise RuntimeError(f"BaoStock login failed: {getattr(login, 'error_msg', '')}")
        session = BaoStockSession(bs)
        refresh_status = "cached"
        refreshed = 0
        refresh_failures: list[str] = []
        latest_session = None
        run_failure = None
        new_forecasts: list[dict[str, Any]] = []
        new_labels: list[dict[str, Any]] = []
        try:
            # A single liquid sentinel limits provider traffic on unchanged runs.
            sentinel_start = (today - dt.timedelta(days=12)).isoformat()
            sentinel_rows = query_bars(session, SENTINEL_CODE, sentinel_start, today.isoformat())
            sentinel_valid = valid_rows(sentinel_rows, today, allow_today=allow_today)
            if not sentinel_valid:
                raise RuntimeError("sentinel_has_no_completed_daily_bar")
            latest_session = sentinel_valid[-1]["_date"]

            last_refresh = str(state.get("last_refresh_session") or "")
            needs_full_refresh = latest_session > last_refresh
            if not last_refresh:
                existing_anchor = baseline_global_date(codes, today)
                if existing_anchor and existing_anchor >= latest_session:
                    # Reuse the already audited 1,000-stock BaoStock snapshot for bootstrap.
                    state["last_refresh_session"] = existing_anchor
                    last_refresh = existing_anchor
                    refresh_status = "bootstrapped_from_existing_1000_stock_snapshot"
                else:
                    needs_full_refresh = True

            refresh_codes: list[str] = []
            if needs_full_refresh:
                refresh_codes = codes
                refresh_status = f"new_completed_session:{latest_session}"
            elif state.get("failed_codes"):
                refresh_codes = [code for code in state["failed_codes"] if code in codes][:50]
                if refresh_codes:
                    refresh_status = f"retrying_{len(refresh_codes)}_previous_provider_failures"

            if refresh_codes:
                lookback = (today - dt.timedelta(days=180)).isoformat()
                retrieved_at = iso_utc()
                for index, code in enumerate(refresh_codes, 1):
                    try:
                        rows = query_bars(session, code, lookback, today.isoformat())
                        valid = valid_rows(rows, today, allow_today=allow_today)
                        if valid and valid[-1]["_date"] >= latest_session:
                            write_live_rows(code, rows, retrieved_at)
                            refreshed += 1
                        else:
                            refresh_failures.append(code)
                    except Exception as exc:
                        if "provider_access_limited" in str(exc):
                            refresh_failures.extend(refresh_codes[index - 1:])
                            raise
                        refresh_failures.append(code)
                    if index % 250 == 0:
                        print(f"refresh progress {index}/{len(refresh_codes)}; updated={refreshed}", flush=True)
                if needs_full_refresh:
                    state["last_refresh_session"] = latest_session
                state["failed_codes"] = sorted(set(refresh_failures))
                if refresh_failures:
                    refresh_status += f"; failed_or_stale={len(set(refresh_failures))}"
                else:
                    refresh_status += "; complete"
            else:
                if refresh_status == "cached":
                    refresh_status = "no_new_completed_daily_bar; cached_inputs_reused"

            # Bootstrap forecasts once from the previously completed, audited sample.
            anchor = str(state.get("last_refresh_session") or latest_session)
            forecast_rows = read_jsonl(FORECASTS_PATH)
            existing_keys = {str(row.get("forecast_key")) for row in forecast_rows}
            new_forecasts, stale_count, forecast_failures = build_forecasts(
                codes, today, anchor, run_id, str(sample_manifest.get("selected_sha256", "")), existing_keys
            )
            for row in new_forecasts:
                append_jsonl(FORECASTS_PATH, row)
            forecast_rows.extend(new_forecasts)
            forecast_export_count = write_latest_forecasts(
                forecast_rows, str(state.get("last_refresh_session") or latest_session)
            )

            label_rows = read_jsonl(LABELS_PATH)
            scored_keys = {str(row.get("forecast_key")) for row in label_rows}
            new_labels, label_failures = score_new_labels(codes, today, forecast_rows, scored_keys)
            for row in new_labels:
                append_jsonl(LABELS_PATH, row)
            label_rows.extend(new_labels)

            large = [row for row in new_labels if row.get("large_gap_trigger")]
            summary = {
                "schema": "three-day-1000-monitor-run-v1",
                "run_id": run_id,
                "run_at_shanghai": now_shanghai().isoformat(timespec="seconds"),
                "run_at_utc": iso_utc(),
                "sample_count": len(codes),
                "sample_as_of_date": sample_manifest.get("as_of_date"),
                "sample_selected_sha256": sample_manifest.get("selected_sha256"),
                "provider": PROVIDER,
                "adjustflag": ADJUST_FLAG,
                "latest_complete_session": latest_session,
                "refresh_status": refresh_status,
                "stocks_refreshed_this_run": refreshed,
                "provider_calls_today": session.calls_today,
                "provider_call_cap": DAILY_CALL_CAP,
                "new_forecasts": len(new_forecasts),
                "forecast_count": len(forecast_rows),
                "latest_anchor_forecasts_exported": forecast_export_count,
                "latest_forecasts_csv": str(LATEST_FORECASTS),
                "stale_or_not_as_of_anchor": stale_count,
                "forecast_failures": forecast_failures,
                "new_mature_labels": len(new_labels),
                "mature_labels_total": len(label_rows),
                "new_large_gap_count": len(large),
                "large_gap_rule": f"B2 error>{LARGE_ERROR_PP:.0f}pp or opposite sign with |actual|>={REVERSAL_ACTUAL_PP:.0f}pp",
                "rolling_metrics": {model: summarize(label_rows, model) for model in ("b0", "b1", "b2")},
                "large_gaps": sorted(large, key=lambda row: float(row["b2_abs_error_pp"]), reverse=True)[:100],
                "refresh_failures": refresh_failures,
                "label_failures": label_failures,
                "source_limitations": [
                    "provider historical universe point-in-time completeness is not independently verified",
                    "source publication/knowledge timestamps and data-use rights are not independently confirmed",
                    "research candidate only; not admitted to formal P3, ranking, recommendation, or trading path",
                ],
            }
            if new_labels:
                summary["message"] = (
                    f"已用完整日线锚点 {anchor} 新增 {len(new_forecasts)} 个预测；"
                    f"本轮成熟 {len(new_labels)} 个三根日线标签，其中 {len(large)} 个触发大误差排查。"
                )
            elif new_forecasts:
                summary["message"] = (
                    f"已用完整日线锚点 {anchor} 新增 {len(new_forecasts)} 个 B0/B1/B2 研究预测；"
                    "尚无新增三根日线成熟标签，误差待后续行情确认。"
                )
            else:
                summary["message"] = (
                    f"检查完成；最新完整日线仍为 {latest_session}，没有新增完整日线或新预测；"
                    f"复用已有快照。本轮成熟 {len(new_labels)} 个标签，新增大误差排查 {len(large)} 条。"
                )
            atomic_json(LATEST_SUMMARY, summary)
            write_report(run_id, codes, sample_manifest, summary, new_labels, label_rows)
            atomic_json(STATE_PATH, {
                **state,
                "schema": "three-day-1000-monitor-state-v1",
                "last_run_id": run_id,
                "last_run_at": summary["run_at_utc"],
                "last_complete_session_seen": latest_session,
                "last_forecast_anchor": anchor,
                "failed_codes": sorted(set(refresh_failures))[:200],
                "provider_calls_today": session.calls_today,
            })
            print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
            return 0 if not (forecast_failures or label_failures) else 2
        finally:
            try:
                bs.logout()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:
        run_id = now_shanghai().strftime("failed-%Y%m%dT%H%M%S")
        failure = {
            "schema": "three-day-1000-monitor-failure-v1",
            "run_id": run_id,
            "run_at_shanghai": now_shanghai().isoformat(timespec="seconds"),
            "error": f"{type(exc).__name__}: {str(exc)[:600]}",
        }
        MONITOR_ROOT.mkdir(parents=True, exist_ok=True)
        atomic_json(LATEST_SUMMARY, failure)
        report = (
            f"# 1000只股票预测监控失败 · {failure['run_at_shanghai']}\n\n"
            f"- 运行编号：`{run_id}`\n- 错误：`{failure['error']}`\n"
            "- 本轮没有宣称预测完成；请检查行情源、虚拟环境或缓存完整性。\n"
        )
        temp = LATEST_REPORT.with_name(LATEST_REPORT.name + f".partial-{uuid.uuid4().hex}")
        temp.write_text(report, encoding="utf-8")
        os.replace(temp, LATEST_REPORT)
        print(json.dumps(failure, ensure_ascii=False), file=sys.stderr, flush=True)
        code = 2
    raise SystemExit(code)
