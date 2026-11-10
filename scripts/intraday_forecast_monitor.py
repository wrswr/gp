"""Capture random Shanghai/Shenzhen main-board five-minute scenarios until close.

Run inside the Lumo Trade image. Snapshots are stored in the shared SQLite DB,
and a JSON manifest plus a Markdown close review are written under results/.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime as dt
import json
import logging
import os
import random
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.intraday_entry_review import analyze_intraday_entry
from analysis.intraday_calibrated_model import HORIZONS, VERSION, predict  # noqa: E402
from data_store import calendar_repo  # noqa: E402
from data_store.capture_task_repo import CaptureTaskRepository  # noqa: E402
from data_store.connection import db_path, get_conn  # noqa: E402
from webui.services import intraday_forecast_journal  # noqa: E402
from webui.services import intraday_prediction_service  # noqa: E402
from webui.services.kline_default_adapters import build_default_stock_kline_service  # noqa: E402
from webui.services.market_intelligence import MarketIntelligenceService  # noqa: E402


TZ = ZoneInfo("Asia/Shanghai")
MODEL_VERSION = VERSION
LOG = logging.getLogger("intraday_forecast_monitor")
USER_DIR = Path(os.environ.get("KRONOS_USER_DIR") or ROOT / "runtime")
RESULTS_DIR = Path(os.environ.get("KRONOS_RESULTS_DIR") or USER_DIR / "results")
KLINE_SERVICE = build_default_stock_kline_service(USER_DIR / "data")
MARKET_SERVICE = MarketIntelligenceService()
SELECTION_VERSION = "random-sh-mainboard-capacity-v2"
CAPTURE_FREQUENCY = "5m"
CAPTURE_LEASE_SECONDS = 300
CAPTURE_RETRY_SECONDS = 20
CAPTURE_SLOT_GRACE_SECONDS = 120


class CaptureReceiptUnlinked(ValueError):
    """A prediction transaction whose W3 receipt cannot be tied to its task."""


def _get_stock_kline_payload(code: str, period: str = "5m", limit: int = 500):
    return KLINE_SERVICE.get_payload(
        code, period=period, limit=limit, force_refresh=True, purpose="current_review",
    )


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
    """Return the resumable manifest path; ``seed`` is accepted for legacy callers.

    The seed is part of the immutable manifest payload, not the filename, so
    changing it here would create parallel manifests for one trading date.
    """
    results = RESULTS_DIR
    results.mkdir(parents=True, exist_ok=True)
    return results / f"intraday_monitor_{day.replace('-', '')}_manifest.json"


def _latest_resumable_manifest(day: str) -> tuple[Path, dict[str, Any]] | None:
    """Load an unfinished daily manifest without changing its frozen pool."""
    path = _manifest_path(day)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("status") not in {"running", "finalizing", "paused"}:
        return None
    return path, payload


def _save_manifest(path: Path, manifest: dict[str, Any]) -> None:
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def _load_frozen_capacity_pool(path: str | Path) -> tuple[list[dict[str, str]], str, str]:
    """Load an explicitly audited capacity pool without silently changing members.

    Returns (stocks, repository_pool_sha256, campaign_payload_sha256). The two
    hashes intentionally have different contracts and must never be compared
    with each other.
    """
    source = Path(path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("selection_purpose") != "capacity_research":
        raise ValueError("pool-file selection_purpose 必须为 capacity_research")
    selection_version = str(payload.get("selection_version") or "").strip()
    stocks_raw = payload.get("stocks")
    if not selection_version or not isinstance(stocks_raw, list) or not 1 <= len(stocks_raw) <= 200:
        raise ValueError("pool-file 必须含 selection_version 和 1 到 200 只股票")
    stocks: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in stocks_raw:
        if not isinstance(raw, dict):
            raise ValueError("pool-file 股票条目必须为对象")
        code = str(raw.get("code") or "").strip()
        name = str(raw.get("name") or "").strip()
        if not re.fullmatch(r"(?:600|601|603|605|000|001|002|003)\d{3}", code):
            raise ValueError(f"非法沪深主板代码: {code!r}")
        if code in seen:
            raise ValueError(f"pool-file 股票代码重复: {code}")
        if not name:
            raise ValueError(f"pool-file 股票名称为空: {code}")
        seen.add(code)
        stocks.append({"code": code, "name": name})
    repository_payload, repository_hash = CaptureTaskRepository._pool_payload(stocks)
    campaign_payload = json.dumps(
        {"selection_purpose": "capacity_research", "selection_version": selection_version, "stocks": stocks},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    import hashlib
    campaign_hash = hashlib.sha256(campaign_payload.encode("utf-8")).hexdigest()
    return stocks, repository_hash, campaign_hash


def _campaign_run_key(campaign_id: str, day: str, selection_version: str = SELECTION_VERSION) -> str:
    if not campaign_id or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for ch in campaign_id):
        raise ValueError("campaign_id 格式非法")
    return f"intraday-monitor:{campaign_id}:{day}:{selection_version}"


def _aware_stamp(value: str) -> dt.datetime:
    stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return stamp.replace(tzinfo=TZ) if stamp.tzinfo is None else stamp.astimezone(TZ)


def _session_slot_ends(day: str) -> list[dt.datetime]:
    """Return expected completed-bar boundaries for exchange continuous sessions."""
    base = dt.date.fromisoformat(day)
    slots: list[dt.datetime] = []
    for start, end in ((dt.time(9, 35), dt.time(11, 30)), (dt.time(13, 5), dt.time(15, 0))):
        cursor = dt.datetime.combine(base, start, TZ)
        stop = dt.datetime.combine(base, end, TZ)
        while cursor <= stop:
            slots.append(cursor)
            cursor += dt.timedelta(minutes=5)
    return slots


def _task_rows(stocks: list[dict[str, Any]], day: str) -> list[dict[str, Any]]:
    rows = []
    for slot_end in _session_slot_ends(day):
        for stock in stocks:
            rows.append({
                "instrument_id": str(stock["code"]).zfill(6),
                "frequency": CAPTURE_FREQUENCY,
                "slot_end": slot_end,
                "due_at": slot_end + dt.timedelta(seconds=10),
                "deadline_at": slot_end + dt.timedelta(seconds=CAPTURE_SLOT_GRACE_SECONDS),
            })
    return rows


def _task_worker_id() -> str:
    return f"{os.getpid()}-{uuid.uuid4().hex[:12]}"


def _assert_lab_runtime_paths() -> None:
    """Bound capture writes to the project or its explicitly mounted runtime."""
    from webui.services.user_context import current_user_id

    active_user = current_user_id()
    sqlite_env = os.environ.get("KRONOS_SQLITE_PATH")
    if active_user is not None and (active_user != "legacy" or not sqlite_env):
        raise RuntimeError("Capture requires a standalone process or an explicit legacy database")
    runtime_root = Path(os.environ.get("LUMO_INTRADAY_RUNTIME_ROOT") or ROOT).resolve()
    sqlite_path = Path(sqlite_env) if sqlite_env else Path(
        os.environ.get("KRONOS_DATA_DIR") or ROOT / "data"
    ) / "lumo_data.sqlite"
    for label, path in (("SQLite", sqlite_path), ("user", USER_DIR), ("results", RESULTS_DIR)):
        if not path.resolve().is_relative_to(runtime_root):
            raise RuntimeError(f"Capture {label} path must stay inside {runtime_root}: {path}")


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


def _next_retry_at(now: dt.datetime, deadline_at: str) -> dt.datetime:
    retry_at = now + dt.timedelta(seconds=CAPTURE_RETRY_SECONDS)
    return min(retry_at, _aware_stamp(deadline_at))


def _fetch(
    code: str, name: str, industry: str, now: dt.datetime, *, forecast: bool = True,
    deadline_at: str | dt.datetime | None = None,
) -> tuple[str, str, list[dict[str, Any]], dict[str, Any] | None, str | None]:
    try:
        request_started_at = now.replace(tzinfo=TZ) if now.tzinfo is None else now.astimezone(TZ)
        if deadline_at is not None and dt.datetime.now(TZ) >= _aware_stamp(
            deadline_at.isoformat() if isinstance(deadline_at, dt.datetime) else deadline_at
        ):
            return code, name, [], None, "deadline_expired: worker启动时已超过采集时槽截止时间；跳过行情请求"
        payload, error = _get_stock_kline_payload(code, period="5m", limit=500)
        response_validated_at = dt.datetime.now(TZ)
        if error:
            return code, name, [], None, error
        if not payload or not payload.get("records"):
            return code, name, [], None, "5分钟K线为空"
        # A live fetch can finish after _poll_once started. Compare receipt
        # evidence with the injected clock after the response has returned.
        validation_clock = response_validated_at
        source = str(payload.get("source") or "").strip().lower()
        cache_status = str(payload.get("cache_status") or "").strip().lower()
        stale_value = payload.get("data_stale")
        received_raw = payload.get("received_at")
        reason = None
        if source not in {"sina", "efinance"}:
            reason = "行情来源不在在线来源白名单"
        elif cache_status not in {"seeded", "incremental", "provider_fallback"}:
            reason = "行情不是本轮在线拉取结果"
        elif stale_value is not False:
            reason = "行情源标记为过期或未提供新鲜度证明"

        received_dt = None
        if reason is None:
            try:
                received_dt = dt.datetime.fromisoformat(str(received_raw).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                reason = "received_at 缺失或格式无效"
            else:
                if received_dt.tzinfo is None or received_dt.utcoffset() is None:
                    reason = "received_at 缺少时区"
                else:
                    received_dt = received_dt.astimezone(TZ)
                    current = validation_clock.replace(tzinfo=TZ) if validation_clock.tzinfo is None else validation_clock.astimezone(TZ)
                    age_seconds = (current - received_dt).total_seconds()
                    if age_seconds < 0:
                        reason = "received_at 晚于本轮采集时钟"
                    elif age_seconds > CAPTURE_SLOT_GRACE_SECONDS:
                        reason = "received_at 超出时槽新鲜度窗口"

        if reason:
            evidence = (
                f"行情证据校验失败: source={source or 'unknown'} "
                f"cache_status={cache_status or 'unknown'} "
                f"data_stale={stale_value!r} received_at={received_raw or 'unknown'}; {reason}; "
                f"request_started_at={request_started_at.isoformat(timespec='seconds')} "
                f"response_validated_at={response_validated_at.isoformat(timespec='seconds')}"
            )
            return code, name, [], None, evidence

        records = [dict(
            row,
            _data_source=source,
            _received_at=received_raw,
            _received_at_origin="collection_event",
            _bar_timestamp_convention=payload.get("bar_timestamp_convention") or "unknown",
            _source_received_at=payload.get("source_received_at"),
            _cache_status=cache_status,
            _cache_age_seconds=payload.get("cache_age_seconds"),
            _data_stale=stale_value,
            _monitor_request_started_at=request_started_at.isoformat(timespec="seconds"),
            _monitor_response_validated_at=response_validated_at.isoformat(timespec="seconds"),
            _source_contract_version=payload.get("source_contract_version") or "unknown",
        ) for row in payload["records"]]
        snapshot = forecast_snapshot(code, records, now) if forecast else None
        return code, name, records, snapshot, None
    except Exception as exc:  # keep a single provider failure from ending the run
        return code, name, [], None, str(exc)


def _select_stocks(count: int, now: dt.datetime, seed: int) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Freeze research identities from the market universe without Kline substitution."""
    rows = MARKET_SERVICE.fetch_market_cloud_stocks(limit=6000, force_refresh=True)
    unique: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not _eligible(row):
            continue
        code = str(row["code"]).zfill(6)
        unique.setdefault(code, row)
    pool = list(unique.values())
    random.Random(seed).shuffle(pool)
    selected = [
        {"code": str(row["code"]).zfill(6), "name": str(row.get("name") or ""),
         "industry": str(row.get("industry") or ""), "source": "not_fetched",
         "selection_source": "market_universe"}
        for row in pool[:count]
    ]
    return selected, []


