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
from datetime import datetime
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
    ):
        """
        初始化批处理管理器

        Args:
            max_concurrent: 最大并发数
            collection_timeout: 数据采集超时（秒）
            scoring_timeout: 评分超时（秒）
            enable_progress_bar: 是否显示进度条
        """
        self.max_concurrent = max_concurrent
        self.collection_timeout = collection_timeout
        self.scoring_timeout = scoring_timeout
        self.enable_progress_bar = enable_progress_bar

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

        # 阶段3：结果整合和排序
        self._log("\n【阶段3】结果整合...")
        result_df, detailed_results = self._aggregate_results(
            collected_data, passed_stocks, failed_stocks, scoring_error_details,
            requested_codes=stock_codes, collection_failed=collection_failed,
        )

        # Collection and scoring failures can refer to the same stock; count unique codes.
        self.stats.completed_stocks = len(passed_stocks) + len(failed_stocks)
        requested_codes = {str(code).strip() for code in stock_codes if str(code).strip()}
        no_data_codes = requested_codes - {str(code).strip() for code in collected_data}
        self.stats.failed_stocks = len(
            no_data_codes | {str(code).strip() for code in scoring_errors}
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
            for data_type in data_types:
                self._log(f"\n  📥 采集 {data_type} 数据...")

                if data_type == "fundamental":
                    success, failed = await collector.collect_batch_fundamental_data(
                        stock_codes, show_progress=False
                    )
                elif data_type == "sentiment":
                    success, failed = await collector.collect_batch_news_sentiment(
                        stock_codes, show_progress=False
                    )
                else:  # comprehensive
                    success, failed = await collector.collect_batch_comprehensive(
                        stock_codes, show_progress=False
                    )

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
        scorer = AsyncOpportunityScorer(
            max_concurrent=self.max_concurrent,
            timeout_per_stock=self.scoring_timeout,
            use_v4_1=market_data is not None,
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
                self._log(
                    f"  ❌ {detail['stock_code']} 评分异常 "
                    f"[{detail['phase']}/{detail['error_type']}]: {detail['message']}"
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

        def make_row(
            stock_code: str, score_data: Dict, filter_status: str, reason: str = "",
            processing_status: str = "已生成评分",
        ):
            scores = score_data.get("scores", {}) if isinstance(score_data, dict) else {}
            from analysis.stock_health import extract_health_metrics
            from analysis.review_evidence import build_review_evidence
            stock_collected = dict(collected_data.get(str(stock_code)) or {})
            # Reuse the latest locally captured related-news snapshot. This is a
            # read-only enrichment: scoring does not start another network fetch.
            try:
                from data_store import stock_related_news_repo
                relation_snapshot = stock_related_news_repo.latest_for_code(str(stock_code)) or {}
                if relation_snapshot.get('items'):
                    stock_collected['related_news_snapshot'] = relation_snapshot
            except Exception:  # noqa: BLE001 — optional context must not break scoring
                pass
            health = extract_health_metrics(stock_collected)
            evidence = build_review_evidence(stock_code, score_data, stock_collected)
            try:
                from data_store.daily_market_data_service import get_latest_security_status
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
                "换手率(%)": health.get("turnover_rate"),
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
                if error_type == "DailyRangeUnavailableError" and "日线缺口未补齐:" in message:
                    raw_dates = message.split("日线缺口未补齐:", 1)[1]
                    missing_dates = [item.strip() for item in raw_dates.split(",") if item.strip()]
                    examples = "、".join(missing_dates[:3])
                    suffix = "…" if len(missing_dates) > 3 else ""
                    detail = (
                        f"日线缺口未补齐，共 {len(missing_dates)} 个交易日"
                        + (f"（{examples}{suffix}）" if examples else "")
                    )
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
            df = df.sort_values("综合评分", ascending=False)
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
            "stock_codes", "data_types", "filter_strategy", "skip_scoring",
            "history_start", "history_end", "pit_mode", "pit_decision_at",
            "pit_feature_cutoff_at", "max_concurrent", "collection_timeout",
            "scoring_timeout",
        }
        raw_request = context.get("request") if isinstance(context.get("request"), dict) else {}
        audit_request = {
            key: raw_request[key] for key in allowed_request_keys if key in raw_request
        }
        if isinstance(audit_request.get("stock_codes"), (list, tuple)):
            audit_request["stock_codes"] = [str(code) for code in audit_request["stock_codes"][:200]]
        request_json = json.dumps(audit_request, ensure_ascii=False, sort_keys=True, default=_serialize)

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
            "schema_version": "batch-audit-v1",
            "job_id": job_id or None,
            "started_at": context.get("started_at"),
            "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "request": audit_request,
            "request_sha256": hashlib.sha256(request_json.encode("utf-8")).hexdigest(),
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
