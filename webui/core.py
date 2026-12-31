"""Framework-agnostic WebUI core layer.

Holds helpers, service singletons, and module-level constants that
were originally defined in webui/app.py. Both webui/app.py (Flask
fallback during migration) and webui/robyn_app.py (Robyn runtime)
import from here.
"""

from __future__ import annotations

import os
import sys
import json
import hashlib
import math
import random
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import urllib.parse
import warnings
import webbrowser
import datetime
import logging
from collections import defaultdict
from html import unescape
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import plotly.utils

warnings.filterwarnings("ignore")

PROJECT_ROOT_PATH = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT_PATH) not in sys.path:
    sys.path.append(str(PROJECT_ROOT_PATH))

if os.environ.get("KRONOS_DISABLE_TORCH", "0").lower() in {"1", "true", "yes"}:
    MODEL_AVAILABLE = False
    Kronos = KronosTokenizer = KronosPredictor = None
    print("Kronos model import disabled by KRONOS_DISABLE_TORCH")
else:
    try:
        from model import Kronos, KronosTokenizer, KronosPredictor

        MODEL_AVAILABLE = True
    except ImportError:
        MODEL_AVAILABLE = False
        Kronos = KronosTokenizer = KronosPredictor = None
        print("Warning: Kronos model is unavailable; prediction is disabled until the model can be loaded")
        print(f"Model import error: {sys.exc_info()[1]}")

from webui.services.background_jobs import BackgroundJobService
from webui.services.analysis_jobs import AnalysisJobRequestParser, normalize_stock_codes, safe_int
from webui.services.configuration_service import RuntimeConfigurationService
from webui.services.http_client import request_text
from webui.services.job_store import JobStore
from webui.services.prediction_history_service import PredictionHistoryService
from webui.services.stock_feedback_service import StockFeedbackService
from webui.services.official_policy_service import OfficialPolicyService
from webui.services.kline_default_adapters import build_default_stock_kline_service
from webui.services.intraday_review_service import IntradayReviewService
from webui.services.intraday_prediction_service import collect_and_label as collect_intraday_prediction_sample
from analysis.intraday_entry_review import analyze_intraday_entry
from webui.services.market_intelligence import MarketIntelligenceService
from webui.services.model_runtime import (
    ModelRuntimeContext,
    load_model_payload,
    loaded_model_info,
    run_prediction_payload,
)
from webui.services.paths import ensure_user_subdirs, legacy_watchlist_paths, project_root, results_dir, user_root
from webui.services.pattern_search_service import PatternSearchService
from webui.services.stock_suite_service import STOCK_SUITE_SERVICE
from webui.services.trading_client_service import TradingClientService
from webui.services.watchlist_service import WatchlistService
from webui.services.c6_candidate_snapshot_service import C6CandidateSnapshotService
from webui.services.capital_rankings_service import CapitalRankingsService
from webui.services.capital_flow_monitor_service import CapitalFlowMonitorService
from webui.services.paper_trading_service import PaperTradingService
from webui.services.paper_auto_follow_service import PaperAutoFollowService
from webui.services.notification_events import NotificationEventService
from webui.services.stock_push_service import (
    SINGLE_REVIEW_ENTRYPOINT, StockPushService, trusted_review_mode_for_job,
)
from webui.services.scoring_health_service import ScoringHealthService
from webui.services.db_backup_service import DbBackupService
from webui.services.command_center_service import CommandCenterService
from webui.services.market_pulse_service import MarketPulseService
from webui.services.trading_plan_service import TradingPlanService
from data_store import opportunity_repo

logger = logging.getLogger(__name__)


def _normalize_market_cloud_trade_date(value):
    """Normalize a requested market-cloud session without silently downgrading it."""
    text = str(value or '').strip()
    if not text:
        return ''
    compact = re.sub(r'\D', '', text)
    if len(compact) != 8:
        return ''
    try:
        datetime.datetime.strptime(compact, '%Y%m%d')
    except ValueError:
        return ''
    return compact


def _verify_market_snapshot_target_universe(rows, manifest, trade_date):
    """Verify snapshot coverage against a dated, source-backed target roster.

    A broad row-count floor is only a provider minimum. It is not evidence that
    all eligible Shanghai/Shenzhen main-board non-ST securities are present.
    The verifier therefore requires an explicit point-in-time roster and exact
    identity evidence before a scan may be called full-market.
    """
    from data_store.stock_universe import is_sh_sz_mainboard_code, is_st_security_name

    requested_day = _normalize_market_cloud_trade_date(trade_date)
    result = {
        "status": "unverified",
        "target_universe": "shenzhen_shanghai_mainboard_non_st",
        "as_of": requested_day or None,
        "expected_n": None,
        "observed_n": None,
        "missing_n": None,
        "unexpected_n": None,
        "missing_codes_sample": [],
        "unexpected_codes_sample": [],
        "reason_code": "dated_target_roster_provider_not_connected",
    }
    if not requested_day:
        result["reason_code"] = "target_trade_date_invalid"
        return result
    if not isinstance(manifest, dict):
        result["status"] = "not_connected"
        return result

    reported_status = str(manifest.get("status") or "").strip().lower()
    if reported_status in {"not_connected", "not_collected", "source_incomplete", "source_error"}:
        result["status"] = reported_status
        result["reason_code"] = str(manifest.get("reason_code") or {
            "not_connected": "dated_target_roster_provider_not_connected",
            "not_collected": "dated_target_roster_not_collected",
            "source_incomplete": "dated_target_roster_source_incomplete",
            "source_error": "dated_target_roster_source_error",
        }[reported_status])
        if manifest.get("source"):
            result["source"] = str(manifest.get("source"))
        return result

    manifest_day = _normalize_market_cloud_trade_date(
        manifest.get("trade_date") or manifest.get("as_of")
    )
    roster = manifest.get("expected_roster")
    source = str(manifest.get("source") or "").strip()
    version = str(manifest.get("source_version") or manifest.get("version") or "").strip()
    evidence_ref = str(manifest.get("evidence_sha256") or manifest.get("evidence_id") or "").strip()
    if (manifest.get("complete") is not True
            or manifest.get("target_universe") != result["target_universe"]
            or manifest_day != requested_day
            or not source or not version or not evidence_ref
            or not isinstance(roster, list) or not roster):
        result["status"] = "source_incomplete"
        result["reason_code"] = str(manifest.get("reason_code") or "dated_target_roster_evidence_invalid")
        return result

    expected_codes = set()
    for item in roster:
        if not isinstance(item, dict):
            result["status"] = "source_incomplete"
            result["reason_code"] = "dated_target_roster_row_invalid"
            return result
        raw_code = item.get("ts_code") or item.get("code") or item.get("symbol")
        code = re.sub(r"\D", "", str(raw_code or ""))
        identity_day = _normalize_market_cloud_trade_date(
            item.get("identity_as_of") or item.get("status_as_of")
        )
        status = str(item.get("status") or "").strip().lower()
        name = str(item.get("name") or item.get("stock_name") or "").strip()
        verified_non_st = (
            status == "verified_non_st"
            or (item.get("is_st") is False and identity_day == requested_day)
        )
        if (len(code) != 6 or not is_sh_sz_mainboard_code(code)
                or identity_day != requested_day or not verified_non_st
                or is_st_security_name(name) or code in expected_codes):
            result["status"] = "source_incomplete"
            result["reason_code"] = "dated_target_roster_row_unverified_or_duplicated"
            return result
        expected_codes.add(code)

    observed_target_codes = set()
    unexpected_codes = set()
    for item in rows or []:
        if not isinstance(item, dict):
            result["status"] = "incomplete"
            result["reason_code"] = "snapshot_row_invalid"
            return result
        if _normalize_market_cloud_trade_date(item.get("trade_date")) != requested_day:
            result["status"] = "incomplete"
            result["reason_code"] = "snapshot_row_date_mismatch"
            return result
        raw_code = item.get("code") or item.get("ts_code") or item.get("symbol")
        code = re.sub(r"\D", "", str(raw_code or ""))
        if len(code) != 6 or not is_sh_sz_mainboard_code(code):
            continue
        name = str(item.get("name") or item.get("stock_name") or "").strip()
        if is_st_security_name(name):
            continue
        if code in expected_codes:
            observed_target_codes.add(code)
        else:
            unexpected_codes.add(code)

    missing = sorted(expected_codes - observed_target_codes)
    unexpected = sorted(unexpected_codes)
    result.update({
        "status": "complete" if not missing and not unexpected else "incomplete",
        "source": source,
        "source_version": version,
        "evidence_ref": evidence_ref,
        "expected_n": len(expected_codes),
        "observed_n": len(observed_target_codes),
        "missing_n": len(missing),
        "unexpected_n": len(unexpected),
        "missing_codes_sample": missing[:20],
        "unexpected_codes_sample": unexpected[:20],
        "reason_code": None if not missing and not unexpected else "target_universe_coverage_mismatch",
    })
    return result


def _json_safe(value):
    """Convert nested runtime values into JSON-safe primitives."""
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return float(value)
    if pd.isna(value) if not isinstance(value, (dict, list, tuple, set, str, bytes)) else False:
        return None
    return value

PROJECT_ROOT = project_root()
USER_ROOT = user_root()
ensure_user_subdirs(USER_ROOT)
# WebUI与桌面使用相同持久数据目录；显式数据库/数据目录设置仍优先。
os.environ.setdefault("KRONOS_DATA_DIR", str(USER_ROOT / "data"))
os.environ.setdefault("KRONOS_CONFIG_DIR", str(USER_ROOT / "config"))
RESULTS_DIR = results_dir()
REPORT_DIRS = {
    "results": RESULTS_DIR,
    "reports": USER_ROOT / "reports",
    "integrated_results": USER_ROOT / "integrated_results",
}
PRIMARY_OPPORTUNITY_REPORT_RE = re.compile(r"^opportunity_top10_\d{8}_\d{6}\.md$")

CONFIGURATION_SERVICE = RuntimeConfigurationService(PROJECT_ROOT, USER_ROOT)
JOB_STORE = JobStore(USER_ROOT / "data" / "webui_jobs.sqlite")
JOB_SERVICE = BackgroundJobService(JOB_STORE, sanitizer=lambda value: _json_safe(value))
ANALYSIS_JOB_PARSER = AnalysisJobRequestParser()
STOCK_KLINE_SERVICE = build_default_stock_kline_service(USER_ROOT / "data")
PREDICTION_HISTORY_SERVICE = PredictionHistoryService(USER_ROOT / "data" / "prediction_history.json")


def _update_job(job_id, **updates):
    """Keep legacy task workers on the account-scoped background-job service."""
    return JOB_SERVICE.update(job_id, **updates)


def _append_job_log(job_id, message):
    """Append worker progress through the same account-scoped job service."""
    return JOB_SERVICE.append_log(job_id, message)


def _get_job_snapshot(job_id=None):
    """Return a JSON-safe task snapshot for the Robyn routes and desktop UI."""
    snapshot = JOB_SERVICE.snapshot(job_id, limit=20)
    reconcile = globals().get("_reconcile_completed_opportunity_job")
    config = None

    def present(job):
        nonlocal config
        if callable(reconcile):
            job = reconcile(job)
        if not isinstance(job, dict) or not isinstance(job.get("result"), dict):
            return job
        result = job["result"]
        if not isinstance(result.get("stocks"), list):
            return job
        from webui.services.stock_review_presentation import review_display_copy
        result = review_display_copy(result)
        if config is None:
            config = STOCK_PUSH_SERVICE.config()
        review_mode = trusted_review_mode_for_job(
            job.get('type'), job.get('params'), job_id=job.get('id'),
        )
        try:
            from analysis.market_turnover_gate import evaluate_market_turnover_gate
            _prod_turnover_gate = evaluate_market_turnover_gate(allow_online=False)
        except Exception:
            _prod_turnover_gate = None
        try:
            from analysis.mine_sweeper import evaluate_stock_mines, get_blacklist_map
            _prod_bl_map = get_blacklist_map()
        except Exception:
            evaluate_stock_mines = None
            _prod_bl_map = {}
        _prod_fc_dir_map: dict[str, str] = {}
        try:
            import sqlite3 as _sq3
            from data_store.connection import db_path as _fc_db_path
            _fc_conn = _sq3.connect(str(_fc_db_path()), timeout=5.0)
            try:
                for _r in _fc_conn.execute(
                    """
                    SELECT t.code, t.direction
                    FROM stock_forecast_tracks t
                    INNER JOIN (
                        SELECT code, MAX(anchor_date) AS max_ad
                        FROM stock_forecast_tracks
                        GROUP BY code
                    ) m ON t.code = m.code AND t.anchor_date = m.max_ad
                    """
                ).fetchall():
                    if _r[0] and _r[1]:
                        _prod_fc_dir_map[str(_r[0]).strip().zfill(6)] = str(_r[1]).strip()
            finally:
                _fc_conn.close()
        except Exception:
            pass

        def _with_prod_gates(s: dict) -> dict:
            out = dict(s)
            norm_c = "".join(ch for ch in str(out.get("code") or "") if ch.isdigit()).zfill(6) if out.get("code") else ""
            if not out.get("forecast_direction") and norm_c and norm_c in _prod_fc_dir_map:
                out["forecast_direction"] = _prod_fc_dir_map[norm_c]
            if not isinstance(out.get("mine_sweeper"), dict) and evaluate_stock_mines is not None and out.get("code"):
                try:
                    out["mine_sweeper"] = evaluate_stock_mines(str(out["code"]), blacklist_map=_prod_bl_map)
                except Exception:
                    out["mine_sweeper"] = None
            if not isinstance(out.get("market_turnover_gate"), dict) and _prod_turnover_gate is not None:
                out["market_turnover_gate"] = _prod_turnover_gate
            adm = STOCK_PUSH_SERVICE.admission_for_result(out, config, review_mode=review_mode)
            out["admission"] = adm
            out["ledger_pre_gate_eligible"] = bool(adm.get("ledger_pre_gate_eligible"))
            return out

        stocks = [
            _with_prod_gates(stock)
            for stock in result["stocks"]
            if isinstance(stock, dict)
        ]
        return {
            **job,
            "result": {
                **result,
                "stocks": stocks,
                "displayed_admitted_count": sum(
                    bool(stock["admission"].get("eligible")) for stock in stocks
                ),
                "review_thresholds": {
                    "min_rank_percentile": config["min_rank_percentile"],
                    "max_risk": config["max_risk"],
                },
            },
        }

    if job_id:
        return present(snapshot)
    return [present(job) for job in (snapshot or [])]


def _get_job_summary_snapshot(limit=20):
    """Read compact task status for polling; full results load only on demand."""
    summaries = JOB_SERVICE.list_recent_summaries(limit=limit)
    return [
        {**job, 'logs': (job.get('logs') or [])[-30:], 'result': None}
        for job in summaries if isinstance(job, dict)
    ]


def _review_source_counts(score_detail, evidence):
    """Count only materials actually present in the review evidence payload."""
    counts = {}
    seen = {}
    verified = {}
    evidence = evidence if isinstance(evidence, dict) else {}
    for item in evidence.get("items") or []:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or item.get("title") or "").strip()
        if not item_id:
            continue
        references = item.get("references") if isinstance(item.get("references"), list) else []
        if not references:
            references = [{"source": item.get("source")}]
        for reference in references:
            if not isinstance(reference, dict):
                continue
            source = str(reference.get("source") or item.get("source") or "").strip()
            if not source:
                continue
            source_seen = seen.setdefault(source, set())
            if item_id in source_seen:
                continue
            source_seen.add(item_id)
            counts[source] = len(source_seen)
            if item.get("counted"):
                verified.setdefault(source, set()).add(item_id)

    detail = score_detail if isinstance(score_detail, dict) else {}
    sentiment = (detail.get("details") or {}).get("sentiment") or {}
    guba = sentiment.get("guba_sentiment") or {}
    if isinstance(guba, dict) and not guba.get("excluded") and guba.get("total_posts") is not None:
        try:
            counts["东方财富股吧（评论样本）"] = max(0, int(guba.get("total_posts") or 0))
        except (TypeError, ValueError):
            pass
    return [
        {
            "platform": source,
            "count": count,
            "verified_count": len(verified.get(source, set())),
            "excluded_count": max(0, count - len(verified.get(source, set()))),
            "unit": "条评论样本" if source == "东方财富股吧（评论样本）" else "条资料",
        }
        for source, count in sorted(counts.items(), key=lambda row: row[0])
    ]


STOCK_FEEDBACK_SERVICE = StockFeedbackService(USER_ROOT / "data" / "stock_feedback.json")
OFFICIAL_POLICY_SERVICE = OfficialPolicyService()
MARKET_INTELLIGENCE_SERVICE = MarketIntelligenceService()
INTRADAY_REVIEW_SERVICE = IntradayReviewService(PROJECT_ROOT_PATH, OFFICIAL_POLICY_SERVICE, MARKET_INTELLIGENCE_SERVICE)
PATTERN_SEARCH_SERVICE = PatternSearchService(USER_ROOT / "data" / "pattern_fingerprints.db")
TRADING_CLIENT_SERVICE = TradingClientService(PROJECT_ROOT / "config" / "trading_client_adapters.json")
WATCHLIST_SERVICE = WatchlistService(
    USER_ROOT / "config" / "watchlist.json", legacy_paths=legacy_watchlist_paths(USER_ROOT)
)
C6_CANDIDATE_SNAPSHOT_SERVICE = C6CandidateSnapshotService(USER_ROOT / "data")
# 资金榜单(主力净流入榜+龙虎榜):注入自选服务的实时报价以叠加最新价/涨跌幅
CAPITAL_RANKINGS_SERVICE = CapitalRankingsService(quote_provider=WATCHLIST_SERVICE.quotes)
CAPITAL_FLOW_MONITOR_SERVICE = CapitalFlowMonitorService()
# 模拟盘台账(起始100W,含简化费用):盯市价复用自选实时报价
PAPER_TRADING_SERVICE = PaperTradingService(quote_provider=WATCHLIST_SERVICE.quotes)
# 整库备份(导出一致性快照 / 导入校验→自动备份→灌库→migrate)
DB_BACKUP_SERVICE = DbBackupService()
# 应用内通知事件(EOD 复盘 / 机会挖掘 / 自动跟单完成时入队,前端通知条「系统」分类消费)
NOTIFICATION_EVENTS = NotificationEventService()
# 页面内展示最多十只达标推荐；定时研判、状态持久化由独立服务管理。
STOCK_PUSH_SERVICE = StockPushService(
    USER_ROOT / "config" / "stock_push.json",
    USER_ROOT / "data" / "stock_push_sent.json",
    None,
)
# 评分算法健康度:优先读 results_dir()(桌面/CLI 统一目录),回退仓内 results/(历史回测CSV所在)
SCORING_HEALTH_SERVICE = ScoringHealthService([RESULTS_DIR, PROJECT_ROOT / "results"])
# 模拟盘自动跟单(机会报告达档自动建仓,EOD 持有到期平仓;默认关闭,配置见后台设置页)
AUTO_FOLLOW_SERVICE = PaperAutoFollowService(
    PAPER_TRADING_SERVICE,
    CONFIGURATION_SERVICE.load_auto_follow_config,
    USER_ROOT / "data" / "paper_auto_follow.json",
    events=NOTIFICATION_EVENTS,
)


# ----------------------------- 风险·机遇 作战大屏 -----------------------------
def _cc_market_env():
    """复用风向服务中真实沪深300收益，缺失字段保持未知。"""
    benchmark = MARKET_PULSE_SERVICE.payload().get("benchmark") or {}
    return {key: value for key, value in {
        "hs300_ret_5d": benchmark.get("chg_5d"),
        "hs300_ret_20d": benchmark.get("chg_20d"),
    }.items() if value is not None}


def _cc_holdings():
    """Paper-trading account + positions + max drawdown,供组合风险层。"""
    account = PAPER_TRADING_SERVICE.account_summary()
    positions = PAPER_TRADING_SERVICE.positions()
    # stats().max_drawdown 为负值(峰值回撤比例);引擎期望正的回撤幅度
    try:
        mdd = abs(float(PAPER_TRADING_SERVICE.stats().get("max_drawdown") or 0.0))
    except Exception:
        mdd = 0.0
    return {"account": account, "positions": positions, "max_drawdown": mdd}


def _command_center_available_dates(limit=60):
    """有机会挖掘 run 的日期(新→旧),用于大屏选日。数据源:SQLite ``opportunity_run``。"""
    try:
        from data_store import opportunity_repo
        rows = opportunity_repo.runs_by_day(limit=limit)
    except Exception as exc:
        logger.debug(f"读取机会挖掘按天列表失败: {exc}")
        return []
    dates = []
    for row in rows or []:
        d = str((row or {}).get('run_date') or '')[:10]
        if d and d not in dates:
            dates.append(d)
    return dates[:limit]


# 大屏撮合矩阵取当日 run 的前 N 名(与报告「综合排名 TOP20」同口径)。
# 一次 run 入库的是全量候选(数百只),全铺进矩阵会被低分噪声淹没。
COMMAND_CENTER_TOP_N = 20


def _command_center_item_from_row(row):
    """``opportunity_item`` 行 → 大屏矩阵 item(自带风险信号,供撮合直接消费)。"""
    row = dict(row or {})
    scores = _json_obj(row.get('scores_json'), {})
    signals = _json_obj(row.get('signals_json'), {})
    sig = dict(signals) if isinstance(signals, dict) else {}
    # 板块拥挤度用七维里的板块分(sidecar 时代由 sector_score 字段承载)
    sector_score = _safe_float(scores.get('sector'), None) if isinstance(scores, dict) else None
    if sector_score is not None and 'sector_score' not in sig:
        sig['sector_score'] = sector_score
    code = _stock_code_key(row.get('code'))
    return {
        'code': code,
        'stock_code': code,
        'name': row.get('name'),
        'stock_name': row.get('name'),
        'score': _safe_float(row.get('total_score'), None),
        'rating': row.get('rating'),
        'sector': row.get('sector'),
        'sector_code': row.get('sector_code'),
        'change_pct': _safe_float(row.get('change_pct'), None),
        'degraded': bool(row.get('degraded')),
        'signals': sig,
        'scores': scores if isinstance(scores, dict) else {},
    }


def _command_center_report(date=None):
    """当日机会挖掘结果(数据源:**SQLite** ``opportunity_run``/``opportunity_item``)。

    同日多次 run 按 code 去重保留最高综合分,按分降序取前 ``COMMAND_CENTER_TOP_N`` 名。
    ``date`` 为空 → 最近一个有 run 的日子;指定日无 run → 回退最近一天。
    每条 item 自带 ``signals``(风险信号 + 板块分),大屏不再依赖 markdown 报告与
    ``.signals.json`` 旁挂文件。
    """
    empty = {"items": [], "file": None, "date": None, "report_count": 0, "run_ids": []}
    try:
        from data_store import opportunity_repo
    except Exception as exc:
        logger.debug(f"opportunity_repo 不可用: {exc}")
        return empty

    try:
        target = str(date or "").strip()[:10]
        runs = opportunity_repo.list_runs(run_date=target, limit=50) if target else []
        if not runs:  # 未指定日 / 该日无 run → 回退最近一次 run 所在的那天
            latest = opportunity_repo.latest_run()
            if not latest:
                return empty
            target = str(latest.get('run_date') or latest.get('run_at') or '')[:10]
            runs = opportunity_repo.list_runs(run_date=target, limit=50) or [latest]
    except Exception as exc:
        logger.debug(f"读取当日机会挖掘 run 失败: {exc}")
        return empty

    # list_runs 已按时间倒序:最新一次 run 的报告名用于 as_of 展示
    newest_file = None
    merged = {}
    run_ids = []
    for run in runs:
        rid = run.get('id')
        if rid is None:
            continue
        run_ids.append(int(rid))
        if newest_file is None:
            newest_file = Path(str(run.get('report_file') or '')).name or None
        try:
            rows = opportunity_repo.items_for_run(int(rid))
        except Exception as exc:
            logger.debug(f"读取 run {rid} 明细失败: {exc}")
            continue
        for row in rows:
            item = _command_center_item_from_row(row)
            code = item['code']
            if not code or item['score'] is None:
                continue
            prev = merged.get(code)
            if prev is None or item['score'] > prev['score']:
                merged[code] = item

    items = sorted(merged.values(), key=lambda i: i['score'], reverse=True)
    return {
        "items": items[:COMMAND_CENTER_TOP_N],
        "file": newest_file,
        "date": target or None,
        "report_count": len(run_ids),
        "run_ids": run_ids,
    }


def _market_pulse_index_bars(symbols, datalen=160, as_of=None):
    from analysis import market_regime

    return market_regime.get_index_bars(symbols, datalen=datalen, as_of=as_of)


def _market_pulse_index_quotes(symbols):
    from data_store.index_quote_fetch import fetch_index_quotes

    quotes = fetch_index_quotes(symbols)
    # ⚠️ core.py 用的是 `import datetime`(模块),不是 `from datetime import datetime`,
    # 因此这里必须写 datetime.datetime.now(),与本文件其余调用一致。
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    return {sym: {**q, "date": today} for sym, q in quotes.items()}


def _market_pulse_series(end_date=None, limit=60):
    from analysis import sector_series

    return sector_series.load_all_series(end_date=end_date, limit=limit, include_stale=True)


def _market_pulse_rules(series_by_sector, weights=None, enabled=None):
    from analysis import sector_turning

    return sector_turning.evaluate_universe(series_by_sector, weights=weights,
                                            enabled=enabled)


def _market_pulse_rule_stats():
    """判据校验结果(scripts/validate_turning_rules.py 写入)。缺失 → 空,不放行任何判据。"""
    from data_store import kv_repo

    hit = kv_repo.get("market_pulse", "rule_stats")
    return (hit[0] or {}) if hit else {}


MARKET_PULSE_SERVICE = MarketPulseService(
    index_bars=_market_pulse_index_bars,
    index_quotes=_market_pulse_index_quotes,
    sector_series=_market_pulse_series,
    turning_rules=_market_pulse_rules,
    rule_stats=_market_pulse_rule_stats,
)


def market_pulse_payload(as_of=None):
    """总览页「指数风向 + 板块机会与拐点」payload(见 MarketPulseService.payload)。"""
    return MARKET_PULSE_SERVICE.payload(as_of=as_of)


def _trading_plan_kline(code):
    from data_store.stock_universe import require_current_stock_universe
    code = require_current_stock_universe(code)
    payload, error = STOCK_KLINE_SERVICE.get_payload(code, period="daily", limit=240)
    if error:
        raise ValueError(error)
    return payload or {}


def _get_historical_qfq_kline_payload(stock_code, as_of, limit=500):
    """Read a source-bound QFQ stream available by an exact historical cutoff.

    This endpoint is cache-only. It never fetches newer data to fill a historical
    replay and never falls back to the current canonical series.
    """
    from data_store.market_data_service import get_daily

    codes = normalize_stock_codes([stock_code])
    if not codes:
        return {
            "code": str(stock_code or ""), "available": False, "records": [],
            "price_adjustment": "unknown", "data_stale": True,
            "message": "历史回看股票代码无效。",
        }, None
    code = codes[0]
    try:
        cutoff = pd.Timestamp(as_of)
        if pd.isna(cutoff) or cutoff.tzinfo is None:
            raise ValueError("需要带时区的精确截止时间")
        cutoff = cutoff.tz_convert("Asia/Shanghai")
    except (TypeError, ValueError, OverflowError) as exc:
        return {
            "code": code, "available": False, "records": [],
            "price_adjustment": "unknown", "data_stale": True,
            "message": f"历史回看截止时间无效：{exc}",
        }, None

    cutoff_date = cutoff.date().isoformat()
    start = (cutoff.date() - datetime.timedelta(days=730)).isoformat()
    try:
        frame, metadata = get_daily(
            code, start, cutoff_date,
            purpose="historical_research", allow_fetch=False,
            as_of=cutoff.isoformat(), required_adjustment_mode="qfq",
            allow_partial=True,
        )
    except Exception as exc:  # noqa: BLE001 — retain the actual local PIT rejection
        return {
            "code": code, "available": False, "records": [],
            "purpose": "historical_research", "price_adjustment": "unknown",
            "data_stale": True,
            "message": f"截止时点前没有可用的本地前复权批次：{type(exc).__name__}: {exc}",
        }, None

    metadata = metadata if isinstance(metadata, dict) else {}
    contract = metadata.get("adjustment_contract")
    contract = contract if isinstance(contract, dict) else {}
    parameters = contract.get("parameters")
    parameters = parameters if isinstance(parameters, dict) else {}
    anchor = str(parameters.get("adjustment_anchor_date") or "")[:10]
    basis = str(contract.get("basis_reference") or "")
    refs = contract.get("_observation_batches")
    refs = refs if isinstance(refs, list) else []
    receipt_cutoff = cutoff.tz_convert("UTC")
    receipt_times = []
    for ref in refs:
        if not isinstance(ref, dict) or not ref.get("received_at") or not ref.get("batch_id"):
            return {
                "code": code, "available": False, "records": [],
                "purpose": "historical_research", "price_adjustment": "unknown",
                "data_stale": True,
                "message": "历史回看来源批次缺少接收时间或批次编号。",
            }, None
        try:
            received = pd.Timestamp(ref["received_at"])
            if received.tzinfo is None or received.tz_convert("UTC") > receipt_cutoff:
                return {
                    "code": code, "available": False, "records": [],
                    "purpose": "historical_research", "price_adjustment": "unknown",
                    "data_stale": True,
                    "message": "历史回看批次晚于所选时点收到，已阻止未来信息进入回放。",
                }, None
            receipt_times.append(received.tz_convert("UTC"))
        except (TypeError, ValueError, OverflowError):
            return {
                "code": code, "available": False, "records": [],
                "purpose": "historical_research", "price_adjustment": "unknown",
                "data_stale": True,
                "message": "历史回看来源批次接收时间无法核验。",
            }, None

    if (
        contract.get("adjustment_mode") != "qfq"
        or contract.get("basis_reference_status") != "known"
        or not anchor or anchor > cutoff_date
        or basis != f"front_adjusted_as_of_{anchor}"
        or not refs
    ):
        return {
            "code": code, "available": False, "records": [],
            "purpose": "historical_research", "price_adjustment": "unknown",
            "data_stale": True,
            "message": "历史回看没有同一来源、已知前复权基准且可追溯接收时点的行情合同。",
        }, None

    if (
        frame is None or getattr(frame, "empty", True)
        or metadata.get("coverage_status") != "complete"
        or int(metadata.get("missing_session_count") or 0) != 0
    ):
        return {
            "code": code, "available": False, "records": [],
            "purpose": "historical_research", "price_adjustment": "qfq",
            "adjustment_contract": {k: v for k, v in contract.items() if not str(k).startswith("_")},
            "coverage_status": metadata.get("coverage_status"),
            "missing_session_count": metadata.get("missing_session_count"),
            "data_stale": True,
            "message": "历史回看行情覆盖不完整；未使用在线补采或较新数据补齐。",
        }, None

    stamps = pd.to_datetime(frame.get("timestamps"), errors="coerce")
    if stamps.isna().any() or str(stamps.max().date()) != cutoff_date:
        return {
            "code": code, "available": False, "records": [],
            "purpose": "historical_research", "price_adjustment": "qfq",
            "data_stale": True,
            "message": f"历史回看行情未覆盖截止交易日 {cutoff_date}。",
        }, None

    records = []
    for row in frame.sort_values("timestamps").to_dict(orient="records"):
        stamp = pd.Timestamp(row.pop("timestamps"))
        records.append({
            "date": stamp.date().isoformat(),
            **{field: _safe_float(row.get(field), None) for field in ("open", "high", "low", "close", "volume", "amount")},
        })
    safe_limit = safe_int(limit, 500, minimum=30, maximum=500) or 500
    public_refs = [
        {**ref, "code": code, "source": str(contract.get("source") or "unknown")}
        for ref in refs if isinstance(ref, dict)
    ]
    return {
        "code": code, "period": "daily", "purpose": "historical_research",
        "source": str(contract.get("source") or "unknown"),
        "source_observation_refs": public_refs,
        "source_observation_ref_by_trade_date": (
            contract.get("_observation_ref_by_trade_date")
            if isinstance(contract.get("_observation_ref_by_trade_date"), dict) else {}
        ),
        "data_received_at": max(receipt_times).isoformat() if receipt_times else None,
        "data_as_of": cutoff_date, "data_stale": False,
        "price_adjustment": "qfq", "price_adjustment_evidence": basis,
        "adjustment_contract": {k: v for k, v in contract.items() if not str(k).startswith("_")},
        "coverage_status": metadata.get("coverage_status"),
        "missing_session_count": metadata.get("missing_session_count"),
        "provenance_status": "verified_observation_batch_as_of_cutoff",
        "cache_status": metadata.get("cache_status"),
        "cache_source": "immutable_observation",
        "available": True,
        "records": records[-safe_limit:],
    }, None

