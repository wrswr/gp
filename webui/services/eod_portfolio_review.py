"""Submit the local portfolio to the normal review pipeline after EOD verification."""
from datetime import datetime, time
import logging
import json
import os
from pathlib import Path
import re
import threading
from zoneinfo import ZoneInfo

from data_store.stock_universe import current_stock_universe_rejection

LOG = logging.getLogger(__name__)
SH = ZoneInfo("Asia/Shanghai")


_LOCK = threading.Lock()
_ARCHIVE_CACHE = {}


def _preference_path(root, user_id):
    if user_id == "local_default":
        return Path(root) / "config" / "local_watchlist_auto.json"
    if user_id == "legacy":
        return Path(root) / "config" / "eod_portfolio_review.json"
    if not isinstance(user_id, str) or not re.fullmatch(r"[0-9a-f]{32}", user_id):
        raise ValueError("invalid_account_id")
    return Path(root) / "accounts" / user_id / "config" / "eod_portfolio_review.json"


def _account_enabled(root, user_id):
    try:
        value = json.loads(_preference_path(root, user_id).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    if not isinstance(value, dict) or value.get("version") != 1 or type(value.get("enabled")) is not bool:
        raise ValueError("invalid_auto_archive_preference")
    return value["enabled"]


def _global_enabled():
    from data_store.eod_control_state import read_control
    return (os.environ.get("LUMO_EOD_PORTFOLIO_REVIEW", "").strip().lower()
            in {"1", "true", "yes", "on"} and read_control()["enabled"])


def account_preference(root, user_id, *, enabled=None):
    """Only callers with a server-resolved account identity may use this API."""
    from data_store.eod_control_state import _write_atomic
    path = _preference_path(root, user_id)
    if enabled is not None:
        if type(enabled) is not bool:
            raise ValueError("enabled_must_be_boolean")
        _write_atomic(path, {"version": 1, "enabled": enabled,
                             "updated_at": datetime.now(SH).isoformat()})
    return {"enabled": _account_enabled(root, user_id), "global_enabled": _global_enabled()}


def dispatch_enabled_accounts(core, *, now=None):
    """Run the existing dispatch only for opted-in, existing accounts."""
    from webui.services.auth_service import AuthService
    from webui.services.user_context import user_scope
    if not _global_enabled():
        return []
    root = core.USER_ROOT
    local_mode = os.environ.get("LUMO_REQUIRE_LOGIN", "").strip().lower() not in {"1","true","yes"}
    local_pref = _preference_path(root, "local_default")
    local_selected = local_mode and local_pref.exists()
    accounts = AuthService.existing_account_ids(root)
    results = []
    if local_selected and _account_enabled(root, "local_default"):
        with user_scope(None, root):
            results.append(("local_default", dispatch(core, run=True, automatic=True, now=now)))
    # Preserve the old unowned legacy installation when no account owns it.
    # The first registered account uses the legacy root, so its consent applies
    # once it exists. Never dispatch that same root twice.
    if not local_selected and "legacy" not in accounts:
        with user_scope(None, root):
            results.append(("unowned_legacy", dispatch(core, run=True, automatic=True, now=now)))
    for user_id in accounts:
        if local_selected and user_id == "legacy":
            continue
        try:
            if not _account_enabled(root, user_id):
                continue
            with user_scope(user_id, root):
                results.append((user_id, dispatch(core, run=True, automatic=True, now=now)))
        except Exception:
            LOG.exception("EOD account dispatch failed for %s", user_id)
    return results


def _saved_forecasts(codes, anchor, target, *, fresh=False, prefer_cached_during_write=False,
                     candidate_ids=None):
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services.paths import results_dir

    root = results_dir()
    key = (str(root), tuple(codes), anchor, target,
           tuple(candidate_ids) if candidate_ids is not None else None)
    namespace = root / 'daily-forecast-v1'
    try:
        revision = namespace.stat().st_mtime_ns
    except FileNotFoundError:
        revision = None
    cached = _ARCHIVE_CACHE.get(key)
    if not fresh and cached and cached[0] == revision:
        return cached[1]
    # A running watchlist batch appends one immutable forecast at a time, which
    # changes the namespace mtime on every stock. Re-scanning the entire archive
    # on each 15-second UI poll can make the status endpoint slower than the poll
    # itself. Keep the prior compact status during that write window, then force
    # one full verification after the job reaches a terminal state.
    if not fresh and prefer_cached_during_write and cached:
        return cached[1]
    result = DailyForecastRepository(root).target_forecasts_for_codes(
        codes, [target], anchor_date=anchor, model_id="zero-return-b0-v1", include_all_ids=True,
        forecast_ids=candidate_ids)
    found = {row['code']: row['forecast_id'] for row in result['forecasts']}
    verified_ids = result.get('verified_ids', {})
    if len(_ARCHIVE_CACHE) >= 32:
        _ARCHIVE_CACHE.clear()
    _ARCHIVE_CACHE[key] = (revision, (found, verified_ids))
    return found, verified_ids


def receipts(codes, reviews):
    out = {}
    for code in codes:
        item = reviews.get(code) or {}
        forecast = item.get("daily_forecast") or {}
        if (item.get("success") is True and item.get("code") == code and forecast.get("forecast_id")
                and (item.get("persistence") or {}).get("status") == "saved"):
            out[code] = {"id": forecast["forecast_id"]}
        else:
            out[code] = {"reason": ", ".join(map(str, item.get("reason_codes") or []))
                         or (item.get("batch_candidate_attempt") or {}).get("reason") or "未取得预测归档回执"}
    return out


def _run(core, job_id, params):
    try:
        plan = params.get("_eod_review") or {}
        if plan.get("automatic"):
            from webui.services.user_context import current_user_id
            user_id = current_user_id()
            if (not _global_enabled() or (user_id and not _account_enabled(core.USER_ROOT, user_id))
                    or (not user_id and _preference_path(core.USER_ROOT, "local_default").exists()
                        and not _account_enabled(core.USER_ROOT, "local_default"))):
                core._update_job(job_id, status="failed", error="自动归档已停用",
                                 finished_at=datetime.now(SH).isoformat())
                return
        core._run_batch_analysis_job(job_id, params)
    except Exception as exc:
        LOG.exception("Watchlist sample job failed")
        core._update_job(job_id, status="failed", error=str(exc),
                         finished_at=datetime.now(SH).isoformat())


def submit(core, plan, attempt):
    params, error = core.ANALYSIS_JOB_PARSER.batch_params({
        "stock_codes": plan["codes"], "data_types": ["comprehensive"],
        "filter_strategy": "balanced", "max_concurrent": 2,
        # Formal per-code forecasts are already persisted in daily-forecast-v1.
        # Duplicating the full review payload into the legacy JSON history rewrites
        # a 100+ MB file for every watchlist run and delays the sample receipt.
        "save_prediction_history": False,
    })
    if error or not params or set(params["stock_codes"]) != set(plan["codes"]):
        raise ValueError("portfolio_scope_changed")
    key = f"watchlist-v2-{plan['day']}-{attempt}"
    params.update(_eod_review=plan, eod_review_key=key, update_recommendations=False,
                  _admission_entrypoint="batch-analysis-v1")
    return core.JOB_SERVICE.start_idempotent(
        "batch_analysis", params, lambda jid, args: _run(core, jid, args),
        key_name="eod_review_key", key_value=key,
    )


def _refresh_cutoff(frozen, session, local, codes):
    """Create a separate review cutoff only for verified, newly arrived bars."""
    from data_store.eod_control_state import read_worker_status
    base = frozen["cutoff_at"]
    try:
        detail = read_worker_status().get("last_result_detail") or {}
        coverage = detail.get("qfq_coverage") or {}
        if ((detail.get("manifest") or {}).get("snapshot_id") != frozen["snapshot_id"]
                or coverage.get("trade_date") != session):
            return base
        old = datetime.fromisoformat(base.replace("Z", "+00:00"))
        stamps = [old]
        for code in set(codes).intersection(coverage.get("available_for_next_freeze_codes") or []):
            row = (coverage.get("next_freeze_window_coverage_by_code") or {}).get(code) or {}
            if row.get("complete") is True and row.get("end") == session.replace("-", ""):
                stamp = datetime.fromisoformat(row["latest_batch_received_at"].replace("Z", "+00:00"))
                if old < stamp <= local and stamp.astimezone(SH).date().isoformat() == session:
                    stamps.append(stamp)
        return max(stamps).isoformat() if max(stamps) > old else base
    except (OSError, TypeError, ValueError, KeyError, AttributeError):
        return base


def dispatch(core, *, run=False, automatic=False, now=None):
    from data_store.official_calendar import latest_completed_session
    from data_store.frozen_review_identity import read_frozen_review_identity
    with _LOCK:
        if automatic:
            from webui.services.user_context import current_user_id
            user_id = current_user_id()
            if user_id and not _account_enabled(core.USER_ROOT, user_id):
                return dict(success=False, running=False, message="本账户未启用自动归档")
        local = (now or datetime.now(SH)).astimezone(SH)
        day = local.strftime("%Y%m%d")
        items = core.WATCHLIST_SERVICE.list_items()
        skipped = {i["code"]: "非沪深主板或 ST" for i in items
                   if current_stock_universe_rejection(i["code"], i.get("name"))}
        codes = sorted({i["code"] for i in items} - skipped.keys())
        out = dict(day=day, total=len(items), skipped=skipped, saved=[], pending=codes,
                   success=True, reasons={}, running=False)
        def report(message):
            return dict(out, message=message)
        if not codes:
            return report("自选中没有符合范围的股票" if items else "我的自选为空，请先添加股票")
        session = latest_completed_session(local)
        if not session:
            return report("没有可用的已确认交易日")
        from data_store.official_calendar import prospective_target_session
        target = prospective_target_session(local, after_date=session)
        if not target:
            return report("下一交易日历未核验")
        session_day = session.replace("-", "")
        try:
            from analysis.forecast_track_service import saved_forecast_track_codes
            track_codes = saved_forecast_track_codes(codes, session)
        except Exception:
            LOG.exception("Saved chart-track status unavailable for %s", session_day)
            track_codes = None
        out.update(
            track_forecast_codes=track_codes or [],
            track_forecast_count=len(track_codes) if track_codes is not None else None,
            track_forecast_status="available" if track_codes is not None else "unavailable",
        )
        try:
            from analysis.forecast_track_service import saved_chart_sample_codes
            out["chart_sample_count"] = len(saved_chart_sample_codes(codes, session, target))
        except Exception:
            LOG.exception("Chart sample check failed")
            out["chart_sample_count"] = None
        if session_day == day:
            # The current session becomes the forecast anchor only after its
            # close and the EOD collection window.
            if local.time() < time(15, 5):
                return report("等待收盘和盘后采集")
        else:
            # Recover a missed next-session forecast before the target day's
            # open, using only the previous completed session's frozen data.
            # Once the target session has opened, do not create a late sample.
            if target.replace("-", "") < day:
                return report("今天不是待研判的交易日")
        target_session_opened = target.replace("-", "") == day and local.time() >= time(9, 30)
        day = session_day
        out["day"] = day
        jobs = core.JOB_STORE.watchlist_batches(day, core.JOB_SERVICE._scope_id())
        active_batch = bool(jobs and jobs[-1]["status"] in {"queued", "running"})
        if len(codes) > 1000:
            return report("自选数量超出批量核验范围")
        receipt_ids_by_code = {code: [] for code in codes}
        for job in jobs:
            plan = job.get("plan") if isinstance(job, dict) else None
            receipts_by_code = job.get("receipts") if isinstance(job, dict) else None
            if not isinstance(plan, dict) or not isinstance(receipts_by_code, dict):
                continue
            for code in set(plan.get("codes") or []).intersection(receipt_ids_by_code):
                receipt = receipts_by_code.get(code)
                receipt_id = receipt.get("id") if isinstance(receipt, dict) else None
                if isinstance(receipt_id, str) and re.fullmatch(r"dfv1-[0-9a-f]{64}", receipt_id):
                    receipt_ids_by_code[code].append(receipt_id)
        candidate_ids = None
        if codes and all(receipt_ids_by_code[code] for code in codes):
            candidate_ids = list(dict.fromkeys(
                forecast_id for code in codes for forecast_id in receipt_ids_by_code[code]
            ))
        archived, verified_ids = _saved_forecasts(
            codes, session, target, prefer_cached_during_write=active_batch,
            candidate_ids=candidate_ids,
        )
        out.update(single_forecasts=archived, single_forecast_count=len(archived), target_date=target,
                   whole_pool_ledger_status='not_checked')
        saved = set()
        for job in jobs:
            for code in job["plan"]["codes"]:
                if code not in codes:
                    continue
                receipt = job["receipts"].get(code) or {}
                if receipt.get("id") and verified_ids.get(receipt["id"]) == code:
                    saved.add(code)
                else:
                    out["reasons"][code] = receipt.get("reason") or job["error"] or "等待任务回执"
        pending = sorted(set(codes) - saved)
        out.update(saved=sorted(saved), pending=pending,
                   composite_count=len(saved),
                   reasons={k:v for k,v in out["reasons"].items() if k in pending})
        if not pending:
            return report("自选样本已全部归档")
        if jobs and jobs[-1]["status"] in {"queued", "running"}:
            out.update(running=True, job_id=jobs[-1]["id"],
                       batch_progress=jobs[-1].get("progress") or {})
            return report("批量研判进行中")
        if target_session_opened:
            return report("当日已开盘，不能补建当日预测样本")
        if not run:
            return report(f"综合批次待处理 {len(pending)} 只")
        frozen = read_frozen_review_identity(session, local.isoformat())
        if frozen.get("status") != "ready" or frozen.get("snapshot_status") != "ready":
            return report("等待当日核验快照 · " + str(frozen.get("reason") or frozen.get("snapshot_status")))
        cutoff = datetime.fromisoformat(frozen["cutoff_at"].replace("Z", "+00:00"))
        if cutoff.utcoffset() is None:
            return report("盘后快照缺少时区")
        cutoff = cutoff.astimezone(SH)
        if (cutoff.date().strftime("%Y%m%d") != day
                or cutoff.time() < time(15, 5) or cutoff > local):
            return report("盘后快照时间不符合要求")
        snapshot = frozen["snapshot_id"]
        review_cutoff = _refresh_cutoff(frozen, session, local, codes)
        if automatic:
            same = [j for j in jobs if j["plan"]["snapshot"] == snapshot
                    and j["plan"].get("review_cutoff", j["plan"].get("cutoff")) == review_cutoff]
            tried = {c for j in same if not (j["status"] == "failed" and "中断" in str(j.get("error"))) for c in j["plan"]["codes"]}
            for c in pending:
                if sum(c in j["plan"]["codes"] for j in same) >= 3:
                    tried.add(c)
            pending = sorted(set(pending) - tried)
        if not pending:
            return report("等待新快照或手动重试")
        # The job performs the QFQ preflight once against this same frozen
        # snapshot. Status polling never reads the 730-day price windows.
        plan = dict(codes=pending[:100], day=day, snapshot=snapshot, cutoff=frozen["cutoff_at"],
                    automatic=automatic, review_cutoff=review_cutoff,
                    scope_id=core.JOB_SERVICE._scope_id())
        job, created = submit(core, plan, len(jobs))
        out.update(job_id=job["id"], running=True)
        return report("已提交自选样本任务" if created else "已存在同批任务")


def start(core):
    def watch():
        from time import sleep
        while True:
            try:
                if datetime.now(SH).time() >= time(15, 5) or datetime.now(SH).time() < time(9, 30):
                    dispatch_enabled_accounts(core)
            except Exception:
                LOG.exception("EOD watchlist dispatch failed")
            sleep(60)
    threading.Thread(target=watch, name="eod-portfolio-review", daemon=True).start()
