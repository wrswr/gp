#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
批处理管理器
协调异步数据采集和评分，支持超时控制、进度跟踪、结果汇总
"""

import asyncio
import pandas as pd
from typing import List, Dict, Tuple, Optional, Callable
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
import sys
import logging
import json
import hashlib
import re

# 添加项目根目录到路径
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from analysis.async_data_collector import AsyncDataCollector
from analysis.async_opportunity_scorer import AsyncOpportunityScorer

logger = logging.getLogger(__name__)

RETIRED_WEIGHTED_REVIEW_COLUMNS = (
    "研判分(未校准)", "部分研判分(可用分项)", "部分研判有效权重(%)",
    "70/20/10评分状态", "70/20/10评分合同版本", "70/20/10分项覆盖",
    "70/20/10缺失分项", "70/20/10有效权重", "70/20/10可比组ID",
    "正式因子发布状态", "正式因子发布说明", "研判原分", "获批因子修正量",
    "评分证据状态", "评分证据说明", "信息情绪分", "技术分", "技术分项",
    "技术审查提示", "研判覆盖率", "加权覆盖率(%)",
    "5日上涨概率(历史)", "5日下跌概率(历史)", "5日平盘概率(历史)",
    "方向命中参考(历史)", "概率历史样本数", "概率样本口径", "方向历史诊断",
)


def _legacy_partial_score_export_fields(score_data: Dict) -> Dict:
    """Export legacy partial-score evidence without promoting it to a full score."""
    data = score_data if isinstance(score_data, dict) else {}
    status = str(data.get("score_status") or "unavailable")
    coverage = data.get("score_coverage")
    effective_weights = data.get("effective_weights_used")
    partial_score = data.get("partial_score") if status == "partial" else None

    def json_value(value):
        if not isinstance(value, (dict, list)):
            return None
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    return {
        "原模型部分参考分": partial_score,
        "原模型评分状态": status,
        "原模型评分覆盖": json_value(coverage),
        "原模型有效权重": json_value(effective_weights),
    }


@dataclass
class ProcessingStats:
    """处理统计信息"""

    total_stocks: int = 0
    completed_stocks: int = 0
    failed_stocks: int = 0
    collection_success: int = 0
    collection_failed: int = 0
    collection_complete_success: int = 0
    collection_partial: int = 0
    collection_no_data: int = 0
    scoring_passed: int = 0
    scoring_failed: int = 0
    scoring_errors: int = 0
    non_evaluable_stocks: int = 0
    
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None

    elapsed_seconds: float = 0.0
    avg_time_per_stock: float = 0.0

    def calculate_elapsed(self):
        """计算耗时"""
        if self.start_time and self.end_time:
            self.elapsed_seconds = (self.end_time - self.start_time).total_seconds()
            if self.completed_stocks > 0:
                self.avg_time_per_stock = self.elapsed_seconds / self.completed_stocks

    def to_dict(self) -> Dict:
        """转换为字典"""
        return asdict(self)

    def to_summary_text(self) -> str:
        """生成摘要文本"""
        success_rate = (
            (self.collection_success / self.total_stocks * 100)
            if self.total_stocks > 0
            else 0
        )
        passed_rate = (
            (self.scoring_passed / self.collection_success * 100)
            if self.collection_success > 0
            else 0
        )
        non_evaluable_line = (
            f"    ⚠️ 不可评估:   {self.non_evaluable_stocks}\n"
            if self.non_evaluable_stocks else ""
        )

        return f"""
╔════════════════════════════════════════════╗
║         批处理执行统计                      ║
╚════════════════════════════════════════════╝
  总处理股票数:     {self.total_stocks}
  原模型评分完成:  {self.completed_stocks}
  处理异常:        {self.failed_stocks}
  
  数据采集:
    至少一种数据类型成功: {self.collection_success}/{self.total_stocks} ({success_rate:.1f}%)
    全部请求类型成功:     {self.collection_complete_success}
    部分成功:             {self.collection_partial}
    完全无可用数据:       {self.collection_no_data}
    至少一种类型失败:     {self.collection_failed}
    
  评分过滤:
    ✅ 通过:       {self.scoring_passed}
    ⏭️ 未通过筛选: {self.scoring_failed}
    ❌ 评分异常:   {self.scoring_errors}
{non_evaluable_line}
    通过率:       {passed_rate:.1f}%
    
  性能指标:
    总耗时:       {self.elapsed_seconds:.2f}s
    平均/支:      {self.avg_time_per_stock:.2f}s
