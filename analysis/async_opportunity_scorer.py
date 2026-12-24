#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
异步投资机会打分系统
支持并发评分多支股票
"""

import asyncio
import pandas as pd
from typing import List, Dict, Tuple, Optional, Callable
from pathlib import Path
import sys
import logging
import re
import threading
import time
import os
import hashlib
import uuid
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor

# 添加项目根目录到路径
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from analysis.opportunity_scorer import OpportunityScorer
from analysis.opportunity_scorer_v4_1_integration import OpportunityScorerV41
from analysis.market_env_analyzer import MarketEnvAnalyzer
from analysis.comprehensive_score_filter import ComprehensiveScoreFilter

logger = logging.getLogger(__name__)

_SECRET_ASSIGN_RE = re.compile(
    r"(?i)(?:[\"']?)(api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|passwd|secret|authorization|cookie)(?:[\"']?)(\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|(?:Bearer|Basic)\s+[^\s,;&]+|[^\s,;&]+)"
)
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret|signature)=)[^&#\s]+"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_URL_CREDENTIALS_RE = re.compile(r"(?i)(https?://)[^/\s@]+@")


def _safe_error_message(value: object, limit: int = 300) -> str:
    """Redact common credentials and bound exception text before persistence."""
    message = " ".join(str(value or "").split())
    message = _URL_CREDENTIALS_RE.sub(r"\1[REDACTED]@", message)
    message = _BEARER_RE.sub("Bearer [REDACTED]", message)
    message = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", message)
    message = _SECRET_ASSIGN_RE.sub(r"\1\2[REDACTED]", message)
    if len(message) > limit:
        return message[: limit - 1] + "…"
    return message or "未提供异常说明"


class AsyncOpportunityScorer:
    """异步投资机会打分系统 - 支持并发评分多支股票"""

    def __init__(
        self,
        max_concurrent: int = 5,
        timeout_per_stock: int = 60,
        use_v4_1: bool = True,
        allow_market_fetch: bool = True,
        scoring_run_id: Optional[str] = None,
        market_observation_cutoff_at: Optional[str] = None,
        market_observation_trade_date: Optional[str] = None,
        local_snapshot_only: bool = False,
        progress_callback: Optional[Callable[[Dict], None]] = None,
    ):
        """
        初始化异步打分系统

        Args:
            max_concurrent: 最大并发任务数
            timeout_per_stock: 每支股票的超时时间（秒）
            use_v4_1: 是否使用v4.1集成版本（支持市场环境分析）
            allow_market_fetch: 缺少本地行情时是否允许评分器联网补采
        """
        self.max_concurrent = max_concurrent
        self.timeout_per_stock = timeout_per_stock
        self.use_v4_1 = use_v4_1
        self.allow_market_fetch = bool(allow_market_fetch) and not local_snapshot_only
        self.market_observation_cutoff_at = market_observation_cutoff_at
        self.market_observation_trade_date = market_observation_trade_date
        self.local_snapshot_only = bool(local_snapshot_only)
        self.progress_callback = progress_callback if callable(progress_callback) else None
        self.scoring_run_id = re.sub(
            r"[^A-Za-z0-9_.:-]+", "_", str(scoring_run_id or uuid.uuid4().hex[:12])
        )[:80]
        self._worker_counter = 0
        self._worker_counter_lock = threading.Lock()
        self._active_workers: Dict[str, Dict] = {}
        self._active_workers_lock = threading.Lock()
        self.semaphore = asyncio.Semaphore(max_concurrent)
        
        # 初始化打分器和过滤器
        if use_v4_1:
            self.scorer = OpportunityScorerV41()
        else:
            self.scorer = OpportunityScorer()
        self.filter = ComprehensiveScoreFilter()
        
        # 线程池用于运行同步操作
        self.executor = ThreadPoolExecutor(max_workers=max_concurrent)
        # Capacity follows the real synchronous worker, not its timed-out waiter.
        self._worker_slots = threading.BoundedSemaphore(max_concurrent)
        self._slot_wait_timeout = max(0.0, min(float(timeout_per_stock), 30.0))
        self._error_lock = threading.Lock()
        self._scoring_error_details: Dict[str, Dict] = {}
        self.collected_data: Dict[str, Dict] = {}

    def _record_scoring_error(
        self,
        stock_code: str,
        phase: str,
        error_type: str,
        message: object,
        *,
        provenance: Optional[Dict] = None,
        diagnostics: Optional[Dict] = None,
    ) -> None:
        code = str(stock_code or "").strip()
        if not code:
            return
        detail = {
            "stock_code": code,
            "phase": phase,
            "error_type": str(error_type or "UnknownError")[:100],
            "message": _safe_error_message(message),
        }
        if provenance:
            detail["market_data_provenance"] = provenance
        if diagnostics:
            detail["worker_diagnostics"] = diagnostics
        with self._error_lock:
            # Keep the first failure; timed-out worker threads may finish later.
            self._scoring_error_details.setdefault(code, detail)

    def get_scoring_error_details(
        self, stock_codes: Optional[List[str]] = None
    ) -> List[Dict]:
        with self._error_lock:
            details = {
                code: dict(item) for code, item in self._scoring_error_details.items()
            }
        order = [str(code) for code in (stock_codes or [])]
        order.extend(code for code in details if code not in order)
        return [details[code] for code in order if code in details]

    async def score_batch_stocks(
        self,
        stock_codes: List[str],
        market_data: Optional[Dict] = None,
        show_progress: bool = True,
        filter_strategy: str = "balanced",
    ) -> Tuple[Dict[str, Dict], Dict[str, Dict], List[str]]:
        """
        并发评分多支股票

        Args:
            stock_codes: 股票代码列表
            market_data: 市场环境数据（用于v4.1）
            show_progress: 是否显示进度
            filter_strategy: 过滤策略 ('conservative', 'balanced', 'aggressive', 'bottom_hunting')

        Returns:
            (通过过滤的股票, 未通过过滤的股票, 失败的股票代码列表)
        """
        with self._error_lock:
            self._scoring_error_details.clear()

        completed_count = 0

        async def score_one(stock_code):
            nonlocal completed_count
            try:
                return await self._score_stock_with_timeout(stock_code, market_data)
            finally:
                completed_count += 1
                if self.progress_callback is not None:
                    try:
                        self.progress_callback({
                            "phase": "scoring",
                            "processed_stock_count": completed_count,
                            "total_stock_count": len(stock_codes),
                            "last_code": str(stock_code),
                        })
                    except Exception:
                        logger.exception("Scoring progress callback failed for %s", stock_code)

        tasks = [score_one(stock_code) for stock_code in stock_codes]

        if show_progress:
            print(f"🔄 开始并发评分 {len(stock_codes)} 支股票...")

        results = await asyncio.gather(*tasks, return_exceptions=True)

        passed_stocks = {}
        failed_stocks = {}
        error_stocks = []

        # 设置过滤策略
        self.filter.set_strategy(filter_strategy)

        for stock_code, result in zip(stock_codes, results):
            if isinstance(result, Exception):
                message = _safe_error_message(result)
                self._record_scoring_error(
                    stock_code, "scoring", type(result).__name__, message
                )
                logger.error(
                    "评分 %s 失败 [%s]: %s",
                    stock_code,
                    type(result).__name__,
                    message,
                )
                error_stocks.append(stock_code)
                if show_progress:
                    print(f"   ❌ {stock_code}: 评分失败")
                continue
            if result is None:
                self._record_scoring_error(
                    stock_code, "scoring", "EmptyScoreResult", "评分器未返回结果"
                )
                error_stocks.append(stock_code)
                if show_progress:
                    print(f"   ⚠️  {stock_code}: 评分为空")
                continue
            if not isinstance(result, dict):
                self._record_scoring_error(
                    stock_code,
                    "scoring",
                    "InvalidScoreResult",
                    f"评分器返回不支持的结果类型: {type(result).__name__}",
                )
                error_stocks.append(stock_code)
                continue
            if result.get("error"):
                self._record_scoring_error(
                    stock_code, "scoring", "ScorerReportedError", result.get("error")
                )
                error_stocks.append(stock_code)
                continue

            try:
                passed, reason, _details = self.filter.filter(result)
            except Exception as exc:
                message = _safe_error_message(exc)
                self._record_scoring_error(
                    stock_code, "filter", type(exc).__name__, message
                )
                logger.error(
                    "评分过滤 %s 失败 [%s]: %s",
                    stock_code,
                    type(exc).__name__,
                    message,
                )
                error_stocks.append(stock_code)
                continue
                
            if passed:
                passed_stocks[stock_code] = result
                if show_progress:
                    rating = result.get("rating", "?")
                    score = result.get("total_score", 0)
                    print(f"   ✅ {stock_code}: {rating} ({score:.1f}分) - 通过")
            else:
                failed_stocks[stock_code] = {
                    "score": result.get("total_score", 0),
                    "rating": result.get("rating", "?"),
                    "reason": reason,
                    "full_result": result,
                }
                if show_progress:
                    print(f"   ⏭️  {stock_code}: 未通过 ({reason})")

        if show_progress:
            print(
                f"\n✅ 评分完成: {len(passed_stocks)}/{len(stock_codes)} 通过过滤, "
                f"{len(failed_stocks)} 未通过, {len(error_stocks)} 评分失败"
            )

        return passed_stocks, failed_stocks, error_stocks

    async def score_and_rank_stocks(
        self,
        stock_codes: List[str],
        market_data: Optional[Dict] = None,
        show_progress: bool = True,
        top_n: int = 10,
        filter_strategy: str = "balanced",
    ) -> Tuple[pd.DataFrame, Dict[str, Dict], List[str]]:
        """
        并发评分多支股票并排序

        Args:
            stock_codes: 股票代码列表
            market_data: 市场环境数据
            show_progress: 是否显示进度
            top_n: 返回排名前N的股票
            filter_strategy: 过滤策略

        Returns:
            (排序后的DataFrame, 未通过过滤的股票, 失败的股票代码列表)
        """
        passed_stocks, failed_stocks, error_stocks = await self.score_batch_stocks(
            stock_codes, market_data, show_progress, filter_strategy
        )

        # 转换为DataFrame并排序
        if passed_stocks:
            rows = []
            for code, result in passed_stocks.items():
                rows.append(
                    {
                        "股票代码": code,
                        "综合评分": result.get("total_score", 0),
                        "评级": result.get("rating", "?"),
                        "建议": result.get("recommendation", ""),
                        "量化": result.get("scores", {}).get("quantitative", 0),
                        "技术": result.get("scores", {}).get("technical", 0),
                        "位置": result.get("scores", {}).get("position_timing", 0),
                        "量价": result.get("scores", {}).get("volume_health", 0),
                    }
                )

            df = pd.DataFrame(rows)
            df = df.sort_values("综合评分", ascending=False)
            df = df.head(top_n)

            if show_progress:
                print(f"\n📊 排名前{top_n}的股票:\n{df.to_string(index=False)}")

            return df, failed_stocks, error_stocks
        else:
            if show_progress:
                print("\n⚠️  没有通过过滤的股票")
            return pd.DataFrame(), failed_stocks, error_stocks

    async def _acquire_worker_slot(self) -> bool:
        """Wait briefly for a recently timed-out worker thread to finish before rejecting."""
        if self._worker_slots.acquire(blocking=False):
            return True
        deadline = time.monotonic() + float(self._slot_wait_timeout)
        while time.monotonic() < deadline:
            await asyncio.sleep(0.2)
            if self._worker_slots.acquire(blocking=False):
                return True
        return False

    def _next_worker_id(self, stock_code: str) -> str:
        lock = getattr(self, "_worker_counter_lock", None)
        if lock is None:
            # Keep lightweight __new__-based unit fixtures compatible.
            lock = threading.Lock()
            self._worker_counter_lock = lock
        with lock:
            self._worker_counter = int(getattr(self, "_worker_counter", 0)) + 1
            ordinal = self._worker_counter
        run_id = re.sub(
            r"[^A-Za-z0-9_.:-]+", "_",
            str(getattr(self, "scoring_run_id", None) or "direct"),
        )[:80]
        code = re.sub(r"[^0-9A-Za-z]+", "", str(stock_code or ""))[:12] or "unknown"
        return f"{run_id}:{ordinal:03d}:{code}"

    def _active_worker_snapshot(self) -> List[Dict]:
        lock = getattr(self, "_active_workers_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._active_workers_lock = lock
        active = getattr(self, "_active_workers", None)
        if not isinstance(active, dict):
            active = {}
            self._active_workers = active
        now = time.monotonic()
        with lock:
            return [
                {
                    "worker_id": worker_id,
                    "stock_code": item.get("stock_code"),
                    "elapsed_ms": round(max(0.0, now - float(item.get("submitted_at", now))) * 1000, 1),
                }
                for worker_id, item in active.items()
            ]

    def _worker_stack_snapshot(self, worker_id: str, max_frames: int = 10) -> List[Dict]:
        """Capture a bounded Python stack for a still-running worker at timeout."""
        lock = getattr(self, "_active_workers_lock", None)
        active = getattr(self, "_active_workers", None)
        if lock is None or not isinstance(active, dict):
            return []
        with lock:
            worker = dict(active.get(worker_id) or {})
        thread_ident = worker.get("thread_ident")
        if not isinstance(thread_ident, int):
            return []
        try:
            frame = sys._current_frames().get(thread_ident)
        except (AttributeError, RuntimeError):
            return []
        stack = []
        while frame is not None and len(stack) < max(1, min(int(max_frames), 10)):
            stack.append({
                "function": str(frame.f_code.co_name)[:100],
                "file": os.path.basename(frame.f_code.co_filename)[:120],
                "line": int(frame.f_lineno),
            })
            frame = frame.f_back
        return stack

    async def _score_stock_with_timeout(
        self, stock_code: str, market_data: Optional[Dict] = None
    ) -> Optional[Dict]:
        """评分单支股票（带超时控制和信号量限制）"""
        async with self.semaphore:
            if not await self._acquire_worker_slot():
                self._record_scoring_error(stock_code, "scoring", "WorkerCapacityExceeded",
                                           "先前评分线程仍在运行，本次未启动评分",
                                           diagnostics={
                                               "scoring_run_id": getattr(self, "scoring_run_id", None),
                                               "worker_state": "not_started",
                                               "active_workers": self._active_worker_snapshot(),
                                           })
                return None
            try:
                loop = asyncio.get_running_loop()
                context = copy_context()
                worker_id = self._next_worker_id(stock_code)
                submitted_at = time.monotonic()
                waiter_timed_out = threading.Event()
                active_lock = getattr(self, "_active_workers_lock", None)
                if active_lock is None:
                    active_lock = threading.Lock()
                    self._active_workers_lock = active_lock
                active_workers = getattr(self, "_active_workers", None)
                if not isinstance(active_workers, dict):
                    active_workers = {}
                    self._active_workers = active_workers
                with active_lock:
                    active_workers[worker_id] = {
                        "stock_code": str(stock_code),
                        "submitted_at": submitted_at,
                    }
                try:
                    worker = self.executor.submit(context.run, self._run_score_worker,
                                                  stock_code, market_data, worker_id)
                except BaseException:
                    with active_lock:
                        active_workers.pop(worker_id, None)
                    self._worker_slots.release()
                    raise

                def release_worker_slot(done_future):
                    # Keep capacity tied to the real thread lifetime, and emit
                    # enough correlation data to distinguish a slow worker from
                    # a leaked semaphore slot in later batch logs.
                    late = waiter_timed_out.is_set()
                    try:
                        elapsed_ms = (time.monotonic() - submitted_at) * 1000
                        logger.info(
                            "score_worker released run_id=%s worker_id=%s code=%s "
                            "late_result_discarded=%s elapsed_ms=%.1f",
                            getattr(self, "scoring_run_id", "direct"), worker_id,
                            stock_code, late, elapsed_ms,
                        )
                    finally:
                        with active_lock:
                            active_workers.pop(worker_id, None)
                        self._worker_slots.release()

                worker.add_done_callback(release_worker_slot)
                # Shield preserves the actual worker future after waiter timeout.
                return await asyncio.wait_for(
                    asyncio.shield(asyncio.wrap_future(worker, loop=loop)),
                    timeout=self.timeout_per_stock,
                )

            except asyncio.TimeoutError:
                waiter_timed_out.set()
                worker_running = not worker.done()
                elapsed_ms = (time.monotonic() - submitted_at) * 1000
                worker_stack = self._worker_stack_snapshot(worker_id)
                message = f"评分超过 {self.timeout_per_stock}s 超时；同步线程可能仍在运行，迟到结果不采用"
                self._record_scoring_error(
                    stock_code, "scoring", "TimeoutError", message,
                    diagnostics={
                        "scoring_run_id": getattr(self, "scoring_run_id", None),
                        "worker_id": worker_id,
                        "worker_state_at_timeout": "running" if worker_running else "finished",
                        "wait_elapsed_ms": round(elapsed_ms, 1),
                        "active_workers_at_timeout": self._active_worker_snapshot(),
                        "worker_stack_at_timeout": worker_stack,
                    },
                )
                stack_summary = ">".join(
                    item.get("function", "?") for item in worker_stack[:6]
                ) or "unavailable"
                logger.warning(
                    "score_waiter_timeout run_id=%s worker_id=%s code=%s "
                    "worker_running=%s wait_elapsed_ms=%.1f stack=%s",
                    getattr(self, "scoring_run_id", "direct"), worker_id,
                    stock_code, worker_running, elapsed_ms, stack_summary,
                )
                return None
            except Exception as e:
                message = _safe_error_message(e)
                self._record_scoring_error(
                    stock_code, "scoring", type(e).__name__, message,
                    provenance=getattr(e, "provenance", None),
                )
                logger.error(
                    "%s 评分异常 [%s]: %s", stock_code, type(e).__name__, message
                )
                return None

    def _run_score_worker(
        self, stock_code: str, market_data: Optional[Dict], worker_id: Optional[str] = None
    ) -> Optional[Dict]:
        """Own thread-local DB resources until the real worker exits.

        Python cannot kill a running thread. Timeout discards its result but does
        not assert that its I/O stopped. Always roll back unfinished transactions
        by closing worker-owned connections before returning pool capacity.
        """
        from data_store import connection
        started = time.monotonic()
        if worker_id:
            active_lock = getattr(self, "_active_workers_lock", None)
            active_workers = getattr(self, "_active_workers", None)
            if active_lock is not None and isinstance(active_workers, dict):
                with active_lock:
                    active = active_workers.get(worker_id)
                    if isinstance(active, dict):
                        active["thread_ident"] = threading.get_ident()
        logger.info("score_worker start run_id=%s worker_id=%s code=%s pid=%s tid=%s",
                    getattr(self, "scoring_run_id", "direct"), worker_id or "unknown",
                    stock_code, os.getpid(), threading.get_ident())
        try:
            if self.use_v4_1:
                return self._score_v4_1_sync(stock_code, market_data)
            return self._score_base_sync(stock_code)
        finally:
            # Only inspect resources owned by this thread, never another worker.
            for path, conn in getattr(connection._local, "connections", {}).items():
                try:
                    if conn.in_transaction:
                        logger.warning("score_worker unfinished_transaction db=%s pid=%s tid=%s code=%s action=close_rollback",
                                       hashlib.sha256(path.encode()).hexdigest()[:12],
                                       os.getpid(), threading.get_ident(), stock_code)
                except Exception:
                    logger.warning("score_worker connection_state_unavailable code=%s", stock_code)
            connection.close_conn()
            logger.info("score_worker end run_id=%s worker_id=%s code=%s pid=%s tid=%s elapsed_ms=%.1f",
                        getattr(self, "scoring_run_id", "direct"), worker_id or "unknown",
                        stock_code, os.getpid(), threading.get_ident(),
                        (time.monotonic() - started) * 1000)

    def _collected_inputs(self, stock_code: str) -> Dict:
        """Reuse this batch's acquisition result, including explicit missing inputs."""
        entry = self.collected_data.get(stock_code)
        if entry is None:
            return {}
        comprehensive = entry.get('comprehensive') or {}
        result = {}
        if 'comprehensive' in entry or 'fundamental' in entry:
            result['fundamental_data'] = comprehensive.get('fundamental_data') or entry.get('fundamental') or {}
        if 'comprehensive' in entry or 'sentiment' in entry:
            news_data = comprehensive.get('sentiment_data') or entry.get('sentiment') or {}
            result['news_data'] = self._merge_cached_announcements(stock_code, news_data)
        return result

    @staticmethod
    def _merge_cached_announcements(stock_code: str, news_data: object) -> Dict:
        """Reuse recent, dated announcement rows already stored locally.

        The repository read is local and read-only. Rows are bounded by the
        latest completed EOD session and the same 45/220-day validity windows
        used by the public-news adapter. EventAnalyzer still performs its own
        official-source/original-text check before assigning direction.
        """
        from datetime import date, datetime
        from zoneinfo import ZoneInfo

        merged = dict(news_data) if isinstance(news_data, dict) else {}
        announcements = list(merged.get('announcements') or [])
        try:
            from data_store import stock_related_news_repo
            from webui.services.capture_kline_service import _expected_latest_eod_session

            cutoff_raw = _expected_latest_eod_session(datetime.now(ZoneInfo('Asia/Shanghai')))
            cutoff = date.fromisoformat(cutoff_raw) if cutoff_raw else None
            if cutoff is None:
                return {**merged, 'announcements': announcements}
            snapshot = stock_related_news_repo.latest_for_code(str(stock_code)) or {}
        except Exception as exc:  # noqa: BLE001 — optional local enrichment
            logger.debug("本地公告缓存暂不可用 code=%s: %s", stock_code, exc)
            return {**merged, 'announcements': announcements}

        def identity(item: Dict) -> tuple:
            url = str(item.get('url') or '').strip().casefold()
            title = str(item.get('title') or '').strip().casefold()
            published = str(item.get('date') or item.get('publish_time') or '')[:10]
            return (url, title, published)

        seen = {identity(item) for item in announcements if isinstance(item, dict)}
        for row in snapshot.get('items') or []:
            if not isinstance(row, dict):
                continue
            if str(row.get('tier') or '') != 'direct':
                continue
            if not str(row.get('relation_reason') or '').casefold().startswith('announcement:'):
                continue
            title = str(row.get('title') or '').strip()
            published = str(row.get('published_at') or '').strip()
            if not title or len(published) < 10:
                continue
            try:
                published_day = date.fromisoformat(published[:10])
            except ValueError:
                continue
            age_days = (cutoff - published_day).days
            if age_days < 0:
                continue

            event_category = 'general'
            try:
                import json
                metadata = json.loads(row.get('source_metadata_json') or '{}')
                event_category = str(metadata.get('event_category') or 'general')
            except (TypeError, ValueError, AttributeError):
                pass
            max_age_days = 220 if event_category == 'performance' else 45
            if age_days > max_age_days:
                continue

            item = {
                'title': title,
                'date': published[:10],
                'publish_time': published,
                'url': row.get('url') or '',
                'source': row.get('source') or '来源未记录',
                'summary': row.get('source_excerpt') or '',
                'source_excerpt': row.get('source_excerpt') or '',
                'source_excerpt_kind': row.get('source_excerpt_kind') or '',
                'importance': '中',
                'record_kind': 'announcement',
                'cached_local_record': True,
            }
            key = identity(item)
            if key not in seen:
                announcements.append(item)
                seen.add(key)

        return {**merged, 'announcements': announcements}

    def _score_v4_1_sync(
        self, stock_code: str, market_data: Optional[Dict] = None
    ) -> Optional[Dict]:
        """同步评分（v4.1版本）"""
        try:
            result = self.scorer.analyze_and_score(
                stock_code, market_data,
                allow_market_fetch=self.allow_market_fetch,
                market_observation_cutoff_at=self.market_observation_cutoff_at,
                market_observation_trade_date=self.market_observation_trade_date,
                **({"local_snapshot_only": True} if self.local_snapshot_only else {}),
                **self._collected_inputs(stock_code),
            )
            return result
        except Exception as e:
            message = _safe_error_message(e)
            self._record_scoring_error(
                stock_code, "scoring", type(e).__name__, message,
                provenance=getattr(e, "provenance", None),
            )
            logger.error(
                "v4.1评分异常 %s [%s]: %s",
                stock_code,
                type(e).__name__,
                message,
            )
            return None

    def _score_base_sync(self, stock_code: str) -> Optional[Dict]:
        """同步评分（基础版本）"""
        try:
            result = self.scorer.calculate_comprehensive_score(
                stock_code,
                allow_market_fetch=self.allow_market_fetch,
                market_observation_cutoff_at=self.market_observation_cutoff_at,
                market_observation_trade_date=self.market_observation_trade_date,
                **({"local_snapshot_only": True} if self.local_snapshot_only else {}),
                **self._collected_inputs(stock_code),
            )
            return result
        except Exception as e:
            message = _safe_error_message(e)
            self._record_scoring_error(
                stock_code, "scoring", type(e).__name__, message,
                provenance=getattr(e, "provenance", None),
            )
            logger.error(
                "基础评分异常 %s [%s]: %s",
                stock_code,
                type(e).__name__,
                message,
            )
            return None

    def shutdown(self):
        """关闭线程池"""
        # asyncio's timeout cannot terminate a running HTTP worker. Do not
        # block report finalization waiting for the timed-out worker again.
        self.executor.shutdown(wait=False, cancel_futures=True)


