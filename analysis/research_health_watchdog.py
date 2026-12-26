"""Condition-aware global scheduled health watchdog for Lumo Trade research logic.

Checks the real end-to-end research pipeline (SQLite + EOD worker heartbeat,
watchlist daily/QFQ coverage, 5-pillar forecast engine & frozen tracks,
recent scoring jobs, 1.5T market turnover gate, and external windvane /
overnight catalysts) while distinguishing trading calendar & time-of-day
windows so expected pre-collection windows are never misreported as failures.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _user_root() -> Path:
    configured = os.environ.get("KRONOS_USER_DIR")
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parents[1] / "runtime"


def status_file_path() -> Path:
    return _user_root() / "data" / "research_health_status.json"


def _write_atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def classify_market_session(now: dt.datetime | None = None) -> dict[str, Any]:
    """Classify current Shanghai wall-clock into an explicit operational window."""
    instant = now.astimezone(_SHANGHAI) if now is not None else dt.datetime.now(_SHANGHAI)
    today_iso = instant.date().isoformat()
    today_key = instant.strftime("%Y%m%d")
    hhmm = (instant.hour, instant.minute)

    is_trading_day = instant.weekday() < 5
    latest_completed = None
    prev_completed = None
    try:
        from data_store.official_calendar import calendar_rows, latest_completed_session

        latest_completed = latest_completed_session(instant)
        rows, _ = calendar_rows(
            (instant.date() - dt.timedelta(days=30)).isoformat(),
            today_iso,
        )
        open_days = [
            f"{d[:4]}-{d[4:6]}-{d[6:8]}"
            for d, opened in rows
            if opened
        ]
        is_trading_day = today_iso in open_days
        before_today = [d for d in open_days if d < today_iso]
        if before_today:
            prev_completed = before_today[-1]
    except Exception:
        pass

    if not is_trading_day:
        mode = "non_trading_day"
        label = "休市日"
        expected_eod = latest_completed or prev_completed
        expect_today_eod = False
        expect_today_freeze = False
        note = f"当前为非交易日，研判与预测线应保持在最近完成交易日（{expected_eod or '未知'}）全量就绪。"
    elif hhmm < (9, 30):
        mode = "pre_market"
        label = "盘前备战期 (<09:30)"
        expected_eod = prev_completed or latest_completed
        expect_today_eod = False
        expect_today_freeze = False
        note = f"今日尚未开盘，盘前研判应以最近完成交易日（{expected_eod or '未知'}）的冻结预测与隔夜催化为准。"
    elif hhmm < (15, 5):
        mode = "intraday"
        label = "盘中交易期 (09:30-15:05)"
        expected_eod = prev_completed or latest_completed
        expect_today_eod = False
        expect_today_freeze = False
        note = f"当前为盘中时段，今日收盘数据尚未生成；盘后采集与冻结基线保持在 {expected_eod or '前一交易日'} 属正常状态。"
    elif hhmm < (17, 15):
        mode = "post_close_eod_window"
        label = "盘后待采集窗口 (15:05-17:15)"
        expected_eod = today_iso
        expect_today_eod = False
        expect_today_freeze = False
        note = "今日刚收盘，上游数据源与盘后采集正在陆续落库（默认 16:30 触发）；未齐备时提示待采集，不误报故障。"
    elif hhmm < (22, 15):
        mode = "post_close_freeze_window"
        label = "盘后待冻结窗口 (17:15-22:15)"
        expected_eod = today_iso
        expect_today_eod = True
        expect_today_freeze = False
        note = "今日盘后行情应已落库；自选预测线默认每晚 22:00 自动冻结，也可手动提前补跑。"
    else:
        mode = "post_close_full_ready"
        label = "盘后全量就绪核验期 (>=22:15)"
        expected_eod = today_iso
        expect_today_eod = True
        expect_today_freeze = True
        note = "今日盘后采集与 22:00 自选自动冻结均应已完成，任何缺口都需及时补跑处理。"

    return {
        "mode": mode,
        "label": label,
        "checked_at": instant.isoformat(timespec="seconds"),
        "today": today_iso,
        "today_key": today_key,
        "is_trading_day": is_trading_day,
        "expected_eod_date": expected_eod,
        "expect_today_eod": expect_today_eod,
        "expect_today_freeze": expect_today_freeze,
        "note": note,
    }


def _check_sqlite_and_worker(now: dt.datetime) -> dict[str, Any]:
    """Check 1: SQLite read/write reachability + EOD worker heartbeat."""
    issues: list[str] = []
    details: dict[str, Any] = {}
    sqlite_ok = False
    try:
        from data_store.connection import readonly_conn

        with readonly_conn() as conn:
            if conn is None:
                issues.append("主数据库文件不存在")
            else:
                row = conn.execute("SELECT COUNT(*) FROM market_daily").fetchone()
                details["market_daily_rows"] = int(row[0]) if row else 0
                sqlite_ok = True
    except Exception as exc:
        issues.append(f"SQLite 读取失败（{type(exc).__name__}）")

    worker_alive = False
    worker_state = "unknown"
    hb_age_sec: float | None = None
    try:
        from data_store.eod_control_state import read_control, read_worker_status

        ctrl = read_control()
        st = read_worker_status()
        details["eod_enabled"] = bool(ctrl.get("enabled"))
        worker_state = str(st.get("state") or "unknown")
        details["worker_state"] = worker_state
        hb_raw = str(st.get("heartbeat_at") or "")
        if hb_raw:
            hb_dt = dt.datetime.fromisoformat(hb_raw.replace("Z", "+00:00"))
            hb_age_sec = max(0.0, (now.astimezone(dt.timezone.utc) - hb_dt.astimezone(dt.timezone.utc)).total_seconds())
            details["heartbeat_age_seconds"] = round(hb_age_sec, 1)
            worker_alive = hb_age_sec <= 900
        if not worker_alive:
            issues.append(
                f"盘后采集后台进程心跳超时（已失联 {int(hb_age_sec)} 秒）"
                if hb_age_sec is not None else "未检测到盘后采集后台进程心跳"
            )
    except Exception as exc:
        issues.append(f"读取采集器状态失败（{type(exc).__name__}）")

    if not sqlite_ok:
        return {
            "id": "sqlite_and_worker",
            "name": "数据库与后台采集进程",
            "status": "error",
            "summary": "；".join(issues),
            "remediation": "检查 runtime/data/lumo_data.sqlite 权限与磁盘空间，或重启 lumo-trade 容器后点击「重新检查」。",
            "action_key": "recheck_db",
            "action_label": "重新自检",
            "details": details,
        }
    if not worker_alive:
        return {
            "id": "sqlite_and_worker",
            "name": "数据库与后台采集进程",
            "status": "warn",
            "summary": f"数据库正常（market_daily 共 {details.get('market_daily_rows', 0):,} 行），但{'；'.join(issues)}",
            "remediation": "检查 lumo-trade-eod-collector 容器是否正常运行，或点击下方「立即补跑盘后采集」验证。",
            "action_key": "run_eod",
            "action_label": "补跑盘后采集",
            "details": details,
        }
    return {
        "id": "sqlite_and_worker",
        "name": "数据库与后台采集进程",
        "status": "ok",
        "summary": f"SQLite 畅通（日线 {details.get('market_daily_rows', 0):,} 行），后台采集心跳正常（{int(hb_age_sec or 0)} 秒前，状态 {worker_state}）。",
        "remediation": "",
        "action_key": None,
        "action_label": None,
        "details": details,
    }


def _load_watchlist_codes() -> list[str]:
    try:
        from webui.services.watchlist_service import WatchlistService

        items = WatchlistService(_user_root() / "config" / "watchlist.json").list_items()
        return [str(item.get("code") or "").strip() for item in items if str(item.get("code") or "").strip()]
    except Exception:
        return []


def _check_market_and_qfq_coverage(session: dict[str, Any]) -> dict[str, Any]:
    """Check 2: market_daily & 36-watchlist daily/QFQ coverage for expected anchor."""
    expected_iso = session.get("expected_eod_date")
    expected_key = expected_iso.replace("-", "") if expected_iso else ""
    wl_codes = _load_watchlist_codes()
    details: dict[str, Any] = {
        "expected_eod_date": expected_iso,
        "watchlist_count": len(wl_codes),
    }
    if not expected_key:
        return {
            "id": "market_and_qfq",
            "name": "行情日线与自选覆盖",
            "status": "warn",
            "summary": "官方交易日历未能确定最近完成交易日。",
            "remediation": "检查交易日历配置后点击重新自检。",
            "action_key": "recheck_db",
            "action_label": "重新自检",
            "details": details,
        }

    latest_md_date = None
    md_day_rows = 0
    wl_covered = 0
    qfq_complete = None
    qfq_total = None
    try:
        from data_store.connection import readonly_conn
        from data_store.eod_control_state import read_worker_status

        with readonly_conn() as conn:
            if conn is not None:
                r = conn.execute("SELECT MAX(trade_date) FROM market_daily").fetchone()
                latest_md_date = str(r[0]) if r and r[0] else None
                c = conn.execute(
                    "SELECT COUNT(*) FROM market_daily WHERE trade_date = ?",
                    (expected_key,),
                ).fetchone()
                md_day_rows = int(c[0]) if c else 0
                if wl_codes:
                    placeholders = ",".join("?" for _ in wl_codes)
                    rows = conn.execute(
                        f"SELECT DISTINCT substr(ts_code, 1, 6) FROM market_daily "
                        f"WHERE trade_date = ? AND substr(ts_code, 1, 6) IN ({placeholders})",
                        (expected_key, *wl_codes),
                    ).fetchall()
                    wl_covered = len(rows)
        st = read_worker_status()
        qfq = (st.get("last_result_detail") or {}).get("qfq_coverage") or {}
        if isinstance(qfq, dict) and qfq.get("stocks_requested"):
            qfq_total = int(qfq.get("stocks_requested") or 0)
            qfq_complete = len(qfq.get("complete_codes") or [])
            details["qfq_trade_date"] = qfq.get("trade_date")
            details["qfq_status"] = qfq.get("status")
    except Exception as exc:
        return {
            "id": "market_and_qfq",
            "name": "行情日线与自选覆盖",
            "status": "error",
            "summary": f"核验行情覆盖失败（{type(exc).__name__}）",
            "remediation": "请检查数据库锁定情况后点击重新自检。",
            "action_key": "recheck_db",
            "action_label": "重新自检",
            "details": details,
        }

    details.update({
        "latest_market_daily_date": latest_md_date,
        "expected_day_market_rows": md_day_rows,
        "watchlist_covered": wl_covered,
        "qfq_complete": qfq_complete,
        "qfq_total": qfq_total,
    })

    if md_day_rows < 100 or (wl_codes and wl_covered < len(wl_codes)):
        if session["mode"] == "post_close_eod_window":
            return {
                "id": "market_and_qfq",
                "name": "行情日线与自选覆盖",
                "status": "pending",
                "summary": f"当前处于盘后待采集窗口（{expected_iso} 行情已入库 {md_day_rows} 行，自选覆盖 {wl_covered}/{len(wl_codes)}），等待 16:30 自动采集或手动补跑。",
                "remediation": "可等待后台 16:30 自动采集，或点击「立即补跑盘后采集」提前拉取今日收盘行情。",
                "action_key": "run_eod",
                "action_label": "立即补跑盘后采集",
                "details": details,
            }
        return {
            "id": "market_and_qfq",
            "name": "行情日线与自选覆盖",
            "status": "error",
            "summary": f"基准日 {expected_iso} 行情不完整（market_daily 仅 {md_day_rows} 行，自选覆盖 {wl_covered}/{len(wl_codes)}，最新落库日 {latest_md_date or '无'}）。",
            "remediation": "点击「立即补跑盘后采集」拉取全市场与自选收盘日线，补齐后再执行预测线冻结。",
            "action_key": "run_eod",
            "action_label": "立即补跑盘后采集",
            "details": details,
        }

    if qfq_total and qfq_complete is not None and qfq_complete < qfq_total and details.get("qfq_trade_date") == expected_iso:
        return {
            "id": "market_and_qfq",
            "name": "行情日线与自选覆盖",
            "status": "warn",
            "summary": f"基准日 {expected_iso} 盘后日线已齐（{md_day_rows} 行，自选 {wl_covered}/{len(wl_codes)}），但冻结点前复权 QFQ 仅 {qfq_complete}/{qfq_total} 只。",
            "remediation": "点击「立即补跑盘后采集」触发前复权补齐并自动更新冻结快照，即可升至全量完整。",
            "action_key": "run_eod",
            "action_label": "补齐前复权并重冻",
            "details": details,
        }

    qfq_txt = f"，QFQ 冻结 {qfq_complete}/{qfq_total} 只" if qfq_total else ""
    return {
        "id": "market_and_qfq",
        "name": "行情日线与自选覆盖",
        "status": "ok",
        "summary": f"基准日 {expected_iso} 盘后日线已齐（{md_day_rows} 行，自选 {wl_covered}/{len(wl_codes)} 只{qfq_txt}）。",
        "remediation": "",
        "action_key": None,
        "action_label": None,
        "details": details,
    }


def _check_forecast_engine_and_tracks(session: dict[str, Any]) -> dict[str, Any]:
    """Check 3: 5-pillar forecast engine live dry-run + watchlist frozen tracks."""
    expected_iso = session.get("expected_eod_date")
    wl_codes = _load_watchlist_codes()
    details: dict[str, Any] = {
        "expected_anchor_date": expected_iso,
        "watchlist_count": len(wl_codes),
    }
    frozen_count = 0
    latest_track_anchor = None
    try:
        from data_store.connection import readonly_conn

        with readonly_conn() as conn:
            if conn is not None:
                r = conn.execute("SELECT MAX(anchor_date) FROM stock_forecast_tracks").fetchone()
                latest_track_anchor = str(r[0]) if r and r[0] else None
                if expected_iso and wl_codes:
                    placeholders = ",".join("?" for _ in wl_codes)
                    c = conn.execute(
                        f"SELECT COUNT(DISTINCT code) FROM stock_forecast_tracks "
                        f"WHERE anchor_date = ? AND code IN ({placeholders})",
                        (expected_iso, *wl_codes),
                    ).fetchone()
                    frozen_count = int(c[0]) if c else 0
    except Exception as exc:
        return {
            "id": "forecast_tracks",
            "name": "五支柱预测引擎与自选冻结线",
            "status": "error",
            "summary": f"读取预测轨迹表失败（{type(exc).__name__}）",
            "remediation": "请检查数据库完整性后点击重新自检。",
            "action_key": "recheck_db",
            "action_label": "重新自检",
            "details": details,
        }

    # Live dry-run probe on 1 representative watchlist stock to verify 5-pillar formula works
    probe_ok = False
    probe_code = wl_codes[0] if wl_codes else "000538"
    probe_err = None
    try:
        from analysis.forecast_track_service import get_stock_forecast_track

        res = get_stock_forecast_track(probe_code, days=10)
        td = (res or {}).get("three_day") or {}
        if res and res.get("success") and td.get("targets") and td.get("anchor_close"):
            probe_ok = True
            details["probe_code"] = probe_code
            details["probe_anchor"] = td.get("anchor_date")
            details["probe_direction"] = td.get("direction")
        else:
            probe_err = str((res or {}).get("error") or "未返回有效三日预测点位")
    except Exception as exc:
        probe_err = f"{type(exc).__name__}: {exc}"

    details.update({
        "latest_track_anchor": latest_track_anchor,
        "frozen_count": frozen_count,
        "probe_ok": probe_ok,
        "probe_error": probe_err,
    })

    if not probe_ok:
        return {
            "id": "forecast_tracks",
            "name": "五支柱预测引擎与自选冻结线",
            "status": "error",
            "summary": f"预测引擎试算异常（标的 {probe_code}：{probe_err}）。",
            "remediation": "先确认当日盘后日线已入库，再点击「立即补跑自选冻结」重算预测线。",
            "action_key": "run_freeze",
            "action_label": "立即补跑自选冻结",
            "details": details,
        }

    if wl_codes and frozen_count < len(wl_codes):
        if session["mode"] in {"post_close_eod_window", "post_close_freeze_window"}:
            return {
                "id": "forecast_tracks",
                "name": "五支柱预测引擎与自选冻结线",
                "status": "pending",
                "summary": f"预测引擎试算正常（{probe_code}），基准日 {expected_iso} 自选冻结 {frozen_count}/{len(wl_codes)} 只（默认每晚 22:00 自动冻结）。",
                "remediation": "可等待每晚 22:00 自动执行，或现在点击「立即补跑自选冻结」提前生成明日预测线。",
                "action_key": "run_freeze",
                "action_label": "立即补跑自选冻结",
                "details": details,
            }
        return {
            "id": "forecast_tracks",
            "name": "五支柱预测引擎与自选冻结线",
            "status": "error",
            "summary": f"基准日 {expected_iso} 自选预测线缺失（已冻结 {frozen_count}/{len(wl_codes)} 只，最新冻结日 {latest_track_anchor or '无'}）。",
            "remediation": "点击「立即补跑自选冻结」生成并锁定全量自选三日预测线。",
            "action_key": "run_freeze",
            "action_label": "立即补跑自选冻结",
            "details": details,
        }

    return {
        "id": "forecast_tracks",
        "name": "五支柱预测引擎与自选冻结线",
        "status": "ok",
        "summary": f"五支柱引擎试算通过（{probe_code}），基准日 {expected_iso} 自选预测线已冻结 {frozen_count}/{len(wl_codes)} 只。",
        "remediation": "",
        "action_key": None,
        "action_label": None,
        "details": details,
    }


def _check_scoring_jobs_health() -> dict[str, Any]:
    """Check 4: recent review jobs error rate & core scoring modules importable."""
    details: dict[str, Any] = {}
    try:
        from analysis.opportunity_scorer import OpportunityScorer  # noqa: F401
        details["scorer_module"] = "ready"
    except Exception as exc:
        return {
            "id": "scoring_engine",
            "name": "个股评分与研判任务健康",
            "status": "error",
            "summary": f"核心评分引擎模块加载失败（{type(exc).__name__}）",
            "remediation": "检查后端运行环境并重启服务。",
            "action_key": "recheck_db",
            "action_label": "重新自检",
            "details": details,
        }

    jobs_db = _user_root() / "data" / "webui_jobs.sqlite"
    recent_total = 0
    recent_failed = 0
    stuck_running = 0
    if jobs_db.is_file():
        try:
            conn = sqlite3.connect(str(jobs_db), timeout=10.0)
            try:
                rows = conn.execute(
                    "SELECT status, created_at FROM webui_jobs ORDER BY created_at DESC LIMIT 10"
                ).fetchall()
                recent_total = len(rows)
                now_utc = dt.datetime.now(dt.timezone.utc)
                for st, created_at in rows:
                    st_l = str(st or "").lower()
                    if st_l == "failed":
                        recent_failed += 1
                    elif st_l in {"running", "queued"} and created_at:
                        try:
                            c_dt = dt.datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
                            if c_dt.tzinfo is None:
                                c_dt = c_dt.replace(tzinfo=_SHANGHAI)
                            if (now_utc - c_dt.astimezone(dt.timezone.utc)).total_seconds() > 1800:
                                stuck_running += 1
                        except Exception:
                            pass
            finally:
                conn.close()
        except Exception as exc:
            details["jobs_read_error"] = type(exc).__name__

    details.update({
        "recent_jobs_checked": recent_total,
        "recent_failed": recent_failed,
        "stuck_running": stuck_running,
    })
    if stuck_running > 0:
        return {
            "id": "scoring_engine",
            "name": "个股评分与研判任务健康",
            "status": "warn",
            "summary": f"检测到 {stuck_running} 个超过 30 分钟未结束的研判任务，可能存在历史卡死记录。",
            "remediation": "可重新发起单股研判验证，若持续卡住请重启 lumo-trade 容器清理残留任务。",
            "action_key": "recheck_db",
            "action_label": "重新自检",
            "details": details,
        }
    if recent_total >= 3 and recent_failed >= 3:
        return {
            "id": "scoring_engine",
            "name": "个股评分与研判任务健康",
            "status": "warn",
            "summary": f"最近 {recent_total} 次研判任务中有 {recent_failed} 次失败，建议排查行情与数据源状态。",
            "remediation": "请先点击「补跑盘后采集」确保本地数据完整，再重试个股研判。",
            "action_key": "run_eod",
            "action_label": "补跑盘后采集",
            "details": details,
        }
    return {
        "id": "scoring_engine",
        "name": "个股评分与研判任务健康",
        "status": "ok",
        "summary": f"核心评分模块正常；最近 {recent_total} 次研判任务无卡死（失败 {recent_failed} 次）。",
        "remediation": "",
        "action_key": None,
        "action_label": None,
        "details": details,
    }


def _check_turnover_gate(session: dict[str, Any]) -> dict[str, Any]:
    """Check 5: 1.5T market turnover gate freshness & validity."""
    try:
        from analysis.market_turnover_gate import evaluate_market_turnover_gate

        gate = evaluate_market_turnover_gate(allow_online=True)
        tv = gate.get("turnover_trillion")
        thr = gate.get("threshold_trillion", 1.5)
        t_date = str(gate.get("trade_date") or gate.get("date") or "")
        regime = str(gate.get("regime") or "未知")
        details = {
            "trade_date": t_date,
            "turnover_trillion": tv,
            "threshold_trillion": thr,
            "is_depressed": bool(gate.get("is_depressed")),
            "regime": regime,
        }
        if tv is None or not t_date:
            return {
                "id": "turnover_gate",
                "name": "大盘 1.5 万亿量能闸门",
                "status": "warn",
                "summary": "暂未获取到有效的全市场成交额记录。",
                "remediation": "点击「立即补跑盘后采集」刷新全市场日线后重试。",
                "action_key": "run_eod",
                "action_label": "补跑盘后采集",
                "details": details,
            }
        expected_iso = session.get("expected_eod_date") or ""
        if expected_iso and t_date < expected_iso and session.get("expect_today_eod"):
            return {
                "id": "turnover_gate",
                "name": "大盘 1.5 万亿量能闸门",
                "status": "warn",
                "summary": f"量能闸门仍停留在 {t_date}（{tv:.2f} 万亿），落后于预期交易日 {expected_iso}。",
                "remediation": "点击「立即补跑盘后采集」拉取最新交易日全市场成交额。",
                "action_key": "run_eod",
                "action_label": "补跑盘后采集",
                "details": details,
            }
        state_desc = "低迷期·已暂停买入推荐" if gate.get("is_depressed") else "活跃期·放行推荐"
        return {
            "id": "turnover_gate",
            "name": "大盘 1.5 万亿量能闸门",
            "status": "ok",
            "summary": f"{t_date} 两市成交额 {tv:.2f} 万亿（红线 {thr:.2f} 万亿 · {state_desc}）。",
            "remediation": "",
            "action_key": None,
            "action_label": None,
            "details": details,
        }
    except Exception as exc:
        return {
            "id": "turnover_gate",
            "name": "大盘 1.5 万亿量能闸门",
            "status": "error",
            "summary": f"大盘量能闸门读取异常（{type(exc).__name__}）",
            "remediation": "请检查 market_daily 表或点击重新自检。",
            "action_key": "recheck_db",
            "action_label": "重新自检",
            "details": {},
        }


def _check_windvane_and_catalyst() -> dict[str, Any]:
    """Check 6: External windvane + overnight catalyst cache (distinguish 0 matches vs error)."""
    details: dict[str, Any] = {}
    wind_ok = False
    cat_ok = False
    notes: list[str] = []

    try:
        from analysis.external_market_service import fetch_external_windvane

        wv = fetch_external_windvane()
        if isinstance(wv, dict) and wv.get("signal"):
            wind_ok = True
            details["windvane_signal"] = wv.get("signal")
            details["windvane_updated_at"] = wv.get("updated_at")
            notes.append(f"外围风向标：{wv.get('signal')}")
        else:
            notes.append("外围风向标暂未拉取")
    except Exception as exc:
        notes.append(f"外围风向标异常（{type(exc).__name__}）")

    try:
        from analysis.overnight_catalyst_service import scan_overnight_catalysts

        cat = scan_overnight_catalysts(force_refresh=False)
        if isinstance(cat, dict):
            matches = cat.get("matches") if isinstance(cat.get("matches"), list) else []
            updated = str(cat.get("updated_at") or "")
            cat_ok = True
            details["catalyst_matches"] = len(matches)
            details["catalyst_updated_at"] = updated
            notes.append(
                f"隔夜催化命中 {len(matches)} 只（{updated[:16].replace('T', ' ')}）"
                if matches else f"隔夜催化扫描正常（当前无强催化，{updated[:16].replace('T', ' ')}）"
            )
        else:
            notes.append("隔夜催化返回格式异常")
    except Exception as exc:
        notes.append(f"隔夜催化检查异常（{type(exc).__name__}）")

    if wind_ok and cat_ok:
        return {
            "id": "windvane_and_catalyst",
            "name": "外围风向标与隔夜催化",
            "status": "ok",
            "summary": "；".join(notes),
            "remediation": "",
            "action_key": None,
            "action_label": None,
            "details": details,
        }
    return {
        "id": "windvane_and_catalyst",
        "name": "外围风向标与隔夜催化",
        "status": "warn",
        "summary": "；".join(notes),
        "remediation": "点击「刷新隔夜催化扫描」拉取最新外围与快讯映射（无强催化时返回 0 条属正常）。",
        "action_key": "refresh_catalyst",
        "action_label": "刷新隔夜催化",
        "details": details,
    }


def _persist_run_to_sqlite(report: dict[str, Any]) -> None:
    try:
        from data_store.connection import get_conn

        conn = get_conn()
        conn.execute(
            """CREATE TABLE IF NOT EXISTS research_logic_health_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                checked_at TEXT NOT NULL,
                session_mode TEXT NOT NULL,
                overall_status TEXT NOT NULL,
                ok_count INTEGER NOT NULL,
                warn_count INTEGER NOT NULL,
                pending_count INTEGER NOT NULL,
                error_count INTEGER NOT NULL,
                summary TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )"""
        )
        counts = report.get("counts") or {}
        conn.execute(
            """INSERT INTO research_logic_health_runs
               (checked_at, session_mode, overall_status, ok_count, warn_count,
                pending_count, error_count, summary, payload_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                report["checked_at"],
                report["session"]["mode"],
                report["overall_status"],
                int(counts.get("ok", 0)),
                int(counts.get("warn", 0)),
                int(counts.get("pending", 0)),
                int(counts.get("error", 0)),
                report["overall_summary"],
                json.dumps(report, ensure_ascii=False),
            ),
        )
    except Exception:
        pass