def _preflight_stocks(stocks: list[dict[str, str]], now: dt.datetime) -> list[dict[str, Any]]:
    """Record Kline availability after pool freeze; never removes or replaces identities."""
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        futures = {
            executor.submit(_fetch, item["code"], item.get("name", ""), item.get("industry", ""), now, forecast=False): item
            for item in stocks
        }
        for future in concurrent.futures.as_completed(futures):
            item = futures[future]
            code, _name, records, _snapshot, error = future.result()
            reason = error or ""
            error_class = None
            if error:
                if re.search(r"停牌|无成交|无交易|暂无.*分钟", error):
                    error_class = "no_observation"
                else:
                    error_class = "source_error"
            else:
                convention = records[0].get("_bar_timestamp_convention", "unknown") if records else "unknown"
                assessment = analyze_intraday_entry(records, now=now, context={"bar_timestamp_convention": convention})
                if assessment.get("bar_count", 0) < 13 or assessment.get("state") in {"data_stale", "outside_session", "data_insufficient", "unavailable"}:
                    error_class = "no_observation"
                    reason = f"预检行情不可用: {assessment.get('state') or 'bar_count_insufficient'}"
            results.append({"code": code, "available": error_class is None, "error_class": error_class,
                            "reason": reason or None, "received_at": records[0].get("_received_at") if records else None})
    results.sort(key=lambda item: item["code"])
    return results


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile / 100.0
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * fraction, 3)