"""


class BatchProcessor:
    """批处理管理器 - 协调异步采集和评分"""

    def __init__(
        self,
        max_concurrent: int = 5,
        collection_timeout: int = 30,
        scoring_timeout: int = 60,
        enable_progress_bar: bool = True,
        allow_market_fetch: bool = True,
        scoring_run_id: Optional[str] = None,
        market_observation_cutoff_at: Optional[str] = None,
        market_observation_trade_date: Optional[str] = None,
        local_snapshot_only: bool = False,
    ):
        """
        初始化批处理管理器

        Args:
            max_concurrent: 最大并发数
            collection_timeout: 数据采集超时（秒）
            scoring_timeout: 评分超时（秒）
            enable_progress_bar: 是否显示进度条
            allow_market_fetch: 缺少本地行情时是否允许评分器联网补采
        """
        self.max_concurrent = max_concurrent
        self.collection_timeout = collection_timeout
        self.scoring_timeout = scoring_timeout
        self.enable_progress_bar = enable_progress_bar
        self.allow_market_fetch = bool(allow_market_fetch) and not local_snapshot_only
        self.scoring_run_id = str(scoring_run_id or "").strip() or None
        self.frozen_market_observation_cutoff_at = market_observation_cutoff_at
        self.frozen_market_observation_trade_date = market_observation_trade_date
        self.local_snapshot_only = bool(local_snapshot_only)

        self.stats = ProcessingStats()
        self.progress_callback: Optional[Callable] = None

    def set_progress_callback(self, callback: Callable[[str], None]):
        """设置进度回调函数"""
        self.progress_callback = callback

    async def process_batch(
        self,
        stock_codes: List[str],
        data_types: List[str] = None,
        market_data: Optional[Dict] = None,
        filter_strategy: str = "balanced",
        skip_scoring: bool = False,
        pit_context: Optional[Dict] = None,
    ) -> Tuple[pd.DataFrame, Dict, ProcessingStats]:
        """
        处理一批股票（完整流程：采集 → 评分 → 过滤 → 排序）

        Args:
            stock_codes: 股票代码列表
            data_types: 数据类型列表 (['fundamental', 'sentiment', 'comprehensive'])
            market_data: 市场环境数据
            filter_strategy: 过滤策略
            skip_scoring: 是否跳过评分（仅进行数据采集）
            pit_context: 显式历史点时模式上下文；该模式不会调用实时采集器或评分器

        Returns:
            (排序后的结果DataFrame, 详细结果字典, 统计信息)
        """
        if data_types is None:
            data_types = ["comprehensive"]

        # Guard the shared collection/scoring boundary as well as the HTTP job
        # parser so direct CLI/service callers cannot fetch another board.
        from data_store.stock_universe import current_stock_universe_rejection
        rejected_codes = [str(code) for code in stock_codes
                          if current_stock_universe_rejection(code)]
        if rejected_codes:
            rejected_set = set(rejected_codes)
            stock_codes = [code for code in stock_codes if str(code) not in rejected_set]
            self._log(
                f"批量研判范围为沪深主板非 ST；已排除范围外代码 {', '.join(rejected_codes[:20])}"
            )
        if not stock_codes:
            raise ValueError("暂无此股票信息（非沪深主板或 ST）")

        self.stats = ProcessingStats(
            total_stocks=len(stock_codes),
            start_time=datetime.now(),
        )

        # Historical PIT replay is intentionally fail-closed: live collectors
        # and scorers must never be reused to score an old decision timestamp.
        if pit_context is not None:
            return self._build_non_evaluable_pit_result(stock_codes, pit_context)

        self._log("🚀 开始批处理...")
        self._log(f"  📊 股票总数: {len(stock_codes)}")
        self._log(f"  🔄 数据类型: {', '.join(data_types)}")
        self._log(f"  ⏱️  采集超时: {self.collection_timeout}s")
        self._log(f"  ⏱️  评分超时: {self.scoring_timeout}s")

        # 阶段1：数据采集
        self._log("\n【阶段1】数据采集中...")
        if self.local_snapshot_only:
            # Scoring reads the frozen local repositories. The legacy collectors
            # can call providers and cannot prove their results at this cutoff.
            collected_data, collection_failed = {}, []
            self._log("本批仅使用本地冻结输入，跳过在线预采集。")
        else:
            collected_data, collection_failed = await self._collect_data_phase(
                stock_codes, data_types
            )

        self.stats.collection_success = len(collected_data)
        self._collected_for_scoring = collected_data
        self.stats.collection_failed = len(collection_failed)

        if not collected_data:
            self._log("⚠️ 预采集未返回可用数据；仍对全部输入股票运行研判评分器，缺失字段保持未知")

        # 阶段2：评分过滤（可选）
        if not skip_scoring:
            self._log("\n【阶段2】评分和过滤中...")
            # Capture one receipt-time boundary after all batch collection and
            # before the first score. Frozen market reads must ignore later
            # observation batches even when individual workers start later.
            if not self.allow_market_fetch:
                self.market_observation_cutoff_at = (
                    self.frozen_market_observation_cutoff_at
                    or datetime.now(timezone.utc).isoformat()
                )
                self.market_observation_trade_date = self.frozen_market_observation_trade_date
                if self.market_observation_trade_date is None:
                    try:
                        from zoneinfo import ZoneInfo
                        from webui.services.capture_kline_service import _expected_latest_eod_session
                        cutoff_dt = datetime.fromisoformat(
                            self.market_observation_cutoff_at.replace("Z", "+00:00")
                        )
                        if cutoff_dt.tzinfo is None or cutoff_dt.utcoffset() is None:
                            raise ValueError("market cutoff must be timezone aware")
                        self.market_observation_trade_date = _expected_latest_eod_session(
                            cutoff_dt.astimezone(ZoneInfo("Asia/Shanghai"))
                        )
                    except (ValueError, TypeError, ImportError):
                        self.market_observation_trade_date = None
            else:
                self.market_observation_cutoff_at = None
                self.market_observation_trade_date = None
            if self.market_observation_cutoff_at:
                self._log(
                    "行情输入冻结点: "
                    f"{self.market_observation_cutoff_at}，交易日 {self.market_observation_trade_date or '未知'}；"
                    "评分阶段只读该时点前已落库的来源观测"
                )
            (
                passed_stocks,
                failed_stocks,
                scoring_errors,
                scoring_error_details,
            ) = await self._scoring_phase(
                list(dict.fromkeys(str(code).strip() for code in stock_codes if str(code).strip())),
                market_data, filter_strategy
            )

            self.stats.scoring_passed = len(passed_stocks)
            self.stats.scoring_failed = len(failed_stocks)
            self.stats.scoring_errors = len(scoring_errors)
        else:
            self._log("\n【阶段2】已跳过评分（仅数据采集模式）")
            passed_stocks = {code: {} for code in collected_data.keys()}
            failed_stocks = {}
            scoring_errors = []
            scoring_error_details = []

        # 阶段3：按请求顺序整合结果
        self._log("\n【阶段3】按请求顺序整合结果...")
        result_df, detailed_results = self._aggregate_results(
            collected_data, passed_stocks, failed_stocks, scoring_error_details,
            requested_codes=stock_codes, collection_failed=collection_failed,
        )

        # Collection and scoring failures can refer to the same stock; count unique codes.
        self.stats.completed_stocks = len(passed_stocks) + len(failed_stocks)
        requested_codes = {str(code).strip() for code in stock_codes if str(code).strip()}
        no_data_codes = requested_codes - {str(code).strip() for code in collected_data}
        self.stats.failed_stocks = len(
            (set() if self.local_snapshot_only else no_data_codes)
            | {str(code).strip() for code in scoring_errors}
        )
        self.stats.end_time = datetime.now()
        self.stats.calculate_elapsed()
        # _aggregate_results initially stores a statistics snapshot; refresh it after
        # counts and end time have been finalized so the downloadable JSON agrees with the job log.
        detailed_results["statistics"] = self.stats.to_dict()

        # 显示统计
        self._log(self.stats.to_summary_text())

        return result_df, detailed_results, self.stats

    def _build_non_evaluable_pit_result(
        self, stock_codes: List[str], pit_context: Dict
    ) -> Tuple[pd.DataFrame, Dict, ProcessingStats]:
        """Persist explicit non-evaluable rows until historical PIT feeds exist."""
        from analysis.point_in_time_contract import build_non_evaluable_decision

        run_id = str(pit_context.get("run_id") or "").strip()
        decision_at = pit_context.get("decision_at")
        feature_cutoff_at = pit_context.get("feature_cutoff_at")
        model_version = str(pit_context.get("model_version") or "not_scored")
        rule_version = str(pit_context.get("rule_version") or "current-unvalidated")
        inputs_by_code = pit_context.get("inputs_by_code") or {}
        securities_by_code = pit_context.get("security_state_by_code") or {}
        reason = str(
            pit_context.get("unavailable_reason")
            or "historical_replay_sources_not_connected"
        )

        self._log(
            "⏸️ PIT 历史回放：当前数据源没有可审计的历史输入；"
            "本轮不联网采集、不调用评分器，所有代码标记为不可评估。"
        )
        ledger = []
        rows = []
        for raw_code in stock_codes:
            code = str(raw_code or "").strip()
            record = build_non_evaluable_decision(
                run_id,
                code,
                decision_at,
                feature_cutoff_at,
                model_version=model_version,
                rule_version=rule_version,
                inputs=inputs_by_code.get(code) if isinstance(inputs_by_code, dict) else None,
                security_state=securities_by_code.get(code)
                if isinstance(securities_by_code, dict)
                else None,
                unavailable_reason=reason,
            )
            ledger.append(record)
            horizon_states = {
                str(item["horizon_trading_days"]): item["state"]
                for item in record["horizons"]
            }
            rows.append(
                {
                    "股票代码": code,
                    "decision_id": record["decision_id"],
                    "decision_at": record["decision_at"],
                    "feature_cutoff_at": record["feature_cutoff_at"],
                    "PIT状态": record["status"],
                    "PIT原因": "、".join(record["reasons"]),
                    "1日标签状态": horizon_states.get("1"),
                    "3日标签状态": horizon_states.get("3"),
                    "5日标签状态": horizon_states.get("5"),
                    "模型版本": record["model_version"],
                    "规则版本": record["rule_version"],
                }
            )

        self.stats.non_evaluable_stocks = len(ledger)
        self.stats.completed_stocks = len(ledger)
        self.stats.end_time = datetime.now()
        self.stats.calculate_elapsed()
        self._log(self.stats.to_summary_text())
        return (
            pd.DataFrame(rows),
            {
                "passed": {},
                "failed": {},
                "statistics": self.stats.to_dict(),
                "pit_mode": True,
                "pit_contract_version": "pit-decision-v1",
                "decision_ledger": ledger,
            },
            self.stats,
        )

    async def _collect_data_phase(
        self, stock_codes: List[str], data_types: List[str]
    ) -> Tuple[Dict[str, Dict], List[str]]:
        """阶段1：并发采集数据"""
        collected_all = {}
        failed_all = set()
        success_by_type = []

        async with AsyncDataCollector(
            max_concurrent=self.max_concurrent,
            timeout_per_stock=self.collection_timeout,
        ) as collector:
            async def collect_type(data_type: str):
                if data_type == "fundamental":
                    return await collector.collect_batch_fundamental_data(
                        stock_codes, show_progress=False
                    )
                elif data_type == "sentiment":
                    return await collector.collect_batch_news_sentiment(
                        stock_codes, show_progress=False
                    )
                return await collector.collect_batch_comprehensive(
                        stock_codes, show_progress=False
                    )

            # The requested data types are independent. Collect them together;
            # AsyncDataCollector's shared semaphore still caps per-stock work.
            for data_type in data_types:
                self._log(f"\n  📥 并发采集 {data_type} 数据...")
            results = await asyncio.gather(
                *(collect_type(data_type) for data_type in data_types),
                return_exceptions=True,
            )

            for data_type, result in zip(data_types, results):
                if isinstance(result, Exception):
                    logger.exception(
                        "采集类型失败: %s", data_type,
                        exc_info=(type(result), result, result.__traceback__),
                    )
                    success, failed = {}, list(stock_codes)
                else:
                    success, failed = result
                success_codes = {str(code).strip() for code in success if str(code).strip()}
                success_by_type.append(success_codes)
                self._log(
                    f"  {data_type} 采集结果: 成功 {len(success_codes)}/{len(stock_codes)}，"
                    f"失败 {len(failed)}/{len(stock_codes)}"
                )

                # 合并数据
                for code in success:
                    if code not in collected_all:
                        collected_all[code] = {}
                    collected_all[code][data_type] = success[code]

                failed_all.update(failed)

        requested_codes = {str(code).strip() for code in stock_codes if str(code).strip()}
        available_codes = set(collected_all) & requested_codes
        complete_codes = (
            set.intersection(*success_by_type) & requested_codes
            if success_by_type else set()
        )
        partial_codes = available_codes - complete_codes
        no_data_codes = requested_codes - available_codes
        self.stats.collection_complete_success = len(complete_codes)
        self.stats.collection_partial = len(partial_codes)
        self.stats.collection_no_data = len(no_data_codes)

        self._log(
            "  采集汇总（按股票）: "
            f"任一类型成功 {len(available_codes)}/{len(requested_codes)}；"
            f"全部请求类型成功 {len(complete_codes)}；部分成功 {len(partial_codes)}；"
            f"完全无可用数据 {len(no_data_codes)}；至少一种类型失败 {len(failed_all & requested_codes)}"
        )

        return collected_all, list(failed_all)

    async def _scoring_phase(
        self, stock_codes: List[str], market_data: Optional[Dict], filter_strategy: str
    ) -> Tuple[Dict[str, Dict], Dict[str, Dict], List[str], List[Dict[str, str]]]:
        """阶段2：并发评分和过滤"""

        def report_scoring_progress(value):
            if not isinstance(value, dict) or not self.progress_callback:
                return
            processed = int(value.get("processed_stock_count") or 0)
            total = int(value.get("total_stock_count") or len(stock_codes))
            code = str(value.get("last_code") or "").strip()
            self._log(f"自选评分进度：{processed}/{total}" + (f" · {code}" if code else ""))

        scorer = AsyncOpportunityScorer(
            max_concurrent=self.max_concurrent,
            timeout_per_stock=self.scoring_timeout,
            use_v4_1=market_data is not None,
            allow_market_fetch=self.allow_market_fetch,
            scoring_run_id=self.scoring_run_id,
            market_observation_cutoff_at=getattr(self, "market_observation_cutoff_at", None),
            market_observation_trade_date=getattr(self, "market_observation_trade_date", None),
            local_snapshot_only=self.local_snapshot_only,
            progress_callback=report_scoring_progress,
        )
        scorer.collected_data = {
            code: {'comprehensive': {}} for code in stock_codes
        }
        scorer.collected_data.update(getattr(self, '_collected_for_scoring', {}))

        try:
            passed, failed, errors = await scorer.score_batch_stocks(
                stock_codes,
                market_data=market_data,
                show_progress=False,
                filter_strategy=filter_strategy,
            )
            error_details = scorer.get_scoring_error_details(stock_codes)
            self._log(
                f"  ✅ 评分完成: {len(passed)} 通过, {len(failed)} 未通过, {len(errors)} 异常"
            )
            for detail in error_details[:25]:
                worker_diagnostics = detail.get("worker_diagnostics") or {}
                worker_id = worker_diagnostics.get("worker_id")
                worker_state = worker_diagnostics.get("worker_state_at_timeout") or worker_diagnostics.get("worker_state")
                wait_ms = worker_diagnostics.get("wait_elapsed_ms")
                active = worker_diagnostics.get("active_workers_at_timeout") or worker_diagnostics.get("active_workers") or []
                active_summary = ", ".join(
                    f"{item.get('stock_code')}:{item.get('worker_id')}:{item.get('elapsed_ms')}ms"
                    for item in active[:5] if isinstance(item, dict)
                )
                trace = ""
                if worker_id:
                    trace = f" · worker={worker_id} · 状态={worker_state or '未知'}"
                    if wait_ms is not None:
                        trace += f" · 等待={wait_ms}ms"
                elif active_summary:
                    trace = f" · 占用线程={active_summary}"
                self._log(
                    f"  ❌ {detail['stock_code']} 评分异常 "
                    f"[{detail['phase']}/{detail['error_type']}]: {detail['message']}{trace}"
                )
            if len(error_details) > 25:
                self._log(
                    f"  … 另有 {len(error_details) - 25} 条逐股异常已写入详情文件"
                )

            return passed, failed, errors, error_details
        finally:
            scorer.shutdown()

    def _aggregate_results(
        self,
        collected_data: Dict,
        passed_stocks: Dict,
        failed_stocks: Dict,
        scoring_errors: Optional[List[Dict[str, str]]] = None,
        requested_codes: Optional[List[str]] = None,
        collection_failed: Optional[List[str]] = None,
    ) -> Tuple[pd.DataFrame, Dict]:
        """阶段3：整合结果"""
        rows = []
        pingan_day = None
        try:
            from data_store.pingan_capital_flow_source import require_current_review_access
            from webui.services.capture_kline_service import _expected_latest_eod_session

            require_current_review_access()
            pingan_day = _expected_latest_eod_session(datetime.now().astimezone())
        except Exception:  # noqa: BLE001 — optional local evidence
            logger.debug("平安盘后资金观察暂不可用", exc_info=True)

        def make_row(
            stock_code: str, score_data: Dict, filter_status: str, reason: str = "",
            processing_status: str = "已生成评分",
        ):
            scores = score_data.get("scores", {}) if isinstance(score_data, dict) else {}
            from analysis.stock_health import extract_health_metrics
            from analysis.review_evidence import build_review_evidence
            stock_collected = dict(collected_data.get(str(stock_code)) or {})
            if pingan_day:
                try:
                    from data_store.market_snapshot_repo import (
                        get_pingan_flow_conflict_count, get_verified_pingan_flow_observation,
                    )

                    exchange = "SH" if stock_code.startswith("6") else "SZ"
                    ts_code = f"{stock_code}.{exchange}"
                    stock_collected["pingan_flow_observation"] = get_verified_pingan_flow_observation(ts_code, pingan_day)
                    conflict_count = get_pingan_flow_conflict_count(ts_code, pingan_day)
                    if conflict_count:
                        stock_collected["pingan_flow_conflicts"] = {"trade_date": pingan_day, "count": conflict_count}
                except Exception:  # noqa: BLE001 — optional local evidence
                    logger.debug("读取平安资金观察失败：%s", stock_code, exc_info=True)
            # Reuse the latest locally captured related-news snapshot. This is a
            # read-only enrichment: scoring does not start another network fetch.
            try:
                from data_store import stock_related_news_repo
                news_cutoff = getattr(self, "market_observation_cutoff_at", None)
                if news_cutoff:
                    relation_snapshot = stock_related_news_repo.latest_for_code(
                        str(stock_code), received_at_cutoff=news_cutoff
                    ) or {}
                else:
                    relation_snapshot = stock_related_news_repo.latest_for_code(str(stock_code)) or {}
                if relation_snapshot.get('items'):
                    stock_collected['related_news_snapshot'] = relation_snapshot
            except Exception:  # noqa: BLE001 — optional context must not break scoring
                pass
            market_provenance = score_data.get('market_data_provenance') if isinstance(score_data, dict) else None
            review_as_of = pingan_day or (
                market_provenance.get('data_as_of') if isinstance(market_provenance, dict) else None
            )
            health_as_of = None
            try:
                if review_as_of:
                    health_as_of = datetime.fromisoformat(str(review_as_of)[:10]).date()
            except (TypeError, ValueError):
                logger.warning("研判日期无效，健康指标日期校验使用默认边界：%s", review_as_of)
            health = extract_health_metrics(stock_collected)
            turnover_lineage = {
                "source": None, "as_of": None, "received_at": None,
                "unit": None, "status": "unverified_no_exact_local_observation",
                "reference_source": None, "reference_as_of": None,
                "reference_received_at": None,
                "prior_source": health.get("data_source"),
                "prior_as_of": health.get("data_as_of_raw") or health.get("data_as_of"),
                "prior_value": health.get("turnover_rate"),
            }
            # The fundamental snapshot may contain a placeholder zero while an
            # exact, verified daily observation is already stored locally.
            # Read-only PIT lookup: never fetch during batch report assembly.
            try:
                if health_as_of is not None:
                    from data_store.market_data_service import get_historical_turnover_rate

                    turnover_day = health_as_of.isoformat()
                    turnover_result = get_historical_turnover_rate(
                        str(stock_code), turnover_day, turnover_day,
                        allow_fetch=False, required_dates=[turnover_day],
                        received_at_cutoff=getattr(self, "market_observation_cutoff_at", None),
                    )
                    exact_turnover = next((item for item in turnover_result.get("rows", [])
                                           if item.get("trade_date") == turnover_day
                                           and item.get("as_of") == turnover_day
                                           and item.get("unit") == "pct"
                                           and item.get("source") == "baostock"), None)
                    if exact_turnover:
                        stored_rate = float(exact_turnover["turnover_rate"])
                        current_rate = health.get("turnover_rate")
                        turnover_lineage.update({
                            "reference_source": exact_turnover.get("source"),
                            "reference_as_of": exact_turnover.get("as_of"),
                            "reference_received_at": exact_turnover.get("received_at"),
                            "unit": exact_turnover.get("unit"),
                        })
                        current_source_day = (
                            health.get("data_as_of")
                            if health.get("data_as_of_status") == "valid" else None
                        )
                        if (current_rate is None or float(current_rate) == 0.0
                                or current_source_day != turnover_day):
                            health["turnover_rate"] = stored_rate
                            turnover_lineage.update({
                                "source": exact_turnover.get("source"),
                                "as_of": exact_turnover.get("as_of"),
                                "received_at": exact_turnover.get("received_at"),
                            })
                            if current_rate is None:
                                health["available_count"] = int(health.get("available_count") or 0) + 1
                            turnover_lineage["status"] = (
                                "verified_local_pit_filled_missing" if current_rate is None else
                                "verified_local_pit_replaced_out_of_cutoff_snapshot"
                                if current_source_day != turnover_day else
                                "verified_local_pit_replaced_zero"
                            )
                        elif abs(float(current_rate) - stored_rate) <= 0.0001:
                            health["turnover_rate"] = stored_rate
                            turnover_lineage.update({
                                "source": exact_turnover.get("source"),
                                "as_of": exact_turnover.get("as_of"),
                                "received_at": exact_turnover.get("received_at"),
                            })
                            turnover_lineage["status"] = "verified_local_pit_matches_collected_value"
                        else:
                            # Preserve a non-zero disagreement for investigation;
                            # never silently choose between conflicting sources.
                            turnover_lineage["status"] = "source_conflict_collected_value_preserved"
            except Exception:  # noqa: BLE001 — optional read-only lineage must not block batch output
                logger.debug("读取本地PIT换手率失败：%s", stock_code, exc_info=True)
            health["turnover_rate_lineage"] = turnover_lineage
            evidence = build_review_evidence(
                stock_code, score_data, stock_collected, as_of=review_as_of,
            )
            try:
                from data_store import stock_related_news_repo
                acquisition_status = stock_related_news_repo.latest_acquisition_for_code(str(stock_code))
                if acquisition_status:
                    # Diagnostic only: provider acquisition state explains how
                    # source rows arrived; it does not change evidence eligibility.
                    evidence['source_acquisition_status'] = acquisition_status
                    evidence['source_acquisition_status']['review_cutoff_date'] = (
                        str(review_as_of)[:10] if review_as_of else None
                    )
            except Exception:  # noqa: BLE001 — diagnostics must not block scoring
                logger.debug("读取资讯采集状态失败：%s", stock_code, exc_info=True)
            try:
                from data_store.market_data_service import get_latest_security_status
                security_status = get_latest_security_status(stock_code) or {}
            except Exception:  # status evidence is optional and read-only
                security_status = {}
            score_data['review_evidence'] = evidence
            if not evidence['recommendation_eligible']:
                score_data.setdefault('legacy_recommendation', score_data.get('recommendation', ''))
                score_data['recommendation'] = f"支持依据不足，还缺{evidence['support_gap']}条；待补充，不形成推荐"
            return {
                "股票代码": stock_code,
                "综合评分": score_data.get("total_score"),
                **_legacy_partial_score_export_fields(score_data),
                "研判处理状态": processing_status,
                "评级": score_data.get("rating", "?"),
                "建议": score_data.get("recommendation", ""),
                "过滤状态": filter_status,
                "未通过原因": reason,
                "证券交易状态": security_status.get('status'),
                "证券状态交易日": security_status.get('trade_date'),
                "证券状态来源": security_status.get('source'),
                "有效独立依据数": evidence['valid_count'],
                "支持依据数": evidence['support_count'],
                "反驳依据数": evidence['oppose_count'],
                "依据完整性": '已达5条' if evidence['status'] == 'sufficient' else f"证据不足，还缺{evidence['gap']}条",
                "支持依据准入": '达标' if evidence['recommendation_eligible'] else f"待补充，还缺{evidence['support_gap']}条支持依据",
                "量化": scores.get("quantitative", 0),
                "技术": scores.get("technical", 0),
                "位置": scores.get("position_timing", 0),
                "量价": scores.get("volume_health", 0),
                "情绪": scores.get("sentiment", 0),
                "板块": scores.get("sector", 0),
                # Keep the legacy PE(TTM) export only for confirmed TTM data.
                # A generic/unknown-basis PE is exported under its explicit label.
                "PE(TTM)": health.get("pe_label") if health.get("pe_basis") == "ttm" else None,
                "PE(当前口径)": health.get("pe_label"),
                "PE口径": health.get("pe_basis_label"),
                "预期PE": health.get("pe_forward"),
                "PE数据来源": health.get("pe_data_source"),
                "PE数据日期": health.get("pe_data_as_of"),
                "PE数据新鲜度": health.get("pe_data_freshness_status"),
                "PB": health.get("pb"),
                "PS(TTM)": health.get("ps_ttm"),
                "PS数据来源": health.get("ps_data_source"),
                "PS数据日期": health.get("ps_data_as_of"),
                "PS数据接收时间": health.get("ps_data_received_at"),
                "换手率(%)": health.get("turnover_rate"),
                "换手率数据来源": turnover_lineage.get("source"),
                "换手率数据日期": turnover_lineage.get("as_of"),
                "换手率接收时间": turnover_lineage.get("received_at"),
                "换手率数据状态": turnover_lineage.get("status"),
                "换手率原采集值(%)": turnover_lineage.get("prior_value"),
                "换手率原采集来源": turnover_lineage.get("prior_source"),
                "换手率原采集日期": turnover_lineage.get("prior_as_of"),
                "换手率核验来源": turnover_lineage.get("reference_source"),
                "换手率核验日期": turnover_lineage.get("reference_as_of"),
                "换手率核验接收时间": turnover_lineage.get("reference_received_at"),
                "自由流通换手率(%)": health.get("turnover_rate_free"),
                "总市值(亿元)": health.get("total_market_cap_yi"),
                "流通市值(亿元)": health.get("float_market_cap_yi"),
                "总股本(股)": health.get("total_shares"),
                "流通股本(股)": health.get("circulating_shares"),
                "自由流通股本(股)": health.get("free_float_shares"),
                "股本数据来源": health.get("share_data_source"),
                "股本数据日期": health.get("share_data_as_of"),
                "股本数据新鲜度": health.get("share_data_freshness_status"),
                "ROE(%)": health.get("roe_pct"),
                "营收同比(%)": health.get("revenue_yoy_pct"),
                "净利同比(%)": health.get("net_profit_yoy_pct"),
                "毛利率(%)": health.get("gross_margin_pct"),
                "资产负债率(%)": health.get("debt_ratio_pct"),
                "财报报告期": health.get("financial_report_date"),
                "财报指标来源": health.get("financial_report_source"),
                "财报来源标识": health.get("financial_report_source_id"),
                "财报原文链接": health.get("financial_report_source_url"),
                "财报披露日期": health.get("financial_report_published_at"),
                "财报接收时间": health.get("financial_report_received_at"),
                "现金流来源": health.get("financial_cashflow_source"),
                "现金流来源标识": health.get("financial_cashflow_source_id"),
                "现金流接收时间": health.get("financial_cashflow_received_at"),
                "财报指标血缘状态": health.get("financial_report_lineage_status"),
                "净利润(亿元)": health.get("net_profit_yi"),
                "经营现金流(亿元)": health.get("operating_cash_flow_yi"),
                "经营现金流报告期": health.get("cash_flow_report_date"),
                "健康指标覆盖": f"{health.get('available_count', 0)}/{health.get('total_count', 0)}",
                "指标来源": health.get("data_source"),
                "指标日期": health.get("data_as_of"),
                "指标新鲜度状态": health.get("data_freshness_status"),
                "指标接收时间": health.get("data_received_at"),
                "健康数据质量提示": json.dumps(health.get("data_quality_warnings") or [], ensure_ascii=False),
                "data_as_of_status": health.get("data_as_of_status"),
                "data_as_of_raw": health.get("data_as_of_raw"),
                "data_as_of_selected_from": health.get("data_as_of_selected_from"),
                "data_as_of_selected_raw": health.get("data_as_of_selected_raw"),
            }

        for stock_code, score_data in passed_stocks.items():
            rows.append(make_row(stock_code, score_data, "通过"))

        for stock_code, fail_info in failed_stocks.items():
            score_data = fail_info.get("full_result") if isinstance(fail_info, dict) else None
            if not isinstance(score_data, dict):
                score_data = {
                    "total_score": fail_info.get("score") if isinstance(fail_info, dict) else None,
                    "rating": fail_info.get("rating") if isinstance(fail_info, dict) else None,
                }
                if isinstance(fail_info, dict):
                    fail_info['full_result'] = score_data
            reason = fail_info.get("reason", "") if isinstance(fail_info, dict) else ""
            rows.append(make_row(stock_code, score_data, "未通过", reason, "已生成评分，未通过原筛选"))

        represented = {str(row.get("股票代码") or "").strip() for row in rows}
        scoring_error_by_code = {
            str(item.get("stock_code") or "").strip(): item
            for item in (scoring_errors or [])
            if isinstance(item, dict) and str(item.get("stock_code") or "").strip()
        }
        collection_failed_codes = {
            str(item.get("stock_code") if isinstance(item, dict) else item or "").strip()
            for item in (collection_failed or [])
            if str(item.get("stock_code") if isinstance(item, dict) else item or "").strip()
        }
        all_requested = list(requested_codes or [])
        for raw_code in all_requested:
            code = str(raw_code or "").strip()
            if not code or code in represented:
                continue
            error = scoring_error_by_code.get(code)
            if error:
                phase = str(error.get("phase") or "评分")
                error_type = str(error.get("error_type") or "异常")
                status = "评分异常"
                message = str(error.get("message") or "").strip()
                if error_type == "LatestCompletedDailyBarMissingError":
                    status = "最新日线缺失"
                    detail = message[:180] or "最新已完成交易日没有经过核验的日线"
                    reason = f"{phase}阶段缺少最新已完成交易日行情；{detail}"
                elif error_type == "AdjustmentBasisConflictError":
                    status = "复权口径未确认"
                    detail = message[:180] or "前复权基准或来源口径冲突"
                    reason = f"{phase}阶段复权口径未通过核验；{detail}"
                elif error_type == "DailyRangeUnavailableError" and "日线缺口未补齐:" in message:
                    raw_dates = message.split("日线缺口未补齐:", 1)[1]
                    missing_dates = [item.strip() for item in raw_dates.split(",") if item.strip()]
                    examples = "、".join(missing_dates[:3])
                    suffix = "…" if len(missing_dates) > 3 else ""
                    detail = (
                        f"日线缺口未补齐，共 {len(missing_dates)} 个交易日"
                        + (f"（{examples}{suffix}）" if examples else "")
                    )
                    reason = f"{phase}阶段发生{error_type}；{detail}"
                elif error_type == "DailyRangeUnavailableError":
                    status = "行情校验未通过"
                    detail = message[:180] or "行情覆盖、新鲜度或数据库读取状态无法确认"
                    reason = f"{phase}阶段行情校验未通过；{detail}"
                else:
                    detail = message[:180] or "详情请查看本次任务日志"
                    reason = f"{phase}阶段发生{error_type}；{detail}"
            elif code in collection_failed_codes:
                status = "数据采集未返回"
                reason = "基础面/资讯预采集未返回可用数据；评分已按输入代码继续尝试，缺失字段保持未知。"
            else:
                status = "未返回评分"
                reason = "本次评分器未返回结果；日线走势仍可单独读取，详情请查看任务日志。"
            rows.append(make_row(code, {}, status, reason, status))
            represented.add(code)

        if rows:
            df = pd.DataFrame(rows)
            # Restore the submitted universe order after combining passed,
            # failed, and error rows. Never rank or select this review pool by
            # the retired legacy composite score.
            requested_order = {
                str(code).strip(): index
                for index, code in enumerate(requested_codes or [])
                if str(code).strip()
            }
            df["_requested_order"] = df["股票代码"].astype(str).map(requested_order)
            df["_requested_order"] = df["_requested_order"].fillna(len(requested_order))
            df = df.sort_values("_requested_order", kind="stable").drop(columns=["_requested_order"])
        else:
            df = pd.DataFrame()

        detailed = {
            "passed": passed_stocks,
            "failed": failed_stocks,
            "scoring_errors": scoring_errors or [],
            "collection_failed": list(collection_failed or []),
            "statistics": self.stats.to_dict(),
        }

        return df, detailed

    def _log(self, message: str):
        """输出日志信息"""
        if self.enable_progress_bar:
            print(message)
        logger.info(message)

        if self.progress_callback:
            self.progress_callback(message)

    def save_results(
        self,
        result_df: pd.DataFrame,
        detailed_results: Dict,
        output_dir: str = "results",
        run_context: Optional[Dict] = None,
    ):
        """保存处理结果"""
        # Old weighted-review scores are retired. Filter them at the artifact
        # boundary as well as in the WebUI so direct batch callers cannot
        # persist ratio scores into CSV/JSON snapshots.
        result_df = result_df.drop(
            columns=list(RETIRED_WEIGHTED_REVIEW_COLUMNS), errors="ignore"
        )
        output_path = Path(output_dir)
        output_path.mkdir(exist_ok=True, parents=True)

        # 保存CSV
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        context = run_context if isinstance(run_context, dict) else {}
        job_id = str(context.get("job_id") or "").strip()
        safe_job_id = re.sub(r"[^A-Za-z0-9_-]+", "", job_id)[:80]
        suffix = f"_{safe_job_id}" if safe_job_id else ""
        csv_file = output_path / f"batch_results_{timestamp}{suffix}.csv"
        result_df.to_csv(csv_file, index=False, encoding="utf-8-sig")
        self._log(f"✅ 结果已保存到: {csv_file}")

        # 保存JSON详情
        json_file = output_path / f"batch_details_{timestamp}{suffix}.json"

        def _serialize(value):
            if isinstance(value, datetime):
                return value.isoformat()
            raise TypeError(f"Unserializable type {type(value).__name__}")

        allowed_request_keys = {
            "stock_codes", "market_expansion_codes", "data_types", "filter_strategy", "skip_scoring",
            "history_start", "history_end", "pit_mode", "pit_decision_at",
            "pit_feature_cutoff_at", "max_concurrent", "collection_timeout",
            "scoring_timeout",
        }
        raw_request = context.get("request") if isinstance(context.get("request"), dict) else {}
        audit_request = {
            key: raw_request[key] for key in allowed_request_keys if key in raw_request
        }
        for code_key in ("stock_codes", "market_expansion_codes"):
            if isinstance(audit_request.get(code_key), (list, tuple)):
                audit_request[code_key] = [str(code) for code in audit_request[code_key][:500]]
        request_json = json.dumps(audit_request, ensure_ascii=False, sort_keys=True, default=_serialize)

        def _audit_code_rows(values):
            if not isinstance(values, (list, tuple)):
                return []
            rows = []
            for value in values:
                code = "" if value is None else str(value).strip()
                if code.lower() in {"nan", "none", "<na>"}:
                    code = ""
                rows.append(code)
            return rows

        def _audit_codes(values):
            result = []
            seen = set()
            for code in _audit_code_rows(values):
                if code and code not in seen:
                    seen.add(code)
                    result.append(code)
            return result

        submitted_code_rows = _audit_code_rows(
            context.get("submitted_codes") or audit_request.get("stock_codes")
        )
        submitted_codes = _audit_codes(submitted_code_rows)
        market_expansion_code_rows = _audit_code_rows(
            audit_request.get("market_expansion_codes") or []
        )
        raw_requested_code_rows = [
            *submitted_code_rows, *market_expansion_code_rows,
        ]
        raw_requested_codes = _audit_codes(raw_requested_code_rows)
        normalized_requested_codes = _audit_codes(
            context.get("normalized_requested_codes")
        ) or _audit_codes([
            *raw_requested_codes,
        ])
        raw_executable = context.get("executable_codes")
        executable_code_rows = _audit_code_rows(
            raw_executable if isinstance(raw_executable, (list, tuple))
            else audit_request.get("stock_codes")
        )
        executable_codes = _audit_codes(
            executable_code_rows
        )
        result_code_rows = _audit_code_rows(
            result_df["股票代码"].tolist() if "股票代码" in result_df.columns else []
        )
        result_codes = _audit_codes(result_code_rows)
        seen_result_codes = set()
        duplicate_result_codes = []
        for code in result_code_rows:
            if code and code in seen_result_codes and code not in duplicate_result_codes:
                duplicate_result_codes.append(code)
            elif code:
                seen_result_codes.add(code)
        blank_result_rows = sum(not code for code in result_code_rows)
        preflight_excluded_codes = _audit_codes(context.get("excluded_codes"))
        unverified_codes = _audit_codes(context.get("unverified_codes"))
        postprocess_excluded_codes = _audit_codes(
            context.get("postprocess_excluded_codes")
        )

        def _audit_reason_map(raw, codes):
            source = raw if isinstance(raw, dict) else {}
            result = {}
            missing = []
            placeholders = {
                "", "none", "null", "nan", "unknown", "unavailable", "n/a", "na",
                "reason_unavailable", "preflight_excluded_reason_unavailable",
                "postprocess_exclusion_reason_unavailable", "identity_or_source_unverified",
                "upstream_excluded", "reason missing", "not provided", "未记录",
                "reason unavailable", "not specified", "unspecified", "tbd", "todo",
                "原因未知", "原因未提供", "未提供原因", "原因缺失", "无明确原因",
                "待核验", "待补充",
            }
            for code in codes:
                raw_reason = source.get(code)
                reason = "" if raw_reason is None else str(raw_reason).strip()
                normalized_reason = reason.casefold()
                if (
                    normalized_reason in placeholders
                    or normalized_reason.endswith("_reason_unavailable")
                ):
                    result[code] = None
                    missing.append(code)
                else:
                    result[code] = reason[:160]
            return result, missing

        preflight_exclusion_reasons, preflight_exclusion_reason_missing_codes = _audit_reason_map(
            context.get("preflight_exclusion_reasons"),
            preflight_excluded_codes,
        )
        unverified_reasons, unverified_reason_missing_codes = _audit_reason_map(
            context.get("unverified_reasons"),
            unverified_codes,
        )
        postprocess_exclusion_reasons, postprocess_exclusion_reason_missing_codes = _audit_reason_map(
            context.get("postprocess_exclusion_reasons"),
            postprocess_excluded_codes,
        )
        unexplained_exclusion_codes = _audit_codes([
            *preflight_exclusion_reason_missing_codes,
            *unverified_reason_missing_codes,
            *postprocess_exclusion_reason_missing_codes,
        ])
        result_code_set = set(result_codes)
        valid_postprocess_exclusions = (
            set(postprocess_excluded_codes) - set(postprocess_exclusion_reason_missing_codes)
        )
        valid_preflight_exclusions = (
            set(preflight_excluded_codes) - set(preflight_exclusion_reason_missing_codes)
        )
        valid_unverified_codes = (
            set(unverified_codes) - set(unverified_reason_missing_codes)
        )
        missing_result_codes = [
            code for code in executable_codes
            if code not in result_code_set and code not in valid_postprocess_exclusions
        ]
        executable_set = set(executable_codes)
        unexpected_result_codes = [
            code for code in result_codes if code not in executable_set
        ]
        normalized_requested_set = set(normalized_requested_codes)
        accounted_before_execution = (
            executable_set | valid_preflight_exclusions | valid_unverified_codes
        )
        unaccounted_requested_codes = [
            code for code in normalized_requested_codes
            if code not in accounted_before_execution
        ]
        unexplained_exclusion_set = set(unexplained_exclusion_codes)
        unrequested_executable_codes = [
            code for code in executable_codes if code not in normalized_requested_set
        ]
        normalized_keys = {
            "".join(ch for ch in code if ch.isdigit())
            for code in normalized_requested_codes
        }
        normalized_keys = {key for key in normalized_keys if len(key) == 6}
        submitted_to_normalized_unaccounted_codes = [
            code for code in raw_requested_codes
            if len("".join(ch for ch in code if ch.isdigit())) != 6
            or "".join(ch for ch in code if ch.isdigit()) not in normalized_keys
        ]
        intentionally_unexecuted_codes = []
        intentional_skip_reason = None
        if audit_request.get("skip_scoring") is True and unaccounted_requested_codes:
            intentionally_unexecuted_codes = [
                code for code in unaccounted_requested_codes
                if code not in unexplained_exclusion_set
            ]
            unaccounted_requested_codes = [
                code for code in unaccounted_requested_codes
                if code in unexplained_exclusion_set
            ]
            intentional_skip_reason = "skip_scoring"
        result_complete = bool(executable_codes) and not any((
            missing_result_codes, unexpected_result_codes, duplicate_result_codes,
            blank_result_rows,
        ))
        code_flow_audit = {
            "schema_version": "batch-code-flow-v2",
            "submitted_code_rows": submitted_code_rows,
            "submitted_codes": submitted_codes,
            "market_expansion_code_rows": market_expansion_code_rows,
            "raw_requested_code_rows": raw_requested_code_rows,
            "raw_requested_codes": raw_requested_codes,
            "normalized_requested_codes": normalized_requested_codes,
            "submitted_to_normalized_unaccounted_codes": submitted_to_normalized_unaccounted_codes,
            "executable_code_rows": executable_code_rows,
            "executable_codes": executable_codes,
            "result_code_rows": result_code_rows,
            "result_codes": result_codes,
            "result_row_count": len(result_code_rows),
            "duplicate_result_codes": duplicate_result_codes,
            "blank_result_rows": blank_result_rows,
            "preflight_excluded_codes": preflight_excluded_codes,
            "preflight_exclusion_reasons": preflight_exclusion_reasons,
            "preflight_exclusion_reason_missing_codes": preflight_exclusion_reason_missing_codes,
            "unverified_codes": unverified_codes,
            "unverified_reasons": unverified_reasons,
            "unverified_reason_missing_codes": unverified_reason_missing_codes,
            "postprocess_excluded_codes": postprocess_excluded_codes,
            "postprocess_exclusion_reasons": postprocess_exclusion_reasons,
            "postprocess_exclusion_reason_missing_codes": postprocess_exclusion_reason_missing_codes,
            "unexplained_exclusion_codes": unexplained_exclusion_codes,
            "missing_result_codes": missing_result_codes,
            "unexpected_result_codes": unexpected_result_codes,
            "unaccounted_requested_codes": unaccounted_requested_codes,
            "unrequested_executable_codes": unrequested_executable_codes,
            "intentionally_unexecuted_codes": intentionally_unexecuted_codes,
            "intentional_skip_reason": intentional_skip_reason,
            "counts": {
                "submitted": len(submitted_codes),
                "submitted_rows": len(submitted_code_rows),
                "normalized_requested": len(normalized_requested_codes),
                "submitted_to_normalized_unaccounted": len(submitted_to_normalized_unaccounted_codes),
                "executable": len(executable_codes),
                "executable_rows": len(executable_code_rows),
                "result": len(result_codes),
                "result_rows": len(result_code_rows),
                "preflight_excluded": len(preflight_excluded_codes),
                "unverified": len(unverified_codes),
                "postprocess_excluded": len(postprocess_excluded_codes),
                "preflight_exclusion_reason_missing": len(preflight_exclusion_reason_missing_codes),
                "unverified_reason_missing": len(unverified_reason_missing_codes),
                "postprocess_exclusion_reason_missing": len(postprocess_exclusion_reason_missing_codes),
                "unexplained_exclusion": len(unexplained_exclusion_codes),
                "missing_result": len(missing_result_codes),
                "unexpected_result": len(unexpected_result_codes),
                "duplicate_result_codes": len(duplicate_result_codes),
                "blank_result_rows": blank_result_rows,
                "unaccounted_requested": len(unaccounted_requested_codes),
                "unrequested_executable": len(unrequested_executable_codes),
                "intentionally_unexecuted": len(intentionally_unexecuted_codes),
            },
            "result_complete_after_exclusions": result_complete if executable_codes else None,
            "end_to_end_complete": (
                result_complete and not unaccounted_requested_codes
                and not unrequested_executable_codes
                and not submitted_to_normalized_unaccounted_codes
                and not unexplained_exclusion_codes
            ),
        }
        code_flow_json = json.dumps(
            code_flow_audit, ensure_ascii=False, sort_keys=True, default=_serialize
        )

        raw_pulse = context.get("market_pulse") if isinstance(context.get("market_pulse"), dict) else None
        pulse_summary = None
        if raw_pulse is not None:
            pulse_summary = {
                key: raw_pulse.get(key)
                for key in ("level", "index_status", "index_coverage", "as_of", "degraded", "position_advice")
                if key in raw_pulse
            }
            index_keys = (
                "symbol", "ts_code", "name", "pulse", "pulse_label", "as_of",
                "close", "chg_5d", "chg_20d", "vol_ratio", "percentile_60d",
                "above_ma20", "ma20_slope",
            )
            pulse_summary["indices"] = [
                {key: card.get(key) for key in index_keys if key in card}
                for card in (raw_pulse.get("indices") or []) if isinstance(card, dict)
            ]
        pulse_json = json.dumps(pulse_summary, ensure_ascii=False, sort_keys=True, default=_serialize)
        run_audit = {
            "schema_version": "batch-audit-v2",
            "job_id": job_id or None,
            "started_at": context.get("started_at"),
            "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "request": audit_request,
            "request_sha256": hashlib.sha256(request_json.encode("utf-8")).hexdigest(),
            "code_flow": code_flow_audit,
            "code_flow_sha256": hashlib.sha256(code_flow_json.encode("utf-8")).hexdigest(),
            "market_pulse": pulse_summary,
            "market_pulse_sha256": hashlib.sha256(pulse_json.encode("utf-8")).hexdigest(),
        }

        json_safe_details = {
            "processing_errors": detailed_results.get("processing_errors", []),
            "scoring_errors": detailed_results.get("scoring_errors", []),
            "run_audit": run_audit,
            "statistics": detailed_results.get("statistics", {}),
            "passed_count": len(detailed_results.get("passed", {})),
            "failed_count": len(detailed_results.get("failed", {})),
            # “详情”文件应能解释每只股票为何通过/未通过，并展示缺失覆盖率；
            # pandas 的 JSON 编码会把 NaN 统一转换为 null，避免把缺失值伪装成 0。
            "rows": json.loads(result_df.to_json(orient="records", force_ascii=False)),
            "review_evidence": {
                str(code): score_data.get('review_evidence')
                for code, score_data in {
                    **{code: item for code, item in detailed_results.get('passed', {}).items() if isinstance(item, dict)},
                    **{code: item.get('full_result', {}) for code, item in detailed_results.get('failed', {}).items() if isinstance(item, dict)},
                }.items() if isinstance(score_data, dict) and score_data.get('review_evidence')
            },
            "pit_mode": bool(detailed_results.get("pit_mode", False)),
            "pit_contract_version": detailed_results.get("pit_contract_version"),
            "decision_ledger": detailed_results.get("decision_ledger", []),
        }

        with open(json_file, "w", encoding="utf-8") as f:
            json.dump(json_safe_details, f, ensure_ascii=False, indent=2, default=_serialize)
        self._log(f"✅ 详情已保存到: {json_file}")

        return csv_file, json_file


async def process_stocks_batch(
    stock_codes: List[str],
    data_types: List[str] = None,
    market_data: Optional[Dict] = None,
    filter_strategy: str = "balanced",
    max_concurrent: int = 5,
    collection_timeout: int = 30,
    scoring_timeout: int = 60,
    pit_context: Optional[Dict] = None,
) -> Tuple[pd.DataFrame, Dict, ProcessingStats]:
    """
    便利函数：处理一批股票

    Args:
        stock_codes: 股票代码列表
        data_types: 数据类型
        market_data: 市场环境数据
        filter_strategy: 过滤策略
        max_concurrent: 最大并发数
        collection_timeout: 采集超时
        scoring_timeout: 评分超时
        pit_context: 显式历史点时上下文；缺少历史输入时返回不可评估台账

    Returns:
        (结果DataFrame, 详细结果, 统计信息)
    """
    processor = BatchProcessor(
        max_concurrent=max_concurrent,
        collection_timeout=collection_timeout,
        scoring_timeout=scoring_timeout,
        enable_progress_bar=True,
    )

    return await processor.process_batch(
        stock_codes,
        data_types=data_types,
        market_data=market_data,
        filter_strategy=filter_strategy,
        pit_context=pit_context,
    )


# 同步包装
def process_stocks_batch_sync(
    stock_codes: List[str],
    data_types: List[str] = None,
    market_data: Optional[Dict] = None,
    filter_strategy: str = "balanced",
    max_concurrent: int = 5,
    collection_timeout: int = 30,
    scoring_timeout: int = 60,
    pit_context: Optional[Dict] = None,
) -> Tuple[pd.DataFrame, Dict, ProcessingStats]:
    """同步包装：处理一批股票"""
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    try:
        return loop.run_until_complete(
            process_stocks_batch(
                stock_codes,
                data_types,
                market_data,
                filter_strategy,
                max_concurrent,
                collection_timeout,
                scoring_timeout,
                pit_context,
            )
        )
    finally:
        pass


if __name__ == "__main__":
    # 测试批处理
    import time

    test_stocks = ["688343", "000001", "600519", "300750", "688111", "601988"]

    print("\n" + "=" * 60)
    print("批处理管理器 - 测试")
    print("=" * 60)

    start = time.time()

    async def main():
        result_df, details, stats = await process_stocks_batch(
            test_stocks,
            data_types=["comprehensive"],
            max_concurrent=3,
            collection_timeout=20,
            scoring_timeout=10,
        )

        print(f"\n📊 处理结果:\n{result_df}")
        print(f"\n⏱️  总耗时: {time.time() - start:.2f}s")

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n⚠️  处理被中断")
