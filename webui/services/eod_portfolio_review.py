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
_ARCHIVE_DIAGNOSTICS_CACHE = {}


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
    local_pref = _preference_path(root, "local_default")
    # The legacy login switch must not disable the local single-user setting.
    local_selected = local_pref.exists()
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


def _forecast_archive_diagnostics(codes, anchor, target, same_day_codes, candidate_ids=None,
                                  *, prefer_cached_during_write=False):
    """Separate committed B0 baselines from same-day eligible archive rows."""
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services.paths import results_dir

    unknown = {
        "status": "unknown", "zero_return_baseline_saved_count": None,
        "zero_return_baseline_same_day_eligible_count": None,
        "zero_return_baseline_saved_but_not_same_day_eligible_count": None,
        "zero_return_baseline_generated_on_other_day_count": None,
        "other_single_forecast_saved_count": None,
        "other_single_forecast_status": "not_scanned_for_latency",
    }
    try:
        target_date = target.replace("-", "")
        root = results_dir()
        namespace = root / "daily-forecast-v1"
        try:
            revision = namespace.stat().st_mtime_ns
        except FileNotFoundError:
            revision = None
        cache_key = (str(root), tuple(codes), anchor, target, tuple(sorted(same_day_codes)), revision)
        cached = _ARCHIVE_DIAGNOSTICS_CACHE.get(cache_key)
        if cached is not None:
            return dict(cached)
        if prefer_cached_during_write:
            prefix = (str(root), tuple(codes), anchor, target, tuple(sorted(same_day_codes)))
            prior = [(key[-1], value) for key, value in _ARCHIVE_DIAGNOSTICS_CACHE.items()
                     if key[:-1] == prefix]
            if prior:
                return dict(max(prior, key=lambda item: -1 if item[0] is None else item[0])[1])
            return {**unknown, "status": "updating"}
        repo = DailyForecastRepository(root)
        # One target-scoped commit-verification pass supplies both B0 and other
        # model counts; no full-history labels/snapshots are scanned here.
        target_verified = repo.target_forecasts_for_codes(
            list(codes), [target], anchor_date=anchor, include_all_ids=True,
            require_same_day_generation=False,
        )
        all_models = target_verified.get("verified_models", {})
        if not isinstance(all_models, dict):
            return unknown
        baseline_models = [row for row in all_models.values()
                           if isinstance(row, dict) and row.get("model_id") == "zero-return-b0-v1"]
        baseline_codes = {str(row.get("code")) for row in baseline_models if row.get("code")}
        from datetime import datetime
        from zoneinfo import ZoneInfo

        def _generated_shanghai_day(value):
            raw = str(value or "").strip()
            if not raw:
                return None
            if len(raw) == 10 and raw[4:5] == "-":
                return raw
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            return parsed.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()

        same_day_eligible_codes = set(same_day_codes)
        wrong_generation_day = {
            str(row.get("code")) for row in baseline_models
            if _generated_shanghai_day(row.get("generated_at")) != str(anchor)[:10]
            and str(row.get("code")) not in same_day_eligible_codes
        }
        other_codes = {str(row.get("code")) for row in all_models.values()
                       if isinstance(row, dict) and row.get("code")
                       and row.get("model_id") != "zero-return-b0-v1"}
        result = {
            "status": "available",
            "zero_return_baseline_model_id": "zero-return-b0-v1",
            "zero_return_baseline_saved_count": len(baseline_codes),
            "zero_return_baseline_same_day_eligible_count": len(same_day_eligible_codes),
            "zero_return_baseline_saved_but_not_same_day_eligible_count": max(
                0, len(baseline_codes) - len(set(same_day_codes)),
            ),
            "zero_return_baseline_generated_on_other_day_count": len(wrong_generation_day),
            "other_single_forecast_saved_count": len(other_codes),
            "other_single_forecast_status": "available_target_scoped",
            "archive_target_date": target_date,
            "anchor_date": anchor.replace("-", ""),
        }
        if len(_ARCHIVE_DIAGNOSTICS_CACHE) >= 32:
            _ARCHIVE_DIAGNOSTICS_CACHE.clear()
        _ARCHIVE_DIAGNOSTICS_CACHE[cache_key] = dict(result)
        return result
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        LOG.exception("Saved forecast archive diagnostics unavailable")
        return unknown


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