def _get_stock_kline_payload(
    stock_code, period="daily", limit=120, *, force_refresh=False,
    purpose=None, prefer_adjusted=False, enforce_research_universe=False, as_of=None,
    target_date=None,
):
    """Keep the Robyn route contract wired to the shared K-line service."""
    if purpose == "verified_target_outcome":
        from data_store.market_data_service import get_verified_qfq_target_observation

        return get_verified_qfq_target_observation(stock_code, target_date), None
    if enforce_research_universe:
        from data_store.stock_universe import require_current_stock_universe

        stock_code = require_current_stock_universe(stock_code)
    if purpose == "historical_research":
        return _get_historical_qfq_kline_payload(stock_code, as_of, limit)

    options = {}
    if force_refresh:
        options["force_refresh"] = True
    if purpose is not None:
        options["purpose"] = purpose
    if prefer_adjusted:
        options["prefer_adjusted"] = True
    payload, error = STOCK_KLINE_SERVICE.get_payload(
        stock_code, period=period, limit=limit, **options
    )
    from webui.services.jvquant_fallback_service import supplement

    codes = normalize_stock_codes([stock_code])
    if codes and not prefer_adjusted:
        safe_limit = safe_int(limit, 120, minimum=30, maximum=500) or 120
        payload = supplement(codes[0], period, safe_limit, payload)
        if payload and payload.get("available"):
            error = None
    return payload, error


def _latest_stock_quote(stock_code):
    """Read the process quote cache without inventing missing values or times."""
    code = str(stock_code or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        return {"available": False, "code": code, "price": None, "change_pct": None,
                "volume": None, "quote_time": None, "updated_at": None,
                "fetched_at": None, "source": None}
    prefix = "sh" if code.startswith("6") else "sz"
    quote = (market_state.get("real_data_cache") or {}).get(prefix + code) or {}
    if not quote:
        quote = next((
            item for item in (market_state.get("stocks") or [])
            if str(item.get("code") or "").strip().zfill(6) == code
        ), {})

    price = _safe_float(quote.get("price"), None) if isinstance(quote, dict) else None
    available = price is not None and price > 0
    return {
        "available": available,
        "code": code,
        "name": str((quote or {}).get("name") or ""),
        "price": round(price, 2) if available else None,
        "change_pct": _safe_float((quote or {}).get("change_pct", (quote or {}).get("change")), None)
        if available else None,
        "volume": _safe_float((quote or {}).get("volume"), None) if available else None,
        "quote_time": (quote or {}).get("provider_published_at") or (quote or {}).get("quote_time")
        if available else None,
        # updated_at is a cache-write time, not proof of the provider's quote time.
        "updated_at": None,
        "fetched_at": (quote or {}).get("received_at") or (quote or {}).get("fetched_at")
        if available else None,
        "source": (quote or {}).get("source") or None,
    }


TRADING_PLAN_SERVICE = TradingPlanService(
    store_path=USER_ROOT / "config" / "trading_plans.json",
    watchlist=WATCHLIST_SERVICE.list_items,
    opportunities=lambda: _command_center_report(),
    market_pulse=lambda: MARKET_PULSE_SERVICE.payload(),
    holdings=_cc_holdings,
    quotes=WATCHLIST_SERVICE.quotes,
    kline=_trading_plan_kline,
    metadata=WATCHLIST_SERVICE._sector_info,
)


def start_sector_refresh():
    """板块日序列盘中重算 / 收盘定稿守护线程(见 sector_series.start_finalize_daemon)。"""
    try:
        from analysis import sector_series

        return sector_series.start_finalize_daemon()
    except Exception as exc:  # noqa: BLE001 — 守护线程启动失败不阻塞服务
        logger.debug(f"启动板块序列守护线程失败: {exc}")
        return None


COMMAND_CENTER_SERVICE = CommandCenterService(
    load_report=lambda: _command_center_report(),
    capital_rankings=lambda: CAPITAL_RANKINGS_SERVICE.moneyflow_ranking(top_n=20),
    market_env=_cc_market_env,
    holdings=_cc_holdings,
    quotes=WATCHLIST_SERVICE.quotes,
    hot_membership=lambda date=None: _hot_sector_stock_membership_index(
        _hot_sector_snapshot_for_date(date)),
    news_index=lambda positions: _holdings_news_index(positions, _load_market_intelligence()),
    hot_news=lambda date=None, report_file=None: opportunity_repo.latest_hot_news(
        date, limit=10, report_file=report_file, latest_run_only=True),
    market_pulse=lambda: MARKET_PULSE_SERVICE.payload(),
)


def command_center_overview(date=None, quotes_only=False):
    """Whole-screen payload for the 风险·机遇 大屏(见 CommandCenterService.overview)。

    ``date`` 指定历史日(YYYY-MM-DD),聚合该日全部报告;为空取最近一天。
    """
    report = _command_center_report(date)
    available = _command_center_available_dates()
    return COMMAND_CENTER_SERVICE.overview(
        quotes_only=bool(quotes_only),
        report=report,
        available_dates=available,
    )


def start_command_center_recompute():
    """旧机会挖掘执行器已下线，完整本地盘后快照接通前不可重扫。"""
    return {
        "success": False, "status": "unavailable",
        "reason": "local_post_close_discovery_executor_unavailable",
        "error": "本地盘后全市场执行器尚未接通，无法重新计算机会榜单。",
    }


# 形态指纹是隔日快照；给命中结果叠加自选同款实时报价（东财 ulist.np→腾讯回退），形态页可见当日最新价。
PATTERN_SEARCH_SERVICE.set_quote_provider(WATCHLIST_SERVICE.quotes)
# K线默认是新浪日K（隔日/盘中按天一根）；叠加自选同款实时报价，让当日那根bar与「实时价」徽章跟随盘中最新价。
STOCK_KLINE_SERVICE.set_quote_provider(WATCHLIST_SERVICE.quotes)
# 量化雷达活跃榜的行业列复用 market_intelligence 的新浪行业分类映射(按天后台构建),
# 避免 clist 被掐走本地兜底时行业列全空;服务保持不 import core。
try:
    from webui.services import quant_radar_service as _quant_radar_service

    _quant_radar_service.set_industry_provider(MARKET_INTELLIGENCE_SERVICE.industry_map)
except Exception:  # noqa: BLE001 — 行业列是装饰,注入失败不影响主流程
    pass

tokenizer = None
model = None
predictor = None
loaded_model_descriptor = None

AVAILABLE_MODELS = {
    "kronos-mini": {
        "name": "Kronos-mini",
        "model_id": "northwind9898/Kronos-mini",
        "tokenizer_id": "northwind9898/Kronos-Tokenizer-2k",
        "context_length": 2048,
        "params": "4.1M",
        "description": "Lightweight model, suitable for fast prediction",
        "local_artifacts": {
            "model_id": "NeoQuasar/Kronos-mini",
            "tokenizer_id": "NeoQuasar/Kronos-Tokenizer-2k",
            "model_revision": "f4e68697d9d5aed55cef5c96aabc3376bcad9f81",
            "tokenizer_revision": "26966d0035065a0cae0ebad7af8ece35bc1fb51c",
            "model_path_env": "LUMO_KRONOS_MINI_MODEL_DIR",
            "tokenizer_path_env": "LUMO_KRONOS_MINI_TOKENIZER_DIR",
            "model_tree_sha256": "eb654743c847176651d643be10fee06795123c8f2eac77852e5b78558bdb2a08",
            "tokenizer_tree_sha256": "2cc932c0c789aedd310cfbd3f3ad04b501157895bc7a4220df15118784547419",
        },
    },
    "kronos-small": {
        "name": "Kronos-small",
        "model_id": "northwind9898/Kronos-small",
        "tokenizer_id": "northwind9898/Kronos-Tokenizer-base",
        "context_length": 512,
        "params": "24.7M",
        "description": "Small model, balanced performance and speed",
    },
    "kronos-base": {
        "name": "Kronos-base",
        "model_id": "northwind9898/Kronos-base",
        "tokenizer_id": "northwind9898/Kronos-Tokenizer-base",
        "context_length": 512,
        "params": "102.3M",
        "description": "Base model, provides better prediction quality",
    },
}


# --- Market Data Configuration & Logic ---

# Real Stock Mapping (A-Share Codes)
REAL_CODES_MAP = {
    'ai': ['sz002230', 'sh688256', 'sh601360', 'sz000977', 'sh603019', 'sh601138', 'sh688111', 'sz300418'],
    'robot': ['sz300124', 'sz002747', 'sh603728', 'sh688017', 'sz002050', 'sh601689'],
    'quantum': ['sh688027', 'sz000555', 'sz300520', 'sh600120'],
    'fusion': ['sz000969', 'sh600105', 'sh688122', 'sh600363'],
    'space': ['sh600118', 'sh600879', 'sh601698', 'sh688568']
}

SECTORS = [
    { "id": 0, "key": 'ai', "name": '人工智能', "color": '#ff0055', "angle": 0, "count": 800, "hot": True },
    { "id": 1, "key": 'robot', "name": '人形机器人', "color": '#00ff88', "angle": 1.2, "count": 600, "hot": True },
    { "id": 2, "key": 'quantum', "name": '量子计算', "color": '#00ccff', "angle": 2.4, "count": 500, "hot": False },
    { "id": 3, "key": 'fusion', "name": '可控核聚变', "color": '#ffff00', "angle": 3.6, "count": 400, "hot": True },
    { "id": 4, "key": 'space', "name": '深空探测', "color": '#ff8800', "angle": 4.8, "count": 450, "hot": False },
]
for _sector in SECTORS:
    # The legacy visualization must report the number of actually tracked codes,
    # not the former demo particle counts.
    _sector["count"] = len(REAL_CODES_MAP.get(_sector["key"], []))

# Flatten codes for API fetching
ALL_REAL_CODES = []
for k, v in REAL_CODES_MAP.items():
    ALL_REAL_CODES.extend(v)

REAL_INDEX_CODES = {
    "sh000001": "上证指数",
    "sz399001": "深证成指",
    "sz399006": "创业板指",
    "sh000985": "中证全指",
    "sh000016": "上证50",
    "sh000300": "沪深300",
    "sh000905": "中证500",
}

# Market Global State
market_state = {
    "stocks": [],
    "indices": {},
    "trades": [],
    "news": [],
    "sectors": SECTORS,
    "last_update": time.time(),
    "index_last_update": None,
    "real_data_cache": {} # code -> {price, change, name}
}
market_monitor_thread = None
market_monitor_lock = threading.Lock()

def init_market():
    global_index = 0
    # Clear existing stocks to prevent duplication on re-init
    market_state["stocks"] = []
    market_state["news"] = []
    market_state["trades"] = []
    market_state["sectors"] = SECTORS
    market_state["indices"] = {}
    market_state["index_last_update"] = None

    for sector in SECTORS:
        real_codes = REAL_CODES_MAP.get(sector["key"], [])

        for i, full_code in enumerate(real_codes):
            # Position (Spiral Galaxy Logic)
            arm_offset = sector["angle"]
            distance = random.random() * 40 + 10
            angle = distance * 0.1 + arm_offset
            x = math.cos(angle) * distance + (random.random() - 0.5) * 5
            y = (random.random() - 0.5) * (distance * 0.2)
            z = math.sin(angle) * distance + (random.random() - 0.5) * 5

            stock_code = full_code[2:]
            stock_name = "行情待更新"

            stock = {
                "index": global_index,
                "id": f"{sector['key']}-{i}",
                "sectorId": sector["id"],
                "real_api_code": full_code,
                "name": stock_name,
                "code": stock_code,
                "price": 0.0,
                "change": 0.0,
                "volume": 0,
                "isLimitUp": False,
                "position": [x, y, z],
                "tags": [sector["name"]]
            }
            market_state["stocks"].append(stock)
            global_index += 1

    print(f"Market initialized with {len(market_state['stocks'])} stocks.")


def _online_quote_for_analysis(stock_code):
    """Fetch one review quote through source-gated providers and keep its cutoff.

    A provider may publish the last available quote from an earlier session.
    Preserve that source cutoff for the page; do not relabel fetch time as quote
    time or require the quote date to equal the machine's current date.
    """
    code = re.sub(r"\D", "", str(stock_code or "").strip())
    if len(code) > 6 or not code:
        return None, "股票代码无效，已停止本次研判。"
    code = code.zfill(6)

    from data_store.source_rights_gate import check_source_rights

    allowed_sources = []
    blocked = []
    for source_id in ("eastmoney", "tencent"):
        decision = check_source_rights(
            source_id=source_id,
            dataset="quote",
            purpose="current_review",
            frequency="realtime",
        )
        if decision.allowed:
            allowed_sources.append(source_id)
        else:
            blocked.append(f"{source_id}:{decision.reason_code}")
    if not allowed_sources:
        return None, "在线行情来源未通过数据权限校验：" + ", ".join(blocked)

    try:
        quote_map = WATCHLIST_SERVICE.quotes(
            [code], purpose="current_review", allowed_sources=allowed_sources
        ) or {}
    except Exception as exc:  # noqa: BLE001 — review must fail closed
        logger.warning("在线行情适配器失败 (%s): %s", code, type(exc).__name__)
        return None, f"在线行情请求失败：{str(exc)[:160]}"
    quote = quote_map.get(code) if isinstance(quote_map, dict) else None
    if not isinstance(quote, dict):
        detail = ("；未通过来源门禁：" + ", ".join(blocked)) if blocked else ""
        return None, "在线行情适配器未返回该股票的有效报价" + detail + "。"

    price = _safe_float(quote.get("price"), None)
    if price is None or not math.isfinite(price) or price <= 0:
        return None, "在线行情源未返回有限且大于零的价格，已停止本次研判。"
    source = str(quote.get("source") or "").strip().lower()
    if source not in allowed_sources:
        return None, "在线行情来源与已通过门禁的来源不匹配，已停止本次研判。"

    raw_as_of = (
        quote.get("provider_published_at")
        or quote.get("quote_time")
        or quote.get("quote_at")
        or quote.get("data_as_of")
        or quote.get("quote_date")
    )
    if not raw_as_of:
        return None, "在线行情缺少供应商时点，已停止本次研判。"
    try:
        from zoneinfo import ZoneInfo

        shanghai = ZoneInfo("Asia/Shanghai")
        if isinstance(raw_as_of, datetime.datetime):
            as_of = raw_as_of
        elif isinstance(raw_as_of, datetime.date):
            as_of = raw_as_of
        else:
            stamp = str(raw_as_of).strip()
            try:
                as_of = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                as_of = datetime.date.fromisoformat(stamp[:10])
        now_local = datetime.datetime.now(shanghai)
        if isinstance(as_of, datetime.datetime):
            if as_of.tzinfo is None or as_of.utcoffset() is None:
                as_of = as_of.replace(tzinfo=shanghai)
            else:
                as_of = as_of.astimezone(shanghai)
            if as_of > now_local + datetime.timedelta(minutes=5):
                return None, "在线行情供应商时点晚于当前时间，已停止本次研判。"
            data_as_of = as_of.isoformat(timespec="seconds")
            quote_date = as_of.date().isoformat()
        else:
            if as_of > now_local.date():
                return None, "在线行情日期晚于当前日期，已停止本次研判。"
            data_as_of = as_of.isoformat()
            quote_date = as_of.isoformat()
        stated_date = str(quote.get("quote_date") or "").strip()
        if stated_date and stated_date[:10] != quote_date:
            return None, "在线行情日期与供应商时点不一致，已停止本次研判。"
    except (TypeError, ValueError, OverflowError):
        return None, "在线行情供应商时点格式无效，已停止本次研判。"

    return {
        **quote,
        "code": code,
        "price": price,
        "quote_date": quote_date,
        "data_as_of": data_as_of,
        "source": source,
        "received_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "online_verified": True,
    }, None


def _stock_context_payload(stock_code, stock_name=""):
    """Build the quick-review context from source-gated quotes and local records."""
    codes = normalize_stock_codes([stock_code])
    if not codes:
        return None, "股票代码无效"
    code = codes[0]

    quote, quote_error = _online_quote_for_analysis(code)
    quote_available = isinstance(quote, dict)
    if quote_available:
        quote = {
            **quote,
            "available": True,
            "quote_time": quote.get("data_as_of") or quote.get("quote_time"),
            "fetched_at": quote.get("received_at"),
        }
    else:
        quote = {
            "available": False,
            "price": None,
            "change_pct": None,
            "source": None,
            "quote_time": None,
            "fetched_at": None,
        }

    name = str((quote or {}).get("name") or stock_name or "").strip()
    sector = ""
    boards = []
    sector_status = {"status": "unavailable", "reason": "本地行业映射不可用"}
    try:
        from data_store.sector_map_repo import build_map
        from zoneinfo import ZoneInfo

        sector_as_of = datetime.datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        sector_entries = build_map(
            as_of=sector_as_of,
            purpose="current_review",
        ).get(code, [])
        industries = [value for value, kind in sector_entries if kind == "行业"]
        boards = list(dict.fromkeys(value for value, _kind in sector_entries if value))
        sector = industries[0] if industries else ""
        sector_status = {
            "status": "available" if sector_entries else "no_local_mapping",
            "as_of": sector_as_of,
            "reason": None if sector_entries else "本地映射中没有该股票的行业或概念记录",
        }
    except Exception as exc:  # noqa: BLE001 — context enrichment cannot fail the page
        logger.warning("读取个股本地板块映射失败 (%s): %s", code, type(exc).__name__)
        sector_status["reason"] = f"本地板块映射读取失败：{type(exc).__name__}"

    news = []
    news_status = {"status": "unavailable", "count": 0, "reason": "本地关联资讯库不可用"}
    try:
        from data_store import stock_related_news_repo

        snapshot = stock_related_news_repo.latest_for_code(code) or {}
        for item in (snapshot.get("items") or [])[:6]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            source = str(item.get("source") or "").strip()
            url = str(item.get("url") or "").strip()
            if not title or not source or not url.startswith(("http://", "https://")):
                continue
            excerpt = str(item.get("source_excerpt") or "").strip()
            excerpt_kind = str(item.get("source_excerpt_kind") or "").strip()
            news.append({
                "title": title,
                "platform": source,
                "url": url,
                # Only expose a body excerpt when it came from extracted CNINFO PDF text.
                "summary": excerpt if excerpt_kind == "cninfo_pdf_text" else "",
                "source_excerpt_kind": excerpt_kind or None,
                "published_at": item.get("published_at"),
                "status": "stored_source_link",
            })
        news_status = {
            "status": "available" if news else "no_local_records",
            "count": len(news),
            "fetched_at": snapshot.get("fetched_at"),
            "reason": None if news else "本地关联资讯库当前没有该股票的有效来源记录",
        }
    except Exception as exc:  # noqa: BLE001 — context enrichment cannot fail the page
        logger.warning("读取个股本地关联资讯失败 (%s): %s", code, type(exc).__name__)
        news_status["reason"] = f"本地关联资讯读取失败：{type(exc).__name__}"

    return {
        "success": True,
        "stock": {
            "code": code,
            "name": name,
            "name_source": (quote or {}).get("source") if name and quote_available else ("user_input" if name else None),
            "sector": sector,
            "sector_label": "行业/概念",
            "boards": boards,
            "sector_source": "local_sector_map" if boards else None,
        },
        "quote": quote,
        "news": news,
        "availability": {
            "quote": {"status": "available" if quote_available else "unavailable", "reason": quote_error},
            "sector": sector_status,
            "news": news_status,
        },
    }, None


def _parse_tencent_quote_line(line):
    if '="' not in line:
        return None, None
    parts = line.split('="', 1)
    api_code = parts[0].strip().replace('v_', '')
    fields = parts[1].strip().strip('"').split('~')
    if len(fields) <= 4:
        return api_code, None

    name = fields[1] or api_code
    price = _safe_float(fields[3], None)
    prev_close = _safe_float(fields[4], None)
    change = _safe_float(fields[31], None) if len(fields) > 31 else None
    change_pct = _safe_float(fields[32], None) if len(fields) > 32 else None

    if change_pct is None and price is not None and prev_close:
        change_pct = (price - prev_close) / prev_close * 100
    if change is None and price is not None and prev_close is not None:
        change = price - prev_close

    fetched_at = _format_datetime()
    return api_code, {
        "code": api_code,
        "name": name,
        "price": price,
        "change": change,
        "change_pct": change_pct,
        "available": price is not None,
        "source": "tencent",
        # Tencent gives this response's fetch time here, not a verified exchange
        # quote timestamp. Keep the two concepts separate for callers.
        "fetched_at": fetched_at,
        "quote_time": None,
        "updated_at": fetched_at,
    }


def fetch_real_index_data():
    """Fetch real index quotes. Never derive index values from monitored stocks."""
    try:
        url = f"http://qt.gtimg.cn/q={','.join(REAL_INDEX_CODES.keys())}"
        content = request_text(
            url,
            headers={'User-Agent': 'Mozilla/5.0'},
            timeout=5,
            encoding='gbk',
            errors='ignore',
        )

        indices = {}
        for line in content.strip().split(';'):
            api_code, quote = _parse_tencent_quote_line(line)
            if api_code and quote and quote.get("available"):
                quote["display_name"] = REAL_INDEX_CODES.get(api_code, quote["name"])
                indices[api_code] = quote

        if indices:
            market_state["indices"] = indices
            market_state["index_last_update"] = time.time()
            return True
    except Exception as e:
        print(f"Error fetching real index data: {e}")
    return False


def fetch_real_market_data():
    try:
        url = f"http://qt.gtimg.cn/q={','.join(ALL_REAL_CODES)}"
        content = request_text(
            url,
            headers={'User-Agent': 'Mozilla/5.0'},
            timeout=5,
            encoding='gbk',
        )

        lines = content.strip().split(';')
        for line in lines:
            if '="' in line:
                parts = line.split('="')
                if len(parts) < 2: continue

                api_code = parts[0].strip().replace('v_', '')
                data_str = parts[1].strip('"')
                fields = data_str.split('~')

                if len(fields) > 30:
                    name = fields[1]
                    current_price = float(fields[3])
                    prev_close = float(fields[4])

                    change_pct = 0.0
                    if prev_close > 0:
                        change_pct = (current_price - prev_close) / prev_close * 100

                    volume = float(fields[6]) # Hand/Lot

                    market_state["real_data_cache"][api_code] = {
                        "name": name,
                        "price": current_price,
                        "change": change_pct,
                        "volume": volume
                    }
                    market_state["last_update"] = time.time()

    except Exception as e:
        print(f"Error fetching real data: {e}")

def monitor_loop():
    print("Market data monitor started...")
    while True:
        try:
            # 1. Fetch Real Data
            fetch_real_index_data()
            fetch_real_market_data()

            # 2. Update stocks only from the real quote source.
            for stock in market_state["stocks"]:
                if stock["real_api_code"]:
                    # Update Real Stocks
                    data = market_state["real_data_cache"].get(stock["real_api_code"])
                    if data:
                        stock["name"] = data["name"]
                        stock["price"] = data["price"]
                        stock["change"] = data["change"]
                        stock["volume"] = data["volume"]
                        stock["isLimitUp"] = data["change"] > 9.5

                        # Update tags
                        stock["tags"] = [SECTORS[stock["sectorId"]]["name"]]
                        if data["change"] > 5: stock["tags"].append("Inflow")
            # Trades and market news are omitted here; this service has no verified
            # tick-by-tick source for them.

        except Exception as e:
            print(f"Error in monitor loop: {e}")

        time.sleep(2.0)


def start_market_monitor():
    """Initialize market state and start the monitor thread once."""
    global market_monitor_thread
    with market_monitor_lock:
        if market_monitor_thread and market_monitor_thread.is_alive():
            return market_monitor_thread

        print("Initializing market data...")
        init_market()
        market_monitor_thread = threading.Thread(target=monitor_loop, daemon=True)
        market_monitor_thread.start()
        return market_monitor_thread


stock_push_scheduler_thread = None
stock_push_scheduler_lock = threading.Lock()


def next_stock_push_schedule_at(now=None):
    """Return the next weekday half-hour stock-review slot in server local time."""
    now = now or datetime.datetime.now()
    schedule = ((9, 30), (10, 0), (10, 30), (11, 0),
                (13, 0), (13, 30), (14, 0), (14, 30))
    for day_offset in range(8):
        day = now.date() + datetime.timedelta(days=day_offset)
        if day.weekday() >= 5:
            continue
        for hour, minute in schedule:
            candidate = datetime.datetime.combine(day, datetime.time(hour, minute))
            if candidate > now:
                return candidate
    return None


def _stock_push_scheduler_loop():
    """在 A 股交易时段每半小时研判自选股；不足十只时以全市场初筛补足。"""
    while True:
        try:
            now = datetime.datetime.now()
            if now.weekday() < 5:
                minute = 0 if now.minute < 30 else 30
                in_session = (
                    (now.hour == 9 and minute == 30)
                    or (10 <= now.hour < 11)
                    or (now.hour == 11 and minute == 0)
                    or (now.hour == 13 and minute == 0)
                    or (13 <= now.hour < 15)
                )
                if in_session:
                    slot = now.strftime("%Y-%m-%d") + f" {now.hour:02d}:{minute:02d}"
                    config = STOCK_PUSH_SERVICE.config()
                    if config.get("enabled") and STOCK_PUSH_SERVICE.claim_schedule_slot(slot):
                        result = _scheduled_watchlist_scan()
                        if result.get("success"):
                            logger.info("自选股半小时研判已启动：slot=%s stocks=%s job=%s",
                                        slot, len(result.get("job", {}).get("params", {}).get("stock_codes", [])),
                                        result.get("job", {}).get("id"))
                        else:
                            logger.info("自选股半小时研判跳过：%s", result.get("error"))
        except Exception as exc:  # noqa: BLE001 — 后台扫描失败不影响 Web 服务
            logger.warning("自选股主动研判调度异常: %s", exc)
        time.sleep(20)


def _build_market_sector_triage_plan(market_rows, candidate_codes, *, max_sectors=8, representative_count=4):
    """Group screened shares by reported industry and pick liquid sector proxies.

    Industry/price/turnover/flow values come from the market snapshot. Fund ownership
    and state ownership are deliberately not inferred here because that snapshot does
    not provide verified shareholder classifications.
    """
    candidate_set = {str(code).strip() for code in candidate_codes if str(code).strip()}
    grouped = {}
    for row in market_rows or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get('code') or '').strip()
        industry = str(row.get('industry') or row.get('sector') or '').strip()
        if code not in candidate_set or not industry:
            continue
        grouped.setdefault(industry, []).append(row)

    plans = []
    for industry, rows in grouped.items():
        if len(rows) < representative_count + 1:
            continue
        changes = [_safe_float(row.get('change_pct'), None) for row in rows]
        changes = [value for value in changes if value is not None]
        flows = [_safe_float(row.get('main_net_inflow'), None) for row in rows]
        flows = [value for value in flows if value is not None]
        if not changes:
            continue
        positive_breadth = sum(value > 0 for value in changes) / len(changes) * 100
        avg_change = sum(changes) / len(changes)
        avg_flow = sum(flows) / len(flows) if flows else None

        def numeric(row, key, fallback=-1e30):
            value = _safe_float(row.get(key), None)
            return fallback if value is None else value

        # One liquid/large company, one with strong net inflow, and one with strong
        # price action. They are sector thermometers, not final stock picks.
        selectors = [
            lambda row: (numeric(row, 'market_cap'), numeric(row, 'amount')),
            lambda row: (numeric(row, 'main_net_inflow'), numeric(row, 'amount')),
            lambda row: (numeric(row, 'change_pct'), numeric(row, 'amount')),
            lambda row: (numeric(row, 'amount'), numeric(row, 'market_cap')),
        ]
        representatives = []
        for selector in selectors:
            ranked = sorted(rows, key=selector, reverse=True)
            chosen = next((row for row in ranked if str(row.get('code') or '').strip()
                           and str(row.get('code') or '').strip() not in representatives), None)
            if chosen:
                representatives.append(str(chosen.get('code')).strip())
            if len(representatives) >= representative_count:
                break
        members = [str(row.get('code') or '').strip() for row in rows if str(row.get('code') or '').strip()]
        plans.append({
            'industry': industry,
            'member_codes': members,
            'representative_codes': representatives,
            'candidate_count': len(members),
            'positive_breadth_pct': round(positive_breadth, 1),
            'avg_change_pct': round(avg_change, 3),
            'avg_main_net_inflow': round(avg_flow, 2) if avg_flow is not None else None,
            'source': str(rows[0].get('source') or 'market_snapshot'),
        })
    plans.sort(key=lambda item: (
        item['positive_breadth_pct'], item['avg_change_pct'],
        item['avg_main_net_inflow'] if item['avg_main_net_inflow'] is not None else -1e30,
        item['candidate_count'],
    ), reverse=True)
    return plans[:max(1, int(max_sectors))]


_stock_push_start_lock = threading.Lock()


def start_stock_push_scan(*, manual: bool = True) -> dict:
    """Serialize source screening and job creation within this process."""
    if not _stock_push_start_lock.acquire(blocking=False):
        return {'success': False, 'already_running': True,
                'error': '另一批筛股正在准备，本次任务未启动。'}
    try:
        return _start_stock_push_scan(manual=manual)
    finally:
        _stock_push_start_lock.release()


def _scheduled_watchlist_scan():
    # An intraday timer must never expand into a full-market EOD job.
    with _stock_push_start_lock:
        if any(j.get("type") in {"stock_push_scan", "batch_analysis"}
               and j.get("status") in {"queued", "running"} for j in JOB_SERVICE.list_recent_summaries(50)):
            return {"success": False, "error": "已有研判任务运行中"}
        items = WATCHLIST_SERVICE.list_items()
        from data_store.stock_universe import is_current_stock_universe_member
        names = {i["code"]: i.get("name") or "" for i in items
                 if is_current_stock_universe_member(i.get("code"), i.get("name") or "")}
        if not names:
            return {"success": False, "error": "没有可研判的自选股"}
        params, error = ANALYSIS_JOB_PARSER.batch_params({
            "stock_codes": list(names)[:100], "data_types": ["comprehensive"],
            "filter_strategy": "balanced", "max_concurrent": 2, "skip_scoring": False})
        if error or not params:
            return {"success": False, "error": error or "自选任务参数无效"}
        params.update(stock_names=names, manual_scan=False, scan_scope="submitted_batch",
                      market_expansion_codes=list(names)[100:], update_recommendations=True)
        job = JOB_SERVICE.start("stock_push_scan", params, _run_batch_analysis_job)
        return {"success": True, "job": JOB_SERVICE.get(job["id"])}