def _capacity_metrics(
    stocks: list[dict[str, str]], tasks: list[dict[str, Any]], day: str,
    now: dt.datetime, latency_samples: dict[str, float],
) -> dict[str, Any]:
    slots = _session_slot_ends(day)
    pool_size = len(stocks)
    task_by_slot: dict[str, list[dict[str, Any]]] = {slot.isoformat(timespec="seconds"): [] for slot in slots}
    for task in tasks:
        key = _aware_stamp(task["slot_end"]).isoformat(timespec="seconds")
        if key in task_by_slot:
            task_by_slot[key].append(task)
    by_slot: dict[str, Any] = {}
    observed_count = 0
    for slot in slots:
        key = slot.isoformat(timespec="seconds")
        rows = task_by_slot[key]
        due = now >= slot + dt.timedelta(seconds=10)
        status_counts: dict[str, int] = {}
        error_counts: dict[str, int] = {}
        valid_latency = 0
        for task in rows:
            status = str(task.get("status") or "scheduled")
            status_counts[status] = status_counts.get(status, 0) + 1
            error_class = task.get("error_class")
            if error_class:
                error_counts[str(error_class)] = error_counts.get(str(error_class), 0) + 1
            if due and status != "scheduled" and error_class != "deadline":
                observed_count += 1
                if str(task.get("task_id")) in latency_samples:
                    valid_latency += 1
        missing_count = max(0, pool_size - sum(1 for task in rows if task.get("status") == "completed")) if due else 0
        by_slot[key] = {
            "expected_pool_size": pool_size, "due": due,
            "pending_count": max(0, pool_size - len(rows)) + (status_counts.get("scheduled", 0) if not due else 0),
            "missing_count": missing_count, "status_counts": status_counts,
            "error_class_counts": error_counts, "latency_n": valid_latency,
            "latency_missing_n": max(0, sum(1 for task in rows if due and task.get("status") != "scheduled" and task.get("error_class") != "deadline") - valid_latency),
        }
    valid_values = [float(value) for value in latency_samples.values()]
    return {
        "pool_size": pool_size, "calendar_slot_count": len(slots),
        "task_denominator": pool_size * len(slots), "as_of": now.isoformat(timespec="seconds"),
        "observed_due_task_count": observed_count,
        "missing_policy": "只对 due_at 已到且已进入处理状态的任务计 missing；未来槽为 pending；延迟统计仅取已提交且有有效 received_at 的任务，missing_n=已观察任务数-N。",
        "by_slot": by_slot,
        "latency": {"received_at_minus_slot_end_seconds": {
            "n": len(valid_values), "missing_n": max(0, observed_count - len(valid_values)),
            "p50": _percentile(valid_values, 50), "p95": _percentile(valid_values, 95),
            "p99": _percentile(valid_values, 99),
        }},
    }

