#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
异步投资机会打分系统
支持并发评分多支股票
"""

import asyncio
import pandas as pd
from typing import List, Dict, Tuple, Optional
from pathlib import Path
import sys
import logging
import re
import threading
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
    ):
        """
        初始化异步打分系统

        Args:
            max_concurrent: 最大并发任务数
            timeout_per_stock: 每支股票的超时时间（秒）
            use_v4_1: 是否使用v4.1集成版本（支持市场环境分析）
        """
        self.max_concurrent = max_concurrent
        self.timeout_per_stock = timeout_per_stock
        self.use_v4_1 = use_v4_1
        self.semaphore = asyncio.Semaphore(max_concurrent)
        
        # 初始化打分器和过滤器
        if use_v4_1:
            self.scorer = OpportunityScorerV41()
        else:
            self.scorer = OpportunityScorer()
        self.filter = ComprehensiveScoreFilter()
        
        # 线程池用于运行同步操作
        self.executor = ThreadPoolExecutor(max_workers=max_concurrent)
        self._error_lock = threading.Lock()
        self._scoring_error_details: Dict[str, Dict[str, str]] = {}
        self.collected_data: Dict[str, Dict] = {}

    def _record_scoring_error(
        self,
        stock_code: str,
        phase: str,
        error_type: str,
        message: object,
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
        with self._error_lock:
            # Keep the first failure; timed-out worker threads may finish later.
            self._scoring_error_details.setdefault(code, detail)

    def get_scoring_error_details(
        self, stock_codes: Optional[List[str]] = None
    ) -> List[Dict[str, str]]:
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

        tasks = []
        for stock_code in stock_codes:
            task = self._score_stock_with_timeout(stock_code, market_data)
            tasks.append(task)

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

    async def _score_stock_with_timeout(
        self, stock_code: str, market_data: Optional[Dict] = None
    ) -> Optional[Dict]:
        """评分单支股票（带超时控制和信号量限制）"""
        async with self.semaphore:
            try:
                loop = asyncio.get_event_loop()

                if self.use_v4_1:
                    # 使用v4.1版本（支持市场环境分析）
                    score_result = await asyncio.wait_for(
                        loop.run_in_executor(
                            self.executor,
                            self._score_v4_1_sync,
                            stock_code,
                            market_data,
                        ),
                        timeout=self.timeout_per_stock,
                    )
                else:
                    # 使用基础版本
                    score_result = await asyncio.wait_for(
                        loop.run_in_executor(
                            self.executor,
                            self._score_base_sync,
                            stock_code,
                        ),
                        timeout=self.timeout_per_stock,
                    )

                return score_result

            except asyncio.TimeoutError:
                message = f"评分超过 {self.timeout_per_stock}s 超时"
                self._record_scoring_error(
                    stock_code, "scoring", "TimeoutError", message
                )
                logger.warning("%s %s", stock_code, message)
                return None
            except Exception as e:
                message = _safe_error_message(e)
                self._record_scoring_error(
                    stock_code, "scoring", type(e).__name__, message
                )
                logger.error(
                    "%s 评分异常 [%s]: %s", stock_code, type(e).__name__, message
                )
                return None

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
            result['news_data'] = comprehensive.get('sentiment_data') or entry.get('sentiment') or {}
        return result

    def _score_v4_1_sync(
        self, stock_code: str, market_data: Optional[Dict] = None
    ) -> Optional[Dict]:
        """同步评分（v4.1版本）"""
        try:
            result = self.scorer.analyze_and_score(stock_code, market_data, **self._collected_inputs(stock_code))
            return result
        except Exception as e:
            message = _safe_error_message(e)
            self._record_scoring_error(
                stock_code, "scoring", type(e).__name__, message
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
            result = self.scorer.calculate_comprehensive_score(stock_code, **self._collected_inputs(stock_code))
            return result
        except Exception as e:
            message = _safe_error_message(e)
            self._record_scoring_error(
                stock_code, "scoring", type(e).__name__, message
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