def _start_stock_push_scan(*, manual: bool = True) -> dict:
    """Review Shanghai/Shenzhen watchlist first, then screen the full SH/SZ market."""
    active = next((job for job in JOB_SERVICE.list_recent(50)
                   if job.get("type") == "stock_push_scan"
                   and job.get("status") in {"queued", "running"}), None)
    if active:
        active_manual = bool((active.get('params') or {}).get('manual_scan'))
        if manual and not active_manual:
            return {
                "success": False,
                "already_running": True,
                "manual_blocked_by_scheduled": True,
                "job": active,
                "error": f"自选定时研判任务 {active.get('id')} 正在运行；本次手动全市场筛股未启动。",
            }
        if not manual and active_manual:
            return {
                'success': False, 'already_running': True, 'job': active,
                'error': f"手动任务 {active.get('id')} 正在运行；本次定时任务未启动。",
            }
        return {"success": True, "already_running": True, "job": active}

    watchlist = WATCHLIST_SERVICE.list_items()
    from data_store.stock_universe import is_current_stock_universe_member

    def _sh_sz_code(value, name=""):
        code = re.sub(r"\D", "", str(value or ""))
        return code if is_current_stock_universe_member(code, name) else ""

    codes = list(dict.fromkeys(
        _sh_sz_code(item.get("code"), item.get("name")) for item in watchlist
        if _sh_sz_code(item.get("code"), item.get("name"))
    ))
    watchlist_code_count = len(codes)
    supplement_count = 0
    market_screen_codes = []
    market_screen_universe_count = 0
    market_source = "unavailable"
    market_trade_date = ""
    market_sector_plan = []
    market_stock_names = {}
    market_scan = {
        'scope': 'full_market_eod',
        'status': 'unavailable',
        'source_minimum_status': 'not_checked',
        'target_universe_coverage': None,
        'snapshot_use': 'not_available',
        'as_of': None,
        'source': None,
        'source_row_count': 0,
        'main_board_row_count': 0,
        'screened_count': 0,
        'candidate_count': 0,
        'watchlist_count': len(codes),
        'reason_code': 'snapshot_not_checked',
        'reason': '尚未获取到可核验的盘后全市场快照。',
    }
    # Full-market recommendation scans are PIT EOD only. A failed historical
    # request must not fall through to an intraday dashboard or live quote.
    try:
        from webui.services import stock_screener_service
        from data_store.official_calendar import latest_completed_session
        from zoneinfo import ZoneInfo

        completed_session = latest_completed_session(datetime.datetime.now(ZoneInfo('Asia/Shanghai')))
        if not completed_session:
            market_scan.update({
                'reason_code': 'official_calendar_unavailable',
                'reason': '本地官方交易日历没有可确认的最近已完成交易日。',
            })
        else:
            market_trade_date = completed_session
            market_scan['as_of'] = completed_session
            from data_store.local_market_scan import read_local_market_scan_snapshot
            requested_cutoff = datetime.datetime.now(datetime.timezone.utc).isoformat()
            cloud = read_local_market_scan_snapshot(completed_session, requested_cutoff)
            market_scan['observation_cutoff_at'] = cloud.get('observation_cutoff_at') or requested_cutoff
            market_scan['local_snapshot_id'] = cloud.get('snapshot_id')
            market_scan['local_roster_snapshot_id'] = cloud.get('roster_snapshot_id')
            market_scan['local_identity_snapshot_id'] = cloud.get('identity_snapshot_id')
            # Bind the independent EOD evidence separately from the roster master.
            from data_store.frozen_review_identity import read_frozen_review_identity
            evidence = read_frozen_review_identity(completed_session, market_scan['observation_cutoff_at'])
            market_scan['review_identity_snapshot_id'] = (
                evidence.get('snapshot_id') if evidence.get('status') == 'ready'
                and evidence.get('snapshot_status') == 'ready' else None)
            market_scan['quote_snapshot_status'] = cloud.get('quote_status')
            roster_state = cloud.get('universe_coverage') or {}
            market_scan['local_roster_status'] = roster_state.get('status')
            market_scan['local_roster_reason'] = roster_state.get('reason_code')
            raw_rows = [row for row in (cloud.get('stocks') or []) if isinstance(row, dict)]
            market_source = str(cloud.get('source') or '')
            market_scan['source'] = market_source or None
            market_scan['source_row_count'] = len(raw_rows)
            row_validation = cloud.get('row_validation') if isinstance(cloud.get('row_validation'), dict) else {}
            market_scan['row_validation'] = row_validation
            observed_dates = {
                _normalize_market_cloud_trade_date(row.get('trade_date'))
                for row in raw_rows
            }
            source_error = str(cloud.get('error') or '').strip()
            if not raw_rows:
                market_scan.update({
                    'reason_code': source_error or 'market_source_returned_no_rows',
                    'reason': (f'{completed_session} 的本地冻结行情不可用，原因 {source_error or "无记录"}；'
                               f'独立名单状态 {roster_state.get("status") or "未知"}，'
                               f'原因 {roster_state.get("reason_code") or "未核验"}。'),
                })
            elif observed_dates != {re.sub(r'\D', '', completed_session)}:
                market_scan.update({
                    'status': 'incomplete',
                    'reason_code': 'market_snapshot_date_mismatch',
                    'reason': '行情源返回日期与本地官方日历确认的盘后日期不一致。',
                })
            else:
                # 3,000 rows are only the provider's minimum response floor.
                # Full-market status additionally requires an independently
                # verifiable target-date main-board non-ST roster.
                from webui.services.market_intelligence import MARKET_CLOUD_MINIMUM_ROWS

                if int(row_validation.get('unique_rows') or 0) < min(6000, MARKET_CLOUD_MINIMUM_ROWS):
                    market_scan.update({
                        'status': 'incomplete',
                        'source_minimum_status': 'below_minimum',
                        'reason_code': 'market_snapshot_coverage_below_threshold',
                        'snapshot_use': 'unavailable',
                        'reason': f'盘后快照唯一记录不足 {MARKET_CLOUD_MINIMUM_ROWS} 条最低门槛。',
                    })
                else:
                    market_scan['source_minimum_status'] = 'met'
                    market_scan['snapshot_use'] = 'research_sample_only'
                    sh_sz_rows = [row for row in raw_rows
                                  if _sh_sz_code(row.get('code'), row.get('name'))]
                    coverage = _verify_market_snapshot_target_universe(
                        raw_rows, cloud.get('universe_coverage'), completed_session,
                    )
                    market_scan['target_universe_coverage'] = coverage
                    market_stock_names = {
                        _sh_sz_code(row.get('code'), row.get('name')):
                            str(row.get('name') or row.get('stock_name') or '').strip()
                        for row in sh_sz_rows
                        if _sh_sz_code(row.get('code'), row.get('name'))
                        and str(row.get('name') or row.get('stock_name') or '').strip()
                    }
                    screened = stock_screener_service.screen(
                        {"market": {"boards": ["main"],
                                    "exclude_st": True, "exclude_limit_up": True},
                         "sort": "change_pct", "limit": 0},
                        market_rows_fn=lambda: sh_sz_rows,
                        flow_window_fn=lambda _days: [], radar_rows_fn=lambda: [],
                    )
                    market_screen_universe_count = int(
                        screened['base_count'] if screened.get('base_count') is not None else len(sh_sz_rows)
                    )
                    screened_rows = list(screened.get("stocks") or [])
                    research_screen_codes = list(dict.fromkeys(
                        _sh_sz_code(item.get("code"), item.get("name")) for item in screened_rows
                        if _sh_sz_code(item.get("code"), item.get("name"))
                    ))
                    market_scan.update({
                        'main_board_row_count': len(sh_sz_rows),
                        'screened_count': market_screen_universe_count,
                        'research_candidate_count': len(research_screen_codes),
                    })
                    if coverage.get('status') == 'complete':
                        market_scan.update({
                            'status': 'complete',
                            'snapshot_use': 'verified_target_universe',
                            'reason_code': None,
                            'reason': None,
                            'candidate_count': len(research_screen_codes),
                        })
                        market_screen_codes = research_screen_codes
                        # Sector/flow evidence has a separate contract; raw quotes do not certify it.
                        market_sector_plan = []
                        existing = set(codes)
                        for candidate_code in market_screen_codes:
                            if len(codes) >= 10:
                                break
                            if candidate_code not in existing:
                                codes.append(candidate_code)
                                existing.add(candidate_code)
                                supplement_count += 1
                        for sector in market_sector_plan:
                            for candidate_code in sector['representative_codes']:
                                if candidate_code not in existing:
                                    codes.append(candidate_code)
                                    existing.add(candidate_code)
                    else:
                        coverage_explanation = {
                            'not_connected': '目标日全市场证券身份名单来源尚未接入',
                            'not_collected': '目标日全市场证券身份名单尚未采集',
                            'source_incomplete': '证券身份名单来源或点时状态不完整',
                            'source_error': '证券身份名单来源请求失败',
                            'incomplete': (
                                f"目标日名单与行情快照不一致（缺 {coverage.get('missing_n')} 只，"
                                f"快照外 {coverage.get('unexpected_n')} 只）"
                            ),
                            'unverified': '目标日全市场证券身份名单未核验',
                        }.get(coverage.get('status'), '目标日全市场证券身份名单未核验')
                        market_scan.update({
                            'status': 'coverage_unverified',
                            'reason_code': coverage.get('reason_code') or 'target_universe_coverage_unverified',
                            'reason': (
                                f'盘后快照达到行情源最低门槛（{len(raw_rows)} 条），但目标日沪深主板非 ST 名单'
                                f'未能独立核验：{coverage_explanation}；仅作为快照样本研究，'
                                '不扩展或覆盖正式推荐快照。'
                            ),
                            'candidate_count': 0,
                        })
    except Exception as exc:  # noqa: BLE001 — retain watchlist candidates if market source fails
        logger.warning("全市场候选初筛失败，继续研判自选股: %s", exc)
        market_scan.update({
            'status': 'unavailable',
            'reason_code': type(exc).__name__,
            'reason': f'盘后全市场筛选异常：{type(exc).__name__}。',
        })
    market_scan['watchlist_count'] = watchlist_code_count
    if not codes:
        if market_scan.get('status') == 'complete' and not market_screen_codes:
            params = {
                'manual_scan': bool(manual), 'scan_scope': 'full_market',
                'market_scan': market_scan, 'market_screen_codes': [],
                'stock_codes': [], 'market_expansion_codes': [],
            }
            job = JOB_SERVICE.start('stock_push_scan', params, _run_empty_market_scan_job)
            return {'success': True, 'already_running': False, 'job': JOB_SERVICE.get(job['id'])}
        return {
            "success": False,
            "error": "自选名单为空，且没有可用的完整盘后全市场快照；全市场筛选未完成。",
            "market_scan": market_scan,
        }

    from webui.services.stock_scan_candidates import split_scan_candidates

    initial_codes, expansion_codes = split_scan_candidates(
        codes, market_screen_codes, initial_limit=100,
    )

    params, error = ANALYSIS_JOB_PARSER.batch_params({
        "stock_codes": initial_codes,
        # comprehensive already contains sentiment_data; requesting a second
        # sentiment pass repeats the same network adapters and slows the job.
        "data_types": ["comprehensive"],
        "filter_strategy": "balanced",
        "max_concurrent": 5,
        "skip_scoring": False,
    })
    if not params or error:
        return {"success": False, "error": error or "无法生成研判任务参数。"}
    params["update_recommendations"] = True
    params["manual_scan"] = bool(manual)
    params["candidate_supplement_count"] = supplement_count
    params["market_expansion_codes"] = expansion_codes
    # Preserve the complete initial watchlist/selected-candidate cohort even
    # when the first execution batch is capped at 100.
    requested_tail = codes[len(initial_codes):]
    params["candidate_requested_codes_normalized"] = list(dict.fromkeys([
        *(params.get("candidate_requested_codes_normalized") or []), *requested_tail,
    ]))
    params["candidate_requested_codes_raw"] = list(dict.fromkeys([
        *(params.get("candidate_requested_codes_raw") or []), *requested_tail,
    ]))
    params["stock_names"] = {
        **{
            re.sub(r"\D", "", str(item.get("code") or "")): str(item.get("name") or item.get("stock_name") or "").strip()
            for item in watchlist
            if re.sub(r"\D", "", str(item.get("code") or ""))
            and str(item.get("name") or item.get("stock_name") or "").strip()
        },
        **market_stock_names,
    }
    params["market_screen_count"] = market_screen_universe_count
    params["market_candidate_count"] = len(market_screen_codes)
    params["market_screen_codes"] = market_screen_codes
    params["market_research_candidate_count"] = int(market_scan.get('research_candidate_count') or 0)
    params["market_sector_plan"] = market_sector_plan
    params["market_source"] = market_source
    params["market_trade_date"] = market_trade_date
    params["scan_scope"] = "full_market" if market_scan.get('status') == 'complete' else "submitted_batch"
    params["market_scan"] = market_scan
    job = JOB_SERVICE.start("stock_push_scan", params, _run_batch_analysis_job)
    return {"success": True, "already_running": False, "job": JOB_SERVICE.get(job["id"])}


def _run_empty_market_scan_job(job_id, params):
    """Finish a verified screen with no candidates without starting a scoring batch."""
    from webui.services.market_scan_accounting import (
        account_market_review, candidate_manifest_status, market_input_coverage, may_publish_market_scan,
    )

    scan = dict(params.get('market_scan') or {})
    accounting = account_market_review([], params.get('market_screen_codes') or [], [], [])
    inputs = market_input_coverage([], {'stocks': {}})
    if not (scan.get('status') == 'complete' and scan.get('candidate_count') == 0
            and scan.get('local_snapshot_id') and scan.get('local_roster_snapshot_id')
            and scan.get('local_identity_snapshot_id') and scan.get('observation_cutoff_at')
            and params.get('market_screen_codes') == []
            and may_publish_market_scan(scan, accounting, candidate_codes=params.get('market_screen_codes'),
                                       input_coverage=inputs)):
        _update_job(job_id, status='failed', error='空候选批次缺少完整初筛证据。',
                    finished_at=datetime.datetime.now().isoformat())
        return
    try:
        pushed = STOCK_PUSH_SERVICE.promote_assessed(
            [], batch_id=str(job_id), force=bool(params.get('manual_scan')),
            scanned_count=0, replace_snapshot=True, scan_scope='full_market', review_mode='batch',
        )
        scan.update(phase='finished', processed_stock_count=0, review_accounting=accounting,
                    candidate_input_coverage=inputs, review_status='complete',
                    recommendation_snapshot_replaced=bool(pushed.get('enabled')))
        _update_job(job_id, status='finished', finished_at=datetime.datetime.now().isoformat(),
                    progress={'kind': 'stock_push_scan', **scan},
                    result={'market_scan': scan, 'rows': 0, 'stocks': [], 'passed_count': 0})
    except Exception as exc:
        _update_job(job_id, status='failed', error=str(exc),
                    finished_at=datetime.datetime.now().isoformat(),
                    progress={'kind': 'stock_push_scan', **scan, 'phase': 'failed'})


def start_existing_page_candidate_refresh() -> dict:
    """Re-review only the currently displayed candidates; never screen the market."""
    active = next((job for job in JOB_SERVICE.list_recent(50)
                   if job.get("type") == "stock_push_scan"
                   and job.get("status") in {"queued", "running"}), None)
    if active:
        return {"success": True, "already_running": True, "job": active}

    snapshot = STOCK_PUSH_SERVICE.snapshot()
    visible = (snapshot.get("items") or []) + (snapshot.get("fallback_items") or [])
    rows_by_code = {}
    for item in visible:
        if not isinstance(item, dict):
            continue
        code = re.sub(r"\D", "", str(item.get("code") or ""))
        if len(code) == 6:
            rows_by_code.setdefault(code, item)
    codes = list(rows_by_code)
    if not codes:
        return {"success": False, "error": "当前页面没有可复核的候选股票。"}

    prior = next((job for job in JOB_SERVICE.list_recent(50)
                  if job.get("type") == "stock_push_scan"
                  and (job.get("params") or {}).get("scan_scope") == "existing_page_candidates"
                  and (job.get("params") or {}).get("market_trade_date")), None)
    trade_day = str((prior.get("params") or {}).get("market_trade_date") or "").strip() if prior else ""
    if not trade_day:
        return {"success": False, "error": "页面候选缺少已核验的行情日期，拒绝猜测日期后启动复核。"}

    params, error = ANALYSIS_JOB_PARSER.batch_params({
        "stock_codes": codes[:10],
        # comprehensive already contains sentiment_data; keep one acquisition.
        "data_types": ["comprehensive"],
        "filter_strategy": "balanced",
        "max_concurrent": 5,
        "skip_scoring": False,
    })
    if not params or error:
        return {"success": False, "error": error or "无法生成页面候选复核参数。"}
    params.update({
        "update_recommendations": True,
        "manual_scan": True,
        "market_expansion_codes": codes[1:],
        "scan_scope": "existing_page_candidates",
        "market_source": "existing_page_candidates",
        "market_trade_date": trade_day,
        "market_screen_count": len(codes),
        "market_candidate_count": len(codes),
        "candidate_supplement_count": 0,
        "market_sector_plan": [],
        "stock_names": {
            code: str(item.get("name") or item.get("stock_name") or "").strip()
            for code, item in rows_by_code.items()
        },
    })
    job = JOB_SERVICE.start("stock_push_scan", params, _run_batch_analysis_job)
    return {"success": True, "already_running": False, "scope": "existing_page_candidates",
            "candidate_count": len(codes), "job": JOB_SERVICE.get(job["id"])}


def start_stock_push_scheduler():
    """启动唯一的半小时自选股主动研判线程。"""
    global stock_push_scheduler_thread
    with stock_push_scheduler_lock:
        if stock_push_scheduler_thread and stock_push_scheduler_thread.is_alive():
            return stock_push_scheduler_thread
        stock_push_scheduler_thread = threading.Thread(
            target=_stock_push_scheduler_loop, name="stock-push-scheduler", daemon=True
        )
        stock_push_scheduler_thread.start()
        return stock_push_scheduler_thread


def load_data_files():
    """Scan data directory and return available data files"""
    data_dir = user_root() / 'data'
    data_files = []

    if data_dir.exists():
        for path in data_dir.iterdir():
            if path.suffix.lower() in ('.csv', '.feather'):
                file_size = path.stat().st_size
                data_files.append({
                    'name': path.name,
                    'path': str(path),
                    'size': f"{file_size / 1024:.1f} KB" if file_size < 1024 * 1024 else f"{file_size / (1024 * 1024):.1f} MB"
                })

    return data_files


def load_data_file(file_path):
    """Load data file"""
    try:
        if file_path.endswith('.csv'):
            df = pd.read_csv(file_path)
        elif file_path.endswith('.feather'):
            df = pd.read_feather(file_path)
        else:
            return None, "Unsupported file format"

        # Check required columns
        required_cols = ['open', 'high', 'low', 'close']
        if not all(col in df.columns for col in required_cols):
            return None, f"Missing required columns: {required_cols}"

        # Process timestamp column
        if 'timestamps' in df.columns:
            df['timestamps'] = pd.to_datetime(df['timestamps'])
        elif 'timestamp' in df.columns:
            df['timestamps'] = pd.to_datetime(df['timestamp'])
        elif 'date' in df.columns:
            # If column name is 'date', rename it to 'timestamps'
            df['timestamps'] = pd.to_datetime(df['date'])
        else:
            # If no timestamp column exists, create one
            df['timestamps'] = pd.date_range(start='2024-01-01', periods=len(df), freq='1H')

        # Ensure numeric columns are numeric type
        for col in ['open', 'high', 'low', 'close']:
            df[col] = pd.to_numeric(df[col], errors='coerce')

        # Process volume column (optional)
        if 'volume' in df.columns:
            df['volume'] = pd.to_numeric(df['volume'], errors='coerce')

        # Process amount column (optional, but not used for prediction)
        if 'amount' in df.columns:
            df['amount'] = pd.to_numeric(df['amount'], errors='coerce')

        # Remove rows containing NaN values
        df = df.dropna()

        return df, None

    except Exception as e:
        return None, f"Failed to load file: {str(e)}"


def save_prediction_results(file_path, prediction_type, prediction_results, actual_data, input_data, prediction_params):
    """Save prediction results to file"""
    try:
        # Runtime prediction output must stay outside packaged read-only resources.
        results_dir = user_root() / 'prediction_results'
        results_dir.mkdir(parents=True, exist_ok=True)

        # Generate filename
        timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f'prediction_{timestamp}.json'
        filepath = results_dir / filename

        # Prepare data for saving
        save_data = {
            'timestamp': datetime.datetime.now().isoformat(),
            'file_path': file_path,
            'prediction_type': prediction_type,
            'prediction_params': prediction_params,
            'input_data_summary': {
                'rows': len(input_data),
                'columns': list(input_data.columns),
                'price_range': {
                    'open': {'min': float(input_data['open'].min()), 'max': float(input_data['open'].max())},
                    'high': {'min': float(input_data['high'].min()), 'max': float(input_data['high'].max())},
                    'low': {'min': float(input_data['low'].min()), 'max': float(input_data['low'].max())},
                    'close': {'min': float(input_data['close'].min()), 'max': float(input_data['close'].max())}
                },
                'last_values': {
                    'open': float(input_data['open'].iloc[-1]),
                    'high': float(input_data['high'].iloc[-1]),
                    'low': float(input_data['low'].iloc[-1]),
                    'close': float(input_data['close'].iloc[-1])
                }
            },
            'prediction_results': prediction_results,
            'actual_data': actual_data,
            'analysis': {}
        }

        # If actual data exists, perform comparison analysis
        if actual_data and len(actual_data) > 0:
            # Calculate continuity analysis
            if len(prediction_results) > 0 and len(actual_data) > 0:
                last_pred = prediction_results[0]  # First prediction point
            first_actual = actual_data[0]  # First actual point

            save_data['analysis']['continuity'] = {
                'last_prediction': {
                    'open': last_pred['open'],
                    'high': last_pred['high'],
                    'low': last_pred['low'],
                    'close': last_pred['close']
                },
                'first_actual': {
                    'open': first_actual['open'],
                    'high': first_actual['high'],
                    'low': first_actual['low'],
                    'close': first_actual['close']
                },
                'gaps': {
                    'open_gap': abs(last_pred['open'] - first_actual['open']),
                    'high_gap': abs(last_pred['high'] - first_actual['high']),
                    'low_gap': abs(last_pred['low'] - first_actual['low']),
                    'close_gap': abs(last_pred['close'] - first_actual['close'])
                },
                'gap_percentages': {
                    'open_gap_pct': (abs(last_pred['open'] - first_actual['open']) / first_actual['open']) * 100,
                    'high_gap_pct': (abs(last_pred['high'] - first_actual['high']) / first_actual['high']) * 100,
                    'low_gap_pct': (abs(last_pred['low'] - first_actual['low']) / first_actual['low']) * 100,
                    'close_gap_pct': (abs(last_pred['close'] - first_actual['close']) / first_actual['close']) * 100
                }
            }

        # Save to file
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(save_data, f, indent=2, ensure_ascii=False)

        print(f"Prediction results saved to: {filepath}")
        return str(filepath)

    except Exception as e:
        print(f"Failed to save prediction results: {e}")
        return None


def create_prediction_chart(df, pred_df, lookback, pred_len, actual_df=None, historical_start_idx=0):
    """Create prediction chart"""
    # Use specified historical data start position, not always from the beginning of df
    if historical_start_idx + lookback + pred_len <= len(df):
        # Display lookback historical points + pred_len prediction points starting from specified position
        historical_df = df.iloc[historical_start_idx:historical_start_idx + lookback]
        prediction_range = range(historical_start_idx + lookback, historical_start_idx + lookback + pred_len)
    else:
        # If data is insufficient, adjust to maximum available range
        available_lookback = min(lookback, len(df) - historical_start_idx)
        available_pred_len = min(pred_len, max(0, len(df) - historical_start_idx - available_lookback))
        historical_df = df.iloc[historical_start_idx:historical_start_idx + available_lookback]
        prediction_range = range(historical_start_idx + available_lookback,
                                 historical_start_idx + available_lookback + available_pred_len)

    # Create chart
    fig = go.Figure()

    # Add historical data (candlestick chart)
    fig.add_trace(go.Candlestick(
        x=historical_df['timestamps'] if 'timestamps' in historical_df.columns else historical_df.index,
        open=historical_df['open'],
        high=historical_df['high'],
        low=historical_df['low'],
        close=historical_df['close'],
        name='历史数据 (400个数据点)',
        increasing_line_color='#26A69A',
        decreasing_line_color='#EF5350'
    ))

    # Add prediction data (candlestick chart)
    if pred_df is not None and len(pred_df) > 0:
        # Calculate prediction data timestamps - ensure continuity with historical data
        if 'timestamps' in df.columns and len(historical_df) > 0:
            # Start from the last timestamp of historical data, create prediction timestamps with the same time interval
            last_timestamp = historical_df['timestamps'].iloc[-1]
            time_diff = df['timestamps'].iloc[1] - df['timestamps'].iloc[0] if len(df) > 1 else pd.Timedelta(hours=1)

            pred_timestamps = pd.date_range(
                start=last_timestamp + time_diff,
                periods=len(pred_df),
                freq=time_diff
            )
        else:
            # If no timestamps, use index
            pred_timestamps = range(len(historical_df), len(historical_df) + len(pred_df))

        fig.add_trace(go.Candlestick(
            x=pred_timestamps,
            open=pred_df['open'],
            high=pred_df['high'],
            low=pred_df['low'],
            close=pred_df['close'],
            name='预测数据 (120个数据点)',
            increasing_line_color='#66BB6A',
            decreasing_line_color='#FF7043'
        ))

    # Add actual data for comparison (if exists)
    if actual_df is not None and len(actual_df) > 0:
        # Actual data should be in the same time period as prediction data
        if 'timestamps' in df.columns:
            # Actual data should use the same timestamps as prediction data to ensure time alignment
            if 'pred_timestamps' in locals():
                actual_timestamps = pred_timestamps
            else:
                # If no prediction timestamps, calculate from the last timestamp of historical data
                if len(historical_df) > 0:
                    last_timestamp = historical_df['timestamps'].iloc[-1]
                    time_diff = df['timestamps'].iloc[1] - df['timestamps'].iloc[0] if len(df) > 1 else pd.Timedelta(
                        hours=1)
                    actual_timestamps = pd.date_range(
                        start=last_timestamp + time_diff,
                        periods=len(actual_df),
                        freq=time_diff
                    )
                else:
                    actual_timestamps = range(len(historical_df), len(historical_df) + len(actual_df))
        else:
            actual_timestamps = range(len(historical_df), len(historical_df) + len(actual_df))

        fig.add_trace(go.Candlestick(
            x=actual_timestamps,
            open=actual_df['open'],
            high=actual_df['high'],
            low=actual_df['low'],
            close=actual_df['close'],
            name='实际数据 (120个数据点)',
            increasing_line_color='#FF9800',
            decreasing_line_color='#F44336'
        ))

    # Update layout
    fig.update_layout(
        title='Kronos金融预测结果 - 400个历史数据点 + 120个预测数据点 vs 120个实际数据点',
        xaxis_title='时间',
        yaxis_title='价格',
        template='plotly_white',
        height=600,
        showlegend=True
    )

    # Ensure x-axis time continuity
    if 'timestamps' in historical_df.columns:
        # Get all timestamps and sort them
        all_timestamps = []
        if len(historical_df) > 0:
            all_timestamps.extend(historical_df['timestamps'])
        if 'pred_timestamps' in locals():
            all_timestamps.extend(pred_timestamps)
        if 'actual_timestamps' in locals():
            all_timestamps.extend(actual_timestamps)

        if all_timestamps:
            all_timestamps = sorted(all_timestamps)
            fig.update_xaxes(
                range=[all_timestamps[0], all_timestamps[-1]],
                rangeslider_visible=False,
                type='date'
            )

    return json.dumps(fig, cls=plotly.utils.PlotlyJSONEncoder)


def _safe_int(value, default, minimum=None, maximum=None):
    """Parse an integer with optional bounds."""
    return safe_int(value, default, minimum=minimum, maximum=maximum)


def _safe_float(value, default=0.0):
    try:
        if value in (None, '', '—', 'N/A'):
            return default
        result = float(value)
        return result if __import__('math').isfinite(result) else default
    except (TypeError, ValueError):
        return default


def _format_datetime(value=None):
    """Format timestamps without inventing a time for unparseable values."""
    if value is None:
        return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.strftime('%Y-%m-%d %H:%M:%S') if isinstance(value, datetime.datetime) else value.isoformat()
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return datetime.datetime.fromtimestamp(float(value)).strftime('%Y-%m-%d %H:%M:%S')
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(text.replace('Z', '+00:00'))
        return parsed.astimezone().strftime('%Y-%m-%d %H:%M:%S') if parsed.tzinfo else parsed.strftime('%Y-%m-%d %H:%M:%S')
    except ValueError:
        return text


def _report_url(path):
    """Build a route URL only for files inside a configured report directory."""
    if not path:
        return None
    try:
        target = Path(path).resolve()
        for key, directory in REPORT_DIRS.items():
            root = Path(directory).resolve()
            try:
                relative = target.relative_to(root)
            except (OSError, ValueError):
                continue
            if relative.parts and all(part not in {'', '.', '..'} for part in relative.parts):
                return '/analysis-reports/' + urllib.parse.quote(f'{key}/{relative.as_posix()}', safe='/')
    except (OSError, TypeError, ValueError):
        return None
    return None


def _latest_files(directory, pattern, limit=10):
    try:
        root = Path(directory)
        if not root.is_dir():
            return []
        files = [path for path in root.glob(pattern) if path.is_file()]
        files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        return files[:max(0, int(limit))]
    except (OSError, TypeError, ValueError):
        return []


def _load_market_intelligence(force_refresh=False):
    return MARKET_INTELLIGENCE_SERVICE.load(force_refresh=bool(force_refresh))


def _real_sector_rows(intelligence):
    """Expose only supplier-returned sector rows; do not synthesize missing sectors."""
    boards = ((intelligence or {}).get('eastmoney') or {}).get('industry_boards') or []
    rows = []
    for board in boards:
        if not isinstance(board, dict) or not board.get('name'):
            continue
        change = _safe_float(board.get('change_pct'), None)
        rows.append({
            'name': board.get('name'),
            'key': board.get('code'),
            'code': board.get('code'),
            'board_code': board.get('code'),
            'avg_change': round(change, 2) if change is not None else None,
            'monitored_count': None,
            'main_net_inflow_text': board.get('main_net_inflow_text'),
            'is_hot': bool(change is not None and change >= 2.0),
            'leader': None,
            'data_source': board.get('source') or 'eastmoney',
            'data_as_of': board.get('data_as_of') or board.get('updated_at'),
        })
    return rows


def _build_market_dashboard(force_market_refresh=False, intelligence_snapshot=None):
    """Build the dashboard from current quote state and live-source intelligence."""
    stocks = market_state.get('stocks', [])
    intelligence = (
        intelligence_snapshot
        if isinstance(intelligence_snapshot, dict)
        else _load_market_intelligence(force_refresh=force_market_refresh)
    )
    index_last_update = market_state.get('index_last_update')
    index_is_fresh = bool(index_last_update and time.time() - index_last_update <= 600)
    raw_indices = market_state.get('indices', {}) if index_is_fresh else {}
    indices = []
    for code, name in REAL_INDEX_CODES.items():
        quote = raw_indices.get(code)
        if isinstance(quote, dict) and quote.get('price') is not None and quote.get('change_pct') is not None:
            indices.append({
                'code': code, 'name': quote.get('display_name') or name,
                'price': _safe_float(quote.get('price'), None),
                'change': _safe_float(quote.get('change'), None),
                'change_pct': _safe_float(quote.get('change_pct'), None),
                'available': True, 'source': quote.get('source') or 'tencent',
                'updated_at': quote.get('updated_at'),
            })
        else:
            indices.append({
                'code': code, 'name': name, 'price': None, 'change': None,
                'change_pct': None, 'available': False, 'source': 'tencent',
                'updated_at': None,
            })
    primary = next((row for row in indices if row['code'] == 'sh000001'), None)
    if not (primary and primary.get('available')):
        try:
            pulse_quotes = _market_pulse_index_quotes(['sh000001']) or {}
            pq = pulse_quotes.get('sh000001') or pulse_quotes.get('000001.SH')
            pq_price = (pq.get('price') if pq.get('price') is not None else pq.get('close')) if isinstance(pq, dict) else None
            pq_chg_pct = (pq.get('change_pct') if pq.get('change_pct') is not None else pq.get('pct_chg')) if isinstance(pq, dict) else None
            if isinstance(pq, dict) and pq_price is not None:
                primary = {
                    'code': 'sh000001',
                    'name': pq.get('name') or '上证指数',
                    'price': _safe_float(pq_price, None),
                    'change': _safe_float(pq.get('change'), None),
                    'change_pct': _safe_float(pq_chg_pct, None),
                    'available': True,
                    'source': pq.get('source') or 'local_index',
                    'updated_at': pq.get('updated_at') or pq.get('date'),
                }
                for idx_i, row in enumerate(indices):
                    if row.get('code') == 'sh000001':
                        indices[idx_i] = primary
                        break
        except Exception:
            pass
    real_stocks = [item for item in stocks if isinstance(item, dict) and item.get('real_api_code')]
    top_movers = sorted(
        real_stocks,
        key=lambda item: _safe_float(item.get('change'), float('-inf')),
        reverse=True,
    )[:8]
    return {
        'index': primary.get('price') if primary else None,
        'index_change': primary.get('change_pct') if primary else None,
        'primary_index': primary,
        'indices': indices,
        'index_available': bool(primary and primary.get('available')),
        'index_last_update': _format_datetime(index_last_update) if index_is_fresh else None,
        'total_particles': len(stocks),
        'monitored_count': len(real_stocks) if index_is_fresh else 0,
        'limit_up_count': sum(bool(item.get('isLimitUp')) for item in real_stocks) if index_is_fresh else 0,
        'last_update': _format_datetime(market_state.get('last_update')),
        'top_movers': [
            {
                'code': item.get('code'), 'name': item.get('name'),
                'price': _safe_float(item.get('price'), None),
                'change': _safe_float(item.get('change'), None),
                'sector': (SECTORS[item.get('sectorId', 0)]['name']
                           if isinstance(item.get('sectorId'), int)
                           and 0 <= item.get('sectorId', -1) < len(SECTORS) else ''),
            }
            for item in top_movers
        ] if index_is_fresh else [],
        'sectors': _real_sector_rows(intelligence),
        'news': market_state.get('news', [])[:8] if index_is_fresh else [],
        'intelligence': intelligence,
        'data_status': 'available' if index_is_fresh else 'stale_or_unavailable',
    }


