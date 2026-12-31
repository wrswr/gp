"""
高级分析模块 v1.0
包含：筹码分析、板块联动、分时特征、情绪周期、资金流向、形态识别、时间窗口等

作者：Kronos Team
日期：2025-01
"""

import logging
import math
import os
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

import pandas as pd
import numpy as np

logger = logging.getLogger(__name__)


class AdvancedAnalyzer:
    """高级分析器 - 整合多维度分析功能"""
    
    def __init__(self):
        self.chip_analyzer = ChipAnalyzer()
        self.sector_analyzer = SectorLinkageAnalyzer()
        self.intraday_analyzer = IntradayAnalyzer()
        self.sentiment_cycle = SentimentCycleAnalyzer()
        self.capital_flow = CapitalFlowAnalyzer()
        self.pattern_detector = PatternDetector()
        self.time_window = TimeWindowAnalyzer()
    
    def full_analysis(self, stock_code: str, 
                      historical_data: pd.DataFrame,
                      intraday_data: Optional[pd.DataFrame] = None,
                      fundamental_data: Optional[Dict] = None,
                      market_data: Optional[Dict] = None) -> Dict:
        """
        执行完整的高级分析
        
        Returns:
            包含所有维度分析结果的字典
        """
        result = {
            'stock_code': stock_code,
            'analysis_time': _cn_now().isoformat(),
            'dimensions': {}
        }
        
        try:
            result['dimensions']['chip'] = self.chip_analyzer.analyze(
                stock_code, historical_data
            )
        except Exception as e:
            logger.warning(f"筹码分析失败: {e}")
            result['dimensions']['chip'] = {'error': str(e)}
        
        try:
            result['dimensions']['sector'] = self.sector_analyzer.analyze(
                stock_code, market_data
            )
        except Exception as e:
            logger.warning(f"板块联动分析失败: {e}")
            result['dimensions']['sector'] = {'error': str(e)}
        
        try:
            result['dimensions']['intraday'] = self.intraday_analyzer.analyze(
                stock_code, intraday_data
            )
        except Exception as e:
            logger.warning(f"分时分析失败: {e}")
            result['dimensions']['intraday'] = {
                'score': None, 'available': False, 'status': 'unavailable',
                'reason': str(e), 'signals': [], 'details': {}
            }
        
        try:
            result['dimensions']['sentiment_cycle'] = self.sentiment_cycle.analyze(
                market_data
            )
        except Exception as e:
            logger.warning(f"情绪周期分析失败: {e}")
            result['dimensions']['sentiment_cycle'] = {'error': str(e)}
        
        try:
            result['dimensions']['capital_flow'] = self.capital_flow.analyze(
                stock_code, historical_data
            )
        except Exception as e:
            logger.warning(f"资金流向分析失败: {e}")
            result['dimensions']['capital_flow'] = {'error': str(e)}
        
        try:
            result['dimensions']['patterns'] = self.pattern_detector.detect_all(
                historical_data
            )
        except Exception as e:
            logger.warning(f"形态识别失败: {e}")
            result['dimensions']['patterns'] = {'error': str(e)}
        
        try:
            result['dimensions']['time_window'] = self.time_window.analyze(
                stock_code, fundamental_data
            )
        except Exception as e:
            logger.warning(f"时间窗口分析失败: {e}")
            result['dimensions']['time_window'] = {'error': str(e)}
        
        # Do not expose legacy neutral placeholders as observed factor scores.
        dims = result['dimensions']
        sector = dims.get('sector') or {}
        sector_details = sector.get('details') if isinstance(sector.get('details'), dict) else {}
        if not (sector_details.get('data_source') and sector_details.get('as_of') and any(
            sector_details.get(key) is not None for key in ('sector_change_pct', 'sector_rank')
        )):
            sector.update({
                'score': None, 'available': False, 'status': 'unavailable',
                'reason': sector.get('reason') or '缺少有来源和日期凭证的个股板块指标',
                'details': sector_details
            })
        sentiment = dims.get('sentiment_cycle') or {}
        sentiment_details = sentiment.get('details') if isinstance(sentiment.get('details'), dict) else {}
        if not (sentiment_details.get('data_source') and sentiment_details.get('as_of') and sentiment_details.get('evidence_count')):
            sentiment.update({
                'score': None, 'available': False, 'status': 'unavailable',
                'reason': '缺少有来源和日期凭证的市场情绪指标',
                'details': sentiment_details
            })
        flow = dims.get('capital_flow') or {}
        flow_details = flow.get('details') if isinstance(flow.get('details'), dict) else {}
        if flow.get('score') is not None and not flow.get('signals'):
            flow.update({
                'score': None, 'available': bool(flow_details.get('available')),
                'status': 'no_directional_signal',
                'reason': '资金值存在，但未达到有效方向评分阈值；不显示默认中性分'
            })
        continuity = flow_details.get('continuity')
        if isinstance(continuity, dict) and not continuity.get('available'):
            continuity.update({
                'consecutive_inflow_days': None,
                'consecutive_outflow_days': None,
                'trend': None,
                'status': 'unavailable'
            })
        patterns = dims.get('patterns') or {}
        if patterns.get('score') is not None and not (patterns.get('patterns') or []):
            patterns.update({
                'score': None, 'available': bool(isinstance(patterns.get('details'), dict) and 'pattern_count' in patterns.get('details', {})),
                'status': 'no_detected_pattern',
                'reason': '已扫描有效行情但未识别到形态；不显示默认中性分'
            })
        window = dims.get('time_window') or {}
        window_details = window.get('details') if isinstance(window.get('details'), dict) else {}
        if not window_details.get('data_source') or not window_details.get('as_of'):
            window.update({
                'score': None, 'available': False, 'status': 'unavailable',
                'reason': window.get('reason') or '没有带来源、发布时间及事件日期的事件日历；不按月份推测事件',
                'details': window_details
            })
        result['overall_score'] = self._calculate_overall_score(dims)
        
        return result
    
    def _calculate_overall_score(self, dimensions: Dict) -> Dict:
        weights = {
            'chip': 0.15, 'sector': 0.10, 'intraday': 0.10,
            'sentiment_cycle': 0.10, 'capital_flow': 0.20,
            'patterns': 0.20, 'time_window': 0.15
        }
        scores = {}
        total_score = 0.0
        total_weight = 0.0
        missing = []
        for dimension, weight in weights.items():
            item = dimensions.get(dimension) or {}
            value = item.get('score')
            try:
                score = float(value) if value is not None and not isinstance(value, bool) else None
            except (TypeError, ValueError, OverflowError):
                score = None
            if score is None or not np.isfinite(score) or item.get('available') is False or item.get('status') in {
                'unavailable', 'error', 'no_directional_signal', 'no_detected_pattern'
            }:
                missing.append(dimension)
                continue
            scores[dimension] = score
            total_score += score * weight
            total_weight += weight
        coverage = total_weight / sum(weights.values()) if weights else 0.0
        partial_score = round(total_score / total_weight, 2) if total_weight else None
        complete = coverage >= 1.0 - 1e-9
        return {
            'final_score': partial_score if complete else None,
            'partial_score': partial_score,
            'status': 'available' if complete else ('partial' if total_weight else 'unavailable'),
            'coverage': round(coverage, 4),
            'dimension_scores': scores,
            'missing_dimensions': missing,
            'weights_used': {name: weights[name] for name in scores}
        }


