"""Capture random Shanghai/Shenzhen main-board five-minute scenarios until close.

Run inside the Lumo Trade image. Snapshots are stored in the shared SQLite DB,
and a JSON manifest plus a Markdown close review are written under results/.
"""
from __future__ import annotations

import argparse
import contextlib
import concurrent.futures
import datetime as dt
import json
import logging
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.intraday_entry_review import analyze_intraday_entry
from analysis.intraday_calibrated_model import HORIZONS, VERSION, predict  # noqa: E402
from webui.services import intraday_forecast_journal  # noqa: E402
from webui.services import intraday_prediction_service  # noqa: E402
from webui.services.kline_service import StockKlineService  # noqa: E402
from webui.services.market_intelligence import MarketIntelligenceService  # noqa: E402


TZ = ZoneInfo("Asia/Shanghai")
MODEL_VERSION = VERSION
LOG = logging.getLogger("intraday_forecast_monitor")
USER_DIR = Path(os.environ.get("KRONOS_USER_DIR") or ROOT / "runtime")
RESULTS_DIR = Path(os.environ.get("KRONOS_RESULTS_DIR") or USER_DIR / "results")
KLINE_SERVICE = StockKlineService(USER_DIR / "data")
MARKET_SERVICE = MarketIntelligenceService()


def _get_stock_kline_payload(code: str, period: str = "5m", limit: int = 500):
    return KLINE_SERVICE.get_payload(code, period=period, limit=limit)


def forecast_snapshot(code: str, records: list[dict[str, Any]], now: dt.datetime) -> dict[str, Any] | None:
    convention = records[0].get("_bar_timestamp_convention", "unknown") if records else "unknown"
    review = analyze_intraday_entry(records, now=now, context={"bar_timestamp_convention": convention})
    if convention != "end" or review.get("state") in {"data_stale", "outside_session", "data_insufficient", "unavailable"}:
        return None
    estimate = predict(code, records, review.get("latest_bar_at"), now=now)
    if not estimate.get("prediction_available"):
        return None
    return {"code": code, "anchor_bar_at": estimate["anchor_bar_at"], "as_of": now.isoformat(timespec="seconds"),
            "anchor_price": estimate["anchor_price"], "direction": "多周期模型估计", "model_version": estimate["model_version"],
            "predictions": {h: {**item, "change_pct": item["point_change_pct"]} for h, item in estimate["horizons"].items() if item.get("state") == "estimated"}}


def _eligible(row: dict[str, Any]) -> bool:
    code = str(row.get("code") or "").zfill(6)
    name = str(row.get("name") or "")
    # Shanghai/Shenzhen main boards only; exclude ChiNext, STAR Market and BSE.
    return (
        bool(re.fullmatch(r"(?:600|601|603|605|000|001|002|003)\d{3}", code))
        and float(row.get("price") or 0) > 0
        and not any(mark in name.upper() for mark in ("ST", "退", "N*"))
    )


def _manifest_path(day: str, seed: int | None = None) -> Path:
    results = RESULTS_DIR
    results.mkdir(parents=True, exist_ok=True)
    suffix = f"_{int(seed)}" if seed is not None else ""
    return results / f"intraday_monitor_{day.replace('-', '')}{suffix}_manifest.json"


def _save_manifest(path: Path, manifest: dict[str, Any]) -> None:
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def _load_manifest(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("stocks"), list):
        raise ValueError(f"盘中采集清单格式无效: {path}")
    return value