def _market_cloud_payload(force_refresh=False, limit=5000, trade_date=None):
    """Return market-cloud rows and explicitly identify the quote-date contract.

    A requested historical/EOD date is fail-closed: if it is malformed, empty,
    or the provider returns rows from another date, it never falls through to a
    live dashboard/realtime quote. Calls without a date retain the dashboard's
    existing current-market behavior.
    """
    limit = _safe_int(limit, 5000, minimum=100, maximum=6000) or 5000
    raw_trade_date = str(trade_date or '').strip()
    normalized_trade_date = _normalize_market_cloud_trade_date(raw_trade_date)
    if raw_trade_date and not normalized_trade_date:
        return {
            'generated_at': datetime.datetime.now().isoformat(),
            'source': None,
            'error': 'invalid_trade_date',
            'requested_trade_date': raw_trade_date,
            'trade_date': None,
            'stocks': [],
            'indices': [],
            'primary_index': None,
            'sectors': [],
            'dashboard': None,
        }

    error = None
    try:
        stocks = MARKET_INTELLIGENCE_SERVICE.fetch_market_cloud_stocks(
            limit=limit,
            force_refresh=bool(force_refresh),
            trade_date=normalized_trade_date or None,
        ) or []
    except Exception as exc:  # noqa: BLE001 — expose provider failure to the caller
        stocks = []
        error = f'{type(exc).__name__}: {exc}'

    row_validation = {
        'requested_trade_date': normalized_trade_date or None,
        'received_rows': len(stocks), 'unique_rows': len(stocks),
        'duplicate_rows': 0, 'invalid_rows': 0, 'conflicting_codes': 0,
    }
    observed_dates = set()
    if normalized_trade_date:
        unique_by_code = {}
        conflicts = set()
        for row in stocks:
            if not isinstance(row, dict):
                row_validation['invalid_rows'] += 1
                continue
            row_date = _normalize_market_cloud_trade_date(row.get('trade_date'))
            raw_code = row.get('code') or row.get('ts_code') or row.get('symbol')
            code = re.sub(r'\D', '', str(raw_code or ''))
            if row_date:
                observed_dates.add(row_date)
            if not row_date or row_date != normalized_trade_date or len(code) != 6:
                row_validation['invalid_rows'] += 1
                continue
            existing = unique_by_code.get(code)
            if existing is None:
                unique_by_code[code] = row
                continue
            row_validation['duplicate_rows'] += 1
            comparable_fields = (
                'trade_date', 'open', 'high', 'low', 'price', 'close',
                'change_pct', 'pct_change', 'name', 'stock_name', 'volume',
                'amount', 'turnover_rate', 'market_cap', 'main_net_inflow',
                'main_net_wan', 'industry',
            )
            if any(str(existing.get(key)) != str(row.get(key)) for key in comparable_fields):
                conflicts.add(code)
        row_validation['conflicting_codes'] = len(conflicts)
        row_validation['unique_rows'] = len(unique_by_code)
        if row_validation['invalid_rows'] or conflicts:
            if observed_dates and observed_dates != {normalized_trade_date}:
                error = 'provider_trade_date_mismatch'
            else:
                error = ('eod_rows_invalid_or_missing_date' if row_validation['invalid_rows']
                         else 'eod_duplicate_code_conflict')
            stocks = []
        else:
            stocks = list(unique_by_code.values())
        if not stocks and not error:
            error = 'provider_returned_no_rows'

    universe_coverage = None
    if normalized_trade_date:
        # This optional metadata must come from an explicit source-backed,
        # dated roster provider. Row count/name filtering is never promoted to
        # a full target-universe claim.
        coverage_provider = getattr(
            MARKET_INTELLIGENCE_SERVICE, "market_cloud_universe_coverage", None,
        )
        if not callable(coverage_provider):
            universe_coverage = {
                "status": "not_connected",
                "reason_code": "dated_target_roster_provider_not_connected",
            }
        else:
            try:
                candidate = coverage_provider(normalized_trade_date)
                universe_coverage = candidate if isinstance(candidate, dict) else {
                    "status": "not_collected",
                    "reason_code": "dated_target_roster_not_collected",
                }
            except Exception as exc:  # noqa: BLE001 — unavailable roster remains unverified
                logger.warning("目标日股票池覆盖证据不可用: %s", type(exc).__name__)
                universe_coverage = {
                    "status": "source_error",
                    "reason_code": "dated_target_roster_source_error",
                    "error_type": type(exc).__name__,
                }

    dashboard = None
    if not normalized_trade_date:
        dashboard = _build_market_dashboard(force_market_refresh=force_refresh)
    source = stocks[0].get('source') if stocks and isinstance(stocks[0], dict) else None
    return {
        'generated_at': datetime.datetime.now().isoformat(),
        'source': source or ('market_cloud' if stocks else 'unavailable'),
        'error': error or (None if stocks else 'provider_returned_no_rows'),
        'requested_trade_date': normalized_trade_date,
        'trade_date': (next(iter(observed_dates)) if len(observed_dates) == 1 else normalized_trade_date or None),
        'row_validation': row_validation,
        'universe_coverage': universe_coverage,
        'stocks': stocks,
        'indices': (dashboard or {}).get('indices') or [],
        'primary_index': (dashboard or {}).get('primary_index'),
        'sectors': (dashboard or {}).get('sectors') or [],
        'dashboard': dashboard,
    }


def _load_latest_opportunities():
    """The homepage uses only currently admitted push candidates, never legacy score reports."""
    snapshot = STOCK_PUSH_SERVICE.snapshot()
    items = [
        {**item, 'rank': index + 1, 'score': None, 'rating': None}
        for index, item in enumerate(snapshot.get('items') or [])
        if isinstance(item, dict)
    ]
    enabled = snapshot.get('enabled') is True
    return {
        'latest_report': None,
        'market_env': ('正式推荐扫描已关闭' if not enabled else
                       f'当前通过正式推荐准入 {len(items)} 只' if items else
                       '本轮没有股票通过正式推荐准入'),
        'items': items,
        'canvas': None,
        'hot_sector': None,
        'quant_models': [],
        'stats': {
            'total': len(items), 'strong_count': len(items),
            'average_score': None, 'top_score': None,
        },
    }


def _load_batch_summary():
    """Summarize persisted job state; do not reopen retired score CSVs."""
    jobs = JOB_SERVICE.list_recent_summaries(limit=30)
    analysis_types = {'batch_analysis', 'daily_review_batch', 'stock_push_scan'}
    prediction_types = {'prediction', 'batch_prediction', 'daily_forecast'}

    def compact(job):
        return {
            'file': f"任务 {job.get('id')}",
            'updated_at': _format_datetime(job.get('finished_at') or job.get('started_at') or job.get('created_at')),
            'status': job.get('status'),
            'url': None,
            'top_score': None,
            'rows': None,
        }

    analysis_runs = [compact(job) for job in jobs if job.get('type') in analysis_types][:8]
    prediction_runs = [compact(job) for job in jobs if job.get('type') in prediction_types][:8]
    return {
        'analysis_runs': analysis_runs,
        'detail_runs': [],
        'prediction_runs': prediction_runs,
        'analysis_count': len(analysis_runs),
        'prediction_count': len(prediction_runs),
    }


def _load_report_history(limit=12):
    patterns = [
        ('个股分析报告', 'results', 'lumo_analysis_*.html'),
        ('正式预测结果', 'results', 'daily_forecast_*.json'),
    ]
    reports = []
    for label, root_key, pattern in patterns:
        directory = REPORT_DIRS.get(root_key)
        if directory is None:
            continue
        for path in _latest_files(directory, pattern, limit=limit):
            try:
                reports.append({
                    'type': label, 'file': path.name,
                    'updated_at': _format_datetime(path.stat().st_mtime),
                    'url': _report_url(path),
                    'size_kb': round(path.stat().st_size / 1024, 1),
                })
            except OSError:
                continue
    reports.sort(key=lambda item: item.get('updated_at') or '', reverse=True)
    return reports[:max(0, int(limit))]


def _module_health():
    """Report initialized runtime services, not data completeness or model validity."""
    modules = [
        ('单股研判服务', 'webui.services.stock_suite_service.STOCK_SUITE_SERVICE', STOCK_SUITE_SERVICE is not None,
         '服务对象已加载；每只股票的数据来源与覆盖仍需单独核验。'),
        ('市场指数与板块服务', 'webui.services.market_pulse_service.MARKET_PULSE_SERVICE', MARKET_PULSE_SERVICE is not None,
         '服务对象已加载；指数/板块状态以实际数据时点和降级标记为准。'),
        ('资讯聚合服务', 'webui.services.market_intelligence.MARKET_INTELLIGENCE_SERVICE', MARKET_INTELLIGENCE_SERVICE is not None,
         '服务对象已加载；单条资讯仍按来源、发布时间和核验状态判断。'),
        ('正式推荐准入', 'webui.services.stock_push_service.STOCK_PUSH_SERVICE', STOCK_PUSH_SERVICE.config().get('enabled') is True,
         '准入扫描开关状态；关闭时不生成推荐。'),
        ('Kronos模型', 'model', MODEL_AVAILABLE and predictor is not None,
         '仅表示模型权重已加载，不表示预测已校准。'),
    ]
    return [
        {'name': name, 'module': module, 'scope': scope,
         'status': 'ready' if ready else 'degraded'}
        for name, module, ready, scope in modules
    ]


def _read_local_unlock_supply(code, *, as_of_date=None, observation_cutoff_at=None):
    """Read the exact-date, pre-cutoff EOD unlock schedule without network IO."""
    try:
        from data_store.unlock_schedule_repo import read_unlock_schedule_window

        snapshot = read_unlock_schedule_window(
            code,
            as_of_date=as_of_date,
            observation_cutoff_at=observation_cutoff_at,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("本地解禁快照读取失败 %s: %s", code, exc)
        return {
            "status": "unavailable",
            "label": "本地解禁快照读取失败",
            "reason": "local_snapshot_read_failed",
        }
    if not isinstance(snapshot, dict):
        return {
            "status": "not_connected",
            "label": "本地没有已核验的解禁快照",
            "reason": "local_snapshot_missing",
        }

    completeness = str(snapshot.get("completeness_status") or "unknown")
    as_of = str(snapshot.get("as_of_date") or "未知日期")
    source = str(snapshot.get("source_id") or "来源未知")
    if snapshot.get("status") == "available" and completeness == "verified_upcoming":
        next_date = str(snapshot.get("next_unlock_date") or "日期未提供")
        next_ratio = _safe_float(snapshot.get("next_unlock_ratio"), None)
        max_date = str(snapshot.get("window_max_unlock_date") or "未知")
        max_ratio = _safe_float(snapshot.get("window_max_unlock_ratio"), None)
        ratio_label = (
            f"，最近一笔 {next_ratio:.2f}%" if next_ratio is not None
            else "，最近一笔比例未知"
        )
        max_label = (
            f"；来源全量未来排期最大单笔 {max_ratio:.2f}%（{max_date}）"
            if max_ratio is not None else "；最大单笔比例未知"
        )
        return {
            **snapshot,
            "status": "available",
            "label": (
                f"下一解禁 {next_date}{ratio_label}{max_label}"
                f"（{source}，快照 {as_of}，接收 {snapshot.get('received_at') or '未知'}）"
            ),
            "reason": None,
        }
    if snapshot.get("status") == "available" and completeness == "verified_empty":
        return {
            **snapshot,
            "status": "available",
            "label": (
                f"已核验来源全量未来排期无解禁记录"
                f"（{source}，快照 {as_of}，接收 {snapshot.get('received_at') or '未知'}）"
            ),
            "reason": None,
        }
    return {
        **snapshot,
        "status": "unverified",
        "label": f"解禁风险未知：{snapshot.get('reason') or completeness}（{source}，快照 {as_of}）",
        "reason": snapshot.get("reason") or "unlock_snapshot_not_verified",
    }


def _load_local_pit_bars_for_short_term(stock_code, as_of=None, *, allow_fetch_on_miss=False):
    """Read complete, locally persisted and verified QFQ bars for short-term review.

    Defaults to local-only (`allow_fetch_on_miss=False`) so page rendering never
    blocks on network I/O.  Async review jobs pass `allow_fetch_on_miss=True` so
    non-watchlist stocks (or stale local rows) automatically fetch & persist a
    verified QFQ observation batch + Baostock daily history on demand (~1-2s).
    """
    from data_store.market_data_service import get_daily

    code = str(stock_code or "").strip().split(".")[0].zfill(6)
    if len(code) != 6 or not code.isdigit():
        return [], "unknown", {
            "status": "unavailable", "reason_code": "stock_code_invalid",
            "reason": "股票代码格式无效。",
        }

    cutoff = None
    raw_cutoff = str(as_of or "").strip()
    if raw_cutoff:
        try:
            cutoff = datetime.date.fromisoformat(raw_cutoff[:10]).isoformat()
        except ValueError:
            return [], "unknown", {
                "status": "unavailable", "reason_code": "review_cutoff_invalid",
                "reason": f"研判截止日期格式无效：{raw_cutoff}。",
            }
    try:
        from webui.services.capture_kline_service import _expected_latest_eod_session
        latest_completed_cutoff = _expected_latest_eod_session(
            datetime.datetime.now(datetime.timezone.utc)
        )
    except Exception as exc:  # noqa: BLE001 — return the actual local-read failure
        return [], "unknown", {
            "status": "unavailable", "reason_code": "review_cutoff_unavailable",
            "reason": f"无法核验最近完整交易日：{type(exc).__name__}: {exc}",
        }
    if not latest_completed_cutoff:
        return [], "unknown", {
            "status": "unavailable", "reason_code": "review_cutoff_unavailable",
            "reason": "本地交易日历无法确定最近完整交易日。",
        }
    # A live quote/fundamental row can be dated today before today's EOD bar exists.
    if cutoff is None or cutoff > latest_completed_cutoff:
        cutoff = latest_completed_cutoff

    start = (datetime.date.fromisoformat(cutoff) - datetime.timedelta(days=730)).isoformat()

    def _read_qfq(fetch_flag: bool):
        return get_daily(
            code, start, cutoff,
            purpose="current_review", allow_fetch=fetch_flag,
            as_of=cutoff, required_adjustment_mode="qfq", allow_partial=True,
        )

    def _evaluate(frame_in, meta_in):
        meta = meta_in if isinstance(meta_in, dict) else {}
        contract = meta.get("adjustment_contract")
        contract = contract if isinstance(contract, dict) else {}
        params = contract.get("parameters")
        params = params if isinstance(params, dict) else {}
        src = str(contract.get("source") or meta.get("source") or "").strip()
        anc = str(params.get("adjustment_anchor_date") or "")[:10]
        basis_ref = str(contract.get("basis_reference") or "")
        v_contract = bool(
            src and src.lower() not in {"unknown", "none"}
            and contract.get("adjustment_mode") == "qfq"
            and contract.get("basis_reference_status") == "known"
            and anc and anc <= cutoff
            and basis_ref == f"front_adjusted_as_of_{anc}"
            and params.get("included_completed_session") == anc
            and contract.get("_basis_trust") == "verified_qfq_contract"
        )
        cov_ok = bool(
            meta.get("coverage_status") == "complete"
            and int(meta.get("missing_session_count") or 0) == 0
            and not meta.get("unresolved_ranges")
            and meta.get("data_stale") is not True
        )
        last_d = None
        clean_df = None
        if frame_in is not None and not getattr(frame_in, "empty", True) and "timestamps" in frame_in.columns:
            tmp = frame_in.copy()
            stamps = pd.to_datetime(tmp["timestamps"], errors="coerce")
            tmp = tmp.loc[stamps.notna() & (stamps.dt.strftime("%Y-%m-%d") <= cutoff)].copy()
            tmp["timestamps"] = pd.to_datetime(tmp["timestamps"], errors="coerce")
            tmp = tmp.sort_values("timestamps").drop_duplicates("timestamps", keep="last")
            if not tmp.empty:
                last_d = tmp["timestamps"].iloc[-1].date().isoformat()
                clean_df = tmp
        ready = bool(v_contract and cov_ok and clean_df is not None and last_d == cutoff)
        return ready, clean_df, meta, contract, params, src, anc, basis_ref, v_contract, cov_ok, last_d

    try:
        frame, metadata = _read_qfq(False)
    except Exception as exc:  # noqa: BLE001 — retain source/rights/calendar failure for the page
        if not allow_fetch_on_miss:
            return [], "unknown", {
                "status": "unavailable",
                "reason_code": "local_verified_qfq_read_failed",
                "reason": f"本地前复权行情未通过读取门禁：{type(exc).__name__}: {exc}",
            }
        frame, metadata = None, {}

    ready, clean_df, metadata, contract, parameters, source, anchor, basis_reference, verified_contract, coverage_complete, last_date = _evaluate(frame, metadata)

    if not ready and allow_fetch_on_miss:
        try:
            fetched_frame, fetched_meta = _read_qfq(True)
            ready, clean_df, metadata, contract, parameters, source, anchor, basis_reference, verified_contract, coverage_complete, last_date = _evaluate(fetched_frame, fetched_meta)
            frame = fetched_frame
        except Exception as exc:  # noqa: BLE001
            logger.warning("On-demand QFQ fetch failed for %s: %s", code, exc)
        # Best-effort backfill of market_daily + daily_basic so 5-pillar forecast track also works immediately
        try:
            from data_store.baostock_daily_basic_adapter import sync_baostock_single_stock_history
            sync_baostock_single_stock_history(code, lookback_days=260)
        except Exception as exc:  # noqa: BLE001
            logger.warning("On-demand Baostock history backfill failed for %s: %s", code, exc)

    if not verified_contract:
        return [], source or "unknown", {
            "status": "unavailable",
            "reason_code": "qfq_source_basis_unverified",
            "reason": "本地行情来源、前复权基准或核验合同不完整。",
            "source": source or None,
            "adjustment_mode": contract.get("adjustment_mode"),
            "basis_reference": basis_reference or None,
            "basis_reference_status": contract.get("basis_reference_status"),
            "adjustment_anchor_date": anchor or None,
        }

    if frame is None or getattr(frame, "empty", True):
        return [], source, {
            "status": "unavailable", "reason_code": "qfq_history_empty",
            "reason": "来源合同已核验，但本地前复权日线为空。",
            "source": source, "adjustment_mode": "qfq",
            "basis_reference": basis_reference,
            "basis_reference_status": "known",
            "adjustment_anchor_date": anchor,
        }

    if "timestamps" not in frame.columns:
        return [], source, {
            "status": "unavailable", "reason_code": "qfq_date_field_missing",
            "reason": "本地前复权日线没有交易日期字段。", "source": source,
        }
    if not coverage_complete or last_date != cutoff or clean_df is None:
        return [], source, {
            "status": "unavailable",
            "reason_code": "qfq_history_incomplete_or_stale",
            "reason": (
                f"本地前复权日线覆盖不完整或未到研判截止日：截止 {cutoff}，"
                f"最新 {last_date or '无'}，缺失交易日 {metadata.get('missing_session_count')}。"
            ),
            "source": source, "adjustment_mode": "qfq",
            "basis_reference": basis_reference,
            "basis_reference_status": "known",
            "adjustment_anchor_date": anchor,
            "coverage_status": metadata.get("coverage_status"),
            "missing_session_count": metadata.get("missing_session_count"),
            "data_as_of": last_date,
        }

    records = []
    for row in clean_df.to_dict(orient="records"):
        stamp = row.pop("timestamps", None)
        row["date"] = stamp.date().isoformat() if hasattr(stamp, "date") else str(stamp)[:10]
        records.append(row)
    status = {
        "status": "available", "reason_code": None, "reason": None,
        "source": source, "adjustment_mode": "qfq",
        "basis_reference": basis_reference,
        "basis_reference_status": "known",
        "adjustment_anchor_date": anchor,
        "verification": parameters.get("verification"),
        "verified_contract": True,
        "coverage_status": "complete", "missing_session_count": 0,
        "data_as_of": last_date, "bar_count": len(records),
        "observation_batch_refs": [
            {"code": code, "source": source, "batch_id": str(ref.get("batch_id") or ""),
             "payload_sha256": str(ref.get("payload_sha256") or ""), "received_at": ref.get("received_at")}
            for ref in (contract.get("_observation_batches") or []) if isinstance(ref, dict)
        ],
    }
    return records, source, status


def _stocks_from_result_df(result_df, limit=None, details=None, *, admissions=None,
                           stock_names=None, market_pulse=None, review_mode="unknown",
                           identity_evidence_by_code=None, market_observation_cutoff_at=None,
                           progress_callback=None):
    """附加研判结果；全量处理候选，旧评分和展示上限不截断复核池。"""
    if result_df is None or getattr(result_df, 'empty', True) or '股票代码' not in result_df.columns:
        return [], 0
    passed_count = 0
    stocks = []
    from analysis.review_evidence import build_review_evidence
    details = details if isinstance(details, dict) else {}
    stock_names = stock_names if isinstance(stock_names, dict) else {}
    market_pulse = market_pulse if isinstance(market_pulse, dict) else {}
    identity_evidence_by_code = (
        identity_evidence_by_code if isinstance(identity_evidence_by_code, dict) else {}
    )
    failed_market_data = {
        str(error.get('stock_code') or ''): error['market_data_provenance']
        for error in (details.get('scoring_errors') or [])
        if isinstance(error, dict) and isinstance(error.get('market_data_provenance'), dict)
    }
    review_config = STOCK_PUSH_SERVICE.config()

    def clean_text(value):
        if value is None:
            return None
        text = str(value).strip()
        return None if text.lower() in {'', 'nan', 'none', 'n/a', '-'} else text

    def parse_json_map(value):
        text = clean_text(value)
        if not text:
            return {}
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}

    def parse_json_list(value):
        text = clean_text(value)
        if not text:
            return []
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, list) else []
        except (TypeError, ValueError):
            return []

    def date_quality_warning(value):
        text = clean_text(value)
        if not text:
            return None
        match = re.search(r'(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})', text)
        if not match:
            match = re.fullmatch(r'(\d{4})(\d{2})(\d{2})', text)
        try:
            parsed = datetime.date(*(int(part) for part in match.groups())) if match else None
        except ValueError:
            parsed = None
        if parsed is None:
            return f'日期格式无效：{text}，请核对数据源'
        today = datetime.date.today()
        if parsed.year < 1990 or parsed > today + datetime.timedelta(days=366):
            return f'指标日期异常：{text}，可能是接口日期字段错误；请核实原始数据'
        return None

    def resolve_stock_name(srow, code):
        for key in ('股票名称', '名称', '证券简称', 'stock_name', 'name'):
            candidate = clean_text(srow.get(key))
            if candidate and candidate != code and candidate.lower() not in {'unknown', '未知'}:
                return candidate
        # The batch job already validates names before analysis. Use that same
        # identity map when model result rows omit the display name.
        candidate = clean_text(stock_names.get(code))
        if candidate and candidate != code and candidate.lower() not in {'unknown', '未知'}:
            return candidate
        # 评分异常或原模型筛选失败行经常不带名称。复用现有行情缓存/腾讯兜底
        # 补名称；只读取 quote.name，不把实时价格等字段混入本次评分结果。
        try:
            quote = _latest_stock_quote(code) or {}
            candidate = clean_text(quote.get('name'))
            if candidate and candidate != code and candidate.lower() not in {'unknown', '未知'}:
                return candidate
        except Exception as exc:  # noqa: BLE001
            logger.debug(f'快速研判股票名称补全失败 {code}: {exc}')
        return code

    from data_store.stock_universe import current_stock_universe_rejection
    total_rows = len(result_df)
    for row_number, (_, srow) in enumerate(result_df.iterrows(), start=1):
        code = str(srow.get('股票代码') or '').strip()
        if not code:
            if callable(progress_callback) and (row_number % 5 == 0 or row_number == total_rows):
                try:
                    progress_callback({"phase": "short_term_review", "processed_stock_count": row_number,
                                       "total_stock_count": total_rows, "last_code": "", "last_status": "代码缺失"})
                except Exception as exc:
                    logger.debug("Short-term review progress callback failed: %s", type(exc).__name__)
            continue
        if current_stock_universe_rejection(code):
            if callable(progress_callback) and (row_number % 5 == 0 or row_number == total_rows):
                try:
                    progress_callback({"phase": "short_term_review", "processed_stock_count": row_number,
                                       "total_stock_count": total_rows, "last_code": code, "last_status": "超出当前范围"})
                except Exception as exc:
                    logger.debug("Short-term review progress callback failed: %s", type(exc).__name__)
            continue
        stock_name = resolve_stock_name(srow, code)
        if current_stock_universe_rejection(code, stock_name):
            if callable(progress_callback) and (row_number % 5 == 0 or row_number == total_rows):
                try:
                    progress_callback({"phase": "short_term_review", "processed_stock_count": row_number,
                                       "total_stock_count": total_rows, "last_code": code, "last_status": "名称范围排除"})
                except Exception as exc:
                    logger.debug("Short-term review progress callback failed: %s", type(exc).__name__)
            continue
        rating = srow.get('评级')
        rating = str(rating).strip() if rating is not None else ''
        if rating in ('nan', 'None'):
            rating = ''
        score_detail = (details.get('passed') or {}).get(code)
        if not isinstance(score_detail, dict):
            score_detail = ((details.get('failed') or {}).get(code) or {}).get('full_result') or {}
        evidence = score_detail.get('review_evidence') or build_review_evidence(code, score_detail)
        score_detail_map = score_detail.get('details') if isinstance(score_detail.get('details'), dict) else {}
        sector_detail = score_detail_map.get('sector') if isinstance(score_detail_map.get('sector'), dict) else {}
        sector_name = clean_text(sector_detail.get('sector_name') or sector_detail.get('industry'))
        sector_source = clean_text(sector_detail.get('data_source') or sector_detail.get('source'))
        sector_as_of = clean_text(sector_detail.get('data_as_of') or sector_detail.get('as_of'))
        try:
            sector_day = datetime.date.fromisoformat(sector_as_of[:10])
            sector_clock_valid = sector_day <= datetime.date.today()
        except (TypeError, ValueError):
            sector_clock_valid = False
        sector_error = clean_text(sector_detail.get('error'))
        sector_score = _safe_float((score_detail.get('scores') or {}).get('sector'), None)
        leader = sector_detail.get('leader_stock') if isinstance(sector_detail.get('leader_stock'), dict) else {}
        sentiment_detail = score_detail_map.get('sentiment') if isinstance(score_detail_map.get('sentiment'), dict) else {}
        sentiment_proxy = sentiment_detail.get('sentiment_proxy') or {}
        sentiment_components = sentiment_proxy.get('components') or {}
        guba = sentiment_detail.get('guba_sentiment') or {}
        guba_meta = guba.get('proxy_metadata') or {}
        capital_flow = sentiment_detail.get('capital_flow') or {}
        scored_dragon_tiger = score_detail_map.get('dragon_tiger') if isinstance(score_detail_map.get('dragon_tiger'), dict) else {}
        dragon_tiger = sentiment_detail.get('dragon_tiger') or {}
        if (not dragon_tiger or dragon_tiger.get('data_status') in (None, '', 'unknown', 'not_collected', 'unavailable')) and scored_dragon_tiger:
            dragon_tiger = {
                **dragon_tiger,
                'data_status': scored_dragon_tiger.get('status') or scored_dragon_tiger.get('data_status') or dragon_tiger.get('data_status'),
                'data_source': ' / '.join(scored_dragon_tiger.get('source_ids') or []) or scored_dragon_tiger.get('data_source') or dragon_tiger.get('data_source'),
                'last_date': scored_dragon_tiger.get('last_date') or dragon_tiger.get('last_date'),
                'has_records': bool(scored_dragon_tiger.get('on_list')),
            }
        flow_status = capital_flow.get('data_status') or 'unknown'
        flow_has_snapshot = (
            flow_status in ('available', 'fresh', 'stale')
            or (flow_status == 'unknown' and
                (capital_flow.get('data_source') or capital_flow.get('date') not in (None, '', 'N/A')))
        )
        liquidity_detail = score_detail_map.get('liquidity') if isinstance(score_detail_map.get('liquidity'), dict) else {}
        fundamental_detail = score_detail_map.get('fundamental') if isinstance(score_detail_map.get('fundamental'), dict) else {}
        unlock_provenance = (
            score_detail.get('market_data_provenance')
            if isinstance(score_detail.get('market_data_provenance'), dict) else {}
        )
        unlock_supply = _read_local_unlock_supply(
            code,
            as_of_date=clean_text(srow.get('指标日期')),
            observation_cutoff_at=unlock_provenance.get('observation_cutoff_at'),
        )
        legacy_pe_label = clean_text(srow.get('PE(当前口径)') or srow.get('PE(TTM)'))
        pe_basis = clean_text(srow.get('PE口径')) or '口径未确认'
        sector_context = {
            'available': bool(sector_name and sector_name.lower() not in {'n/a', 'na', 'unknown', '综合', '未知'}
                              and not sector_error and not sector_detail.get('degraded')
                              and sector_detail.get('available') is True
                              and sector_clock_valid
                              and sector_detail.get('data_scope') != 'market'
                              and sector_source not in (None, '', 'default', 'none', 'market_average', 'tushare_moneyflow_mkt_dc')),
            'name': sector_name,
            'score': sector_score,
            'change_pct': _safe_float(sector_detail.get('change_pct'), None),
            'turnover_rate': _safe_float(sector_detail.get('turnover_rate'), None),
            'sentiment': clean_text(sector_detail.get('overall')),
            'source': sector_source,
            'data_as_of': sector_as_of or None,
            'error': sector_error,
            'leader': {
                'name': clean_text(leader.get('name') or leader.get('stock_name')),
                'code': clean_text(leader.get('code') or leader.get('stock_code')),
                'change_pct': _safe_float(leader.get('change_pct'), None),
            },
        }
        raw_processing_status = clean_text(srow.get('研判处理状态') or srow.get('过滤状态') or '状态未知')
        processing_status = raw_processing_status
        score_status_note = ''
        fallback_meta = score_detail.get('quick_review_fallback')
        fallback_detail = (
            fallback_meta.get('detail')
            if isinstance(fallback_meta, dict) and fallback_meta.get('status') == 'unavailable'
            else None
        )
        if fallback_detail:
            score_status_note = _review_data_reason_text(fallback_detail)
        elif raw_processing_status == '最新日线缺失':
            score_status_note = '最新已完成交易日行情缺失；未生成短线研判。'
        elif raw_processing_status == '行情校验未通过':
            score_status_note = '行情范围、新鲜度或读取状态未能确认；请查看本轮处理原因。'
        elif raw_processing_status == '复权口径未确认':
            score_status_note = '前复权来源或基准未通过核验；请查看本轮处理原因。'
        elif raw_processing_status == '评分异常':
            score_status_note = '研判输入或处理异常；请查看本轮处理原因。'

        review_contexts = details.get('review_contexts')
        review_context = review_contexts.get(code) if isinstance(review_contexts, dict) else None

        daily_review = ((details.get('daily_reviews') or {}).get('by_code') or {}).get(code) or {}
        share_snapshot_values = tuple(
            _safe_float(srow.get(key), None)
            for key in ('总股本(股)', '流通股本(股)', '自由流通股本(股)')
        )
        share_snapshot_available = any(value is not None for value in share_snapshot_values)
        share_data_as_of = clean_text(srow.get('股本数据日期'))
        stocks.append({
            'code': code,
            'identity_evidence': identity_evidence_by_code.get(code),
            'market_observation_cutoff_at': market_observation_cutoff_at,
            'candidate_diagnostics': daily_review.get('candidate_diagnostics'),
            'market_data_provenance': failed_market_data.get(code) or score_detail.get('market_data_provenance'),
            'batch_candidate_attempt': daily_review.get('batch_candidate_attempt'),
            'daily_forecast': daily_review.get('daily_forecast'),
            'daily_review_error': details.get('daily_review_error'),
            'name': stock_name,
            'evidence': evidence,
            'source_counts': _review_source_counts(score_detail, evidence),
            'filter_status': str(srow.get('过滤状态') or '已分析'),
            'filter_reason': str(srow.get('未通过原因') or ''),
            'processing_status': processing_status,
            'security_status': {
                'status': str(srow.get('证券交易状态') or 'unknown'),
                'trade_date': clean_text(srow.get('证券状态交易日')),
                'source': clean_text(srow.get('证券状态来源')),
            } if srow.get('证券交易状态') else None,
            'review_context': review_context or {},
            'structure_factors': score_detail_map.get('structure_factors') if isinstance(score_detail_map.get('structure_factors'), dict) else None,
            'structure_factors_meta': score_detail_map.get('structure_factors_meta') if isinstance(score_detail_map.get('structure_factors_meta'), dict) else None,
            'sector_context': sector_context,
            'risk': _safe_float(srow.get('风险分(规则)'), None),
            'risk_band': str(srow.get('风险等级') or '未知'),
            'market_regime': str(srow.get('市场周期') or 'unknown'),
            'market_cycle_detail': str(srow.get('市场周期依据') or ''),
            'coverage': '',
            'sentiment_proxy': {
                'data_status': sentiment_detail.get('data_status') or sentiment_proxy.get('data_status') or 'unavailable',
                'proxy_type': sentiment_proxy.get('proxy_type') or '当前旧版情绪分是启发式代理分，不是校准概率',
                'score_type': sentiment_detail.get('score_type') or 'heuristic_proxy_score_not_probability',
                'validation_status': sentiment_detail.get('score_validation_status') or 'research_only',
                'display_score': _safe_float(sentiment_detail.get('display_score'), None),
                'score_is_fallback': bool(sentiment_detail.get('score_is_fallback')),
                'fallback_note': clean_text(sentiment_detail.get('fallback_note')),
                'components': sentiment_components,
                'discussion': {
                    'data_status': guba_meta.get('data_status') or guba.get('data_status') or 'unavailable',
                    'data_source': clean_text(guba_meta.get('data_source') or guba.get('data_source')),
                    'as_of': clean_text(guba_meta.get('as_of') or guba.get('data_as_of')),
                    'retrieved_at': clean_text(guba_meta.get('retrieved_at') or guba.get('retrieved_at')),
                    'freshness_status': clean_text(guba_meta.get('freshness_status') or guba.get('freshness_status')) or 'unknown',
                    'sample_count': _safe_int(guba_meta.get('sample_count', guba.get('total_posts')), 0),
                    'excluded': bool(guba.get('excluded')),
                    'limitations': clean_text(guba_meta.get('limitations') or guba.get('interpretation')),
                },
                'order_size_flow': {
                    'data_status': capital_flow.get('data_status') or 'unknown',
                    'data_source': clean_text(capital_flow.get('data_source')),
                    'as_of': clean_text(capital_flow.get('date')),
                    'retrieved_at': clean_text(capital_flow.get('retrieved_at')),
                    'main_inflow': _safe_float(capital_flow.get('main_inflow'), None) if flow_has_snapshot else None,
                    'small_order_inflow': _safe_float(capital_flow.get('small_inflow'), None) if flow_has_snapshot else None,
                    'medium_order_inflow': _safe_float(capital_flow.get('medium_inflow'), None) if flow_has_snapshot else None,
                    'retail_inflow_proxy': _safe_float(capital_flow.get('retail_inflow'), None) if flow_has_snapshot else None,
                    'semantics': capital_flow.get('measure_semantics') or '订单大小资金流代理，不识别投资者身份',
                },
                'dragon_tiger': {
                    'data_status': dragon_tiger.get('data_status') or ('unknown' if dragon_tiger.get('has_records') else 'unavailable'),
                    'data_source': clean_text(dragon_tiger.get('data_source')),
                    'as_of': clean_text(dragon_tiger.get('last_date')),
                    'retrieved_at': clean_text(dragon_tiger.get('retrieved_at')),
                    'has_records': bool(dragon_tiger.get('has_records')),
                    'semantics': '公开龙虎榜席位记录，不代表席位持有全部仓位或投资者身份',
                },
            },
            'risk_factors': str(srow.get('主要风险因子') or ''),
            'short_heat': {
                'level': str(srow.get('短线热度等级') or '数据不足'),
                'summary': str(srow.get('短线热度依据') or '短线热度数据不足。'),
                # Keep this row-level reconstruction in sync with the short-heat
                # assessment. Repeated high-open fades are a separate blocking
                # level from the earlier overheat/fade combination.
                'block_recommendation': str(srow.get('短线热度等级') or '') in {
                    '退潮高风险', '重复高开低走风险',
                },
            },
            'health_indicators': {
                'pe_ttm_label': legacy_pe_label if pe_basis == 'TTM' else None,
                'pe_label': legacy_pe_label,
                'pe_basis': pe_basis.lower(),
                'pe_basis_label': pe_basis,
                'pe_forward': _safe_float(srow.get('预期PE'), None),
                'pe_data_source': clean_text(srow.get('PE数据来源')),
                'pe_data_as_of': clean_text(srow.get('PE数据日期')),
                'pe_data_freshness_status': clean_text(srow.get('PE数据新鲜度')) or 'receipt_time_unrecorded',
                'pb': _safe_float(srow.get('PB'), None),
                'ps_ttm': _safe_float(srow.get('PS(TTM)'), None),
                'ps_data_source': clean_text(srow.get('PS数据来源')),
                'ps_data_as_of': clean_text(srow.get('PS数据日期')),
                'ps_data_received_at': clean_text(srow.get('PS数据接收时间')),
                'turnover_rate': _safe_float(srow.get('换手率(%)'), None),
                'turnover_rate_free': _safe_float(srow.get('自由流通换手率(%)'), None),
                'total_market_cap_yi': _safe_float(srow.get('总市值(亿元)'), None),
                'float_market_cap_yi': _safe_float(srow.get('流通市值(亿元)'), None),
                'total_shares': _safe_float(srow.get('总股本(股)'), None),
                'circulating_shares': _safe_float(srow.get('流通股本(股)'), None),
                'free_float_shares': _safe_float(srow.get('自由流通股本(股)'), None),
                'share_data_source': clean_text(srow.get('股本数据来源')),
                'share_data_as_of': share_data_as_of,
                'share_data_status': clean_text(srow.get('股本数据状态')) or ('available' if share_snapshot_available else 'missing'),
                'share_data_freshness_status': clean_text(srow.get('股本数据新鲜度')) or (
                    'missing' if not share_snapshot_available else
                    'source_date_known_receipt_time_unrecorded' if share_data_as_of else
                    'source_date_missing_or_invalid'
                ),
                'share_count_unit': 'shares',
                'average_amount_20d_wan': _safe_float(liquidity_detail.get('avg_amount_20d_wan'), None),
                'average_turnover_rate_20d_pct': _safe_float(liquidity_detail.get('avg_turnover_20d'), None),
                'liquidity_data_source': clean_text(liquidity_detail.get('data_source')),
                'liquidity_data_as_of': clean_text(liquidity_detail.get('data_as_of')),
                'liquidity_data_status': clean_text(liquidity_detail.get('data_status')) or 'unknown',
                'liquidity_amount_evidence_status': clean_text(liquidity_detail.get('amount_evidence_status')) or 'missing',
                'liquidity_turnover_evidence_status': clean_text(liquidity_detail.get('turnover_evidence_status')) or 'missing',
                'liquidity_amount_observation_count': liquidity_detail.get('amount_observation_count'),
                'liquidity_turnover_observation_count': liquidity_detail.get('turnover_observation_count'),
                'liquidity_required_observation_count': liquidity_detail.get('required_observation_count'),
                'liquidity_missing_inputs': liquidity_detail.get('missing_inputs') or [],
                'liquidity_data_quality_warnings': liquidity_detail.get('data_quality_warnings') or [],
                'liquidity_scoring_note': clean_text(liquidity_detail.get('scoring_caveat')),
                'valuation_rule_status': clean_text(fundamental_detail.get('valuation_rule_status')) or 'research_only_heuristic',
                'valuation_rule_caveat': clean_text(fundamental_detail.get('valuation_rule_caveat')),
                'unlock_supply_status': unlock_supply.get('status'),
                'unlock_supply_label': unlock_supply.get('label'),
                'unlock_supply_reason': unlock_supply.get('reason'),
                'roe_pct': _safe_float(srow.get('ROE(%)'), None),
                'revenue_yoy_pct': _safe_float(srow.get('营收同比(%)'), None),
                'net_profit_yoy_pct': _safe_float(srow.get('净利同比(%)'), None),
                'gross_margin_pct': _safe_float(srow.get('毛利率(%)'), None),
                'debt_ratio_pct': _safe_float(srow.get('资产负债率(%)'), None),
                'financial_report_date': clean_text(srow.get('财报报告期')),
                'financial_report_source': clean_text(srow.get('财报指标来源')),
                'financial_report_source_id': clean_text(srow.get('财报来源标识')),
                'financial_report_source_url': clean_text(srow.get('财报原文链接')),
                'financial_report_published_at': clean_text(srow.get('财报披露日期')),
                'financial_report_received_at': clean_text(srow.get('财报接收时间')),
                'financial_cashflow_source': clean_text(srow.get('现金流来源')),
                'financial_cashflow_source_id': clean_text(srow.get('现金流来源标识')),
                'financial_cashflow_received_at': clean_text(srow.get('现金流接收时间')),
                'financial_report_lineage_status': clean_text(srow.get('财报指标血缘状态')) or 'missing',
                'net_profit_yi': _safe_float(srow.get('净利润(亿元)'), None),
                'operating_cash_flow_yi': _safe_float(srow.get('经营现金流(亿元)'), None),
                'cash_flow_report_date': clean_text(srow.get('经营现金流报告期')),
                'available_count': _safe_int(str(srow.get('健康指标覆盖') or '0/15').split('/', 1)[0], 0),
                'total_count': _safe_int(str(srow.get('健康指标覆盖') or '0/15').split('/', 1)[-1], 15),
                'data_source': clean_text(srow.get('指标来源')),
                'data_as_of': clean_text(srow.get('指标日期')),
                'data_freshness_status': clean_text(srow.get('指标新鲜度状态')) or 'receipt_time_unrecorded',
                'data_received_at': clean_text(srow.get('指标接收时间')),
                'data_as_of_status': clean_text(srow.get('data_as_of_status')),
                'data_as_of_raw': clean_text(srow.get('data_as_of_raw')),
                'data_as_of_selected_from': clean_text(srow.get('data_as_of_selected_from')),
                'data_as_of_selected_raw': clean_text(srow.get('data_as_of_selected_raw')),
                'data_quality_warning': date_quality_warning(srow.get('指标日期')),
                'data_quality_warnings': parse_json_list(srow.get('健康数据质量提示')),
            },
        })
        fundamental_details = ((score_detail.get('details') or {}).get('fundamental') or {})
        financial_quality = fundamental_details.get('financial_quality') or {}
        report_data = fundamental_details.get('financial_reports') or {}
        from analysis.company_quality_review import build_company_quality_review

        stocks[-1]['company_quality_review'] = build_company_quality_review(
            stocks[-1]['health_indicators'],
            financial_quality,
            report_date=(financial_quality.get('report_date') or report_data.get('report_date')),
        )
        try:
            from analysis.short_term_data_driven_engine import build_short_term_data_driven_review
            _st_bars, _st_src, _st_history_status = _load_local_pit_bars_for_short_term(
                code, as_of=clean_text(srow.get('指标日期')),
                allow_fetch_on_miss=True,
            )
            _st_unlock = _read_local_unlock_supply(
                code,
                as_of_date=clean_text(srow.get('指标日期')),
                observation_cutoff_at=unlock_provenance.get('observation_cutoff_at'),
            )
            # Use only the separately sourced, date-aligned index snapshot.
            # A legacy scoring row's market-cycle label is not an input to the
            # current short-term model.
            _regime_code = str(market_pulse.get('level') or market_pulse.get('regime') or 'unknown').strip().lower()
            if _regime_code not in ('risk_on', 'neutral', 'caution', 'risk_off'):
                _regime_code = 'unknown'
            _st_score_data = {**(score_detail if isinstance(score_detail, dict) else {}), 'sector_context': stocks[-1].get('sector_context') or {}}
            stocks[-1]['conditional_review_input_refs'] = _st_history_status.get('observation_batch_refs') or []
            from analysis.short_heat_assessment import assess_short_heat
            _st_short_heat = assess_short_heat(_st_score_data)
            # Keep the visible heat card and the hard-redline gate on the same
            # raw, observed inputs; do not reuse the retired weighted assessment row.
            stocks[-1]['short_heat'] = _st_short_heat
            stocks[-1]['short_term_data_driven'] = build_short_term_data_driven_review(
                stock_code=code,
                stock_name=stocks[-1].get('name') or '',
                historical_data=_st_bars,
                historical_source=_st_src,
                historical_data_status=_st_history_status,
                score_data=_st_score_data,
                decision_assessment={'short_heat': _st_short_heat},
                health_indicators=stocks[-1]['health_indicators'],
                unlock_supply=_st_unlock,
                market_pulse={'regime': _regime_code},
            )
        except Exception as _st_exc:
            logger.warning('short_term_data_driven skipped for %s: %s', code, _st_exc)
            stocks[-1]['short_term_data_driven'] = None
        short_review = stocks[-1].get('short_term_data_driven') or {}
        short_calibration = short_review.get('calibration') if isinstance(short_review, dict) else {}
        short_calibration = short_calibration if isinstance(short_calibration, dict) else {}
        short_horizon = str(short_calibration.get('primary_horizon') or '')
        short_primary = short_calibration.get(short_horizon) if isinstance(short_calibration.get(short_horizon), dict) else {}
        short_action = short_review.get('action_summary') if isinstance(short_review.get('action_summary'), dict) else {}
        stocks[-1]['short_term_rank_percentile'] = _safe_float(short_primary.get('composite_percentile'), None)
        stocks[-1]['short_term_primary_horizon'] = short_horizon or None
        stocks[-1]['short_term_data_as_of'] = clean_text((short_primary.get('date_range') or {}).get('as_of')) or None

        stocks[-1]['processing_status'] = str(
            short_action.get('label') or '1-5日数据驱动研判不可用'
        )
        # The research replay is displayed separately from the live PIT result.
        # It must never promote this row into a formally validated recommendation.
        stocks[-1]['short_term_validation_status'] = 'research_only'
        stocks[-1]['short_term_validation_note'] = '历史回放和研究期样本外结果不替代冻结后的正式验证。'
        if not stocks[-1].get('forecast_direction'):
            try:
                import sqlite3 as _sq3
                from data_store.connection import db_path as _fc_db_path
                _norm_c = "".join(ch for ch in str(code or "") if ch.isdigit()).zfill(6)
                _fc_conn = _sq3.connect(str(_fc_db_path()), timeout=5.0)
                try:
                    _frow = _fc_conn.execute(
                        "SELECT direction FROM stock_forecast_tracks WHERE code = ? ORDER BY anchor_date DESC LIMIT 1",
                        (_norm_c,),
                    ).fetchone()
                    if _frow and _frow[0]:
                        stocks[-1]['forecast_direction'] = str(_frow[0]).strip()
                finally:
                    _fc_conn.close()
            except Exception:
                pass
        if not isinstance(stocks[-1].get('mine_sweeper'), dict):
            try:
                from analysis.mine_sweeper import evaluate_stock_mines
                stocks[-1]['mine_sweeper'] = evaluate_stock_mines(str(code))
            except Exception:
                stocks[-1]['mine_sweeper'] = None
        if not isinstance(stocks[-1].get('market_turnover_gate'), dict):
            try:
                from analysis.market_turnover_gate import evaluate_market_turnover_gate
                stocks[-1]['market_turnover_gate'] = evaluate_market_turnover_gate(allow_online=False)
            except Exception:
                stocks[-1]['market_turnover_gate'] = None
        admission = STOCK_PUSH_SERVICE.admission_for_result(
            stocks[-1], review_config, review_mode=review_mode,
        )
        admission = admission if isinstance(admission, dict) else {}
        stocks[-1]['admission'] = admission
        stocks[-1]['ledger_pre_gate_eligible'] = bool(admission.get('ledger_pre_gate_eligible'))
        admission_label = clean_text(admission.get('label'))
        if not admission_label:
            if admission.get('eligible') is True:
                admission_label = '当前推荐准入通过'
            elif admission.get('eligible') is False:
                admission_label = '当前推荐准入未通过'
            else:
                admission_label = '当前推荐准入状态待核验'
        admission_reasons = admission.get('reasons')
        if not isinstance(admission_reasons, (list, tuple)):
            admission_reasons = [admission.get('reason')] if admission.get('reason') else []
        admission_reason_text = '；'.join(
            clean_text(reason) for reason in admission_reasons if clean_text(reason)
        )
        stocks[-1]['current_admission_status'] = admission_label
        stocks[-1]['current_admission_reasons'] = [
            clean_text(reason) for reason in admission_reasons if clean_text(reason)
        ]
        # Compatibility fields used by the existing UI now reflect only the
        # current KG admission, never the retired legacy-score filter.
        stocks[-1]['filter_status'] = admission_label
        stocks[-1]['filter_reason'] = admission_reason_text
        stocks[-1]['recommendation_policy_shadow'] = None
        try:
            from webui.services.short_term_replay_service import load_latest_short_term_replay

            historical_replay = load_latest_short_term_replay(code, USER_ROOT)
            if historical_replay:
                stocks[-1]['historical_replay'] = historical_replay
        except Exception as _replay_exc:  # noqa: BLE001 — replay display cannot alter live review
            logger.warning('retrospective replay display skipped for %s: %s', code, _replay_exc)
        from webui.services.quick_review_observability import build_quick_review_observability
        stocks[-1]['quick_review_observability'] = build_quick_review_observability(
            stocks[-1], srow, score_detail,
        )
        if callable(progress_callback) and (row_number % 5 == 0 or row_number == total_rows):
            try:
                progress_callback({
                    "phase": "short_term_review", "processed_stock_count": row_number,
                    "total_stock_count": total_rows, "last_code": code,
                    "last_status": stocks[-1].get("current_admission_status") or "复核完成",
                })
            except Exception as exc:
                logger.debug("Short-term review progress callback failed: %s", type(exc).__name__)
    passed_count = sum(
        1 for stock in stocks
        if isinstance(stock.get('admission'), dict) and stock['admission'].get('eligible') is True
    )
    return stocks, passed_count


