#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
投资机会多维度打分系统 v5.6 - 深度回测优化版
=====================================

v5.6更新（13824组合网格搜索优化，Top3: 5d=+3.42%, wr=54.9%）:
- 卖出占优惩罚: sell_signals > buy_signals 扣5分（回测: sell_ratio>0.1表现差-3.25%）
- 评分甜蜜区奖励: 65-75分区间加5分（回测: 70-75分区间最优+1.16%）
- 过高评分惩罚: 88分以上扣5分（回测: 85+分反而-1.94%, wr仅25.6%，过拟合信号）

v5.5基础（保留）:
- 牛股/妖股动量识别: 7种模式，最多+25分，惩罚回收最多15分
- 涨停条件淘汰: chase>=50或buy>8才淘汰（非一刀切）
- 技术面动量豁免: 均线多头/妖股模式/启动模式可绕过tech<60
- 量化基准分55，买入奖励上限18
- 惩罚累计上限30分
- 移除大市值惩罚

核心设计理念（顶级游资/操盘手思维）:
1. 反追涨：已涨股票是风险，调整到位才是机会
2. 低吸高抛：关注底部启动信号，惩罚高位追涨
3. 信号稀缺性：重视少数先行信号，而非同质化信号堆积
4. 量价验证：资金流入是核心，情绪是反指标
5. 风险优先：宁可错过，不可套牢