def _poll_once(
    stocks: list[dict[str, str]], day: str, run_id: str, worker_id: str,
    repository: CaptureTaskRepository, manifest: dict[str, Any], manifest_path: Path,
) -> None:
    started_at = dt.datetime.now(TZ)
    claims = repository.claim_due_tasks(
        run_id, worker_id, now=started_at, lease_seconds=CAPTURE_LEASE_SECONDS,
        limit=max(100, len(stocks) * 2),
    )
    by_code = {str(item["code"]).zfill(6): item for item in stocks}
    tasks_by_code: dict[str, list[dict[str, Any]]] = {}
    for task in claims:
        code = str(task["instrument_id"]).zfill(6)
        if code in by_code:
            tasks_by_code.setdefault(code, []).append(task)
    latency_samples = dict(manifest.get("capacity_latency_samples") or {})
    captured = 0
    errors: list[dict[str, Any]] = []
    latest_by_code: dict[str, list[dict[str, Any]]] = {}
    expired_task_ids: set[str] = set()
    cancelled_before_start = 0
    in_flight_at_deadline: int | None = None
    expiry_swept = False
    futures: dict[concurrent.futures.Future, str] = {}

    def expire_task(task: dict[str, Any], current: dt.datetime, reason: str = "采集请求超过时槽截止时间") -> None:
        nonlocal expiry_swept
        task_id = str(task["task_id"])
        if task_id in expired_task_ids:
            return
        expired_task_ids.add(task_id)
        # fail_task correctly rejects writes after deadline_at. At the same boundary,
        # expire_overdue_tasks performs the repository's fenced terminal transition
        # under its writer lock, independent of the still-open worker lease.
        if not expiry_swept:
            repository.expire_overdue_tasks(run_id, now=current, clock=lambda: dt.datetime.now(TZ))
            expiry_swept = True
        try:
            _record_failed_prediction_attempt(task, current, reason)
        except Exception as exc:
            errors.append({"code": str(task.get("instrument_id") or "").zfill(6),
                           "slot_end": task.get("slot_end"),
                           "message": f"截止失败分母留存失败: {exc}",
                           "error_class": "prediction_attempt_journal_error"})

    def fail(task: dict[str, Any], current: dt.datetime, message: str, error_class: str, retryable: bool) -> None:
        code = str(task["instrument_id"]).zfill(6)
        deadline = _aware_stamp(task["deadline_at"])
        if current >= deadline:
            error_class, retryable = "deadline_expired", False
        ok = repository.fail_task(
            task["task_id"], worker_id, int(task["fencing_token"]), error=message,
            error_class=error_class, retryable=retryable,
            next_due_at=_next_retry_at(current, task["deadline_at"]) if retryable else None, now=current,
        )
        if ok:
            errors.append({"code": code, "slot_end": task["slot_end"], "message": message, "error_class": error_class})
            if not retryable:
                try:
                    _record_failed_prediction_attempt(task, current, message)
                except Exception as exc:
                    errors.append({"code": code, "slot_end": task["slot_end"],
                                   "message": f"失败分母留存失败: {exc}",
                                   "error_class": "prediction_attempt_journal_error"})

    def process_result(code: str, result: tuple, task: dict[str, Any]) -> None:
        nonlocal captured
        task_id = str(task["task_id"])
        if task_id in expired_task_ids:
            return
        current = dt.datetime.now(TZ)
        deadline = _aware_stamp(task["deadline_at"])
        if current >= deadline:
            expire_task(task, current)
            return
        _, _, records, _forecast, error = result
        if error or not records:
            message = error or "行情源未返回分钟记录"
            suspended = bool(re.search(r"停牌|无成交|无交易|暂无.*分钟", message))
            fail(task, current, message, "no_observation" if suspended else "source_error", not suspended)
            return

        received_at = records[0].get("_received_at")
        expected_close = _aware_stamp(task["slot_end"])
        received_dt = _aware_stamp(received_at) if received_at else None
        if received_dt is None or received_dt < expected_close or received_dt > deadline:
            message = (
                f"行情接收时间不在目标时槽内: received_at={received_at or 'unknown'}; "
                f"slot_end={expected_close.isoformat(timespec='seconds')}"
            )
            fail(task, current, message, "no_observation", True)
            return

        convention = records[0].get("_bar_timestamp_convention", "unknown")
        review_now = analyze_intraday_entry(records, now=current, context={"bar_timestamp_convention": convention})
        observed_close = review_now.get("latest_bar_closed_at")
        observed_dt = _aware_stamp(observed_close) if observed_close else None
        if observed_dt is None or observed_dt < expected_close - dt.timedelta(seconds=1):
            fail(task, current, "尚未观察到该时槽的已收完 K 线", "no_observation", True)
            return
        if observed_dt > expected_close + dt.timedelta(seconds=10):
            fail(task, current, f"未按时观察到目标时槽；最新完成K线为 {observed_dt.isoformat(timespec='seconds')}", "deadline_expired", False)
            return
        token = int(task["fencing_token"])
        if not repository.transition(task_id, worker_id, token, "fetched", result_ref="bar_payload_received", now=current):
            errors.append({"code": code, "slot_end": task["slot_end"], "message": "租约在取数后失效，忽略过期 worker 结果"})
            return
        if not repository.transition(task_id, worker_id, token, "validated", result_ref="exact_slot_bar_validated", now=current):
            errors.append({"code": code, "slot_end": task["slot_end"], "message": "目标K线校验后租约失效"})
            return
        if review_now.get("state") in {"data_stale", "outside_session", "data_insufficient", "unavailable"}:
            fail(task, current, f"现有采集门控未放行: {review_now.get('state')}", "no_observation", False)
            return

        try:
            prepared = intraday_prediction_service.prepare_collection(
                code, records, review_now["latest_bar_at"], now=dt.datetime.now(TZ), allow_forecast=convention == "end",
                data_source=records[0].get("_data_source"), received_at=records[0].get("_received_at"),
                run_id=str(task_id),
            )
            commit = repository.commit_capture_result(
                task_id, worker_id, token,
                lambda conn: _persist_capture_receipt(prepared, conn, task),
                clock=lambda: dt.datetime.now(TZ),
            )
            if not commit.get("committed"):
                errors.append({"code": code, "slot_end": task["slot_end"], "message": f"原子留存未提交: {commit.get('reason')}"})
                return
            if commit.get("duplicate"):
                try:
                    receipt = json.loads(commit.get("result_ref") or "{}")
                except (TypeError, json.JSONDecodeError):
                    receipt = {}
            else:
                receipt = commit.get("receipt") or {}
            captured += int(bool((receipt.get("snapshot") or {}).get("saved")))
            latency_samples[task_id] = round((received_dt - expected_close).total_seconds(), 3)
            latest_by_code[code] = records
        except Exception as exc:
            current = dt.datetime.now(TZ)
            retryable = current < deadline
            invalid_receipt = isinstance(exc, CaptureReceiptUnlinked)
            fail(task, current, f"多周期训练样本采集失败: {exc}",
                 "invalid_payload" if invalid_receipt else (
                     "label_conflict" if isinstance(exc, intraday_prediction_service.LabelPlanConflict) else "journal_error"
                 ), False if invalid_receipt else retryable)

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=6)
    try:
        for code, code_tasks in tasks_by_code.items():
            request_deadline = min(_aware_stamp(task["deadline_at"]) for task in code_tasks)
            futures[executor.submit(
                _fetch, code, by_code[code].get("name", ""), by_code[code].get("industry", ""), started_at,
                forecast=False, deadline_at=request_deadline,
            )] = code

        while futures:
            done, _ = concurrent.futures.wait(
                tuple(futures), timeout=0.1, return_when=concurrent.futures.FIRST_COMPLETED,
            )
            # Consume each finished response immediately; faster securities do not wait for a slow tail.
            for future in done:
                code = futures.pop(future)
                try:
                    result = future.result()
                except Exception as exc:
                    result = (code, by_code[code].get("name", ""), [], None, str(exc))
                current = dt.datetime.now(TZ)
                for task in tasks_by_code.get(code, []):
                    process_result(code, result, task)

            current = dt.datetime.now(TZ)
            expired_codes: set[str] = set()
            for code, code_tasks in tasks_by_code.items():
                if any(current >= _aware_stamp(task["deadline_at"]) for task in code_tasks if str(task["task_id"]) not in expired_task_ids):
                    expired_codes.add(code)
            if expired_codes:
                active_count = sum(1 for future in futures if future.running())
                if in_flight_at_deadline is None:
                    in_flight_at_deadline = active_count
                for code_tasks in tasks_by_code.values():
                    for task in code_tasks:
                        if current >= _aware_stamp(task["deadline_at"]):
                            expire_task(task, current)
                for future, code in list(futures.items()):
                    code_tasks = tasks_by_code.get(code, [])
                    if all(current >= _aware_stamp(task["deadline_at"]) for task in code_tasks):
                        if future.cancel():
                            cancelled_before_start += 1
                            futures.pop(future, None)
                # Already-running synchronous HTTP requests cannot be interrupted. Keep this poll
                # open and drain them before returning, so no workers accumulate across slots.
                if futures:
                    time.sleep(0.01)

    finally:
        shutdown = getattr(executor, "shutdown", None)
        if shutdown is not None:
            shutdown(wait=True, cancel_futures=True)
        else:
            executor.__exit__(None, None, None)

    scored = manifest.get("scored_by_horizon", {})
    if latest_by_code:
        review = intraday_forecast_journal.review_day(day, latest_by_code, now=dt.datetime.now(TZ), codes=set(latest_by_code))
        scored = {key: value["scored"] for key, value in review["summary_by_horizon"].items()}
    task_counts = repository.task_counts(run_id)
    all_tasks = repository.list_run_tasks(run_id)
    capacity = _capacity_metrics(stocks, all_tasks, day, dt.datetime.now(TZ), latency_samples)
    manifest.update({
        "run_id": run_id,
        "last_poll_at": dt.datetime.now(TZ).isoformat(timespec="seconds"),
        "snapshot_count": sum(1 for item in intraday_forecast_journal.list_day(day) if item["code"] in set(by_code)),
        "captured_this_poll": captured,
        "scored_by_horizon": scored,
        "task_counts": task_counts,
        "last_errors": errors,
        "capacity_latency_samples": latency_samples,
        "capacity_metrics": capacity,
        "poll_accounting": {
            "cancelled_before_start": cancelled_before_start,
            "in_flight_at_deadline": in_flight_at_deadline or 0,
            "active_sync_requests_interrupted": 0,
        },
    })
    _save_manifest(manifest_path, manifest)
    LOG.info("poll %s: %d snapshots saved; total=%d; claimed=%d; task_status=%s; errors=%d", dt.datetime.now(TZ).strftime("%H:%M:%S"), captured, manifest["snapshot_count"], len(claims), task_counts, len(errors))