class ChipAnalyzer:
    """筹码分析器 - 分析主力控盘度和筹码分布"""
    
    def analyze(self, stock_code: str, historical_data: pd.DataFrame) -> Dict:
        """
        分析筹码集中度
        
        核心指标：
        - 90%筹码成本集中度
        - 主力控盘程度
        - 锁仓形态识别
        """
        result = {
            'score': None,
            'available': False,
            'signals': [],
            'details': {}
        }
        
        if historical_data is None or len(historical_data) < 60:
            return result
        
        try:
            close = historical_data['close'].values
            volume = historical_data['volume'].values
            high = historical_data['high'].values
            low = historical_data['low'].values

            chip_distribution = self._calculate_chip_distribution(
                close, volume, high, low
            )
            result['details']['chip_distribution'] = chip_distribution
            
            concentration = self._calculate_concentration(chip_distribution)
            result['details']['concentration_90'] = concentration
            price_volume_estimate = self._summarize_price_volume_distribution(
                chip_distribution, float(close[-1]), historical_data
            )
            result['details']['price_volume_distribution_estimate'] = price_volume_estimate

            # OHLCV describes traded prices, not beneficial ownership.
            result['details']['price_volume_stability'] = self._estimate_main_force_control(
                close, volume, historical_data.get('turnover', None))
            result['details']['main_force_control'] = None
            result['details']['profit_ratio'] = None
            result['details']['lock_pattern'] = {'detected': False, 'type': None, 'confidence': None}
            result['details']['estimate_method'] = 'decay_weighted_traded_price_distribution'
            result['details']['missing_fields'] = ['holder_control', 'profit_ratio']
            result['score'] = None
            result['available'] = False
            result['signals'] = ['成交价分布估计仅供观察，无法据此确认主力控盘或锁仓']

        except Exception as e:
            logger.error(f"筹码分析错误: {e}")
            result['error'] = str(e)
        
        return result
    
    def _calculate_chip_distribution(self, close: np.ndarray, volume: np.ndarray,
                                      high: np.ndarray, low: np.ndarray,
                                      lookback: int = 60) -> Dict:
        """计算筹码分布"""
        recent_close = close[-lookback:]
        recent_volume = volume[-lookback:]
        recent_high = high[-lookback:]
        recent_low = low[-lookback:]
        
        price_min = float(recent_low.min())
        price_max = float(recent_high.max())
        
        num_bins = 100
        price_bins = np.linspace(price_min, price_max, num_bins + 1)
        chip_dist = np.zeros(num_bins)
        
        decay_factor = 0.95
        
        for i in range(lookback):
            day_idx = lookback - 1 - i
            day_weight = (decay_factor ** i) * recent_volume[day_idx]
            
            day_low = recent_low[day_idx]
            day_high = recent_high[day_idx]
            day_close = recent_close[day_idx]
            
            mids = (price_bins[:-1] + price_bins[1:]) / 2
            weights = np.where((mids >= day_low) & (mids <= day_high),
                               np.maximum(0.5, 1 - abs(mids-day_close) / max(day_high-day_low, 1e-12) * 0.5), 0.0)
            if weights.sum() == 0:
                weights[np.argmin(abs(mids-day_close))] = 1.0
            chip_dist += day_weight * weights / weights.sum()

        if chip_dist.sum() > 0:
            chip_dist = chip_dist / chip_dist.sum() * 100
        
        return {
            'price_bins': price_bins.tolist(),
            'distribution': chip_dist.tolist(),
            'price_range': [price_min, price_max]
        }
    
    def _calculate_concentration(self, chip_dist: Dict) -> Optional[float]:
        """计算90%筹码集中度"""
        distribution = np.array(chip_dist['distribution'])
        price_bins = np.array(chip_dist['price_bins'])
        
        if (distribution.size == 0 or price_bins.size < 2
                or not np.isfinite(distribution).all() or not np.isfinite(price_bins).all()
                or distribution.sum() <= 0):
            return None
        
        cumsum = np.cumsum(distribution)
        
        idx_5 = np.searchsorted(cumsum, 5)
        idx_95 = np.searchsorted(cumsum, 95)
        
        if idx_5 >= len(price_bins) - 1:
            idx_5 = 0
        if idx_95 >= len(price_bins) - 1:
            idx_95 = len(price_bins) - 2
        
        price_5 = price_bins[idx_5]
        price_95 = price_bins[idx_95]
        
        mid_price = (price_5 + price_95) / 2
        if not np.isfinite(mid_price) or mid_price <= 0:
            return None
        concentration = (price_95 - price_5) / mid_price * 100
        
        return round(concentration, 2)
    
    def _summarize_price_volume_distribution(
        self, chip_dist: Dict, reference_close: float, historical_data: pd.DataFrame
    ) -> Dict:
        """Summarize local decayed volume at price; this is not holder-cost data."""
        bins = np.asarray(chip_dist.get('price_bins') or [], dtype=float)
        weights = np.asarray(chip_dist.get('distribution') or [], dtype=float)
        if len(bins) != len(weights) + 1 or not len(weights) or weights.sum() <= 0:
            return {'available': False, 'reason': '成交价分布权重无效'}
        mids = (bins[:-1] + bins[1:]) / 2.0
        weights = weights / weights.sum()
        cumulative = np.cumsum(weights)

        def q(percentile):
            idx = min(int(np.searchsorted(cumulative, percentile / 100.0, side='left')), len(mids) - 1)
            return float(mids[idx])

        try:
            reference_close = float(reference_close)
        except (TypeError, ValueError, OverflowError):
            return {'available': False, 'reason': '最新收盘价无效'}
        if not np.isfinite(reference_close) or reference_close <= 0:
            return {'available': False, 'reason': '最新收盘价无效'}
        as_of = None
        for column in ('timestamps', 'ts', 'date'):
            if column in historical_data.columns and len(historical_data):
                parsed = pd.to_datetime(historical_data[column].iloc[-1], errors='coerce')
                if not pd.isna(parsed):
                    as_of = parsed.date().isoformat()
                    break
        return {
            'available': True,
            'data_source': 'local_qfq_ohlcv',
            'method': '60_session_decay_weighted_volume_at_price',
            'as_of': as_of,
            'lookback_sessions': min(60, len(historical_data)),
            'reference_close': reference_close,
            'profit_ratio_estimate_pct': round(float(weights[mids <= reference_close].sum() * 100.0), 2),
            'cost_90_low_estimate': round(q(5.0), 4),
            'cost_90_high_estimate': round(q(95.0), 4),
            'cost_70_low_estimate': round(q(15.0), 4),
            'cost_70_high_estimate': round(q(85.0), 4),
            'average_traded_price_estimate': round(float(np.average(mids, weights=weights)), 4),
            'caveat': '基于历史成交量与价格区间的衰减加权估算，不等于当前流通股东持仓成本，不识别账户或主力身份。',
        }

    def _estimate_main_force_control(self, close: np.ndarray, volume: np.ndarray,
                                      turnover: Optional[np.ndarray] = None) -> Optional[float]:
        """估算主力控盘程度"""
        if len(close) < 60:
            return None
        
        recent_close = close[-60:]
        recent_volume = volume[-60:]
        
        if (not np.isfinite(recent_close).all() or (recent_close <= 0).any()
                or not np.isfinite(recent_volume).all() or (recent_volume < 0).any()):
            return None
        returns = np.diff(recent_close) / recent_close[:-1]
        volatility = np.std(returns) * 100
        avg_volume = np.mean(recent_volume)
        if avg_volume <= 0:
            return None
        volume_stability = 1 - (np.std(recent_volume) / avg_volume)
        
        if turnover is not None and len(turnover) >= 60:
            recent_turnover = np.asarray(turnover[-60:], dtype=float)
            if not np.isfinite(recent_turnover).all() or (recent_turnover < 0).any():
                return None
            avg_turnover = np.mean(recent_turnover)
            turnover_factor = max(0, 1 - avg_turnover / 10)
        else:
            return None  # Missing turnover must not add 15 invented points.
        
        control_degree = (
            (1 - min(volatility / 5, 1)) * 40 +
            volume_stability * 30 +
            turnover_factor * 30
        )
        
        return round(min(100, max(0, control_degree)), 2)
    
    def _detect_lock_pattern(self, close: np.ndarray, volume: np.ndarray,
                              concentration: float, control_degree: float) -> Dict:
        """检测锁仓形态"""
        result = {
            'detected': False,
            'type': None,
            'confidence': 0
        }
        
        if concentration < 15 and control_degree > 60:
            recent_volume = volume[-20:]
            avg_volume = np.mean(volume[-60:-20]) if len(volume) >= 60 else np.mean(volume)
            
            if avg_volume > 0:
                vol_shrink_ratio = np.mean(recent_volume) / avg_volume
                
                if vol_shrink_ratio < 0.6:
                    result['detected'] = True
                    result['type'] = '高控盘缩量锁仓'
                    result['confidence'] = min(95, 60 + (0.6 - vol_shrink_ratio) * 100)
                elif vol_shrink_ratio < 0.8:
                    result['detected'] = True
                    result['type'] = '温和控盘锁仓'
                    result['confidence'] = min(80, 50 + (0.8 - vol_shrink_ratio) * 75)
        
        return result


class SectorLinkageAnalyzer:
    """板块联动分析器"""
    
    def analyze(self, stock_code: str, market_data: Optional[Dict] = None) -> Dict:
        """
        分析板块联动关系
        
        核心分析：
        - 所属板块表现
        - 与龙头股对比
        - 板块资金流向
        - 板块轮动位置
        """
        result = {
            'score': None,
            'available': False,
            'status': 'unavailable',
            'signals': [],
            'details': {'data_source': None, 'as_of': None}
        }
        
        if not isinstance(market_data, dict):
            result['reason'] = '没有板块观测数据'
            return result
        
        try:
            sector_info = market_data.get('sector_info')
            sector_flow = market_data.get('sector_capital_flow')
            data_source = market_data.get('data_source')
            as_of = market_data.get('as_of')
            sector_change = sector_info.get('change_pct') if isinstance(sector_info, dict) else None
            sector_rank = sector_info.get('rank') if isinstance(sector_info, dict) else None
            net_inflow = sector_flow.get('net_inflow') if isinstance(sector_flow, dict) else None
            rotation_phase = market_data.get('rotation_phase')
            required = (sector_change, sector_rank, net_inflow)
            if not data_source or not as_of or rotation_phase in (None, '', 'unknown') or any(
                value is None or isinstance(value, bool) for value in required
            ):
                result['reason'] = '板块涨跌、排名、资金、轮动阶段或来源时点凭证不全'
                result['details'].update({
                    'data_source': data_source, 'as_of': as_of,
                    'sector_change_pct': sector_change, 'sector_rank': sector_rank,
                    'sector_net_inflow': net_inflow, 'rotation_phase': rotation_phase,
                })
                return result
            try:
                sector_change, sector_rank, net_inflow = map(float, required)
            except (TypeError, ValueError, OverflowError):
                result['reason'] = '板块指标不是有效数值'
                return result
            if not all(np.isfinite(value) for value in (sector_change, sector_rank, net_inflow)):
                result['reason'] = '板块指标含空值或非有限值'
                return result
            
            leader_info = market_data.get('sector_leader')
            leader_info = leader_info if isinstance(leader_info, dict) else {}
            result['details'].update({
                'data_source': data_source, 'as_of': as_of,
                'sector_name': sector_info.get('name'),
                'sector_change_pct': sector_change,
                'sector_rank': sector_rank,
                'leader_code': leader_info.get('code'),
                'leader_name': leader_info.get('name'),
                'leader_change': leader_info.get('change_pct'),
                'sector_net_inflow': net_inflow,
                'sector_main_inflow': sector_flow.get('main_inflow'),
                'rotation_phase': rotation_phase,
            })
            
            score = 50.0
            
            if sector_change > 3:
                score += 20
                result['signals'].append(f'🔥 板块强势(+{sector_change:.1f}%)')
            elif sector_change > 1:
                score += 10
                result['signals'].append(f'板块偏强(+{sector_change:.1f}%)')
            elif sector_change < -3:
                score -= 20
                result['signals'].append(f'⚠️ 板块弱势({sector_change:.1f}%)')
            elif sector_change < -1:
                score -= 10
            
            if sector_rank <= 10:
                score += 15
                result['signals'].append(f'板块排名前10(第{sector_rank}名)')
            elif sector_rank <= 30:
                score += 5
            elif sector_rank > 80:
                score -= 10
                result['signals'].append(f'⚠️ 板块排名靠后(第{sector_rank}名)')
            
            if net_inflow > 5:
                score += 15
                result['signals'].append(f'🔥 板块资金净流入{net_inflow:.1f}亿')
            elif net_inflow > 1:
                score += 8
            elif net_inflow < -5:
                score -= 15
                result['signals'].append(f'⚠️ 板块资金净流出{abs(net_inflow):.1f}亿')
            elif net_inflow < -1:
                score -= 8
            
            if rotation_phase == 'early':
                score += 10
                result['signals'].append('板块轮动初期')
            elif rotation_phase == 'peak':
                score -= 5
                result['signals'].append('⚠️ 板块轮动高峰期')
            elif rotation_phase == 'late':
                score -= 15
                result['signals'].append('⚠️ 板块轮动末期')
            
            result['score'] = max(0, min(100, score))
            result['available'] = True
            result['status'] = 'available'
            
        except Exception as e:
            logger.error(f"板块联动分析错误: {e}")
            result.update({'score': None, 'available': False, 'status': 'unavailable', 'reason': str(e)})
        
        return result