def _latest_resumable_manifest(day: str) -> tuple[Path, dict[str, Any]] | None:
    """Find this day's unfinished frozen pool; never regenerate its members."""
    candidates = sorted(
        RESULTS_DIR.glob(f"intraday_monitor_{day.replace('-', '')}*_manifest.json"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    ) if RESULTS_DIR.exists() else []
    for path in candidates:
        try:
            value = _load_manifest(path)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if value.get("monitor_date") == day and value.get("status") in {"running", "finalizing"}:
            return path, value
    return None


@contextlib.contextmanager
def _monitor_process_lock(day: str):
    """Allow one monitor process per trade date using an OS-released file lock."""
    path = RESULTS_DIR / f"intraday_monitor_{day.replace('-', '')}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"pid": os.getpid(), "day": day,
                          "started_at": dt.datetime.now(TZ).isoformat(timespec="seconds")})
    try:
        descriptor = os.open(str(path), os.O_CREAT | os.O_RDWR)
    except PermissionError as exc:
        raise RuntimeError("monitor_lock_busy") from exc
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            try:
                os.write(descriptor, b"\0")
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("monitor_lock_busy") from exc
            locked = True
        else:
            import fcntl
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError("monitor_lock_busy") from exc
            locked = True
        os.ftruncate(descriptor, 0)
        os.write(descriptor, payload.encode("utf-8"))
        os.fsync(descriptor)
        yield path
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _fetch(code: str, name: str, industry: str, now: dt.datetime) -> tuple[str, str, list[dict[str, Any]], dict[str, Any] | None, str | None, dict[str, Any]]:
    try:
        payload, error = _get_stock_kline_payload(code, period="5m", limit=500)
        if error or not payload or not payload.get("records"):
            return code, name, [], None, error or "5分钟K线为空", payload or {}
        records = [dict(row, _bar_timestamp_convention=payload.get("bar_timestamp_convention", "unknown")) for row in payload["records"]]
        return code, name, records, forecast_snapshot(code, records, now), None, payload
    except Exception as exc:  # keep a single provider failure from ending the run
        return code, name, [], None, str(exc), {}