def _canonical_horizon_plan(value: Any) -> dict[str, dict[str, Any]] | None:
    """Compare the immutable plan by instant, not by timezone spelling."""
    if not isinstance(value, dict):
        return None
    normalized: dict[str, dict[str, Any]] = {}
    try:
        for horizon, item in value.items():
            if not isinstance(item, dict):
                return None
            target_at = item.get("target_at")
            normalized[str(horizon)] = {
                "target_at": _aware_stamp(target_at) if target_at is not None else None,
                "target_rule_version": item.get("target_rule_version"),
                "state": item.get("state"),
                "reason": item.get("reason"),
            }
    except (TypeError, ValueError):
        return None
    return normalized


def _persist_capture_receipt(prepared: dict[str, Any], conn, task: dict[str, Any]) -> dict[str, Any]:
    """Persist prepared sample/labels/snapshot on the repository's transaction connection."""
    result = intraday_prediction_service.persist_prepared(prepared, conn)
    snapshot = result.get("snapshot") or {}
    prediction_run = result.get("prediction_run") or {}
    from data_store.prediction_input_ref import get_run

    stored_run = get_run(str(prediction_run.get("run_id") or ""), conn=conn)
    # The persisted, immutable W3 plan is authoritative. UI-facing horizons
    # can be enriched or reformatted and must never determine task success.
    raw_plan = prediction_run.get("horizon_plan")
    horizons = {}
    for horizon, item in (raw_plan.items() if isinstance(raw_plan, dict) else []):
        if not isinstance(item, dict):
            continue
        horizons[str(horizon)] = {
            "target_at": item.get("target_at"),
            "target_rule_version": item.get("target_rule_version"),
            "state": item.get("state"),
            "reason": item.get("reason"),
        }
    try:
        slot_end = _aware_stamp(task["slot_end"]).isoformat(timespec="seconds")
    except (KeyError, TypeError, ValueError):
        slot_end = None
    expected_code = str(task.get("instrument_id") or "").zfill(6)
    actual_code = str(prepared.get("code") or "").zfill(6)
    same_instrument = bool(expected_code and expected_code == actual_code)
    expected_run_id = str(task.get("task_id") or "")
    linked_run_id = str(prediction_run.get("run_id") or prepared.get("run_id") or "")
    same_run = bool(expected_run_id and expected_run_id == linked_run_id)
    # W3's input_ref_id is a stable reference to its immutable input batch; keep
    # it distinct from both content hashes in the task receipt.
    ref_id = str(prediction_run.get("input_ref_id") or "")
    batch_id = str(prediction_run.get("input_batch_id") or "")
    ref_hash = str(prediction_run.get("input_sha256") or "")
    batch_hash = str(prediction_run.get("input_batch_sha256") or prepared.get("input_batch_sha256") or "")
    try:
        same_slot = bool(slot_end and prepared.get("anchor_text")
                         and _aware_stamp(slot_end) == _aware_stamp(prepared["anchor_text"]))
    except (KeyError, TypeError, ValueError):
        same_slot = False
    expected_horizons = {"5", "15", "30", "60"}
    has_full_horizon_plan = set(horizons) == expected_horizons and all(
        item.get("state") in {"expected", "input_ready", "warmup", "missing", "stale", "abstained",
                              "pending", "matured", "source_incomplete", "actual_missing", "ambiguous"}
        and bool(str(item.get("target_rule_version") or "").strip())
        and (item.get("target_at") is None or bool(str(item.get("target_at")).strip()))
        for item in horizons.values()
    )
    try:
        stored_run_matches = bool(
            stored_run
            and slot_end
            and stored_run.get("run_id") == linked_run_id
            and str(stored_run.get("instrument_id") or "").zfill(6) == expected_code
            and str(stored_run.get("dataset") or "") == str(prediction_run.get("dataset") or "")
            and str(stored_run.get("frequency") or "") == str(task.get("frequency") or "5m")
            and _aware_stamp(stored_run.get("slot_end")) == _aware_stamp(slot_end)
            and _aware_stamp(stored_run.get("cutoff_at")) == _aware_stamp(prediction_run.get("cutoff_at"))
            and str(stored_run.get("input_batch_id") or "") == ref_id
            and str(stored_run.get("input_batch_id") or "") == batch_id
            and str(stored_run.get("input_sha256") or "") == ref_hash
            and str(stored_run.get("input_batch_sha256") or "") == batch_hash
            and str(stored_run.get("cutoff_policy_version") or "") == str(prediction_run.get("cutoff_policy_version") or "")
            and _aware_stamp(stored_run.get("as_of")) == _aware_stamp(prediction_run.get("as_of"))
            and (stored_run.get("received_at") is None and prediction_run.get("received_at") is None
                 or _aware_stamp(stored_run.get("received_at")) == _aware_stamp(prediction_run.get("received_at")))
            and str(stored_run.get("received_at_origin") or "") == str(prediction_run.get("received_at_origin") or "")
            and str(stored_run.get("source_contract_version") or "") == str(prediction_run.get("source_contract_version") or "")
            and str(stored_run.get("endpoint_id") or "") == str(prediction_run.get("endpoint_id") or "")
            and str(stored_run.get("feature_version") or "") == str(prediction_run.get("feature_version") or "")
            and stored_run.get("model_artifact_id") == prediction_run.get("model_artifact_id")
            and stored_run.get("model_sha256") == prediction_run.get("model_sha256")
            and _canonical_horizon_plan(stored_run.get("horizon_plan"))
                == _canonical_horizon_plan(raw_plan)
            and _canonical_horizon_plan(raw_plan) is not None
        )
    except (TypeError, ValueError):
        stored_run_matches = False
    try:
        policy = str(prediction_run.get("cutoff_policy_version") or "")
        cutoff = _aware_stamp(prediction_run.get("cutoff_at"))
        prepared_cutoff = _aware_stamp(prepared.get("cutoff_at"))
        as_of = _aware_stamp(prediction_run.get("as_of"))
        cutoff_matches = cutoff == prepared_cutoff
        if policy == "legacy-frozen-forecast-cutoff-v1":
            cutoff_matches = cutoff_matches and cutoff == _aware_stamp(slot_end)
        elif policy == "w3-input-availability-cutoff-v1":
            cutoff_matches = cutoff_matches and _aware_stamp(slot_end) <= cutoff <= as_of
            if any(item.get("state") in {"input_ready", "pending", "matured"} for item in horizons.values()):
                cutoff_matches = cutoff_matches and bool(prediction_run.get("received_at")) and (
                    _aware_stamp(prediction_run.get("received_at")) <= cutoff
                )
        else:
            cutoff_matches = False
    except (TypeError, ValueError):
        cutoff_matches = False
    try:
        prediction_ref_matches = bool(
            prediction_run.get("instrument_id")
            and str(prediction_run.get("instrument_id")).zfill(6) == expected_code
            and str(prediction_run.get("dataset") or "") == "ohlcv"
            and str(prediction_run.get("frequency") or "") == str(task.get("frequency") or "5m")
            and slot_end
            and _aware_stamp(prediction_run.get("slot_end")) == _aware_stamp(slot_end)
            and cutoff_matches
            and str(prediction_run.get("input_ref_id") or "") == batch_id
            and batch_id == str(prediction_run.get("input_batch_id") or "")
            and batch_id == str(prepared.get("input_batch_id") or "")
            and ref_hash == str(prepared.get("input_hash") or "")
            and batch_hash == str(prepared.get("input_batch_sha256") or "")
            and str(prediction_run.get("cutoff_policy_version") or "") == str(prepared.get("cutoff_policy_version") or "")
            and str(prediction_run.get("source_contract_version") or "")
                == str(prepared.get("input_provenance", {}).get("source_contract_version") or "unknown")
            and str(prediction_run.get("endpoint_id") or "")
                == str(prepared.get("input_provenance", {}).get("endpoint_id") or "unknown")
            and _aware_stamp(prediction_run.get("as_of")) == _aware_stamp(prepared.get("current"))
            and (prediction_run.get("received_at") is None and prepared.get("received_text") is None
                 or _aware_stamp(prediction_run.get("received_at")) == _aware_stamp(prepared.get("received_text")))
            and str(prediction_run.get("received_at_origin") or "") == str(prepared.get("received_origin") or "")
            and prediction_run.get("model_artifact_id") == prepared.get("model_identity")
            and prediction_run.get("model_sha256") == prepared.get("model_hash")
        )
    except (TypeError, ValueError):
        prediction_ref_matches = False
    linked = (same_instrument and same_run and same_slot and prediction_ref_matches
              and bool(ref_id and batch_id and ref_hash and batch_hash)
              and has_full_horizon_plan and stored_run_matches)
    if not linked:
        # Raising here rolls back the just-written W3 prediction/snapshot rows
        # with the capture task transaction. The caller records a terminal
        # per-horizon failure on the same run_id after rollback.
        raise CaptureReceiptUnlinked(
            "W3 prediction_run.horizon_plan 未与采集任务的股票/时槽/run/input refs 精确匹配"
        )
    return {
        "code": actual_code, "anchor_bar_at": prepared.get("anchor_text"),
        "monitor_run_id": task.get("run_id"), "task_id": task.get("task_id"),
        "instrument_id": task.get("instrument_id") or prepared.get("code"),
        "frequency": task.get("frequency") or "5m", "slot_end": slot_end,
        "cutoff_at": _aware_stamp(prediction_run["cutoff_at"]).isoformat(timespec="seconds"),
        "cutoff_policy_version": prediction_run["cutoff_policy_version"],
        "prediction_run_id": linked_run_id or None,
        "input_ref_id": ref_id or None,
        "input_batch_id": batch_id or None,
        "input_batch_sha256": batch_hash or None,
        "input_sha256": ref_hash or None,
        "as_of": prepared.get("current").isoformat(timespec="seconds") if prepared.get("current") else None,
        "received_at": prepared.get("received_text"),
        "received_at_origin": prepared.get("received_origin") or "unknown",
        "source_contract_version": str(prediction_run.get("source_contract_version") or "unknown"),
        "horizons": horizons,
        "audit_reference_state": "linked",
        "audit_reference_reason": None,
        "snapshot": {key: snapshot.get(key) for key in ("saved", "id", "created_at", "duplicate")},
        "new_labels_this_refresh": int(result.get("new_labels_this_refresh") or 0),
    }