class IntradayAnalyzer:
    """分时图分析器"""
    
    def analyze(self, stock_code: str, intraday_data: pd.DataFrame) -> Dict:
        """
        分析分时图特征
        
        核心分析：
        - 早盘异动检测(9:30-10:00)
        - 尾盘拉升/砸盘预警
        - 主力对倒识别
        - 分时量价配合
        """
        result = {
            'score': None,
            'available': False,
            'status': 'unavailable',
            'signals': [],
            'details': {}
        }
        
        required = {'time', 'price', 'volume'}
        if not isinstance(intraday_data, pd.DataFrame) or not required.issubset(intraday_data.columns):
            result['reason'] = '分时数据缺少时间、价格或成交量字段'
            return result
        if len(intraday_data) < 50:
            result['reason'] = '有效分时点不足50条，无法覆盖早盘、尾盘和异常量价检测'
            return result
        numeric = intraday_data[['price', 'volume']].apply(pd.to_numeric, errors='coerce').to_numpy(dtype=float)
        if not np.isfinite(numeric).all() or (numeric[:, 0] <= 0).any() or (numeric[:, 1] < 0).any():
            result['reason'] = '分时价格或成交量存在空值、非有限值或无效范围'
            return result
        time_text = intraday_data['time'].astype(str).str[-8:]
        valid_time = time_text.str.match(r'^\d{2}:\d{2}:\d{2}$')
        if not valid_time.all():
            result['reason'] = '分时数据时间字段格式无效'
            return result
        morning_count = int(((time_text >= '09:30:00') & (time_text <= '10:00:00')).sum())
        afternoon_count = int(((time_text >= '14:30:00') & (time_text <= '15:00:00')).sum())
        if morning_count < 5 or afternoon_count < 5:
            result['reason'] = '分时数据未覆盖早盘和尾盘，不能判定对应信号'
            return result
        intraday_data = intraday_data.copy()
        intraday_data['price'] = numeric[:, 0]
        intraday_data['volume'] = numeric[:, 1]
        intraday_data['time'] = time_text
        intraday_data = intraday_data.sort_values('time')
        
        try:
            morning_analysis = self._analyze_morning_session(intraday_data)
            result['details']['morning'] = morning_analysis
            
            afternoon_analysis = self._analyze_afternoon_session(intraday_data)
            result['details']['afternoon'] = afternoon_analysis
            
            manipulation = self._detect_manipulation(intraday_data)
            result['details']['manipulation'] = manipulation
            
            volume_price = self._analyze_intraday_volume_price(intraday_data)
            result['details']['volume_price'] = volume_price
            if not volume_price.get('available'):
                result['reason'] = '分时量价相关性缺少有效变异，不能给出完整分时评分'
                return result
            
            score = 50.0
            
            if morning_analysis.get('strong_open', False):
                score += 15
                result['signals'].append('🔥 早盘强势开盘')
            if afternoon_analysis.get('late_surge', False):
                score -= 10
                result['signals'].append('⚠️ 尾盘拉升(警惕次日低开)')
            if afternoon_analysis.get('late_dump', False):
                score -= 20
                result['signals'].append('🚨 尾盘砸盘')
            
            if manipulation.get('detected', False):
                score -= 25
                result['signals'].append(f"🚨 疑似对倒: {manipulation.get('type', '')}")
            
            if volume_price.get('healthy', False):
                score += 10
                result['signals'].append('分时量价配合良好')
            
            result['score'] = max(0, min(100, score))
            result['available'] = True
            result['status'] = 'available'
            
        except Exception as e:
            logger.error(f"分时分析错误: {e}")
            result.update({'score': None, 'available': False, 'status': 'unavailable', 'reason': str(e)})
        
        return result
    
    def _analyze_morning_session(self, data: pd.DataFrame) -> Dict:
        """分析早盘(9:30-10:00)"""
        result = {
            'strong_open': False,
            'weak_open': False,
            'open_change_pct': 0
        }
        
        if 'time' in data.columns:
            morning_data = data[data['time'] <= '10:00:00']
        else:
            morning_data = data.head(30)
        
        if len(morning_data) < 5:
            return result
        
        open_price = float(morning_data.iloc[0]['price']) if 'price' in morning_data.columns else 0
        first_30min_high = float(morning_data['price'].max()) if 'price' in morning_data.columns else 0
        first_30min_low = float(morning_data['price'].min()) if 'price' in morning_data.columns else 0
        
        if open_price > 0:
            result['open_change_pct'] = (first_30min_high / open_price - 1) * 100
            
            if result['open_change_pct'] > 3:
                result['strong_open'] = True
            elif result['open_change_pct'] < -3:
                result['weak_open'] = True
        
        if 'amount' in morning_data.columns:
            morning_amount = morning_data['amount'].sum()
            if morning_amount > 0:
                result['morning_amount'] = morning_amount
        
        return result
    
    def _analyze_afternoon_session(self, data: pd.DataFrame) -> Dict:
        """分析尾盘(14:30-15:00)"""
        result = {
            'late_surge': False,
            'late_dump': False,
            'closing_change_pct': 0
        }
        
        if 'time' in data.columns:
            afternoon_data = data[data['time'] >= '14:30:00']
        else:
            afternoon_data = data.tail(30)
        
        if len(afternoon_data) < 5:
            return result
        
        if 'price' in afternoon_data.columns:
            start_price = float(afternoon_data.iloc[0]['price'])
            end_price = float(afternoon_data.iloc[-1]['price'])
            
            if start_price > 0:
                change = (end_price / start_price - 1) * 100
                result['closing_change_pct'] = change
                
                if change > 2:
                    result['late_surge'] = True
                elif change < -2:
                    result['late_dump'] = True
        
        return result
    
    def _detect_manipulation(self, data: pd.DataFrame) -> Dict:
        """检测对倒行为"""
        result = {
            'detected': False,
            'type': None,
            'confidence': 0
        }
        
        if 'volume' not in data.columns or 'price' not in data.columns:
            return result
        
        volumes = data['volume'].values
        prices = data['price'].values
        
        if len(volumes) < 50:
            return result
        
        avg_volume = np.mean(volumes)
        std_volume = np.std(volumes)
        
        spike_threshold = avg_volume + 3 * std_volume
        spikes = volumes > spike_threshold
        
        if spikes.sum() > len(volumes) * 0.1:
            price_changes = np.abs(np.diff(prices))
            spike_price_changes = price_changes[spikes[1:]]
            
            if len(spike_price_changes) > 0:
                avg_spike_change = np.mean(spike_price_changes)
                avg_normal_change = np.mean(price_changes[~spikes[1:]])
                
                if avg_spike_change < avg_normal_change * 0.5:
                    result['detected'] = True
                    result['type'] = '对倒拉升'
                    result['confidence'] = 70
        
        return result
    
    def _analyze_intraday_volume_price(self, data: pd.DataFrame) -> Dict:
        """分析分时量价配合"""
        result = {'healthy': None, 'correlation': None, 'available': False}
        
        if 'volume' not in data.columns or 'price' not in data.columns:
            return result
        
        volumes = data['volume'].values
        prices = data['price'].values
        
        if len(volumes) < 20:
            return result
        
        price_changes = np.diff(prices)
        volume_changes = np.diff(volumes)
        
        if len(price_changes) > 0 and np.std(price_changes) > 0 and np.std(volume_changes) > 0:
            correlation = np.corrcoef(price_changes, volume_changes[0:len(price_changes)])[0, 1]
            if not np.isfinite(correlation):
                return result
            result['correlation'] = round(correlation, 3)
            result['available'] = True
            result['healthy'] = False
            
            if correlation > 0.3:
                result['healthy'] = True
        
        return result