async def batch_score_stocks(
    stock_codes: List[str],
    market_data: Optional[Dict] = None,
    max_concurrent: int = 5,
    timeout_per_stock: int = 60,
    use_v4_1: bool = True,
    filter_strategy: str = "balanced",
    return_ranked: bool = False,
    top_n: int = 10,
) -> Tuple[Dict, Dict, List[str]]:
    """
    便利函数：并发评分多支股票

    Args:
        stock_codes: 股票代码列表
        market_data: 市场环境数据
        max_concurrent: 最大并发数
        timeout_per_stock: 单支股票超时时间
        use_v4_1: 是否使用v4.1版本
        filter_strategy: 过滤策略
        return_ranked: 是否返回排序结果
        top_n: 返回排名前N

    Returns:
        (通过过滤的股票, 未通过过滤的股票, 失败的股票代码列表)
        或 (排序后的DataFrame, 未通过过滤的股票, 失败的股票代码列表)
    """
    scorer = AsyncOpportunityScorer(
        max_concurrent=max_concurrent,
        timeout_per_stock=timeout_per_stock,
        use_v4_1=use_v4_1,
    )

    try:
        if return_ranked:
            return await scorer.score_and_rank_stocks(
                stock_codes,
                market_data,
                show_progress=True,
                top_n=top_n,
                filter_strategy=filter_strategy,
            )
        else:
            passed, failed, errors = await scorer.score_batch_stocks(
                stock_codes,
                market_data,
                show_progress=True,
                filter_strategy=filter_strategy,
            )
            return passed, failed, errors
    finally:
        scorer.shutdown()