def _sync_review_rows_from_final_result_df(review_rows, result_df, details=None):
    """Copy final risk and market-context diagnostics into the page snapshot."""
    if not isinstance(review_rows, list) or result_df is None or result_df.empty:
        return review_rows
    if '股票代码' not in result_df.columns:
        return review_rows

    def _display_text(value):
        if value is None:
            return None
        text = str(value).strip()
        return None if text.lower() in {'', 'nan', 'none', 'n/a', '-'} else text

    final_rows = {}
    for _, row in result_df.iterrows():
        code = str(row.get('股票代码') or '').strip()
        if code:
            final_rows[code] = row

    details = details if isinstance(details, dict) else {}
    passed = details.get('passed') if isinstance(details.get('passed'), dict) else {}
    failed = details.get('failed') if isinstance(details.get('failed'), dict) else {}
    from webui.services.quick_review_observability import build_quick_review_observability

    for stock in review_rows:
        if not isinstance(stock, dict):
            continue
        code = str(stock.get('code') or '').strip()
        row = final_rows.get(code)
        if row is None:
            continue

        stock['risk'] = _safe_float(row.get('风险分(规则)'), None)
        stock['risk_band'] = _display_text(row.get('风险等级')) or '未知'
        stock['market_regime'] = _display_text(row.get('市场周期')) or 'unknown'
        stock['market_cycle_detail'] = _display_text(row.get('市场周期依据')) or ''
        stock['coverage'] = _display_text(row.get('研判覆盖率')) or ''
        stock['risk_factors'] = [
            item.strip() for item in str(row.get('主要风险因子') or '').split('、') if item.strip()
        ]

        score_detail = passed.get(code)
        if not isinstance(score_detail, dict):
            failed_item = failed.get(code)
            score_detail = failed_item.get('full_result') if isinstance(failed_item, dict) else None
        stock['quick_review_observability'] = build_quick_review_observability(
            stock, row, score_detail if isinstance(score_detail, dict) else {},
        )
    return review_rows


def _persist_diagnostic_review_run(*, job_id, job_record, params, candidate_codes,
                                   review_rows, qfq_preflight, identity_summary,
                                   review_as_of, input_cutoff_at, review_mode):
    """Best-effort, bounded persistence of existing results; never changes admission."""
    try:
        from analysis.diagnostic_review_ledger import (
            decision_code_fingerprint, record_review_run,
        )
        from data_store.connection import db_path as current_scoped_db_path
        from data_store.stock_universe import normalize_stock_code

        config = STOCK_PUSH_SERVICE.config()
        qfq_rows = (qfq_preflight or {}).get("stocks") if isinstance(qfq_preflight, dict) else {}
        qfq_rows = qfq_rows if isinstance(qfq_rows, dict) else {}
        qfq_by_code = {normalize_stock_code(code) or str(code).strip(): row
                       for code, row in qfq_rows.items() if isinstance(row, dict)}
        excluded_reasons = params.get("preflight_exclusion_reasons")
        excluded_reasons = excluded_reasons if isinstance(excluded_reasons, dict) else {}
        excluded_by_code = {normalize_stock_code(code) or str(code).strip(): str(reason)
                            for code, reason in excluded_reasons.items()}
        stocks_by_code = {
            normalize_stock_code(stock.get("code")) or str(stock.get("code") or "").strip(): stock
            for stock in review_rows if isinstance(stock, dict) and stock.get("code")
        }
        candidate_rows = []
        for raw_code in candidate_codes:
            code = normalize_stock_code(raw_code) or str(raw_code).strip()
            stock = stocks_by_code.get(code) or {}
            qfq = qfq_by_code.get(code) or {}
            reasons: list[str] = []
            admission = stock.get("admission") if isinstance(stock.get("admission"), dict) else {}
            if admission.get("eligible") is True:
                admission_state = "pass"
            elif admission.get("eligible") is False:
                admission_state = "fail"
            else:
                admission_state = "unknown"
            if code in excluded_by_code:
                candidate_state = "excluded_by_existing_policy"
                reasons.append(excluded_by_code[code])
            elif qfq and qfq.get("status") != "already_complete":
                qfq_reason = str(qfq.get("reason") or qfq.get("status") or "qfq_input_unavailable")
                candidate_state = "stale_input" if "stale" in qfq_reason.lower() else "missing_input"
                reasons.append(qfq_reason)
            elif stock:
                candidate_state = "scored" if admission_state in {"pass", "fail"} else "gate_unknown"
                reasons.extend(str(item) for item in admission.get("reasons", []) if str(item).strip())
            else:
                candidate_state = "not_scored"
                if params.get("skip_scoring"):
                    reasons.append("scoring_skipped")
                elif not identity_summary.get("local_snapshot_id"):
                    reasons.append("same_day_identity_snapshot_unavailable")
            evidence_refs = {
                "identity_snapshot_id": identity_summary.get("local_snapshot_id"),
                "qfq_status": qfq.get("status") if qfq else None,
                "qfq_reason": qfq.get("reason") if qfq else None,
                "admission_policy_version": admission.get("policy_version"),
                "input_batch_id": stock.get("input_batch_id"),
                "input_payload_sha256": stock.get("input_payload_sha256"),
            }
            ledger_id = stock.get("forward_ledger_id")
            if type(ledger_id) is not int or ledger_id <= 0:
                ledger_id = None
            candidate_rows.append({
                "code": code,
                "candidate_state": candidate_state,
                "current_admission_state": admission_state,
                "reasons": reasons,
                "evidence_refs": evidence_refs,
                "ledger_id": ledger_id,
            })
        return record_review_run(
            current_scoped_db_path(),
            run_id=str(job_id), review_date=review_as_of,
            created_at=None,
            input_cutoff_at=input_cutoff_at,
            scope_id=job_record.get("scope_id"),
            review_mode=str(review_mode or "unknown"),
            request_scope=str(params.get("scan_scope") or "submitted_batch"),
            code_fingerprint=decision_code_fingerprint(PROJECT_ROOT_PATH),
            config=config if isinstance(config, dict) and config else None,
            candidates=candidate_rows,
            requested_codes=[normalize_stock_code(code) or str(code).strip()
                             for code in candidate_codes],
        )
    except Exception as exc:  # diagnostic persistence must not change review completion
        logger.warning("Diagnostic review ledger write skipped: %s", type(exc).__name__)
        return {"ok": False, "status": "unavailable", "reason": type(exc).__name__}


def _formal_validation_round_is_registered(status):
    """Only a fully bound active registration may execute formal candidate projection."""
    return bool(
        isinstance(status, dict)
        and status.get('formal_writes_enabled') is True
        and str(status.get('active_round_id') or '').strip()
    )

def _formal_validation_freeze_receipt(*, review_as_of, input_cutoff_at, candidate_evidence=None):
    """Attempt only the separately preregistered freeze contract; never infer it from diagnostics."""
    try:
        from analysis.formal_validation_ledger import freeze_completed_review_job, get_status
        from data_store.connection import db_path as current_scoped_db_path
        from webui.services.user_context import current_user_id

        scoped_path = current_scoped_db_path()
        account_id = str(current_user_id() or "legacy")
        state = get_status(scoped_path, account_id=account_id)
        round_id = str(state.get("active_round_id") or "")
        return freeze_completed_review_job(
            account_id=account_id,
            round_id=round_id,
            signal_date=review_as_of,
            input_cutoff_at=(input_cutoff_at.isoformat() if hasattr(input_cutoff_at, "isoformat")
                             else str(input_cutoff_at or "")),
            candidates=candidate_evidence if isinstance(candidate_evidence, list) else None,
            db_path=scoped_path,
        )
    except Exception as exc:  # formal validation is a side channel and must not fail normal review
        logger.warning("Formal validation freeze not attempted: %s", type(exc).__name__)
        return {"ok": False, "status": "blocked", "reason": "formal_freeze_hook_exception",
                "error_type": type(exc).__name__, "formal_write": False}