class SentimentCycleAnalyzer:
    """市场情绪周期分析器"""
    
    def analyze(self, market_data: Optional[Dict] = None) -> Dict:
        """
        分析市场情绪周期
        
        核心指标：
        - 恐惧贪婪指数
        - 连板高度
        - 涨停家数/跌停家数
        - 两市成交额
        - 北向资金
        """
        result = {
            'score': None,
            'available': False,
            'status': 'unavailable',
            'signals': [],
            'details': {'data_source': None, 'as_of': None, 'evidence_count': None}
        }
        
        if not isinstance(market_data, dict):
            result['reason'] = '没有市场情绪观测数据'
            return result

        required_fields = (
            'up_ratio', 'avg_change_pct', 'volume_ratio_vs_ma5', 'limit_up_count',
            'limit_down_count', 'max_limit_streak', 'total_amount', 'ma5_amount',
        )
        data_source = market_data.get('data_source')
        as_of = market_data.get('as_of')
        evidence_count = market_data.get('evidence_count')
        missing = [field for field in required_fields if market_data.get(field) is None]
        if not data_source or not as_of or not evidence_count or missing:
            result['reason'] = '市场情绪指标或来源时点/证据凭证不全'
            result['details'].update({
                'data_source': data_source, 'as_of': as_of,
                'evidence_count': evidence_count, 'missing_fields': missing,
            })
            return result
        try:
            values = {field: float(market_data[field]) for field in required_fields}
            evidence_count = int(evidence_count)
        except (TypeError, ValueError, OverflowError):
            result['reason'] = '市场情绪指标不是有效数值'
            return result
        if evidence_count <= 0 or not all(np.isfinite(value) for value in values.values()):
            result['reason'] = '市场情绪指标或证据数量无效'
            return result
        if (not 0 <= values['up_ratio'] <= 1 or values['volume_ratio_vs_ma5'] < 0
                or values['limit_up_count'] < 0 or values['limit_down_count'] < 0
                or values['max_limit_streak'] < 0 or values['total_amount'] <= 0
                or values['ma5_amount'] <= 0):
            result['reason'] = '市场情绪指标超出有效范围'
            return result
        if any(not values[key].is_integer() for key in ('limit_up_count', 'limit_down_count', 'max_limit_streak')):
            result['reason'] = '涨跌停家数或连板高度不是整数观测'
            return result
        market_data = {**market_data, **values}
        
        try:
            fear_greed = self._calculate_fear_greed_index(market_data)
            result['details']['fear_greed_index'] = fear_greed
            
            limit_analysis = self._analyze_limit_boards(market_data)
            result['details']['limit_analysis'] = limit_analysis
            
            volume_analysis = self._analyze_market_volume(market_data)
            result['details']['volume_analysis'] = volume_analysis
            
            north_flow = market_data.get('north_flow', {})
            result['details']['north_flow'] = north_flow
            
            cycle_phase = self._determine_cycle_phase(
                fear_greed, limit_analysis, volume_analysis
            )
            result['details']['cycle_phase'] = cycle_phase
            
            score = 50.0
            
            if fear_greed['index'] > 70:
                score -= 15
                result['signals'].append(f"⚠️ 市场贪婪({fear_greed['index']})")
            elif fear_greed['index'] < 30:
                score += 15
                result['signals'].append(f"🔥 市场恐惧({fear_greed['index']}),可能见底")
            elif 40 <= fear_greed['index'] <= 60:
                score += 5
                result['signals'].append(f"市场情绪中性({fear_greed['index']})")
            
            max_streak = limit_analysis.get('max_streak', 0)
            if max_streak >= 7:
                score += 10
                result['signals'].append(f"🔥 连板高度{max_streak}板,情绪高涨")
            elif max_streak <= 3:
                score -= 10
                result['signals'].append(f"连板高度仅{max_streak}板,情绪低迷")
            
            limit_up_count = limit_analysis.get('limit_up_count', 0)
            limit_down_count = limit_analysis.get('limit_down_count', 0)
            if limit_up_count > 100:
                score += 10
                result['signals'].append(f"涨停{limit_up_count}家,赚钱效应好")
            elif limit_down_count > 50:
                score -= 15
                result['signals'].append(f"⚠️ 跌停{limit_down_count}家,亏钱效应")
            
            north_net = north_flow.get('net_buy') if isinstance(north_flow, dict) else None
            if north_net is not None:
                try:
                    north_net = float(north_net)
                except (TypeError, ValueError, OverflowError):
                    north_net = None
            if north_net is not None and np.isfinite(north_net):
                if north_net > 50:
                    score += 10
                    result['signals'].append(f"🔥 北向净买入{north_net:.0f}亿")
                elif north_net < -50:
                    score -= 10
                    result['signals'].append(f"⚠️ 北向净卖出{abs(north_net):.0f}亿")
            
            if cycle_phase == 'bottom':
                score += 15
                result['signals'].append('市场周期:底部区域')
            elif cycle_phase == 'rising':
                score += 10
                result['signals'].append('市场周期:上升期')
            elif cycle_phase == 'top':
                score -= 15
                result['signals'].append('⚠️ 市场周期:顶部区域')
            elif cycle_phase == 'falling':
                score -= 10
                result['signals'].append('市场周期:下降期')
            
            result['score'] = max(0, min(100, score))
            result['available'] = True
            result['status'] = 'available'
            result['details'].update({
                'data_source': data_source, 'as_of': as_of,
                'evidence_count': evidence_count,
            })
            
        except Exception as e:
            logger.error(f"情绪周期分析错误: {e}")
            result.update({'score': None, 'available': False, 'status': 'unavailable', 'reason': str(e)})
        
        return result
    
    def _calculate_fear_greed_index(self, market_data: Dict) -> Dict:
        """计算恐惧贪婪指数 (0-100)"""
        index = 50
        factors = {}
        
        up_ratio = market_data.get('up_ratio', 0.5)
        factors['up_ratio'] = up_ratio
        index += (up_ratio - 0.5) * 40
        
        avg_change = market_data.get('avg_change_pct', 0)
        factors['avg_change'] = avg_change
        index += avg_change * 5
        
        volume_ratio = market_data.get('volume_ratio_vs_ma5', 1.0)
        factors['volume_ratio'] = volume_ratio
        if volume_ratio > 1.2:
            index += 10
        elif volume_ratio < 0.8:
            index -= 10
        
        index = max(0, min(100, index))
        
        if index >= 75:
            emotion = '极度贪婪'
        elif index >= 55:
            emotion = '贪婪'
        elif index >= 45:
            emotion = '中性'
        elif index >= 25:
            emotion = '恐惧'
        else:
            emotion = '极度恐惧'
        
        return {
            'index': round(index, 1),
            'emotion': emotion,
            'factors': factors
        }
    
    def _analyze_limit_boards(self, market_data: Dict) -> Dict:
        """分析涨跌停情况"""
        return {
            'limit_up_count': market_data.get('limit_up_count', 0),
            'limit_down_count': market_data.get('limit_down_count', 0),
            'max_streak': market_data.get('max_limit_streak', 0),
            'natural_limit_up': market_data.get('natural_limit_up', 0),
            'broken_limit_up': market_data.get('broken_limit_up', 0)
        }
    
    def _analyze_market_volume(self, market_data: Dict) -> Dict:
        """分析两市成交额"""
        total_amount = market_data.get('total_amount', 0)
        ma5_amount = market_data.get('ma5_amount', total_amount)
        
        volume_ratio = total_amount / ma5_amount if ma5_amount > 0 else 1.0
        
        if total_amount > 15000:
            level = '极度活跃'
        elif total_amount > 10000:
            level = '活跃'
        elif total_amount > 7000:
            level = '正常'
        else:
            level = '低迷'
        
        return {
            'total_amount_yi': round(total_amount / 100000000, 1) if total_amount > 1e8 else total_amount,
            'volume_ratio': round(volume_ratio, 2),
            'level': level
        }
    
    def _determine_cycle_phase(self, fear_greed: Dict, 
                                limit_analysis: Dict,
                                volume_analysis: Dict) -> str:
        """判断市场周期阶段"""
        fg_index = fear_greed['index']
        max_streak = limit_analysis.get('max_streak', 0)
        volume_ratio = volume_analysis.get('volume_ratio', 1.0)
        
        if fg_index < 25 and max_streak <= 3:
            return 'bottom'
        elif fg_index < 50 and volume_ratio > 1.1:
            return 'rising'
        elif fg_index > 75 and max_streak >= 6:
            return 'top'
        elif fg_index > 50 and volume_ratio < 0.9:
            return 'falling'
        else:
            return 'consolidation'