def _record_failed_prediction_attempt(task: dict[str, Any], now: dt.datetime, reason: str) -> None:
    """Persist terminal capture failures in W3's per-horizon denominator.

    This runs only after the capture transaction has failed/rolled back, so
    W3 schema initialization is outside W2's DDL-denying transaction.
    Retryable attempts do not consume a final run_id; the terminal outcome
    records exactly one failed prediction opportunity.
    """
    from data_store.prediction_input_ref import ensure_schema, record_failed_run

    conn = get_conn()
    ensure_schema(conn)
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        record_failed_run(
            conn,
            run_id=str(task["task_id"]),
            instrument_id=str(task["instrument_id"]).zfill(6),
            slot_end=_aware_stamp(task["slot_end"]).isoformat(timespec="seconds"),
            as_of=_aware_stamp(now).isoformat(timespec="seconds"),
            state="missing",
            reason=str(reason)[:1000],
        )
        if owns_transaction:
            conn.commit()
    except Exception:
        if owns_transaction:
            conn.rollback()
        raise


def _write_report(day: str, stocks: list[dict[str, str]], manifest: dict[str, Any]) -> Path:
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
        f"- 样本：沪深主板随机抽样 {len(stocks)} 只（排除创业板、科创板、北交所和 ST/退市股）",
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
    _save_manifest(_manifest_path(day), manifest)
    return path