整合量化模型、技术面、情绪面、板块、基本面、事件等多维度进行综合评分
"""

import os
import sys
import json
import math
import re
import unicodedata
import pandas as pd
import numpy as np
from typing import Any, Dict, Optional, Tuple
import logging
import time
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FeatureTimeout
from contextvars import copy_context
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)

from analysis.technical_analysis import TechnicalAnalysis, QuantitativeModels
from analysis.investor_sentiment import InvestorSentimentAnalyzer
from analysis.fundamental_data_collector import FundamentalDataCollector
from analysis.financial_quality_assessment import assess_financial_quality
from analysis.news_sentiment_collector import NewsSentimentCollector
from analysis.event_analyzer import EventAnalyzer
from analysis.scoring_rules import (
    LIVE_PATTERN_COVERED_RULES, RULESET_VERSION,
    evaluate_shared_rules, is_degraded_quant,
)
from analysis.price_action_assessment import assess_daily_price_action
from data_store.data_coverage_repo import AdjustmentBasisConflictError
from data_store.ohlcv_fetch import DailyRangeUnavailableError, LatestCompletedDailyBarMissingError
from data_store.market_data_service import get_daily

SCORING_LOGIC_VERSION = f"{RULESET_VERSION}-fundamental-news-dedup-financial-quality-v4-no-repeat-quant-quote-session"
_OPTIONAL_FEATURE_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix='review-optional')
_LATEST_REVIEW_DAY_LOCK = threading.Lock()
_LATEST_REVIEW_DAY_CACHE: dict[tuple[str, bool], str] = {}
_WEIGHTED_SCORE_COMPONENTS = (
    ('quantitative', 'quantitative', 0.12),
    ('technical', 'technical', 0.18),
    ('momentum', 'position_timing', 0.22),
    ('volume_health', 'volume_health', 0.20),
    ('sentiment', 'sentiment', 0.02),
    ('sector', 'sector', 0.08),
    ('fundamental', 'fundamental', 0.05),
    ('events', 'events', 0.04),
    ('dragon_tiger', 'dragon_tiger', 0.06),
    ('liquidity', 'liquidity', 0.08),
)


def _is_finite_number(value):
    return (not isinstance(value, bool) and isinstance(value, (int, float, np.number))
            and bool(np.isfinite(value)))


def _optional_score_is_available(score, details=None):
    """Only a finite score backed by non-degraded evidence is usable."""
    if not _is_finite_number(score):
        return False
    if not np.isfinite(score):
        return False
    if not isinstance(details, dict):
        details = {}
    if details.get('available') is False or details.get('degraded') is True:
        return False
    if details.get('error'):
        return False
    if details.get('status') in {'timeout', 'unavailable', 'error'}:
        return False
    return True


def _set_optional_feature_result(result, name, score, details):
    """Store optional feature evidence without turning absence into a neutral score."""
    if not isinstance(details, dict):
        details = {'error': '因子详情格式无效'}
    available = _optional_score_is_available(score, details)
    status = details.get('status') or ('available' if available else 'unavailable')
    result['scores'][name] = score if available else None
    result['details'][name] = details
    result.setdefault('factor_status', {})[name] = {
        'available': available,
        'status': status,
        'error': details.get('error'),
    }
    return result['scores'][name], details


def _weighted_score_summary(scores, details, weights):
    """Return an unchanged full score or a separately labelled partial score."""
    weighted_total = 0.0
    available_weight = 0.0
    total_weight = 0.0
    available_dimensions = []
    missing_dimensions = []
    component_weights = {}

    for score_key, weight_key, default_weight in _WEIGHTED_SCORE_COMPONENTS:
        if score_key == 'momentum':
            raw_weight = weights.get(weight_key, weights.get('momentum', default_weight))
        else:
            raw_weight = weights.get(weight_key, default_weight)
        try:
            weight = float(raw_weight)
        except (TypeError, ValueError):
            weight = 0.0
        if not np.isfinite(weight) or weight <= 0:
            continue

        total_weight += weight
        component_weights[score_key] = weight
        if _optional_score_is_available(scores.get(score_key), details.get(score_key)):
            weighted_total += scores[score_key] * weight
            available_weight += weight
            available_dimensions.append(score_key)
        else:
            missing_dimensions.append(score_key)

    expected_count = len(available_dimensions) + len(missing_dimensions)
    coverage_pct = (available_weight / total_weight * 100.0) if total_weight > 0 else 0.0
    if total_weight <= 0 or available_weight <= 0:
        status = 'unavailable'
        score = None
        effective_weights = {}
    elif missing_dimensions:
        status = 'partial'
        score = weighted_total / available_weight
        effective_weights = {
            name: weight / available_weight
            for name, weight in component_weights.items()
            if name in available_dimensions
        }
    else:
        status = 'full'
        # Do not normalize complete inputs: this is the same weighted sum the
        # existing scorer used, preserving established complete-input scores.
        score = weighted_total
        effective_weights = dict(component_weights)

    return {
        'status': status,
        'score': score,
        'coverage': {
            'available_dimension_count': len(available_dimensions),
            'expected_dimension_count': expected_count,
            'available_weight': round(available_weight, 8),
            'total_weight': round(total_weight, 8),
            'coverage_pct': round(coverage_pct, 2),
            'available_dimensions': available_dimensions,
            'missing_dimensions': missing_dimensions,
        },
        'effective_weights': effective_weights,
    }


def _finalize_score_result(result, score, summary, get_rating, get_recommendation):
    """Keep partial numeric output out of fields consumed as a complete score."""
    status = summary['status']
    result['score_status'] = status
    result['score_coverage'] = summary['coverage']
    result['effective_weights_used'] = summary['effective_weights']
    result['total_score'] = None
    result['partial_score'] = None
    result['rating'] = None
    result['recommendation'] = ''

    if status == 'full':
        result['total_score'] = round(score, 2)
        result['rating'] = get_rating(score)
        result['recommendation'] = get_recommendation(result['rating'])
    elif status == 'partial':
        result['partial_score'] = round(score, 2)
        coverage_pct = summary['coverage']['coverage_pct']
        result['recommendation'] = f'评分数据不完整（覆盖{coverage_pct:.1f}%），仅供参考；暂不评级/推荐'
    else:
        result['recommendation'] = '评分数据不可用；暂不评级/推荐'


def _submit_optional_feature(callback):
    """Start bounded optional work before waiting, so independent factors overlap."""
    started_at = time.monotonic()
    future = _OPTIONAL_FEATURE_POOL.submit(copy_context().run, callback)
    return future, started_at


def _resolve_optional_feature(name, future, started_at, timeout=6.0):
    """Return an optional result or a truthful timeout/unavailable status."""
    remaining = max(0.0, float(timeout) - (time.monotonic() - started_at))
    try:
        return future.result(timeout=remaining)
    except FeatureTimeout:
        future.cancel()
        return None, {'available': False, 'degraded': True,
                      'error': f'{name}超过{timeout:g}秒等待上限', 'status': 'timeout'}
    except Exception as exc:
        return None, {'available': False, 'degraded': True,
                      'error': type(exc).__name__, 'status': 'unavailable'}


def _bounded_optional_feature(name, callback, timeout=6.0):
    """Bound optional network work; missing input never counts as usable data."""
    future, started_at = _submit_optional_feature(callback)
    return _resolve_optional_feature(name, future, started_at, timeout)

try:
    from analysis.advanced_analysis import AdvancedAnalyzer
    ADVANCED_ANALYSIS_AVAILABLE = True
except ImportError:
    ADVANCED_ANALYSIS_AVAILABLE = False
    logger = logging.getLogger(__name__)
    logger.warning("高级分析模块未加载，部分功能不可用")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _news_dedup_keys(title: str, url: str) -> tuple[str, str]:
    """Return stable title/URL keys so syndicated headlines do not stack bonuses."""
    normalized_title = re.sub(
        r"[\W_]+", "", unicodedata.normalize("NFKC", str(title or "")).lower()
    )
    normalized_url = ""
    try:
        parts = urlsplit(str(url or "").strip())
        if parts.scheme and parts.netloc:
            query = sorted(
                (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                if not key.lower().startswith("utm_") and key.lower() not in {"spm", "from", "share_source"}
            )
            normalized_url = urlunsplit((
                parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"),
                urlencode(query), "",
            ))
    except (TypeError, ValueError):
        normalized_url = ""
    return normalized_title, normalized_url


def write_signals_sidecar(results, report_path):
    """Persist per-stock structured risk signals next to the markdown report.

    `results` are the rich per-stock dicts the scorer already builds. Sidecar is
    `<report stem>.signals.json` in the same directory. Best-effort: a flat list
    keyed by code with the fields the command-center risk engine needs.
    """
    from pathlib import Path

    report_path = Path(report_path)
    out = report_path.with_suffix("").with_suffix(".signals.json")
    payload = []
    for r in results or []:
        rs = dict(r.get("risk_signals") or {})
        total_score = r.get("total_score")
        if total_score is None:
            total_score = r.get("score")
        payload.append({
            "code": r.get("code") or r.get("stock_code"),
            "name": r.get("name") or r.get("stock_name"),
            "total_score": total_score,
            "rating": r.get("rating"),
            "sector_score": (r.get("scores") or {}).get("sector"),
            "degraded": bool(r.get("degraded")),  # v24: 数据缺失降级标记透传
            "risk_signals": {
                "chase": rs.get("chase"),
                "rsi": rs.get("rsi"),
                "day_change": rs.get("day_change"),
                "change_3d": rs.get("change_3d"),
                "change_5d": rs.get("change_5d"),
                "sell_signals": rs.get("sell_signals"),
                "quant_score": rs.get("quant_score"),
                "limit_up_streak": rs.get("limit_up_streak"),
                "is_st": rs.get("is_st", False),
                "halt": rs.get("halt", False),
            },
        })
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


class OpportunityScorer:
    """
    投资机会多维度打分系统 v4.0 - 游资思维重构版

    核心改进（游资思维）:
    1. 动量评分：反追涨逻辑，已涨股票扣分，调整到位加分
    2. 量化信号：评估信号稀缺性和质量，而非简单数量累加
    3. 技术筛选：多重共振+入场时机判断
    4. 情绪分析：作为反指标处理，过度乐观反而扣分
    5. 流动性筛选：成交额/换手率门槛检查
    6. 一票否决：恢复并强化风控机制
    """

    # 评级阈值配置 (v4.0 - 提高门槛，宁缺毋滥)
    RATING_THRESHOLDS = {
        'S': 85,   # S级 ≥85 强烈推荐
        'A+': 82,  # A+级 82-85
        'A': 78,   # A级 78-82
        'B': 70,   # B级 70-78
        'C': 0     # C级 <70
    }

    # 维度权重配置 (v5.1 深度回测数据驱动优化版)
    # 深度回测发现（2065条记录多因子分析）:
    #   - 量化分数90+收益-4.29% vs 0-50收益+4.03%（量化维度存在反转效应）
    #   - 卖出信号0-1收益+3.26%(wr 52.9%) - 低卖出信号是最强正向因子
    #   - RSI 85+收益-7.33% - 超买是最强负向因子
    #   - 位置时机（追高风险）与收益相关-0.14 - 仍是核心维度
    #   - 板块90+收益-4.29%，但80-90收益+11.54% - 非线性关系
    # 权重总和=1.0
    DIMENSION_WEIGHTS = {
        'position_timing': 0.12, # 【v22微调】从0.15降至0.12，减少对位置的依赖
        'volume_health': 0.24,   # 【v22提高】量价结构特征，提高权重（不识别下单者身份）
        'technical': 0.12,       # 【v22提高】技术分析，S级高分收益好
        'quantitative': 0.30,    # 【v22微降】买入信号多=胜率高，保留高权重
        'liquidity': 0.05,       # 流动性
        'sector': 0.08,          # 【v22提高】板块强度有区分度
        'dragon_tiger': 0.06,    # 龙虎榜
        'fundamental': 0.03,     # 【v22降低】基本面权重降低
        'events': 0.00,          # 【v21归零】回测中返回中性值,无实际贡献
        'sentiment': 0.00,       # 情绪面
    }

    # 一票否决阈值 (v4.0 强化风控)
    EXCLUSION_RULES = {
        'max_change_60d': 60,          # 【收紧】60日涨幅超60%一票否决（原80%）
        'max_change_20d': 40,          # 【收紧】20日涨幅超40%一票否决（原50%）
        'max_distance_from_high': 5,   # 距离年内高点<5%一票否决
        # 'min_avg_amount_20d': 3000,    # 20日均成交额<3000万一票否决（已移除）
        # 'min_turnover_rate': 0.5,      # 换手率<0.5%一票否决（已移除）
        'max_consecutive_up': 6,       # 【收紧】连涨超6天一票否决（原7天）
        'min_profit_yoy': -70,         # 利润同比下滑超70%一票否决
    }

    # 动态权重模板（总和均为1.0）- v5.1 深度回测数据驱动优化版
    # 深度回测多因子分析结论:
    #   - 量化维度存在反转效应: 分数越高实际收益越差, 需大幅降权
    #   - 低卖出信号(0-1)是最强正向因子(+3.26%, 52.9%胜率)
    #   - RSI 85+是最强负向因子(-7.33%/5d)
    #   - 3日涨幅>=15%后5日收益-4.99%(18.6%胜率), 需要强力过滤
    DYNAMIC_WEIGHT_PROFILES = {
        # 基础模板 (v19 提权量化模型)
        'base': {
            'position_timing': 0.22,
            'volume_health': 0.22,
            'technical': 0.08,
            'quantitative': 0.25,
            'liquidity': 0.05,
            'sector': 0.05,
            'dragon_tiger': 0.06,
            'fundamental': 0.04,
            'events': 0.03,
            'sentiment': 0.00,
        },
        # 底部启动模板：强化低位+量价，量化适度提权
        'bottom_start': {
            'position_timing': 0.28,
            'volume_health': 0.26,
            'technical': 0.10,
            'quantitative': 0.18,
            'liquidity': 0.04,
            'sector': 0.04,
            'dragon_tiger': 0.04,
            'fundamental': 0.04,
            'events': 0.02,
            'sentiment': 0.00,
        },
        # 趋势接力模板：量化提权
        'trend_continuation': {
            'position_timing': 0.20,
            'volume_health': 0.20,
            'technical': 0.10,
            'quantitative': 0.26,
            'liquidity': 0.04,
            'sector': 0.05,
            'dragon_tiger': 0.06,
            'fundamental': 0.04,
            'events': 0.05,
            'sentiment': 0.00,
        },
        # 消息驱动模板：量化适度提权
        'news_driven': {
            'position_timing': 0.20,
            'volume_health': 0.18,
            'technical': 0.08,
            'quantitative': 0.20,
            'liquidity': 0.04,
            'sector': 0.06,
            'dragon_tiger': 0.06,
            'fundamental': 0.04,
            'events': 0.10,
            'sentiment': 0.04,
        },
    }

    # 兼容旧接口：映射旧维度名到新维度
    _LEGACY_DIMENSION_MAP = {
        'momentum': 'position_timing',
        'dragon_tiger': 'liquidity',
    }

    def __init__(self):
        """初始化打分系统 v4.5"""
        self.RATING_THRESHOLDS = dict(type(self).RATING_THRESHOLDS)
        self.DIMENSION_WEIGHTS = dict(type(self).DIMENSION_WEIGHTS)
        self.EXCLUSION_RULES = dict(type(self).EXCLUSION_RULES)
        self._load_runtime_config()

        if ADVANCED_ANALYSIS_AVAILABLE:
            self.advanced_analyzer = AdvancedAnalyzer()
        else:
            self.advanced_analyzer = None

        # 初始化共享的数据获取器（复用连接，避免频繁初始化）
        self._data_fetcher = None
        # 关键：延迟初始化，避免启动阶段卡在Playwright/爬虫组件初始化上。
        # 这不改变任何业务逻辑，只改变初始化时机：真正需要取历史数据时再初始化。
        self._lazy_data_fetcher = os.environ.get('KRONOS_LAZY_DATA_FETCHER', '1').strip().lower() in ('1', 'true', 'yes', 'on')
        if not self._lazy_data_fetcher:
            self._init_data_fetcher()

    def _load_runtime_config(self):
        # 统一路径(env > user 目录 > 仓库 config),与 auto_backtest 写入侧一致,
        # 避免桌面打包 App 与 CLI 各自读写一份配置导致两侧评分参数漂移。
        try:
            from webui.services.paths import scoring_config_path
            config_path = str(scoring_config_path())
        except Exception:
            config_path = os.environ.get(
                'KRONOS_SCORING_CONFIG',
                os.path.join(project_root, 'config', 'scoring_runtime_config.json')
            )
        if not os.path.exists(config_path):
            return

        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                config_data = json.load(f)
        except Exception as e:
            logger.warning(f"加载运行时评分配置失败: {e}")
            return

        try:
            rating_thresholds = config_data.get('rating_thresholds')
            if isinstance(rating_thresholds, dict):
                merged = dict(self.RATING_THRESHOLDS)
                for key, value in rating_thresholds.items():
                    if key in merged:
                        merged[key] = int(value)
                self.RATING_THRESHOLDS = merged

            dimension_weights = config_data.get('dimension_weights')
            if isinstance(dimension_weights, dict):
                merged = dict(self.DIMENSION_WEIGHTS)
                for key, value in dimension_weights.items():
                    if key in merged:
                        merged[key] = float(value)
                weight_sum = sum(merged.values())
                if weight_sum > 0:
                    merged = {k: v / weight_sum for k, v in merged.items()}
                self.DIMENSION_WEIGHTS = merged

            exclusion_rules = config_data.get('exclusion_rules')
            if isinstance(exclusion_rules, dict):
                merged = dict(self.EXCLUSION_RULES)
                for key, value in exclusion_rules.items():
                    if key in merged:
                        merged[key] = float(value)
                self.EXCLUSION_RULES = merged

            logger.info(f"✓ 已加载运行时评分配置: {config_path}")
        except Exception as e:
            logger.warning(f"应用运行时评分配置失败: {e}")

    def _init_data_fetcher(self):
        """初始化共享数据获取器"""
        if self._data_fetcher is not None:
            return
        try:
            t0 = time.time()
            logger.info("开始初始化共享数据获取器（MultiSourceDataFetcher）...")
            from scripts.fetch_data import MultiSourceDataFetcher
            self._data_fetcher = MultiSourceDataFetcher()
            logger.info(f"✓ 共享数据获取器初始化成功（耗时 {time.time() - t0:.2f}s）")
        except Exception as e:
            logger.warning(f"共享数据获取器初始化失败: {e}")
            self._data_fetcher = None

    def close(self):
        """关闭数据获取器"""
        if self._data_fetcher:
            try:
                import asyncio
                try:
                    asyncio.run(self._data_fetcher.close())
                except RuntimeError:
                    loop = asyncio.new_event_loop()
                    try:
                        loop.run_until_complete(self._data_fetcher.close())
                    finally:
                        loop.close()
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:532 non-fatal exception: %s", _exc)
            self._data_fetcher = None

    def calculate_comprehensive_score(self, stock_code: str,
                                     historical_data: Optional[pd.DataFrame] = None,
                                     global_hot_news: Optional[list] = None,
                                     fundamental_data: Optional[Dict] = None,
                                     market_data: Optional[Dict] = None,
                                     news_data: Optional[Dict] = None,
                                     allow_market_fetch: bool = True,
                                     market_observation_cutoff_at: Optional[str] = None,
                                     market_observation_trade_date: Optional[str] = None,
                                     local_snapshot_only: bool = False) -> Dict:
        """
        计算综合评分

        Args:
            stock_code: 股票代码（6位数字，如 "000001"）
            historical_data: 历史K线数据（可选，如果不提供则自动获取）
            global_hot_news: 全市场热门新闻（可选，用于事件面加分）
            fundamental_data: 外部传入的基本面数据（可选，包含PE/PB/市值/增长率等，用于加速）

        Returns:
            {
                'total_score': 78.5,  # 综合得分 0-100
                'rating': 'A',  # 评级 S/A+/A/B/C
                'recommendation': '良好投资机会',
                'scores': {
                    'quantitative': 85.0,  # 量化模型得分
                    'technical': 72.0,     # 技术分析得分
                    'sentiment': 68.0,     # 股民情绪得分
                    'sector': 75.0,        # 板块情绪得分
                    'fundamental': 60.0,   # 基本面得分
                    'events': 55.0         # 消息面得分
                },
                'details': {
                    # 各维度的详细数据
                }
            }
        """
        logger.info(f"开始计算 {stock_code} 的综合评分...")
        if local_snapshot_only:
            allow_market_fetch = False

        # 初始化结果
        result = {
            'stock_code': stock_code,
            'scoring_logic_version': SCORING_LOGIC_VERSION,
            'total_score': None,
            'partial_score': None,
            'score_status': 'unavailable',
            'score_coverage': None,
            'effective_weights_used': None,
            'rating': None,
            'recommendation': '',
            'scores': {
                'quantitative': None, 'technical': None, 'momentum': None,
                'volume_health': None, 'liquidity': None, 'sentiment': None,
                'sector': None, 'fundamental': None, 'events': None,
                'dragon_tiger': None
            },
            'details': {},
            'factor_status': {
                name: {'available': None, 'status': 'pending', 'error': None}
                for name in ('quantitative', 'technical', 'momentum', 'volume_health',
                             'liquidity', 'sentiment', 'sector', 'fundamental',
                             'events', 'dragon_tiger')
            },
            'exclusion_flags': [],
            'score_adjustments': []
        }

        try:
            # 准备历史数据，避免技术面/量化评分为0
            if historical_data is None or (hasattr(historical_data, 'empty') and historical_data.empty):
                historical_data = self._fetch_historical_data(
                    stock_code, allow_fetch=allow_market_fetch,
                    observation_cutoff_at=market_observation_cutoff_at,
                    observation_trade_date=market_observation_trade_date,
                )

            market_provenance = (getattr(historical_data, 'attrs', {}) or {}).get('market_data')
            if isinstance(market_provenance, dict):
                contract = market_provenance.get('adjustment_contract') or {}
                market_input_sha256 = None
                if historical_data is not None and not historical_data.empty:
                    try:
                        from data_store.data_coverage_repo import payload_sha256
                        market_input_sha256 = payload_sha256(historical_data.tail(500))
                    except (TypeError, ValueError, KeyError):
                        market_input_sha256 = None
                result['market_data_provenance'] = {
                    'source': market_provenance.get('source'),
                    'adjustment_mode': contract.get('adjustment_mode'),
                    'basis_reference': contract.get('basis_reference'),
                    'basis_reference_status': contract.get('basis_reference_status'),
                    'coverage_status': market_provenance.get('coverage_status'),
                    'data_as_of': market_provenance.get('data_as_of'),
                    'expected_session_count': market_provenance.get('expected_session_count'),
                    'observed_session_count': market_provenance.get('observed_session_count'),
                    'missing_session_count': market_provenance.get('missing_session_count'),
                    'missing_sessions': market_provenance.get('missing_sessions', []),
                    'missing_session_interpretation': market_provenance.get('missing_session_interpretation'),
                    'observation_cutoff_at': market_provenance.get('observation_cutoff_at'),
                    'trade_date': market_observation_trade_date or market_provenance.get('data_as_of'),
                    'input_sha256': market_input_sha256,
                    'observation_batch_refs': list(contract.get('_observation_batches') or []),
                }
                latest_observation = contract.get('_latest_bar_observation')
                if (isinstance(latest_observation, dict)
                        and latest_observation.get('trade_date') == str(market_provenance.get('data_as_of') or '')[:10]
                        and not historical_data.empty
                        and latest_observation.get('close') == float(historical_data.iloc[-1]['close'])):
                    result['market_data_provenance']['latest_bar_observation'] = dict(latest_observation)
                if market_provenance.get('data_stale') is True:
                    actual = str(market_provenance.get('data_as_of') or '')[:10] or '未知'
                    missing_count = market_provenance.get('missing_session_count')
                    raise LatestCompletedDailyBarMissingError(
                        f"{stock_code}: 最新有效前复权日线为 {actual}，"
                        f"请求区间缺 {missing_count or '待核实'} 个交易日，"
                        "且缺少最新已完成交易日，已暂停本次评分",
                        provenance=result['market_data_provenance'],
                    )
            # 盘后研判严格锚定最近一个已完成交易日；不叠加无日期/可能属于当天的行情快照。
            price_changes = self._calculate_price_changes(historical_data)
            result['details']['price_changes'] = price_changes
            try:
                from analysis.factors.daily_structure import compute_daily_structure_factors
                if historical_data is not None and not historical_data.empty:
                    tail_df = historical_data.tail(90)
                    struct_rows = []
                    for idx_val, row in tail_df.iterrows():
                        d_val = row.get('date') if 'date' in tail_df.columns else (
                            row.get('timestamps') if 'timestamps' in tail_df.columns else idx_val
                        )
                        struct_rows.append({
                            'date': str(d_val)[:10],
                            'open': row.get('open'),
                            'high': row.get('high'),
                            'low': row.get('low'),
                            'close': row.get('close'),
                            'volume': row.get('volume'),
                            'amount': row.get('amount'),
                        })
                    struct_res = compute_daily_structure_factors(struct_rows)
                    if struct_res.get('overall_status') in ('ready', 'partial'):
                        result['details']['structure_factors'] = struct_res.get('values') or {}
                        result['details']['structure_factors_meta'] = {
                            'factor_version': struct_res.get('factor_version'),
                            'overall_status': struct_res.get('overall_status'),
                            'availability': struct_res.get('availability'),
                            'last_bar_at': struct_res.get('last_bar_at'),
                        }
            except Exception as e:
                logger.debug(f"计算候选结构因子失败（不影响正式评分）: {e}")

            try:
                from analysis.chip_distribution import compute_chip_distribution
                if historical_data is not None and not historical_data.empty:
                    chip_df = historical_data.tail(130)
                    chip_rows = [
                        {
                            'open': row.get('open'),
                            'high': row.get('high'),
                            'low': row.get('low'),
                            'close': row.get('close'),
                            'volume': row.get('volume'),
                        }
                        for _, row in chip_df.iterrows()
                    ]
                    chip_res = compute_chip_distribution(chip_rows, window=120, bin_count=60)
                    if chip_res.get('available'):
                        result['details']['chip_distribution'] = chip_res
            except Exception as e:
                logger.debug(f"计算筹码盈亏分布失败（不影响正式评分）: {e}")

            # 8. 基本面评分 (10%)
            # v4.1.1 修复：确保在流动性评分前获取完整基本面数据
            if local_snapshot_only and not market_observation_cutoff_at:
                fundamental_data = {}
            elif market_observation_cutoff_at:
                # Pre-collected live fundamentals have no frozen receipt contract.
                # Re-read only local, timestamp-verified observations for this cohort.
                collector = FundamentalDataCollector(
                    stock_code, minimal_api_mode=True,
                    valuation_received_at_cutoff=market_observation_cutoff_at,
                    valuation_trade_date=market_observation_trade_date,
                )
                fundamental_data = collector.get_comprehensive_data()
            if fundamental_data is None and local_snapshot_only:
                fundamental_data = {}
            if fundamental_data is None:
                try:
                    collector = FundamentalDataCollector(stock_code)
                    fundamental_data = collector.get_comprehensive_data()
                except Exception as e:
                    logger.warning(f"预加载基本面数据失败: {e}")

            fundamental_score, fundamental_details = self._score_fundamental(stock_code, external_data=fundamental_data)
            if isinstance(fundamental_details, dict) and isinstance(fundamental_data, dict):
                _val_meta = fundamental_data.get('valuation') or {}
                _rep_meta = fundamental_data.get('financial_reports') or {}
                if not fundamental_details.get('data_source'):
                    _fsrc = _val_meta.get('data_source') or _rep_meta.get('data_source')
                    if _fsrc:
                        fundamental_details['data_source'] = str(_fsrc)
                if not fundamental_details.get('data_as_of'):
                    _fasof = _val_meta.get('data_as_of') or _rep_meta.get('published_at') or _rep_meta.get('report_date')
                    if _fasof:
                        fundamental_details['data_as_of'] = str(_fasof)[:10]
            fundamental_score, fundamental_details = _set_optional_feature_result(result, 'fundamental', fundamental_score, fundamental_details)

            # ========== 超大市值过滤机制（已放开）==========
            # 用户要求放开大市值限制，不再过滤超大市值股票
            market_cap_yi = fundamental_details.get('market_cap_yi', 0)
            if not isinstance(market_cap_yi, (int, float)):
                market_cap_yi = 0

            # ========== v4.1 流动性前置优化 ==========
            # 1. 【v4.1调整】流动性评分 (8%) - 前置计算，确保一票否决可用
            liquidity_score, liquidity_details = self._score_liquidity(
                stock_code, historical_data, fundamental_data,
                **({'received_at_cutoff': market_observation_cutoff_at} if market_observation_cutoff_at else {}),
            )
            liquidity_score, liquidity_details = _set_optional_feature_result(result, 'liquidity', liquidity_score, liquidity_details)

            # 2. 量化模型评分 (18%)
            quant_score, quant_details = self._score_quantitative_models(stock_code, historical_data)
            quant_score, quant_details = _set_optional_feature_result(result, 'quantitative', quant_score, quant_details)
            # v24: degraded 标记 — 仅"历史数据缺失"才算降级run, quant 正常算出的低分不算
            result['degraded'] = is_degraded_quant(quant_details)

            # 弱量化信号保留为风险线索，仍完成其他维度，避免人为制造覆盖缺失。
            quant_buy = quant_details.get('buy_count')
            quant_sell = quant_details.get('sell_count')
            if _is_finite_number(quant_buy) and _is_finite_number(quant_sell) and quant_buy < quant_sell:
                logger.info(f"{stock_code} 量化信号偏弱(买{quant_buy}<卖{quant_sell})，继续完整分析")
                result['details']['quantitative']['review_warning'] = '买入信号少于卖出信号；继续分析其余维度，不据此跳过报告'

            # 3. 技术分析评分 (12%)
            tech_score, tech_details = self._score_technical_analysis(stock_code, historical_data)
            tech_score, tech_details = _set_optional_feature_result(result, 'technical', tech_score, tech_details)

            # 4. 短期动量评分 (18%)
            momentum_score, momentum_details = self._score_momentum(stock_code, historical_data)
            momentum_score, momentum_details = _set_optional_feature_result(result, 'momentum', momentum_score, momentum_details)

            # 5. 量价健康度评分 (12%)
            volume_health_score, volume_health_details = self._score_volume_health(stock_code, historical_data)
            volume_health_score, volume_health_details = _set_optional_feature_result(result, 'volume_health', volume_health_score, volume_health_details)

            # Producer-side lineage: stamp actual consumed historical_data provenance onto bar-derived factors.
            _bar_src = str((market_provenance or {}).get('source') or '').strip() if isinstance(market_provenance, dict) else ''
            _bar_as_of = str((market_provenance or {}).get('data_as_of') or '').strip()[:10] if isinstance(market_provenance, dict) else ''
            if _bar_src or _bar_as_of:
                for _bar_factor in ('quantitative', 'technical', 'momentum', 'volume_health'):
                    _fdet = result['details'].get(_bar_factor)
                    if isinstance(_fdet, dict) and result['scores'].get(_bar_factor) is not None:
                        if _bar_src and not _fdet.get('data_source'):
                            _fdet['data_source'] = _bar_src
                        if _bar_as_of and not _fdet.get('data_as_of'):
                            _fdet['data_as_of'] = _bar_as_of
                        if not _fdet.get('data_status') and not _fdet.get('status'):
                            _fdet['data_status'] = 'available'

            # 6. 情绪、板块、事件和龙虎榜互不依赖，先并发采集，再按各自时限结算。
            max_sentiment_weight = max(
                self.DIMENSION_WEIGHTS.get('sentiment', 0),
                max(profile.get('sentiment', 0) for profile in self.DYNAMIC_WEIGHT_PROFILES.values())
            )
            sentiment_future = None
            sentiment_started_at = None
            if local_snapshot_only or max_sentiment_weight <= 0.01:
                sentiment_score = None
                sentiment_details = {
                    'skipped': True, 'available': False,
                    'status': 'unavailable' if local_snapshot_only else 'not_required',
                    'reason': ('本地冻结模式缺少已核验情绪代理输入' if local_snapshot_only
                               else f'情绪权重过小({max_sentiment_weight:.3f})，本轮不评分'),
                    'scoring_method': 'v4.2_skip_low_weight'
                }
                result['factor_status']['sentiment'] = {
                    'available': False if local_snapshot_only else None,
                    'status': 'unavailable' if local_snapshot_only else 'not_required',
                    'error': '缺少已核验的本地情绪输入' if local_snapshot_only else None,
                }
                logger.debug(f"{stock_code} 情绪分析已跳过（权重={max_sentiment_weight:.3f}）")
            else:
                sentiment_future, sentiment_started_at = _submit_optional_feature(
                    lambda: self._score_investor_sentiment(
                        stock_code, momentum_details,
                        review_day=str((market_provenance or {}).get('data_as_of') or '')[:10] or None,
                    )
                )

            sector_as_of = (
                str(market_provenance.get('data_as_of') or '')[:10]
                if isinstance(market_provenance, dict) else ''
            )
            sector_future, sector_started_at = _submit_optional_feature(
                lambda: self._score_sector_sentiment(stock_code, as_of=sector_as_of,
                                                     local_only=local_snapshot_only)
            )

            event_review_day = (
                str(
                    market_observation_trade_date
                    or ((market_provenance or {}).get('data_as_of')
                        if isinstance(market_provenance, dict) else '')
                    or ''
                )[:10] or None
            )
            if news_data is None:
                events_future, events_started_at = _submit_optional_feature(
                    lambda: self._score_events(
                        stock_code, global_hot_news=global_hot_news, review_day=event_review_day,
                        received_at_cutoff=market_observation_cutoff_at)
                )
            else:
                events_future, events_started_at = _submit_optional_feature(
                    lambda: self._score_events(
                        stock_code, global_hot_news=global_hot_news, news_data=news_data,
                        review_day=event_review_day,
                        received_at_cutoff=market_observation_cutoff_at)
                )

            dragon_review_day = str((market_provenance or {}).get('data_as_of') or '')[:10] or None
            if local_snapshot_only:
                dragon_future, dragon_started_at = None, None
            else:
                dragon_future, dragon_started_at = _submit_optional_feature(
                    lambda: self._score_dragon_tiger(stock_code, {}, review_day=dragon_review_day)
                )

            if sentiment_future is not None:
                sentiment_score, sentiment_details = _resolve_optional_feature(
                    '情绪', sentiment_future, sentiment_started_at, 45.0)
                sentiment_score, sentiment_details = _set_optional_feature_result(
                    result, 'sentiment', sentiment_score, sentiment_details)
            else:
                result['scores']['sentiment'] = sentiment_score
                result['details']['sentiment'] = sentiment_details

            sector_score, sector_details = _resolve_optional_feature(
                '板块', sector_future, sector_started_at, 20.0)
            sector_score, sector_details = _set_optional_feature_result(
                result, 'sector', sector_score, sector_details)

            events_score, events_details = _resolve_optional_feature(
                '事件', events_future, events_started_at, 20.0)
            events_score, events_details = _set_optional_feature_result(
                result, 'events', events_score, events_details)

            if local_snapshot_only:
                dragon_tiger_score, dragon_tiger_details = None, {
                    'available': False, 'status': 'unavailable', 'error': '缺少冻结龙虎榜证据'}
            else:
                dragon_tiger_score, dragon_tiger_details = _resolve_optional_feature(
                    '龙虎榜', dragon_future, dragon_started_at, 40.0)
            dragon_tiger_score, dragon_tiger_details = _set_optional_feature_result(
                result, 'dragon_tiger', dragon_tiger_score, dragon_tiger_details)

            # 11. 低位启动检测 (额外加分)
            low_pos_bonus, low_pos_details = self._check_low_position_start(stock_code, historical_data)
            if low_pos_bonus > 0:
                result['details']['low_position_start'] = low_pos_details

            # 12. 一票否决检查（流动性数据已在步骤1计算完毕）
            exclusion_flags = self._check_exclusion_rules(result, historical_data, low_pos_bonus)
            result['exclusion_flags'] = exclusion_flags

            # 选择动态权重
            weights_used, weight_mode = self._select_dynamic_weights(result)

            # Missing weighted dimensions are excluded and the available weights
            # are renormalized only for the separately-labelled partial score.
            score_summary = _weighted_score_summary(
                result['scores'], result['details'], weights_used,
            )
            if score_summary['status'] == 'unavailable':
                result['score_status'] = 'unavailable'
                result['score_coverage'] = score_summary['coverage']
                result['effective_weights_used'] = {}
                result['weights_used'] = weights_used
                result['weight_mode'] = weight_mode
                result['recommendation'] = '评分数据不可用；暂不评级/推荐'
                return result
            total_score = score_summary['score']

            # v23+ P0-2: 保存基础七维加权分,用于最终单调性硬约束
            # 防止"基础分弱但靠单点爆点冲到 82+"的票污染 A 级
            base_seven_dim_score = total_score

            # [已放开] 超大市值惩罚机制 - 用户要求放开大市值限制，不再扣分

            # [新增] 卖出信号一票否决/降权机制
            # 如果量化评分过低(<45)或卖出信号多于买入信号，强制压低总分
            # 这里的目的是防止其他维度（如消息面/技术面）掩盖了模型给出的卖出信号
            quant_sell_count = quant_details.get('sell_count')
            quant_buy_count = quant_details.get('buy_count')

            quant_cap_limit = None
            score_adjustments = result.get('score_adjustments', [])
            
            if _is_finite_number(quant_score) and quant_score < 45:
                logger.info(f"{stock_code} 量化评分过低({quant_score})，触发总分封顶限制")
                score_adjustments.append(f"量化评分过低({quant_score:.1f})，触发总分封顶限制")
                quant_cap_limit = 60.0
            
            if _is_finite_number(quant_sell_count) and _is_finite_number(quant_buy_count) and quant_sell_count > quant_buy_count and quant_sell_count > 0:
                penalty = 15
                if quant_sell_count > 3:
                    penalty += 15
                total_score -= penalty
                logger.info(f"{stock_code} 卖出信号({quant_sell_count}) > 买入信号({quant_buy_count})，总分扣除 {penalty} 分")

            # [新增] 量化买入信号额外加权
            # 如果买入信号占主导，额外奖励总分，确保好股票能被选出
            quant_buy_bonus = (self._compute_total_score_quant_buy_bonus(quant_buy_count, quant_sell_count, quant_score) if _is_finite_number(quant_buy_count) and _is_finite_number(quant_sell_count) and _is_finite_number(quant_score) else 0.0)
            if quant_buy_bonus > 0:
                before = total_score
                total_score = self._apply_headroom_bonus(total_score, quant_buy_bonus)
                logger.info(
                    f"{stock_code} 量化买入信号主导({quant_buy_count} > {quant_sell_count})，"
                    f"总分额外奖励 {quant_buy_bonus} 分(有效+{total_score - before:.2f})"
                )
            
            # 应用低位启动加分 (直接加在总分上，因为这是强信号)
            if low_pos_bonus > 0:
                if not (_is_finite_number(quant_score) and _is_finite_number(tech_score)):
                    low_pos_bonus = 0
                # 增加左侧交易保护：如果技术面和量化评分过低，屏蔽或减少加分
                is_left_side_risky = False
                
                # 检查1：基础评分过低 (量化和技术面都偏弱)
                if _is_finite_number(quant_score) and _is_finite_number(tech_score) and quant_score < 40 and tech_score < 40:
                    is_left_side_risky = True
                
                # 检查2：严重趋势卖出信号
                tech_signals = result['details']['technical'].get('signals', [])
                if any('处于年线下方' in s or '处于60日线下方' in s for s in tech_signals):
                     # 如果处于长期均线下方，且量化评分很低(<45)，视为接飞刀风险大
                     if _is_finite_number(quant_score) and quant_score < 45:
                         is_left_side_risky = True
                
                # 检查3：MACD死叉 (如果技术面有死叉信号)
                if any('死叉' in s for s in tech_signals):
                    # 死叉状态下，要求量化评分较高(>50)才允许抄底
                    if _is_finite_number(quant_score) and quant_score < 50:
                        is_left_side_risky = True

                if is_left_side_risky:
                    logger.info(f"{stock_code} 屏蔽低位启动加分(原+{low_pos_bonus}): 技术({tech_score})/量化({quant_score})评分过低或趋势向下，避免左侧接飞刀")
                    low_pos_bonus = 0
                else:
                    before = total_score
                    total_score = self._apply_headroom_bonus(total_score, low_pos_bonus)
                    logger.info(f"{stock_code} 触发低位启动加分: +{low_pos_bonus}(有效+{total_score - before:.2f})")

            if quant_cap_limit is not None:
                total_score = min(total_score, quant_cap_limit)

            # v23+ P0-1 / v24: 量化分极端共识 S 级硬约束
            # 实测 qs >= 95 胜率 42.86%(低于基线)。扣分部分已统一由共享规则
            # (scoring_rules.qs_extreme, -18, 走 v5.4 惩罚池) 承担, 此处仅保留
            # "强制不进入 S 级(≤84)" 的档位防线
            if _is_finite_number(quant_score) and quant_score >= 95:
                total_score = min(total_score, 84.0)
                logger.info(f"{stock_code} 量化分极端共识({quant_score:.0f}>=95) 反指标处理: 限 ≤ 84 (扣分由v24共享规则承担)")
                score_adjustments.append(f"量化分极端({quant_score:.0f}): 限 A 级以下(过度共识反指标)")

            total_score = self._clamp_score(total_score)

            # 一票否决：风险标记，降低评分（v8.0: 不淘汰，仅扣分，含上限保护）
            if exclusion_flags:
                # 区分严重风险（🚨）和警告风险（⚠️）
                critical_flags = [f for f in exclusion_flags if '🚨' in f]
                warning_flags = [f for f in exclusion_flags if '⚠️' in f]

                # v8.0: 严重风险扣分有上限，避免与后续v5.4惩罚重复叠加导致分数过低
                # 最多扣15分（原: 每个严重风险-15无上限，容易导致3个风险扣-45）
                raw_penalty = len(critical_flags) * 15 + len(warning_flags) * 5
                penalty = min(raw_penalty, 15)
                total_score = max(0, total_score - penalty)
                logger.warning(f"{stock_code} 风险标记: 严重{len(critical_flags)}个/警告{len(warning_flags)}个, 扣除{penalty}分(原始{raw_penalty})")

            # ========== v24 共享奖惩规则池（sim/live 同源, 含累计上限） ==========
            # 事后奖惩规则统一来自 analysis/scoring_rules.py (RULESET v24),
            # 与 scripts/simulate_v5_backtest.py 消费同一套规则, 消除双轨漂移。
            # 历史分歧处理见 scoring_rules.py 模块 docstring:
            # - 移除 live 的 chase>=75 +4 / >=50 +2 奖励 (v24#2, 方向冲突源头)
            # - 移除 live 的 RSI 60-80 +3 奖励 (回测无证据)
            # - 板块过热/死区惩罚并入本池 (此前在池外不受上限保护)

            v54_total_penalty = 0  # 追踪惩罚累计值
            v54_total_bonus = 0    # 追踪奖励累计值
            V54_PENALTY_CAP = 25   # v20优化: 30→25 (更稳健, 避免过度惩罚)

            # --- 因子提取 (牛股Pattern块仍需这些变量) ---
            chase_risk_score = result.get('advanced_analysis', {}).get('overall_score', {}).get('risk_metrics', {}).get('chase_risk_score')
            if not _is_finite_number(chase_risk_score):
                chase_risk_score = result.get('details', {}).get('momentum', {}).get('chase_risk_score')
            if not _is_finite_number(chase_risk_score): chase_risk_score = None

            _rsi_raw = tech_details.get('RSI')  # 不设默认: RSI缺失时共享规则不触发(不伪造黄金区)
            rsi_for_rules = _rsi_raw if isinstance(_rsi_raw, (int, float)) and not isinstance(_rsi_raw, bool) else None
            current_rsi = rsi_for_rules

            price_changes = result.get('details', {}).get('price_changes', {})
            today_change = price_changes.get('change_1d')
            change_3d = price_changes.get('change_3d')
            change_5d = price_changes.get('change_5d')

            # --- 共享规则评估 ---
            # skip: 涨停/低chase/动量启动奖励由下方 v5.5 牛股Pattern块实现, 避免重复计分
            shared_factors = {
                'rsi': rsi_for_rules,
                'chase_risk': chase_risk_score if isinstance(chase_risk_score, (int, float)) else None,
                'change_3d': change_3d,
                'change_5d': change_5d,
                'day_change': today_change,
                'quant_score': quant_score,
                'tech_score': tech_score,
                'sector_score': sector_score,
                'buy_signals': quant_buy_count,
                'sell_signals': quant_sell_count,
            }
            # v25: 主力资金/期指多空增量因子(只读本地 SQLite, 与 sim 同一取数实现;
            # 数据缺失/过期 → None, 共享规则按约定不触发)
            try:
                from analysis.factor_history import live_extra_factors
                shared_factors.update(live_extra_factors(stock_code))
            except Exception as _fh_exc:  # noqa: BLE001
                logger.debug(f"{stock_code} v25增量因子跳过: {_fh_exc}")
            shared_hits = evaluate_shared_rules(shared_factors, skip=LIVE_PATTERN_COVERED_RULES)
            for hit in shared_hits:
                if hit.delta < 0:
                    v54_total_penalty += -hit.delta
                else:
                    v54_total_bonus += hit.delta
                logger.info(f"{stock_code} 共享规则[{RULESET_VERSION}] {hit.rule}: {hit.detail}")
                score_adjustments.append(f"[{RULESET_VERSION}]{hit.detail}")

            # === 应用惩罚（含上限保护） ===
            actual_penalty = min(v54_total_penalty, V54_PENALTY_CAP)
            if v54_total_penalty > V54_PENALTY_CAP:
                logger.info(f"{stock_code} 惩罚触及上限: 原始惩罚{v54_total_penalty}分, 实际扣除{actual_penalty}分(上限{V54_PENALTY_CAP})")
                score_adjustments.append(f"惩罚触及上限: 原始惩罚{v54_total_penalty}分, 实际扣除{actual_penalty}分(上限{V54_PENALTY_CAP})")
            total_score -= actual_penalty

            # 7. 低买入信号奖励 — 已移除(v8.0优化): 回测验证无正向效果

            # v21移除: RSI超卖奖励 (真回测RSI<40仅5样本,不可靠)
            # v21移除: RSI黄金区间奖励 (真回测RSI 40-50: 41.7%wr/-1.04%, 负效果)

            # 9. 正向奖励: 买入信号占优 — v10优化: 移除

            # v21移除: sell=0奖励 (真回测sell=0: 38.5%wr/-2.53%, 负效果)

            # 10. v9优化: 量化适中奖励 — 移除

            # v21移除: qs<50奖励 (真回测仅6样本,不可靠)

            # v25移除: v21 buy_count 梯度奖励(+2..+10) — 全量回测(1487行)全面反向:
            # buy>=10: 37.1%wr / >=12: 29.9% / >=14: 19.4%, 双半窗一致低于基线(40.3%);
            # 与 sim 侧 sim_net_buy_gradient=0 同步关闭, 移除后 A>B 倒挂与 [82,85) 断层修复。
            # 证据与裁决: analysis/scoring_rules.py v25 docstring #4。

            # v21新增: 高位股奖励 (真回测pos>=0.7: 49.1%wr/+2.57%)
            position_pct_val = result.get('details', {}).get('momentum', {}).get('position_pct')
            if _is_finite_number(position_pct_val):
                if position_pct_val >= 0.7:
                    pos_bonus = 3  # 高位=强势
                    v54_total_bonus += pos_bonus
                    logger.info(f"{stock_code} 高位强势奖励: pos={position_pct_val:.2f}>=0.7, 加{pos_bonus}分")

            total_score += v54_total_bonus

            # ========== v5.5 牛股/妖股动量识别机制 ==========
            # 核心理念: 不是所有高动量股都是追高，真正的牛股有明确的动量特征
            # 识别到牛股模式时给予额外加分，并部分回收惩罚
            momentum_bonus = 0
            momentum_signals = []

            # 获取关键动量数据
            momentum_details = result.get('details', {}).get('momentum', {})
            volume_details = result.get('details', {}).get('volume_health', {})
            tech_details_for_momentum = result.get('details', {}).get('technical', {})

            position_pct = momentum_details.get('position_pct')
            consecutive_up = momentum_details.get('consecutive_up_days')
            volume_ratio = volume_details.get('volume_ratio')
            volume_health_level = volume_details.get('volume_health')
            ma_status = tech_details_for_momentum.get('MA_status')
            macd_status = tech_details_for_momentum.get('MACD_status')
            vol_price_status = tech_details_for_momentum.get('vol_price_status')
            bollinger_width = tech_details_for_momentum.get('Bollinger_width')

            # 量价模式检测
            vol_patterns = volume_details.get('volume_price_patterns', {})
            vol_up_price_up = vol_patterns.get('vol_up_price_up', {})
            vol_up_pu_days = vol_up_price_up.get('consecutive_days') if isinstance(vol_up_price_up, dict) else None
            vol_up_pu_strength = vol_up_price_up.get('pattern_strength') if isinstance(vol_up_price_up, dict) else None

            # Pattern 1: 均线多头排列 + 量价配合 = 趋势确认牛股 (+12分)
            if isinstance(ma_status, str) and '多头排列' in ma_status:
                if vol_price_status in ['放量上涨', '缩量回调']:
                    momentum_bonus += 12
                    momentum_signals.append(f'趋势确认({ma_status}+{vol_price_status}):+12')
                elif vol_price_status == '缩量上涨':
                    momentum_bonus += 6
                    momentum_signals.append(f'趋势延续({ma_status}+缩量上涨):+6')

            # Pattern 2: 底部放量启动 = 主力进场 (+10分)
            if _is_finite_number(position_pct) and _is_finite_number(volume_ratio) and _is_finite_number(today_change) and position_pct < 0.40 and volume_ratio > 1.5 and today_change >= 3:
                momentum_bonus += 10
                momentum_signals.append(f'底部放量启动(pos={position_pct:.0%},vol={volume_ratio:.1f}x,涨{today_change:.1f}%):+10')

            # Pattern 3: 连续放量上涨 = 强势攻击 (+8~15分)
            if _is_finite_number(vol_up_pu_days) and vol_up_pu_days >= 3:
                if vol_up_pu_strength in ['strong', 'very_strong']:
                    mb = 15
                else:
                    mb = 8
                momentum_bonus += mb
                momentum_signals.append(f'连续放量上涨{vol_up_pu_days}日({vol_up_pu_strength}):+{mb}')
            elif _is_finite_number(vol_up_pu_days) and vol_up_pu_days >= 2:
                momentum_bonus += 5
                momentum_signals.append(f'放量上涨{vol_up_pu_days}日:+5')

            # Pattern 4: 连续上涨 + 量价健康 = 主力控盘 (+8分)
            if _is_finite_number(consecutive_up) and consecutive_up >= 3 and volume_health_level in ['健康', '非常健康']:
                momentum_bonus += 8
                momentum_signals.append(f'连涨{consecutive_up}日+量价健康:+8')
            elif _is_finite_number(consecutive_up) and consecutive_up >= 2 and _is_finite_number(today_change) and today_change >= 3:
                momentum_bonus += 4
                momentum_signals.append(f'连涨{consecutive_up}日+今涨{today_change:.1f}%:+4')

            # Pattern 5: 布林收窄后突破 = 变盘启动 (+8分)
            if _is_finite_number(bollinger_width) and bollinger_width < 10 and _is_finite_number(today_change) and today_change >= 3:
                momentum_bonus += 8
                momentum_signals.append(f'布林收窄突破(宽{bollinger_width:.1f}%+涨{today_change:.1f}%):+8')

            # Pattern 6: MACD金叉共振 + RSI黄金区间 (+6分)
            if isinstance(macd_status, str) and '金叉' in macd_status and _is_finite_number(current_rsi) and 55 <= current_rsi <= 80:
                momentum_bonus += 6
                momentum_signals.append(f'MACD金叉+RSI黄金区({current_rsi:.0f}):+6')

            # Pattern 7 已禁用（反马后炮治理 2026-12-04）：
            # 原规则对单日大涨 >=7% / >=9.5% 直接加 +10~+12 分并触发最高 +12 分惩罚回收，
            # 属于典型的事后追高放大器（涨完才把原模型分拉高）。此处彻底关闭单日脉冲加分。

            # 应用动量奖励（上限15分, v21缩减避免超100）
            momentum_bonus = min(15, momentum_bonus)

            # v20优化: 动量回收严格限制在已扣分的50%以内
            # 防止高风险票通过动量回收净加分, 导致排序不稳定
            penalty_recovery = 0
            if momentum_bonus >= 10 and actual_penalty > 0:
                penalty_recovery = min(actual_penalty // 2, 12)  # v20: 回收上限15→12, 且不超过已扣分50%
                momentum_signals.append(f'惩罚回收(动量抵消):+{penalty_recovery}')

            total_score += momentum_bonus + penalty_recovery

            if momentum_signals:
                result['momentum_pattern'] = momentum_signals
                logger.info(f"{stock_code} 牛股动量识别: {', '.join(momentum_signals)} (总+{momentum_bonus + penalty_recovery}分)")
                score_adjustments.append(f"牛股动量识别: {', '.join(momentum_signals)} (总+{momentum_bonus + penalty_recovery}分)")

            # ========== v5.6 回测新因子优化 ==========
            # 基于13824组合网格搜索发现的新有效因子

            # 1. 卖出信号占优惩罚 — v9优化: 移除（全量回测验证无效）
            # if quant_sell_count > quant_buy_count:

            # ========== v8.0 算法优化: 卖出信号强化惩罚 ==========
            # v9优化: 卖出信号绝对数量惩罚已移除（全量回测验证无效）
            # if quant_sell_count >= 5:

            # v10优化: 追高+超买组合风险惩罚（移除，与独立惩罚冗余）
            # if isinstance(chase_risk_score, (int, float)) and isinstance(current_rsi, (int, float)):
            #     if chase_risk_score > 30 and current_rsi > 60:

            # v21移除: 低追高+低RSI组合奖励 (真回测: 低chase/低RSI都是差信号)
            # 原: chase<25且RSI<50加8分

            # v24: 板块过热/死区惩罚已统一并入共享规则池 (scoring_rules.sector_hot /
            # sector_dead, U型连续函数), 此处不再单独扣分

            # v21移除: 技术面虚高惩罚 (真回测tech>=80: 41.2%wr, 不算差)
            # 已核验 technical 分是唯一来源；缺失时保持 None。

            # v21移除: 评分过高惩罚 (真回测74-76=49.5%/+4.06%, 高分是好事!)
            # 原: score>=76扣min(15, (score-76)*1.2), 阻止了S/A级产生

            # 2. 评分甜蜜区奖励 — v10优化: 移除（回测验证无正向效果）
            # if 63 <= total_score <= 69:

            # 3. 过高评分惩罚 — v11优化: 移除（阻止S级产生，回测验证pen=0最优）
            # if total_score >= 79:
            #     high_score_penalty = 8
            #     total_score -= high_score_penalty

            # v21: 总分clamp到0-100
            total_score = max(0, min(100, total_score))

            # v23+ P0-2: [82, 85) 单调性硬约束
            # 实测此区间胜率 51.5%,反低于 [80, 82) 的 58.6%。根因:基础分弱但靠单点
            # 爆点(如涨停 +10 + 趋势确认 +12)冲入 82+。此规则强制要求多维共振才能进入
            # 修复后预期 [82, 85) 段质量回升,A 级整体可信度恢复单调
            try:
                _base_seven = float(base_seven_dim_score)
            except Exception:
                _base_seven = total_score
            if _base_seven < 70.0 and 82.0 <= total_score < 85.0:
                _capped = 81.5
                logger.info(f"{stock_code} 单调性硬约束: 基础七维分{_base_seven:.1f}<70 但加分后冲到{total_score:.1f}, 压回{_capped} (防止单点爆冲 A 级)")
                score_adjustments.append(f"单调性约束: 基础分{_base_seven:.1f}<70, 总分压回{_capped} (避免单点爆冲)")
                total_score = _capped

            _finalize_score_result(
                result, total_score, score_summary,
                self._get_rating, self._get_recommendation,
            )
            result['weights_used'] = weights_used
            result['weight_mode'] = weight_mode

            # ========== v21 置信度分级标记 ==========
            # 总分已clamp至100, 阈值与原始一致
            if result['score_status'] != 'full':
                result['confidence_tier'] = None
                result['confidence_label'] = '数据不完整，置信度未评级'
            elif total_score >= 85:
                result['confidence_tier'] = 'S'
                result['confidence_label'] = '强烈推荐'
                logger.info(f"{stock_code} 置信度: S级(强烈推荐) - 评分{total_score:.0f}>=85")
            elif total_score >= 78:
                result['confidence_tier'] = 'A'
                result['confidence_label'] = '可考虑'
                logger.info(f"{stock_code} 置信度: A级(可考虑) - 评分{total_score:.0f}>=78")
            elif total_score >= 70:
                result['confidence_tier'] = 'B'
                result['confidence_label'] = '谨慎'
                logger.info(f"{stock_code} 置信度: B级(谨慎) - 评分{total_score:.0f}>=70")
            else:
                result['confidence_tier'] = 'C'
                result['confidence_label'] = '观望'

            if local_snapshot_only:
                result['advanced_analysis_status'] = 'unavailable_in_local_snapshot_mode'
            if not local_snapshot_only and self.advanced_analyzer is not None and historical_data is not None:
                try:
                    advanced_result = self.advanced_analyzer.full_analysis(
                        stock_code=stock_code,
                        historical_data=historical_data,
                        fundamental_data=fundamental_data,
                        market_data=market_data
                    )
                    result['advanced_analysis'] = advanced_result
                    
                    adv_score = advanced_result.get('overall_score', {}).get('final_score')
                    if (result['score_status'] == 'full'
                            and isinstance(adv_score, (int, float)) and np.isfinite(adv_score)):
                        combined_score = self._clamp_score(result['total_score'] * 0.7 + adv_score * 0.3)
                        result['combined_score'] = round(combined_score, 2)
                        result['combined_rating'] = self._get_rating(combined_score)
                        logger.info(f"{stock_code} 高级分析完成: 基础{result['total_score']}分 + 高级{adv_score}分 = 综合{combined_score}分")
                        result.get('score_adjustments', []).append(
                            f"高级分析完成: 基础{result['total_score']:.2f}分 + 高级{float(adv_score):.2f}分 = 综合{combined_score:.3f}分"
                        )
                    else:
                        result['score_adjustments'].append('高级分析数据不足，未参与综合评分；资金流等无权限维度已跳过')
                except Exception as adv_e:
                    logger.warning(f"{stock_code} 高级分析失败: {adv_e}")

            logger.info(f"使用权重模式: {weight_mode} -> {weights_used}")

            final_score = result.get('combined_score', result['total_score'])
            final_rating = result.get('combined_rating', result['rating'])
            if final_score != result['total_score'] or final_rating != result['rating']:
                logger.info(
                    f"✓ {stock_code} 最终报告评分: {final_score}分 ({final_rating}级)；"
                    f"基础评分: {result['total_score']}分 ({result['rating']}级)"
                )
            else:
                logger.info(f"✓ {stock_code} 最终报告评分: {final_score}分 ({final_rating}级)")

        except (AdjustmentBasisConflictError, DailyRangeUnavailableError):
            # Strict current-review data gates must not return a partial score.
            raise
        except Exception as e:
            logger.error(f"计算 {stock_code} 综合评分失败: {e}", exc_info=True)

        return result

    @staticmethod
    def _normalize_historical_df(df: Optional[pd.DataFrame]) -> Optional[pd.DataFrame]:
        if df is None or df.empty:
            return None
        work = df.copy()
        work.attrs.update(getattr(df, 'attrs', {}) or {})
        column_mapping = {
            'trade_date': 'timestamps',
            'timestamp': 'timestamps',
            'date': 'timestamps',
            'vol': 'volume',
            'turnover': 'amount',
        }
        work = work.rename(columns={k: v for k, v in column_mapping.items() if k in work.columns})
        required_cols = {'timestamps', 'open', 'high', 'low', 'close', 'volume'}
        if not required_cols.issubset(set(work.columns)):
            return None
        keep_cols = ['timestamps', 'open', 'high', 'low', 'close', 'volume']
        if 'amount' in work.columns:
            keep_cols.append('amount')
        if 'turnover_rate' in work.columns:
            keep_cols.append('turnover_rate')
        work = work[keep_cols].copy()
        # Provider frames may use pandas nullable Float64, whose pd.NA values
        # raise on boolean checks inside indicator code. Convert numeric inputs
        # to NumPy float64 while preserving missing values as NaN (never zero-fill).
        for column in ('open', 'high', 'low', 'close', 'volume', 'amount', 'turnover_rate'):
            if column in work.columns:
                work[column] = pd.to_numeric(work[column], errors='coerce').astype('float64')
        stamps = work['timestamps'].astype(str).str.replace(r'\.0$', '', regex=True)
        compact = stamps.str.fullmatch(r'\d{8}')
        parsed = pd.to_datetime(stamps.where(~compact), errors='coerce')
        parsed.loc[compact] = pd.to_datetime(stamps.loc[compact], format='%Y%m%d', errors='coerce')
        work['timestamps'] = parsed
        work = work.dropna(subset=['timestamps'])
        work = work.sort_values('timestamps').reset_index(drop=True)
        work.attrs.update(getattr(df, 'attrs', {}) or {})
        return work

    def _load_historical_from_sqlite(self, stock_code: str, min_rows: int = 60) -> Optional[pd.DataFrame]:
        try:
            from data_store import ohlcv_repo
            df = ohlcv_repo.load_dataframe(str(stock_code).zfill(6), '1d', limit=max(260, min_rows))
            df = self._normalize_historical_df(df)
            if df is not None and len(df) >= min_rows:
                logger.info(f"{stock_code}: 从SQLite读取K线 ({len(df)}行)")
                return df
        except Exception as exc:
            logger.debug(f"{stock_code}: SQLite K线读取失败: {exc}")
        return None

    @staticmethod
    def _latest_completed_review_day_key() -> str:
        """Return the latest exchange session completed by 15:05 Shanghai time."""
        from data_store.connection import readonly_conn
        import sqlite3

        now = pd.Timestamp.now(tz="Asia/Shanghai")
        today_key = now.strftime("%Y%m%d")
        include_today = (now.hour, now.minute) >= (15, 5)
        cache_key = (today_key, include_today)
        cached = _LATEST_REVIEW_DAY_CACHE.get(cache_key)
        if cached:
            return cached

        # A stock batch scores several securities concurrently while collection
        # workers may be committing other SQLite rows. Resolve this static
        # session boundary once per cutoff, instead of making every scorer
        # contend for the same table. Retry only transient SQLite lock errors.
        with _LATEST_REVIEW_DAY_LOCK:
            cached = _LATEST_REVIEW_DAY_CACHE.get(cache_key)
            if cached:
                return cached
            row = None
            last_lock_error = None
            for attempt in range(3):
                try:
                    with readonly_conn() as conn:
                        if conn is None:
                            raise RuntimeError("current account database is unavailable")
                        conn.execute("PRAGMA busy_timeout=15000")
                        row = conn.execute(
                            "SELECT cal_date FROM trade_calendar "
                            "WHERE is_open=1 AND (cal_date<? OR (?=1 AND cal_date=?)) "
                            "ORDER BY cal_date DESC LIMIT 1",
                            (today_key, int(include_today), today_key),
                        ).fetchone()
                    break
                except sqlite3.OperationalError as exc:
                    error_code = getattr(exc, "sqlite_errorcode", None)
                    base_code = (error_code & 0xFF) if isinstance(error_code, int) else None
                    is_lock = base_code in {
                        getattr(sqlite3, "SQLITE_BUSY", 5),
                        getattr(sqlite3, "SQLITE_LOCKED", 6),
                    } or "locked" in str(exc).lower() or "busy" in str(exc).lower()
                    if not is_lock or attempt >= 2:
                        raise
                    last_lock_error = exc
                    time.sleep(0.1 * (attempt + 1))
            if last_lock_error is not None and row is None:
                raise last_lock_error

            day_key = str(row[0]) if row and row[0] else ""
            if (len(day_key) != 8 or not day_key.isdigit() or day_key > today_key
                    or (day_key == today_key and not include_today)):
                raise DailyRangeUnavailableError("本地交易日历没有可用的最近完整交易日")
            _LATEST_REVIEW_DAY_CACHE[cache_key] = day_key
            return day_key
    def _fetch_historical_from_public_daily(self, stock_code: str, min_rows: int = 60) -> Optional[pd.DataFrame]:
        try:
            end_date = self._latest_completed_review_day_key()
            end_day = pd.to_datetime(end_date, format="%Y%m%d")
            start_date = (end_day - pd.DateOffset(years=2) + pd.Timedelta(days=1)).strftime('%Y%m%d')
            df, _metadata = get_daily(
                str(stock_code).zfill(6), start_date, end_date,
                purpose="current_review",
            )
            df = self._normalize_historical_df(df)
            if df is not None and len(df) >= min_rows:
                logger.info(f"{stock_code}: 公共日线源获取K线 ({len(df)}行)")
                return df
        except AdjustmentBasisConflictError:
            raise
        except Exception as exc:
            logger.warning(f"{stock_code}: 公共日线源获取失败: {exc}")
            return None
        return None

    def _fetch_historical_data(
        self, stock_code: str, *, allow_fetch: bool = True,
        observation_cutoff_at: Optional[str] = None,
        observation_trade_date: Optional[str] = None,
    ) -> Optional[pd.DataFrame]:
        """Read verified current-review QFQ locally, with optional explicit refresh."""
        # Reuse a same-contract local series when it reaches the latest completed
        # session. Web review calls set allow_fetch=False to preserve the scheduled
        # snapshot boundary; explicit non-page callers may request adapter refresh.
        if observation_cutoff_at is not None:
            if not isinstance(observation_trade_date, str) or not re.fullmatch(
                    r"\d{4}-\d{2}-\d{2}", observation_trade_date):
                logger.warning("%s: frozen market input missing batch trade date", stock_code)
                return None
            end_date = observation_trade_date.replace("-", "")
        else:
            end_date = self._latest_completed_review_day_key()
        end_day = pd.to_datetime(end_date, format="%Y%m%d")
        start_date = (end_day - pd.DateOffset(years=2) + pd.Timedelta(days=1)).strftime("%Y%m%d")
        code = str(stock_code).zfill(6)
        local_reason = "本地前复权日线缺少最新已完成交易日"
        local_read_started = time.monotonic()
        try:
            frame, metadata = get_daily(
                code, start_date, end_date, purpose="current_review",
                allow_fetch=False, required_adjustment_mode="qfq", allow_partial=True,
                observation_cutoff_at=observation_cutoff_at,
            )
            normalized = self._normalize_historical_df(frame)
            latest_local = (
                pd.to_datetime(normalized["timestamps"], errors="coerce").max().strftime("%Y%m%d")
                if normalized is not None and not normalized.empty else ""
            )
            contract = metadata.get("adjustment_contract") or {}
            if (normalized is not None and len(normalized) >= 60
                    and latest_local == end_date
                    and contract.get("basis_reference_status") == "known"
                    and contract.get("basis_reference") == f"front_adjusted_as_of_{end_day.date().isoformat()}"
                    and metadata.get("data_stale") is not True):
                normalized.attrs["market_data"] = metadata
                logger.info(
                    "%s: local current-review QFQ accepted; rows=%s source=%s as_of=%s coverage=%s elapsed_ms=%.1f",
                    code, len(normalized), metadata.get("source"), latest_local,
                    metadata.get("coverage_status"),
                    (time.monotonic() - local_read_started) * 1000,
                )
                return normalized
            rejections = []
            row_count = len(normalized) if normalized is not None else 0
            if row_count == 0:
                rejections.append("本地没有可读日线")
            elif row_count < 60:
                rejections.append(f"日线仅 {row_count} 根，少于 60 根最低输入")
            if latest_local != end_date:
                rejections.append(
                    f"最新交易日为 {latest_local or '未知'}，目标截止为 {end_date}"
                )
            expected_basis = f"front_adjusted_as_of_{end_day.date().isoformat()}"
            if contract.get("basis_reference_status") != "known":
                rejections.append(
                    f"复权基准状态为 {contract.get('basis_reference_status') or '未提供'}"
                )
            if contract.get("basis_reference") != expected_basis:
                rejections.append(
                    f"复权锚点为 {contract.get('basis_reference') or '未提供'}，要求 {expected_basis}"
                )
            if metadata.get("data_stale") is True:
                rejections.append("本地行情已标记为陈旧")
            local_reason = "本地前复权日线不符合研判输入合同：" + "；".join(rejections)
            logger.warning(
                "%s: local current-review QFQ rejected; rows=%s source=%s as_of=%s "
                "basis_status=%s basis=%s stale=%s reason=%s elapsed_ms=%.1f",
                code, row_count, metadata.get("source"), latest_local,
                contract.get("basis_reference_status"), contract.get("basis_reference"),
                metadata.get("data_stale"), local_reason,
                (time.monotonic() - local_read_started) * 1000,
            )
        except AdjustmentBasisConflictError:
            raise
        except DailyRangeUnavailableError as exc:
            # Preserve the local resolver's actionable rejection reason. The
            # previous type-only message made a present-but-ineligible QFQ
            # observation indistinguishable from a truly missing history.
            detail = " ".join(str(exc).split())
            detail = re.sub(
                r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret)(\s*[:=]\s*)[^\s,;&]+",
                r"\1\2[REDACTED]",
                detail,
            )
            detail = detail[:220] if detail else type(exc).__name__
            local_reason = f"本地前复权日线不可用：{detail}"
            logger.warning(
                "%s: local current-review QFQ unavailable: %s elapsed_ms=%.1f",
                code, local_reason, (time.monotonic() - local_read_started) * 1000,
            )
        except Exception as exc:
            # Unexpected exceptions may include provider or filesystem detail;
            # retain their type without leaking an unreviewed message.
            local_reason = f"本地前复权日线读取失败：{type(exc).__name__}"
            logger.warning("%s: local current-review QFQ read failed: %s elapsed_ms=%.1f",
                           code, type(exc).__name__,
                           (time.monotonic() - local_read_started) * 1000)

        if not allow_fetch:
            if normalized is not None and len(normalized) >= 60:
                try:
                    import sqlite3
                    db_p = Path("/data/user/data/lumo_data.sqlite")
                    if not db_p.exists():
                        db_p = Path(__file__).resolve().parent.parent / "data" / "lumo_data.sqlite"
                    if db_p.exists() and latest_local and latest_local < end_date:
                        with sqlite3.connect(str(db_p), timeout=5.0) as _conn:
                            _rows = _conn.execute(
                                "SELECT trade_date, open, high, low, close, vol, amount FROM market_daily "
                                "WHERE (ts_code = ? OR ts_code LIKE ?) AND trade_date > ? AND trade_date <= ? "
                                "ORDER BY trade_date ASC",
                                (code, f"{code}.%", latest_local, end_date),
                            ).fetchall()
                        if _rows:
                            last_close = float(normalized["close"].iloc[-1])
                            appended = []
                            for r in _rows:
                                c_val = float(r[4] or 0)
                                if c_val > 0 and last_close > 0 and abs(c_val / last_close - 1.0) <= 0.22:
                                    ts_dt = pd.to_datetime(str(r[0]), format="%Y%m%d", errors="coerce")
                                    if pd.notna(ts_dt):
                                        appended.append({
                                            "timestamps": ts_dt,
                                            "open": float(r[1]),
                                            "high": float(r[2]),
                                            "low": float(r[3]),
                                            "close": c_val,
                                            "volume": float(r[5] or 0.0),
                                            "amount": float(r[6] or 0.0),
                                        })
                                        last_close = c_val
                            if appended:
                                normalized = pd.concat([normalized, pd.DataFrame(appended)], ignore_index=True)
                                metadata = dict(metadata or {})
                                metadata["data_stale"] = False
                                metadata["qfq_tail_backfilled_from_market_daily"] = True
                                normalized.attrs["market_data"] = metadata
                                logger.info(
                                    "%s: backfilled %d tail bar(s) from market_daily (%s -> %s)",
                                    code, len(appended), latest_local, end_date,
                                )
                                return normalized
                except Exception as _bf_exc:
                    logger.warning("%s: market_daily tail backfill skipped: %s", code, _bf_exc)
            raise DailyRangeUnavailableError(
                f"{code}: {local_reason}；本轮按盘后本地快照策略运行，未触发页面在线采集"
            )

        try:
            # Keep online refresh behind the shared market-data service so the
            # immutable observation contract and latest-bar evidence reach scoring.
            fetched, fetched_metadata = get_daily(
                code, start_date, end_date, purpose="current_review",
                allow_fetch=True, total_timeout_seconds=45, as_of=end_date,
                required_adjustment_mode="qfq", allow_partial=False,
            )
            normalized = self._normalize_historical_df(fetched)
            latest_fetched = (
                pd.to_datetime(normalized["timestamps"], errors="coerce").max().strftime("%Y%m%d")
                if normalized is not None and not normalized.empty else ""
            )
            basis_contracts = (
                (fetched_metadata.get("adjustment_basis") or {}).get("source_contracts") or []
            )
            if (normalized is None or len(normalized) < 60
                    or not basis_contracts
                    or any(item.get("adjustment_mode") != "qfq" for item in basis_contracts)):
                raise DailyRangeUnavailableError(
                    f"{code}: 适配器未返回至少60根且明确为前复权的历史日线"
                )
            if latest_fetched != end_date:
                raise LatestCompletedDailyBarMissingError(
                    f"{code}: 适配器返回日线最新到 {latest_fetched or '未知'}，"
                    f"但最近已完成交易日为 {end_date}；本次停止评分",
                    provenance=fetched_metadata,
                )
            fetched_metadata["data_as_of"] = f"{latest_fetched[:4]}-{latest_fetched[4:6]}-{latest_fetched[6:]}"
            fetched_metadata["data_stale"] = False
            fetched_metadata["adapter_refresh_reason"] = local_reason
            normalized.attrs["market_data"] = fetched_metadata
            logger.info(
                "%s: adapter current-review QFQ accepted; rows=%s source=%s as_of=%s basis_status=%s",
                code, len(normalized), fetched_metadata.get("source"), latest_fetched,
                (fetched_metadata.get("adjustment_basis") or {}).get("status"),
            )
            return normalized
        except AdjustmentBasisConflictError:
            raise
        except Exception as exc:
            logger.exception("Current-review adapter fetch failed; code=%s", code)
            raise DailyRangeUnavailableError(
                f"{code}: {local_reason}；适配器补取/验收失败，已停止评分：{exc}"
            ) from exc
    def _calculate_price_changes(self, historical_data: Optional[pd.DataFrame],
                                realtime_data: Optional[Dict] = None) -> Dict:
        """计算股票涨幅数据

        Args:
            historical_data: 历史K线数据
            realtime_data: 实时数据 {'latest_price': float, 'change_pct': float}
                          来自东方财富实时API，优先级高于历史缓存
        """
        try:
            if historical_data is None or historical_data.empty or len(historical_data) < 6:
                # 即使没有历史数据，如果有实时数据也返回当日涨幅
                if realtime_data:
                    return {
                        'change_1d': round(realtime_data['change_pct'], 2),
                        'change_3d': None,
                        'change_5d': None,
                        'current_price': realtime_data['latest_price']
                    }
                return {'change_1d': None, 'change_3d': None, 'change_5d': None}

            df = historical_data.copy()
            df = df.sort_values('timestamps', ascending=False)

            # 如果有实时数据，用实时价格计算（确保使用最新数据，不受缓存时效影响）
            if realtime_data:
                current_price = realtime_data['latest_price']
                change_1d_pct = realtime_data['change_pct']

                # Anchor to the quote's session, never the computer's calendar day.
                # An undated changed quote cannot establish a new trading session.
                quote_date = next((realtime_data.get(k) for k in
                                   ('trade_date', 'quote_date', 'date', 'timestamp')
                                   if realtime_data.get(k)), None)
                dates = pd.to_datetime(df['timestamps']).dt.normalize()
                cache_latest = dates.iloc[0]
                if quote_date is not None:
                    anchor = pd.Timestamp(str(quote_date)).normalize()
                    df = df.loc[dates <= anchor].copy()
                    if df.empty:
                        return {'change_1d': change_1d_pct, 'change_3d': None,
                                'change_5d': None, 'current_price': current_price}
                    same_session = pd.Timestamp(df['timestamps'].iloc[0]).normalize() == anchor
                elif float(current_price) == float(df['close'].iloc[0]):
                    same_session = True
                else:
                    return {'change_1d': change_1d_pct, 'change_3d': None,
                            'change_5d': None, 'current_price': current_price,
                            'reason': 'quote_session_unknown'}
                idx_3d, idx_5d = (3, 5) if same_session else (2, 4)

                if len(df) > idx_3d and df['close'].iloc[idx_3d] != 0:
                    change_3d_pct = (current_price - df['close'].iloc[idx_3d]) / df['close'].iloc[idx_3d] * 100
                else:
                    change_3d_pct = None

                if len(df) > idx_5d and df['close'].iloc[idx_5d] != 0:
                    change_5d_pct = (current_price - df['close'].iloc[idx_5d]) / df['close'].iloc[idx_5d] * 100
                else:
                    change_5d_pct = None
            else:
                # 回测模式：无实时数据，从历史K线计算
                current_price = df['close'].iloc[0] if len(df) > 0 else 0

                change_1d = df['close'].iloc[0] - df['close'].iloc[1] if len(df) > 1 else 0
                change_1d_pct = (change_1d / df['close'].iloc[1] * 100) if len(df) > 1 and df['close'].iloc[1] != 0 else None

                change_3d = df['close'].iloc[0] - df['close'].iloc[3] if len(df) > 3 else 0
                change_3d_pct = (change_3d / df['close'].iloc[3] * 100) if len(df) > 3 and df['close'].iloc[3] != 0 else None

                change_5d = df['close'].iloc[0] - df['close'].iloc[5] if len(df) > 5 else 0
                change_5d_pct = (change_5d / df['close'].iloc[5] * 100) if len(df) > 5 and df['close'].iloc[5] != 0 else None

            return {
                'change_1d': round(change_1d_pct, 2) if change_1d_pct is not None else None,
                'change_3d': round(change_3d_pct, 2) if change_3d_pct is not None else None,
                'change_5d': round(change_5d_pct, 2) if change_5d_pct is not None else None,
                'current_price': current_price
            }
        except Exception as e:
            logger.warning(f"计算涨幅失败: {e}")
            return {'change_1d': None, 'change_3d': None, 'change_5d': None}

    @staticmethod
    def _compute_quant_buy_count_bonus(buy_count: int) -> float:
        if not isinstance(buy_count, int):
            try:
                buy_count = int(buy_count)
            except Exception:
                return 0.0
        if buy_count <= 1:
            return 0.0
        return float(min(12.0, (buy_count - 1) * 0.8))

    @staticmethod
    def _compute_total_score_quant_buy_bonus(quant_buy_count: int, quant_sell_count: int, quant_score: float) -> float:
        # Quantitative component already consumes these counts. Do not reward
        # the same votes again at the aggregate score layer.
        return 0.0

    @staticmethod
    def _clamp_score(score: float) -> float:
        try:
            score_val = float(score)
        except Exception:
            return 0.0
        return max(0.0, min(100.0, score_val))

    @staticmethod
    def _apply_headroom_bonus(base_score: float, bonus_points: float) -> float:
        """v21: 分段线性 — 90 以下加分完全保留, 90 以上做缓收敛防止冲过100。

        旧公式 base + bonus*(100-base)/100 在 base=70 时仅保留 30% 加分,
        导致中段优质股永远突破不了 90 分。新公式让中段票分数能正确反映质量。
        """
        base = OpportunityScorer._clamp_score(base_score)
        try:
            bonus = float(bonus_points)
        except Exception:
            bonus = 0.0
        if bonus <= 0:
            return base
        candidate = base + bonus
        if candidate <= 90.0:
            return candidate  # 完全线性: bonus 100% 落地
        # 超过 90 后, 用 0.6 系数缓收敛, 避免冲到 100
        return min(100.0, 90.0 + (candidate - 90.0) * 0.6)

    def _score_quantitative_models(self, stock_code: str,
                                   historical_data: Optional[pd.DataFrame]) -> Tuple[float, Dict]:
        """
        量化模型评分 (0-100分) - v4.0 游资思维重构版

        核心改进（信号质量评估）:
        1. 信号稀缺性：少数先行信号比同质化信号堆积更有价值
        2. 信号分��：区分趋势类、震荡类、量价类模型
        3. 信号去相关：相似模型的信号不重复计分
        4. 先行信号加权：领先指标信号权重更高

        评分逻辑:
        - 基准分: 45分 (市场中性状态)
        - 稀缺买入信号（5个以下发出）: 高权重加分
        - 拥挤买入信号（15个以上发出）: 信号过度拥挤，反而扣分
        - 卖出信号: 分级扣分
        """
        try:
            if historical_data is None or historical_data.empty:
                logger.warning(f"{stock_code}: 无历史数据，量化模型评分为0 (degraded)")
                return None, {'available': False, 'status': 'unavailable', 'error': '无历史数据', 'degraded': True}

            # Normalize even direct callers' provider frames. Adapters can use
            # nullable Float64; convert pd.NA to NaN before indicator booleans.
            normalized_history = self._normalize_historical_df(historical_data)
            if normalized_history is not None:
                historical_data = normalized_history

            # 使用量化模型系统
            quant_models = QuantitativeModels(historical_data)
            try:
                quant_models.run_all_models_optimized()
            except Exception:
                quant_models.run_all_models()
            report = quant_models.generate_analysis_report()
            current_signals = report.get('current_signals', {})

            # 统计信号
            buy_count = sum(1 for s in current_signals.values() if s == '买入')
            sell_count = sum(1 for s in current_signals.values() if s == '卖出')
            hold_count = sum(1 for s in current_signals.values() if s == '持有')
            total_count = len(current_signals)

            # ========== v4.0 信号质量评估 ==========
            score = 55.0  # v5.4: 基准分从45提升至55，避免惩罚后分数过低导致筛选结果过少
            signals = []

            # 定义信号权重（按模型类型分组，避免同质化信号重复计分）
            # 注意: 键名必须与 technical_analysis.py 中 self.signals[] 的英文键一致
            # 趋势类模型（相关性高，取最佳信号）
            trend_models = ['turtle_trading_system', 'cta_trend_strategy', 'ma_resonance', 'multi_breakthrough', 'atr_momentum']
            # 量价类模型
            volume_models = ['balance_dual_moving', 'volume_breakthrough', 'capital_trend', 'support_resistance', 'volume_price_trend']
            # 震荡类模型
            oscillator_models = ['super_reversal', 'rsi_divergence', 'stochastic_momentum', 'macd_axis_golden_cross']
            # 高级量化模型（独立权重）
            advanced_models = ['machine_learning_rf', 'multi_factor_alpha', 'pairs_trading_arbitrage', 'hft_microstructure']
            # 经典模型
            classic_models = ['ichimoku_cloud', 'bollinger_squeeze', 'parabolic_sar', 'vwap_deviation', 'fractal_adaptive_ma']

            # 分组统计买入信号
            trend_buy = sum(1 for m in trend_models if current_signals.get(m) == '买入')
            volume_buy = sum(1 for m in volume_models if current_signals.get(m) == '买入')
            oscillator_buy = sum(1 for m in oscillator_models if current_signals.get(m) == '买入')
            advanced_buy = sum(1 for m in advanced_models if current_signals.get(m) == '买入')
            classic_buy = sum(1 for m in classic_models if current_signals.get(m) == '买入')

            # 分组统计卖出信号
            trend_sell = sum(1 for m in trend_models if current_signals.get(m) == '卖出')
            volume_sell = sum(1 for m in volume_models if current_signals.get(m) == '卖出')
            advanced_sell = sum(1 for m in advanced_models if current_signals.get(m) == '卖出')

            # ========== v4.1 信号质量评估（结合位置动态调整）==========
            # 核心理念：
            # 1. 底部区域：稀缺信号是先行信号，价值高
            # 2. 中部区域：多模型共振更可靠
            # 3. 高位区域：信号拥挤是危险信号
            buy_ratio = buy_count / total_count if total_count > 0 else 0
            sell_ratio = sell_count / total_count if total_count > 0 else 0

            # 尝试获取位置信息（从historical_data计算）
            position_pct = 0.5  # 默认中位
            try:
                if historical_data is not None and len(historical_data) >= 60:
                    close = historical_data['close']
                    current_price = float(close.iloc[-1])
                    lookback = min(len(close), 250)
                    year_high = float(close.iloc[-lookback:].max())
                    year_low = float(close.iloc[-lookback:].min())
                    position_pct = (current_price - year_low) / (year_high - year_low + 1e-6)
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:1668 non-fatal exception: %s", _exc)
            # 根据位置动态调整信号评估策略
            is_bottom = position_pct < 0.30  # 底部区域
            is_middle = 0.30 <= position_pct <= 0.65  # 中部区域
            is_high = position_pct > 0.65  # 高位区域

            # 趋势判断 (v4.1新增：防止量化模型在下跌趋势中过度抄底)
            is_downtrend = False
            try:
                ma60_series = TechnicalAnalysis.calculate_ma(close, 60)
                ma60 = float(ma60_series.iloc[-1]) if len(ma60_series.dropna()) else None
                if ma60 and current_price < ma60:
                     # 60日线向下
                     if len(ma60_series) >= 20 and ma60 < float(ma60_series.iloc[-20]):
                         is_downtrend = True
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:1685 non-fatal exception: %s", _exc)
            signal_quality = '一般'

            if is_bottom:
                # 底部区域：稀缺信号是先行信号，价值最高
                if is_downtrend:
                    # 趋势向下时的底部信号：可能是左侧接飞刀，大幅降权
                    if 2 <= buy_count <= 5:
                        signal_quality = '底部先行(趋势向下)'
                        score += 5  # 仅微量加分 (原25)
                    elif 6 <= buy_count <= 10:
                        signal_quality = '底部启动(趋势向下)'
                        score += 5  # (原20)
                    elif 11 <= buy_count <= 15:
                        signal_quality = '底部共振(趋势向下)'
                        score += 8  # (原15)
                    elif buy_count > 15:
                        signal_quality = '底部强势(趋势向下)'
                        score += 5
                    elif buy_count == 1:
                        signal_quality = '单一信号(趋势向下)'
                        score += 0
                    else:
                        signal_quality = '无买入信号'
                        score -= 10 # 趋势向下且无信号，加速扣分
                else:
                    # 趋势企稳或向上的底部信号
                    if 2 <= buy_count <= 5:
                        signal_quality = '底部先行信号'
                        score += 25  # 底部稀缺信号最高加分
                    elif 6 <= buy_count <= 10:
                        signal_quality = '底部启动信号'
                        score += 20
                    elif 11 <= buy_count <= 15:
                        signal_quality = '底部共振信号'
                        score += 15
                    elif buy_count > 15:
                        signal_quality = '底部强势信号'
                        score += 12  # 底部即使信号多也不扣分
                    elif buy_count == 1:
                        signal_quality = '单一信号待验证'
                        score += 8
                    else:
                        signal_quality = '无买入信号'
                        score -= 5

            elif is_middle:
                # 中部区域：多模型共振更可靠
                if 10 <= buy_count <= 18:
                    signal_quality = '多模型共振'
                    score += 20  # 中部区域共振信号最优
                elif 6 <= buy_count <= 9:
                    signal_quality = '信号适中'
                    score += 15
                elif 2 <= buy_count <= 5:
                    signal_quality = '信号偏少'
                    score += 10
                elif buy_count > 18:
                    signal_quality = '信号较多'
                    score += 8  # 中部信号多稍有风险
                elif buy_count == 1:
                    signal_quality = '信号过少'
                    score += 5
                else:
                    signal_quality = '无买入信号'
                    score -= 10

            else:  # is_high
                # 高位区域：信号拥挤是危险信号
                if buy_count > 20:
                    signal_quality = '高位信号拥挤'
                    score -= 10  # 高位信号拥挤要扣分
                elif 15 < buy_count <= 20:
                    signal_quality = '高位信号偏多'
                    score += 0  # 不加分
                elif 8 <= buy_count <= 15:
                    signal_quality = '高位共振'
                    score += 10  # 高位有共振还可以
                elif 3 <= buy_count <= 7:
                    signal_quality = '高位信号谨慎'
                    score += 5
                elif buy_count <= 2:
                    signal_quality = '高位无明确信号'
                    score -= 5
                else:
                    signal_quality = '无买入信号'
                    score -= 15

            # ========== 分组信号评分（去相关处理）==========
            # 趋势类：最多加25分（避免重复计分）
            if trend_buy >= 3:
                score += 25
            elif trend_buy >= 2:
                score += 18
            elif trend_buy >= 1:
                score += 8

            # 量价类：最多加25分
            if volume_buy >= 3:
                score += 25
            elif volume_buy >= 2:
                score += 18
            elif volume_buy >= 1:
                score += 8

            # 高级量化模型：每个独立加分
            score += advanced_buy * 6  # 最多24分

            # 经典模型：适度加分
            if classic_buy >= 3:
                score += 10
            elif classic_buy >= 2:
                score += 5

            # ========== 卖出信号惩罚 ==========
            # 趋势类卖出信号权重高
            if trend_sell >= 3:
                score -= 40
            elif trend_sell >= 2:
                score -= 25
            elif trend_sell >= 1:
                score -= 12

            # 量价类卖出信号
            if volume_sell >= 3:
                score -= 30
            elif volume_sell >= 2:
                score -= 18
            elif volume_sell >= 1:
                score -= 10

            # 高级模型卖出信号
            score -= advanced_sell * 8

            # 总体卖出信号惩罚（加重）
            if sell_count > 15:
                score -= 25
            elif sell_count > 10:
                score -= 15
            elif sell_count > 5:
                score -= 10
            elif sell_count > 2:
                score -= 5
            
            # 买卖力量对比惩罚（核心修改：如果卖出多于买入，大幅扣分）
            if sell_count >= buy_count and sell_count > 0:
                score -= 20
                if sell_count > 3:
                    score -= 10

            score += buy_ratio * 60  # 提高买入信号占比权重
            score -= sell_ratio * 60 # 提高卖出信号惩罚权重

            buy_count_bonus = self._compute_quant_buy_count_bonus(buy_count)
            if buy_count_bonus > 0:
                score += buy_count_bonus
                signals.append(f'量化买入{buy_count}个')
            # [新增] 阳线占比与连续红柱 (Red Bar Ratio & Consecutive Red Bars)
            # 游资喜欢“红肥绿瘦”的K线形态，意味着多头强势
            try:
                close = historical_data['close']
                red_bars = 0
                consecutive_red = 0
                current_consecutive = 0
                
                # 统计近10天
                check_days = min(10, len(close))
                for i in range(1, check_days + 1):
                    c_price = float(close.iloc[-i])
                    o_price = float(historical_data['open'].iloc[-i])
                    
                    if c_price >= o_price: # 收阳（包含十字星）
                        red_bars += 1
                        current_consecutive += 1
                    else:
                        current_consecutive = 0
                    consecutive_red = max(consecutive_red, current_consecutive)
                
                # 阳线占比加分
                if red_bars >= 7:
                    score += 15
                    signals.append(f'红肥绿瘦(近10日{red_bars}阳)')
                elif red_bars >= 5:
                    score += 5
                
                # 连续红柱加分 (当前连续天数)
                curr_streak = 0
                for i in range(1, check_days + 1):
                    if float(close.iloc[-i]) >= float(historical_data['open'].iloc[-i]):
                        curr_streak += 1
                    else:
                        break
                
                if curr_streak >= 3:
                    streak_bonus = 5 + (curr_streak - 3) * 3
                    score += streak_bonus
                    signals.append(f'连续{curr_streak}日收阳')
            except Exception as e:
                logger.warning("opportunity_scorer.py:1884 non-fatal exception: %s", e)
            # 确保分数在0-100范围内
            score = max(0, min(100, score))

            details = {
                'buy_count': buy_count,
                'sell_count': sell_count,
                'hold_count': hold_count,
                'total_count': total_count,
                'buy_ratio': round(buy_ratio, 2),
                'sell_ratio': round(sell_ratio, 2),
                'signal_quality': signal_quality,
                'group_signals': {
                    'trend_buy': trend_buy,
                    'volume_buy': volume_buy,
                    'oscillator_buy': oscillator_buy,
                    'advanced_buy': advanced_buy,
                    'classic_buy': classic_buy,
                    'trend_sell': trend_sell,
                    'volume_sell': volume_sell,
                    'advanced_sell': advanced_sell,
                },
                'top_buy_models': [k for k, v in current_signals.items() if v == '买入'][:8],
                'top_sell_models': [k for k, v in current_signals.items() if v == '卖出'][:5],
                'signals': signals,
                'scoring_method': 'v4.0_signal_quality'
            }

            return round(score, 2), details

        except Exception as e:
            logger.error(f"量化模型评分失败: {e}")
            return None, {'available': False, 'status': 'unavailable', 'error': str(e)}

    def marker_inputs_from_ohlcv(self, stock_code: str,
                                 historical_data: Optional[pd.DataFrame]) -> Dict:
        """OHLCV → 「入选后表现标记」所需的技术面因子 + 这只票的走势上下文。

        个股分析套件在该股**没有机会挖掘入选记录**时也要出标记与描述, 但技术分、
        追高风险以及位置/涨幅/连涨节奏这些明细原本只在本评分链路里产出。与其在
        个股分析里另写一套近似公式(两套口径必然漂移, 标记阈值 tech<45 / chase≥80
        是按本链路的分布标定的), 不如把同两个内部方法包一层公开出去 —— 本地推导
        出的标记与描述因此与该股真正入选时完全可比。

        Args:
            stock_code: 仅用于日志。
            historical_data: 日线 OHLCV; 数据不足时相应项为 None / 整块跳过。

        Returns:
            ``{'factors': {tech_score, rsi, chase_risk, change_5d},
               'context': {position_pct, distance_from_high, change_20d, ...}}``。
            拿不到的因子一律 None(**不会**退化成 0 —— ``_score_technical_analysis``
            无数据时返回 0.0, 直接用会把"没数据"误读成"技术极弱"而错误触发
            「技术乏力」标记)。
        """
        factors: Dict[str, Any] = {
            'tech_score': None, 'rsi': None, 'chase_risk': None, 'change_5d': None,
        }
        context: Dict[str, Any] = {}
        if historical_data is None or getattr(historical_data, 'empty', True):
            return {'factors': factors, 'context': context}

        try:
            tech_score, tech_details = self._score_technical_analysis(stock_code, historical_data)
            tech_details = tech_details or {}
            if not tech_details.get('error'):
                factors['tech_score'] = tech_score
                factors['rsi'] = tech_details.get('RSI')
                for src, dst in (('volume_ratio', 'volume_ratio'), ('MA_status', 'ma_status'),
                                 ('MACD_status', 'macd_status'),
                                 ('vol_price_status', 'vol_price_status')):
                    if tech_details.get(src) is not None:
                        context[dst] = tech_details[src]
        except Exception as e:
            logger.debug(f"{stock_code}: 标记技术面因子计算失败: {e}")

        try:
            _momentum_score, momentum = self._score_momentum(stock_code, historical_data)
            momentum = momentum or {}
            if not momentum.get('error'):
                factors['chase_risk'] = momentum.get('chase_risk_score')
                factors['change_5d'] = momentum.get('change_5d')
                for key in ('position_pct', 'distance_from_high', 'change_5d', 'change_20d',
                            'change_60d', 'drawdown_from_recent', 'consecutive_up_days',
                            'entry_timing'):
                    if momentum.get(key) is not None:
                        context[key] = momentum[key]
        except Exception as e:
            logger.debug(f"{stock_code}: 标记动量因子计算失败: {e}")

        return {'factors': factors, 'context': context}

    def marker_factors_from_ohlcv(self, stock_code: str,
                                  historical_data: Optional[pd.DataFrame]) -> Dict:
        """只要标记因子时的薄封装, 见 ``marker_inputs_from_ohlcv``。"""
        return self.marker_inputs_from_ohlcv(stock_code, historical_data)['factors']

    def _score_technical_analysis(self, stock_code: str,
                                  historical_data: Optional[pd.DataFrame]) -> Tuple[float, Dict]:
        """
        技术分析评分 (0-100分) - v4.0 游资思维重构版

        核心理念（多重共振+入场时机）:
        1. 单一指标信号价值低，多指标共振才有价值
        2. 重视超卖区的底部信号，惩罚超买区的追涨信号
        3. 关注均线支撑/突破的有效性
        4. 量价配合是核心验证

        评分逻辑:
        - 基准分45分（偏谨慎）
        - 超卖共振（RSI<30 + KDJ<20）：强加分
        - 超买共振（RSI>70 + KDJ>80）：强扣分
        - 均线多头+站稳支撑：加分
        - 均线空头+破位：扣分
        - 布林下轨企稳：加分机会
        - 布林上轨突破：风险信号
        """
        try:
            if historical_data is None or historical_data.empty:
                logger.warning(f"{stock_code}: 无历史数据，技术分析评分不可用")
                return None, {'available': False, 'status': 'unavailable', 'error': '无历史数据'}

            if len(historical_data) < 60:
                return None, {'available': False, 'status': 'unavailable', 'error': '技术研判至少需要60根有效日线'}

            required = ('close', 'high', 'low', 'volume')
            if any(column not in historical_data.columns for column in required):
                return None, {'available': False, 'status': 'unavailable', 'error': '缺少收盘价/高低价/成交量字段'}
            for column in required:
                values = pd.to_numeric(historical_data[column].iloc[-60:], errors='coerce').replace([np.inf, -np.inf], np.nan)
                if values.isna().any():
                    return None, {'available': False, 'status': 'unavailable', 'error': f'近60根日线{column}含空值或非有限值'}
                if column != 'volume' and bool((values <= 0).any()):
                    return None, {'available': False, 'status': 'unavailable', 'error': f'近60根日线{column}不在有效范围'}
                if column == 'volume' and bool((values < 0).any()):
                    return None, {'available': False, 'status': 'unavailable', 'error': '近60根日线成交量为负数'}

            score = 45.0  # 基准分（偏谨慎，从45开始）
            signals = []

            close = historical_data['close']
            high = historical_data['high']
            low = historical_data['low']
            volume = historical_data['volume']
            current_price = float(close.iloc[-1])

            # ========== 0. 趋势判断 (优先计算，防止接飞刀) ==========
            # 游资思维：不接下降通道的飞刀，除非有极强的反转信号
            is_downtrend = False
            ma250 = None
            ma250_slope_20_pct = None
            ma250_valid_bars = 0
            ma250_penalty_applied = False
            try:
                ma60_series = TechnicalAnalysis.calculate_ma(close, 60)
                ma60 = float(ma60_series.iloc[-1]) if len(ma60_series.dropna()) else None
                
                ma250_series = TechnicalAnalysis.calculate_ma(close, 250)
                ma250 = float(ma250_series.iloc[-1]) if len(ma250_series.dropna()) else None
                ma250_valid_bars = int(pd.to_numeric(close, errors='coerce').notna().sum())
                # Compare two fully formed 250-session averages. If the source
                # supplies fewer than 270 valid sessions, keep slope unknown.
                if ma250 is not None and len(ma250_series) >= 270:
                    prior_ma250 = float(ma250_series.iloc[-21])
                    if pd.notna(prior_ma250) and prior_ma250 > 0:
                        ma250_slope_20_pct = round((ma250 / prior_ma250 - 1) * 100, 3)

                if ma60 and current_price < ma60:
                    # 60日线向下（过去20天跌幅）
                    if len(ma60_series) >= 20 and ma60 < float(ma60_series.iloc[-20]):
                        is_downtrend = True
                        score -= 25  # 处于60日线下方且均线向下，大幅扣分
                        signals.append('⚠️ 处于60日线下方，趋势向下')
                
                if ma250 and current_price < ma250:
                    score -= 15  # 处于年线下方，长期弱势
                    ma250_penalty_applied = True
                    signals.append('处于年线下方')
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:2064 non-fatal exception: %s", _exc)
            ma250_distance_pct = (
                round((current_price / ma250 - 1) * 100, 3)
                if ma250 is not None and ma250 > 0 else None
            )
            if ma250 is None:
                ma250_state = 'insufficient_history' if ma250_valid_bars < 250 else 'unavailable'
            elif ma250_distance_pct is not None and ma250_distance_pct >= 0:
                ma250_state = ('above_rising' if ma250_slope_20_pct is not None and ma250_slope_20_pct > 0
                               else 'above_falling' if ma250_slope_20_pct is not None and ma250_slope_20_pct < 0
                               else 'above_flat_or_unknown')
            else:
                ma250_state = ('below_rising' if ma250_slope_20_pct is not None and ma250_slope_20_pct > 0
                               else 'below_falling' if ma250_slope_20_pct is not None and ma250_slope_20_pct < 0
                               else 'below_flat_or_unknown')

            # ========== 1. RSI评估 ==========
            rsi = None
            try:
                rsi_series = TechnicalAnalysis.calculate_rsi(close, 14)
                rsi = float(rsi_series.iloc[-1]) if len(rsi_series.dropna()) else None
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:2087 non-fatal exception: %s", _exc)
            rsi_status = '中性'
            if rsi is not None:
                # v4.2 RSI底背离检测
                rsi_divergence = False
                try:
                    if len(close) > 20:
                        # 简单逻辑：股价创新低(近20日)，但RSI未创新低
                        recent_low_idx = close.iloc[-20:].idxmin()
                        current_is_low = (close.iloc[-1] <= close.iloc[recent_low_idx] * 1.01) # 接近新低
                        
                        rsi_min_20 = rsi_series.iloc[-20:].min()
                        rsi_current = rsi
                        
                        # 股价新低 & RSI显著高于前期低点
                        if current_is_low and rsi_current > rsi_min_20 + 5:
                            rsi_divergence = True
                except:
                    pass

                if rsi < 25:
                    bonus = 15
                    if is_downtrend:
                        bonus = 5  # 下跌趋势中超卖只是反弹，分值大幅降低
                        signals.append('下跌趋势超卖(慎抢反弹)')
                    
                    if rsi_divergence:
                        bonus += 15
                        signals.append('🔥 RSI底背离(超卖区)')
                        
                    score += bonus  # 极度超卖
                    rsi_status = '极度超卖'
                    signals.append('RSI极度超卖(<25)')
                elif rsi < 35:
                    bonus = 10
                    if is_downtrend:
                        bonus = 3
                    
                    if rsi_divergence:
                        bonus += 10
                        signals.append('RSI底背离')

                    score += bonus  # 超卖区
                    rsi_status = '超卖'
                    signals.append('RSI超卖区')
                elif rsi > 80:
                    score -= 20  # 极度超买
                    rsi_status = '极度超买'
                    signals.append('⚠️ RSI极度超买(>80)')
                elif rsi > 70:
                    score -= 12  # 超买区
                    rsi_status = '超买'
                    signals.append('⚠️ RSI超买区')
                elif 45 <= rsi <= 55:
                    score += 5  # 中性区间，有上行空间
                    rsi_status = '中性偏多'

            # ========== 2. KDJ评估 ==========
            kdj_k = kdj_d = kdj_j = None
            kdj_status = '中性'
            try:
                kdj_k_series, kdj_d_series, kdj_j_series = TechnicalAnalysis.calculate_kdj(high, low, close)
                kdj_k = float(kdj_k_series.iloc[-1]) if len(kdj_k_series.dropna()) else None
                kdj_d = float(kdj_d_series.iloc[-1]) if len(kdj_d_series.dropna()) else None
                kdj_j = float(kdj_j_series.iloc[-1]) if len(kdj_j_series.dropna()) else None
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:2154 non-fatal exception: %s", _exc)
            if kdj_j is not None:
                # KDJ超卖/超买判断（用J值更敏感）
                if kdj_j < 10:
                    bonus = 12
                    if is_downtrend:
                        bonus = 4
                    score += bonus
                    kdj_status = '极度超卖'
                    signals.append('KDJ-J极度超卖(<10)')
                elif kdj_j < 20:
                    bonus = 8
                    if is_downtrend:
                        bonus = 2
                    score += bonus
                    kdj_status = '超卖'
                elif kdj_j > 100:
                    score -= 15
                    kdj_status = '极度超买'
                    signals.append('⚠️ KDJ-J极度超买(>100)')
                elif kdj_j > 85:
                    score -= 8
                    kdj_status = '超买'

                # KDJ金叉/死叉（在低位金叉才加分，高位金叉反而减分）
                if kdj_k is not None and kdj_d is not None:
                    if kdj_k > kdj_d:  # 金叉
                        if kdj_k < 50:  # 低位金叉
                            score += 10
                            signals.append('低位KDJ金叉')
                        elif kdj_k > 70:  # 高位金叉（可能是诱多）
                            score -= 5
                    else:  # 死叉
                        if kdj_k > 70:  # 高位死叉
                            score -= 12
                            signals.append('⚠️ 高位KDJ死叉')
                        elif kdj_k < 30:  # 低位死叉（可能是最后一跌）
                            score += 5

            # ========== 3. RSI+KDJ 超卖共振检测 ==========
            oversold_resonance = False
            overbought_resonance = False
            if rsi is not None and kdj_j is not None:
                if rsi < 35 and kdj_j < 20:
                    oversold_resonance = True
                    bonus = 15
                    if is_downtrend:
                        bonus = 5
                    score += bonus  # 超卖共振，强买入信号
                    signals.append('🔥 RSI+KDJ超卖共振')
                elif rsi > 70 and kdj_j > 85:
                    overbought_resonance = True
                    score -= 15  # 超买共振，强卖出信号
                    signals.append('🚨 RSI+KDJ超买共振')

            # ========== 4. MACD评估（配合位置判断）==========
            macd_signal = None
            macd_status = '中性'
            try:
                macd_line, macd_signal_line, macd_hist = TechnicalAnalysis.calculate_macd(close)
                macd_val = float(macd_line.iloc[-1])
                signal_val = float(macd_signal_line.iloc[-1])
                hist_val = float(macd_hist.iloc[-1])

                if macd_val > signal_val:
                    macd_signal = '金叉'
                    # MACD在零轴下金叉更有价值（底部启动）
                    if macd_val < 0:
                        score += 12
                        macd_status = '零轴下金叉'
                        signals.append('MACD零轴下金叉（底部信号）')
                    else:
                        score += 5
                        macd_status = '金叉'
                else:
                    macd_signal = '死叉'
                    # MACD在零轴上死叉风险大
                    if macd_val > 0:
                        score -= 12
                        macd_status = '零轴上死叉'
                        signals.append('⚠️ MACD零轴上死叉')
                    else:
                        score -= 5
                        macd_status = '死叉'

                # MACD柱状图趋势
                if len(macd_hist) >= 3:
                    hist_trend = [float(macd_hist.iloc[-i]) for i in range(1, 4)]
                    if hist_trend[0] > hist_trend[1] > hist_trend[2]:  # 红柱放大
                        score += 5
                    elif hist_trend[0] < hist_trend[1] < hist_trend[2]:  # 绿柱放大
                        score -= 5
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:2248 non-fatal exception: %s", _exc)
            # ========== 5. 布林带评估 ==========
            bb_status = '中轨'
            bb_width = 0
            try:
                upper, middle, lower = TechnicalAnalysis.calculate_bollinger_bands(close, period=20, std_dev=2)
                upper_val = float(upper.iloc[-1])
                middle_val = float(middle.iloc[-1])
                lower_val = float(lower.iloc[-1])
                bb_width = (upper_val - lower_val) / middle_val * 100 if middle_val > 0 else 0

                if current_price < lower_val:
                    bb_status = '下轨下方'
                    # 跌破下轨，观察是否企稳
                    prev_close = float(close.iloc[-2])
                    if prev_close < lower_val and current_price > prev_close:
                        score += 10  # 下轨企稳反弹
                        signals.append('布林下轨企稳反弹')
                    else:
                        score += 3  # 跌破下轨，有机会但需观察
                elif current_price > upper_val:
                    bb_status = '上轨上方'
                    score -= 10  # 突破上轨，短期超买
                    signals.append('⚠️ 突破布林上轨')
                elif current_price > middle_val:
                    bb_status = '中轨上方'
                    score += 3
                else:
                    bb_status = '中轨下方'
                    score -= 3

                # 布林带收窄（变盘信号）
                if bb_width < 8:
                    signals.append('布林带收窄，可能变盘')
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:2284 non-fatal exception: %s", _exc)
            # ========== 6. 均线系统评估 ==========
            ma5 = ma10 = ma20 = ma60 = None
            ma_status = '中性'
            try:
                ma5_series = TechnicalAnalysis.calculate_ma(close, 5)
                ma10_series = TechnicalAnalysis.calculate_ma(close, 10)
                ma20_series = TechnicalAnalysis.calculate_ma(close, 20)
                ma60_series = TechnicalAnalysis.calculate_ma(close, 60)

                ma5 = float(ma5_series.iloc[-1]) if len(ma5_series.dropna()) else None
                ma10 = float(ma10_series.iloc[-1]) if len(ma10_series.dropna()) else None
                ma20 = float(ma20_series.iloc[-1]) if len(ma20_series.dropna()) else None
                ma60 = float(ma60_series.iloc[-1]) if len(ma60_series.dropna()) else None

                if all([ma5, ma10, ma20]):
                    if ma5 > ma10 > ma20:
                        ma_status = '多头排列'
                        score += 10
                        if ma60 and ma20 > ma60:
                            score += 5
                            ma_status = '强多头排列'
                    elif ma5 < ma10 < ma20:
                        ma_status = '空头排列'
                        score -= 12
                        if ma60 and ma20 < ma60:
                            score -= 5
                            ma_status = '强空头排列'
                            signals.append('⚠️ 强空头排列')

                    # 检测均线突破（站上/跌破20日线）
                    if ma20 and len(close) >= 2:
                        prev_close = float(close.iloc[-2])
                        prev_ma20 = float(ma20_series.iloc[-2]) if len(ma20_series) >= 2 else ma20
                        if current_price > ma20 and prev_close <= prev_ma20:
                            score += 8
                            signals.append('站上20日均线')
                        elif current_price < ma20 and prev_close >= prev_ma20:
                            score -= 8
                            signals.append('⚠️ 跌破20日均线')
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:2326 non-fatal exception: %s", _exc)
            # ========== 7. 量价配合评分 ==========
            volume_ratio = None
            vol_price_status = '数据不足'
            volume_price_available = False
            try:
                if len(volume) >= 6 and len(close) >= 2:
                    current_vol = float(volume.iloc[-1])
                    avg_vol_5 = float(volume.iloc[-6:-1].mean())
                    if math.isfinite(current_vol) and math.isfinite(avg_vol_5) and current_vol > 0 and avg_vol_5 > 0:
                        volume_ratio = current_vol / avg_vol_5
                        volume_price_available = True

                        prev_close = float(close.iloc[-2])
                        price_up = current_price > prev_close

                        if price_up and volume_ratio >= 1.5:
                            score += 10  # 放量上涨
                            vol_price_status = '放量上涨'
                            signals.append('放量上涨')
                        elif not price_up and volume_ratio < 0.8:
                            score += 5  # 缩量下跌（正常调整）
                            vol_price_status = '缩量回调'
                        elif price_up and volume_ratio < 0.7:
                            score -= 5  # 缩量上涨（上涨乏力）
                            vol_price_status = '缩量上涨'
                            signals.append('缩量上涨，动能不足')
                        elif not price_up and volume_ratio >= 1.5:
                            score -= 10  # 放量下跌（抛压重）
                            vol_price_status = '放量下跌'
                            signals.append('⚠️ 放量下跌')
                        else:
                            vol_price_status = '量能平稳'
            except Exception:
                volume_ratio = None
                volume_price_available = False

            if not volume_price_available:
                return None, {
                    'available': False,
                    'status': 'unavailable',
                    'error': '近5日均量或最新成交量无效，技术分析的量价确认缺失',
                    'volume_ratio': None,
                    'vol_price_status': '数据不足',
                }

            # 确保分数在0-100范围内
            score = max(0, min(100, score))

            details = {
                'available': True,
                'status': 'available',
                'current_price': current_price,
                'RSI': rsi,
                'RSI_status': rsi_status,
                'KDJ_K': kdj_k,
                'KDJ_D': kdj_d,
                'KDJ_J': kdj_j,
                'KDJ_status': kdj_status,
                'MACD': macd_signal,
                'MACD_status': macd_status,
                'Bollinger': bb_status,
                'Bollinger_width': round(bb_width, 2),
                'MA5': ma5,
                'MA10': ma10,
                'MA20': ma20,
                'MA60': ma60,
                'long_trend': {
                    'indicator': 'MA250',
                    'state': ma250_state,
                    'state_label': {
                        'insufficient_history': '年线样本不足',
                        'unavailable': '年线数据不可用',
                        'above_rising': '收盘在年线上方且年线抬升',
                        'above_falling': '收盘在年线上方但年线下行',
                        'above_flat_or_unknown': '收盘在年线上方，年线斜率走平或未知',
                        'below_rising': '收盘在年线下方但年线抬升',
                        'below_falling': '收盘在年线下方且年线下行',
                        'below_flat_or_unknown': '收盘在年线下方，年线斜率走平或未知',
                    }.get(ma250_state, '年线状态未知'),
                    'close': round(current_price, 4),
                    'ma250': round(ma250, 4) if ma250 is not None else None,
                    'distance_pct': ma250_distance_pct,
                    'slope_20_sessions_pct': ma250_slope_20_pct,
                    'valid_bars': ma250_valid_bars,
                    'penalty_applied': ma250_penalty_applied,
                    'score_effect': -15 if ma250_penalty_applied else 0,
                    'score_effect_is_legacy_heuristic': True,
                },
                'MA_status': ma_status,
                'volume_ratio': round(volume_ratio, 2) if volume_ratio is not None else None,
                'vol_price_status': vol_price_status,
                'volume_price_available': volume_price_available,
                'oversold_resonance': oversold_resonance,
                'overbought_resonance': overbought_resonance,
                'signals': signals,
                'scoring_method': 'v4.0_resonance_based'
            }

            return round(score, 2), details

        except Exception as e:
            logger.error(f"技术分析评分失败: {e}")
            return None, {'available': False, 'status': 'unavailable', 'error': str(e)}

    def _check_low_position_start(self, stock_code: str,
                                  historical_data: Optional[pd.DataFrame]) -> Tuple[float, Dict]:
        """
        低位启动检测 (额外加分项)

        检测逻辑:
        1. 长期低位: 当前价格处于近一年(250日)价格分位数的20%以下
        2. 底部企稳: 近20日振幅收窄
        3. 启动信号:
           - 放量上涨: 当日涨幅>3%且量比>1.5
           - 均线突破: 站上20日均线且20日线走平或向上
        """
        try:
            if historical_data is None or historical_data.empty or len(historical_data) < 60:
                return 0.0, {}

            close = historical_data['close']
            volume = historical_data['volume']
            current_price = float(close.iloc[-1])

            # 1. 长期低位检测
            lookback = min(len(close), 250)
            recent_data = close.iloc[-lookback:]
            high_year = float(recent_data.max())
            low_year = float(recent_data.min())
            
            # 价格分位数 (0-1)
            position_pct = (current_price - low_year) / (high_year - low_year + 1e-6)
            
            is_low_position = position_pct < 0.25  # 处于底部25%区间

            if not is_low_position:
                return 0.0, {'is_low_position': False, 'position_pct': round(position_pct, 2)}

            bonus = 0.0
            signals = []

            # 2. 启动信号检测
            # 2.1 放量大涨
            prev_close = float(close.iloc[-2])
            change_pct = (current_price / prev_close - 1) * 100
            
            avg_vol_5 = float(volume.iloc[-6:-1].mean())
            current_vol = float(volume.iloc[-1])
            vol_ratio = current_vol / avg_vol_5 if avg_vol_5 > 0 else 0
            
            if change_pct > 3.0 and vol_ratio > 1.5:
                bonus += 15.0 # 【大幅提升】低位放量大涨加分（原5.0）
                signals.append('低位放量大涨')

            # 2.2 均线突破 (站上20日线)
            ma20 = float(close.rolling(window=20).mean().iloc[-1])
            ma20_prev = float(close.rolling(window=20).mean().iloc[-2])
            
            if current_price > ma20 and ma20 >= ma20_prev:
                # 且之前在均线下方
                if prev_close < ma20:
                    bonus += 10.0 # 【大幅提升】底部突破20日线加分（原3.0）
                    signals.append('底部突破20日线')

            # 2.3 筹码集中 (简单模拟: 波动率收窄)
            volatility = close.iloc[-20:].std() / close.iloc[-20:].mean()
            if volatility < 0.02: # 波动率很低，横盘整理
                bonus += 5.0 # 【提升】底部横盘缩量加分（原2.0）
                signals.append('底部横盘缩量')

            return bonus, {
                'is_low_position': True,
                'position_pct': round(position_pct, 2),
                'bonus': bonus,
                'signals': signals
            }

        except Exception as e:
            logger.warning(f"低位启动检测失败: {e}")
            return 0.0, {}

    def _score_momentum(self, stock_code: str,
                        historical_data: Optional[pd.DataFrame]) -> Tuple[float, Dict]:
        """
        位置与时机评分 (0-100分) - v4.0 游资思维重构版

        核心理念：反追涨！
        - 已涨股票是风险，不是机会
        - 调整到位才是机会
        - 底部启动才是最佳买点

        评分逻辑（游资视角）:
        - 当前位置：距离年内高点的回撤幅度（回撤多=机会大）
        - 调整到位：涨幅后的健康回踩（3%-10%最佳）
        - 底部企稳：长期下跌后的企稳信号
        - 惩罚追涨：近期涨幅过大严重扣分
        """
        try:
            if historical_data is None or historical_data.empty:
                return None, {'available': False, 'status': 'unavailable', 'error': '无历史数据'}

            close = historical_data['close']
            volume = historical_data['volume']

            if len(close) < 20:
                return None, {'available': False, 'status': 'unavailable', 'error': '有效日线不足20根'}

            score = 50.0  # 基准分
            current_price = float(close.iloc[-1])
            signals = []

            # ========== 1. 当前位置评分 (-30 ~ +35) ==========
            # 核心：处于低位是机会，处于高位是风险
            lookback = min(len(close), 250)
            recent_close = close.iloc[-lookback:]
            year_high = float(recent_close.max())
            year_low = float(recent_close.min())

            # 计算位置分位数 (0-1, 0=最低, 1=最高)
            position_pct = (current_price - year_low) / (year_high - year_low + 1e-6)
            # 计算距离高点的回撤幅度
            distance_from_high = (year_high - current_price) / year_high * 100 if year_high > 0 else 0

            # 趋势检查 (v4.1新增)
            ma60 = float(close.rolling(window=60).mean().iloc[-1]) if len(close) >= 60 else current_price
            ma20 = float(close.rolling(window=20).mean().iloc[-1]) if len(close) >= 20 else current_price
            ma250 = float(close.rolling(window=250).mean().iloc[-1]) if len(close) >= 250 else None
            
            is_downtrend = current_price < ma60
            
            # 完美空头排列检测 (v4.2)
            # 价格 < MA20 < MA60 < MA250 (如果有MA250)
            is_perfect_downtrend = False
            if ma250:
                if current_price < ma20 < ma60 < ma250:
                    is_perfect_downtrend = True
            elif current_price < ma20 < ma60: # 如果没有年线，看前三均线
                 is_perfect_downtrend = True

            if position_pct <= 0.20:
                if is_perfect_downtrend:
                    score -= 10  # 完美下降通道，深不见底，即使低位也是风险
                    signals.append('🚨 完美下降通道(均线空头)，价值陷阱风险')
                elif is_downtrend:
                    score += 5   # 下跌趋势中的低位，风险仍存，大幅降分
                    signals.append('处于年内底部20%区间(趋势向下)')
                else:
                    score += 35  # 底部20%区间，极佳机会
                    signals.append('处于年内底部20%区间')
            elif position_pct <= 0.35:
                if is_perfect_downtrend:
                    score -= 15  # 下降通道中位，风险更大
                    signals.append('🚨 下降通道中位，切勿接飞刀')
                elif is_downtrend:
                    score += 0   # 下跌趋势中位，不加分
                    signals.append('处于年内底部35%区间(趋势向下)')
                else:
                    score += 25  # 底部35%区间，良好机会
                    signals.append('处于年内底部35%区间')
            elif position_pct <= 0.50:
                score += 10  # 中部区间，一般
                signals.append('处于年内中部区间')
            elif position_pct <= 0.70:
                score -= 15  # 中高位区间，风险增加（原-10）
                signals.append('处于年内中高位区间')
            elif position_pct <= 0.85:
                score -= 40  # 【大幅严惩】高位区间，追高风险（原-20）
                signals.append('⚠️ 处于年内高位区间')
            else:
                score -= 60  # 【极度严惩】接近年内最高，极高风险（原-30）
                signals.append('🚨 接近年内最高点，追高风险极大')

            # ========== 2. 近期涨幅惩罚 (游资反追涨核心) ==========
            # 近5日涨幅 - 已涨股票要扣分！
            change_5d = (current_price / float(close.iloc[-6]) - 1) * 100 if len(close) >= 6 else 0

            # 长期横盘检测 (新增)
            # 如果长期波动率极低，且位置不高，视为“长期横盘吸筹”，不应视为下跌趋势或无动量
            is_long_consolidation = False
            if len(close) >= 120:
                # 计算120日价格区间
                hist_120 = close.iloc[-120:]
                high_120 = float(hist_120.max())
                low_120 = float(hist_120.min())
                # 如果120日振幅小于30%，视为长期横盘
                amplitude_120 = (high_120 - low_120) / low_120 if low_120 > 0 else 1.0
                
                # 计算120日均线斜率（简单的线性回归或首尾比较）
                # 这里简单比较首尾
                price_start = float(hist_120.iloc[0])
                trend_change = abs(current_price - price_start) / price_start

                if amplitude_120 < 0.30 and trend_change < 0.15:
                    is_long_consolidation = True
                    score += 20
                    signals.append('📉 长期底部横盘(120日振幅<30%)，筹码集中')
                    
                    # 如果横盘期间有放量，更加分
                    vol_120 = volume.iloc[-120:]
                    avg_vol_120 = float(vol_120.mean())
                    recent_vol_20 = float(volume.iloc[-20:].mean())
                    if recent_vol_20 > avg_vol_120 * 1.2:
                        score += 10
                        signals.append('横盘期间近期温和放量')

            if change_5d > 20:
                score -= 50  # 【严惩】5日涨幅超20%，严重高位风险（原-30）
                signals.append('🚨 5日涨幅超20%，高位接盘风险')
            elif change_5d > 15:
                score -= 30  # 【严惩】5日涨幅15-20%，追涨风险（原-20）
                signals.append('⚠️ 5日涨幅超15%，追涨风险')
            elif change_5d > 10:
                score -= 15  # 5日涨幅10-15%，需谨慎（原-10）
                signals.append('5日涨幅较大，注意回调风险')
            elif change_5d > 5:
                score -= 5   # 5日涨幅5-10%，轻微风险
            elif 0 <= change_5d <= 3:
                score += 5   # 微涨或横盘，可能是启动前兆
                signals.append('近期横盘整理')
            elif -5 <= change_5d < 0:
                score += 10  # 小幅回调，可能是买点
                signals.append('小幅回调，观察支撑')
            elif -10 <= change_5d < -5:
                score += 5   # 回调较深，观察企稳
            else:
                score -= 5   # 大幅下跌，可能趋势走坏

            next_day_risk_score = 35.0
            close_strength = 0.5
            upper_shadow_ratio = 0.0
            rebound_setup = False
            rebound_signal_count = 0
            current_vol = float(volume.iloc[-1]) if len(volume) > 0 else 0.0

            if {'open', 'high', 'low'}.issubset(historical_data.columns):
                try:
                    today_open = float(historical_data['open'].iloc[-1])
                    today_high = float(historical_data['high'].iloc[-1])
                    today_low = float(historical_data['low'].iloc[-1])
                    day_range = max(today_high - today_low, current_price * 0.001)
                    close_strength = (current_price - today_low) / day_range
                    upper_shadow_ratio = (today_high - current_price) / day_range

                    high_series = historical_data['high']
                    low_series = historical_data['low']
                    if len(high_series) >= 10 and len(low_series) >= 10:
                        avg_amp_10 = float(((high_series.iloc[-10:] - low_series.iloc[-10:]) /
                                            low_series.iloc[-10:].replace(0, np.nan)).mean())
                    else:
                        avg_amp_10 = 0.0
                    today_amp = (today_high - today_low) / today_low if today_low > 0 else 0.0

                    avg_vol_10 = float(volume.iloc[-11:-1].mean()) if len(volume) >= 11 else float(volume.mean())
                    vol_ratio_10 = current_vol / avg_vol_10 if avg_vol_10 > 0 else 1.0

                    if close_strength >= 0.72 and upper_shadow_ratio <= 0.25:
                        score += 8
                        rebound_signal_count += 1
                        signals.append('收盘接近全天高位')
                    elif close_strength < 0.35 or upper_shadow_ratio > 0.55:
                        score -= 12
                        next_day_risk_score += 22
                        signals.append('冲高回落，隔日承压')

                    if avg_amp_10 > 0 and today_amp > avg_amp_10 * 1.8 and close_strength < 0.55:
                        score -= 8
                        next_day_risk_score += 10
                        signals.append('当日波动过大，隔日分歧风险')

                    if vol_ratio_10 >= 1.2 and close_strength >= 0.65:
                        next_day_risk_score -= 8
                except Exception as _exc:
                    logger.warning("opportunity_scorer.py:2700 non-fatal exception: %s", _exc)
            # Explicitly account for repeated gap-up fades and wide but
            # directionless sessions. The helper reports observable daily-bar
            # facts only; it does not claim to know the intraday path.
            price_action = assess_daily_price_action(historical_data)
            if price_action.get('available'):
                latest_action = price_action.get('latest') or {}
                action_counts = price_action.get('counts') or {}
                action_signals = price_action.get('signals') or []
                gap_fade_days = int(action_counts.get('gap_up_fade_3d') or 0)
                wide_neutral_days = int(action_counts.get('wide_neutral_5d') or 0)

                if latest_action.get('high_open_fade'):
                    next_day_risk_score += 8
                    if (latest_action.get('volume_ratio') is not None
                            and float(latest_action['volume_ratio']) >= 1.5):
                        next_day_risk_score += 4
                if gap_fade_days >= 2:
                    score -= 5
                    next_day_risk_score += 8
                if latest_action.get('wide_neutral'):
                    score -= 4
                    next_day_risk_score += 8
                if wide_neutral_days >= 2:
                    score -= 3
                    next_day_risk_score += 5
                signals.extend(action_signals)

            try:
                rsi_series = TechnicalAnalysis.calculate_rsi(close, 14)
                if len(rsi_series.dropna()) >= 3:
                    rsi_now = float(rsi_series.iloc[-1])
                    rsi_prev = float(rsi_series.iloc[-2])
                    rsi_prev2 = float(rsi_series.iloc[-3])
                    if rsi_prev < 30 and rsi_now > rsi_prev:
                        score += 10
                        rebound_signal_count += 1
                        signals.append('RSI超卖回升')
                    if rsi_prev2 < 30 and rsi_now > rsi_prev and rsi_prev > rsi_prev2:
                        score += 8
                        rebound_signal_count += 1
                        signals.append('RSI连续抬升')
                    if rsi_now > 78:
                        next_day_risk_score += 12
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:2746 non-fatal exception: %s", _exc)
            if len(close) >= 4:
                is_price_turn = float(close.iloc[-1]) > float(close.iloc[-2]) and float(close.iloc[-2]) <= float(close.iloc[-3])
                if is_price_turn and position_pct <= 0.45:
                    score += 8
                    rebound_signal_count += 1
                    signals.append('短线止跌拐点')

            rebound_setup = rebound_signal_count >= 2
            if rebound_setup:
                next_day_risk_score -= 10
            next_day_risk_score = max(0.0, min(100.0, next_day_risk_score))

            # 近20日涨幅 - 中期涨幅惩罚
            change_20d = (current_price / float(close.iloc[-21]) - 1) * 100 if len(close) >= 21 else 0
            if change_20d > 50:
                score -= 25  # 20日涨幅超50%，高位风险极大
                signals.append('🚨 20日涨幅超50%，一票否决级别')
            elif change_20d > 30:
                score -= 15  # 20日涨幅超30%，追涨风险
                signals.append('⚠️ 20日涨幅超30%')
            elif change_20d > 15:
                score -= 5   # 20日涨幅15-30%，需关��

            # 近60日涨幅 - 长期涨幅惩罚（游资核心：60日涨幅大意味着主力已完成拉升）
            change_60d = (current_price / float(close.iloc[-61]) - 1) * 100 if len(close) >= 61 else 0
            if change_60d > 80:
                score -= 60  # 【严惩】60日涨幅超80%，严重追高（原-40）
                signals.append('🚨 60日涨幅超80%，主力可能出货')
            elif change_60d > 50:
                score -= 35  # 【严惩】60日涨幅超50%（原-25）
                signals.append('⚠️ 60日涨幅超50%')
            elif change_60d > 30:
                score -= 15  # 60日涨幅超30%（原-10）

            # ========== 3. 调整到位评分 v4.1 (买点判断增强) ==========
            # v4.1改进：增加支撑位有效性和调整时间考量
            recent_10d_high = float(close.iloc[-10:].max())
            drawdown_from_recent = (recent_10d_high - current_price) / recent_10d_high * 100

            # 计算均线支撑
            ma5 = float(close.rolling(window=5).mean().iloc[-1]) if len(close) >= 5 else current_price
            ma10 = float(close.rolling(window=10).mean().iloc[-1]) if len(close) >= 10 else current_price
            ma20 = float(close.rolling(window=20).mean().iloc[-1]) if len(close) >= 20 else current_price
            ma60 = float(close.rolling(window=60).mean().iloc[-1]) if len(close) >= 60 else current_price

            # 判断当前价格与均线关系
            above_ma20 = current_price > ma20 * 0.98  # 允许2%容差
            above_ma60 = current_price > ma60 * 0.98
            near_ma20 = abs(current_price - ma20) / ma20 < 0.03  # 在MA20附近3%内
            near_ma60 = abs(current_price - ma60) / ma60 < 0.03

            # 计算调整时间（从近期高点到现在的天数）
            recent_high_idx = close.iloc[-10:].idxmax()
            try:
                days_since_high = len(close) - close.index.get_loc(recent_high_idx) - 1
            except Exception:
                days_since_high = 0

            # 判断是否为缩量调整（近期成交量<均值的80%）
            avg_vol_10 = float(volume.iloc[-11:-1].mean()) if len(volume) >= 11 else float(volume.iloc[-1])
            recent_vol_avg = float(volume.iloc[-3:].mean()) if len(volume) >= 3 else avg_vol_10
            is_shrinking_volume = recent_vol_avg < avg_vol_10 * 0.8

            entry_timing = '观望'
            adjustment_quality = '一般'

            # v4.1 综合判断调整到位
            if 5 <= drawdown_from_recent <= 15:
                if is_downtrend:
                    # 下跌趋势中，5-15%的回撤可能只是下跌中继，不是买点
                    base_score = 0
                    entry_timing = '趋势向下，谨慎抄底'
                    signals.append('下跌趋势中(回撤中)')
                else:
                    base_score = 15  # 基础分

                    # 支撑位有效性加分
                    if near_ma20:
                        base_score += 10
                        adjustment_quality = '回踩MA20支撑'
                        signals.append('回踩20日均线支撑')
                    elif near_ma60:
                        base_score += 8
                        adjustment_quality = '回踩MA60支撑'
                        signals.append('回踩60日均线支撑')
                    elif above_ma20:
                        base_score += 5
                        adjustment_quality = '站稳MA20上方'

                    # 调整时间加分（3-5天缩量整理最佳）
                    if 3 <= days_since_high <= 5 and is_shrinking_volume:
                        base_score += 8
                        signals.append('缩量整理3-5天（调整充分）')
                    elif 2 <= days_since_high <= 7:
                        base_score += 3

                    score += base_score
                    entry_timing = '最佳买点（调整到位）'
                    signals.append(f'调整到位，回撤{drawdown_from_recent:.1f}%')

            elif 3 <= drawdown_from_recent < 5:
                base_score = 8
                if near_ma20 or above_ma20:
                    base_score += 5
                    signals.append('小幅回踩，均线支撑有效')
                score += base_score
                entry_timing = '可买入'

            elif 15 < drawdown_from_recent <= 25:
                # 回撤较深，需要更强的支撑验证
                if near_ma60 and is_shrinking_volume:
                    score += 10
                    entry_timing = '回踩MA60，观察企稳'
                    signals.append('回踩60日均线，缩量企稳')
                elif above_ma60:
                    score += 5
                    entry_timing = '回撤较深，站稳MA60'
                else:
                    entry_timing = '回撤较深，观察支撑'

            elif drawdown_from_recent < 3:
                # 接近近期高点
                if is_shrinking_volume and days_since_high >= 2:
                    score += 0
                    entry_timing = '高位横盘蓄势'
                else:
                    score -= 5
                    entry_timing = '等待回调'

            elif drawdown_from_recent > 25:
                # 回撤过深
                if above_ma60:
                    entry_timing = '深度回调，MA60支撑'
                else:
                    score -= 5
                    entry_timing = '回撤过深，趋势可能走坏'

            # ========== 4. 底部启动信号 (额外加分) ==========
            # 条件：处于低位 + 放量上涨 + 突破均线
            if position_pct <= 0.35:  # 只有低位才检测启动信号
                prev_close = float(close.iloc[-2])
                today_change = (current_price / prev_close - 1) * 100

                # 放量检测
                avg_vol_20 = float(volume.iloc[-21:-1].mean()) if len(volume) >= 21 else 0
                current_vol = float(volume.iloc[-1])
                vol_ratio = current_vol / avg_vol_20 if avg_vol_20 > 0 else 1

                # 底部放量上涨信号
                if today_change > 3 and vol_ratio > 1.5:
                    score += 15
                    signals.append('🔥 底部放量上涨，启动信号')

                # 突破20日均线
                ma20 = float(close.rolling(window=20).mean().iloc[-1])
                ma20_prev = float(close.rolling(window=20).mean().iloc[-2]) if len(close) >= 21 else ma20
                if current_price > ma20 and prev_close <= ma20 and ma20 >= ma20_prev * 0.99:
                    score += 10
                    signals.append('底部突破20日均线')

            # ========== 6. 主力成本线支撑(VWAP)检测 (v4.2) ==========
            # 计算最近5天的VWAP
            if len(close) >= 5 and 'amount' in historical_data.columns:
                recent_amount = historical_data['amount'].iloc[-5:]
                recent_vol = historical_data['volume'].iloc[-5:]
                if recent_vol.sum() > 0:
                    # 假设amount是元，volume是手(100股)
                    vwap5 = recent_amount.sum() / recent_vol.sum() / 100
                    
                    # 检查是否在VWAP附近 (±2%)
                    if 0.98 <= current_price / vwap5 <= 1.02:
                        score += 10
                        signals.append('主力成本线支撑(VWAP)')
                    elif current_price > vwap5 and current_price / vwap5 < 1.05:
                         score += 5 # 站稳VWAP上方

            # ========== 7. VCP形态(波动收缩)检测 (v4.2) ==========
            # 检测最近20天，10天，5天的振幅是否递减
            if len(close) >= 20:
                highs = historical_data['high']
                lows = historical_data['low']
                
                def get_range(days):
                    h = float(highs.iloc[-days:].max())
                    l = float(lows.iloc[-days:].min())
                    if l > 0:
                        return (h - l) / l
                    return 1.0

                range_20 = get_range(20)
                range_10 = get_range(10)
                range_5 = get_range(5)
                
                # 简单的收缩判定: 20日振幅 > 10日振幅 > 5日振幅
                if range_20 > range_10 > range_5 and range_5 < 0.05: # 5日振幅小于5%
                    score += 15
                    signals.append('🔥 VCP形态(波动收缩)')

            # ========== 5. 连涨天数惩罚 ==========
            consecutive_up = 0
            for i in range(1, min(10, len(close))):
                if float(close.iloc[-i]) > float(close.iloc[-i-1]):
                    consecutive_up += 1
                else:
                    break

            if consecutive_up >= 7:
                score -= 20  # 连涨7天以上，高位风险
                signals.append('🚨 连涨超7天，追涨风险')
            elif consecutive_up >= 5:
                score -= 10  # 连涨5-6天
                signals.append('⚠️ 连涨5天以上')
            elif consecutive_up >= 3:
                score -= 5   # 连涨3-4天

            consecutive_down = 0
            for i in range(1, min(10, len(close))):
                if float(close.iloc[-i]) < float(close.iloc[-i-1]):
                    consecutive_down += 1
                else:
                    break

            if consecutive_down >= 3:
                if rebound_setup:
                    downtrend_penalty = 8 if consecutive_down == 3 else 12
                    score -= downtrend_penalty
                    signals.append(f'连续下跌{consecutive_down}天但出现止跌信号')
                else:
                    score -= 20
                    signals.append(f'连续下跌{consecutive_down}天，趋势偏弱')

            # ========== 8. [v4.5] 追高风险综合评估 ==========
            # 综合考虑：位置+涨幅+连涨天数，给出追高风险等级
            from analysis.risk_opportunity_engine import momentum_chase_risk
            chase_risk_score, chase_risk_factors = momentum_chase_risk(
                position_pct, change_5d, change_20d, consecutive_up, distance_from_high
            )

            # 追高风险等级判定（分数压缩到0-100，避免过激表述）
            chase_risk_level = 'low'
            chase_risk_score = max(0, min(100, chase_risk_score))

            if chase_risk_score >= 75:
                chase_risk_level = 'high'
                score -= 20
                signals.append(f'⚠️ 追高风险偏高({chase_risk_score}分): {", ".join(chase_risk_factors[:2])}')
            elif chase_risk_score >= 50:
                chase_risk_level = 'medium'
                score -= 10
                signals.append(f'⚠️ 追高风险居中({chase_risk_score}分)')
            elif chase_risk_score >= 25:
                chase_risk_level = 'low_medium'
                score -= 5

            # 确保分数在合理范围内
            score = max(0, min(100, score))

            next_day_risk_level = 'low'
            if next_day_risk_score >= 70:
                next_day_risk_level = 'high'
            elif next_day_risk_score >= 50:
                next_day_risk_level = 'medium'

            details = {
                'position_pct': round(position_pct, 2),
                'distance_from_high': round(distance_from_high, 2),
                'change_5d': round(change_5d, 2),
                'change_20d': round(change_20d, 2),
                'change_60d': round(change_60d, 2),
                'drawdown_from_recent': round(drawdown_from_recent, 2),
                'entry_timing': entry_timing,
                'consecutive_up_days': consecutive_up,
                'year_high': round(year_high, 2),
                'year_low': round(year_low, 2),
                'current_price': round(current_price, 2),
                'chase_risk_score': chase_risk_score,
                'chase_risk_level': chase_risk_level,
                'chase_risk_factors': chase_risk_factors,
                'next_day_risk_score': round(next_day_risk_score, 2),
                'next_day_risk_level': next_day_risk_level,
                'close_strength': round(close_strength, 2),
                'upper_shadow_ratio': round(upper_shadow_ratio, 2),
                'price_action': price_action,
                'rebound_setup': rebound_setup,
                'rebound_signal_count': rebound_signal_count,
                'signals': signals,
                'scoring_method': 'v4.5_anti_chasing_enhanced'
            }

            return round(score, 2), details

        except Exception as e:
            logger.error(f"位置时机评分失败: {e}")
            return None, {'available': False, 'status': 'unavailable', 'error': str(e)}

    def _detect_consecutive_volume_price_pattern(self, 
                                                  close: pd.Series, 
                                                  volume: pd.Series,
                                                  pattern_type: str = '放量上涨',
                                                  min_days: int = 2,
                                                  max_lookback: int = 10) -> Dict:
        """
        检测连续多日量价形态 - v4.5核心方法
        
        Args:
            close: 收盘价序列
            volume: 成交量序列
            pattern_type: 形态类型 ('放量上涨', '缩量下跌', '放量下跌', '缩量上涨')
            min_days: 最小连续天数
            max_lookback: 最大回溯天数
            
        Returns:
            {
                'detected': bool,           # 是否检测到形态
                'consecutive_days': int,    # 连续天数
                'avg_volume_ratio': float,  # 平均量比
                'total_gain_pct': float,    # 总涨跌幅
                'pattern_strength': str     # 形态强度: 'weak', 'medium', 'strong', 'very_strong'
            }
        """
        result = {
            'detected': False,
            'consecutive_days': 0,
            'avg_volume_ratio': 1.0,
            'total_gain_pct': 0.0,
            'pattern_strength': 'none'
        }
        
        try:
            if len(close) < 6 or len(volume) < 6:
                return result
            
            # 计算5日均量作为基准
            avg_vol_5 = float(volume.iloc[-6:-1].mean())
            if avg_vol_5 <= 0:
                return result
            
            consecutive_days = 0
            total_vol_ratio = 0.0
            start_price = float(close.iloc[-1])
            end_price = start_price
            
            # 从最近一天往前检测
            for i in range(1, min(max_lookback + 1, len(close))):
                curr_close = float(close.iloc[-i])
                prev_close = float(close.iloc[-i-1]) if i < len(close) - 1 else curr_close
                curr_vol = float(volume.iloc[-i])
                prev_vol = float(volume.iloc[-i-1]) if i < len(volume) - 1 else curr_vol
                
                vol_ratio = curr_vol / avg_vol_5
                price_change = curr_close - prev_close
                vol_change = curr_vol - prev_vol
                
                # 根据形态类型判断是否符合条件
                pattern_match = False
                
                if pattern_type == '放量上涨':
                    # 价格上涨 + 成交量放大(>1.1倍均量)
                    pattern_match = price_change > 0 and vol_ratio > 1.1
                elif pattern_type == '缩量下跌':
                    # 价格下跌 + 成交量萎缩(<0.9倍均量)
                    pattern_match = price_change < 0 and vol_ratio < 0.9
                elif pattern_type == '放量下跌':
                    # 价格下跌 + 成交量放大(>1.1倍均量) - 危险形态
                    pattern_match = price_change < 0 and vol_ratio > 1.1
                elif pattern_type == '缩量上涨':
                    # 价格上涨 + 成交量萎缩(<0.9倍均量) - 警告形态
                    pattern_match = price_change > 0 and vol_ratio < 0.9
                
                if pattern_match:
                    consecutive_days += 1
                    total_vol_ratio += vol_ratio
                    if consecutive_days == 1:
                        end_price = curr_close
                else:
                    # 形态中断，停止检测
                    break
            
            # 判断是否达到最小天数要求
            if consecutive_days >= min_days:
                result['detected'] = True
                result['consecutive_days'] = consecutive_days
                result['avg_volume_ratio'] = total_vol_ratio / consecutive_days if consecutive_days > 0 else 1.0
                
                # 计算总涨跌幅
                first_price = float(close.iloc[-consecutive_days-1]) if consecutive_days < len(close) else float(close.iloc[0])
                result['total_gain_pct'] = (end_price / first_price - 1) * 100 if first_price > 0 else 0
                
                # 判断形态强度
                avg_vol = result['avg_volume_ratio']
                days = consecutive_days
                if days >= 5 and avg_vol > 1.5:
                    result['pattern_strength'] = 'very_strong'
                elif days >= 4 or (days >= 3 and avg_vol > 1.5):
                    result['pattern_strength'] = 'strong'
                elif days >= 3 or (days >= 2 and avg_vol > 1.3):
                    result['pattern_strength'] = 'medium'
                else:
                    result['pattern_strength'] = 'weak'
            
            return result
            
        except Exception as e:
            logger.debug(f"量价形态检测失败: {e}")
            return result

    def _score_volume_health(self, stock_code: str,
                             historical_data: Optional[pd.DataFrame]) -> Tuple[float, Dict]:
        """
        量价健康度评分 (0-100分) - v4.5 连续放量上涨/缩量下跌优化版

        核心优化（v4.5）:
        - 连续多日放量上涨: 重点加分项（健康上涨形态）
        - 连续多日缩量下跌: 健康调整形态，加分
        - 量价同向: 价涨量增/价跌量缩为健康
        - 量比: 当日成交量与5日均量比值
        - 成交量连续变化: 不等同资金流入连续性
        - 异常放量检测: 突然巨量可能是风险信号
        """
        try:
            if historical_data is None or historical_data.empty:
                return None, {'available': False, 'status': 'unavailable', 'error': '无历史数据'}

            close = pd.to_numeric(historical_data['close'], errors='coerce').replace([np.inf, -np.inf], np.nan)
            volume = pd.to_numeric(historical_data['volume'], errors='coerce').replace([np.inf, -np.inf], np.nan)

            if len(close) < 6 or len(volume) < 6:
                return None, {'available': False, 'status': 'unavailable', 'error': '量价健康评分至少需要6根有效日线'}

            if close.iloc[-6:].isna().any() or volume.iloc[-6:].isna().any():
                return None, {'available': False, 'status': 'unavailable', 'error': '近6根日线收盘价或成交量存在空值/非有限值'}
            if bool((close.iloc[-6:] <= 0).any()) or bool((volume.iloc[-6:] < 0).any()):
                return None, {'available': False, 'status': 'unavailable', 'error': '近6根日线收盘价或成交量超出有效范围'}

            score = 50.0  # 基准分
            signals = []

            # 1. 量价同向评分 (-20 ~ +25)
            price_changes = []
            vol_changes = []
            for i in range(1, min(6, len(close))):
                pc = float(close.iloc[-i]) - float(close.iloc[-i-1])
                vc = float(volume.iloc[-i]) - float(volume.iloc[-i-1])
                price_changes.append(pc)
                vol_changes.append(vc)

            # 计算量价同向率
            same_direction_count = sum(1 for pc, vc in zip(price_changes, vol_changes)
                                      if (pc > 0 and vc > 0) or (pc < 0 and vc < 0))
            same_direction_rate = same_direction_count / len(price_changes) if price_changes else 0

            if same_direction_rate >= 0.8:
                score += 25  # 量价高度同向
            elif same_direction_rate >= 0.6:
                score += 15  # 量价较为同向
            elif same_direction_rate >= 0.4:
                score += 5   # 量价一般
            else:
                score -= 20  # 量价背离严重

            # 2. 量比评分 (-15 ~ +20)
            current_vol = float(volume.iloc[-1])
            avg_vol_5 = float(volume.iloc[-6:-1].mean())
            if not math.isfinite(current_vol) or not math.isfinite(avg_vol_5) or current_vol <= 0 or avg_vol_5 <= 0:
                return None, {'available': False, 'status': 'unavailable', 'error': '近5日均量或最新成交量无效，不能计算量比'}
            volume_ratio = current_vol / avg_vol_5
            
            # 获取位置信息辅助判断 (v4.2优化)
            lookback = min(len(close), 250)
            year_high = float(close.iloc[-lookback:].max())
            year_low = float(close.iloc[-lookback:].min())
            current_price = float(close.iloc[-1])
            if not all(math.isfinite(value) for value in (year_high, year_low, current_price)) or year_high <= year_low:
                return None, {'available': False, 'status': 'unavailable', 'error': '历史价格区间无效，不能计算位置分位'}
            position_pct = (current_price - year_low) / (year_high - year_low)
            is_low_pos = position_pct < 0.3

            if 1.5 <= volume_ratio <= 3.0:
                score += 25  # 【提升】温和放量，资金流入（从20提升到25）
            elif 1.2 <= volume_ratio < 1.5:
                score += 15  # 【提升】略微放量（从10提升到15）
            elif 0.8 <= volume_ratio < 1.2:
                score += 0   # 量能平稳
            elif volume_ratio > 3.0:
                if is_low_pos:
                    score += 35  # 【大幅提升】底部区间放量特征，不识别交易者身份（从25提升到35）
                    signals.append('🔥 底部巨量(量比>3)，强启动信号')
                else:
                    score -= 5   # 高位/中位异常放量，需警惕出货
                    signals.append('⚠️ 异常巨量(量比>3)')
            else:
                score -= 15  # 缩量严重

            # 3. 成交量连续变化评分（仅为量价代理）
            consecutive_vol_up = 0
            for i in range(1, min(6, len(volume))):
                if float(volume.iloc[-i]) > float(volume.iloc[-i-1]):
                    consecutive_vol_up += 1
                else:
                    break

            if 2 <= consecutive_vol_up <= 4:
                score += 20  # 【提升】成交量连续增加（从15提升到20）
            elif consecutive_vol_up >= 5:
                score += 15  # 【提升】放量过久需注意（从10提升到15）
            elif consecutive_vol_up == 1:
                score += 8   # 【提升】单日放量（从5提升到8）

            # 4. 伸缩倍量柱检测 (v4.2)
            # 逻辑：前天缩量，昨天倍量，今天缩量/放量均可，关键是中间的倍量柱确立资金介入
            # 近5天内是否存在倍量柱 (Vol > 2 * PrevVol) 且位置处于低位
            double_vol_signal = False
            if len(volume) >= 5 and is_low_pos:
                for i in range(1, 4): # 检查最近3天
                    curr = float(volume.iloc[-i])
                    prev = float(volume.iloc[-i-1])
                    if prev > 0 and curr / prev >= 1.95:
                        double_vol_signal = True
                        break
            
            if double_vol_signal:
                score += 25  # 【大幅提升】倍量柱形态加分从15提升到25
                signals.append('底部倍量柱（成交量代理，不识别交易者身份）')

            # 5. MACD底部反转检测 (v4.2)
            # 逻辑：MACD金叉 + (底背离 OR 零轴附近)
            macd_reversal = False
            try:
                from analysis.technical_analysis import TechnicalAnalysis
                macd, signal, hist = TechnicalAnalysis.calculate_macd(close)
                
                # 最近3天内金叉
                golden_cross = False
                for i in range(1, 4):
                    if float(macd.iloc[-i]) > float(signal.iloc[-i]) and float(macd.iloc[-i-1]) <= float(signal.iloc[-i-1]):
                        golden_cross = True
                        break
                
                if golden_cross and is_low_pos:
                    macd_reversal = True
            except:
                pass
            
            if macd_reversal:
                score += 10
                signals.append('MACD底部反转金叉')

            # 共振加分：倍量柱 + MACD反转
            if double_vol_signal and macd_reversal:
                score += 15
                signals.append('倍量形态与MACD金叉共振（观察信号，未校准为买点）')

            # 6. 价涨量增检测（最近一天）
            last_price_up = float(close.iloc[-1]) > float(close.iloc[-2])
            last_vol_up = float(volume.iloc[-1]) > float(volume.iloc[-2])

            if last_price_up and last_vol_up:
                score += 10  # 价涨量增，最健康信号
            elif not last_price_up and not last_vol_up:
                score += 5   # 价跌量缩，正常调整
            elif last_price_up and not last_vol_up:
                score -= 5   # 价涨量缩，上涨乏力
            else:
                score -= 10  # 价跌量增，抛压较重

            # 7. [新增] 量能逐渐放大检测 (Volume Gradually Increasing)
            # 检查最近5天的量能趋势
            try:
                if len(volume) >= 5:
                    vol_ma5 = volume.rolling(window=5).mean()
                    # 趋势向上：MA5连续3天上涨
                    if vol_ma5.iloc[-1] > vol_ma5.iloc[-2] > vol_ma5.iloc[-3]:
                         score += 10
                         signals.append('量能温和放大(MA5上行)')
                    # 或者：量能逐级放大 (Vol_t > Vol_t-1 > Vol_t-2)
                    elif float(volume.iloc[-1]) > float(volume.iloc[-2]) > float(volume.iloc[-3]):
                         score += 8
                         signals.append('成交量逐级放大')
            except:
                pass

            # 8. [新增] 缩量回调检测 (Shrinking Volume on Drop) - 增强版
            # 检查最近4天内，如果是下跌，是否缩量
            shrink_drop_count = 0
            try:
                for i in range(1, min(5, len(close))): 
                    p_curr = float(close.iloc[-i])
                    p_prev = float(close.iloc[-i-1])
                    v_curr = float(volume.iloc[-i])
                    v_prev = float(volume.iloc[-i-1])
                    
                    if p_curr < p_prev and v_curr < v_prev:
                        shrink_drop_count += 1
                
                if shrink_drop_count >= 2:
                    score += 10  # 连续缩量回调，加分
                    signals.append(f'近期缩量回调({shrink_drop_count}天)')
            except:
                pass

            # 9. [新增] 连续买入 (Continuous Buying) - 连续价涨量增
            # 检查最近连续价涨量增的天数
            buy_streak = 0
            try:
                for i in range(1, min(6, len(close))):
                    p_curr = float(close.iloc[-i])
                    p_prev = float(close.iloc[-i-1])
                    v_curr = float(volume.iloc[-i])
                    v_prev = float(volume.iloc[-i-1])
                    
                    if p_curr > p_prev and v_curr > v_prev:
                        buy_streak += 1
                    else:
                        break 
                
                if buy_streak >= 2:
                    buy_streak_score = 10 + (buy_streak - 2) * 5
                    score += buy_streak_score
                    signals.append(f'连续价涨量增({buy_streak}天)')
            except:
                pass

            # 10. [v4.5核心] 连续多日放量上涨检测 (Consecutive Volume-Up Price-Up)
            # 游资核心形态: 连续放量上涨是主力持续吸筹的强信号
            consecutive_vol_up_price_up = self._detect_consecutive_volume_price_pattern(
                close, volume, pattern_type='放量上涨'
            )
            if consecutive_vol_up_price_up['detected']:
                days = consecutive_vol_up_price_up['consecutive_days']
                avg_vol_ratio = consecutive_vol_up_price_up['avg_volume_ratio']
                total_gain = consecutive_vol_up_price_up['total_gain_pct']
                
                # 根据连续天数和放量幅度动态加分
                if days >= 5:
                    bonus = 35  # 5天以上连续放量上涨，极强信号
                    signals.append(f'🔥🔥 连续{days}日放量上涨(量比{avg_vol_ratio:.1f}x,涨幅{total_gain:.1f}%)')
                elif days >= 4:
                    bonus = 28
                    signals.append(f'🔥 连续{days}日放量上涨(量比{avg_vol_ratio:.1f}x,涨幅{total_gain:.1f}%)')
                elif days >= 3:
                    bonus = 20
                    signals.append(f'连续{days}日放量上涨(量比{avg_vol_ratio:.1f}x)')
                elif days >= 2:
                    bonus = 12
                    signals.append(f'连续{days}日放量上涨')
                else:
                    bonus = 0
                
                # 低位放量上涨额外加分
                if is_low_pos and days >= 3:
                    bonus += 10
                    signals.append('低位连续放量上涨（量价现象）')
                
                score += bonus

            # 11. [v4.5核心] 连续多日缩量下跌检测 (Consecutive Volume-Down Price-Down)
            # 健康调整形态: 缩量下跌说明抛压减轻，调整接近尾声
            consecutive_vol_down_price_down = self._detect_consecutive_volume_price_pattern(
                close, volume, pattern_type='缩量下跌'
            )
            if consecutive_vol_down_price_down['detected']:
                days = consecutive_vol_down_price_down['consecutive_days']
                avg_vol_ratio = consecutive_vol_down_price_down['avg_volume_ratio']
                total_loss = abs(consecutive_vol_down_price_down['total_gain_pct'])
                
                # 缩量下跌是健康调整，但需要结合位置判断
                if days >= 4:
                    bonus = 20  # 4天以上缩量下跌，调整充分
                    signals.append(f'连续{days}日缩量下跌(量比{avg_vol_ratio:.1f}x,跌幅{total_loss:.1f}%),调整充分')
                elif days >= 3:
                    bonus = 15
                    signals.append(f'连续{days}日缩量下跌(量比{avg_vol_ratio:.1f}x),健康调整')
                elif days >= 2:
                    bonus = 8
                    signals.append(f'连续{days}日缩量下跌,正常回调')
                else:
                    bonus = 0
                
                # 如果是低位缩量下跌后企稳，更佳
                if is_low_pos and days >= 3:
                    bonus += 8
                    signals.append('低位缩量整理(筹码集中)')
                
                score += bonus

            # 12. [v4.5] 放量下跌风险检测 (Volume-Up Price-Down Warning)
            # 危险形态: 放量下跌说明主力出货
            consecutive_vol_up_price_down = self._detect_consecutive_volume_price_pattern(
                close, volume, pattern_type='放量下跌'
            )
            if consecutive_vol_up_price_down['detected']:
                days = consecutive_vol_up_price_down['consecutive_days']
                avg_vol_ratio = consecutive_vol_up_price_down['avg_volume_ratio']
                total_loss = abs(consecutive_vol_up_price_down['total_gain_pct'])
                
                # 放量下跌是危险信号，扣分
                if days >= 3:
                    penalty = 25
                    signals.append(f'⚠️ 连续{days}日放量下跌(量比{avg_vol_ratio:.1f}x,跌幅{total_loss:.1f}%),抛压沉重')
                elif days >= 2:
                    penalty = 15
                    signals.append(f'⚠️ 连续{days}日放量下跌,需警惕')
                else:
                    penalty = 0
                
                score -= penalty

            # 13. [v4.5] 缩量上涨警告 (Volume-Down Price-Up Warning)
            # 警告形态: 缩量上涨说明上涨动能不足
            consecutive_vol_down_price_up = self._detect_consecutive_volume_price_pattern(
                close, volume, pattern_type='缩量上涨'
            )
            if consecutive_vol_down_price_up['detected']:
                days = consecutive_vol_down_price_up['consecutive_days']
                
                # 缩量上涨是警告信号，轻微扣分
                if days >= 3:
                    penalty = 10
                    signals.append(f'缩量上涨{days}日,上涨动能不足')
                elif days >= 2:
                    penalty = 5
                    signals.append(f'缩量上涨,动能减弱')
                else:
                    penalty = 0
                
                score -= penalty

            score = max(0, min(100, score))

            volume_health = '健康'
            if score >= 70:
                volume_health = '非常健康'
            elif score >= 55:
                volume_health = '健康'
            elif score >= 40:
                volume_health = '一般'
            else:
                volume_health = '较差'

            details = {
                'volume_ratio': round(volume_ratio, 2),
                'same_direction_rate': round(same_direction_rate, 2),
                'consecutive_vol_up_days': consecutive_vol_up,
                'last_price_up': last_price_up,
                'last_vol_up': last_vol_up,
                'signals': signals,
                'volume_health': volume_health,
                'volume_price_patterns': {
                    'vol_up_price_up': consecutive_vol_up_price_up if consecutive_vol_up_price_up['detected'] else None,
                    'vol_down_price_down': consecutive_vol_down_price_down if consecutive_vol_down_price_down['detected'] else None,
                    'vol_up_price_down': consecutive_vol_up_price_down if consecutive_vol_up_price_down['detected'] else None,
                    'vol_down_price_up': consecutive_vol_down_price_up if consecutive_vol_down_price_up['detected'] else None,
                },
                'scoring_method': 'v4.5_volume_price_pattern'
            }

            return round(score, 2), details

        except Exception as e:
            logger.error(f"量价健康度评分失败: {e}")
            return None, {'available': False, 'status': 'unavailable', 'error': str(e)}

    def _score_liquidity(self, stock_code: str,
                         historical_data: Optional[pd.DataFrame],
                         fundamental_data: Optional[Dict] = None,
                         received_at_cutoff: Optional[str] = None) -> Tuple[float, Dict]:
        """
        流动性评分 (0-100分) - v4.0 新增

        核心理念（游资思维）:
        1. 流动性是交易的基础，低流动性股票无法快速进出
        2. 换手率反映市场活跃度，过低则无人关注
        3. 成交额反映资金承载力，太小的股票不适合大资金操作
        4. 市值适中更容易被资金推动

        评分逻辑:
        - 基准分50分
        - 20日均成交额评估：<3000万扣分，>1亿加分
        - 换手率评估：<1%扣分，2-8%最佳
        - 流通市值评估：50-200亿最佳
        - 成交额波动：稳定性好加分
        """
        try:
            score = 50.0  # 基准分
            signals = []

            avg_amount_20d = 0.0
            avg_turnover_20d = 0.0
            amount_volatility = 0.0
            circulation_market_cap = 0.0

            has_amount_data = False
            has_turnover_data = False
            amount_valid_count = 0
            turnover_valid_count = 0
            bars_as_of = None
            amount_source = None
            turnover_source = None
            turnover_as_of = None
            data_quality_warnings = []
            # 从历史数据计算成交额和换手率
            if historical_data is not None and not historical_data.empty:
                latest_bar = historical_data.iloc[-1]
                for date_key in ('timestamps', 'ts', 'timestamp', 'date', 'trade_date'):
                    if date_key in historical_data.columns and latest_bar.get(date_key) not in (None, ''):
                        bars_as_of = str(latest_bar.get(date_key))
                        break
                if 'amount' in historical_data.columns and len(historical_data) >= 20:
                    amount = pd.to_numeric(historical_data['amount'], errors='coerce').replace([np.inf, -np.inf], np.nan)
                    recent_amount = amount.iloc[-20:]
                    valid_amount = recent_amount.dropna()
                    amount_valid_count = int(len(valid_amount))
                    if len(valid_amount) == 20:
                        # Zero turnover with positive volume indicates an
                        # upstream missing/normalization value, not a real
                        # 20-session amount average.
                        volumes = pd.to_numeric(historical_data.get('volume', pd.Series(dtype=float)), errors='coerce').iloc[-20:]
                        if not (bool((valid_amount == 0).all()) and bool((volumes > 0).any())):
                            avg_amount_20d = float(valid_amount.mean())
                            if avg_amount_20d > 0:
                                amount_volatility = float(valid_amount.std() / avg_amount_20d)
                            has_amount_data = True
                            # The scorer receives a DataFrame, not the full
                            # source contract. Preserve any explicit lineage
                            # attached by the loader; otherwise identify only
                            # the input field and let the caller's market-data
                            # provenance carry the provider/adjustment contract.
                            frame_attrs = getattr(historical_data, 'attrs', {}) or {}
                            market_data_meta = frame_attrs.get('market_data')
                            market_data_meta = market_data_meta if isinstance(market_data_meta, dict) else {}
                            adjustment_contract = market_data_meta.get('adjustment_contract')
                            adjustment_contract = adjustment_contract if isinstance(adjustment_contract, dict) else {}
                            contract_params = adjustment_contract.get('parameters')
                            contract_params = contract_params if isinstance(contract_params, dict) else {}
                            amount_source = str(
                                frame_attrs.get('amount_source')
                                or market_data_meta.get('amount_source')
                                or contract_params.get('amount_source')
                                or frame_attrs.get('source')
                                or 'input_daily_bars'
                            )
                        else:
                            data_quality_warnings.append('近20根日线成交额全为0但存在成交量，按缺失处理')
                    else:
                        data_quality_warnings.append(f'成交额有效日线不足20根（{len(valid_amount)}/20），不显示均值')

                if received_at_cutoff is None and 'turnover_rate' in historical_data.columns and len(historical_data) >= 20:
                    turnover = pd.to_numeric(historical_data['turnover_rate'], errors='coerce').replace([np.inf, -np.inf], np.nan)
                    recent_turnover = turnover.iloc[-20:]
                    valid_turnover = recent_turnover.dropna()
                    turnover_valid_count = int(len(valid_turnover))
                    if len(valid_turnover) == 20 and bool((valid_turnover > 0).any()):
                        avg_turnover_20d = float(valid_turnover.mean())
                        has_turnover_data = True
                        turnover_source = 'historical_df'
                        turnover_as_of = bars_as_of
                    elif len(valid_turnover) == 20:
                        data_quality_warnings.append('近20根日线换手率全为0，按缺失处理')
                    else:
                        data_quality_warnings.append(f'换手率有效日线不足20根（{len(valid_turnover)}/20），不显示均值')

                if not has_turnover_data and len(historical_data) >= 20:
                    # Strictly local PIT join from turnover_rate_history (never triggers network fetch)
                    try:
                        from data_store.market_data_service import get_historical_turnover_rate
                        recent_dates = []
                        for _idx in range(len(historical_data) - 20, len(historical_data)):
                            _row = historical_data.iloc[_idx]
                            _dt_val = None
                            for _dk in ('timestamps', 'ts', 'timestamp', 'date', 'trade_date'):
                                if _dk in historical_data.columns and _row.get(_dk) not in (None, ''):
                                    _dt_val = str(_row.get(_dk))[:10]
                                    break
                            if _dt_val and len(_dt_val) == 10:
                                recent_dates.append(_dt_val)
                        if len(recent_dates) == 20:
                            t_res = get_historical_turnover_rate(
                                stock_code, recent_dates[0], recent_dates[-1],
                                allow_fetch=False, required_dates=recent_dates,
                                **({'received_at_cutoff': received_at_cutoff} if received_at_cutoff else {}),
                            )
                            by_date = t_res.get('by_date') or {}
                            if received_at_cutoff:
                                from data_store.turnover_history_repo import turnover_observation_error
                                from data_store.turnover_history_adapter import CONTRACT_VERSION
                                by_date = {r['trade_date']: r['turnover_rate'] for r in t_res.get('rows', [])
                                           if not turnover_observation_error(r, stock_code, r.get('trade_date'),
                                                                            CONTRACT_VERSION, cutoff=received_at_cutoff)}
                            matched_turns = [
                                float(by_date[d]) for d in recent_dates
                                if d in by_date and _is_finite_number(by_date[d]) and float(by_date[d]) > 0
                            ]
                            turnover_valid_count = int(len(matched_turns))
                            if len(matched_turns) == 20:
                                avg_turnover_20d = float(sum(matched_turns) / 20.0)
                                has_turnover_data = True
                                turnover_source = t_res.get('source') or 'turnover_rate_history'
                                turnover_as_of = t_res.get('as_of') or recent_dates[-1]
                            elif matched_turns:
                                data_quality_warnings.append(
                                    f'本地历史换手率有效日线不足20根（{len(matched_turns)}/20），按缺失处理'
                                )
                    except Exception as _turn_err:
                        logger.debug('读取本地历史换手率失败 %s: %s', stock_code, _turn_err)

            # 从基本面数据获取流通市值
            if fundamental_data:
                # 兼容嵌套结构
                if 'financial_indicators' in fundamental_data:
                    indicators = fundamental_data.get('financial_indicators', {})
                    circ_cap = indicators.get('circulation_market_cap')
                else:
                    circ_cap = fundamental_data.get('circulation_market_cap')
                    
                if isinstance(circ_cap, (int, float)):
                    circulation_market_cap = float(circ_cap)

            # ========== 1. 成交额评分 ==========
            # 单位转换：根据数值大小判断单位
            amount_wan = avg_amount_20d
            if avg_amount_20d > 1e8:  # 可能是元
                amount_wan = avg_amount_20d / 1e4
            elif avg_amount_20d > 1e6:  # 可能是元（但较小）
                amount_wan = avg_amount_20d / 1e4
            # 如果已经是万元级别则不转换

            if has_amount_data and amount_wan < 1000:
                score -= 25  # 成交额极低，流动性极差
                signals.append('🚨 成交额极低(<1000万)')
            elif has_amount_data and amount_wan < 3000:
                score -= 15  # 成交额偏低
                signals.append('⚠️ 成交额偏低(<3000万)')
            elif has_amount_data and amount_wan < 5000:
                score -= 5   # 成交额一般
            elif has_amount_data and amount_wan >= 10000:
                score += 20  # 成交额充足（>1亿）
                signals.append('成交额充足(>1亿)')
            elif has_amount_data and amount_wan >= 5000:
                score += 10  # 成交额良好

            # ========== 2. 换手率评分 ==========
            if has_turnover_data and avg_turnover_20d > 0:
                if avg_turnover_20d < 0.5:
                    score -= 15  # 换手率极低，无人关注
                    signals.append('⚠️ 换手率极低(<0.5%)')
                elif avg_turnover_20d < 1.0:
                    score -= 8   # 换手率偏低
                elif 2.0 <= avg_turnover_20d <= 8.0:
                    score += 15  # 最佳换手率区间
                    signals.append('换手率活跃(2-8%)')
                elif avg_turnover_20d > 15:
                    score -= 5   # 换手率过高，可能过度投机
                    signals.append('换手率过��(>15%)')
                elif avg_turnover_20d > 8.0:
                    score += 5   # 换手率偏高但可接受

            # ========== 3. 流通市值评分 (-10 ~ +15) ==========
            # v5.4: 用户要求放开大市值限制，移除>500亿和>1000亿的惩罚
            if circulation_market_cap > 0:
                if circulation_market_cap < 20:
                    score -= 10  # 市值太小，容易被操纵
                    signals.append('⚠️ 流通市值偏小(<20亿)')
                elif circulation_market_cap < 50:
                    score += 5   # 小市值，弹性好
                elif 50 <= circulation_market_cap <= 200:
                    score += 15  # 最佳市值区间
                    signals.append('市值适中(50-200亿)')
                elif circulation_market_cap <= 500:
                    score += 5   # 中等市值
                else:
                    pass  # v5.4: 大市值不再扣分，保持中性

            # ========== 4. 成交额稳定性评分 (-5 ~ +10) ==========
            if amount_volatility > 0:
                if amount_volatility < 0.3:
                    score += 10  # 成交额非常稳定
                    signals.append('成交额稳定')
                elif amount_volatility < 0.5:
                    score += 5   # 成交额较稳定
                elif amount_volatility > 1.0:
                    score -= 5   # 成交额波动大
                    signals.append('成交额波动大')

            # 确保分数在0-100范围内
            score = max(0, min(100, score))

            # 流动性等级判定
            liquidity_level = '一般'
            if score >= 75:
                liquidity_level = '优秀'
            elif score >= 60:
                liquidity_level = '良好'
            elif score >= 45:
                liquidity_level = '一般'
            elif score >= 30:
                liquidity_level = '较差'
            else:
                liquidity_level = '极差'

            if not has_amount_data or not has_turnover_data:
                details = {
                    'error': '成交额与换手率两项未同时核验，流动性总分不可用',
                    'data_status': 'partial' if has_amount_data or has_turnover_data else 'unavailable',
                    # Keep independently verified components visible even
                    # when the composite liquidity score must fail closed.
                    # The short-term amount floor consumes the amount field;
                    # it must not be hidden just because turnover history is
                    # incomplete. Missing components remain None.
                    'avg_amount_20d_wan': round(amount_wan, 2) if has_amount_data else None,
                    'avg_turnover_20d': round(avg_turnover_20d, 2) if has_turnover_data else None,
                    'amount_volatility': round(amount_volatility, 3) if has_amount_data else None,
                    'circulation_market_cap': round(circulation_market_cap, 2) if circulation_market_cap > 0 else None,
                    'amount_source': amount_source,
                    'turnover_source': turnover_source,
                    'data_sources': {
                        key: value for key, value in (
                            ('amount', amount_source), ('turnover_rate', turnover_source)
                        ) if value
                    },
                    'data_source': ' / '.join(dict.fromkeys(
                        value for value in (amount_source, turnover_source) if value
                    )) or None,
                    'data_as_of': bars_as_of,
                    'amount_data_as_of': bars_as_of if has_amount_data else None,
                    'turnover_data_as_of': turnover_as_of,
                    'data_quality_warnings': data_quality_warnings,
                    'missing_inputs': [name for name, present in (
                        ('20日成交额', has_amount_data), ('20日换手率', has_turnover_data)
                    ) if not present],
                    'amount_evidence_status': 'verified' if has_amount_data else 'missing',
                    'turnover_evidence_status': 'verified' if has_turnover_data else 'missing',
                    'amount_observation_count': amount_valid_count,
                    'turnover_observation_count': turnover_valid_count,
                    'required_observation_count': 20,
                }
                return None, details
            else:
                details = {
                    'data_status': 'available' if has_amount_data and has_turnover_data else 'partial',
                    'avg_amount_20d_wan': round(amount_wan, 2) if has_amount_data else None,
                    'avg_turnover_20d': round(avg_turnover_20d, 2) if has_turnover_data else None,
                    'amount_volatility': round(amount_volatility, 3),
                    'circulation_market_cap': round(circulation_market_cap, 2) if circulation_market_cap > 0 else None,
                    'amount_source': amount_source,
                    'turnover_source': turnover_source,
                    'data_sources': {
                        key: value for key, value in (
                            ('amount', amount_source), ('turnover_rate', turnover_source)
                        ) if value
                    },
                    'data_source': ' / '.join(dict.fromkeys(
                        value for value in (amount_source, turnover_source) if value
                    )) or None,
                    'data_as_of': bars_as_of,
                    'amount_data_as_of': bars_as_of if has_amount_data else None,
                    'turnover_data_as_of': turnover_as_of,
                    'data_quality_warnings': data_quality_warnings,
                    'amount_evidence_status': 'verified' if has_amount_data else 'missing',
                    'turnover_evidence_status': 'verified' if has_turnover_data else 'missing',
                    'amount_observation_count': amount_valid_count,
                    'turnover_observation_count': turnover_valid_count,
                    'required_observation_count': 20,
                    'missing_inputs': [name for name, present in (
                        ('20日成交额', has_amount_data), ('20日换手率', has_turnover_data)
                    ) if not present],
                    'circulation_market_cap_semantics': '交易规模/价格敏感性背景；不是方向信号',
                    'market_cap_rule_status': 'research_only_heuristic',
                    'scoring_caveat': '当前流通市值阈值仍含旧启发式加减分，未验证为稳定规律；不得单独解释为看涨。',
                    'liquidity_level': liquidity_level,
                    'signals': signals,
                    'scoring_method': 'v4.0_liquidity'
                }

            return round(score, 2), details

        except Exception as e:
            logger.error(f"流动性评分失败: {e}")
            return None, {'available': False, 'status': 'unavailable', 'error': str(e)}

    def _check_exclusion_rules(self, result: Dict,
                               historical_data: Optional[pd.DataFrame],
                               low_pos_bonus: float = 0.0) -> list:
        """
        一票否决检查 - v4.0 强化风控版

        核心理念：宁可错过，不可套牢！

        触发任一条件则标记为严重风险，实施一票否决（大幅扣分）:
        - 60日涨幅超80%：主力大概率已出货
        - 20日涨幅超50%：短期涨幅过大，接盘风险
        - 距离年内高点<5%：追高风险极大
        - 连涨超7天：连续逼空，回调风险
        - 20日均成交额<3000万：流动性风险
        - 利润同比下滑超70%：业绩暴雷
        - RSI极度超买(>90)：技术超买
        - 连续跌停：重大风险信号
        """
        exclusion_flags = []

        try:
            # ========== 1. 涨幅风险检查（最核心）==========
            momentum_details = result.get('details', {}).get('momentum', {})

            change_5d = momentum_details.get('change_5d')
            change_20d = momentum_details.get('change_20d')
            change_60d = momentum_details.get('change_60d')
            position_pct = momentum_details.get('position_pct')
            distance_from_high = momentum_details.get('distance_from_high')
            consecutive_up = momentum_details.get('consecutive_up_days')

            # 60日涨幅超80% - 一票否决
            if _is_finite_number(change_60d) and change_60d > self.EXCLUSION_RULES['max_change_60d']:
                exclusion_flags.append(f'🚨 60日涨幅{change_60d:.1f}%，超过{self.EXCLUSION_RULES["max_change_60d"]}%阈值')

            # 20日涨幅超50% - 一票否决
            if _is_finite_number(change_20d) and change_20d > self.EXCLUSION_RULES['max_change_20d']:
                exclusion_flags.append(f'🚨 20日涨幅{change_20d:.1f}%，超过{self.EXCLUSION_RULES["max_change_20d"]}%阈值')

            # 距离年内高点<5% - 一票否决
            if _is_finite_number(distance_from_high) and distance_from_high < self.EXCLUSION_RULES['max_distance_from_high']:
                exclusion_flags.append(f'🚨 距年内高点仅{distance_from_high:.1f}%，追高风险')

            # 连涨超7天 - 一票否决
            if _is_finite_number(consecutive_up) and consecutive_up >= self.EXCLUSION_RULES['max_consecutive_up']:
                exclusion_flags.append(f'🚨 连涨{consecutive_up}天，回调风险极大')

            # ========== 2. RSI超买检查 ==========
            tech_details = result.get('details', {}).get('technical', {})
            rsi = tech_details.get('RSI')

            # 计算当前价格在近一年区间的位置（用于底部豁免）
            is_low_position = _is_finite_number(position_pct) and position_pct < 0.30

            # 如果不是底部启动，RSI>90触发一票否决
            rsi_threshold = 90
            if low_pos_bonus > 0 or is_low_position:
                rsi_threshold = 98  # 底部启动时放宽RSI限制

            if rsi is not None and rsi > rsi_threshold:
                exclusion_flags.append(f'🚨 RSI极度超买({rsi:.1f})')

            # ========== 3. 流动性风险检查（v4.1增强）==========
            # 优先使用已计算的流动性评分数据
            liquidity_details = result.get('details', {}).get('liquidity', {})

            if liquidity_details and 'error' not in liquidity_details:
                # 使用已计算的流动性数据
                avg_amount_wan = liquidity_details.get('avg_amount_20d_wan', 0)
                avg_turnover = liquidity_details.get('avg_turnover_20d', 0)

                # 成交额检查 (已移除)
                # if avg_amount_wan < self.EXCLUSION_RULES.get('min_avg_amount_20d', 0):
                #     exclusion_flags.append(f'⚠️ 20日均成交额{avg_amount_wan:.0f}万，流动性不足')

                # v4.1新增：换手率检查 (已移除)
                # if avg_turnover < self.EXCLUSION_RULES.get('min_turnover_rate', 0):
                #     exclusion_flags.append(f'⚠️ 20日均换手率{avg_turnover:.2f}%，交易不活跃')

            elif historical_data is not None and not historical_data.empty and 'amount' in historical_data.columns:
                # 降级：从历史数据计算
                try:
                    amount = historical_data['amount']
                    if len(amount) >= 20:
                        avg_amount_20d = float(amount.iloc[-20:].mean())
                        # 判断单位
                        if avg_amount_20d > 1e8:
                            avg_amount_wan = avg_amount_20d / 1e4
                        else:
                            avg_amount_wan = avg_amount_20d

                        # if avg_amount_wan < self.EXCLUSION_RULES.get('min_avg_amount_20d', 0):
                        #     exclusion_flags.append(f'⚠️ 20日均成交额{avg_amount_wan:.0f}万，流动性不足')
                except Exception as _exc:
                    logger.warning("opportunity_scorer.py:3883 non-fatal exception: %s", _exc)
            # ========== 4. 基本面风险检查 ==========
            fund_details = result.get('details', {}).get('fundamental', {})
            profit_yoy = fund_details.get('net_profit_yoy')
            if profit_yoy is not None and isinstance(profit_yoy, (int, float)):
                if profit_yoy < self.EXCLUSION_RULES['min_profit_yoy']:
                    exclusion_flags.append(f'🚨 利润同比下滑{abs(profit_yoy):.1f}%，业绩暴雷')

            # ========== 5. 连续跌停检查 ==========
            if historical_data is not None and not historical_data.empty:
                close = historical_data['close']
                if len(close) >= 4:
                    limit_down_count = 0
                    for i in range(1, 4):
                        change = (float(close.iloc[-i]) / float(close.iloc[-i-1]) - 1) * 100
                        if change < -9.5:  # 接近跌停
                            limit_down_count += 1

                    if limit_down_count >= 2:
                        exclusion_flags.append(f'🚨 近期连续跌停({limit_down_count}次)，重大风险')

            # ========== 6. 量价背离检查 ==========
            vol_details = result.get('details', {}).get('volume_health', {})
            same_dir_rate = vol_details.get('same_direction_rate')
            if _is_finite_number(same_dir_rate) and same_dir_rate < 0.2:
                exclusion_flags.append('⚠️ 量价严重背离，可能是假突破')

            # ========== 7. MACD顶背离检查 ==========
            macd_status = tech_details.get('MACD')
            if macd_status == '死叉' and change_20d > 20:
                exclusion_flags.append('⚠️ 疑似MACD顶背离（价格涨但MACD死叉）')

        except Exception as e:
            logger.error(f"一票否决检查失败: {e}")

        return exclusion_flags

    def _score_investor_sentiment(
        self, stock_code: str, momentum_details: Dict = None, *, review_day=None,
    ) -> Tuple[float, Dict]:
        """
        情绪代理启发式评分 (0-100分) - 研究用旧规则（动态反转映射）

        该分数来自市场/板块、订单规模资金流与龙虎榜等代理输入；当前调用排除
        个股股吧评论。它不识别散户、机构或账户成本，规则尚未通过独立验证。

        v4.1改进：
        - 底部区域：悲观情绪是买入机会
        - 中部区域：中性情绪最佳
        - 高位区域��过度乐观才需警惕
        - 主升浪：高情绪是正常的，不过度惩罚
        """
        try:
            analyzer = InvestorSentimentAnalyzer(stock_code)
            sentiment_data = analyzer.get_comprehensive_sentiment(
                verbose=False, include_guba=False, review_day=review_day,
                include_dragon_tiger=False,
            )

            if sentiment_data:
                raw_score = sentiment_data.get('comprehensive_score')
                sentiment_label = sentiment_data.get('comprehensive_sentiment')
                proxy = sentiment_data.get('sentiment_proxy') or {}
                proxy_status = proxy.get('data_status', 'unavailable')
                has_observed_proxy = (
                    proxy_status == 'available'
                    or (proxy_status == 'partial' and bool(proxy.get('score_base_basis')))
                )
                if not has_observed_proxy or not _is_finite_number(raw_score):
                    return None, {'available': False, 'status': 'unavailable',
                                  'error': proxy.get('error') or '无通过核验的情绪代理输入',
                                  'sentiment_proxy': proxy, 'display_score': None,
                                  'contrarian_score': None, 'contrarian_signal': '数据不足'}

                # 获取位置信息（从momentum_details或默认��）
                position_pct = (momentum_details or {}).get('position_pct')
                change_20d = (momentum_details or {}).get('change_20d')
                if momentum_details:
                    position_pct = (momentum_details or {}).get('position_pct')
                    change_20d = (momentum_details or {}).get('change_20d')

                if not _is_finite_number(position_pct) or not _is_finite_number(change_20d):
                    return None, {'available': False, 'status': 'unavailable',
                                  'error': '缺少价格位置或20日变化，无法执行反指标评分',
                                  'sentiment_proxy': proxy, 'display_score': None,
                                  'contrarian_score': None, 'contrarian_signal': '数据不足'}

                # 判断趋势阶段
                is_bottom = position_pct < 0.30
                is_middle = 0.30 <= position_pct <= 0.65
                is_high = position_pct > 0.65
                is_uptrend = change_20d > 10  # 近20日涨幅>10%视为上升趋势

                # ========== v4.1 动态反指标转换 ==========
                if is_bottom:
                    # 底部区域：悲观情绪是强机会，乐观情绪可能是诱多
                    if raw_score <= 25:
                        score = 90
                        contrarian_signal = '底部极度悲观（强买入机会）'
                    elif raw_score <= 35:
                        score = 80
                        contrarian_signal = '底部悲观情绪（买入机会）'
                    elif raw_score <= 45:
                        score = 70
                        contrarian_signal = '底部中性偏悲观'
                    elif raw_score <= 60:
                        score = 60
                        contrarian_signal = '底部中性'
                    elif raw_score <= 75:
                        score = 45
                        contrarian_signal = '底部偏乐观（可能诱多）'
                    else:
                        score = 35
                        contrarian_signal = '底部过度乐观（警惕诱多）'

                elif is_middle:
                    # 中部区域：中性情绪最佳，极端情绪都需注意
                    if 40 <= raw_score <= 60:
                        score = 70
                        contrarian_signal = '中性情绪（最佳状态）'
                    elif 30 <= raw_score < 40:
                        score = 65
                        contrarian_signal = '轻微悲观（可能有机会）'
                    elif 60 < raw_score <= 70:
                        score = 55
                        contrarian_signal = '轻微乐观'
                    elif raw_score < 30:
                        score = 75
                        contrarian_signal = '悲观情绪（机会）'
                    elif 70 < raw_score <= 80:
                        score = 45
                        contrarian_signal = '过度乐观（谨慎）'
                    else:
                        score = 35
                        contrarian_signal = '极度乐观（警惕）'

                else:  # is_high
                    # 高位区域：情绪判断最关键
                    if is_uptrend:
                        # 主升浪中，高情绪正常，不过度惩罚
                        if raw_score >= 85:
                            score = 40
                            contrarian_signal = '主升浪极度乐观（注意）'
                        elif raw_score >= 75:
                            score = 50
                            contrarian_signal = '主升浪高情绪（正常）'
                        elif raw_score >= 60:
                            score = 55
                            contrarian_signal = '主升浪情绪稳定'
                        elif raw_score >= 45:
                            score = 60
                            contrarian_signal = '主升浪情绪分歧'
                        else:
                            score = 45
                            contrarian_signal = '主升浪悲观（可能见顶）'
                    else:
                        # 高位但无上升趋势，严格反指标
                        if raw_score >= 85:
                            score = 20
                            contrarian_signal = '高位极度乐观（强烈警惕）'
                        elif raw_score >= 75:
                            score = 30
                            contrarian_signal = '高位过度乐观（警惕）'
                        elif raw_score >= 60:
                            score = 45
                            contrarian_signal = '高位偏乐观'
                        elif raw_score >= 45:
                            score = 55
                            contrarian_signal = '高位中性'
                        else:
                            score = 60
                            contrarian_signal = '高位悲观（可能调整）'

                details = {
                    'raw_sentiment_score': raw_score,
                    'raw_sentiment_label': sentiment_label,
                    'contrarian_score': score,
                    'contrarian_signal': contrarian_signal,
                    'position_pct': position_pct,
                    'change_20d': change_20d,
                    'trend_stage': '底部' if is_bottom else ('中部' if is_middle else '高位'),
                    'is_uptrend': is_uptrend,
                    'guba_sentiment': sentiment_data.get('guba_sentiment', {}),
                    'overall_market': sentiment_data.get('overall_market_sentiment', {}),
                    'capital_flow': sentiment_data.get('capital_flow', {}),
                    'dragon_tiger': sentiment_data.get('dragon_tiger', {}),
                    'bonus_reasons': sentiment_data.get('bonus_reasons', []),
                    'sentiment_proxy': proxy,
                    'data_status': proxy_status,
                    'data_as_of': (
                        str((sentiment_data.get('capital_flow') or {}).get('date') or '')[:10]
                        or str(((proxy.get('components') or {}).get('sector_state') or {}).get('as_of') or '')[:10]
                        or None
                    ),
                    'available': True,
                    'display_score': score,
                    'score_type': 'heuristic_proxy_score_not_probability',
                    'score_validation_status': 'research_only',
                    'measure_semantics': '市场/板块状态、订单规模资金流与龙虎榜是不同代理；不代表散户净买入、真实持仓或套牢成本。',
                    'scoring_method': 'v4.1_dynamic_contrarian_research_only'
                }
                return float(score), details
            return None, {'available': False, 'status': 'unavailable', 'error': '无情绪数据'}
        except Exception as e:
            logger.error(f"股民情绪评分失败: {e}")
            return None, {'available': False, 'status': 'unavailable', 'error': str(e)}

    def _score_sector_sentiment(self, stock_code: str, *, as_of: Optional[str] = None,
                                local_only: bool = False) -> Tuple[float, Dict]:
        """
        板块情绪评分 (0-100分)

        评分维度:
        - 板块涨跌幅
        - 板块换手率
        - 板块龙头表现
        """
        try:
            from datetime import datetime, timedelta
            from zoneinfo import ZoneInfo
            now_sh = datetime.now(ZoneInfo('Asia/Shanghai'))
            latest_completed_date = now_sh.date()
            try:
                from data_store.official_calendar import calendar_rows
                cal_start = (now_sh.date() - timedelta(days=20)).isoformat()
                cal_end = now_sh.date().isoformat()
                cal_rows, _ = calendar_rows(cal_start, cal_end)
                open_dates = [
                    datetime.strptime(day, '%Y%m%d').date()
                    for day, is_open in cal_rows if is_open == 1
                ]
                if open_dates:
                    if open_dates[-1] == now_sh.date() and (now_sh.hour, now_sh.minute) < (15, 5):
                        open_dates = open_dates[:-1]
                    if open_dates:
                        latest_completed_date = open_dates[-1]
            except Exception as _exc:
                logger.warning("opportunity_scorer.py:4115 non-fatal exception: %s", _exc)
            requested_cutoff_date = latest_completed_date
            is_historical_anchor = False
            if as_of:
                try:
                    parsed_anchor = pd.to_datetime(as_of, errors='raise')
                    if not pd.isna(parsed_anchor):
                        requested_cutoff_date = parsed_anchor.date()
                        is_historical_anchor = requested_cutoff_date < latest_completed_date
                except (TypeError, ValueError, OverflowError):
                    pass

            def has_source_clock(value):
                try:
                    parsed = pd.to_datetime(value, errors='raise')
                    return not pd.isna(parsed) and parsed.date() <= requested_cutoff_date
                except (TypeError, ValueError, OverflowError):
                    return False

            # Prefer the locally stored, same-anchor QFQ aggregate when its
            # flow, mapping and constituent-bar lineage passed ingestion checks.
            try:
                from analysis.sector_series import verified_sector_sentiment_for_stock

                local_sector = verified_sector_sentiment_for_stock(stock_code, as_of=as_of or '')
                local_score = local_sector.get('sentiment_score') if isinstance(local_sector, dict) else None
                local_source = local_sector.get('data_source') if isinstance(local_sector, dict) else None
                local_as_of = (
                    (local_sector.get('data_as_of') or local_sector.get('as_of'))
                    if isinstance(local_sector, dict) else None
                )
                if (isinstance(local_sector, dict) and local_sector.get('available') is True
                        and isinstance(local_score, (int, float)) and not isinstance(local_score, bool)
                        and np.isfinite(float(local_score)) and 0 <= float(local_score) <= 100
                        and isinstance(local_source, str) and local_source.strip()
                        and isinstance(local_as_of, str) and local_as_of.strip()
                        and has_source_clock(local_as_of)):
                    return float(local_score), local_sector
            except Exception as exc:  # noqa: BLE001 - preserve the existing provider fallback
                logger.debug("本地可追溯行业指标不可用 %s: %s", stock_code, exc)

            if is_historical_anchor or local_only:
                return None, {
                    'available': False,
                    'status': 'unavailable',
                    'error': f'历史锚点 {requested_cutoff_date.isoformat()} 缺少对应时点本地行业快照，禁止回退实时板块数据',
                    'data_scope': 'sector',
                }

            analyzer = InvestorSentimentAnalyzer(stock_code)
            sector = analyzer.get_sector_info_and_sentiment()

            if sector:
                sector_sentiment = sector.get('sector_sentiment', {}) or {}
                raw_score = sector_sentiment.get('sentiment_score')
                try:
                    score = float(raw_score)
                    score_valid = bool(np.isfinite(score) and 0.0 <= score <= 100.0)
                except (TypeError, ValueError):
                    score = None
                    score_valid = False
                source_valid = (
                    sector_sentiment.get('available') is True
                    and sector_sentiment.get('data_scope') != 'market'
                    and isinstance(sector_sentiment.get('data_source'), str)
                    and sector_sentiment.get('data_source').strip().casefold() not in (
                        '', 'default', 'none', 'market_average', 'tushare_moneyflow_mkt_dc')
                    and isinstance(sector_sentiment.get('data_as_of') or sector_sentiment.get('as_of'), str)
                    and has_source_clock(sector_sentiment.get('data_as_of') or sector_sentiment.get('as_of'))
                    and sector.get('sector_name') not in (None, '', '未知')
                )
                available = score_valid and source_valid
                details = {
                    'sector_name': sector.get('sector_name', '未知'),
                    'available': available,
                    'status': 'available' if available else 'unavailable',
                    'error': None if available else '板块情绪数据缺失、无效或来源未通过核验',
                    'data_scope': sector_sentiment.get('data_scope', 'sector'),
                    'sentiment_score': score if available else None,
                    'overall': sector_sentiment.get('overall') if available else None,
                    'change_pct': sector_sentiment.get('change_pct'),
                    'turnover_rate': sector_sentiment.get('turnover_rate'),
                    'leader_stock': sector_sentiment.get('leader_stock'),
                    'data_source': sector_sentiment.get('data_source', ''),
                    'data_as_of': sector_sentiment.get('data_as_of') or sector_sentiment.get('as_of'),
                }
                return (score if available else None), details
            return None, {'available': False, 'status': 'unavailable', 'error': '无板块数据'}
        except Exception as e:
            logger.error(f"板块情绪评分失败: {e}")
            return None, {'available': False, 'status': 'unavailable', 'error': str(e)}

    def _score_fundamental(self, stock_code: str, external_data: Optional[Dict] = None) -> Tuple[float, Dict]:
        """
        基本面评分 (0-100分)

        评分维度:
        - PE/PB估值水平
        - 营收增长率
        - 净利润增长率
        - 现金流状况
        """
        try:
            if external_data is not None and not external_data:
                return None, {'available': False, 'status': 'unavailable', 'error': '本批次基本面预采集未取得数据'}
            if external_data:
                # 检查是否为嵌套结构 (get_comprehensive_data返回的格式)
                if 'financial_indicators' in external_data:
                    indicators = external_data.get('financial_indicators') or {}
                    reports = external_data.get('financial_reports') or {}
                else:
                    # 使用外部传入的数据（快速模式/扁平结构）
                    indicators = {
                        'pe_ratio': external_data.get('pe_ratio', 'N/A'),
                        'pb_ratio': external_data.get('pb_ratio', 'N/A'),
                        'total_market_cap': external_data.get('total_market_cap', 'N/A'),
                        'circulation_market_cap': external_data.get('circulation_market_cap', 'N/A'),
                    }
                    reports = {
                        'revenue_yoy': external_data.get('revenue_yoy', 'N/A'),
                        'net_profit_yoy': external_data.get('net_profit_yoy', 'N/A'),
                    }
            else:
                # 传统模式：单独采集
                collector = FundamentalDataCollector(stock_code)
                fundamental_data = collector.get_comprehensive_data()

                if not fundamental_data:
                    return None, {'available': False, 'status': 'unavailable', 'error': '无基本面数据'}

                indicators = fundamental_data.get('financial_indicators', {})
                reports = fundamental_data.get('financial_reports', {})

            score = 50.0
            market_cap_yi = 0.0
            signals = []

            pe = indicators.get('pe_ratio')
            # Negative PE means the company is loss-making, not "cheap".
            # Some providers return a negative number while others return text
            # such as "亏损(-12.3)"; apply the loss penalty once either way.
            is_loss = ((isinstance(pe, str) and '亏损' in pe)
                       or (isinstance(pe, (int, float)) and pe < 0))
            if isinstance(pe, (int, float)):
                if pe < 0:
                    score -= 20
                    signals.append('⚠️ 负市盈率/业绩亏损，不按低估加分')
                elif 0 < pe < 20:
                    score += 20
                elif 20 <= pe <= 40:
                    score += 10
                elif pe > 50:
                    score -= 20
            elif is_loss:
                score -= 20
                signals.append('⚠️ 负市盈率/业绩亏损，不按低估加分')

            # 小市值加分 (新增)
            # 逻辑：市值越小越容易被资金推动
            # external_data 为扁平结构时(total_market_cap 来自 HotStocksFetcher)，单位已是“亿元”
            # 否则默认为“元”，转换为“亿元”
            total_mv = indicators.get('total_market_cap')
            if isinstance(total_mv, (int, float)) and total_mv > 0:
                if external_data is not None and 'financial_indicators' not in external_data:
                    mv_yi = float(total_mv)
                else:
                    mv_yi = total_mv / 100000000.0

                market_cap_yi = round(mv_yi, 2)

                # 亏损罚分已在 PE 处理处计入；市值奖励只对非亏损公司生效。
                if not is_loss:
                    if mv_yi < 50:    # 50亿以下，核心加分区间
                        score += 5    # 降低加分 (原15分)
                    elif mv_yi < 100:  # 50-100亿，次级加分
                        score += 2    # 降低加分 (原5分)
                    elif mv_yi > 2000: # 2万亿以上，超级巨头，游资回避
                        score -= 40
                    elif mv_yi > 1000: # 千亿大盘，大幅减分
                        score -= 25
                    elif mv_yi > 500: # 500亿以上，减分
                        score -= 10
                    elif mv_yi > 200: # 200亿以上，微量减分
                        score -= 5

            revenue_yoy = reports.get('revenue_yoy')
            if isinstance(revenue_yoy, (int, float)):
                if revenue_yoy > 20:
                    score += 15
                elif revenue_yoy > 0:
                    score += 8
                else:
                    score -= 15

            profit_yoy = reports.get('net_profit_yoy')
            if isinstance(profit_yoy, (int, float)):
                if profit_yoy > 20:
                    score += 15
                elif profit_yoy > 0:
                    score += 8
                else:
                    score -= 15

            scored_inputs = []
            if _is_finite_number(pe) or (isinstance(pe, str) and '亏损' in pe): scored_inputs.append('pe_ratio')
            if _is_finite_number(total_mv) and total_mv > 0: scored_inputs.append('total_market_cap')
            if _is_finite_number(revenue_yoy): scored_inputs.append('revenue_yoy')
            if _is_finite_number(profit_yoy): scored_inputs.append('net_profit_yoy')
            if not scored_inputs:
                return None, {'available': False, 'status': 'unavailable',
                              'error': '基本面无可评分的真实估值/财务输入',
                              'pe_ratio': pe, 'total_market_cap': total_mv,
                              'revenue_yoy': revenue_yoy, 'net_profit_yoy': profit_yoy,
                              'scored_inputs': []}
            financial_quality = assess_financial_quality(reports)
            signals.extend(financial_quality.get('signals', []))

            score = max(0, min(100, score))

            details = {
                'available': True, 'status': 'available', 'scored_inputs': scored_inputs,
                'pe_ratio': pe,
                'pb_ratio': indicators.get('pb_ratio'),
                'revenue_yoy': revenue_yoy,
                'net_profit_yoy': profit_yoy,
                'total_market_cap': indicators.get('total_market_cap'),
                'market_cap_yi': market_cap_yi,
                'signals': signals,
                'financial_quality': financial_quality,
                'financial_reports': reports,
                    'pe_basis': indicators.get('pe_basis', 'unknown'),
                    'pe_data_source': indicators.get('pe_data_source') or indicators.get('data_source'),
                    'pe_data_as_of': indicators.get('pe_data_as_of') or indicators.get('data_as_of'),
                    'pe_forward': indicators.get('pe_forward'),
                    'valuation_rule_status': 'legacy_heuristic_research_only',
                    'valuation_rule_caveat': '旧PE分段仍是启发式规则，需确认TTM/预期口径、盈利周期和行业可比性；没有通过独立校准，不表示便宜或昂贵。',
                    'market_cap_rule_status': 'research_only_heuristic',
                    'market_cap_caveat': '现有小市值加减分属于旧启发式规则，未证明为稳定规律；市值仅作规模/交易敏感性背景，不是独立看涨信号。',
            }

            return round(score, 2), details
        except Exception as e:
            logger.error(f"基本面评分失败: {e}")
            return None, {'available': False, 'status': 'unavailable', 'error': str(e)}

    def _score_events(
        self, stock_code: str, global_hot_news: Optional[list] = None,
        news_data: Optional[Dict] = None, *, review_day: Optional[str] = None,
        received_at_cutoff: Optional[str] = None,
    ) -> Tuple[float, Dict]:
        """
        消息面评分 (0-100分)

        评分维度:
        - 利好事件数量和影响力
        - 利空事件数量和影响力
        - 综合事件评级
        """
        try:
            # Historical/review scoring must use a receipt-time version snapshot.
            # A date-only publication filter cannot prevent later body/proof
            # enrichment from leaking into an earlier review.
            canonical_snapshot = None
            pit_snapshot_required = bool(review_day or received_at_cutoff)
            pit_snapshot_error = None
            try:
                from datetime import date, datetime, timezone
                from urllib.parse import urlsplit
                from data_store import stock_related_news_repo

                if review_day:
                    cutoff = datetime.strptime(str(review_day)[:10], '%Y-%m-%d').date()
                elif received_at_cutoff:
                    from zoneinfo import ZoneInfo
                    cutoff_instant = datetime.fromisoformat(
                        str(received_at_cutoff).replace('Z', '+00:00')
                    )
                    if cutoff_instant.tzinfo is None or cutoff_instant.utcoffset() is None:
                        raise ValueError('news receipt cutoff must be timezone-aware')
                    cutoff = cutoff_instant.astimezone(ZoneInfo('Asia/Shanghai')).date()
                else:
                    cutoff = datetime.now().date()
                canonical = {
                    'announcements': [], 'news': [], 'research_reports': [],
                    'hot_topics': [], 'as_of': cutoff.isoformat(),
                    'source_adapter': 'public_news',
                }
                if pit_snapshot_required and not received_at_cutoff:
                    pit_snapshot_error = '缺少新闻版本接收截止时间'
                    stored = {'items': []}
                elif pit_snapshot_required:
                    stored = stock_related_news_repo.latest_for_code(
                        str(stock_code), received_at_cutoff=received_at_cutoff
                    ) or {}
                    canonical['receipt_cutoff_at'] = received_at_cutoff
                    canonical['pit_status'] = stored.get('pit_status')
                else:
                    stored = stock_related_news_repo.latest_for_code(str(stock_code)) or {}
                pit_exclusions = {
                    'same_day_publication_time_unknown': 0,
                    'published_after_freeze': 0,
                    'published_after_receipt': 0,
                    'publication_time_unreported': 0,
                    'sentiment_unverified': 0,
                }
                cutoff_instant = None
                if pit_snapshot_required and received_at_cutoff:
                    cutoff_instant = datetime.fromisoformat(
                        str(received_at_cutoff or '').replace('Z', '+00:00')
                    )
                    if cutoff_instant.tzinfo is None or cutoff_instant.utcoffset() is None:
                        raise ValueError('news receipt cutoff must be timezone-aware')
                    cutoff_instant = cutoff_instant.astimezone(timezone.utc)
                def _known_publication_instant(*values):
                    for value in values:
                        raw = str(value or '').strip()
                        if not raw:
                            continue
                        try:
                            parsed = datetime.fromisoformat(raw.replace('Z', '+00:00'))
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if parsed.tzinfo is None or parsed.utcoffset() is None:
                            continue
                        return parsed.astimezone(timezone.utc)
                    return None
                for row in stored.get('items') or []:
                    if not isinstance(row, dict) or str(row.get('code') or '') != str(stock_code):
                        continue
                    if str(row.get('tier') or '') != 'direct':
                        continue
                    title = str(row.get('title') or '').strip()
                    source = str(row.get('source') or '').strip()
                    url = str(row.get('url') or '').strip()
                    if not title or not source or urlsplit(url).scheme not in {'http', 'https'}:
                        continue
                    try:
                        published = date.fromisoformat(str(row.get('published_at') or '')[:10])
                    except ValueError:
                        continue
                    if published > cutoff:
                        continue
                    try:
                        meta = json.loads(row.get('source_metadata_json') or '{}')
                    except (TypeError, ValueError):
                        meta = {}
                    source_meta = meta.get('metadata') if isinstance(meta.get('metadata'), dict) else {}
                    publication_status = str(
                        meta.get('published_at_status') or 'missing'
                    ).strip().lower()
                    if pit_snapshot_required and publication_status != 'reported':
                        pit_exclusions['publication_time_unreported'] += 1
                        continue
                    raw_publication_time = source_meta.get('raw_publication_time')
                    publication_instant = _known_publication_instant(
                        raw_publication_time, row.get('published_at')
                    )
                    publication_available_at = _known_publication_instant(row.get('available_at'))
                    if pit_snapshot_required and published == cutoff:
                        if publication_instant is None:
                            pit_exclusions['same_day_publication_time_unknown'] += 1
                            continue
                        if publication_instant > cutoff_instant:
                            pit_exclusions['published_after_freeze'] += 1
                            continue
                    if pit_snapshot_required and publication_instant and publication_available_at:
                        if publication_instant > publication_available_at:
                            pit_exclusions['published_after_receipt'] += 1
                            continue
                    # Preserve the news facts, but do not turn provider labels,
                    # titles, or prose keywords into a stock-direction score.
                    # A structured fact-to-direction rule has not been admitted.
                    sentiment_value = None
                    pit_exclusions['sentiment_unverified'] += 1
                    event_type = str(meta.get('event_type') or '').strip()
                    category = str(meta.get('event_category') or '').strip()
                    max_age = 220 if category == 'performance' else 45
                    if (cutoff - published).days > max_age:
                        continue
                    relation = str(row.get('relation_reason') or '')
                    if not relation.startswith(('announcement:', 'news:', 'research_report:')):
                        continue
                    item = {
                        'title': title,
                        'date': published.isoformat(),
                        'source': source,
                        'url': url,
                        'summary': str(row.get('source_excerpt') or ''),
                        'source_excerpt_kind': str(row.get('source_excerpt_kind') or ''),
                        'sentiment': sentiment_value,
                        'sentiment_provenance': 'direction_not_inferred_from_prose',
                        'record_kind': 'announcement' if event_type == 'announcement' else event_type,
                        'code': str(stock_code),
                        'tier': 'direct',
                        'relation_reason': relation,
                    }
                    if event_type == 'announcement' or relation.startswith('announcement:'):
                        canonical['announcements'].append(item)
                    elif event_type == 'research_report':
                        canonical['research_reports'].append(item)
                    else:
                        canonical['news'].append(item)
                canonical_count = sum(len(canonical[key]) for key in (
                    'announcements', 'news', 'research_reports', 'hot_topics'))
                if canonical_count or pit_snapshot_required:
                    canonical['excluded_by_pit'] = pit_exclusions
                    canonical_snapshot = canonical
                    news_data = canonical_snapshot
            except Exception as snapshot_error:  # noqa: BLE001 — keep legacy adapter fallback
                logger.debug('读取统一资讯适配器快照失败 %s: %s', stock_code, snapshot_error)
                if pit_snapshot_required:
                    pit_snapshot_error = '截止前新闻版本读取失败'
                    canonical_snapshot = {
                        'announcements': [], 'news': [], 'research_reports': [],
                        'hot_topics': [], 'as_of': str(review_day)[:10],
                        'source_adapter': 'public_news', 'pit_status': 'unavailable',
                    }
                    news_data = canonical_snapshot

            if pit_snapshot_required and not any(
                canonical_snapshot.get(key) for key in
                ('announcements', 'news', 'research_reports', 'hot_topics')
            ):
                pit_status = (canonical_snapshot or {}).get('pit_status')
                reason_by_status = {
                    'blocked_version_archive_missing': '新闻版本归档不可用',
                    'blocked_invalid_version_archive': '新闻版本完整性校验失败',
                    'partial_integrity_failure': '新闻版本归档存在完整性错误',
                    'blocked_ambiguous_event_versions': '同一公告存在同截止冲突版本',
                    'partial_ambiguous_event_versions': '部分公告存在同截止冲突版本',
                    'blocked_invalid_cutoff': '新闻版本接收截止无效',
                }
                excluded_by_pit = (canonical_snapshot or {}).get('excluded_by_pit', {})
                excluded_count = sum(
                    int(value or 0) for value in excluded_by_pit.values()
                    if isinstance(value, (int, float))
                ) if isinstance(excluded_by_pit, dict) else 0
                reason = pit_snapshot_error or reason_by_status.get(pit_status)
                if reason is None:
                    reason = (
                        '有新闻输入，但均未通过发布时间、接收时点或情绪字段核验'
                        if excluded_count else '无截止前已收到的新闻版本'
                    )
                return None, {
                    'available': False, 'status': 'unavailable',
                    'error': reason, 'news_evidence': news_data or {},
                    'news_input_as_of': (canonical_snapshot or {}).get('as_of'),
                    'news_receipt_cutoff_at': received_at_cutoff,
                    'news_version_pit_status': pit_status,
                    'news_excluded_by_pit': excluded_by_pit,
                }
            if news_data is None:
                news_collector = NewsSentimentCollector(stock_code)
                news_data = news_collector.get_comprehensive_news(verbose=False)
            if not news_data:
                return None, {'available': False, 'status': 'unavailable', 'error': '本批次新闻预采集未取得数据', 'news_evidence': {}}

            analyzer = EventAnalyzer(
                stock_code, news_data=news_data, as_of=review_day,
                directional_evidence_policy='verified_structured_only',
            )
            event_data = analyzer.get_comprehensive_analysis(verbose=False)

            if not event_data:
                return None, {'available': False, 'status': 'unavailable', 'error': '无事件数据'}

            summary = event_data.get('summary', {})
            comprehensive_score = summary.get('comprehensive_score')
            if not _is_finite_number(comprehensive_score):
                return None, {'available': False, 'status': 'unavailable', 'error': '事件分析无有效综合分'}

            if not (
                int(summary.get('total_positive_events') or 0)
                or int(summary.get('total_negative_events') or 0)
            ):
                input_record_count = sum(
                    len(news_data.get(key) or [])
                    for key in ('announcements', 'news', 'research_reports', 'hot_topics')
                    if isinstance(news_data.get(key), list)
                ) if isinstance(news_data, dict) else 0
                return None, {
                    'available': False,
                    'status': 'direction_unavailable',
                    'error': '公告资讯仅作事实展示；没有已准入的结构化方向证据，不生成事件方向分',
                    'event_evidence': event_data,
                    'news_evidence': news_data,
                    'news_input_record_count': input_record_count,
                    'news_input_source': (canonical_snapshot or {}).get('source_adapter'),
                    'news_input_as_of': (canonical_snapshot or {}).get('as_of'),
                    'news_receipt_cutoff_at': received_at_cutoff,
                    'news_version_pit_status': (canonical_snapshot or {}).get('pit_status'),
                    'news_excluded_by_pit': (canonical_snapshot or {}).get('excluded_by_pit', {}),
                }

            # 将(-∞, +∞)的综合分数压缩到(0,100)区间的直观映射
            # 经验：+20以上为强利好，-20以下为强利空，线性映射到0-100
            score = max(0, min(100, (comprehensive_score + 20) * (100 / 40)))

            details = {
                'rating': summary.get('rating', '中性'),
                'comprehensive_score': comprehensive_score,
                'positive_events': summary.get('total_positive_events', 0),
                'negative_events': summary.get('total_negative_events', 0),
                'risk_level': summary.get('risk_level', '未知'),
                'opportunity_level': summary.get('opportunity_level', '未知')
            }
            # Keep the evidence, not just counts. The review UI and recommendation
            # gate must be able to audit every original title and data source.
            details['event_evidence'] = event_data
            details['news_evidence'] = news_data
            details['company_name'] = analyzer.company_name or ''
            if canonical_snapshot is not None:
                details['news_input_source'] = canonical_snapshot['source_adapter']
                details['news_input_as_of'] = canonical_snapshot['as_of']
                details['news_receipt_cutoff_at'] = canonical_snapshot.get('receipt_cutoff_at')
                details['news_version_pit_status'] = canonical_snapshot.get('pit_status')
                details['news_excluded_by_pit'] = canonical_snapshot.get('excluded_by_pit', {})
                details['news_input_record_count'] = sum(len(canonical_snapshot[key]) for key in (
                    'announcements', 'news', 'research_reports', 'hot_topics'))
            positive_count = int(summary.get('total_positive_events') or 0)
            negative_count = int(summary.get('total_negative_events') or 0)
            source_rows = sum(
                len(news_data.get(key) or [])
                for key in ('announcements', 'news', 'research_reports', 'hot_topics')
                if isinstance(news_data.get(key), list)
            ) if isinstance(news_data, dict) else 0
            details['input_record_count'] = source_rows
            if source_rows > 0:
                if not details.get('data_source'):
                    details['data_source'] = '公告与资讯聚合'
                if not details.get('data_as_of'):
                    _ev_dates = []
                    if isinstance(news_data, dict):
                        for _k in ('announcements', 'news', 'research_reports', 'hot_topics'):
                            for _it in (news_data.get(_k) or []):
                                if isinstance(_it, dict):
                                    _d = str(_it.get('date') or _it.get('publish_time') or _it.get('published_at') or '').strip()[:10]
                                    if len(_d) == 10 and _d[4:5] == '-':
                                        _ev_dates.append(_d)
                    if _ev_dates:
                        details['data_as_of'] = max(_ev_dates)
            if positive_count or negative_count:
                details['available'] = True
                details['status'] = 'available'
            elif source_rows > 0:
                # Materials were genuinely fetched & analyzed; absence of major directional catalyst is a verified neutral state.
                score = 50.0
                details['available'] = True
                details['status'] = 'verified_neutral'
                details['neutral_reason'] = (
                    f'已核验 {source_rows} 条输入材料，近期无重大偏多或偏空方向事件（中性 50 分）。'
                )
            else:
                details['available'] = False
                details['status'] = 'unavailable'
                details['unavailable_reason'] = '未获取到有效公告或资讯输入材料，保持缺项。'

            # 🔥 接入全市场热门新闻TOPN并为强关联股票加分
            try:
                if global_hot_news and not pit_snapshot_required:
                    analyzer_for_relation = EventAnalyzer(stock_code, news_data=news_data)
                    related = []
                    bonus = 0.0
                    seen_titles = set()
                    seen_urls = set()
                    duplicate_count = 0
                    # 规则：每条强关联热门新闻 +2 分；若热度>=80额外+1 分；总加分封顶15分
                    for item in global_hot_news:
                        title = (item.get('title') or '').strip()
                        if not title:
                            continue
                        url = (item.get('url') or '').strip()
                        source = item.get('source') or ''
                        summary_text = item.get('summary') or ''
                        try:
                            # 复用事件分析器的强关联判断
                            is_related = analyzer_for_relation._is_strongly_related_news(
                                title=title, url=url, source=source, summary=summary_text
                            )
                        except Exception:
                            is_related = False

                        if is_related:
                            title_key, url_key = _news_dedup_keys(title, url)
                            if ((title_key and title_key in seen_titles)
                                    or (url_key and url_key in seen_urls)):
                                duplicate_count += 1
                                continue
                            if title_key:
                                seen_titles.add(title_key)
                            if url_key:
                                seen_urls.add(url_key)
                            related.append({
                                'title': title,
                                'url': url,
                                'source': source,
                                'rank': item.get('rank'),
                                'heat': item.get('heat'),
                                'publish_time': item.get('publish_time')
                            })
                            inc = 2.0
                            heat = item.get('heat') or 0
                            if isinstance(heat, (int, float)) and heat >= 80:
                                inc += 1.0
                            bonus += inc

                    bonus = min(15.0, bonus)
                    details['hot_news_unique_count'] = len(related)
                    details['hot_news_duplicate_count'] = duplicate_count
                    details['hot_news_dedup_version'] = 'normalized-title-url-v1'
                    if bonus > 0:
                        score = max(0, min(100, score + bonus))
                        # 详情中记录加分来源
                        details['hot_news_bonus'] = round(bonus, 2)
                        details['hot_news_related_count'] = len(related)
                        # 只展示前3个以避免过长
                        details['hot_news_matches'] = related[:3]
            except Exception as e:
                logger.warning(f"热门新闻加分流程失败: {e}")

            return round(score, 2), details
        except Exception as e:
            logger.error(f"事件面评分失败: {e}")
            return None, {'available': False, 'status': 'unavailable', 'error': str(e)}

    def _get_rating(self, score: float) -> str:
        """
        根据分数获取评级

        Args:
            score: 综合得分 (0-100)

        Returns:
            评级 S/A+/A/B/C
        """
        if score >= self.RATING_THRESHOLDS['S']:
            return 'S'
        elif score >= self.RATING_THRESHOLDS['A+']:
            return 'A+'
        elif score >= self.RATING_THRESHOLDS['A']:
            return 'A'
        elif score >= self.RATING_THRESHOLDS['B']:
            return 'B'
        else:
            return 'C'

    def _get_recommendation(self, rating: str) -> str:
        """
        根据评级获取投资建议

        Args:
            rating: 评级 S/A+/A/B/C

        Returns:
            投资建议文本
        """
        recommendations = {
            'S': '🌟 强烈推荐',
            'A+': '⭐ 推荐',
            'A': '✓ 可考虑',
            'B': '△ 谨慎',
            'C': '✗ 不建议'
        }

        return recommendations.get(rating, '未知')

    def _select_dynamic_weights(self, result: Dict) -> Tuple[Dict, str]:
        """
        根据当前股票的状态选择动态权重模板 - v4.0 游资思维重构版

        选择逻辑���基于位置和信号质量）:
        - bottom_start: 处于低位（position_pct < 0.35）且有启动信号
        - trend_continuation: 趋势已确立且量价健康
        - news_driven: 有重大消息催化
        - base: 默认均衡配置

        Returns:
            (weights_dict, mode_name)
        """
        try:
            momentum_details = result.get('details', {}).get('momentum', {})
            vol_health_details = result.get('details', {}).get('volume_health', {})
            tech_details = result.get('details', {}).get('technical', {})
            events_details = result.get('details', {}).get('events', {})
            scores = result.get('scores', {})

            position_pct = momentum_details.get('position_pct')
            momentum_signals = momentum_details.get('signals') or []
            volume_health = vol_health_details.get('volume_health')
            ma_status = tech_details.get('MA_status')
            events_score_raw = scores.get('events')
            events_score = (
                float(events_score_raw)
                if _optional_score_is_available(events_score_raw, events_details)
                else None
            )
            hot_news_bonus_raw = events_details.get('hot_news_bonus')
            hot_news_bonus = float(hot_news_bonus_raw) if _is_finite_number(hot_news_bonus_raw) else None

            # 检测是否有底部启动信号
            has_bottom_signal = any('底部' in s or '启动' in s or '🔥' in s for s in momentum_signals)
            has_low_position = _is_finite_number(position_pct) and position_pct < 0.35

            # 检测是否有趋势确立信号
            has_trend = ma_status in ['多头排列', '强多头排列']
            has_healthy_volume = volume_health in ['健康', '非常健康']

            # 检测是否有消息驱动
            has_news_catalyst = (hot_news_bonus is not None and hot_news_bonus >= 5) or (
                events_score is not None and events_score >= 70
            )

            # ========== 选择权重模板 ==========
            # 1. 底部启动模板：低位+有启动信号
            if has_low_position and has_bottom_signal:
                return self.DYNAMIC_WEIGHT_PROFILES['bottom_start'], 'bottom_start'

            # 2. 趋势接力模板：趋势确立+量价健康
            if has_trend and has_healthy_volume:
                return self.DYNAMIC_WEIGHT_PROFILES['trend_continuation'], 'trend_continuation'

            # 3. 消息驱动模板：有重大消息催化
            if has_news_catalyst:
                return self.DYNAMIC_WEIGHT_PROFILES['news_driven'], 'news_driven'

            # 4. 默认使用基础权重
            return self.DYNAMIC_WEIGHT_PROFILES['base'], 'base'

        except Exception as ex:
            logger.warning(f"动态权重选择失败，使用基础权重: {ex}")
            return self.DYNAMIC_WEIGHT_PROFILES['base'], 'base'

    def _score_dragon_tiger(
        self, stock_code: str, sentiment_details: Dict, *, review_day=None,
    ) -> Tuple[float, Dict]:
        """龙虎榜只对已观测记录或已核实空结果计分；缺源不回填中性值。"""
        sentiment_details = sentiment_details if isinstance(sentiment_details, dict) else {}
        dragon = sentiment_details.get('dragon_tiger')
        if not isinstance(dragon, dict) or dragon.get("data_status") in {"not_collected", "unavailable"}:
            try:
                dragon = InvestorSentimentAnalyzer(stock_code).get_dragon_tiger_list(
                    limit=10, days=15, review_day=review_day,
                )
            except Exception as exc:
                logger.warning("LHB adapter acquisition failed for %s: %s", stock_code, type(exc).__name__)
                dragon = {}
        if not isinstance(dragon, dict):
            return None, {'available': False, 'status': 'unavailable', 'error': '龙虎榜数据格式无效'}
        data_status = str(dragon.get('data_status') or 'unavailable')
        if data_status == 'verified_empty' and not dragon.get('has_records'):
            return 50.0, {
                'available': True, 'status': 'verified_empty', 'on_list': False,
                'score': 50.0, 'reason': '查询完整，窗口内未上榜（已核实中性）',
                'source_ids': dragon.get('source_ids') or [],
                'last_date': dragon.get('last_date'),
            }
        records = dragon.get('records') if isinstance(dragon.get('records'), list) else []
        if not records or data_status not in {'available', 'partial'}:
            return None, {
                'available': False, 'status': 'unavailable',
                'error': dragon.get('error') or '无完整龙虎榜观测',
                'source_ids': dragon.get('source_ids') or [],
            }

        latest_record = records[0] if isinstance(records[0], dict) else {}
        amount_record = next(
            (row for row in records if isinstance(row, dict)
             and isinstance(row.get('net_buy_amount_cny'), (int, float))
             and not isinstance(row.get('net_buy_amount_cny'), bool)),
            None,
        )
        net_buy = amount_record.get('net_buy_amount_cny') if amount_record else None
        reason = str(latest_record.get('reason') or '')
        net_reason = str(amount_record.get('reason') or '') if amount_record else ''
        if net_buy is None and not reason:
            return None, {'available': False, 'status': 'unavailable',
                          'error': '上榜记录缺少可评分的净买金额和异动原因',
                          'source_ids': dragon.get('source_ids') or []}
        score = 50.0

        # The Eastmoney source labels amounts in 万元; the adapter converts to CNY.
        # Sina has no matching net-amount field, so it never contributes a fabricated zero.
        if isinstance(net_buy, (int, float)):
            if net_buy > 100000000:
                score += 30
            elif net_buy > 50000000:
                score += 25
            elif net_buy > 10000000:
                score += 20
            elif net_buy > 5000000:
                score += 15
            elif net_buy > 1000000:
                score += 10
            elif net_buy > 0:
                score += 5
            elif net_buy < -100000000:
                score -= 30
            elif net_buy < -50000000:
                score -= 25
            elif net_buy < -10000000:
                score -= 20
            elif net_buy < -5000000:
                score -= 15
            elif net_buy < -1000000:
                score -= 10
            elif net_buy < 0:
                score -= 5
            if amount_record and amount_record.get('trade_date') == latest_record.get('trade_date'):
                reason = net_reason or reason

        if '涨停' in reason:
            score += 10
        elif '跌停' in reason:
            score -= 10
        if '涨幅偏离' in reason or '涨幅达到' in reason:
            score += 5
        elif '跌幅偏离' in reason or '跌幅达到' in reason:
            score -= 5
        score = max(0, min(100, score))
        return round(score, 2), {
            'available': True, 'status': data_status,
            'on_list': True, 'score': round(score, 2),
            'net_buy_amount': net_buy,
            'net_buy_data_available': net_buy is not None,
            'net_buy_source_id': amount_record.get('source_id') if amount_record else None,
            'net_buy_date': amount_record.get('trade_date') if amount_record else None,
            'reason': reason or None,
            'last_date': latest_record.get('trade_date'),
            'source_ids': dragon.get('source_ids') or [],
            'recent_positive': dragon.get('recent_positive'),
            'recent_negative': dragon.get('recent_negative'),
            'direction_note': None if net_buy is not None else '仅观察到上榜记录；该来源无可比净买金额，未作资金方向推断',
        }


def main():
    """测试多维度打分系统"""
    print("=" * 60)
    print("投资机会多维度打分系统 - 测试")
    print("=" * 60)

    scorer = OpportunityScorer()

    # 测试股票代码
    test_stocks = ['000001', '600000', '300001']

    for stock_code in test_stocks:
        print(f"\n{'='*60}")
        print(f"正在分析: {stock_code}")
        print(f"{'='*60}")

        result = scorer.calculate_comprehensive_score(stock_code)

        if result:
            print(f"\n✓ 综合评分: {result['total_score']} 分")
            print(f"✓ 评级: {result['rating']}")
            print(f"✓ 建议: {result['recommendation']}")

            print(f"\n各维度得分:")
            w = result.get('weights_used') or OpportunityScorer.DIMENSION_WEIGHTS
            def pct(k):
                return int(round(w.get(k, 0) * 100))
            print(f"  量化模型: {result['scores']['quantitative']:.2f} (权重 {pct('quantitative')}%)")
            print(f"  技术分析: {result['scores']['technical']:.2f} (权重 {pct('technical')}%)")
            print(f"  股民情绪: {result['scores']['sentiment']:.2f} (权重 {pct('sentiment')}%)")
            print(f"  板块情绪: {result['scores']['sector']:.2f} (权重 {pct('sector')}%)")
            print(f"  基本面: {result['scores']['fundamental']:.2f} (权重 {pct('fundamental')}%)")
            print(f"  消息面: {result['scores']['events']:.2f} (权重 {pct('events')}%)")
            print(f"  龙虎榜: {result['scores']['dragon_tiger']:.2f} (权重 {pct('dragon_tiger')}%)")
        else:
            print(f"\n✗ 评分失败")


if __name__ == "__main__":
    main()