def verified_review_cutoff(jobs, snapshot, base, session, codes, now):
    """Replay a completed same-session EOD cutoff. Never reuse its verdict."""
    wanted = set(codes)
    for job in reversed(jobs):
        plan = job.get("plan") or {}
        check = (job.get("result") or {}).get("qfq_preflight") or {}
        stamp = plan.get("review_cutoff")
        if (job.get("status") != "finished" or plan.get("snapshot") != snapshot
                or plan.get("cutoff") != base or not stamp
                or check.get("observation_cutoff_at") != stamp
                or check.get("trade_date") != session or not wanted
                or not wanted.issubset(plan.get("codes") or [])
                or not all(((check.get("stocks") or {}).get(code) or {}).get("status")
                           == "already_complete" for code in wanted)):
            continue
        try:
            end = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            start = datetime.fromisoformat(base.replace("Z", "+00:00"))
            if start < end <= now and end.astimezone(SH).date().isoformat() == session:
                return stamp
        except (TypeError, AttributeError, ValueError):
            continue
    return base


def _refresh_cutoff(frozen, session, local, codes):
    """Create a separate review cutoff only for verified, newly arrived bars."""
    from data_store.eod_control_state import read_worker_status
    base = frozen["cutoff_at"]
    try:
        old = datetime.fromisoformat(base.replace("Z", "+00:00"))
        if old.utcoffset() is None:
            old = old.replace(tzinfo=SH)
        stamps = [old]

        # 1) Check EOD worker status receipt if present
        detail = read_worker_status().get("last_result_detail") or {}
        coverage = detail.get("qfq_coverage") or {}
        if ((detail.get("manifest") or {}).get("snapshot_id") == frozen["snapshot_id"]
                and coverage.get("trade_date") == session):
            for code in set(codes).intersection(coverage.get("available_for_next_freeze_codes") or []):
                row = (coverage.get("next_freeze_window_coverage_by_code") or {}).get(code) or {}
                if row.get("complete") is True and row.get("end") == session.replace("-", ""):
                    stamp = datetime.fromisoformat(row["latest_batch_received_at"].replace("Z", "+00:00"))
                    if old < stamp <= local and stamp.astimezone(SH).date().isoformat() == session:
                        stamps.append(stamp)

        # 2) Also check local verified QFQ observation batches (e.g. Baostock evening backfill)
        clean_codes = sorted({str(c).strip() for c in (codes or []) if str(c).strip()})
        if clean_codes:
            import sqlite3
            from data_store.connection import db_path
            path = db_path()
            if path and os.path.exists(path):
                conn = sqlite3.connect(path, timeout=5.0)
                try:
                    placeholders = ",".join("?" for _ in clean_codes)
                    compact_day = session.replace("-", "")
                    sql = (
                        "SELECT received_at FROM ohlcv_observation_batch "
                        f"WHERE code IN ({placeholders}) "
                        "AND fetch_status = 'success' "
                        "AND adjustment_contract_status = 'known' "
                        "AND (substr(observed_end, 1, 10) = ? OR observed_end = ?)"
                    )
                    for (raw_ts,) in conn.execute(sql, [*clean_codes, session, compact_day]):
                        if not raw_ts:
                            continue
                        try:
                            stamp = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                            if stamp.utcoffset() is None:
                                stamp = stamp.replace(tzinfo=SH)
                            if old < stamp <= local and stamp.astimezone(SH).date().isoformat() == session:
                                stamps.append(stamp)
                        except ValueError:
                            continue
                finally:
                    conn.close()

        return max(stamps).isoformat() if max(stamps) > old else base
    except (OSError, TypeError, ValueError, KeyError, AttributeError, Exception):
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
        preflight = {}
        latest_job_result = jobs[-1].get("result") if jobs and isinstance(jobs[-1], dict) else None
        if isinstance(latest_job_result, dict):
            value = latest_job_result.get("qfq_preflight")
            if isinstance(value, dict):
                stocks = value.get("stocks") if isinstance(value.get("stocks"), dict) else {}
                preflight = {
                    "qfq_preflight_status": value.get("status") or "unknown",
                    "qfq_preflight_requested_count": value.get("requested_count", len(stocks)),
                    "qfq_preflight_market_verified_count": value.get("market_verified_count", sum(
                        row.get("market_status") == "verified" for row in stocks.values()
                        if isinstance(row, dict)
                    )),
                    "qfq_preflight_identity_verified_count": value.get("identity_verified_count", sum(
                        row.get("identity_status") == "verified_non_st" for row in stocks.values()
                        if isinstance(row, dict)
                    )),
                    "qfq_preflight_ready_count": value.get("ready_count", sum(
                        row.get("status") == "already_complete" for row in stocks.values()
                        if isinstance(row, dict)
                    )),
                    "qfq_preflight_blocked_count": value.get("blocked_count", sum(
                        row.get("status") != "already_complete" for row in stocks.values()
                        if isinstance(row, dict)
                    )),
                }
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
        archive_diagnostics = _forecast_archive_diagnostics(
            codes, session, target, archived.keys(), candidate_ids=candidate_ids,
            prefer_cached_during_write=active_batch,
        )
        out.update(single_forecasts=archived, single_forecast_count=len(archived), target_date=target,
                   whole_pool_ledger_status='not_checked', **archive_diagnostics)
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
        has_composite_batch = bool(jobs)
        out.update(saved=sorted(saved), pending=pending,
                   composite_count=len(saved),
                   composite_batch_status="available" if has_composite_batch else "not_run",
                   composite_pending_count=len(pending) if has_composite_batch else None,
                   reasons={k:v for k,v in out["reasons"].items() if k in pending},
                   **preflight)
        candidate_slots_by_code = {}
        for job in jobs:
            result = job.get("result") if isinstance(job, dict) else None
            slots = result.get("daily_candidate_slots") if isinstance(result, dict) else None
            for slot in slots if isinstance(slots, list) else []:
                if isinstance(slot, dict) and slot.get("code") in codes:
                    candidate_slots_by_code[slot["code"]] = slot
        candidate_no_output = [code for code, slot in candidate_slots_by_code.items()
                               if slot.get("candidate_status") == "no_output"]
        out.update(
            composite_candidate_count=len(candidate_slots_by_code) if has_composite_batch else None,
            kg_candidate_no_output_count=len(candidate_no_output) if candidate_slots_by_code else None,
            kg_candidate_no_output_reasons={
                code: candidate_slots_by_code[code].get("candidate_reason") or "reason_not_recorded"
                for code in candidate_no_output
            },
        )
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
        last_daily_basic_sync_day = None
        while True:
            try:
                now_sh = datetime.now(SH)
                if now_sh.time() >= time(15, 5) or now_sh.time() < time(9, 30):
                    dispatch_enabled_accounts(core)
                # Daily free Baostock PE/PB + received_at sync and formal settlement after 18:10 Shanghai time
                today_key = now_sh.date().isoformat()
                if now_sh.time() >= time(18, 10) and last_daily_basic_sync_day != today_key:
                    try:
                        import sqlite3 as _sq
                        from data_store.baostock_daily_basic_adapter import sync_baostock_daily_basic
                        from data_store.connection import db_path as _db_path
                        _conn = _sq.connect(str(_db_path()), timeout=10.0)
                        try:
                            if _conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='watchlist_items'").fetchone():
                                codes = [r[0] for r in _conn.execute("SELECT DISTINCT code FROM watchlist_items").fetchall() if r[0]]
                            else:
                                codes = [r[0] for r in _conn.execute("SELECT DISTINCT code FROM stock_forecast_tracks ORDER BY anchor_date DESC LIMIT 100").fetchall() if r[0]]
                        finally:
                            _conn.close()
                        if codes:
                            res = sync_baostock_daily_basic(codes)
                            if res.get("ok"):
                                last_daily_basic_sync_day = today_key
                    except Exception:
                        LOG.exception("Daily Baostock daily_basic sync failed")
                    try:
                        from analysis.formal_validation_ledger import settle_matured_formal_runs
                        settle_matured_formal_runs()
                    except Exception:
                        LOG.exception("Daily formal ledger settlement failed")
            except Exception:
                LOG.exception("EOD watchlist dispatch failed")
            sleep(60)
    threading.Thread(target=watch, name="eod-portfolio-review", daemon=True).start()