def _select_stocks(count: int, now: dt.datetime, seed: int) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Freeze the random eligible pool before checking whether bars are available.

    Provider outages, stale bars, and warm-up failures remain in the selected
    denominator; they must not be replaced with easier-to-fetch securities.
    """
    rows = MARKET_SERVICE.fetch_market_cloud_stocks(limit=6000, force_refresh=True)
    pool = [row for row in rows if isinstance(row, dict) and _eligible(row)]
    unique: dict[str, dict[str, Any]] = {}
    for row in pool:
        code = str(row.get("code") or "").zfill(6)
        if code:
            unique.setdefault(code, row)
    pool = list(unique.values())
    random.Random(seed).shuffle(pool)
    selected = pool[:max(0, int(count))]
    stocks = [{
        "code": str(row["code"]).zfill(6),
        "name": str(row.get("name") or ""),
        "industry": str(row.get("industry") or ""),
        "source": "not_fetched",
    } for row in selected]
    rejected = [{
        "code": str(row.get("code") or "").zfill(6),
        "name": str(row.get("name") or ""),
        "reason": "静态资格过滤：非沪深主板、无有效价格或 ST/退市标记",
    } for row in rows if isinstance(row, dict) and not _eligible(row)]
    return stocks, rejected


def _poll_once(stocks: list[dict[str, str]], day: str, last_seen: dict[str, str], manifest: dict[str, Any], manifest_path: Path) -> None:
    now = dt.datetime.now(TZ)
    from data_store.connection import get_conn
    from data_store.intraday_task_repo import complete_task, schedule_and_claim

    slot_at = now.replace(minute=(now.minute // 5) * 5, second=0, microsecond=0)
    run_id = str(manifest.get("run_id") or f"intraday:{day}:{manifest.get('seed', 'legacy')}")
    manifest["run_id"] = run_id
    owner = f"pid:{os.getpid()}"
    conn = get_conn()
    claims = schedule_and_claim(
        conn, run_id=run_id, codes=[item["code"] for item in stocks],
        slot_at=slot_at, owner=owner, lease_seconds=120, max_attempts=2, now=now,
    )
    if not claims:
        LOG.info("slot %s 已有终态记录或租约仍有效，跳过重复处理", slot_at.isoformat())
        return
    stock_by_code = {item["code"]: item for item in stocks if item["code"] in claims}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(_fetch, item["code"], item["name"], item.get("industry", ""), now)
                   for item in stock_by_code.values()]
        results = [future.result() for future in futures]
    captured = 0
    errors = []
    latest_by_code: dict[str, list[dict[str, Any]]] = {}
    slot_statuses = {}
    for code, name, records, snapshot, error, payload in results:
        latest_by_code[code] = records
        status = "error" if error else "no_data"
        bar_event_at = None
        if records:
            try:
                convention = records[0].get("_bar_timestamp_convention", "unknown")
                review_now = analyze_intraday_entry(records, now=now, context={"bar_timestamp_convention": convention})
                bar_event_at = review_now.get("latest_bar_at")
                if review_now.get("latest_bar_at") and review_now.get("state") not in {
                    "data_stale", "outside_session", "data_insufficient", "unavailable",
                }:
                    result = intraday_prediction_service.collect_and_label(
                        code, records, review_now["latest_bar_at"], now=now,
                        allow_forecast=convention == "end", input_metadata=payload,
                    )
                    saved = bool(result.get("snapshot", {}).get("saved", False))
                    captured += int(saved)
                    last_seen[code] = review_now["latest_bar_at"]
                    status = "snapshot_saved" if saved else "bar_observed"
                else:
                    status = "stale_data" if review_now.get("state") == "data_stale" else "forecast_refused"
            except Exception as exc:
                errors.append({"code": code, "message": f"多周期训练样本采集失败: {exc}"})
                status = "error"
                error = str(exc)
        if error:
            errors.append({"code": code, "message": error})
        task = stock_by_code[code]
        token = claims[code]
        completed = complete_task(
            conn, run_id=run_id, code=code, slot_at=slot_at, owner=owner,
            fencing_token=token, status=status,
            source_id=str(payload.get("source") or payload.get("cache_source") or "unknown") if payload else None,
            received_at=(payload or {}).get("data_received_at"), bar_event_at=bar_event_at,
            snapshot_saved=status == "snapshot_saved",
            result={"name": name, "records": len(records), "status": status,
                    "task_source": task.get("source")},
            error_class=type(error).__name__ if isinstance(error, Exception) else ("provider_error" if error else None),
            now=now,
        )
        slot_statuses[code] = status if completed else "stale_lease_write_rejected"
    # Incremental evaluations update matured horizons while the run is active.
    review = intraday_forecast_journal.review_day(day, latest_by_code, now=now, codes={item["code"] for item in stocks})
    manifest.update({
        "last_poll_at": now.isoformat(timespec="seconds"),
        "latest_bar_by_code": dict(last_seen),
        "snapshot_count": sum(1 for item in intraday_forecast_journal.list_day(day) if item["code"] in {stock["code"] for stock in stocks}),
        "captured_this_poll": captured,
        "scored_by_horizon": {key: value["scored"] for key, value in review["summary_by_horizon"].items()},
        "last_errors": errors,
    })
    poll_ledger = list(manifest.get("poll_ledger") or [])
    poll_ledger.append({"slot_at": slot_at.isoformat(timespec="seconds"),
                        "attempted_n": len(claims), "completed_n": sum(
                            value != "stale_lease_write_rejected" for value in slot_statuses.values()),
                        "status_by_code": slot_statuses})
    manifest["poll_ledger"] = poll_ledger[-1000:]
    _save_manifest(manifest_path, manifest)
    LOG.info("poll %s: %d snapshots saved; total=%d; eligible stocks=%d; errors=%d", now.strftime("%H:%M:%S"), captured, manifest["snapshot_count"], len(stocks), len(errors))


def _write_report(day: str, stocks: list[dict[str, str]], manifest: dict[str, Any], manifest_path: Path | None = None) -> Path:
    now = dt.datetime.now(TZ)
    bars_by_code = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        futures = {item["code"]: executor.submit(_get_stock_kline_payload, item["code"], period="5m", limit=500) for item in stocks}
        for code, future in futures.items():
            payload, error = future.result()
            bars_by_code[code] = [] if error or not payload else payload.get("records", [])
    review = intraday_forecast_journal.review_day(day, bars_by_code, now=now, codes={item["code"] for item in stocks})
    per_code: dict[str, dict[str, Any]] = {item["code"]: {"name": item["name"], "count": 0, "confirmed": 0, "horizons": {str(h): {"hit": 0, "scored": 0, "error_sum": 0.0} for h in HORIZONS}} for item in stocks}
    for item in review["snapshots"]:
        target = per_code.get(item["code"])
        if not target:
            continue
        target["count"] += 1
        if any(value.get("direction") in {"up", "down"} for value in item.get("predictions", {}).values()):
            target["confirmed"] += 1
        for horizon, result in item["evaluation"].items():
            if result.get("status") != "scored":
                continue
            stats = target["horizons"][horizon]
            if result.get("direction_hit") is None:
                continue
            stats["scored"] += 1
            stats["hit"] += int(bool(result.get("direction_hit")))
            stats["error_sum"] += float(result.get("absolute_error_pp") or 0)
    lines = [
        f"# 盘中 5 分钟预测随机监控复盘 · {day}", "",
        f"- 监控区间：{manifest.get('started_at')} 至 {manifest.get('ended_at')}",
        f"- 冻结样本：沪深主板随机抽样 {len(stocks)} 只（排除创业板、科创板、北交所和 ST/退市股）；行情失败/热身不足不替换样本。",
        f"- 快照数：{review['snapshot_count']}；行情源：Sina 优先，缺失时使用 efinance 回退。",
        "- 评分：按 +5/+15/+30/+60 交易分钟的准确目标K线，分别检验实际输出的概率、价格及区间；未确认方向不计方向命中率，未输出价格不计价格误差。目标行情发生后补存的快照不计预测成绩。",
        "- 说明：这是本轮有限样本复盘，不等于长期预测胜率或收益保证。目标跨出当日交易时段的周期不纳入评分。", "",
        "## 全样本表现", "", "| 周期 | 概率/价格样本 | 方向样本 | 方向命中率 | 价格MAE | 概率Brier | 80%区间覆盖率 |", "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for horizon, stats in review["summary_by_horizon"].items():
        rate = "—" if stats["direction_hit_rate_pct"] is None else f"{stats['direction_hit_rate_pct']:.2f}%"
        error = "—" if stats["mean_absolute_error_pp"] is None else f"{stats['mean_absolute_error_pp']:.4f}"
        brier = "—" if stats.get("multiclass_brier") is None else f"{stats['multiclass_brier']:.5f}"
        coverage = "—" if stats.get("interval_80_coverage_pct") is None else f"{stats['interval_80_coverage_pct']:.2f}%"
        lines.append(f"| +{horizon} 分钟 | {stats['scored']} | {stats.get('direction_scored', stats['scored'])} | {rate} | {error} | {brier} | {coverage} |")
    lines.extend(["", "## 个股表现", "", "| 代码 | 名称 | 快照 | 确认方向 | +5m 命中/有方向评分 | +15m 命中/有方向评分 | +30m 命中/有方向评分 | +60m 命中/有方向评分 |", "|---|---|---:|---:|---:|---:|---:|---:|"])
    for code, item in per_code.items():
        values = [f"{item['horizons'][str(h)]['hit']}/{item['horizons'][str(h)]['scored']}" for h in HORIZONS]
        lines.append(f"| {code} | {item['name']} | {item['count']} | {item['confirmed']}/{item['count']} | {values[0]} | {values[1]} | {values[2]} | {values[3]} |")
    lines.extend(["", "## 纳入监控的随机样本", "", "| 代码 | 名称 | 行业 |", "|---|---|---|"])
    for item in stocks:
        lines.append(f"| {item['code']} | {item['name']} | {item.get('industry') or '—'} |")
    lines.append("")
    path = RESULTS_DIR / f"intraday_monitor_{day.replace('-', '')}_review.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    manifest.update({"status": "finished", "ended_at": now.isoformat(timespec="seconds"), "review_file": str(path), "final_summary_by_horizon": review["summary_by_horizon"], "snapshot_count": review["snapshot_count"]})
    _save_manifest(manifest_path or _manifest_path(day), manifest)
    return path


def _seconds_to_next_poll(now: dt.datetime) -> float:
    next_minute = ((now.minute // 5) + 1) * 5
    next_time = now.replace(second=10, microsecond=0)
    if next_minute >= 60:
        next_time = (now.replace(minute=0, second=10, microsecond=0) + dt.timedelta(hours=1))
    else:
        next_time = now.replace(minute=next_minute, second=10, microsecond=0)
    return max(1.0, (next_time - now).total_seconds())


def _run_monitor(args, day: str, now: dt.datetime) -> int:
    from data_store.connection import get_conn
    from data_store.intraday_task_repo import expire_open_tasks

    if args.resume:
        resumable = _latest_resumable_manifest(day)
        if resumable is None:
            LOG.error("没有找到可恢复的未完成冻结清单: %s", day)
            return 4
        manifest_path, manifest = resumable
        stocks = manifest["stocks"]
        seed = int(manifest["seed"])
        manifest["status"] = "running"
        manifest["resumed_at"] = now.isoformat(timespec="seconds")
        last_seen = dict(manifest.get("latest_bar_by_code") or {})
        run_id = str(manifest.get("run_id") or f"intraday:{day}:{seed}")
        manifest["run_id"] = run_id
        # Slots missed while offline are terminally recorded as missed; historical
        # backfill later must not manufacture an intraday forecast for them.
        expire_open_tasks(get_conn(), run_id=run_id, before=now, now=now)
        LOG.info("恢复冻结清单 %s，seed=%s，原股票数=%d", manifest_path.name, seed, len(stocks))
    else:
        if now.date().isoformat() != day or now.weekday() >= 5 or now.time() >= dt.time(15, 0):
            LOG.error("当前不是可启动盘中监控的交易时段: %s", now.isoformat(timespec="seconds"))
            return 2
        seed = args.seed if args.seed is not None else int(now.strftime("%Y%m%d%H%M%S"))
        manifest_path = _manifest_path(day, seed)
        if manifest_path.exists():
            LOG.error("该 seed 的清单已存在；请使用 --resume 恢复或指定新 seed: %s", manifest_path)
            return 5
        LOG.info("冻结随机沪深主板股票池，目标 %d 只", args.count)
        stocks, rejected = _select_stocks(args.count, now, seed)
        if not stocks:
            LOG.error("证券主列表未返回符合静态资格条件的股票，监控未启动")
            return 3
        manifest = {
            "monitor_date": day, "status": "running", "started_at": now.isoformat(timespec="seconds"),
            "ended_at": None, "seed": seed, "run_id": f"intraday:{day}:{seed}",
            "selection": "冻结随机沪深主板池；排除创业板/科创板/北交所/ST/退市股；行情缺失/过期/热身不足均保留在样本中",
            "poll_interval_minutes": 5, "count_requested": args.count, "count_selected": len(stocks),
            "stocks": stocks, "rejected_sample": rejected[:100], "snapshot_count": 0,
            "last_errors": [], "latest_bar_by_code": {}, "poll_ledger": [],
        }
        last_seen = {}
    _save_manifest(manifest_path, manifest)
    print("MONITOR_SELECTED=" + json.dumps(stocks, ensure_ascii=False), flush=True)
    LOG.info("监控名单: %s", ", ".join(f"{item['code']} {item['name']}" for item in stocks))
    close_hour, close_minute = (int(part) for part in args.close_time.split(":"))
    close_time = dt.time(close_hour, close_minute)
    if now.date().isoformat() == day and now.time() < close_time:
        _poll_once(stocks, day, last_seen, manifest, manifest_path)
    while now.date().isoformat() == day and now.time() < close_time:
        now = dt.datetime.now(TZ)
        if now.time() >= close_time:
            break
        time.sleep(min(_seconds_to_next_poll(now), max(1.0, (dt.datetime.combine(now.date(), close_time, TZ) - now).total_seconds())))
        now = dt.datetime.now(TZ)
        if now.time() >= dt.time(11, 30) and now.time() < dt.time(13, 5):
            continue
        _poll_once(stocks, day, last_seen, manifest, manifest_path)
    manifest["status"] = "finalizing"
    manifest["ended_at"] = dt.datetime.now(TZ).isoformat(timespec="seconds")
    _save_manifest(manifest_path, manifest)
    report = _write_report(day, stocks, manifest, manifest_path)
    LOG.info("收盘复盘报告已写入 %s", report)
    print("MONITOR_REPORT=" + str(report), flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=20, help="冻结的随机股票数量；行情失败不替换样本")
    parser.add_argument("--seed", type=int, default=None, help="随机抽样种子；缺省使用当日日期与启动时刻生成")
    parser.add_argument("--resume", action="store_true", help="恢复本交易日最近一个未完成的冻结股票池")
    parser.add_argument("--date", default=None, help="恢复指定交易日清单（YYYY-MM-DD）；仅与 --resume 一起使用")
    parser.add_argument("--close-time", default="15:03", help="收盘复盘完成时间，Asia/Shanghai")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    now = dt.datetime.now(TZ)
    if args.date and not args.resume:
        parser.error("--date 仅可与 --resume 一起使用")
    day = args.date or now.date().isoformat()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        parser.error("--date 必须为 YYYY-MM-DD")
    if not 1 <= args.count <= 2000:
        parser.error("--count 必须在 1 到 2000 之间")

    try:
        with _monitor_process_lock(day):
            return _run_monitor(args, day, now)
    except RuntimeError as exc:
        LOG.error("无法启动盘中监控: %s", exc)
        return 6


if __name__ == "__main__":
    raise SystemExit(main())