class CapitalFlowAnalyzer:
    """资金流向分析器 - 接入真实Tushare/东方财富资金流向数据"""

    _moneyflow_cache: Dict = {}  # class-level cache: {stock_code: (timestamp, DataFrame)}
    _tushare_pro = None
    _tushare_token: Optional[str] = None
    _last_api_call: float = 0

    @classmethod
    def _get_tushare_pro(cls):
        """懒加载 Tushare Pro API"""
        if os.environ.get('TUSHARE_ENABLED', '1').strip().lower() in {'0', 'false', 'no', 'off', 'disabled'}:
            logger.debug("Tushare数据请求暂时关闭 (TUSHARE_ENABLED=0)")
            return None
        if cls._tushare_pro is not None:
            return cls._tushare_pro
        try:
            import tushare as ts
        except ImportError:
            logger.debug("Tushare未安装")
            return None
        if cls._tushare_token is None:
            import json
            config_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                       'config', 'tushare_config.json')
            try:
                with open(config_path, 'r', encoding='utf-8') as f:
                    config = json.load(f)
                cls._tushare_token = config.get('tushare', {}).get('token', '')
            except Exception:
                cls._tushare_token = ''
        if not cls._tushare_token:
            logger.debug("Tushare Token未配置")
            return None
        try:
            import tushare as ts
            cls._tushare_pro = ts.pro_api(cls._tushare_token)
            return cls._tushare_pro
        except Exception as e:
            logger.warning(f"Tushare Pro API初始化失败: {e}")
            return None

    @staticmethod
    def _to_ts_code(stock_code: str) -> str:
        """股票代码转Tushare格式: 000001 -> 000001.SZ"""
        code = stock_code.strip().split('.')[0]
        if code.startswith(('6',)):
            return f"{code}.SH"
        return f"{code}.SZ"

    @staticmethod
    def _as_date(value):
        if value is None:
            return None
        try:
            parsed = pd.to_datetime(value, errors="coerce")
            if pd.isna(parsed):
                return None
            return pd.Timestamp(parsed).date()
        except (TypeError, ValueError, OverflowError):
            return None

    @classmethod
    def _review_as_of_date(cls, data):
        try:
            values = data.get("timestamps") if hasattr(data, "get") else None
            if values is None:
                return None
            parsed = pd.to_datetime(values, errors="coerce")
            parsed = parsed.dropna() if isinstance(parsed, pd.Series) else pd.DatetimeIndex(parsed).dropna()
            return cls._as_date(parsed.max()) if len(parsed) else None
        except (TypeError, ValueError, OverflowError):
            return None

    @classmethod
    def _filter_flow_window(cls, df, as_of, *, max_age_days=15, limit=None):
        if df is None or df.empty or "trade_date" not in df.columns:
            return None
        anchor = cls._as_date(as_of)
        if anchor is None:
            return None
        dates = pd.to_datetime(df["trade_date"].astype(str), errors="coerce")
        cutoff = anchor - timedelta(days=max(1, int(max_age_days)))
        valid = dates.notna() & dates.dt.date.le(anchor) & dates.dt.date.ge(cutoff)
        result = df.loc[valid].copy()
        if result.empty:
            return None
        result["_flow_date_sort"] = dates.loc[valid]
        result = result.sort_values("_flow_date_sort", ascending=False).drop(columns=["_flow_date_sort"])
        if limit is not None:
            result = result.head(max(1, int(limit)))
        if "source" in result.columns and not result.empty:
            latest_source = result.iloc[0].get("source")
            if latest_source:
                result = result.loc[result["source"].eq(latest_source)].copy()
        return result.reset_index(drop=True) if not result.empty else None

    def _fetch_tushare_moneyflow(
        self, stock_code: str, days: int = 20, *, as_of=None, max_age_days: int = 15
    ) -> Optional[pd.DataFrame]:
        """Fetch only observations within the requested review date window."""
        import time as _time

        anchor = self._as_date(as_of) or _cn_now().date()
        cache_key = (stock_code, anchor.isoformat(), int(days), int(max_age_days))
        now = _time.time()
        if cache_key in self._moneyflow_cache:
            ts_cached, df_cached = self._moneyflow_cache[cache_key]
            if now - ts_cached < 3600:
                return df_cached

        try:
            from data_store.source_rights_gate import require_source_rights

            require_source_rights(
                "tushare_pro", "sentiment", "current_review", frequency="1d"
            )
        except Exception as e:  # noqa: BLE001 — do not fetch a source without current-review approval
            logger.debug(f"Tushare moneyflow blocked by source-rights gate: {e}")
            return None

        pro = self._get_tushare_pro()
        if pro is None:
            return None

        elapsed = now - self.__class__._last_api_call
        if elapsed < 0.3:
            _time.sleep(0.3 - elapsed)

        ts_code = self._to_ts_code(stock_code)
        end_date = anchor.strftime("%Y%m%d")
        start_date = (anchor - timedelta(days=max(1, int(max_age_days)))).strftime("%Y%m%d")
        try:
            self.__class__._last_api_call = _time.time()
            df = pro.moneyflow(ts_code=ts_code, start_date=start_date, end_date=end_date)
            df = self._filter_flow_window(df, anchor, max_age_days=max_age_days, limit=days)
            self._moneyflow_cache[cache_key] = (_time.time(), df)
            return df
        except Exception as e:
            logger.debug(f"Tushare moneyflow fetch failed ({ts_code}): {e}")
        self._moneyflow_cache[cache_key] = (_time.time(), None)
        return None


    def _fetch_db_moneyflow(
        self, stock_code: str, days: int = 20, *, as_of=None, max_age_days: int = 15
    ) -> Optional[pd.DataFrame]:
        """Read one consistent provider's verified rows within the review window."""
        try:
            from data_store import market_snapshot_repo
            ts_code = self._to_ts_code(stock_code)
            df = market_snapshot_repo.get_flow_by_code(ts_code, limit=max(1, int(days)))
            if df is not None and not df.empty and "source" in df.columns:
                source_ids = df["source"].fillna("").astype(str).str.casefold()
                pingan = source_ids.eq("pingan_terminal")
                if pingan.any():
                    from data_store.pingan_capital_flow_source import require_current_review_access

                    require_current_review_access()
                    verified_dates = market_snapshot_repo.get_verified_pingan_flow_keys(ts_code)
                    verified_dates = {str(value) for value in verified_dates}
                    df = df.loc[~pingan | df["trade_date"].astype(str).isin(verified_dates)]
                eastmoney = source_ids.eq("eastmoney")
                if eastmoney.any():
                    try:
                        from data_store.source_rights_gate import require_source_rights

                        require_source_rights(
                            "eastmoney", "sentiment", "current_review", frequency="1d"
                        )
                    except Exception as e:  # noqa: BLE001 — cached rows still require an authorized use
                        logger.debug(f"Eastmoney moneyflow blocked by source-rights gate: {e}")
                        df = df.loc[~eastmoney]
                known_sources = {"pingan_terminal", "eastmoney"}
                df = df.loc[df["source"].fillna("").astype(str).str.casefold().isin(known_sources)]
            df = self._filter_flow_window(
                df, as_of or _cn_now().date(), max_age_days=max_age_days, limit=days
            )
        except Exception as e:  # noqa: BLE001
            logger.debug(f"market_flow_daily read failed ({stock_code}): {e}")
            return None
        if df is None or df.empty:
            return None
        df = df.copy()
        df["net_mf_amount"] = df["net_amount"]
        return df


    def _fetch_eastmoney_capital_flow(self, stock_code: str, *, as_of=None, max_age_days: int = 15) -> Optional[Dict]:
        """东方财富资金流向数据回退"""
        try:
            from data_store.source_rights_gate import require_source_rights

            require_source_rights(
                "eastmoney", "sentiment", "current_review", frequency="1d"
            )
            from analysis.investor_sentiment import InvestorSentimentAnalyzer
            analyzer = InvestorSentimentAnalyzer(stock_code)
            cf = analyzer.get_capital_flow(review_day=as_of, max_age_days=max_age_days)
            if not cf:
                return None
            try:
                main_inflow = float(cf.get('main_inflow'))
            except (TypeError, ValueError, OverflowError):
                return None
            if not math.isfinite(main_inflow):
                return None
            flow_date = self._as_date(cf.get('date') or cf.get('trade_date'))
            anchor = self._as_date(as_of) or _cn_now().date()
            if flow_date is None or flow_date > anchor or (anchor - flow_date).days > max_age_days:
                return None
            return {
                'super_large_net': cf.get('super_large_inflow'),
                'large_net': cf.get('large_inflow'),
                'medium_net': cf.get('medium_inflow'),
                'small_net': cf.get('small_inflow'),
                'main_net_inflow': main_inflow,
                'retail_net_inflow': cf.get('retail_inflow'),
                'data_as_of': flow_date.isoformat(),
                'data_source': cf.get('source_id') or cf.get('data_source') or 'eastmoney',
                'source_url': cf.get('source_url'),
                'main_flow_basis': cf.get('flow_basis') or cf.get('order_size_basis'),
                'order_size_basis': cf.get('order_size_basis'),
                'investor_identity_observed': False,
                'formal_usable_for_prediction': False,
            }
        except Exception as e:
            logger.debug(f"东方财富资金流向获取失败({stock_code}): {e}")
            return None

    def analyze(self, stock_code: str, historical_data: pd.DataFrame) -> Dict:
        """
        分析资金流向

        数据来源优先级: 本地资金流快照 > Tushare moneyflow > 东方财富API。
        都不可用时本维度跳过，不从价格和成交量合成资金流。
        """
        result = {
            'score': None,
            'signals': [],
            'details': {'available': False, 'skipped': True, 'data_source': 'unavailable'}
        }

        if historical_data is None or len(historical_data) < 5:
            return result

        try:
            as_of = self._review_as_of_date(historical_data)
            if as_of is None:
                return result
            order_analysis = self._analyze_order_sizes(stock_code, historical_data, as_of=as_of)
            result['details']['order_analysis'] = order_analysis
            if not order_analysis.get('available'):
                result['signals'].append('资金流接口无可用权限或数据，本维度已跳过')
                return result

            continuity = self._analyze_main_force_continuity(
                stock_code, historical_data, as_of=as_of, source=order_analysis.get('data_source'),
            )
            result['details']['continuity'] = continuity

            retail_ratio = self._estimate_retail_ratio(order_analysis)
            result['details']['retail_ratio'] = retail_ratio
            result['details']['data_source'] = order_analysis.get('data_source', 'unavailable')
            result['details']['available'] = True
            result['details']['skipped'] = False

            score = 50.0

            # 资金口径:各来源均已折算为元(见下)
            main_net = order_analysis.get('main_net_inflow')
            if not isinstance(main_net, (int, float)) or not math.isfinite(float(main_net)):
                result['details']['available'] = False
                result['signals'].append('资金流主指标缺失，本维度已跳过')
                return result
            main_net = float(main_net)
            if order_analysis.get('main_flow_basis') == 'large_order_net_proxy':
                flow_label = '大单分类资金流代理'
            elif order_analysis.get('order_size_basis') == 'provider_order_size_net_proxy':
                flow_label = '订单规模分类资金流代理'
            else:
                flow_label = '资金流代理'

            # 资金口径统一为「元」:market_flow_daily ×1e4 / tushare ×1e3 / 东财 / 合成估算
            # (合成 = 成交额×系数,本就是元级)均已折算为元,故阈值与文案对所有来源统一,
            # 避免「大幅净流入60.7万」这类阈值与单位错配(合成旧阈值 5000 远低于元级数值,
            # 几乎必判大幅,而文案 ÷1e4 又显示成小额「万」)。阈值: 5000万=大幅, 1000万=中等。
            thresh_high = 50000000   # 5000万
            thresh_low = 10000000    # 1000万
            def _fmt(v): return f"{abs(v)/100000000:.2f}亿" if abs(v) >= 100000000 else f"{abs(v)/10000:.0f}万"

            if main_net > thresh_high:
                score += 25
                result['signals'].append(f'🔥 {flow_label}大幅净流入{_fmt(main_net)}')
            elif main_net > thresh_low:
                score += 15
                result['signals'].append(f'{flow_label}净流入{_fmt(main_net)}')
            elif main_net < -thresh_high:
                score -= 25
                result['signals'].append(f'🚨 {flow_label}大幅净流出{_fmt(main_net)}')
            elif main_net < -thresh_low:
                score -= 15
                result['signals'].append(f'⚠️ {flow_label}净流出{_fmt(main_net)}')

            if continuity.get('available') and continuity.get('consecutive_inflow_days', 0) >= 5:
                score += 20
                result['signals'].append(f"🔥 连续{continuity['consecutive_inflow_days']}日{flow_label}净流入")
            elif continuity.get('available') and continuity.get('consecutive_outflow_days', 0) >= 5:
                score -= 20
                result['signals'].append(f"🚨 连续{continuity['consecutive_outflow_days']}日{flow_label}净流出")

            if retail_ratio is not None and retail_ratio > 70:
                score -= 15
                result['signals'].append(f'⚠️ 小单分类成交额代理占比偏高({retail_ratio:.0f}%)')
            elif retail_ratio is not None and retail_ratio < 30:
                score += 10
                result['signals'].append(f'大/超大单分类成交额代理占比偏高({100-retail_ratio:.0f}%)')

            result['score'] = max(0, min(100, score))

        except Exception as e:
            logger.error(f"资金流向分析错误: {e}")
            result['error'] = str(e)

        return result

    def _analyze_order_sizes(self, stock_code: str, data: pd.DataFrame, *, as_of=None) -> Dict:
        """分析不同大小订单 - 优先真实数据"""
        default = {
            'super_large_net': None,
            'large_net': None,
            'medium_net': None,
            'small_net': None,
            'main_net_inflow': None,
            'retail_net_inflow': None,
            'data_source': None,
            'available': False,
        }

        anchor = self._as_date(as_of) or self._review_as_of_date(data)
        if anchor is None:
            return default

        pending_partial = None
        pending_partial_day = None
        # Use the latest verified local observation no later than the review anchor.
        dfb = self._fetch_db_moneyflow(stock_code, days=20, as_of=anchor, max_age_days=15)
        if dfb is not None and not dfb.empty:
            latest = dfb.iloc[0]
            pingan_proxy = latest.get('source') == 'pingan_terminal'
            flow_date = self._as_date(latest.get('trade_date'))
            if flow_date is None or flow_date > anchor or (anchor - flow_date).days > 15:
                dfb = None
            if dfb is not None:
                def _f(v):
                    try:
                        value = float(v)
                        return value if math.isfinite(value) else None
                    except (TypeError, ValueError, OverflowError):
                        return None

                large = _f(latest.get('buy_lg_amount'))
                super_large = _f(latest.get('buy_elg_amount'))
                medium = _f(latest.get('buy_md_amount'))
                small = _f(latest.get('buy_sm_amount'))
                if large is not None and (pingan_proxy or super_large is not None) and latest.get('source'):
                    result = dict(default)
                    result['super_large_net'] = None if pingan_proxy else super_large * 1e4
                    result['large_net'] = large * 1e4
                    result['medium_net'] = medium * 1e4 if medium is not None else None
                    result['small_net'] = small * 1e4 if small is not None else None
                    result['main_net_inflow'] = result['large_net'] if pingan_proxy else result['super_large_net'] + result['large_net']
                    if pingan_proxy:
                        result['main_flow_basis'] = 'large_order_net_proxy'
                    result['retail_net_inflow'] = (
                        result['medium_net'] + result['small_net']
                        if result['medium_net'] is not None and result['small_net'] is not None else None
                    )
                    result['data_source'] = latest.get('source')
                    result['data_as_of'] = flow_date.isoformat()
                    result['available'] = True
                    result['source_url'] = latest.get('source_url')
                    if pingan_proxy and result['super_large_net'] is None:
                        # Keep this real but partial PingAn observation as a fallback.
                        # Continue so a same/newer complete provider observation can
                        # supply its own coherent bucket set; never merge sources.
                        pending_partial = result
                        pending_partial_day = flow_date
                    else:
                        return result

        # 1) Tushare moneyflow (优先)
        df = self._fetch_tushare_moneyflow(stock_code, days=20, as_of=anchor, max_age_days=15)
        if df is not None and not df.empty:
            latest = df.iloc[0]  # 最新一天
            # Tushare 金额单位为千元。主力所需字段缺失时拒绝该条来源，不以0补齐。
            def _money(key):
                try:
                    value = float(latest.get(key))
                    return value if math.isfinite(value) else None
                except (TypeError, ValueError, OverflowError):
                    return None

            buy_elg, sell_elg = _money('buy_elg_amount'), _money('sell_elg_amount')
            buy_lg, sell_lg = _money('buy_lg_amount'), _money('sell_lg_amount')
            if all(value is not None for value in (buy_elg, sell_elg, buy_lg, sell_lg)):
                result = dict(default)
                result['super_large_net'] = (buy_elg - sell_elg) * 1000
                result['large_net'] = (buy_lg - sell_lg) * 1000
                result['main_net_inflow'] = result['super_large_net'] + result['large_net']
                buy_md, sell_md = _money('buy_md_amount'), _money('sell_md_amount')
                buy_sm, sell_sm = _money('buy_sm_amount'), _money('sell_sm_amount')
                if all(value is not None for value in (buy_md, sell_md, buy_sm, sell_sm)):
                    result['medium_net'] = (buy_md - sell_md) * 1000
                    result['small_net'] = (buy_sm - sell_sm) * 1000
                    result['retail_net_inflow'] = result['medium_net'] + result['small_net']
                    result['main_turnover'] = (buy_elg + sell_elg + buy_lg + sell_lg) * 1000
                    result['retail_turnover'] = (buy_md + sell_md + buy_sm + sell_sm) * 1000
                result['data_source'] = 'tushare'
                result['data_as_of'] = str(latest.get('trade_date') or '')
                result['available'] = True
                tushare_day = self._as_date(result['data_as_of'])
                if pending_partial_day is None or (tushare_day is not None and tushare_day >= pending_partial_day):
                    return result

        # 2) 东方财富回退
        em = self._fetch_eastmoney_capital_flow(stock_code, as_of=anchor, max_age_days=15)
        if em:
            em_day = self._as_date(em.get('data_as_of') or em.get('trade_date'))
            if pending_partial_day is None or (em_day is not None and em_day >= pending_partial_day):
                em['available'] = True
                return em

        from data_store.market_data_service import acquire_dataset

        batch = acquire_dataset(
            "capital_flow", {"code": stock_code, "trade_date": anchor.isoformat()},
            source_order=["eastmoney_efinance"],
        )
        if batch["records"]:
            valid_rows = []
            cutoff = anchor - timedelta(days=15)
            for candidate in batch["records"]:
                row_day = self._as_date(candidate.get("trade_date"))
                if row_day is None or row_day > anchor or row_day < cutoff:
                    continue
                if pending_partial_day is not None and row_day < pending_partial_day:
                    continue
                try:
                    amount = float(candidate.get("net_flow_amount_cny"))
                except (TypeError, ValueError, OverflowError):
                    continue
                if math.isfinite(amount):
                    valid_rows.append((row_day, candidate, amount))
            if valid_rows:
                row_day, row, net_amount = max(valid_rows, key=lambda item: item[0])
                def _cny(key):
                    try:
                        value = float(row.get(key))
                    except (TypeError, ValueError, OverflowError):
                        return None
                    return value if math.isfinite(value) else None

                super_large = _cny("buy_super_large_net_cny")
                large = _cny("buy_large_net_cny")
                medium = _cny("buy_medium_net_cny")
                small = _cny("buy_small_net_cny")
                has_all_buckets = all(value is not None for value in (super_large, large, medium, small))
                return {
                    **default, "available": True,
                    "main_net_inflow": net_amount,
                    "super_large_net": super_large,
                    "large_net": large,
                    "medium_net": medium,
                    "small_net": small,
                    "retail_net_inflow": medium + small if medium is not None and small is not None else None,
                    "data_source": row.get("source_id"), "data_as_of": row_day.isoformat(),
                    "main_flow_basis": row.get("flow_basis") or row.get("method"),
                    "order_size_basis": "provider_order_size_net_proxy" if has_all_buckets else None,
                    "source_url": row.get("source_url"),
                    "investor_identity_observed": False,
                    "formal_usable_for_prediction": False,
                }

        # The adapter/archive contract is append-only. If online acquisition is
        # temporarily unavailable, a recent validated Eastmoney row may be used
        # only when it is not older than the pending PingAn observation.
        try:
            from data_store.external_moneyflow_repo import get_eastmoney_order_size_observation

            archived = get_eastmoney_order_size_observation(
                stock_code, anchor.isoformat(), max_age_days=15
            )
        except Exception:
            archived = None
        if archived:
            archived_day = self._as_date(archived.get("data_as_of"))
            if (archived_day is not None and
                    (pending_partial_day is None or archived_day >= pending_partial_day)):
                return {
                    **default,
                    "available": True,
                    "main_net_inflow": archived["main_net_cny"],
                    "super_large_net": archived["super_large_net_cny"],
                    "large_net": archived["large_net_cny"],
                    "medium_net": archived["medium_net_cny"],
                    "small_net": archived["small_net_cny"],
                    "retail_net_inflow": archived["medium_net_cny"] + archived["small_net_cny"],
                    "data_source": archived["source_id"],
                    "data_as_of": archived_day.isoformat(),
                    "main_flow_basis": archived["method"],
                    "order_size_basis": "provider_order_size_net_proxy",
                    "source_url": archived["source_url"],
                    "investor_identity_observed": False,
                    "formal_usable_for_prediction": False,
                }
        if pending_partial is not None:
            return pending_partial
        return default

    def _analyze_main_force_continuity(self, stock_code: str, data: pd.DataFrame, *, as_of=None, source=None) -> Dict:
        """Measure a contiguous, single-provider run ending on the review anchor."""
        result = {
            'consecutive_inflow_days': None,
            'consecutive_outflow_days': None,
            'trend': 'unknown',
            'available': False,
        }

        anchor = self._as_date(as_of) or self._review_as_of_date(data)
        if anchor is None:
            return result

        if source == 'tushare':
            df = self._fetch_tushare_moneyflow(stock_code, days=20, as_of=anchor, max_age_days=15)
        elif source in (None, 'pingan_terminal', 'eastmoney'):
            df = self._fetch_db_moneyflow(stock_code, days=20, as_of=anchor, max_age_days=15)
        else:
            return result
        if df is None or df.empty or 'trade_date' not in df:
            return result
        if source != 'tushare':
            if 'source' not in df:
                return result
            source = source or df.iloc[0]['source']
            if not df['source'].eq(source).all():
                return result
        if source == 'pingan_terminal' and 'buy_lg_amount' in df:
            amounts = pd.to_numeric(df['buy_lg_amount'], errors='coerce')
        elif source in ('tushare', 'eastmoney'):
            if source == 'tushare':
                fields = ('buy_elg_amount', 'sell_elg_amount', 'buy_lg_amount', 'sell_lg_amount')
                if any(field not in df for field in fields):
                    return result
                buy_elg, sell_elg, buy_lg, sell_lg = (pd.to_numeric(df[field], errors='coerce') for field in fields)
                amounts = buy_elg - sell_elg + buy_lg - sell_lg
            else:
                if any(field not in df for field in ('buy_elg_amount', 'buy_lg_amount')):
                    return result
                amounts = pd.to_numeric(df['buy_elg_amount'], errors='coerce') + pd.to_numeric(df['buy_lg_amount'], errors='coerce')
        else:
            return result
        from data_store.official_calendar import calendar_rows

        dates = [self._as_date(value) for value in df['trade_date']]
        if dates[0] != anchor:
            return result
        try:
            sessions, _ = calendar_rows((anchor - timedelta(days=15)).isoformat(), anchor.isoformat())
        except (OSError, TypeError, ValueError, KeyError):
            return result
        numeric_flows = []
        for flow_day, session, amount in zip(dates, (day for day, opened in reversed(sessions) if opened), amounts):
            if flow_day is None or flow_day > anchor or flow_day.strftime('%Y%m%d') != session or pd.isna(amount) or not np.isfinite(amount):
                break
            numeric_flows.append(amount)
        if len(numeric_flows) >= 3:
            result['available'] = True
            result['trend'] = 'neutral'
            inflow_days = 0
            outflow_days = 0
            # df已按trade_date降序排列, iloc[0]是最新
            for net_mf in numeric_flows:
                if net_mf > 0:
                    if outflow_days == 0:
                        inflow_days += 1
                    else:
                        break
                elif net_mf < 0:
                    if inflow_days == 0:
                        outflow_days += 1
                    else:
                        break
                else:
                    break
            result['consecutive_inflow_days'] = inflow_days
            result['consecutive_outflow_days'] = outflow_days
            if inflow_days >= 3:
                result['trend'] = 'inflow'
            elif outflow_days >= 3:
                result['trend'] = 'outflow'
            return result

        return result

    def _estimate_retail_ratio(self, order_analysis: Dict) -> float:
        """计算供应商小单分类成交额占比代理，不识别真实投资者身份。"""
        # 真实数据: 用成交额(买+卖)占比, 因为净额四类加总恒为0
        main_turnover = order_analysis.get('main_turnover', 0)
        retail_turnover = order_analysis.get('retail_turnover', 0)
        total_turnover = main_turnover + retail_turnover
        if total_turnover > 0:
            return retail_turnover / total_turnover * 100

        return None


