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
    accounts = AuthService.existing_account_ids(root)
    results = []
    # Preserve the old unowned legacy installation when no account owns it.
    # The first registered account uses the legacy root, so its consent applies
    # once it exists. Never dispatch that same root twice.
    if "legacy" not in accounts:
        with user_scope(None, root):
            results.append(("unowned_legacy", dispatch(core, run=True, automatic=True, now=now)))
    for user_id in accounts:
        try:
            if not _account_enabled(root, user_id):
                continue
            with user_scope(user_id, root):
                results.append((user_id, dispatch(core, run=True, automatic=True, now=now)))
        except Exception:
            LOG.exception("EOD account dispatch failed for %s", user_id)
    return results


def _saved_forecasts(codes, anchor, target, *, fresh=False):
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services.paths import results_dir

    root = results_dir()
    key = (str(root), tuple(codes), anchor, target)
    namespace = root / 'daily-forecast-v1'
    try:
        revision = namespace.stat().st_mtime_ns
    except FileNotFoundError:
        revision = None
    cached = _ARCHIVE_CACHE.get(key)
    if not fresh and cached and cached[0] == revision:
        return cached[1]
    result = DailyForecastRepository(root).target_forecasts_for_codes(
        codes, [target], anchor_date=anchor, model_id="zero-return-b0-v1", include_all_ids=True)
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
            if not _global_enabled() or (user_id and not _account_enabled(core.USER_ROOT, user_id)):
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
        "filter_strategy": "balanced", "max_concurrent": 2, "save_prediction_history": True,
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
        if local.time() < time(15, 5):
            return report("等待收盘和盘后采集")
        session = latest_completed_session(local)
        if not session or session.replace("-", "") != day:
            return report("今天不是已确认的交易日")
        from data_store.official_calendar import prospective_target_session
        target = prospective_target_session(local, after_date=session)
        if not target:
            return report("下一交易日历未核验")
        jobs = core.JOB_STORE.watchlist_batches(day, core.JOB_SERVICE._scope_id())
        if len(codes) > 1000:
            return report("自选数量超出批量核验范围")
        archived, verified_ids = _saved_forecasts(codes, session, target)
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
            out.update(running=True, job_id=jobs[-1]["id"])
            return report("批量研判进行中")
        if not run:
            return report(f"综合批次待处理 {len(pending)} 只")
        frozen = read_frozen_review_identity(session, local.isoformat())
        if frozen.get("status") != "ready" or frozen.get("snapshot_status") != "ready":
            return report("等待当日核验快照 · " + str(frozen.get("reason") or frozen.get("snapshot_status")))
        cutoff = datetime.fromisoformat(frozen["cutoff_at"].replace("Z", "+00:00"))
        if cutoff.utcoffset() is None:
            return report("盘后快照缺少时区")
        cutoff = cutoff.astimezone(SH)
        if cutoff.date() != local.date() or cutoff.time() < time(15, 5) or cutoff > local:
            return report("盘后快照时间不符合要求")
        snapshot = frozen["snapshot_id"]
        if automatic:
            tried = {c for j in jobs if j["plan"]["snapshot"] == snapshot for c in j["plan"]["codes"]}
            pending = sorted(set(pending) - tried)
        if not pending:
            return report("等待新快照或手动重试")
        # The job performs the QFQ preflight once against this same frozen
        # snapshot. Status polling never reads the 730-day price windows.
        plan = dict(codes=pending[:100], day=day, snapshot=snapshot, cutoff=frozen["cutoff_at"],
                    automatic=automatic,
                    scope_id=core.JOB_SERVICE._scope_id())
        job, created = submit(core, plan, len(jobs))
        out.update(job_id=job["id"], running=True)
        return report("已提交自选样本任务" if created else "已存在同批任务")


def start(core):
    def watch():
        from time import sleep
        while True:
            try:
                if datetime.now(SH).time() >= time(15, 5):
                    dispatch_enabled_accounts(core)
            except Exception:
                LOG.exception("EOD watchlist dispatch failed")
            sleep(60)
    threading.Thread(target=watch, name="eod-portfolio-review", daemon=True).start()