def run_research_health_check(
    *,
    now: dt.datetime | None = None,
    trigger: str = "scheduled",
    persist: bool = True,
) -> dict[str, Any]:
    """Execute all 6 condition-aware checks and persist the latest report."""
    instant = now.astimezone(_SHANGHAI) if now is not None else dt.datetime.now(_SHANGHAI)
    session = classify_market_session(instant)
    checks = [
        _check_sqlite_and_worker(instant),
        _check_market_and_qfq_coverage(session),
        _check_forecast_engine_and_tracks(session),
        _check_scoring_jobs_health(),
        _check_turnover_gate(session),
        _check_windvane_and_catalyst(),
    ]
    counts = {
        "ok": sum(1 for c in checks if c["status"] == "ok"),
        "pending": sum(1 for c in checks if c["status"] == "pending"),
        "warn": sum(1 for c in checks if c["status"] == "warn"),
        "error": sum(1 for c in checks if c["status"] == "error"),
    }
    if counts["error"] > 0:
        overall_status = "error"
        overall_label = f"发现 {counts['error']} 项异常需处理"
    elif counts["warn"] > 0:
        overall_status = "warn"
        overall_label = f"有 {counts['warn']} 项提醒建议处理"
    elif counts["pending"] > 0:
        overall_status = "pending"
        overall_label = f"{session['label']} · {counts['pending']} 项待盘后落库"
    else:
        overall_status = "ok"
        overall_label = f"全部正常（{counts['ok']}/{len(checks)} 项通过）"

    actionable = [c for c in checks if c["status"] != "ok"]
    overall_summary = (
        f"当前时段：{session['label']}。{overall_label}。"
        + (f" 需关注：{'；'.join(c['name'] for c in actionable)}。" if actionable else " 研判逻辑全链路数据与模型均处于健康状态。")
    )
    report = {
        "success": True,
        "trigger": trigger,
        "checked_at": instant.isoformat(timespec="seconds"),
        "interval_minutes": 15,
        "session": session,
        "overall_status": overall_status,
        "overall_label": overall_label,
        "overall_summary": overall_summary,
        "counts": counts,
        "checks": checks,
    }
    if persist:
        try:
            _write_atomic_json(status_file_path(), report)
        except Exception:
            pass
        _persist_run_to_sqlite(report)
    return report


def read_cached_research_health() -> dict[str, Any] | None:
    path = status_file_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None