class PatternDetector:
    """K线形态识别器"""
    
    def detect_all(self, historical_data: pd.DataFrame) -> Dict:
        """
        检测所有K线形态
        
        支持形态：
        - 杯柄形态
        - 头肩底
        - 双底/W底
        - 突破回踩
        - 三角形整理
        - 楔形
        """
        result = {
            'score': None,
            'available': False,
            'data_status': 'unavailable',
            'error': None,
            'signals': [],
            'patterns': [],
            'details': {}
        }
        
        if historical_data is None or len(historical_data) < 60:
            result['error'] = '形态识别至少需要60根有效日线'
            return result
        
        try:
            close = pd.to_numeric(historical_data['close'], errors='coerce').to_numpy(dtype=float)
            high = pd.to_numeric(historical_data['high'], errors='coerce').to_numpy(dtype=float)
            low = pd.to_numeric(historical_data['low'], errors='coerce').to_numpy(dtype=float)
            volume = pd.to_numeric(historical_data['volume'], errors='coerce').to_numpy(dtype=float)
            if not all(np.isfinite(values).all() for values in (close, high, low, volume)):
                result['error'] = '形态识别输入含空值或非有限值'
                return result
            if (close <= 0).any() or (high <= 0).any() or (low <= 0).any() or (volume < 0).any():
                result['error'] = '形态识别输入包含无效价格或成交量'
                return result
            
            cup_handle = self._detect_cup_and_handle(close, volume)
            if cup_handle['detected']:
                result['patterns'].append(cup_handle)
                result['signals'].append(f"🔥 杯柄形态(置信度{cup_handle['confidence']}%)")
            
            head_shoulders = self._detect_head_shoulders_bottom(close, low)
            if head_shoulders['detected']:
                result['patterns'].append(head_shoulders)
                result['signals'].append(f"🔥 头肩底形态(置信度{head_shoulders['confidence']}%)")
            
            double_bottom = self._detect_double_bottom(close, low)
            if double_bottom['detected']:
                result['patterns'].append(double_bottom)
                result['signals'].append(f"🔥 双底/W底形态(置信度{double_bottom['confidence']}%)")
            
            breakout_pullback = self._detect_breakout_pullback(close, high, volume)
            if breakout_pullback['detected']:
                result['patterns'].append(breakout_pullback)
                result['signals'].append(f"突破回踩确认(置信度{breakout_pullback['confidence']}%)")
            
            triangle = self._detect_triangle(close, high, low)
            if triangle['detected']:
                result['patterns'].append(triangle)
                result['signals'].append(f"三角形整理({triangle['type']})")
            
            if not result['patterns']:
                result['available'] = True
                result['data_status'] = 'no_detected_pattern'
                result['status'] = 'no_detected_pattern'
                result['details']['pattern_count'] = 0
                result['reason'] = '已扫描有效日线，未发现支持的形态；不生成中性默认分'
                return result

            score = 50.0
            for pattern in result['patterns']:
                confidence = pattern.get('confidence')
                if confidence is None or isinstance(confidence, bool):
                    result['score'] = None
                    result['available'] = False
                    result['data_status'] = 'unavailable'
                    result['error'] = '检测到形态但缺少置信度，不能打分'
                    return result
                confidence = float(confidence)
                if not np.isfinite(confidence):
                    result['score'] = None
                    result['available'] = False
                    result['data_status'] = 'unavailable'
                    result['error'] = '形态置信度不是有限值，不能打分'
                    return result
                pattern_type = pattern.get('type', '')
                
                if '杯柄' in pattern_type or '头肩底' in pattern_type:
                    score += confidence * 0.3
                elif '双底' in pattern_type or '突破回踩' in pattern_type:
                    score += confidence * 0.25
                else:
                    score += confidence * 0.15
            
            result['score'] = max(0, min(100, score))
            result['available'] = True
            result['data_status'] = 'available'
            result.pop('error', None)
            result['details']['pattern_count'] = len(result['patterns'])
            
        except Exception as e:
            logger.error(f"形态识别错误: {e}")
            result['score'] = None
            result['available'] = False
            result['data_status'] = 'unavailable'
            result['error'] = str(e)
        
        return result
    
    def _detect_cup_and_handle(self, close: np.ndarray, volume: np.ndarray,
                                min_cup_length: int = 30) -> Dict:
        """检测杯柄形态"""
        result = {
            'detected': False,
            'type': '杯柄形态',
            'confidence': 0
        }
        
        if len(close) < min_cup_length + 10:
            return result
        
        cup_data = close[-min_cup_length-10:-10]
        handle_data = close[-10:]
        
        cup_high_idx = np.argmax(cup_data)
        cup_low_idx = np.argmin(cup_data)
        
        if cup_low_idx > cup_high_idx:
            left_rim = cup_data[0]
            right_rim = cup_data[-1]
            cup_bottom = cup_data[cup_low_idx]
            
            rim_diff = abs(left_rim - right_rim) / left_rim
            cup_depth = (left_rim - cup_bottom) / left_rim
            
            if rim_diff < 0.05 and 0.12 <= cup_depth <= 0.35:
                handle_high = np.max(handle_data)
                handle_low = np.min(handle_data)
                handle_depth = (handle_high - handle_low) / handle_high
                
                if handle_depth < cup_depth * 0.5:
                    result['detected'] = True
                    result['confidence'] = int(70 + (0.05 - rim_diff) * 200 + (0.35 - cup_depth) * 50)
                    result['confidence'] = min(95, result['confidence'])
        
        return result
    
    def _detect_head_shoulders_bottom(self, close: np.ndarray, low: np.ndarray) -> Dict:
        """检测头肩底形态"""
        result = {
            'detected': False,
            'type': '头肩底',
            'confidence': 0
        }
        
        if len(low) < 60:
            return result
        
        recent_low = low[-60:]
        
        local_mins = []
        for i in range(5, len(recent_low) - 5):
            if recent_low[i] == np.min(recent_low[i-5:i+6]):
                local_mins.append((i, recent_low[i]))
        
        if len(local_mins) >= 3:
            for i in range(len(local_mins) - 2):
                left_shoulder = local_mins[i]
                head = local_mins[i + 1]
                right_shoulder = local_mins[i + 2]
                
                if head[1] < left_shoulder[1] and head[1] < right_shoulder[1]:
                    shoulder_diff = abs(left_shoulder[1] - right_shoulder[1]) / left_shoulder[1]
                    
                    if shoulder_diff < 0.05:
                        neckline = max(
                            recent_low[left_shoulder[0]:head[0]].max(),
                            recent_low[head[0]:right_shoulder[0]].max()
                        )
                        
                        current_price = close[-1]
                        if current_price > neckline:
                            result['detected'] = True
                            result['confidence'] = int(75 + (0.05 - shoulder_diff) * 400)
                            result['confidence'] = min(95, result['confidence'])
                            result['neckline'] = float(neckline)
                            break
        
        return result
    
    def _detect_double_bottom(self, close: np.ndarray, low: np.ndarray) -> Dict:
        """检测双底形态"""
        result = {
            'detected': False,
            'type': '双底/W底',
            'confidence': 0
        }
        
        if len(low) < 40:
            return result
        
        recent_low = low[-40:]
        
        local_mins = []
        for i in range(3, len(recent_low) - 3):
            if recent_low[i] == np.min(recent_low[i-3:i+4]):
                local_mins.append((i, recent_low[i]))
        
        if len(local_mins) >= 2:
            for i in range(len(local_mins) - 1):
                bottom1 = local_mins[i]
                bottom2 = local_mins[i + 1]
                
                price_diff = abs(bottom1[1] - bottom2[1]) / bottom1[1]
                time_diff = bottom2[0] - bottom1[0]
                
                if price_diff < 0.03 and 10 <= time_diff <= 30:
                    neckline = recent_low[bottom1[0]:bottom2[0]].max()
                    current_price = close[-1]
                    
                    if current_price > neckline:
                        result['detected'] = True
                        result['confidence'] = int(70 + (0.03 - price_diff) * 500)
                        result['confidence'] = min(95, result['confidence'])
                        result['neckline'] = float(neckline)
                        break
        
        return result
    
    def _detect_breakout_pullback(self, close: np.ndarray, high: np.ndarray,
                                   volume: np.ndarray) -> Dict:
        """检测突破回踩形态"""
        result = {
            'detected': False,
            'type': '突破回踩',
            'confidence': 0
        }
        
        if len(close) < 30:
            return result
        
        resistance_20d = np.max(high[-30:-5])
        
        recent_high = np.max(high[-5:])
        if recent_high > resistance_20d * 1.02:
            current_price = close[-1]
            pullback = (recent_high - current_price) / recent_high
            
            if 0.02 <= pullback <= 0.08:
                if current_price >= resistance_20d * 0.98:
                    avg_vol_before = np.mean(volume[-30:-5])
                    breakout_vol = np.max(volume[-5:])
                    
                    if breakout_vol > avg_vol_before * 1.5:
                        result['detected'] = True
                        result['confidence'] = int(65 + (1 - pullback / 0.08) * 30)
                        result['resistance'] = float(resistance_20d)
        
        return result
    
    def _detect_triangle(self, close: np.ndarray, high: np.ndarray,
                          low: np.ndarray) -> Dict:
        """检测三角形整理形态"""
        result = {
            'detected': False,
            'type': '',
            'confidence': 0
        }
        
        if len(close) < 20:
            return result
        
        recent_high = high[-20:]
        recent_low = low[-20:]
        
        high_slope = (recent_high[-1] - recent_high[0]) / len(recent_high)
        low_slope = (recent_low[-1] - recent_low[0]) / len(recent_low)
        
        range_start = recent_high[0] - recent_low[0]
        range_end = recent_high[-1] - recent_low[-1]
        
        if range_end < range_start * 0.6:
            if high_slope < 0 and low_slope > 0:
                result['detected'] = True
                result['type'] = '对称三角形'
                result['confidence'] = 70
            elif high_slope < 0 and abs(low_slope) < 0.001:
                result['detected'] = True
                result['type'] = '下降三角形'
                result['confidence'] = 65
            elif abs(high_slope) < 0.001 and low_slope > 0:
                result['detected'] = True
                result['type'] = '上升三角形'
                result['confidence'] = 75
        
        return result