# 兼容同步接口的包装函数
def batch_score_stocks_sync(
    stock_codes: List[str],
    market_data: Optional[Dict] = None,
    max_concurrent: int = 5,
    timeout_per_stock: int = 60,
    use_v4_1: bool = True,
    filter_strategy: str = "balanced",
    return_ranked: bool = False,
    top_n: int = 10,
) -> Tuple[Dict, Dict, List[str]]:
    """
    同步包装函数：并发评分多支股票

    Args:
        stock_codes: 股票代码列表
        market_data: 市场环境数据
        max_concurrent: 最大并发数
        timeout_per_stock: 单支股票超时时间
        use_v4_1: 是否使用v4.1版本
        filter_strategy: 过滤策略
        return_ranked: 是否返回排序结果
        top_n: 返回排名前N

    Returns:
        (通过过滤的股票, 未通过过滤的股票, 失败的股票代码列表)
    """
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    try:
        return loop.run_until_complete(
            batch_score_stocks(
                stock_codes,
                market_data,
                max_concurrent,
                timeout_per_stock,
                use_v4_1,
                filter_strategy,
                return_ranked,
                top_n,
            )
        )
    finally:
        pass


if __name__ == "__main__":
    # 测试异步评分
    import time

    test_stocks = ["688343", "000001", "600519", "300750", "688111"]

    print("\n" + "=" * 60)
    print("异步打分系统 - 测试")
    print("=" * 60)

    start = time.time()

    async def main():
        # 测试基础评分
        passed, failed, errors = await batch_score_stocks(
            test_stocks,
            max_concurrent=3,
            timeout_per_stock=10,
            use_v4_1=False,
            filter_strategy="balanced",
        )

        print(f"\n✅ 评分完成:")
        print(f"  - 通过过滤: {len(passed)}")
        print(f"  - 未通过过滤: {len(failed)}")
        print(f"  - 评分失败: {len(errors)}")
        print(f"⏱️  耗时: {time.time() - start:.2f}s")

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n⚠️  评分被中断")