def _build_formal_candidate_evidence(*, candidate_codes, result_df, details,
                                     qfq_preflight, identity_evidence_by_code,
                                     identity_summary, signal_date, review_rows=None,
                                     account_id=None, round_id=None, review_job_id=None,
                                     input_cutoff_at=None, db_path=None):
    """Project this completed review into the formal candidate contract.

    The existing recommendation/admission result is not reused as the formal
    1.50T market gate. That input must be present in a future cutoff-bound
    ``formal_market_turnover_gate`` snapshot; until then the gate stays unknown.
    """
    from data_store.stock_universe import normalize_stock_code

    def by_code(raw):
        return normalize_stock_code(raw) or str(raw or "").strip()

    score_rows: dict[str, dict] = {}
    if isinstance(result_df, pd.DataFrame) and not result_df.empty:
        for row in result_df.to_dict("records"):
            code = by_code(row.get("股票代码"))
            if code:
                score_rows[code] = row
    details = details if isinstance(details, dict) else {}
    qfq_items = (qfq_preflight or {}).get("stocks") if isinstance(qfq_preflight, dict) else {}
    qfq_items = qfq_items if isinstance(qfq_items, dict) else {}
    identities = identity_evidence_by_code if isinstance(identity_evidence_by_code, dict) else {}
    identity_snapshot_id = (identity_summary or {}).get("local_snapshot_id")
    review_stocks = {
        by_code(stock.get("code")): stock for stock in (review_rows or [])
        if isinstance(stock, dict) and stock.get("code")
    }
    turnover = {"status": "unknown", "reason": "formal_turnover_evidence_file_missing"}
    evidence_file = details.get("formal_turnover_evidence_file")
    scoped_db = Path(db_path).resolve() if db_path else None
    if not evidence_file and scoped_db is not None and re.fullmatch(
            r"[A-Za-z0-9_-]{1,128}", str(review_job_id or "")):
        evidence_file = scoped_db.parent / "formal_validation" / "turnover" / f"{review_job_id}.json"
    if (evidence_file and account_id and round_id and review_job_id and input_cutoff_at and db_path):
        try:
            from analysis.formal_validation_ledger import verify_formal_turnover_evidence_file

            scoped_db = Path(db_path).resolve()
            evidence_path = Path(str(evidence_file)).resolve()
            if evidence_path.is_relative_to(scoped_db.parent):
                turnover = verify_formal_turnover_evidence_file(
                    account_id=account_id, round_id=round_id, review_job_id=review_job_id,
                    signal_date=signal_date, input_cutoff_at=str(input_cutoff_at),
                    evidence_file=evidence_path, db_path=scoped_db,
                )
            else:
                turnover = {"status": "unknown", "reason": "formal_turnover_evidence_outside_account_data_root"}
        except Exception as exc:  # noqa: BLE001 — evidence failure leaves gate unknown
            turnover = {"status": "unknown", "reason": "formal_turnover_evidence_validation_error",
                        "error_type": type(exc).__name__}
    output = []
    for raw_code in candidate_codes or []:
        code = by_code(raw_code)
        if not code:
            continue
        row = score_rows.get(code) or {}
        qfq = qfq_items.get(code) if isinstance(qfq_items.get(code), dict) else {}
        identity = identities.get(code) if isinstance(identities.get(code), dict) else {}
        score_value = row.get("综合评分")
        try:
            score_value = float(score_value) if score_value is not None and math.isfinite(float(score_value)) else None
        except (TypeError, ValueError, OverflowError):
            score_value = None
        anchor_ref = qfq.get("anchor_bar_ref") if isinstance(qfq.get("anchor_bar_ref"), dict) else {}
        input_sha = str(anchor_ref.get("payload_sha256") or "").lower()
        identity_sha = str(identity.get("status_evidence_sha256") or "").lower()
        qfq_sha = str(input_sha)
        qfq_ref = {
            "code": code,
            "trade_date": qfq.get("adjustment_anchor_date"),
            "source": qfq.get("source"),
            "adjustment_contract_id": qfq.get("adjustment_contract_id"),
            "qfq_snapshot_sha256": qfq.get("qfq_snapshot_sha256"),
            "observation_batch_refs": qfq.get("observation_batch_refs") or [],
        }
        refs = {
            "identity_ref": {
                "snapshot_id": identity_snapshot_id,
                "source_contract_id": identity.get("status_contract_id"),
                "code": code,
            } if identity_snapshot_id else None,
            "identity_sha256": identity_sha,
            "qfq_snapshot_ref": qfq_ref,
            "qfq_payload_sha256": qfq_sha,
            "input_batch_id": anchor_ref.get("batch_id"),
            "input_received_at": anchor_ref.get("received_at"),
            "adjustment_contract_id": qfq.get("adjustment_contract_id"),
            "adjustment_anchor_date": qfq.get("adjustment_anchor_date"),
            "input_payload_sha256": input_sha,
            "anchor_bar_ref": anchor_ref or None,
        }
        missing = []
        if score_value is None:
            missing.append("existing_review_score_missing")
        if identity.get("identity_status") != "verified_non_st":
            missing.append("same_day_security_identity_missing_or_unverified")
        if qfq.get("status") != "already_complete" or qfq.get("market_status") != "verified":
            missing.append(str(qfq.get("reason") or "same_day_verified_qfq_missing"))
        for key in ("identity_ref", "identity_sha256", "qfq_snapshot_ref", "qfq_payload_sha256",
                    "input_batch_id", "input_received_at", "adjustment_contract_id",
                    "adjustment_anchor_date", "input_payload_sha256", "anchor_bar_ref"):
            if refs.get(key) in (None, "", {}):
                missing.append(f"formal_{key}_missing")
        if any(key.endswith("sha256") and len(str(refs.get(key) or "")) != 64
               for key in ("identity_sha256", "qfq_payload_sha256", "input_payload_sha256")):
            missing.append("formal_input_payload_hash_missing_or_invalid")
        if str(qfq.get("adjustment_anchor_date") or "")[:10] != str(signal_date or "")[:10]:
            missing.append("qfq_anchor_not_equal_signal_date")
        stock = review_stocks.get(code) or {}
        admission = stock.get("admission") if isinstance(stock.get("admission"), dict) else {}
        eligible = admission.get("eligible") if type(admission.get("eligible")) is bool else None
        admission_reasons = [str(reason) for reason in admission.get("reasons", [])
                             if str(reason).strip()] if isinstance(admission.get("reasons"), list) else []
        admission_snapshot = {
            "review_job_id": str(review_job_id or ""),
            "account_id": str(account_id or ""),
            "round_id": str(round_id or ""),
            "signal_date": str(signal_date or "")[:10],
            "input_cutoff_at": str(input_cutoff_at or ""),
            "code": code, "raw_score": score_value,
            "eligible": eligible, "reasons": admission_reasons,
            "policy_version": admission.get("policy_version"),
            "risk_band": stock.get("risk_band"),
            "risk_factors": stock.get("risk_factors") or [],
            "identity_sha256": identity_sha,
            "qfq_payload_sha256": qfq_sha,
        }
        admission_sha = hashlib.sha256(json.dumps(
            admission_snapshot, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        if missing:
            pre_status = "unknown"
            pre_reason = "existing_admission_cannot_be_formally_bound_to_complete_input:" + ";".join(missing)
        elif eligible is True:
            pre_status, pre_reason = "pass", None
        elif eligible is False:
            pre_status, pre_reason = "fail", None
        else:
            pre_status, pre_reason = "unknown", "existing_admission_status_missing"
        post_amount = None
        post_source = None
        post_date = None
        post_sha = None
        if pre_status == "fail":
            post_status = "fail"
            post_reason = "existing_recommendation_admission_rejected"
            post_source = "existing_admission_snapshot"
            post_date = str(signal_date or "")[:10]
            post_sha = admission_sha
        elif pre_status == "unknown":
            post_status = "unknown"
            post_reason = pre_reason or "existing_admission_status_missing"
        elif turnover.get("status") != "complete":
            post_status = "unknown"
            post_reason = str(turnover.get("reason") or "formal_turnover_snapshot_unknown")
        else:
            post_amount = float(turnover["amount_trillion"])
            post_source = str(turnover["source"])
            post_date = str(turnover["trade_date"])
            post_sha = str(turnover["payload_sha256"])
            if post_amount >= 1.50:
                post_status, post_reason = "pass", None
            else:
                post_status, post_reason = "fail", "verified_turnover_below_frozen_1_50_trillion_threshold"
        if score_value is None:
            candidate_state = "not_scored"
        elif missing:
            candidate_state = "missing_input"
        elif pre_status == "fail":
            candidate_state = "pre_gate_rejected"
        elif post_status == "fail":
            candidate_state = "post_gate_rejected"
        elif post_status == "unknown":
            candidate_state = "gate_unknown"
        else:
            candidate_state = "scored"
        reasons = list(dict.fromkeys([*missing, *admission_reasons]))
        if candidate_state in {"not_scored", "missing_input", "gate_unknown"} and not reasons:
            reasons = [post_reason or "formal_candidate_input_unavailable"]
        refs.update({
            "review_job_id": str(review_job_id or ""),
            "admission_snapshot": admission_snapshot,
            "admission_snapshot_sha256": admission_sha,
            "market_turnover_evidence_ref": turnover.get("evidence_file_ref"),
            "market_turnover_evidence_sha256": turnover.get("evidence_file_sha256"),
            "market_turnover_payload_sha256": turnover.get("payload_sha256"),
        })
        output.append({
            "code": code,
            "candidate_state": candidate_state,
            "raw_score": score_value,
            "risk_reasons": reasons,
            "evidence_refs": refs,
            "pre_gate_status": pre_status,
            "pre_gate_reason": pre_reason,
            "pre_gate_amount_trillion": None,
            "pre_gate_source": "existing_admission_snapshot" if pre_status in {"pass", "fail"} else None,
            "post_gate_status": post_status,
            "post_gate_reason": post_reason,
            "post_gate_amount_trillion": post_amount,
            "post_gate_source": post_source,
            "post_gate_trade_date": post_date,
            "post_gate_payload_sha256": post_sha,
            "forward_ledger_id": None,
        })
    return output


def _build_batch_review_processor(processor_class, params, job_id, *, cutoff_at=None, trade_date=None):
    """Build a scoring worker that cannot switch market sources mid-run.

    Scoring consumes local observations available at the shared cutoff.
    Missing or invalid QFQ remains unavailable.
    """
    return processor_class(
        max_concurrent=params['max_concurrent'],
        collection_timeout=params['collection_timeout'],
        scoring_timeout=params['scoring_timeout'],
        enable_progress_bar=False,
        allow_market_fetch=False,
        scoring_run_id=str(job_id),
        market_observation_cutoff_at=cutoff_at,
        market_observation_trade_date=trade_date,
        local_snapshot_only=True,
    )


def _collect_target_day_identity_evidence(codes, target_day):
    """Acquire dated identity evidence before the batch scoring freeze.

    Historical replay deliberately does not call this helper. The shared
    adapter owns provider rights, source order, and transport; this wrapper
    only projects its response into the admission contract.
    """
    from webui.services.stock_push_service import normalize_security_identity_batch

    normalized = list(dict.fromkeys(
        "".join(char for char in str(code or "") if char.isdigit())
        for code in codes or []
    ))
    normalized = [code for code in normalized if len(code) == 6]
    if not target_day or not normalized:
        return {}, {
            "status": "unavailable", "adapter_status": "not_attempted",
            "target_day": target_day, "requested_count": len(normalized),
            "evidence_count": 0, "missing_count": len(normalized),
            "missing_codes": normalized, "reason": "target_day_or_codes_unavailable",
        }
    try:
        from data_store.market_data_service import acquire_dataset

        batch = acquire_dataset(
            "security_identity",
            {"ts_codes": normalized, "trade_date": target_day,
             "st_list_only": True, "allow_exact_quote_date": True},
            strategy="fill_missing_codes",
        )
        evidence, summary = normalize_security_identity_batch(
            batch, requested_codes=normalized, target_day=target_day,
        )
        summary["providers"] = batch.get("providers") if isinstance(batch, dict) else []
        summary["source_order"] = batch.get("source_order") if isinstance(batch, dict) else []
        summary["strategy"] = batch.get("strategy") if isinstance(batch, dict) else None
        return evidence, summary
    except Exception as exc:  # noqa: BLE001 — identity gaps block admission, not the whole review
        return {}, {
            "status": "unavailable", "adapter_status": "error",
            "target_day": target_day, "requested_count": len(normalized),
            "evidence_count": 0, "missing_count": len(normalized),
            "missing_codes": normalized, "error_type": type(exc).__name__,
        }


def _batch_market_input_refs(details):
    """Project each scorer's exact frozen QFQ observation identity for P4a."""
    if not isinstance(details, dict):
        return {}
    results = {}
    for bucket in (details.get('passed'), details.get('failed')):
        if not isinstance(bucket, dict):
            continue
        for raw_code, value in bucket.items():
            code = str(raw_code or '').strip().zfill(6)
            score = value.get('full_result') if isinstance(value, dict) and isinstance(value.get('full_result'), dict) else value
            provenance = score.get('market_data_provenance') if isinstance(score, dict) else None
            if not isinstance(provenance, dict):
                continue
            source = str(provenance.get('source') or '').strip()
            batch_refs = provenance.get('observation_batch_refs')
            if not isinstance(batch_refs, list):
                continue
            normalized_refs = []
            for ref in batch_refs:
                if not isinstance(ref, dict):
                    continue
                normalized_refs.append({
                    'code': code,
                    'source': source,
                    'batch_id': str(ref.get('batch_id') or ''),
                    'payload_sha256': str(ref.get('payload_sha256') or '').lower(),
                    'received_at': ref.get('received_at'),
                })
            results[code] = {
                'code': code,
                'source': source,
                'trade_date': provenance.get('trade_date') or str(provenance.get('data_as_of') or '')[:10],
                'adjustment_mode': provenance.get('adjustment_mode'),
                'basis_reference_status': provenance.get('basis_reference_status'),
                'basis_reference': provenance.get('basis_reference'),
                'data_as_of': str(provenance.get('data_as_of') or '')[:10],
                'input_sha256': str(provenance.get('input_sha256') or '').lower(),
                'observation_cutoff_at': provenance.get('observation_cutoff_at'),
                'observation_batch_refs': normalized_refs,
            }
    return results


def _run_batch_analysis_job(job_id, params):
    from webui.services.batch_status_messages import batch_review_completion_message, qfq_preflight_status_text
    job_record = JOB_SERVICE.get(job_id) or {}
    review_mode = trusted_review_mode_for_job(
        job_record.get('type'), params, job_id=job_id,
    )
    batch_started_at = datetime.datetime.now().isoformat()
    market_scan = params.get('market_scan') if isinstance(params.get('market_scan'), dict) else {}
    scan_progress = {
        'kind': str(job_record.get('type') or 'batch_analysis'),
        'manual_scan': bool(params.get('manual_scan')),
        'scan_scope': str(params.get('scan_scope') or 'submitted_batch'),
        **market_scan,
        'phase': 'analysis_running',
        'processed_stock_count': 0,
    }
    _update_job(job_id, status='running', started_at=batch_started_at, progress=scan_progress)
    _append_job_log(job_id, '开始执行批量分析')
    if params.get('update_recommendations') and market_scan:
        if market_scan.get('status') == 'complete':
            _append_job_log(
                job_id,
                f"盘后全市场筛选已完成：数据日 {market_scan.get('as_of') or '未知'}，"
                f"来源 {market_scan.get('source') or '未知'}，主板非 ST 快照 {market_scan.get('main_board_row_count', 0)} 只，"
                f"初筛候选 {market_scan.get('candidate_count', 0)} 只。",
            )
        else:
            watchlist_count = market_scan.get('watchlist_count')
            scope_text = (f'待处理名单 {watchlist_count} 只'
                          if type(watchlist_count) is int and watchlist_count >= 0
                          else '待处理名单数未核实')
            reason = str(market_scan.get('reason') or '盘后全市场快照不可用或不完整。')
            _append_job_log(job_id, f"全市场筛选未完成，{scope_text}；原因：{reason}")
    from data_store.stock_universe import current_stock_universe_rejection
    submitted_codes = list(params.get('stock_codes') or [])
    expansion_codes = [str(code).strip() for code in params.get('market_expansion_codes') or [] if str(code).strip()]
    stock_names = {
        str(code).strip(): str(name or '').strip()
        for code, name in (params.get('stock_names') or {}).items()
        if str(code).strip()
    }

    def _usable_security_name(code, name):
        value = str(name or '').strip()
        return bool(value and value != str(code).strip() and value.lower() not in {
            'nan', 'none', '<na>', 'unknown', '未知', '名称待获取',
        })

    all_codes = list(dict.fromkeys([str(code).strip() for code in submitted_codes + expansion_codes if str(code).strip()]))
    in_board_codes = [code for code in all_codes if not current_stock_universe_rejection(code)]
    # Names are display labels only. The frozen identity evidence below
    # establishes eligibility; never fetch a live quote to resolve a label.
    for code in in_board_codes:
        if not _usable_security_name(code, stock_names.get(code)):
            stock_names.pop(code, None)

    rejected_codes = list(params.get('excluded_stock_codes') or [])
    preflight_exclusion_reasons = {
        str(code).strip(): 'upstream_excluded'
        for code in rejected_codes if str(code).strip()
    }
    unverified_codes = []
    unverified_reasons = {}
    for code in in_board_codes:
        name = stock_names.get(code, '')
        rejection = current_stock_universe_rejection(code, name)
        if rejection:
            rejected_codes.append(code)
            preflight_exclusion_reasons[code] = rejection
    for code in all_codes:
        rejection = current_stock_universe_rejection(code)
        if rejection:
            rejected_codes.append(code)
            preflight_exclusion_reasons.setdefault(str(code), rejection)
    rejected_codes = list(dict.fromkeys(rejected_codes))
    rejected_set = set(rejected_codes)
    unverified_set = set(unverified_codes)
    params['stock_names'] = stock_names
    params['stock_codes'] = [str(code).strip() for code in submitted_codes
                             if str(code).strip() not in rejected_set and str(code).strip() not in unverified_set]
    params['market_expansion_codes'] = [code for code in expansion_codes
                                        if code not in rejected_set and code not in unverified_set]
    params['candidate_requested_codes_normalized'] = [
        str(code).strip() for code in params.get('candidate_requested_codes_normalized') or []
        if str(code).strip() in set(params['stock_codes'])
    ]
    if rejected_codes:
        params['excluded_stock_codes'] = rejected_codes
        _append_job_log(job_id, f"当前研判范围为沪深主板非 ST；范围外代码已排除 {len(rejected_codes)} 只")
    if unverified_codes:
        params['unverified_stock_codes'] = list(dict.fromkeys(unverified_codes))
        _append_job_log(job_id, f"证券简称未能核实；已跳过 {len(unverified_codes)} 只代码，不进入批量筛选或推荐")
    if not params['stock_codes']:
        error = (
            '证券身份无法核实，批量筛选与推荐未启动。'
            if unverified_codes else '暂无此股票信息（非沪深主板或 ST）'
        )
        _update_job(
            job_id, status='failed', finished_at=datetime.datetime.now().isoformat(),
            error=error,
        )
        return
    history_day = params.get('history_start') or params.get('history_end')
    historical_review = bool(history_day or params.get('pit_mode'))
    review_as_of = None
    identity_evidence_by_code = {}
    identity_acquisition_summary = {
        'status': 'not_attempted', 'adapter_status': 'not_attempted',
        'reason': 'historical_review' if historical_review else 'scoring_skipped' if params.get('skip_scoring') else None,
        'requested_count': len(params.get('stock_codes') or []), 'evidence_count': 0,
    }
    identity_requested_codes = []
    if not historical_review:
        try:
            from zoneinfo import ZoneInfo
            from data_store.official_calendar import latest_completed_session

            review_as_of = (market_scan.get('as_of') if market_scan else None) or latest_completed_session(
                datetime.datetime.now(ZoneInfo('Asia/Shanghai'))
            )
        except Exception as exc:  # noqa: BLE001 — absent calendar blocks identity certification
            logger.warning('无法确定身份快照目标交易日: %s', type(exc).__name__)
        if params.get('skip_scoring'):
            identity_acquisition_summary['target_day'] = review_as_of
        else:
            identity_requested_codes = list(dict.fromkeys([
                *(params.get('stock_codes') or []),
                *(params.get('market_expansion_codes') or []),
            ]))
            from data_store.frozen_review_identity import read_frozen_review_identity
            from webui.services.stock_push_service import normalize_security_identity_batch
            plan = params.get('_eod_review') or {}
            identity_read = read_frozen_review_identity(
                review_as_of, plan.get('cutoff') or market_scan.get('observation_cutoff_at')
                or datetime.datetime.now(datetime.timezone.utc).isoformat()
            )
            if plan and (plan['day'] != str(review_as_of).replace('-', '')
                         or identity_read.get('snapshot_id') != plan['snapshot']
                         or identity_read.get('cutoff_at') != plan.get('cutoff')
                         or not job_record.get('scope_id')
                         or plan.get('scope_id') != job_record.get('scope_id')
                         or identity_read.get('snapshot_status') != 'ready'
                         or identity_read.get('status') != 'ready'):
                raise ValueError('eod_review_snapshot_mismatch')
            if (market_scan.get('status') == 'complete'
                    and (not market_scan.get('review_identity_snapshot_id')
                         or identity_read.get('snapshot_status') != 'ready'
                         or identity_read.get('snapshot_id') != market_scan['review_identity_snapshot_id'])):
                identity_read = {'status': 'unavailable', 'rows': [], 'reason': 'roster_identity_snapshot_mismatch'}
            identity_evidence_by_code, identity_acquisition_summary = normalize_security_identity_batch(
                {"status": "partial" if identity_read.get("status") == "ready" else "unavailable",
                 "records": identity_read.get("rows") or []},
                requested_codes=identity_requested_codes, target_day=review_as_of,
            )
            identity_acquisition_summary.update(
                local_snapshot_id=identity_read.get('snapshot_id'),
                local_snapshot_cutoff_at=identity_read.get('cutoff_at'),
                local_snapshot_status=identity_read.get('snapshot_status'),
                reason=identity_read.get('reason'),
                adapter_status='not_requested_local_snapshot_only',
            )
            _append_job_log(
                job_id,
                '目标日证券身份本地冻结读取：'
                f"目标日 {review_as_of or '未知'}，"
                f"已核验非 ST {identity_acquisition_summary.get('verified_non_st_count', 0)} / "
                f"{identity_acquisition_summary.get('requested_count', 0)}，"
                f"缺失 {identity_acquisition_summary.get('missing_count', 0)}，"
                f"冲突 {identity_acquisition_summary.get('conflict_count', 0)}；"
                f"快照核验 {identity_acquisition_summary.get('reason') or identity_read.get('status')}；"
                '缺失项保持未核验，不用交易状态或名称缓存代替。',
            )
    if (params.get("scan_scope") == "full_market" and market_scan.get("status") == "complete"
            and not params.get("skip_scoring") and not historical_review
            and not identity_acquisition_summary.get("verified_non_st_count")):
        reason = identity_acquisition_summary.get("reason") or "missing_verified_same_day_identity"
        _append_job_log(job_id, f"全市场身份核验为零，停止评分，保留推荐榜。原因 {reason}")
        scan_progress.update(phase="finished", review_status="partial_or_failed",
                             recommendation_snapshot_replaced=False, reason_code=reason,
                             blocked_count=len(all_codes))
        _update_job(job_id, status="finished", finished_at=datetime.datetime.now().isoformat(),
                    progress=scan_progress, result={"market_scan": scan_progress, "rows": 0,
                    "stocks": [], "passed_count": 0, "requested_count": len(all_codes)})
        return
    market_pulse = {}
    sector_triage = []
    assessments = {}
    admission_by_code = {}
    review_rows, passed_count = [], 0
    if params.get('update_recommendations'):
        if market_scan.get('status') == 'complete':
            _append_job_log(
                job_id,
                f"沪深主板非 ST 本轮处理 {len(params.get('stock_codes') or []) + len(expansion_codes)} 只；"
                f"按板块代表股顺序分批完整研判，最终推荐仍按个股准入独立判断。",
            )
    try:
        import asyncio
        from analysis.batch_processor import BatchProcessor

        current_review = not historical_review
        review_cutoff = (
            market_scan.get('observation_cutoff_at')
            or identity_acquisition_summary.get('local_snapshot_cutoff_at')
            or datetime.datetime.now(datetime.timezone.utc).isoformat()
        ) if current_review else None
        if current_review and params.get("_eod_review"):
            plan = params["_eod_review"]
            selected = plan.get("review_cutoff") or review_cutoff
            start = datetime.datetime.fromisoformat(review_cutoff.replace("Z", "+00:00"))
            end = datetime.datetime.fromisoformat(selected.replace("Z", "+00:00"))
            if not (start <= end <= datetime.datetime.now(datetime.timezone.utc)
                    and end.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() == review_as_of):
                raise ValueError("invalid_watchlist_review_cutoff")
            review_cutoff = selected
        elif (current_review and not market_scan and scan_progress["scan_scope"] == "submitted_batch"
              and identity_acquisition_summary.get("local_snapshot_status") == "ready"
              and identity_acquisition_summary.get("local_snapshot_id") and review_as_of):
            from webui.services.eod_portfolio_review import verified_review_cutoff
            receipts = JOB_STORE.watchlist_batches(review_as_of.replace("-", ""), JOB_SERVICE._scope_id())
            replay = verified_review_cutoff(
                receipts, identity_acquisition_summary["local_snapshot_id"], review_cutoff,
                review_as_of, identity_requested_codes, datetime.datetime.now(datetime.timezone.utc))
            if replay != review_cutoff:
                _append_job_log(job_id, f"复用同一身份快照的盘后行情截止时间 {replay}，逐股重新核验。")
                review_cutoff = replay
        qfq_preflight = None
        if current_review and params.get('stock_codes'):
            try:
                from data_store.review_qfq_fallback import preflight_verified_qfq_for_review
                last_preflight_progress = {"at": 0.0}

                def _publish_qfq_preflight_progress(value):
                    if not isinstance(value, dict):
                        return
                    now_monotonic = time.monotonic()
                    completed = int(value.get("processed_stock_count") or 0)
                    total = int(value.get("total_stock_count") or 0)
                    if completed not in {0, total} and now_monotonic - last_preflight_progress["at"] < 2.0:
                        return
                    last_preflight_progress["at"] = now_monotonic
                    progress = {
                        **scan_progress,
                        "kind": "watchlist_daily_forecast",
                        "phase": "qfq_identity_preflight",
                        "processed_stock_count": completed,
                        "total_stock_count": total,
                        "market_verified_count": int(value.get("market_verified_count") or 0),
                        "identity_verified_count": int(value.get("identity_verified_count") or 0),
                        "ready_count": int(value.get("ready_count") or 0),
                        "blocked_count": int(value.get("blocked_count") or 0),
                    }
                    for key in ("last_code", "last_market_status", "last_identity_status"):
                        if value.get(key):
                            progress[key] = str(value[key])
                    _update_job(job_id, progress=progress)
                    if completed == 0 or completed == total or completed % 5 == 0:
                        _append_job_log(
                            job_id,
                            f"目标日行情/身份预检 {completed}/{total}："
                            f"{qfq_preflight_status_text(progress)}"
                            f"当前 {progress.get('last_code') or '准备中'} "
                            f"行情 {progress.get('last_market_status', 'unknown')} / "
                            f"身份 {progress.get('last_identity_status', 'unknown')}。",
                        )

                qfq_preflight = preflight_verified_qfq_for_review(
                    [*(params.get('stock_codes') or []), *(params.get('market_expansion_codes') or [])],
                    review_as_of, identity_by_code=identity_evidence_by_code,
                    observation_cutoff_at=review_cutoff,
                    progress_callback=_publish_qfq_preflight_progress,
                )
                _append_job_log(job_id, "本地前复权预检：" + qfq_preflight_status_text(qfq_preflight)
                                + "不触发行情补采。")
            except Exception as exc:  # noqa: BLE001
                qfq_preflight = {'status': 'error', 'reason': type(exc).__name__, 'stocks': {}}
                _append_job_log(job_id, f"本地前复权预检失败：{type(exc).__name__}；评分仍须独立核验。")
        eod_blocked = {}
        if params.get('_eod_review'):
            if set((qfq_preflight or {}).get('stocks', {})) != set(params['_eod_review']['codes']):
                raise ValueError('eod_review_preflight_incomplete')
            eod_blocked = {code: row.get('reason') or '本地核验未通过'
                           for code, row in qfq_preflight['stocks'].items()
                           if row.get('status') != 'already_complete'}
            if len(eod_blocked) == len(params['_eod_review']['codes']):
                _update_job(job_id, status='finished', finished_at=datetime.datetime.now().isoformat(),
                            progress={**scan_progress, "phase":"finished", "blocked_count":len(eod_blocked)},
                            result={'stocks': [], "qfq_preflight": qfq_preflight, 'sample_receipts': {
                                code: {'reason': reason} for code, reason in eod_blocked.items()}})
                return
        processor = _build_batch_review_processor(BatchProcessor, params, job_id,
                                                  cutoff_at=review_cutoff, trade_date=review_as_of if current_review else None)

        def _publish_batch_progress(message):
            _append_job_log(job_id, message)
            if not isinstance(message, str) or scan_progress.get('scan_scope') == 'full_market':
                return
            match = re.fullmatch(r'自选评分进度：(\d+)/(\d+)(?: · (\d{6}))?', message.strip())
            if not match:
                return
            _update_job(job_id, progress={
                **scan_progress,
                'kind': 'watchlist_daily_forecast', 'phase': 'scoring',
                'processed_stock_count': int(match.group(1)),
                'total_stock_count': int(match.group(2)),
                **({'last_code': match.group(3)} if match.group(3) else {}),
            })

        processor.set_progress_callback(_publish_batch_progress)

        processor_requested_codes = [code for code in params['stock_codes'] if code not in eod_blocked]
        result_df, details, stats = asyncio.run(processor.process_batch(
            processor_requested_codes,
            data_types=params['data_types'],
            filter_strategy=params['filter_strategy'],
            skip_scoring=params['skip_scoring'],
        ))
        if not isinstance(details, dict):
            details = {}
        identity_freeze_at = getattr(processor, 'market_observation_cutoff_at', None)
        from webui.services.stock_push_service import summarize_identity_evidence_cutoff
        identity_acquisition_summary.update(summarize_identity_evidence_cutoff(
            identity_evidence_by_code,
            expected_as_of=identity_acquisition_summary.get('target_day') or '',
            cutoff_at=identity_freeze_at,
        ))
        details['security_identity_snapshot'] = identity_acquisition_summary
        details['identity_evidence_by_code'] = identity_evidence_by_code
        if qfq_preflight is not None:
            details['qfq_preflight'] = qfq_preflight

        postprocess_excluded_codes = []
        postprocess_exclusion_reasons = {}
        if result_df is not None and not result_df.empty:
            identity_columns = ('股票名称', '股票简称', '证券名称', '证券简称', '名称', 'stock_name', 'name')
            excluded_result_codes = []
            keep_rows = []
            for _, candidate in result_df.iterrows():
                code = str(candidate.get('股票代码') or '').strip()
                name = ''
                for column in identity_columns:
                    if column not in result_df.columns:
                        continue
                    value = candidate.get(column)
                    if value is None:
                        continue
                    candidate_name = str(value).strip()
                    if candidate_name and candidate_name.lower() not in {'nan', 'none', '<na>'}:
                        name = candidate_name
                        break
                rejected = current_stock_universe_rejection(code, name)
                keep_rows.append(not rejected)
                if rejected and code:
                    excluded_result_codes.append(code)
                    postprocess_exclusion_reasons[code] = rejected
            if excluded_result_codes:
                excluded_result_codes = list(dict.fromkeys(excluded_result_codes))
                postprocess_excluded_codes = list(excluded_result_codes)
                result_df = result_df.loc[keep_rows].copy().reset_index(drop=True)
                rejected_set = set(excluded_result_codes)
                params['stock_codes'] = [code for code in params.get('stock_codes') or []
                                         if str(code).strip() not in rejected_set]
                params['candidate_requested_codes_normalized'] = [
                    code for code in params.get('candidate_requested_codes_normalized') or []
                    if str(code).strip() not in rejected_set
                ]
                params['excluded_stock_codes'] = list(dict.fromkeys(
                    [*(params.get('excluded_stock_codes') or []), *excluded_result_codes]
                ))
                if isinstance(details, dict):
                    for bucket in ('passed', 'failed'):
                        if isinstance(details.get(bucket), dict):
                            for code in excluded_result_codes:
                                details[bucket].pop(code, None)
                _append_job_log(
                    job_id,
                    f"名称核验发现范围外或 ST 股票，已从后续批量研判、日线复核和推荐中排除 {len(excluded_result_codes)} 只",
                )

        # Build standalone evidence, risk, heat, and market-context outputs.
        # This path intentionally does not combine them into a review score.
        if result_df is not None and not result_df.empty and not params['skip_scoring']:
            from analysis.review_context import build_review_context

            market_pulse = {"level": "unknown"}
            if not historical_review:
                try:
                    if not review_as_of:
                        raise RuntimeError('本地交易日历没有可用的最近完整交易日')
                    market_pulse = dict(MARKET_PULSE_SERVICE.payload(as_of=review_as_of))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("快速研判获取市场周期失败: %s", exc)

            try:
                from webui.services.market_seasonality_service import market_calendar_context

                calendar_anchor = history_day if historical_review else review_as_of
                calendar_effect = (
                    market_calendar_context(as_of=calendar_anchor) if calendar_anchor else {}
                )
                market_pulse['calendar_effect'] = calendar_effect
                index_as_of = (market_pulse.get('as_of') or {}).get('index')
                if (not historical_review and review_as_of and index_as_of
                        and str(index_as_of)[:10] < review_as_of):
                    stale_note = (
                        f'指数收盘数据止于 {str(index_as_of)[:10]}，'
                        f'目标完整交易日为 {review_as_of}；最新一日缺口保留，'
                        '周期分项只描述已取得的指数日线。'
                    )
                    prior_summary = str(calendar_effect.get('summary') or '').strip()
                    calendar_effect['summary'] = ' '.join(
                        part for part in (stale_note, prior_summary) if part
                    )
                if historical_review:
                    historical_regime = calendar_effect.get('historical_regime') or {}
                    market_pulse['level'] = historical_regime.get('level') or 'unknown'
                    market_pulse['as_of'] = {'index': historical_regime.get('as_of')}
                    if historical_regime.get('status') == 'insufficient_current_indices':
                        actual = historical_regime.get('as_of') or '无可用记录'
                        expected = historical_regime.get('expected_as_of') or '待核实'
                        note = f'指数覆盖不足，目标交易日 {expected}，本地最新 {actual}。'
                        calendar_effect['summary'] = ' '.join(filter(None, [note, calendar_effect.get('summary')]))
            except Exception as exc:  # noqa: BLE001 — missing month history stays visible
                logger.warning("读取历史月份效应失败: %s", exc)
                market_pulse['calendar_effect'] = {
                    'available': False, 'score': None,
                    'summary': '多年度月份数据不可用；未把固定月份涨跌假设计入评分。',
                    'event_window': '财报日期和利率变化需以公司、交易所及央行正式公告核验。',
                }

            passed_details = (details or {}).get('passed') or {}
            failed_details = (details or {}).get('failed') or {}
            for code, score_data in passed_details.items():
                assessments[str(code)] = build_review_context(score_data, market_pulse)
            for code, failure in failed_details.items():
                full_result = failure.get('full_result') if isinstance(failure, dict) else None
                if isinstance(full_result, dict):
                    assessments[str(code)] = build_review_context(full_result, market_pulse)

            # The new review is performed for every candidate in the explicit
            # market scan. No old composite score is used to gate or rank sectors.
            expansion_codes = [str(code).strip() for code in params.get('market_expansion_codes') or []
                               if str(code).strip()]
            batch_size = 50
            scan_completed_count = int(getattr(stats, 'completed_stocks', 0) or 0)
            for offset in range(0, len(expansion_codes), batch_size):
                batch_codes = expansion_codes[offset:offset + batch_size]
                if not batch_codes:
                    continue
                processor_requested_codes.extend(batch_codes)
                _append_job_log(
                    job_id,
                    f"沪深全市场行情快照 {params.get('market_screen_count', 0)} 只，初筛候选 "
                    f"{params.get('market_candidate_count', 0)} 只；开始完整研判第 "
                    f"{offset // batch_size + 1} 批（{len(batch_codes)} 只）",
                )
                expansion_processor = BatchProcessor(
                    max_concurrent=params['max_concurrent'],
                    collection_timeout=params['collection_timeout'],
                    scoring_timeout=params['scoring_timeout'],
                    enable_progress_bar=False,
                    allow_market_fetch=False,
                    scoring_run_id=f"{job_id}-exp-{offset // batch_size + 1}",
                    market_observation_cutoff_at=getattr(processor, 'market_observation_cutoff_at', None),
                    market_observation_trade_date=getattr(processor, 'market_observation_trade_date', None),
                    local_snapshot_only=True,
                )
                expansion_processor.set_progress_callback(
                    lambda message: _append_job_log(job_id, message)
                )
                expanded_df, expanded_details, expanded_stats = asyncio.run(expansion_processor.process_batch(
                    batch_codes,
                    data_types=params['data_types'],
                    filter_strategy=params['filter_strategy'],
                    skip_scoring=params['skip_scoring'],
                ))
                if market_scan:
                    scan_completed_count += int(getattr(expanded_stats, 'completed_stocks', 0) or 0)
                    candidate_count = int(market_scan.get('candidate_count') or scan_completed_count)
                    scan_progress['processed_stock_count'] = min(scan_completed_count, candidate_count)
                    scan_progress['phase'] = 'analysis_running'
                    _update_job(job_id, progress=scan_progress)
                if expanded_df is None or expanded_df.empty:
                    _append_job_log(job_id, "本批沪深候选未返回可分析结果")
                    continue
                result_df = pd.concat([result_df, expanded_df], ignore_index=True)
                if not isinstance(details, dict):
                    details = {}
                details.setdefault('passed', {}).update((expanded_details or {}).get('passed') or {})
                details.setdefault('failed', {}).update((expanded_details or {}).get('failed') or {})
                for code, score_data in ((expanded_details or {}).get('passed') or {}).items():
                    assessments[str(code)] = build_review_context(score_data, market_pulse)
                for code, failure in ((expanded_details or {}).get('failed') or {}).items():
                    full_result = failure.get('full_result') if isinstance(failure, dict) else None
                    if isinstance(full_result, dict):
                        assessments[str(code)] = build_review_context(full_result, market_pulse)
                if stats and expanded_stats:
                    for field in ('total_stocks', 'completed_stocks', 'failed_stocks', 'collection_success',
                                  'collection_failed', 'collection_complete_success', 'collection_partial',
                                  'collection_no_data', 'scoring_passed', 'scoring_failed', 'scoring_errors'):
                        setattr(stats, field, int(getattr(stats, field, 0)) + int(getattr(expanded_stats, field, 0)))
                    stats.elapsed_seconds = float(stats.elapsed_seconds or 0) + float(expanded_stats.elapsed_seconds or 0)
                    stats.avg_time_per_stock = (
                        stats.elapsed_seconds / stats.completed_stocks if stats.completed_stocks else 0
                    )
                    stats.end_time = expanded_stats.end_time
                _append_job_log(
                    job_id,
                    f"本批完整研判完成：新增分析 {len(expanded_df)} 只，累计分析 {len(result_df)} 只；继续扫描剩余候选",
                )
            _append_job_log(
                job_id,
                batch_review_completion_message(
                    market_scan,
                    len(result_df) if result_df is not None else 0,
                ),
            )
        # Freeze every requested unit before serial diagnostics. Recommendation
        # filters and display limits never determine this denominator.
        if not isinstance(details, dict):
            details = {}
        from webui.services.daily_review_batch_service import DailyReviewBatchService
        daily_reviews = None
        execution_codes = list(dict.fromkeys(
            str(value).strip() for value in (
                result_df['股票代码'].tolist()
                if result_df is not None and '股票代码' in result_df.columns else []
            ) if str(value).strip()
        ))
        requested_daily_codes = list(dict.fromkeys([
            *(params.get('candidate_requested_codes_normalized') or params['stock_codes']),
            *execution_codes,
        ]))
        blocked_daily_reason = (
            'historical_candidate_requires_point_in_time_snapshot'
            if params.get('history_start') or params.get('history_end') or params.get('pit_mode')
            else 'collection_only_mode' if params.get('skip_scoring') else None
        )
        try:
            daily_service = build_review_orchestration_service()

            def _publish_daily_review_progress(value):
                if not isinstance(value, dict):
                    return
                progress = {
                    "kind": "watchlist_daily_forecast",
                    "phase": str(value.get("phase") or "formal_prediction"),
                    "processed_stock_count": int(value.get("processed_stock_count") or 0),
                    "total_stock_count": int(value.get("total_stock_count") or len(requested_daily_codes)),
                }
                for key in ("last_code", "last_status", "last_reason"):
                    if isinstance(value.get(key), str) and value[key]:
                        progress[key] = value[key]
                _update_job(job_id, progress=progress)

            daily_reviews = DailyReviewBatchService(
                daily_service.repository, daily_service.run_review,
                candidate_model_snapshot_id=daily_service.candidate_model_snapshot_id,
            ).run(
                cohort_id='daily-batch-' + str(job_id), codes=requested_daily_codes,
                executable_codes=execution_codes,
                submitted_codes=[str(code) for code in (
                    params.get('candidate_requested_codes_raw') or requested_daily_codes)],
                blocked_reason=blocked_daily_reason,
                market_input_refs=_batch_market_input_refs(details),
                enforce_market_input_freeze=not bool(blocked_daily_reason),
                progress_callback=_publish_daily_review_progress,
            )
            details['daily_reviews'] = daily_reviews
            _append_job_log(job_id, '日线候选逐只归档完成：' + json.dumps(daily_reviews['counts'], ensure_ascii=False))
        except Exception as exc:
            logger.exception('批量日线候选归档失败')
            details['daily_review_error'] = {
                'status': 'persistence_or_protocol_failed', 'error_type': type(exc).__name__,
                'cohort_id': 'daily-batch-' + str(job_id),
                'requested_count': len(requested_daily_codes),
            }
            _append_job_log(job_id, '日线候选归档未完成；保留已有记录，请查看任务日志。')

        if result_df is not None and not result_df.empty and not params['skip_scoring']:
            details['review_contexts'] = assessments
            short_review_started = time.monotonic()
            _append_job_log(
                job_id,
                f"正在逐股复核短线行情、风险与准入并生成报告：0/{len(result_df)}。",
            )

            def _publish_short_review_progress(value):
                if not isinstance(value, dict):
                    return
                completed = int(value.get("processed_stock_count") or 0)
                total = int(value.get("total_stock_count") or len(result_df))
                progress = {
                    **scan_progress,
                    "kind": "watchlist_daily_forecast",
                    "phase": "short_term_review",
                    "processed_stock_count": completed,
                    "total_stock_count": total,
                    "elapsed_seconds": round(max(0.0, time.monotonic() - short_review_started), 1),
                }
                for key in ("last_code", "last_status"):
                    if value.get(key):
                        progress[key] = str(value[key])
                _update_job(job_id, progress=progress)
                _append_job_log(
                    job_id,
                    f"逐股短线行情/准入复核 {completed}/{total}："
                    f"{progress.get('last_code') or '准备中'} {progress.get('last_status') or '处理中'}。",
                )

            review_rows, passed_count = _stocks_from_result_df(
                result_df, details=details,
                stock_names=params.get('stock_names'),
                market_pulse=market_pulse,
                review_mode=review_mode,
                identity_evidence_by_code=identity_evidence_by_code,
                market_observation_cutoff_at=getattr(processor, 'market_observation_cutoff_at', None),
                progress_callback=_publish_short_review_progress,
            )
            _append_job_log(
                job_id,
                f"逐股短线行情/准入复核与报告生成完成：{len(review_rows)}/{len(result_df)}，"
                f"正式准入 {passed_count}；用时 {time.monotonic() - short_review_started:.1f} 秒。",
            )
            review_by_code = {
                str(stock.get('code') or ''): stock for stock in review_rows
                if isinstance(stock, dict) and stock.get('code')
            }
            admission_by_code = {}
            for row_index, row in result_df.iterrows():
                code = str(row.get('股票代码') or '').strip()
                if not code:
                    continue
                context = assessments.get(code) or {}
                stock = review_by_code.get(code) or {}
                admission = stock.get('admission') or {}
                admission_by_code[code] = (None, admission)
                result_df.at[row_index, '市场周期'] = context.get('market_regime_label', '未知')
                result_df.at[row_index, '市场周期依据'] = context.get('market_cycle_detail', '')
                result_df.at[row_index, '风险分(规则)'] = context.get('risk')
                result_df.at[row_index, '风险等级'] = context.get('risk_band', '未知')
                result_df.at[row_index, '主要风险因子'] = '、'.join(
                    factor.get('name', '') for factor in context.get('risk_factors', [])
                    if isinstance(factor, dict) and factor.get('name')
                ) or ('风险信号不足' if context.get('risk') is None else '未触发规则风险')
                heat = context.get('short_heat') or {}
                result_df.at[row_index, '短线热度等级'] = heat.get('level', '数据不足')
                result_df.at[row_index, '短线热度依据'] = '；'.join(
                    [*(heat.get('heat_evidence') or []),
                     *(item.get('detail', '') for item in heat.get('fade_evidence', [])
                       if isinstance(item, dict))]
                ) or heat.get('summary', '短线热度数据不足。')
                result_df.at[row_index, '短线热度拦截'] = bool(heat.get('block_recommendation'))
                if admission:
                    result_df.at[row_index, '研判结论'] = admission.get('label') or '研判状态待核验'
                    result_df.at[row_index, '研判未达标原因'] = '；'.join(admission.get('reasons') or [])

            retired_score_columns = (
                '综合评分', '评级', '研判分(未校准)', '部分研判分(可用分项)',
                '部分研判有效权重(%)', '70/20/10评分状态', '70/20/10评分合同版本',
                '70/20/10分项覆盖', '70/20/10缺失分项', '70/20/10有效权重',
                '70/20/10可比组ID', '正式因子发布状态', '正式因子发布说明',
                '研判原分', '获批因子修正量', '评分证据状态', '评分证据说明',
                '信息情绪分', '技术分', '技术分项', '技术审查提示',
                '研判覆盖率', '加权覆盖率(%)', '5日上涨概率(历史)',
                '5日下跌概率(历史)', '5日平盘概率(历史)', '方向命中参考(历史)',
                '概率历史样本数', '概率样本口径', '方向历史诊断',
            )
            result_df = result_df.drop(columns=list(retired_score_columns), errors='ignore')
            _sync_review_rows_from_final_result_df(review_rows, result_df, details)
            _append_job_log(
                job_id,
                '短线研判、正式预测与风险上下文已分别整理；旧综合评分和同分历史样本链路已停用。',
            )
        csv_path = None
        json_path = None
        if result_df is not None:
            csv_path, json_path = processor.save_results(
                result_df,
                details,
                output_dir=str(RESULTS_DIR),
                run_context={
                    'job_id': job_id,
                    'started_at': batch_started_at,
                    'request': {
                        'stock_codes': submitted_codes,
                        'market_expansion_codes': expansion_codes,
                        'data_types': params.get('data_types'),
                        'filter_strategy': params.get('filter_strategy'),
                        'skip_scoring': params.get('skip_scoring'),
                        'history_start': params.get('history_start'),
                        'history_end': params.get('history_end'),
                        'pit_mode': params.get('pit_mode'),
                        'pit_decision_at': params.get('pit_decision_at'),
                        'pit_feature_cutoff_at': params.get('pit_feature_cutoff_at'),
                        'max_concurrent': params.get('max_concurrent'),
                        'collection_timeout': params.get('collection_timeout'),
                        'scoring_timeout': params.get('scoring_timeout'),
                    },
                    'submitted_codes': submitted_codes,
                    'normalized_requested_codes': all_codes,
                    'executable_codes': processor_requested_codes,
                    'excluded_codes': rejected_codes,
                    'preflight_exclusion_reasons': preflight_exclusion_reasons,
                    'unverified_codes': unverified_codes,
                    'unverified_reasons': unverified_reasons,
                    'postprocess_excluded_codes': postprocess_excluded_codes,
                    'postprocess_exclusion_reasons': postprocess_exclusion_reasons,
                    'market_pulse': market_pulse,
                },
            )

        from webui.services.market_scan_accounting import (
            account_market_review, candidate_manifest_status, market_input_coverage, may_publish_market_scan,
        )
        scan_accounting = account_market_review(
            all_codes,
            params.get('market_screen_codes') or [],
            result_df.to_dict('records') if result_df is not None else [],
            [row['code'] for row in review_rows if (row.get('admission') or {}).get('eligible') is True],
        )
        scan_inputs = market_input_coverage(params.get('market_screen_codes') or [], qfq_preflight
        ) if 'market_screen_codes' in params else None
        # Use the same provenance-checked short-term payload shown on the page
        # for recommendation admission. Candidate rows without that result must
        # never be passed as if they had completed the review.
        publish_scan = may_publish_market_scan(
            market_scan, scan_accounting, candidate_codes=params.get('market_screen_codes'),
            input_coverage=scan_inputs,
        )
        if params.get('scan_scope') == 'full_market' and not market_scan:
            publish_scan = False
        if market_scan.get('status') == 'complete' and not (
            market_scan.get('local_snapshot_id') and market_scan.get('local_roster_snapshot_id')
            and market_scan.get('observation_cutoff_at')
            and market_scan.get('local_identity_snapshot_id')
            and market_scan.get('review_identity_snapshot_id')
            and identity_acquisition_summary.get('local_snapshot_id') == market_scan['review_identity_snapshot_id']
        ):
            publish_scan = False
        if params.get('update_recommendations') and publish_scan:
            try:
                push_rows = review_rows
                if market_scan.get('status') == 'complete':
                    screened_set = set(params.get('market_screen_codes') or [])
                    push_rows = [row for row in review_rows if row.get('code') in screened_set]
                push_result = STOCK_PUSH_SERVICE.promote_assessed(
                    push_rows, batch_id=str(job_id), force=bool(params.get("manual_scan")),
                    scanned_count=(scan_accounting['candidate_scored_count'] if market_scan.get('status') == 'complete'
                                   else scan_accounting['scored_count']),
                    replace_snapshot=params.get('scan_scope') == 'full_market',
                    fallback_candidates=(push_rows if params.get("market_expansion_codes") else None),
                    scan_scope=str(params.get('scan_scope') or (
                        'full_market' if params.get('market_expansion_codes') else 'submitted_batch'
                    )),
                    review_mode=review_mode,
                    config=STOCK_PUSH_SERVICE.get_config() if hasattr(STOCK_PUSH_SERVICE, "get_config") else None,
                )
                if push_result.get('enabled'):
                    if params.get('market_expansion_codes'):
                        refresh_label = (
                            '当前页面候选复核快照' if params.get('scan_scope') == 'existing_page_candidates'
                            else '全市场研判快照'
                        )
                        _append_job_log(
                            job_id,
                            f"{refresh_label}已更新：本轮正式验证准入 {push_result.get('qualified_count', 0)} 只，"
                            f"正式推荐榜 {push_result.get('slot_count', 0)} 只，研究观察候选 {len(push_result.get('fallback_items', []))} 只",
                        )
                    else:
                        _append_job_log(
                            job_id,
                            f"推荐榜更新完成：正式验证准入 {push_result.get('qualified_count', 0)} 只，"
                            f"当前正式推荐 {push_result.get('slot_count', 0)} 只",
                        )
            except Exception as exc:  # noqa: BLE001 — 榜单更新故障不能使分析任务失败
                logger.warning("研判推荐榜更新失败: %s", exc)
                _append_job_log(job_id, "推荐榜暂不可用，研判结果已正常保存")
        stock_names = {}
        if result_df is not None and not result_df.empty:
            name_column = next((column for column in ('股票名称', '股票简称', '证券名称', '名称')
                                if column in result_df.columns), None)
            if name_column:
                stock_names = {
                    str(row.get('股票代码') or '').strip(): str(row.get(name_column) or '').strip()
                    for _, row in result_df.iterrows()
                    if str(row.get('股票代码') or '').strip()
                }
        from webui.services.daily_candidate_slot_service import build_daily_candidate_slot

        daily_candidate_slots = []
        daily_review_map = (daily_reviews.get('by_code') or {}) if isinstance(daily_reviews, dict) else {}
        daily_manifest = daily_reviews.get('manifest') if isinstance(daily_reviews, dict) else {}
        frozen_codes = daily_manifest.get('codes') if isinstance(daily_manifest, dict) else None
        slot_codes = frozen_codes if isinstance(frozen_codes, list) else requested_daily_codes
        raw_daily_review_error = details.get('daily_review_error') if isinstance(details, dict) else None
        daily_review_error = raw_daily_review_error if isinstance(raw_daily_review_error, dict) else {}

        # Fill names from the batch output first, then existing in-memory quote caches.
        # Do not make one live quote request per requested stock just to render labels.
        cached_stock_names = {}
        for cache_key, quote in (market_state.get('real_data_cache') or {}).items():
            if not isinstance(quote, dict):
                continue
            cache_code = ''.join(character for character in str(cache_key) if character.isdigit())
            cache_name = str(quote.get('name') or '').strip()
            if len(cache_code) == 6 and cache_name and cache_name.lower() not in {'nan', 'none', 'unknown', '未知'}:
                cached_stock_names.setdefault(cache_code, cache_name)
        for stock in market_state.get('stocks', []) or []:
            if not isinstance(stock, dict):
                continue
            stock_code = ''.join(character for character in str(stock.get('code') or '') if character.isdigit())
            stock_name = str(stock.get('name') or '').strip()
            if len(stock_code) == 6 and stock_name and stock_name.lower() not in {'nan', 'none', 'unknown', '未知'}:
                cached_stock_names.setdefault(stock_code, stock_name)
        if result_df is not None and not result_df.empty:
            name_column = next((column for column in ('股票名称', '股票简称', '证券名称', '名称')
                                if column in result_df.columns), None)
            if name_column:
                for _, row in result_df.iterrows():
                    stock_code = str(row.get('股票代码') or '').strip()
                    stock_name = str(row.get(name_column) or '').strip()
                    if stock_code and stock_name and stock_name.lower() not in {'nan', 'none', 'unknown', '未知'}:
                        cached_stock_names[stock_code] = stock_name

        # Reuse the batch's already validated security-name map for daily slots.
        # Some scorer result rows only carry a code, which otherwise leaves the
        # corresponding page card at "名称待获取" despite a verified name.
        for stock_code, stock_name in stock_names.items():
            normalized_code = ''.join(character for character in str(stock_code) if character.isdigit())
            normalized_name = str(stock_name or '').strip()
            if (len(normalized_code) == 6 and normalized_name
                    and normalized_name != normalized_code
                    and normalized_name.lower() not in {'nan', 'none', 'unknown', '未知', '名称待获取'}):
                cached_stock_names.setdefault(normalized_code, normalized_name)

        for stock in review_rows:
            code = stock.get('code')
            name = str(stock.get('name') or '').strip()
            if code and name and name != code and name.lower() not in {
                'nan', 'none', 'unknown', '未知', '名称待获取',
            }:
                cached_stock_names.setdefault(code, name)

        for code in slot_codes:
            item = daily_review_map.get(code) or {}
            daily_candidate_slots.append(build_daily_candidate_slot(
                code, cached_stock_names.get(code), item, daily_review_error,
            ))
        result = {
            'rows': int(len(result_df)) if result_df is not None else 0,
            'requested_count': len(all_codes),
            'reviewed_count': sum(bool((stock.get('short_term_data_driven') or {}).get('action_summary')) for stock in review_rows),
            'auto_load_three_day': (
                bool(review_rows)
                and len(review_rows) <= 5
                and not bool(params.get('market_expansion_codes'))
            ),
            'statistics': stats.to_dict() if stats else {},
            'csv_path': str(csv_path) if csv_path else '',
            'json_path': str(json_path) if json_path else '',
            'csv_url': _report_url(csv_path) if csv_path else None,
            'json_url': _report_url(json_path) if json_path else None,
            'stocks': review_rows,
            'passed_count': passed_count,
            'stocks_truncated': (int(len(result_df)) if result_df is not None else 0) > len(review_rows),
            'market_sector_triage': sector_triage,
            'daily_candidate_slots': daily_candidate_slots,
            'daily_candidate_cohort': {
                'cohort_id': daily_reviews['manifest']['cohort_id'],
                'manifest_sha256': daily_reviews['manifest']['manifest_sha256'],
                'counts': daily_reviews['counts'],
            } if daily_reviews else None,
            'daily_review_error': details.get('daily_review_error'),
            'qfq_preflight': details.get('qfq_preflight'),
            'identity_snapshot_reason': identity_acquisition_summary.get('reason'),
        }
        diagnostic_ledger = _persist_diagnostic_review_run(
            job_id=job_id, job_record=job_record, params=params,
            candidate_codes=all_codes, review_rows=review_rows,
            qfq_preflight=qfq_preflight,
            identity_summary=identity_acquisition_summary,
            review_as_of=review_as_of, input_cutoff_at=review_cutoff,
            review_mode=review_mode,
        )
        result['diagnostic_review_ledger'] = diagnostic_ledger
        scoped_db_path = None
        formal_account_id = None
        formal_round_id = None
        formal_status = {}
        try:
            from analysis.formal_validation_ledger import get_status
            from data_store.connection import db_path as current_scoped_db_path
            from webui.services.user_context import current_user_id

            scoped_db_path = current_scoped_db_path()
            formal_account_id = str(current_user_id() or 'legacy')
            formal_status = get_status(scoped_db_path, account_id=formal_account_id)
            formal_round_id = str(formal_status.get('active_round_id') or '')
        except Exception as exc:  # noqa: BLE001 — formal ledger remains a side channel
            logger.warning("Formal candidate scope unavailable: %s", type(exc).__name__)
        formal_candidate_evidence = None
        if _formal_validation_round_is_registered(formal_status):
            try:
                formal_candidate_evidence = _build_formal_candidate_evidence(
                    candidate_codes=all_codes,
                    result_df=result_df,
                    details=details,
                    qfq_preflight=qfq_preflight,
                    identity_evidence_by_code=identity_evidence_by_code,
                    identity_summary=identity_acquisition_summary,
                    signal_date=review_as_of,
                    review_rows=review_rows,
                    account_id=formal_account_id,
                    round_id=formal_round_id,
                    review_job_id=str(job_id),
                    input_cutoff_at=review_cutoff,
                    db_path=scoped_db_path,
                )
                result['formal_validation_freeze'] = _formal_validation_freeze_receipt(
                    review_as_of=review_as_of,
                    input_cutoff_at=review_cutoff,
                    candidate_evidence=formal_candidate_evidence,
                )
            except Exception as exc:  # noqa: BLE001 — formal ledger is a side channel
                logger.warning("Formal candidate projection unavailable: %s", type(exc).__name__)
                result['formal_validation_freeze'] = {
                    'ok': False, 'status': 'blocked',
                    'reason': 'formal_candidate_projection_failed',
                    'error_type': type(exc).__name__, 'formal_write': False,
                }
        else:
            result['formal_validation_freeze'] = {
                'ok': False, 'status': 'not_started',
                'reason': 'preregistration_missing_or_binding_blocked',
                'blockers': formal_status.get('blockers') or ['preregistration_missing'],
                'formal_write': False,
            }
        if diagnostic_ledger.get('ok'):
            _append_job_log(
                job_id,
                f"本次研判已写入诊断留痕：{diagnostic_ledger.get('candidate_count', 0)} 只；"
                "记录不参与准入或正式研究统计。",
            )
        else:
            _append_job_log(
                job_id,
                f"诊断留痕未完整保存（{diagnostic_ledger.get('reason') or diagnostic_ledger.get('status') or 'unknown'}）；"
                "当前研判结果不受影响。",
            )
        if market_scan:
            market_scan_result = dict(market_scan)
            market_scan_result['processed_stock_count'] = scan_accounting['scored_count']
            market_scan_result['review_accounting'] = scan_accounting
            market_scan_result['candidate_input_coverage'] = scan_inputs
            market_scan_result['candidate_manifest_status'] = candidate_manifest_status(
                market_scan, params.get('market_screen_codes'),
            )
            market_scan_result['review_status'] = ('complete' if scan_accounting['candidate_complete']
                else 'partial_or_failed')
            market_scan_result['recommendation_snapshot_replaced'] = bool(
                params.get('scan_scope') == 'full_market' and market_scan.get('status') == 'complete'
                and publish_scan and locals().get('push_result', {}).get('enabled'))
            market_scan_result['phase'] = 'analysis_finished'
            result['market_scan'] = market_scan_result
            scan_progress.update(market_scan_result)
            _update_job(job_id, progress=scan_progress)
        if params.get('_eod_review'):
            from webui.services.eod_portfolio_review import receipts
            result['sample_receipts'] = receipts(params['_eod_review']['codes'], daily_review_map)
            result['sample_receipts'].update({code: {'reason': reason} for code, reason in eod_blocked.items()})
        if params.get('save_prediction_history'):
            snapshot = {
                'rows': result['rows'],
                'stocks': review_rows,
                'passed_count': passed_count,
                'stocks_truncated': result['stocks_truncated'],
                'market_sector_triage': sector_triage,
            }
            record = PREDICTION_HISTORY_SERVICE.save(
                job_id=job_id,
                result=_json_safe(snapshot),
                start_date=params.get('history_start'),
                end_date=params.get('history_end'),
                created_at=datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
            )
            result['history_id'] = record['id']
        _append_job_log(job_id, f"批量分析完成：已分析 {result['rows']} 只，通过 {passed_count} 只")
        _update_job(
            job_id,
            status='finished',
            finished_at=datetime.datetime.now().isoformat(),
            progress={**scan_progress, 'phase': 'finished'},
            result=_json_safe(result),
        )
    except Exception as exc:
        _append_job_log(job_id, f'批量分析失败: {exc}')
        _update_job(
            job_id,
            status='failed',
            finished_at=datetime.datetime.now().isoformat(),
            progress={**scan_progress, 'phase': 'failed'},
            error=str(exc),
        )


def _run_pattern_refresh_job(job_id, params):
    _update_job(job_id, status='running', started_at=datetime.datetime.now().isoformat())
    _append_job_log(job_id, '开始刷新形态指纹库')
    try:
        def log_cb(message):
            _append_job_log(job_id, message)

        result = PATTERN_SEARCH_SERVICE.refresh_fingerprints(params, progress_callback=log_cb)
        _append_job_log(
            job_id,
            f"刷新完成: 总数 {result['total']} 成功 {result['succeeded']} 失败 {result['failed']}"
        )
        _update_job(
            job_id,
            status='finished',
            finished_at=datetime.datetime.now().isoformat(),
            result=result,
        )
    except Exception as exc:
        _append_job_log(job_id, f'指纹刷新失败: {exc}')
        _update_job(
            job_id,
            status='failed',
            finished_at=datetime.datetime.now().isoformat(),
            error=str(exc),
        )


def _run_capital_backfill_job(job_id, params):
    """后台回填资金榜单(主力净流入榜 moneyflow + 龙虎榜 dragon_tiger),最近 N 个交易日。"""
    _update_job(job_id, status='running', started_at=datetime.datetime.now().isoformat())
    days = int(params.get('days') or 30)
    kinds = tuple(params.get('kinds') or ('moneyflow', 'dragon_tiger'))
    _append_job_log(job_id, f'开始回填资金榜单 最近 {days} 个交易日 ({", ".join(kinds)})')
    try:
        summary = CAPITAL_RANKINGS_SERVICE.backfill(kinds=kinds, days=days)
        from webui.services.capital_rankings_service import backfill_outcome
        outcome = backfill_outcome(summary)
        parts = [
            f"{k} {s.get('ok_dates', 0)}/{s.get('dates', 0)}日 {s.get('rows', 0)}行"
            + (f" 机构席位{s.get('inst_rows')}行" if s.get('inst_rows') else "")
            + (f" 跳过已存在{s.get('skipped_dates')}日" if s.get('skipped_dates') else "")
            for k, s in summary.items()
        ]
        if not outcome['ok']:
            # 全部 0 行且有错误(最常见:Tushare Token 无效 / 缺失)→ 标记失败并显形,
            # 不再静默成「回填完成」让用户对着「暂无数据」一脸懵。
            msg = '; '.join(outcome['errors']) or '未获取到任何数据(请检查 Tushare Token)'
            _append_job_log(job_id, '回填失败: ' + msg)
            _update_job(
                job_id,
                status='failed',
                finished_at=datetime.datetime.now().isoformat(),
                error=msg,
                result=summary,
            )
            return
        _append_job_log(job_id, '回填完成: ' + '; '.join(parts))
        if outcome['errors']:
            _append_job_log(job_id, '部分日期失败: ' + '; '.join(outcome['errors']))
        _update_job(
            job_id,
            status='finished',
            finished_at=datetime.datetime.now().isoformat(),
            result=summary,
        )
    except Exception as exc:
        _append_job_log(job_id, f'资金榜单回填失败: {exc}')
        _update_job(
            job_id,
            status='failed',
            finished_at=datetime.datetime.now().isoformat(),
            error=str(exc),
        )


# ----------------------------------------------------------------------------
# 形态指纹库：收盘后自动重建（A 股「隔日快照」问题的服务端兜底）
#   指纹库是隔日冻结的 SQLite 快照，过去只能手动点「刷新」。这里加一个守护线程：
#   工作日收盘整理后若发现快照仍是旧交易日，且无刷新任务在跑，则自动触发重建。
# ----------------------------------------------------------------------------
pattern_autorefresh_thread = None
pattern_autorefresh_lock = threading.Lock()


def _parse_after_close(raw):
    """'15:30' → datetime.time(15,30)；非法值回退 15:30（给收盘后数据整理留足时间）。"""
    try:
        hh, mm = str(raw or '').strip().split(':', 1)
        return datetime.time(hour=int(hh), minute=int(mm))
    except (ValueError, AttributeError, TypeError):
        return datetime.time(hour=15, minute=30)


def _expected_pattern_snapshot_date(now, after_close):
    """最近一个『应已生成指纹』的交易日（粗口径：仅按工作日，不查节假日历）。

    - 工作日且已过收盘整理时刻 → 今天
    - 否则回退到最近的上一个工作日（跨过周末）
    偶发法定节假日会多触发一次重建（无害：拿到的就是最近交易日数据，快照日期随之对齐）。
    """
    today = now.date()
    if today.weekday() < 5 and now.time() >= after_close:
        return today
    probe = today - datetime.timedelta(days=1)
    while probe.weekday() >= 5:  # 5=周六 6=周日
        probe -= datetime.timedelta(days=1)
    return probe


def _pattern_refresh_in_flight():
    """是否已有形态指纹刷新任务在队列/运行中（避免自动调度与手动刷新重复触发）。"""
    try:
        for job in JOB_STORE.list_by_status(('queued', 'running'), limit=50):
            if job.get('type') == 'pattern_refresh':
                return True
    except Exception:  # noqa: BLE001 — 查询失败时按『无在跑任务』处理，最坏多跑一次
        return False
    return False


def _pattern_autorefresh_loop(after_close, interval):
    time.sleep(20)  # 冷启动让位：后端刚拉起时别和首屏请求抢指纹库读
    while True:
        try:
            now = datetime.datetime.now()
            expected = _expected_pattern_snapshot_date(now, after_close)
            current = None
            snapshot_raw = PATTERN_SEARCH_SERVICE.status().get('snapshot_date')
            if snapshot_raw:
                try:
                    current = datetime.date.fromisoformat(snapshot_raw)
                except (ValueError, TypeError):
                    current = None
            if (current is None or current < expected) and not _pattern_refresh_in_flight():
                print(f"[pattern-autorefresh] 指纹库快照={current} < 期望={expected}，自动触发重建")
                JOB_SERVICE.start(
                    "pattern_refresh",
                    PATTERN_SEARCH_SERVICE.refresh_params({}),
                    _run_pattern_refresh_job,
                )
        except Exception as exc:  # noqa: BLE001 — 守护线程绝不能因偶发错误退出
            print(f"[pattern-autorefresh] 调度循环异常: {exc}")
        time.sleep(interval)


def start_pattern_autorefresh():
    """启动『收盘后自动重建形态指纹库』守护线程（进程内只启一次）。

    环境变量：
    - KRONOS_DISABLE_PATTERN_AUTOREFRESH=1   关闭自动重建
    - KRONOS_PATTERN_REFRESH_AFTER=15:30     收盘整理时刻（默认 15:30）
    - KRONOS_PATTERN_REFRESH_INTERVAL=1800   轮询间隔秒（默认 1800，最低 60）
    """
    global pattern_autorefresh_thread
    flag = os.environ.get("KRONOS_DISABLE_PATTERN_AUTOREFRESH", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        print("[pattern-autorefresh] 已被 KRONOS_DISABLE_PATTERN_AUTOREFRESH 关闭")
        return None
    with pattern_autorefresh_lock:
        if pattern_autorefresh_thread and pattern_autorefresh_thread.is_alive():
            return pattern_autorefresh_thread
        after_close = _parse_after_close(os.environ.get("KRONOS_PATTERN_REFRESH_AFTER", "15:30"))
        try:
            interval = float(os.environ.get("KRONOS_PATTERN_REFRESH_INTERVAL", "1800"))
        except (TypeError, ValueError):
            interval = 1800.0
        interval = max(60.0, interval)
        pattern_autorefresh_thread = threading.Thread(
            target=_pattern_autorefresh_loop,
            args=(after_close, interval),
            daemon=True,
        )
        pattern_autorefresh_thread.start()
        print(f"[pattern-autorefresh] 已启动：收盘 {after_close.strftime('%H:%M')} 后自动重建，轮询 {int(interval)}s")
        return pattern_autorefresh_thread


# ----------------------------------------------------------------------------
# 模拟盘 EOD：收盘后自动复盘
#   工作日收盘整理后,若当日有持仓/成交,自动撮合补算 pending 单、按收盘价盯市权益、
#   生成当日复盘 markdown(results_dir/paper_review_YYYY-MM-DD.md)。一天只跑一次。
# ----------------------------------------------------------------------------
paper_eod_thread = None
paper_eod_lock = threading.Lock()
_paper_eod_last_date = None


def _paper_eod_market_env():
    """复盘的市场环境文本:复用最新机会挖掘报告已算好的 market_env(best-effort)。"""
    try:
        env = _load_latest_opportunities().get('market_env')
        if env and '暂无' not in env and '失败' not in env:
            return env
    except Exception:  # noqa: BLE001 — 市场环境只是装饰,取不到不影响复盘
        pass
    return None


def run_paper_eod(date=None):
    """执行一次模拟盘 EOD(撮合补算 + 盯市 + 当日复盘 markdown)。

    供守护线程与 /api/paper/settle 复用;返回 PaperTradingService.run_eod(...) 结果。
    复盘完成后联动:① 自动跟单到期检查(持有 N 个交易日后挂次日开盘卖单);
    ② 当日有持仓/成交时把「复盘完成 + 盈亏/胜率摘要」写入应用内通知事件。"""
    result = PAPER_TRADING_SERVICE.run_eod(
        date=date,
        market_env_text=_paper_eod_market_env(),
        results_dir=str(RESULTS_DIR),
    )
    try:
        result['auto_follow'] = AUTO_FOLLOW_SERVICE.process_eod(result.get('date'))
    except Exception as exc:  # noqa: BLE001 — 跟单收尾失败不影响复盘本身
        logger.warning(f"自动跟单 EOD 处理失败: {exc}")
    if result.get('activity'):
        try:
            stats = PAPER_TRADING_SERVICE.stats()
            equity = result.get('equity') or {}
            NOTIFICATION_EVENTS.push(
                'paper_eod',
                f"模拟盘复盘完成({result.get('date')})",
                f"当日盈亏 {float(equity.get('daily_pnl') or 0):+,.2f}"
                f" · 累计胜率 {float(stats.get('win_rate') or 0) * 100:.1f}%"
                f" · 已实现 {float(stats.get('total_realized') or 0):+,.2f}",
                payload={'date': result.get('date'), 'review_path': result.get('review_path')},
            )
        except Exception:  # noqa: BLE001
            pass
    return result


def _paper_eod_loop(after_close, interval):
    global _paper_eod_last_date
    time.sleep(25)  # 冷启动让位:别和首屏请求抢
    while True:
        try:
            now = datetime.datetime.now()
            today = now.date()
            if today.weekday() < 5 and now.time() >= after_close and _paper_eod_last_date != today:
                result = run_paper_eod(today.isoformat())
                _paper_eod_last_date = today  # 当天只跑一次(run_eod 本身对复盘文件也幂等)
                if result.get('generated'):
                    print(f"[paper-eod] 已生成当日复盘 {result.get('review_path')}")
        except Exception as exc:  # noqa: BLE001 — 守护线程绝不能因偶发错误退出
            print(f"[paper-eod] 调度循环异常: {exc}")
        time.sleep(interval)


def start_paper_eod():
    """启动『收盘后模拟盘自动复盘』守护线程(进程内只启一次)。

    环境变量：
    - KRONOS_DISABLE_PAPER_EOD=1     关闭自动复盘
    - KRONOS_PAPER_EOD_AFTER=15:30   收盘触发时刻(默认 15:30)
    - KRONOS_PAPER_EOD_INTERVAL=1800 轮询间隔秒(默认 1800,最低 60)
    """
    global paper_eod_thread
    flag = os.environ.get("KRONOS_DISABLE_PAPER_EOD", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        print("[paper-eod] 已被 KRONOS_DISABLE_PAPER_EOD 关闭")
        return None
    with paper_eod_lock:
        if paper_eod_thread and paper_eod_thread.is_alive():
            return paper_eod_thread
        after_close = _parse_after_close(os.environ.get("KRONOS_PAPER_EOD_AFTER", "15:30"))
        try:
            interval = float(os.environ.get("KRONOS_PAPER_EOD_INTERVAL", "1800"))
        except (TypeError, ValueError):
            interval = 1800.0
        interval = max(60.0, interval)
        paper_eod_thread = threading.Thread(
            target=_paper_eod_loop,
            args=(after_close, interval),
            daemon=True,
        )
        paper_eod_thread.start()
        print(f"[paper-eod] 已启动：收盘 {after_close.strftime('%H:%M')} 后自动复盘,轮询 {int(interval)}s")
        return paper_eod_thread


# ----------------------------------------------------------------------------
# 整库备份(Phase 6):导出一致性 .db 快照 / 导入(校验 → 自动备份 → 灌库 → migrate)
# ----------------------------------------------------------------------------
def export_db_snapshot():
    """生成整库 .db 快照(临时文件),返回 (路径, 下载文件名)。"""
    path = DB_BACKUP_SERVICE.export_snapshot()
    return path, Path(path).name


def import_db_snapshot(uploaded_path):
    """导入上传库:自动备份当前库到数据目录 backups/,再 backup-into-live + migrate。"""
    from data_store.connection import db_path
    backup_dir = str(Path(db_path()).parent / "backups")
    return DB_BACKUP_SERVICE.import_snapshot(uploaded_path, backup_dir=backup_dir)


def validate_db_snapshot(path):
    """校验上传库是否为合法 Kronos 库(供导入前预检/调试)。"""
    return DB_BACKUP_SERVICE.validate_db(path)


def _klines_to_ohlcv_df(klines):
    """把原始日K(Sina dict / Tencent list / CSV 串)转成 QuantitativeModels 可用的
    OHLCV DataFrame。丢弃非法/0 价行;无有效行返回 None。仅保留 open/high/low/close/
    volume 五列,其余指标由模型自行派生。"""
    rows = []
    for item in klines or []:
        try:
            if isinstance(item, dict):
                o = float(item.get('open') or 0)
                h = float(item.get('high') or 0)
                low_v = float(item.get('low') or 0)
                c = float(item.get('close') or 0)
                v = float(item.get('volume') or 0)
            elif isinstance(item, (list, tuple)) and len(item) >= 6:
                # 腾讯风格: [date, open, close, high, low, volume]
                o = float(item[1]); c = float(item[2]); h = float(item[3])
                low_v = float(item[4]); v = float(item[5])
            else:
                parts = str(item).split(',')
                if len(parts) < 6:
                    continue
                o = float(parts[1]); c = float(parts[2]); h = float(parts[3])
                low_v = float(parts[4]); v = float(parts[5])
        except (TypeError, ValueError):
            continue
        if o <= 0 or c <= 0:
            continue
        rows.append({
            'open': o,
            'high': h if h > 0 else max(o, c),
            'low': low_v if low_v > 0 else min(o, c),
            'close': c,
            'volume': v if v > 0 else 0.0,
        })
    if not rows:
        return None
    return pd.DataFrame(rows)


def _opportunity_jury_from_df(df):
    """在一段日K上跑 30 量化模型,产出「多空评审团」分值:多/空/观望票数 +
    情景概率(多/空/震荡) + 量价博弈分(0–100,50 为均衡) + 态势标签。
    与个股分析套件 30 模型口径一致(count_quant_signals)。失败/数据不足返回降级结构。"""
    from analysis.stock_analysis_suite import (
        count_quant_signals, compute_volume_price_game_score,
    )
    try:
        counts = count_quant_signals(df)
    except Exception as exc:  # noqa: BLE001
        return {'data_status': 'unavailable', 'reason': f'量化模型运行失败: {str(exc)[:80]}'}
    if counts.get('coverage_complete') is not True:
        return {
            'data_status': 'partial' if int(counts.get('total') or 0) > 0 else 'unavailable',
            'reason': '量化模型信号不完整，未将缺失信号补成观望票',
            'coverage': counts.get('signal_coverage'),
        }
    buy = int(counts['buy_signal_count'])
    sell = int(counts['sell_signal_count'])
    hold = int(counts['hold_signal_count'])
    total = int(counts['total'])
    if total <= 0:
        return {'data_status': 'unavailable', 'reason': '量化模型未产出可核验信号'}
    game = compute_volume_price_game_score(buy, total, sell)
    bullish = int(round(buy / total * 100))
    bearish = int(round(sell / total * 100))
    sideways = 100 - bullish - bearish
    neutral_ratio = max(0.0, (total - buy - sell) / total)
    if neutral_ratio >= 0.6 and 40 <= game <= 60:
        label = '观望主导'
    elif game >= 80:
        label = '强势多头'
    elif game >= 60:
        label = '震荡偏多'
    elif game > 40:
        label = '震荡'
    elif game > 20:
        label = '震荡偏空'
    else:
        label = '强势空头'
    return {
        'data_status': 'fresh',
        'game_score': game,
        'label': label,
        'buy_signal_count': buy,
        'sell_signal_count': sell,
        'hold_signal_count': hold,
        'total_models': total,
        'bullish': bullish,
        'bearish': bearish,
        'sideways': sideways,
        'source': '30 量化模型多空票数归一化',
    }


def _opportunity_stock_scores(code, name='', window_days=30, fetch_klines=None,
                              capital_summary=None):
    """投资机会挖掘·个股深度评分(懒加载,按需现算)。返回三块分值:

    - ``pattern``:同类图形「自回测」——该股最近 window_days 的形态在自身历史里
      扫描相似片段,统计前向 5/10/20 日胜率/平均收益 → 形态评分(win_rate×100)。
    - ``jury``:多空评审团——30 量化模型末根 K 多空票数 → 量价博弈分 + 情景概率。
    - ``capital``:资金榜单——主力净流入榜名次 + 龙虎榜聚合(CapitalRankingsService)。

    形态回测与评审团共用一次日K拉取(Sina 免 token);资金榜单走本地库查询。
    三者任一失败互不影响,各自降级。``fetch_klines``/``capital_summary`` 可注入以便离线单测。
    """
    from analysis.pattern_backtest import scan_series, parse_close_series, _summarise_horizon

    code = _stock_code_key(code) or str(code or '').strip()
    if not code:
        return {'ok': False, 'error': '缺少股票代码'}
    window_days = _safe_int(window_days, 30, minimum=5, maximum=120) or 30
    horizons = [5, 10, 20]
    result = {
        'ok': True,
        'code': code,
        'name': name or code,
        'window_days': window_days,
        'horizons': horizons,
    }

    if fetch_klines is None:
        try:
            from scripts.build_pattern_fingerprints import fetch_recent_klines as fetch_klines
        except Exception as exc:  # noqa: BLE001
            fetch_klines = None
            result['pattern'] = {'data_status': 'unavailable', 'reason': f'K线取数模块不可用: {exc}'}
            result['jury'] = {'data_status': 'unavailable', 'reason': 'K线取数模块不可用'}

    klines = None
    if fetch_klines is not None:
        digits = ''.join(ch for ch in code if ch.isdigit())
        sina = ('sh' if digits.startswith('6') else 'sz') + digits
        try:
            _name, klines = fetch_klines(sina, 250)
            if _name and not name:
                result['name'] = _name
        except Exception as exc:  # noqa: BLE001
            klines = None
            reason = f'日K拉取失败: {str(exc)[:80]}'
            result['pattern'] = {'data_status': 'unavailable', 'reason': reason}
            result['jury'] = {'data_status': 'unavailable', 'reason': reason}

    # ── 形态回测(自回测)─────────────────────────────────────────
    if klines is not None and 'pattern' not in result:
        closes = parse_close_series(klines)
        need = window_days + max(horizons) + 2
        if len(closes) < need:
            result['pattern'] = {
                'data_status': 'unavailable',
                'reason': f'历史数据不足(需 ≥{need} 个交易日,当前 {len(closes)})',
            }
        else:
            query = closes[-window_days:]
            samples = scan_series(closes, query, window_days=window_days, horizons=horizons)
            per_h = {}
            for h in horizons:
                rets = [s['returns'][h] for s in samples if h in s.get('returns', {})]
                per_h[str(h)] = _summarise_horizon(h, rets)
            primary = per_h.get('10') or per_h.get(str(horizons[0]))
            count = primary['count'] if primary else 0
            wr = primary['win_rate'] if (primary and count) else None
            ar = primary['avg_return'] if (primary and count) else None
            result['pattern'] = {
                'data_status': 'fresh' if count else 'thin',
                'pattern_score': round(wr * 100, 1) if wr is not None else None,
                'win_rate': wr,
                'avg_return': ar,
                'sample_count': count,
                'horizons': per_h,
            }

    # ── 多空评审团(30 模型)──────────────────────────────────────
    if klines is not None and 'jury' not in result:
        df = _klines_to_ohlcv_df(klines)
        if df is None or len(df) < 35:
            have = 0 if df is None else len(df)
            result['jury'] = {
                'data_status': 'unavailable',
                'reason': f'量化模型需 ≥35 交易日,当前仅 {have} 日',
            }
        else:
            result['jury'] = _opportunity_jury_from_df(df)

    # ── 资金榜单(本地库)─────────────────────────────────────────
    try:
        if capital_summary is not None:
            result['capital'] = capital_summary(code)
        else:
            result['capital'] = CAPITAL_RANKINGS_SERVICE.stock_capital_summary(code)
    except Exception as exc:  # noqa: BLE001
        result['capital'] = {
            'kind': 'stock_capital_rankings',
            'code': code,
            'data_status': 'unavailable',
            'reason': f'资金榜单读取失败: {str(exc)[:80]}',
        }

    return result


def _opportunity_pattern_backtest(params, log_cb=None, fetch_klines=None):
    """对某次机会挖掘 run 的 Top-N 股票做「形态自回测」:用每只票最近 window_days
    的形态在自身历史里扫描相似片段,统计前向 5/10/20 日胜率与平均收益 → 形态评分。
    """
    from analysis.pattern_backtest import scan_series, parse_close_series, _summarise_horizon
    from data_store import opportunity_repo

    run_id = params.get('run_id')
    date = params.get('date')
    top_n = _safe_int(params.get('top_n'), 20, minimum=1, maximum=50) or 20
    window_days = _safe_int(params.get('window_days'), 30, minimum=5, maximum=120) or 30
    horizons = [5, 10, 20]

    if run_id is not None:
        run = opportunity_repo.get_run(run_id)
    elif date:
        runs = opportunity_repo.list_runs(run_date=str(date)[:10], limit=1)
        run = runs[0] if runs else None
    else:
        run = opportunity_repo.latest_run()
    if not run:
        return {'ok': False, 'error': '无可回测的机会挖掘 run'}
    items = [i for i in opportunity_repo.items_for_run(int(run['id'])) if i.get('code')][:top_n]
    if not items:
        return {'ok': False, 'error': '该 run 无入库股票明细'}

    if fetch_klines is None:
        try:
            from scripts.build_pattern_fingerprints import fetch_recent_klines as fetch_klines
        except Exception as exc:  # noqa: BLE001
            return {'ok': False, 'error': f'K线取数模块不可用: {exc}'}

    def _sina(code):
        digits = ''.join(ch for ch in str(code or '') if ch.isdigit())
        return ('sh' if digits.startswith('6') else 'sz') + digits

    rows = []
    scanned = 0
    need = window_days + max(horizons) + 2
    for idx, it in enumerate(items, 1):
        code = str(it.get('code'))
        name = it.get('name') or code
        if log_cb:
            log_cb(f"[{idx}/{len(items)}] 形态回测 {name} {code}")
        try:
            _name, klines = fetch_klines(_sina(code), 250)
            closes = parse_close_series(klines)
            if len(closes) < need:
                rows.append({'code': code, 'name': name, 'rating': it.get('rating'),
                             'total_score': it.get('total_score'), 'pattern_score': None,
                             'win_rate': None, 'avg_return': None, 'sample_count': 0,
                             'note': '历史数据不足'})
                continue
            query = closes[-window_days:]
            samples = scan_series(closes, query, window_days=window_days, horizons=horizons)
            scanned += 1
            per_h = {}
            for h in horizons:
                rets = [s['returns'][h] for s in samples if h in s.get('returns', {})]
                per_h[str(h)] = _summarise_horizon(h, rets)
            primary = per_h.get('10') or per_h.get(str(horizons[0]))
            count = primary['count'] if primary else 0
            wr = primary['win_rate'] if (primary and count) else None
            ar = primary['avg_return'] if (primary and count) else None
            rows.append({
                'code': code, 'name': name, 'rating': it.get('rating'),
                'total_score': it.get('total_score'),
                'pattern_score': round(wr * 100, 1) if wr is not None else None,
                'win_rate': wr, 'avg_return': ar, 'sample_count': count,
                'horizons': per_h,
            })
        except Exception as exc:  # noqa: BLE001 — 单票失败不影响整体
            rows.append({'code': code, 'name': name, 'pattern_score': None,
                         'win_rate': None, 'avg_return': None, 'sample_count': 0,
                         'note': str(exc)[:80]})
    rows.sort(key=lambda r: (r.get('pattern_score') is None, -(r.get('pattern_score') or 0)))
    return {
        'ok': True, 'rows': rows, 'horizons': horizons,
        'window_days': window_days, 'scanned': scanned, 'total': len(items),
        'run': {'id': run['id'], 'run_at': run.get('run_at'),
                'date': str(run.get('run_date') or run.get('run_at') or '')[:10]},
    }


def _run_opportunity_pattern_backtest_job(job_id, params):
    _update_job(job_id, status='running', started_at=datetime.datetime.now().isoformat())
    _append_job_log(job_id, '开始机会挖掘形态回测')
    try:
        result = _opportunity_pattern_backtest(params, log_cb=lambda m: _append_job_log(job_id, m))
        if not result.get('ok'):
            raise RuntimeError(result.get('error') or '回测失败')
        _append_job_log(job_id, f"形态回测完成: 扫描 {result.get('scanned', 0)}/{result.get('total', 0)} 只")
        _update_job(job_id, status='finished',
                    finished_at=datetime.datetime.now().isoformat(), result=result)
    except Exception as exc:
        _append_job_log(job_id, f'机会形态回测失败: {exc}')
        _update_job(job_id, status='failed',
                    finished_at=datetime.datetime.now().isoformat(), error=str(exc))


def start_opportunity_pattern_backtest(run_id=None, date=None, top_n=20):
    """启动机会挖掘形态回测后台 job,返回 job 快照。"""
    params = {'run_id': run_id, 'date': date, 'top_n': top_n}
    job = JOB_SERVICE.start('opportunity_pattern_backtest', params, _run_opportunity_pattern_backtest_job)
    return {'success': True, 'job_id': job['id'], 'job': _get_job_snapshot(job['id'])}


def _run_pattern_backtest_job(job_id, params):
    _update_job(job_id, status='running', started_at=datetime.datetime.now().isoformat())
    _append_job_log(job_id, '开始同类图形回测')
    try:
        def log_cb(message):
            _append_job_log(job_id, message)

        result = PATTERN_SEARCH_SERVICE.backtest(params, progress_callback=log_cb)
        if not result.get('ok'):
            raise RuntimeError(result.get('error') or '回测失败')
        _append_job_log(
            job_id,
            f"回测完成: 命中 {result.get('sample_count', 0)} 个相似样本，"
            f"成功扫描 {result.get('candidates_scanned', 0)}/{result.get('candidates_total', 0)} 只股票"
        )
        _update_job(
            job_id,
            status='finished',
            finished_at=datetime.datetime.now().isoformat(),
            result=result,
        )
    except Exception as exc:
        _append_job_log(job_id, f'形态回测失败: {exc}')
        _update_job(
            job_id,
            status='failed',
            finished_at=datetime.datetime.now().isoformat(),
            error=str(exc),
        )


DESKTOP_PAGES = {
    'market_cloud': {
        'title': '大盘云图',
        'subtitle': '全 A 涨跌热力图、行业分组、资金流向与个股快看',
    },
    'quick_review': {
        'title': '快速研判',
        'subtitle': '自选股五支柱研判与预测复盘',
    },
    'features': {
        'title': '总览',
        'subtitle': '市场状态、核心指标、热榜与个股快搜',
    },
    'watchlist': {
        'title': '自选',
        'subtitle': '自选股实时行情、快捷分析与一键管理',
    },
    'command_center': {
        'title': '风险·机遇',
        'subtitle': '统筹机会与四层风险,撮合成出手/规避决策的作战大屏',
    },
    'capital_rankings': {
        'title': '资金榜单',
        'subtitle': '主力净流入榜与龙虎榜:单日/多日聚合、刷新补偿、多选股票用机会挖掘算法分析',
    },
    'futures': {
        'title': '股指期货',
        'subtitle': 'IF/IH/IC/IM 行情与基差、中金所前20席位多空单、会员净持仓榜与持仓趋势',
    },
    'screener': {
        'title': '条件选股',
        'subtitle': '组合行情、资金、盘口异动、吸筹、龙虎榜、机会分与技术形态条件,全市场筛选命中列表',
    },
    'paper_trading': {
        'title': '模拟盘',
        'subtitle': '现价买入、开盘价买入、输入价格买入、持仓盯市、成交流水与胜率回测',
    },
    'workbench': {
        'title': '分析工作台',
        'subtitle': '机会挖掘、批量分析、画布关系、任务日志与历史复盘',
    },
    'discovery_live': {
        'title': '挖掘引擎',
        'subtitle': '投资机会挖掘实时直播:多智能体并行流水线、阶段进度、现场日志与结果直达',
    },
    'patterns': {
        'title': '形态搜股',
        'subtitle': '手绘曲线或载入个股形态检索相似股票',
    },
    'star_orbit': {
        'title': '星轨图谱',
        'subtitle': '物理AI/AI产业链同心轨道图:概念板块→A股个股,可增删板块与股票',
    },
    'reports': {
        'title': '历史报告',
        'subtitle': '历史回测表现与本地研判报告',
    },
    'settings': {
        'title': '后台配置',
        'subtitle': '配置 AI 分析模型、免费行情数据源和模型运行状态',
    },
    'about': {
        'title': '关于',
        'subtitle': '免责声明 · 使用条款 · 数据来源',
    },
}

DESKTOP_PAGE_ALIASES = {
    'overview': 'features',  # 「总览」「功能总览」已合并为 features 单页
    'opportunities': 'workbench',  # 「投资机会挖掘」已并入「分析工作台」
}


def resolve_desktop_page(page):
    """Resolve legacy desktop URLs to the visible desktop information architecture."""
    return DESKTOP_PAGE_ALIASES.get(page, page)


def desktop_mode_enabled():
    """桌面(Tauri)模式:由 src-tauri/main.rs 注入 KRONOS_DESKTOP=tauri。"""
    return os.environ.get('KRONOS_DESKTOP') == 'tauri'


def open_external_url(url):
    """在系统默认浏览器打开外部链接,返回 (payload, status_code)。

    桌面 App 的 WKWebView 没有新窗口处理器,target=_blank 点击会被静默吞掉;
    前端拦截后交由本函数用 webbrowser 代开。非桌面模式一律拒绝,避免服务器
    部署场景被远端请求在宿主机弹浏览器。
    """
    target = str(url or '').strip()
    if not target.lower().startswith(('http://', 'https://')):
        return {'ok': False, 'error': '仅支持 http/https 链接'}, 400
    if not desktop_mode_enabled():
        return {'ok': False, 'error': '仅桌面模式支持系统浏览器代开'}, 403
    try:
        opened = webbrowser.open(target, new=2)
    except Exception as exc:
        return {'ok': False, 'error': f'打开浏览器失败: {exc}'}, 500
    if not opened:
        return {'ok': False, 'error': '系统未能打开默认浏览器'}, 500
    return {'ok': True, 'url': target}, 200


def get_server_config():
    """Return WebUI host, port, and debug mode from environment."""
    # Native runs stay local unless an operator explicitly opts into a
    # reachable interface. Docker Compose sets 0.0.0.0 inside its container.
    host = os.environ.get('KRONOS_HOST', '127.0.0.1')
    port = int(os.environ.get('KRONOS_PORT', '7070'))
    desktop_mode = desktop_mode_enabled()
    debug_env = os.environ.get('FLASK_DEBUG')
    debug = (debug_env not in ('0', 'false', 'False')) if debug_env is not None else not desktop_mode
    return host, port, debug


def _set_loaded_model(new_tokenizer, new_model, new_predictor):
    global tokenizer, model, predictor, loaded_model_descriptor
    tokenizer = new_tokenizer
    model = new_model
    predictor = new_predictor
    loaded_model_descriptor = None


def _set_loaded_model_descriptor(descriptor):
    global loaded_model_descriptor
    loaded_model_descriptor = dict(descriptor) if isinstance(descriptor, dict) else None


def _model_runtime_context():
    return ModelRuntimeContext(
        model_available=lambda: MODEL_AVAILABLE,
        get_predictor=lambda: predictor,
        set_loaded_model=_set_loaded_model,
        set_loaded_model_descriptor=_set_loaded_model_descriptor,
        get_loaded_model_descriptor=lambda: loaded_model_descriptor,
        available_models=AVAILABLE_MODELS,
        user_root=user_root(),
        kronos_cls=Kronos if MODEL_AVAILABLE else None,
        tokenizer_cls=KronosTokenizer if MODEL_AVAILABLE else None,
        predictor_cls=KronosPredictor if MODEL_AVAILABLE else None,
        pandas=pd,
        load_data_file=load_data_file,
        create_prediction_chart=create_prediction_chart,
        save_prediction_results=save_prediction_results,
    )


# Optional tenant-scoped service instances. Normal app requests use the shared
# default stores; an explicitly supplied tenant context can still isolate data.
from webui.services.user_context import current_user_id as _current_user_id


class _AccountServiceProxy:
    def __init__(self, name, default, factory):
        self._name, self._default, self._factory = name, default, factory
        self._instances = {}
        self._lock = threading.RLock()

    def for_user(self, user_id):
        if not user_id or user_id == "legacy":
            return self._default
        instance = self._instances.get(user_id)
        if instance is not None:
            return instance
        with self._lock:
            instance = self._instances.get(user_id)
            if instance is None:
                instance = self._factory(user_id)
                self._instances[user_id] = instance
        return instance

    def __getattr__(self, name):
        user_id = _current_user_id()
        return getattr(self.for_user(user_id), name)


def _account_root(user_id=None):
    from webui.services.user_context import tenant_root
    return tenant_root(Path(os.environ.get("KRONOS_USER_DIR") or USER_ROOT), user_id)


def _build_account_service(name, user_id):
    root = _account_root(user_id)
    if name == "CONFIGURATION_SERVICE":
        service = RuntimeConfigurationService(PROJECT_ROOT, root, apply_environment=False, use_env_config_dir=False)
        # Do not inherit any workstation-level config directory or API secrets.
        service.source_config_dir = None
        return service
    if name == "JOB_STORE":
        return JobStore(root / "data" / "webui_jobs.sqlite")
    if name == "WATCHLIST_SERVICE":
        return WatchlistService(root / "config" / "watchlist.json", legacy_paths=[])
    if name == "C6_CANDIDATE_SNAPSHOT_SERVICE":
        return C6CandidateSnapshotService(root / "data")
    if name == "STOCK_KLINE_SERVICE":
        return build_default_stock_kline_service(
            root / "data",
            quote_provider=_account_proxy("WATCHLIST_SERVICE").for_user(user_id).quotes,
        )
    if name == "PREDICTION_HISTORY_SERVICE":
        return PredictionHistoryService(root / "data" / "prediction_history.json")
    if name == "STOCK_FEEDBACK_SERVICE":
        return StockFeedbackService(root / "data" / "stock_feedback.json")
    if name == "PATTERN_SEARCH_SERVICE":
        service = PatternSearchService(root / "data" / "pattern_fingerprints.db")
        service.set_quote_provider(_account_proxy("WATCHLIST_SERVICE").for_user(user_id).quotes)
        return service
    if name == "CAPITAL_RANKINGS_SERVICE":
        return CapitalRankingsService(quote_provider=_account_proxy("WATCHLIST_SERVICE").for_user(user_id).quotes)
    if name == "PAPER_TRADING_SERVICE":
        return PaperTradingService(quote_provider=_account_proxy("WATCHLIST_SERVICE").for_user(user_id).quotes)
    if name == "NOTIFICATION_EVENTS":
        return NotificationEventService()
    if name == "STOCK_PUSH_SERVICE":
        return StockPushService(root / "config" / "stock_push.json", root / "data" / "stock_push_sent.json", None)
    if name == "SCORING_HEALTH_SERVICE":
        return ScoringHealthService([root / "results"])
    if name == "AUTO_FOLLOW_SERVICE":
        return PaperAutoFollowService(
            _account_proxy("PAPER_TRADING_SERVICE").for_user(user_id),
            _account_proxy("CONFIGURATION_SERVICE").for_user(user_id).load_auto_follow_config,
            root / "data" / "paper_auto_follow.json",
            events=_account_proxy("NOTIFICATION_EVENTS").for_user(user_id),
        )
    if name == "TRADING_PLAN_SERVICE":
        watchlist = _account_proxy("WATCHLIST_SERVICE").for_user(user_id)
        return TradingPlanService(
            store_path=root / "config" / "trading_plans.json",
            watchlist=watchlist.list_items,
            opportunities=lambda: _command_center_report(),
            market_pulse=lambda: MARKET_PULSE_SERVICE.payload(),
            holdings=_cc_holdings,
            quotes=watchlist.quotes,
            kline=_trading_plan_kline,
            metadata=watchlist._sector_info,
        )
    if name == "JOB_SERVICE":
        return BackgroundJobService(_account_proxy("JOB_STORE").for_user(user_id), sanitizer=lambda value: _json_safe(value))
    raise KeyError(name)


_ACCOUNT_SERVICE_DEFAULTS = {
    "CONFIGURATION_SERVICE": CONFIGURATION_SERVICE,
    "JOB_STORE": JOB_STORE,
    "WATCHLIST_SERVICE": WATCHLIST_SERVICE,
    "C6_CANDIDATE_SNAPSHOT_SERVICE": C6_CANDIDATE_SNAPSHOT_SERVICE,
    "STOCK_KLINE_SERVICE": STOCK_KLINE_SERVICE,
    "PREDICTION_HISTORY_SERVICE": PREDICTION_HISTORY_SERVICE,
    "STOCK_FEEDBACK_SERVICE": STOCK_FEEDBACK_SERVICE,
    "PATTERN_SEARCH_SERVICE": PATTERN_SEARCH_SERVICE,
    "CAPITAL_RANKINGS_SERVICE": CAPITAL_RANKINGS_SERVICE,
    "PAPER_TRADING_SERVICE": PAPER_TRADING_SERVICE,
    "DB_BACKUP_SERVICE": DB_BACKUP_SERVICE,
    "NOTIFICATION_EVENTS": NOTIFICATION_EVENTS,
    "STOCK_PUSH_SERVICE": STOCK_PUSH_SERVICE,
    "SCORING_HEALTH_SERVICE": SCORING_HEALTH_SERVICE,
    "AUTO_FOLLOW_SERVICE": AUTO_FOLLOW_SERVICE,
    "TRADING_PLAN_SERVICE": TRADING_PLAN_SERVICE,
    "JOB_SERVICE": JOB_SERVICE,
}
_ACCOUNT_PROXIES = {name: _AccountServiceProxy(name, value, lambda uid, n=name: _build_account_service(n, uid))
                    for name, value in _ACCOUNT_SERVICE_DEFAULTS.items()}


def _account_proxy(name):
    return _ACCOUNT_PROXIES[name]


globals().update(_ACCOUNT_PROXIES)


def mark_interrupted_jobs_on_boot() -> int:
    """Mark persisted queued/running jobs only when the backend truly boots."""
    if str(os.environ.get("KRONOS_SKIP_INTERRUPT_MARK", "")).strip().lower() in {"1", "true", "yes", "on"}:
        return 0
    return JOB_SERVICE.mark_interrupted_jobs()


class _AccountPath:
    """PathLike facade that follows the active data root (shared by default)."""
    def __init__(self, relative):
        self.relative = Path(relative)

    def _path(self):
        if self.relative == Path("results"):
            return results_dir()
        return user_root() / self.relative

    def __fspath__(self):
        return os.fspath(self._path())

    def __str__(self):
        return str(self._path())

    def __truediv__(self, child):
        return _AccountPath(self.relative / child)

    def __getattr__(self, name):
        return getattr(self._path(), name)


RESULTS_DIR = _AccountPath("results")
REPORT_DIRS = {"results": _AccountPath("results"), "reports": _AccountPath("reports"),
               "integrated_results": _AccountPath("integrated_results")}


def build_review_orchestration_service(
    *, kline_fetcher=None, daily_forecast_service=None, repository=None,
    clock=None, calendar_supplier=None, factor_calculator=None, factor_release=None,
):
    """Build P4a dependencies in the active request/account context."""
    from analysis.daily_forecast_service import DailyForecastService
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services.paths import results_dir as scoped_results_dir
    from webui.services.review_orchestration_service import ReviewOrchestrationService
    from zoneinfo import ZoneInfo

    if calendar_supplier is None:
        def calendar_supplier(*, code, exchange, anchor_date, generated_at):
            from data_store.official_calendar import calendar_rows_with_status, reviewed_calendar_window

            window = reviewed_calendar_window(anchor_date, before_days=7, after_days=14)
            if window is None:
                return None
            start, end, schedule = window
            rows, schedule = calendar_rows_with_status(start, end, schedule=schedule)
            if not rows:
                return None
            open_dates = [
                f"{day[:4]}-{day[4:6]}-{day[6:8]}"
                for day, status in rows if status != "closed"
            ]
            provisional_dates = [
                f"{day[:4]}-{day[4:6]}-{day[6:8]}"
                for day, status in rows if status == "provisional_open"
            ]
            confirmed_dates = [
                f"{day[:4]}-{day[4:6]}-{day[6:8]}"
                for day, status in rows if status == "confirmed_open"
            ]
            first_year = int(start[:4])
            last_year = int(end[:4])
            source_urls = {
                str(year): str((schedule.get("years", {}).get(str(year)) or {}).get("url") or "")
                for year in range(first_year, last_year + 1)
            }
            official_complete = all(
                str((schedule.get("years", {}).get(str(year)) or {}).get("coverage_type") or "full") == "full"
                for year in range(first_year, last_year + 1)
            )
            return {
                "exchange": exchange,
                "source": "official_exchange_calendar",
                "version": str(schedule.get("version") or "unknown"),
                "as_of": generated_at,
                "covered_from": start,
                "covered_through": end,
                "open_dates": open_dates,
                "confirmed_open_dates": confirmed_dates,
                "provisional_open_dates": provisional_dates,
                "coverage_type": "full_year_reviewed" if official_complete else "announced_partial",
                "calendar_status": "confirmed" if official_complete else "provisional",
                "official_complete": official_complete,
                "source_urls": source_urls,
                "operational_complete": True,
                "complete": official_complete,
            }

    def application_kline_fetcher(code, *, period, limit, force_refresh=False, purpose=None,
                                  observation_cutoff_at=None, expected_trade_date=None):
        from copy import deepcopy
        from data_store.stock_universe import require_current_stock_universe
        try:
            code = require_current_stock_universe(code)
        except ValueError as exc:
            return None, str(exc)
        result = STOCK_KLINE_SERVICE.get_payload(
            code, period=period, limit=limit, force_refresh=force_refresh, purpose=purpose,
            local_only=(purpose == "current_review"),
            observation_cutoff_at=observation_cutoff_at,
            expected_trade_date=expected_trade_date)
        if not isinstance(result, tuple) or len(result) != 2:
            return None, "kline_fetcher_return_contract_invalid"
        payload, error = result
        if isinstance(payload, dict):
            payload = deepcopy(payload)
            payload["purpose"] = purpose
            if (payload.get("quote") or {}).get("applied") is True:
                original = payload.get("provider_last_bar")
                if isinstance(original, dict) and payload.get("records"):
                    payload["records"][-1] = original
                else:
                    payload["provisional"] = True
        return payload, error

    kwargs = {}
    if factor_calculator is not None:
        kwargs["factor_calculator"] = factor_calculator
    candidate_model_snapshot_id = (
        os.environ.get("LUMO_KG_CANDIDATE_MODEL_SNAPSHOT_ID", "").strip() or None
    )


    def candidate_model_loader(snapshot_id, anchor_at):
        from webui.services.knowledge_graph_candidate_model_service import load_candidate_model_snapshot

        return load_candidate_model_snapshot(
            user_root=USER_ROOT,
            token=os.environ.get("LUMO_RESEARCH_TOKEN", ""),
            snapshot_id=snapshot_id,
            anchor_at=anchor_at,
        )

    def candidate_archiver(**archive_request):
        from webui.services.knowledge_graph_review_archive_service import archive_review_candidates
        return archive_review_candidates(
            user_root=USER_ROOT, token=os.environ.get("LUMO_RESEARCH_TOKEN", ""),
            **archive_request,
        )

    return ReviewOrchestrationService(
        kline_fetcher=kline_fetcher or application_kline_fetcher,
        daily_forecast_service=daily_forecast_service or DailyForecastService(),
        repository=repository or DailyForecastRepository(scoped_results_dir()),
        clock=clock or (lambda: datetime.datetime.now(ZoneInfo("Asia/Shanghai"))),
        calendar_supplier=calendar_supplier,
        candidate_model_snapshot_id=candidate_model_snapshot_id,
        candidate_model_loader=candidate_model_loader,
        candidate_archiver=candidate_archiver,
        **kwargs,
    )

def run_daily_forecast(
    request_payload, *, kline_fetcher=None, daily_forecast_service=None,
    repository=None, clock=None, calendar_supplier=None, factor_calculator=None,
):
    """Run one explicitly scoped current or historical P4a review."""
    from data_store.stock_universe import require_current_stock_universe
    if not isinstance(request_payload, dict):
        raise ValueError("日线研判请求必须包含股票代码。")
    require_current_stock_universe(request_payload.get("code"))
    service = build_review_orchestration_service(
        kline_fetcher=kline_fetcher,
        daily_forecast_service=daily_forecast_service,
        repository=repository,
        clock=clock,
        calendar_supplier=calendar_supplier,
        factor_calculator=factor_calculator,
    )
    return service.run_review(request_payload)

def run_daily_forecast_review(request_payload, **dependencies):
    """Named alias for the P4a review entry point."""
    return run_daily_forecast(request_payload, **dependencies)

def get_daily_forecast(
    forecast_id, *, kline_fetcher=None, daily_forecast_service=None,
    repository=None, clock=None, calendar_supplier=None, factor_calculator=None,
):
    """Read the committed P3 snapshot, labels, and events without recomputing."""
    from analysis.daily_forecast_service import DailyForecastService
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services.paths import results_dir as scoped_results_dir
    from webui.services.review_orchestration_service import ReviewOrchestrationService

    # GET is a storage-only path; do not even resolve the account K-line service.
    return ReviewOrchestrationService(
        kline_fetcher=kline_fetcher or (lambda *_args, **_kwargs: (None, None)),
        daily_forecast_service=daily_forecast_service or DailyForecastService(),
        repository=repository or DailyForecastRepository(scoped_results_dir()),
        clock=clock,
        calendar_supplier=calendar_supplier,
        factor_calculator=factor_calculator,
    ).get_forecast(forecast_id)


def stock_financial_statements(code, force_refresh=False):
    from webui.services.financial_statements_service import stock_financial_statements as read
    return read(code, force_refresh=force_refresh)