def _seconds_to_next_poll(now: dt.datetime) -> float:
    next_minute = ((now.minute // 5) + 1) * 5
    next_time = now.replace(second=10, microsecond=0)
    if next_minute >= 60:
        next_time = (now.replace(minute=0, second=10, microsecond=0) + dt.timedelta(hours=1))
    else:
        next_time = now.replace(minute=next_minute, second=10, microsecond=0)
    return max(1.0, (next_time - now).total_seconds())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--seed", type=int, default=None, help="随机抽样种子；缺省使用当日日期与启动时刻生成")
    parser.add_argument("--close-time", default="15:03", help="收盘复盘完成时间，Asia/Shanghai")
    parser.add_argument("--new-run", action="store_true", help="显式创建新采集 run；否则恢复当日同 selection version 的活动 run")
    parser.add_argument("--pool-file", help=argparse.SUPPRESS)
    parser.add_argument("--campaign-id", help=argparse.SUPPRESS)
    parser.add_argument("--trade-date", help=argparse.SUPPRESS)
    parser.add_argument("--resume", action="store_true", help="Resume the current trading day")
    parser.add_argument("--date", help="Trading date when resuming")
    args = parser.parse_args()
    if args.date and (not args.resume or args.trade_date):
        parser.error("--date requires --resume and cannot be combined with --trade-date")
    if args.resume and args.new_run:
        parser.error("--resume cannot be combined with --new-run")
    args.trade_date = args.trade_date or args.date
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.count < 1 or args.count > 200:
        LOG.error("--count 必须在 1 到 200 之间；拒绝静默截断")
        return 9
    if bool(args.pool_file) != bool(args.campaign_id):
        LOG.error("--pool-file 与 --campaign-id 必须同时提供")
        return 10
    frozen_stocks: list[dict[str, str]] | None = None
    frozen_pool_sha256: str | None = None
    campaign_pool_sha256: str | None = None
    campaign_selection_version: str | None = None
    if args.pool_file:
        try:
            frozen_stocks, frozen_pool_sha256, campaign_pool_sha256 = _load_frozen_capacity_pool(args.pool_file)
            frozen_payload = json.loads(Path(args.pool_file).read_text(encoding="utf-8"))
            campaign_selection_version = str(frozen_payload["selection_version"])
        except (OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
            LOG.error("冻结研究池无效；拒绝研判: %s", exc)
            return 10
        if len(frozen_stocks) != args.count:
            LOG.error("--count=%d 与冻结池股票数=%d 不一致", args.count, len(frozen_stocks))
            return 10
    now = dt.datetime.now(TZ)
    day = now.date().isoformat()
    if args.trade_date and args.trade_date != day:
        LOG.error("--trade-date 只能与系统当前本地交易日一致，禁止用过去日期制造实时预测: requested=%s current=%s", args.trade_date, day)
        return 11
    if now.weekday() >= 5 or now.time() >= dt.time(15, 0):
        LOG.error("当前不是可启动盘中监控的时段: %s", now.isoformat(timespec="seconds"))
        return 2
    try:
        _assert_lab_runtime_paths()
    except RuntimeError as exc:
        LOG.error("%s", exc)
        return 6
    # W2 requires exchange-calendar evidence; unknown calendar coverage must
    # not be silently treated as an ordinary weekday.
    open_day_keys = {str(value).replace("-", "") for value in calendar_repo.open_days()} if calendar_repo.has_data() else set()
    if day.replace("-", "") not in open_day_keys:
        LOG.error("交易日历没有确认 %s 为开市日；不创建采集任务", day)
        return 4

    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(_monitor_process_lock(day))
        except RuntimeError as exc:
            LOG.error("Capture lock could not be acquired: %s", exc)
            return 6
        return _capture_trading_day(
            args, now, day, frozen_stocks, frozen_pool_sha256,
            campaign_pool_sha256, campaign_selection_version,
        )


def _capture_trading_day(
    args, now, day, frozen_stocks, frozen_pool_sha256,
    campaign_pool_sha256, campaign_selection_version,
) -> int:
    repository = CaptureTaskRepository(db_path())
    business_connection = get_conn()  # triggers all application/journal schema setup before any atomic write
    if not repository.connection_matches_db(business_connection):
        LOG.error("任务库与业务/journal连接解析到不同 SQLite 文件；拒绝开始采集")
        return 7
    if business_connection.in_transaction:
        LOG.error("业务数据库在采集启动前已有未结束事务；拒绝运行以避免跨调用持锁")
        return 8
    # The fenced result callback rejects DDL by design. Bootstrap the W3
    # append-only input-reference tables before any capture transaction, on
    # the exact same business database the task repository just verified.
    try:
        from data_store.prediction_input_ref import ensure_schema as ensure_prediction_input_schema

        ensure_prediction_input_schema(business_connection)
    except Exception as exc:
        LOG.error("预测输入引用表初始化失败；拒绝创建/采集任务: %s", exc)
        return 12
    try:
        default_key = (
            _campaign_run_key(args.campaign_id, day, campaign_selection_version or SELECTION_VERSION)
            if args.campaign_id else f"intraday-monitor:{day}:{SELECTION_VERSION}"
        )
    except ValueError as exc:
        LOG.error("%s", exc)
        return 10
    idempotency_key = f"{default_key}:new:{uuid.uuid4()}" if args.new_run else default_key
    existing = repository.get_run_by_key(idempotency_key)
    if existing:
        if existing["status"] not in {"running", "paused", "finalizing"}:
            LOG.error("该 idempotency key 对应的 run 已终结；如需新一轮请显式使用 --new-run")
            return 5
        run = existing
        stocks = [dict(item) for item in run["pool"]]
        seed = int(run["selection_seed"])
        rejected = list((run.get("selection_metadata") or {}).get("rejected_candidates") or [])
        LOG.info("恢复固定股票池: run_id=%s, pool=%d, sha256=%s", run["run_id"], len(stocks), run["pool_sha256"])
    else:
        if args.resume:
            LOG.error("No active capture run to resume for %s", day)
            return 5
        seed = args.seed if args.seed is not None else int(now.strftime("%Y%m%d%H%M%S"))
        if frozen_stocks is not None:
            candidate_stocks, rejected = frozen_stocks, []
            seed = args.seed if args.seed is not None else int(campaign_pool_sha256[:8], 16)
            LOG.info("使用 campaign 固定研究池 %s: %d 只，campaign_sha256=%s", args.campaign_id, len(candidate_stocks), campaign_pool_sha256)
        else:
            LOG.info("从沪深主板合格股票中随机冻结 %d 只研究样本", args.count)
            candidate_stocks, rejected = _select_stocks(args.count, now, seed)
            if len(candidate_stocks) < args.count:
                LOG.error("沪深主板合格股票仅 %d 只，少于请求的 %d 只；不建短池、不请求K线", len(candidate_stocks), args.count)
                return 3
        run, _created = repository.get_or_create_active_run(
            idempotency_key=idempotency_key, trade_date=day, pool=candidate_stocks, seed=seed,
            selection_version=campaign_selection_version or SELECTION_VERSION,
            selection_metadata={
                "requested_count": args.count,
                "selection_purpose": "capacity_research" if args.campaign_id else "capacity_research",
                "selection_version": campaign_selection_version or SELECTION_VERSION,
                "campaign_id": args.campaign_id,
                "campaign_pool_sha256": campaign_pool_sha256,
                "rejected_candidates": rejected,
                "selection": "audited-frozen-capacity-research-pool" if args.campaign_id else "random-sh-mainboard-capacity-research",
                "candidate_source": "provided-audited-pool-file" if args.campaign_id else "MarketIntelligenceService.fetch_market_cloud_stocks",
                "candidate_received_at": now.isoformat(timespec="seconds"),
                "eligibility_rule": "沪深主板代码；排除创业板、科创板、北交所及ST/退市；K线可用性只记录为状态，不改变冻结样本池",
            },
            now=now,
        )
        stocks = [dict(item) for item in run["pool"]]
        seed = int(run["selection_seed"])
        rejected = list((run.get("selection_metadata") or {}).get("rejected_candidates") or [])
        LOG.info("已冻结股票池: run_id=%s, pool=%d, sha256=%s", run["run_id"], len(stocks), run["pool_sha256"])

    if frozen_stocks is not None:
        if run.get("pool_sha256") != frozen_pool_sha256:
            LOG.error("campaign 数据库 run 池哈希与提供池不一致；拒绝续跑: run=%s expected=%s", run.get("pool_sha256"), frozen_pool_sha256)
            return 12
        metadata = run.get("selection_metadata") or {}
        if metadata.get("campaign_id") != args.campaign_id or metadata.get("campaign_pool_sha256") != campaign_pool_sha256:
            LOG.error("campaign 元数据与冻结池不一致；拒绝续跑")
            return 12

    if not stocks:
        LOG.error("冻结 run 的股票池为空；拒绝继续")
        return 3
    repository.ensure_tasks(run["run_id"], _task_rows(stocks, day))
    manifest_path = _manifest_path(day)
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            manifest = {}
    else:
        manifest = {}
    if manifest.get("run_id") != run["run_id"]:
        manifest = {}
    # Preflight is a one-time observation after pool creation. Repeating it on
    # every resume consumes provider capacity and can steal the retry's response.
    preflight = manifest.get("kline_preflight") or [] if existing else _preflight_stocks(stocks, now)
    if not existing:
        LOG.info("冻结池K线预检完成: %d 只；预检只记录可用性，不替换股票", len(preflight))
    manifest.update({
        "run_id": run["run_id"], "idempotency_key": idempotency_key,
        "pool_sha256": run["pool_sha256"], "monitor_date": day, "status": "running",
        "started_at": manifest.get("started_at") or run.get("started_at") or now.isoformat(timespec="seconds"),
        "ended_at": None, "seed": seed,
        "selection": "冻结随机沪深主板股票池；排除创业板/科创板/北交所/ST/退市股；成员不因行情可用性变化",
        "poll_interval_minutes": 5, "count_requested": (run.get("selection_metadata") or {}).get("requested_count", args.count),
        "count_selected": len(stocks), "stocks": stocks, "rejected_candidates": rejected,
        "selection_purpose": (run.get("selection_metadata") or {}).get("selection_purpose", "capacity_research"),
        "selection_version": run.get("selection_version") or SELECTION_VERSION,
        "campaign_id": args.campaign_id,
        "campaign_pool_sha256": campaign_pool_sha256,
        "kline_preflight": preflight,
        "capacity_latency_samples": manifest.get("capacity_latency_samples") or {},
        "snapshot_count": int(manifest.get("snapshot_count") or 0), "task_counts": repository.task_counts(run["run_id"]),
        "last_errors": manifest.get("last_errors") or [],
    })
    _save_manifest(manifest_path, manifest)
    print("MONITOR_SELECTED=" + json.dumps(stocks, ensure_ascii=False), flush=True)
    LOG.info("监控名单: %s", ", ".join(f"{item['code']} {item['name']}" for item in stocks))
    worker_id = _task_worker_id()
    _poll_once(stocks, day, run["run_id"], worker_id, repository, manifest, manifest_path)
    close_hour, close_minute = (int(part) for part in args.close_time.split(":"))
    close_time = dt.time(close_hour, close_minute)
    while True:
        now = dt.datetime.now(TZ)
        if now.time() >= close_time:
            break
        sleep_seconds = min(
            _seconds_to_next_poll(now),
            max(1.0, (dt.datetime.combine(now.date(), close_time, TZ) - now).total_seconds()),
        )
        retry_due_at = repository.next_retry_due_at(run["run_id"], now=now)
        if retry_due_at is not None:
            sleep_seconds = min(sleep_seconds, max(0.0, (retry_due_at - now).total_seconds()))
        time.sleep(sleep_seconds)
        now = dt.datetime.now(TZ)
        # Keep the 11:30 closing bar's 10-second settlement poll, then skip
        # the midday break until the 13:05 first completed afternoon bar,
        # unless a retry is already due and still before its capture deadline.
        if now.time() > dt.time(11, 30, 30) and now.time() < dt.time(13, 5):
            retry_due_at = repository.next_retry_due_at(run["run_id"], now=now)
            if retry_due_at is None or retry_due_at > now:
                continue
        _poll_once(stocks, day, run["run_id"], worker_id, repository, manifest, manifest_path)
    repository.expire_overdue_tasks(run["run_id"], now=dt.datetime.now(TZ))
    manifest["status"] = "finalizing"
    manifest["ended_at"] = dt.datetime.now(TZ).isoformat(timespec="seconds")
    manifest["task_counts"] = repository.task_counts(run["run_id"])
    repository.set_run_status(run["run_id"], "finalizing")
    _save_manifest(manifest_path, manifest)
    report = _write_report(day, stocks, manifest)
    repository.set_run_status(run["run_id"], "finished")
    manifest["task_counts"] = repository.task_counts(run["run_id"])
    _save_manifest(manifest_path, manifest)
    LOG.info("收盘复盘报告已写入 %s", report)
    print("MONITOR_REPORT=" + str(report), flush=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