class TimeWindowAnalyzer:
    """时间窗口分析器"""
    
    def analyze(self, stock_code: str, fundamental_data: Optional[Dict] = None) -> Dict:
        """
        分析时间敏感窗口
        
        核心分析：
        - 季报/年报披露前后
        - 限售股解禁
        - 分红除权
        - 重要会议/事件
        """
        result = {
            'score': None,
            'available': False,
            'status': 'unavailable',
            'signals': [],
            'details': {},
            'warnings': [],
            'opportunities': []
        }
        required_coverage = (
            'earnings_coverage_complete', 'unlock_coverage_complete',
            'dividend_coverage_complete', 'event_calendar_complete',
        )
        events = fundamental_data.get('upcoming_events') if isinstance(fundamental_data, dict) else None
        malformed_events = not isinstance(events, list) or any(
            not isinstance(event, dict)
            or not event.get('event_type')
            or not event.get('event_date')
            or not event.get('source_url')
            for event in (events if isinstance(events, list) else [])
        )
        if (not isinstance(fundamental_data, dict)
                or fundamental_data.get('data_status') != 'available'
                or not fundamental_data.get('data_source')
                or not fundamental_data.get('as_of')
                or malformed_events
                or not all(fundamental_data.get(field) is True for field in required_coverage)):
            result['reason'] = '缺少来源、时点或完整事件覆盖凭证；不按月份推测事件'
            result['details'] = {
                'data_source': fundamental_data.get('data_source') if isinstance(fundamental_data, dict) else None,
                'as_of': fundamental_data.get('as_of') if isinstance(fundamental_data, dict) else None,
                'missing_coverage': [
                    field for field in required_coverage
                    if not isinstance(fundamental_data, dict) or fundamental_data.get(field) is not True
                ] + (['upcoming_events'] if malformed_events else []),
            }
            return result
        
        try:
            today = datetime.fromisoformat(str(fundamental_data['as_of'])[:10])
            
            earnings_window = self._check_earnings_window(today, fundamental_data)
            result['details']['earnings'] = earnings_window
            
            unlock_window = self._check_unlock_window(
                today, fundamental_data, stock_code=stock_code,
            )
            result['details']['unlock'] = unlock_window
            
            dividend_window = self._check_dividend_window(today, fundamental_data)
            result['details']['dividend'] = dividend_window
            
            event_window = self._check_event_window(today, fundamental_data)
            result['details']['events'] = event_window

            if unlock_window.get('status') not in {'verified_empty', 'verified_upcoming'}:
                result['reason'] = (
                    '缺少目标日与冻结时点匹配的已核验解禁快照，不能将解禁风险判为安全'
                )
                return result
            if (unlock_window.get('approaching') is True
                    and unlock_window.get('unlock_ratio') is None):
                result['reason'] = '解禁日期存在但缺少可核验解禁比例，不能计算风险分'
                return result
            if (dividend_window.get('approaching') is True
                    and dividend_window.get('dividend_yield') is None):
                result['reason'] = '除权日期存在但缺少股息率，不能计算分红分'
                return result
            
            score = 50.0
            
            if earnings_window.get('approaching', False):
                days = earnings_window.get('days_until')
                if days is None:
                    result['reason'] = '财报日期已确认但缺少日期差值，不能计算时间窗口分'
                    return result
                if days <= 7:
                    score -= 15
                    result['warnings'].append(f'⚠️ 财报发布在即({days}天后),不确定性高')
                elif days <= 15:
                    score -= 5
                    result['signals'].append(f'财报将于{days}天后发布')
            
            if earnings_window.get('just_released', False):
                if earnings_window.get('beat_expectation', False):
                    score += 20
                    result['opportunities'].append('🔥 财报超预期')
                elif earnings_window.get('miss_expectation', False):
                    score -= 20
                    result['warnings'].append('🚨 财报不及预期')
            
            if unlock_window.get('approaching', False):
                days = unlock_window.get('days_until')
                if days is None:
                    result['reason'] = '解禁日期已确认但缺少日期差值，不能计算风险分'
                    return result
                unlock_ratio = float(unlock_window['unlock_ratio'])
                if not np.isfinite(unlock_ratio):
                    result['reason'] = '解禁比例不是有限数值，不能计算风险分'
                    return result
                
                if days <= 30 and unlock_ratio > 10:
                    score -= 25
                    result['warnings'].append(f'🚨 大额解禁({unlock_ratio:.1f}%)将于{days}天后')
                elif days <= 30 and unlock_ratio > 5:
                    score -= 15
                    result['warnings'].append(f'⚠️ 解禁({unlock_ratio:.1f}%)将于{days}天后')
            
            if dividend_window.get('approaching', False):
                if dividend_window.get('high_dividend') is True:
                    score += 10
                    result['opportunities'].append('高股息分红在即')
            
            if event_window.get('major_event', False):
                event_type = event_window.get('event_type', '')
                if '两会' in event_type or '中央经济' in event_type:
                    score += 5
                    result['signals'].append(f'重要会议窗口: {event_type}')
            
            result['score'] = max(0, min(100, score))
            result['available'] = True
            result['status'] = 'available'
            result['details'].update({
                'data_source': fundamental_data['data_source'],
                'as_of': fundamental_data['as_of'],
            })
            
        except Exception as e:
            logger.error(f"时间窗口分析错误: {e}")
            result.update({'score': None, 'available': False, 'status': 'unavailable', 'reason': str(e)})
        
        return result
    
    def _check_earnings_window(self, today: datetime, 
                                fundamental_data: Optional[Dict]) -> Dict:
        """检查财报披露窗口"""
        result = {
            'approaching': False,
            'just_released': False,
            'days_until': None,
            'report_type': None
        }
        
        if fundamental_data:
            next_report_date = fundamental_data.get('next_report_date')
            if next_report_date:
                try:
                    next_dt = datetime.strptime(str(next_report_date)[:10], '%Y-%m-%d')
                    days_until = (next_dt - today).days
                    result['approaching'] = 0 <= days_until <= 30
                    result['days_until'] = days_until if result['approaching'] else None
                    result['report_type'] = fundamental_data.get('next_report_type')
                except (TypeError, ValueError):
                    result['approaching'] = None
            last_report_date = fundamental_data.get('last_report_date')
            if last_report_date:
                try:
                    report_date = datetime.strptime(str(last_report_date)[:10], '%Y-%m-%d')
                    days_since = (today - report_date).days
                    if 0 <= days_since <= 7:
                        result['just_released'] = True
                        result['beat_expectation'] = fundamental_data.get('beat_expectation')
                        result['miss_expectation'] = fundamental_data.get('miss_expectation')
                except (TypeError, ValueError):
                    result['just_released'] = None
        
        return result
    
    def _check_unlock_window(self, today: datetime,
                              fundamental_data: Optional[Dict],
                              *, stock_code: str | None = None) -> Dict:
        """Read a 60-calendar-day unlock window from the frozen local snapshot."""
        result = {
            'approaching': None,
            'days_until': None,
            'unlock_ratio': None,
            'unlock_amount': None,
            'status': 'unavailable',
            'reason': 'unlock_snapshot_not_checked',
            'window_scope': 'next_60_calendar_days',
        }

        if not isinstance(fundamental_data, dict) or not stock_code:
            result['reason'] = 'unlock_snapshot_identity_or_cutoff_missing'
            return result
        as_of = str(fundamental_data.get('as_of') or today.date().isoformat())[:10]
        cutoff = (
            fundamental_data.get('unlock_observation_cutoff_at')
            or fundamental_data.get('observation_cutoff_at')
        )
        from data_store.unlock_schedule_repo import read_unlock_schedule_window
        snapshot = read_unlock_schedule_window(
            stock_code,
            as_of_date=as_of,
            observation_cutoff_at=cutoff,
            window_days=60,
        )
        result.update({
            'as_of_date': snapshot.get('as_of_date'),
            'received_at': snapshot.get('received_at'),
            'observation_cutoff_at': snapshot.get('observation_cutoff_at'),
            'source_id': snapshot.get('source_id'),
            'completeness_status': snapshot.get('completeness_status'),
            'reason': snapshot.get('reason'),
        })
        if snapshot.get('status') != 'available':
            return result

        if snapshot.get('completeness_status') == 'verified_empty':
            result.update({
                'approaching': False, 'status': 'verified_empty', 'reason': None,
                'upcoming_count': 0,
            })
            return result

        events = snapshot.get('events') if isinstance(snapshot.get('events'), list) else []
        if snapshot.get('completeness_status') != 'verified_upcoming' or not events:
            return result
        result.update({
            'approaching': True,
            'status': 'verified_upcoming',
            'reason': None,
            'upcoming_count': len(events),
            'next_unlock_date': snapshot.get('next_unlock_date'),
            'next_unlock_ratio': snapshot.get('next_unlock_ratio'),
            'window_max_unlock_date': snapshot.get('window_max_unlock_date'),
            'window_max_unlock_ratio': snapshot.get('window_max_unlock_ratio'),
            'unlock_unit': snapshot.get('ratio_unit'),
            'unlock_unit_evidence': snapshot.get('ratio_unit_evidence'),
        })
        nearest = events[0]
        nearest_day = datetime.strptime(nearest['unlock_date'], '%Y-%m-%d')
        result['days_until'] = (nearest_day.date() - today.date()).days
        risk_events = []
        for event in events:
            event_day = datetime.strptime(event['unlock_date'], '%Y-%m-%d').date()
            days = (event_day - today.date()).days
            ratio = event.get('unlock_ratio_pct')
            if 0 < days <= 30 and ratio is not None:
                risk_events.append((float(ratio), days, event))
        selected = max(risk_events, key=lambda item: (item[0], -item[1]))[2] if risk_events else nearest
        selected_day = datetime.strptime(selected['unlock_date'], '%Y-%m-%d').date()
        result['days_until'] = (selected_day - today.date()).days
        result['unlock_ratio'] = selected.get('unlock_ratio_pct')
        result['unlock_date'] = selected.get('unlock_date')
        result['unlock_amount'] = selected.get('unlock_shares_raw')
        
        return result
    
    def _check_dividend_window(self, today: datetime,
                                fundamental_data: Optional[Dict]) -> Dict:
        """检查分红除权窗口"""
        result = {
            'approaching': False,
            'ex_dividend_date': None,
            'dividend_yield': None,
            'high_dividend': None
        }
        
        if fundamental_data:
            ex_date = fundamental_data.get('ex_dividend_date')
            if ex_date:
                try:
                    ex_dt = datetime.strptime(str(ex_date)[:10], '%Y-%m-%d')
                    days_until = (ex_dt - today).days
                    
                    if 0 < days_until <= 30:
                        result['approaching'] = True
                        result['ex_dividend_date'] = ex_date
                        result['dividend_yield'] = fundamental_data.get('dividend_yield')
                        if result['dividend_yield'] is not None:
                            try:
                                result['dividend_yield'] = float(result['dividend_yield'])
                                result['high_dividend'] = result['dividend_yield'] > 3
                            except (TypeError, ValueError, OverflowError):
                                result['dividend_yield'] = None
                except (TypeError, ValueError):
                    result['approaching'] = None
        
        return result
    
    def _check_event_window(self, today: datetime, fundamental_data: Dict) -> Dict:
        """只按带日期的事件清单识别窗口，不根据月份推测会议或假期。"""
        result = {
            'major_event': False,
            'event_type': None,
            'event_date': None,
            'source_url': None,
        }
        events = fundamental_data.get('upcoming_events')
        if not isinstance(events, list):
            result['major_event'] = None
            return result
        for event in events:
            if not isinstance(event, dict) or not event.get('event_type') or not event.get('event_date') or not event.get('source_url'):
                continue
            try:
                event_date = datetime.strptime(str(event['event_date'])[:10], '%Y-%m-%d')
            except (TypeError, ValueError):
                continue
            days_until = (event_date - today).days
            if 0 <= days_until <= 30:
                result.update({
                    'major_event': True,
                    'event_type': event['event_type'],
                    'event_date': str(event['event_date'])[:10],
                    'source_url': event['source_url'],
                })
                break
        
        return result
