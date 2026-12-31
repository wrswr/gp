#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
板块信息和情绪API模块
提供股票板块信息查询和板块情绪分析功能
支持多数据源自动切换: 东方财富 -> 新浪财经 -> 腾讯财经
"""

import requests
import time
import threading
import re
import os
import json
import difflib
import math
from datetime import datetime, timedelta
from typing import Dict, Optional, List, Tuple
from bs4 import BeautifulSoup
from analysis.sentiment_cache_manager import SentimentCacheManager
from scripts.stock_filter_utils import load_tushare_token

# 初始化缓存管理器
cache_manager = SentimentCacheManager()


def _load_tushare_token() -> str:
    return load_tushare_token()


def _get_tushare_pro():
    if os.environ.get('TUSHARE_ENABLED', '1').strip().lower() in {'0', 'false', 'off', 'no'}:
        return None
    try:
        import tushare as ts
    except Exception:
        return None

    token = _load_tushare_token()
    if not token:
        return None

    try:
        return ts.pro_api(token)
    except Exception:
        return None


def _resolve_latest_trade_date(pro, base_dt: datetime, max_back_days: int = 14) -> str:
    base_str = base_dt.strftime('%Y%m%d')
    try:
        start_str = (base_dt - timedelta(days=30)).strftime('%Y%m%d')
        cal_df = pro.trade_cal(exchange='SSE', start_date=start_str, end_date=base_str, fields='cal_date,is_open')
        if cal_df is not None and not cal_df.empty and 'is_open' in cal_df.columns and 'cal_date' in cal_df.columns:
            cal_df = cal_df.sort_values('cal_date')
            open_dates = cal_df.loc[cal_df['is_open'] == 1, 'cal_date'].tolist()
            if open_dates:
                return open_dates[-1]
    except Exception:
        pass

    candidate = base_dt
    for _ in range(max_back_days):
        if candidate.weekday() < 5:
            return candidate.strftime('%Y%m%d')
        candidate -= timedelta(days=1)
    return base_str


def _normalize_sector_name(name: str) -> str:
    return re.sub(r'(行业|板块|指数|概念|产业|Ⅱ|Ⅰ)', '', str(name or '').strip())


def _fetch_moneyflow_ind_dc_all(trade_date: str):
    cached = cache_manager.get('moneyflow_ind_dc', trade_date)
    if isinstance(cached, list) and cached:
        return cached

    pro = _get_tushare_pro()
    if not pro or not hasattr(pro, 'moneyflow_ind_dc'):
        return None

    try:
        df = pro.moneyflow_ind_dc(trade_date=trade_date)
        if df is None or df.empty:
            return None
        rows = df.to_dict('records')
        cache_manager.set('moneyflow_ind_dc', rows, trade_date)
        return rows
    except Exception:
        return None


def _fetch_moneyflow_mkt_dc_all(trade_date: str):
    cached = cache_manager.get('moneyflow_mkt_dc', trade_date)
    if isinstance(cached, list) and cached:
        return cached

    pro = _get_tushare_pro()
    if not pro or not hasattr(pro, 'moneyflow_mkt_dc'):
        return None

    try:
        df = pro.moneyflow_mkt_dc(trade_date=trade_date)
        if df is None or df.empty:
            return None
        rows = df.to_dict('records')
        cache_manager.set('moneyflow_mkt_dc', rows, trade_date)
        return rows
    except Exception:
        return None


def _expand_sector_name_candidates(sector_name: str) -> List[str]:
    if not sector_name:
        return []
    sector_name = str(sector_name).strip()
    if not sector_name:
        return []
    candidates = [sector_name]
    if sector_name == 'IT服务':
        candidates.append('互联网服务')
    if 'IT' in sector_name:
        candidates.append(sector_name.replace('IT', '互联网'))
        candidates.append(sector_name.replace('IT', '信息技术'))
    return list(dict.fromkeys([c for c in candidates if c]))


def _pick_industry_row_and_name(rows, sector_names: List[str]) -> Optional[Tuple[str, Dict]]:
    if not rows or not sector_names:
        return None

    normalized_targets = []
    for n in sector_names:
        for cand in _expand_sector_name_candidates(n):
            normalized_targets.append(cand)

    normalized_targets = [t for t in normalized_targets if t]
    if not normalized_targets:
        return None

    candidates: List[Tuple[str, Dict]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        name = str(r.get('name', '') or r.get('ind_name', '') or '')
        if not name:
            continue
        candidates.append((name, r))

    if not candidates:
        return None

    for target_name in normalized_targets:
        for name, r in candidates:
            if name == target_name:
                return name, r

    for target_name in normalized_targets:
        target = _normalize_sector_name(target_name)
        for name, r in candidates:
            norm = _normalize_sector_name(name)
            if target and norm and (norm == target or norm in target or target in norm):
                return name, r

    best: Optional[Tuple[float, str, Dict]] = None
    for target_name in normalized_targets:
        t = _normalize_sector_name(target_name)
        if not t:
            continue
        for name, r in candidates:
            n = _normalize_sector_name(name)
            if not n:
                continue
            score = difflib.SequenceMatcher(a=t, b=n).ratio()
            if best is None or score > best[0]:
                best = (score, name, r)

    if best and best[0] >= 0.6:
        return best[1], best[2]

    return None


def _build_sector_sentiment_from_ind_row(sector_name: str, row: Dict, trade_date: str) -> Dict:
    raw_change = row.get('pct_change')
    if raw_change is None:
        raw_change = row.get('change_pct')
    try:
        change_pct = float(raw_change)
        if not math.isfinite(change_pct):
            raise ValueError('non-finite change')
    except (TypeError, ValueError, OverflowError):
        unavailable = _get_default_sector_sentiment(sector_name)
        unavailable.update({
            'data_source': 'tushare_moneyflow_ind_dc',
            'trade_date': trade_date,
            'reason': 'missing_or_invalid_pct_change',
        })
        return unavailable
    change_pct = round(change_pct, 2)

    raw_turnover = row.get('turnover_rate')
    try:
        turnover_rate = float(raw_turnover)
        if not math.isfinite(turnover_rate):
            turnover_rate = None
        else:
            turnover_rate = round(turnover_rate, 2)
    except (TypeError, ValueError, OverflowError):
        turnover_rate = None

    sentiment_score = round(50 + (change_pct / 5.0) * 50, 1)
    sentiment_score = max(0, min(100, sentiment_score))

    if sentiment_score >= 65:
        overall = '强势领涨'
        emotion = 'bullish'
    elif sentiment_score >= 52:
        overall = '偏强'
        emotion = 'slightly_bullish'
    elif sentiment_score >= 48:
        overall = '震荡'
        emotion = 'neutral'
    elif sentiment_score >= 35:
        overall = '偏弱'
        emotion = 'slightly_bearish'
    else:
        overall = '弱势下跌'
        emotion = 'bearish'

    net_amount_yuan = row.get('net_amount')
    try:
        net_amount_yuan = float(net_amount_yuan)
    except Exception:
        net_amount_yuan = None

    net_amount_wan = (net_amount_yuan / 10000.0) if isinstance(net_amount_yuan, (int, float)) else None
    if isinstance(net_amount_wan, (int, float)):
        net_amount_wan = round(net_amount_wan, 2)

    return {
        'sector_name': sector_name,
        'sentiment_score': sentiment_score,
        'overall': overall,
        'change_pct': change_pct,
        'turnover_rate': turnover_rate,
        'emotion': emotion,
        'data_source': 'tushare_moneyflow_ind_dc',
        'trade_date': trade_date,
        'net_amount': net_amount_wan,
        '_amount_unit': '万元',
        'net_amount_rate': row.get('net_amount_rate'),
    }


def _get_sector_sentiment_from_moneyflow_ind_dc(stock_code: str) -> Optional[Dict]:
    sector_info = get_stock_sector_info_multi_source(stock_code)
    if not isinstance(sector_info, dict):
        sector_info = {}

    sector_name = sector_info.get('industry') or sector_info.get('sector_name')
    concept_sectors = sector_info.get('concept_sectors')
    if not isinstance(concept_sectors, list):
        concept_sectors = []
    sector_candidates = [sector_name] + concept_sectors
    sector_candidates = [str(s).strip() for s in sector_candidates if s and str(s).strip() and str(s).strip() != '未知']

    if not sector_candidates:
        return None

    pro = _get_tushare_pro()
    if not pro:
        return None

    trade_date = _resolve_latest_trade_date(pro, datetime.now())
    rows = _fetch_moneyflow_ind_dc_all(trade_date)
    if not rows:
        trade_date = _resolve_latest_trade_date(pro, datetime.now() - timedelta(days=1))
        rows = _fetch_moneyflow_ind_dc_all(trade_date)

    picked = _pick_industry_row_and_name(rows, sector_candidates)
    if not picked:
        return None

    matched_name, row = picked
    return _build_sector_sentiment_from_ind_row(matched_name, row, trade_date)


def _get_sector_by_reverse_lookup(stock_code: str, headers: Dict) -> Optional[Dict]:
    """
    通过反向查询获取股票所属行业
    思路: 遍历行业板块列表,获取成分股,查找当前股票
    优化: 使用缓存管理器存储板块列表和成分股数据，避免重复请求

    Args:
        stock_code: 股票代码
        headers: 请求头

    Returns:
        dict: 板块信息,包含sector_name和sector_code
    """
    try:
        print(f"   🔍 开始反向查询板块信息...")

        # 1. 获取所有行业板块列表 (优先从缓存获取)
        sectors = cache_manager.get('sector_list', 'all')
        
        if not sectors:
            sector_list_url = "http://push2.eastmoney.com/api/qt/clist/get"
            sector_params = {
                'pn': '1',
                'pz': '300',  # 获取300个行业(足够覆盖所有)
                'po': '1',
                'np': '1',
                'fltt': '2',
                'invt': '2',
                'fid': 'f3',
                'fs': 'm:90 t:2',  # 行业板块
                'fields': 'f12,f14'  # 只要代码和名称
            }

            # 增加重试机制
            max_retries = 3
            
            for attempt in range(max_retries):
                try:
                    resp = requests.get(sector_list_url, params=sector_params, headers=headers, timeout=10)
                    if resp.status_code == 200:
                        data = resp.json()
                        if data.get('data') and data['data'].get('diff'):
                            sectors = data['data']['diff']
                            # 存入缓存，有效期1小时
                            cache_manager.set('sector_list', sectors, 'all')
                            break
                    
                    # 如果失败，打印日志并等待
                    if attempt < max_retries - 1:
                        print(f"   ⚠️  获取板块列表失败: HTTP {resp.status_code}, 重试中 ({attempt+1}/{max_retries})...")
                        time.sleep(2)
                except Exception as e:
                    if attempt < max_retries - 1:
                        print(f"   ⚠️  获取板块列表异常: {str(e)}, 重试中 ({attempt+1}/{max_retries})...")
                        time.sleep(2)

        if not sectors:
            print(f"   ❌ 获取板块列表失败")
            return None

        print(f"   📋 获取到 {len(sectors)} 个行业板块")

        # 2. 遍历每个行业,查询成分股
        checked_count = 0
        for i, sector in enumerate(sectors):
            sector_code_val = sector.get('f12')
            sector_name = sector.get('f14')

            if not sector_code_val:
                continue

            try:
                checked_count += 1
                
                # 尝试从缓存获取成分股
                stocks = cache_manager.get('sector_constituents', sector_code_val)
                
                if not stocks:
                    # 查询该行业的成分股
                    constituents_url = "http://push2.eastmoney.com/api/qt/clist/get"
                    constituents_params = {
                        'pn': '1',
                        'pz': '1000',  # 每个行业最多1000只股票
                        'po': '1',
                        'np': '1',
                        'fltt': '2',
                        'invt': '2',
                        'fid': 'f3',
                        'fs': f"b:{sector_code_val}",
                        'fields': 'f12'  # 只要股票代码
                    }

                    # 添加少量延时避免触发频率限制 (仅在未命中缓存时)
                    if i % 10 == 0:
                        time.sleep(0.2)

                    try:
                        const_resp = requests.get(constituents_url, params=constituents_params, headers=headers, timeout=5)
                        if const_resp.status_code != 200:
                            continue

                        const_data = const_resp.json()
                        if const_data.get('data') and const_data['data'].get('diff'):
                            stocks = const_data['data']['diff']
                            # 存入缓存，有效期1小时
                            cache_manager.set('sector_constituents', stocks, sector_code_val)
                        else:
                            stocks = []
                    except Exception:
                        continue
                
                if not stocks:
                    continue

                # 检查当前股票是否在成分股列表中
                for stock in stocks:
                    stock_id = stock.get('f12', '')
                    # 匹配逻辑: 完全匹配或以目标代码结尾
                    if stock_id == stock_code or stock_id.endswith(stock_code):
                        print(f"   ✅ 通过反向查询找到所属行业: {sector_name} ({sector_code_val})")
                        print(f"      匹配的股票ID: {stock_id}")
                        print(f"      查询了 {checked_count} 个行业后找到")
                        return {
                            'sector_name': sector_name,
                            'sector_code': sector_code_val
                        }

            except Exception:
                continue

        print(f"   ❌ 查询完 {checked_count} 个行业未找到匹配")
        return None

    except Exception as e:
        print(f"   ⚠️  反向查询失败: {str(e)}")
        return None


def _is_placeholder_text(text: str) -> bool:
    if text is None:
        return True
    stripped = str(text).strip()
    return stripped in {'', '-', '--', 'N/A', 'nan', 'NaN', 'None', 'null'}


def _is_numeric_text(text: str) -> bool:
    try:
        stripped = str(text).strip()
    except Exception:
        return False
    if not stripped:
        return False
    if stripped.startswith(('+', '-')):
        stripped = stripped[1:]
    if stripped.count('.') > 1:
        return False
    parts = stripped.split('.')
    if not all(p.isdigit() for p in parts if p != ''):
        return False
    return any(p != '' for p in parts)


def _pick_sector_name_from_stock_data(stock_data: Dict, fields_to_try: list[str]) -> str:
    for field in fields_to_try:
        raw_value = stock_data.get(field)
        if not isinstance(raw_value, str):
            continue
        candidate = raw_value.strip()
        if _is_placeholder_text(candidate):
            continue
        if _is_numeric_text(candidate):
            continue
        if len(candidate) > 30:
            continue
        return candidate
    return '未知'


def get_stock_sector_info(stock_code: str) -> Dict:
    """
    获取股票所属板块信息
    优化策略: 优先从tushare缓存获取(稳定且只需一次API调用),
    失败时才回退到东方财富/新浪/腾讯等网页API

    Args:
        stock_code: 股票代码 (例如: '688343', '000001')

    Returns:
        dict: 板块信息数据
    """
    # 优先从tushare缓存获取 (稳定,无需额外网络请求)
    tushare_result = _get_industry_from_tushare(stock_code)
    if tushare_result:
        return tushare_result

    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Referer': 'https://quote.eastmoney.com/'
    }

    try:
        # 方法1: 使用 stock/get 接口 (更稳定，支持 f127 行业字段)
        # 优先尝试 HTTPS (避免被拦截)
        # 沪市: 6开头(主板/科创板), 900开头(B股) -> 1
        # 深市: 0/3开头, 200开头(B股) -> 0
        # 北交所: 8/4/92开头 -> 0
        market = '1' if stock_code.startswith('6') or stock_code.startswith('900') else '0'
        urls_to_try = [
            "https://push2.eastmoney.com/api/qt/stock/get",
            "http://push2.eastmoney.com/api/qt/stock/get"
        ]
        params = {
            'secid': f"{market}.{stock_code}",
            'fltt': '2',
            'fields': 'f57,f58,f43,f100,f127'  # f57=code, f58=name, f43=price, f100=行业(可能为空), f127=行业(更可靠)
        }

        # 重试机制: 每个URL最多2次
        max_retries = 2
        data = None
        last_error = None

        for url in urls_to_try:
            for attempt in range(max_retries):
                try:
                    response = requests.get(url, params=params, headers=headers, timeout=10)

                    if response.status_code == 200 and response.text and response.text.strip() != '':
                        try:
                            data = response.json()
                            if data and data.get('data'):
                                break
                        except Exception:
                            last_error = "JSON解析失败"
                            continue
                    else:
                        last_error = f"HTTP {response.status_code}"
                        if attempt < max_retries - 1:
                            time.sleep(0.5)

                except requests.exceptions.Timeout:
                    last_error = "请求超时"
                    if attempt < max_retries - 1:
                        time.sleep(1)
                except requests.exceptions.RequestException as e:
                    last_error = f"请求异常: {str(e)}"
                    if attempt < max_retries - 1:
                        time.sleep(0.5)

            if data and data.get('data'):
                break
        
        # 尝试方法1.5: 如果 stock/get 失败，尝试 ulist.np
        if not (data and data.get('data')):
            try:
                ulist_url = "https://push2.eastmoney.com/api/qt/ulist.np/get"
                ulist_params = {
                    'secids': f"{market}.{stock_code}",
                    'fltt': '2',
                    'fields': 'f12,f14,f100,f127'
                }
                ulist_resp = requests.get(ulist_url, params=ulist_params, headers=headers, timeout=10)
                if ulist_resp.status_code == 200:
                    ulist_data = ulist_resp.json()
                    if ulist_data.get('data') and ulist_data['data'].get('diff'):
                        # 构造类似 stock/get 的数据结构以便复用后续逻辑
                        item = ulist_data['data']['diff'][0]
                        data = {'data': {'f58': item.get('f14'), 'f43': None, 'f100': item.get('f100'), 'f127': item.get('f127')}}
            except Exception:
                pass

        if not (data and data.get('data')):
            raise Exception(f"东方财富API无有效数据: {last_error or '无返回'}")

        if data and data.get('data'):
            stock_data = data['data']
            stock_name = stock_data.get('f58', '')  # 股票名称
            current_price = stock_data.get('f43')  # 仅真实报价字段可作为当前价

            sector_name = _pick_sector_name_from_stock_data(stock_data, ['f127', 'f100', 'f128', 'f129', 'f136'])

            if sector_name in ['', '-', '--', 'N/A', 'nan', 'NaN', None]:
                sector_name = '未知'

            # 调试：打印实际返回的字段
            if not sector_name or sector_name == '未知':
                # 打印所有以'f'开头的字段，帮助诊断
                f_fields = {k: v for k, v in stock_data.items() if k.startswith('f') and v}
                print(f"   🔍 东方财富API返回的f字段: {f_fields}")

            # 获取概念板块（简化版，只返回主要板块）
            concept_sectors = []
            if sector_name and sector_name != '未知':
                concept_sectors.append(sector_name)
                return {
                    'success': True,
                    'data_source': 'eastmoney_stock_get',
                    'sector_name': sector_name,
                    'stock_name': stock_name,
                    'current_price': float(current_price) if current_price not in (None, '', 0, '0') else None,
                    'industry': sector_name,
                    'concept_sectors': concept_sectors
                }

            # 行业字段为空，返回失败以触发fallback
            raise Exception("东方财富API返回数据但行业字段为空")

    except Exception as e:
        print(f"   ⚠️  获取板块信息失败: {str(e)}")

        # 方法2: 优先尝试新浪财经 (更稳定)
        print(f"   🔄 切换至新浪财经接口获取...")
        sina_info = _get_sector_info_from_sina(stock_code)
        if sina_info.get('success') and sina_info.get('sector_name') != '未知':
            print(f"   ✅ 通过sina获取板块信息成功")
            return sina_info
        elif sina_info.get('success'):
             print(f"   ⚠️ 通过sina获取了基础行情，但未获取到板块信息")

        # 方法3: 尝试腾讯财经
        print(f"   🔄 切换至腾讯财经接口获取...")
        tencent_info = _get_sector_info_from_tencent(stock_code)
        if tencent_info.get('success') and tencent_info.get('sector_name') != '未知':
            print(f"   ✅ 通过tencent获取板块信息成功")
            return tencent_info
        elif tencent_info.get('success'):
             print(f"   ⚠️ 通过tencent获取了基础行情，但未获取到板块信息")

        # 方法4: 最后尝试反向查询 (最慢)
        print(f"   🔄 尝试通过反向查询获取行业信息...")
        sector_info = _get_sector_by_reverse_lookup(stock_code, headers)

        if sector_info:
            # 整合信息：如果之前从Sina/Tencent获取到了价格/名称，就使用它们
            base_info = sina_info if sina_info.get('success') else (tencent_info if tencent_info.get('success') else {})
            
            stock_name = base_info.get('stock_name', '')
            current_price = base_info.get('current_price')
            
            return {
                'success': True,
                'data_source': 'reverse_lookup',
                'sector_name': sector_info['sector_name'],
                'sector_code': sector_info['sector_code'],
                'stock_name': stock_name,
                'current_price': current_price,
                'industry': sector_info['sector_name'],
                'concept_sectors': [sector_info['sector_name']]
            }

        # 最终兜底: 返回未知但标记为成功，避免中断流程
        # 如果有基础行情数据（Sina/Tencent），至少返回那个
        fallback_data = sina_info if sina_info.get('success') else (tencent_info if tencent_info.get('success') else None)
        
        if fallback_data:
            print(f"   ⚠️  无法获取板块信息，仅返回基础行情")
            fallback_data['data_source'] = 'fallback_basic_only'
            fallback_data['success'] = False
            fallback_data['data_status'] = 'unavailable'
            fallback_data['reason'] = 'stock_metadata_available_sector_missing'
            return fallback_data

        print(f"   ⚠️  所有渠道获取板块信息失败，使用默认值")
        return {
            'success': False,
            'data_status': 'unavailable',
            'reason': 'sector_source_unavailable',
            'data_source': 'default',
            'sector_name': '未知',
            'stock_name': '',
            'current_price': None,
            'industry': '未知',
            'concept_sectors': []
        }


# ===== Tushare行业缓存 (一次加载,全局复用) =====
_TUSHARE_INDUSTRY_CACHE = {}  # {stock_code: {'industry': '...', 'name': '...'}}
_TUSHARE_INDUSTRY_LOADED = False


def _load_tushare_industry_cache() -> bool:
    """
    从tushare stock_basic一次性加载所有股票的行业信息到全局缓存
    只调用一次,后续直接从缓存读取,避免重复API请求
    """
    global _TUSHARE_INDUSTRY_CACHE, _TUSHARE_INDUSTRY_LOADED

    if _TUSHARE_INDUSTRY_LOADED:
        return bool(_TUSHARE_INDUSTRY_CACHE)

    pro = _get_tushare_pro()
    if not pro:
        _TUSHARE_INDUSTRY_LOADED = True
        return False

    try:
        # 一次性获取所有上市股票的行业信息
        df = pro.stock_basic(
            exchange='',
            list_status='L',
            fields='ts_code,symbol,name,industry'
        )
        if df is not None and not df.empty:
            for _, row in df.iterrows():
                code = str(row.get('symbol', ''))
                industry = str(row.get('industry', '') or '')
                name = str(row.get('name', '') or '')
                if code and industry and industry not in ('', 'nan', 'None', 'N/A'):
                    _TUSHARE_INDUSTRY_CACHE[code] = {
                        'industry': industry,
                        'name': name
                    }
            print(f"   ✅ Tushare行业缓存加载完成: {len(_TUSHARE_INDUSTRY_CACHE)}只股票")
    except Exception as e:
        print(f"   ⚠️ Tushare行业缓存加载失败: {e}")

    _TUSHARE_INDUSTRY_LOADED = True
    return bool(_TUSHARE_INDUSTRY_CACHE)


def _get_industry_from_tushare(stock_code: str) -> Optional[Dict]:
    """
    从tushare缓存中查询股票行业信息
    首次调用时自动加载缓存

    Returns:
        dict with sector_name, stock_name, industry or None
    """
    if not _TUSHARE_INDUSTRY_LOADED:
        _load_tushare_industry_cache()

    info = _TUSHARE_INDUSTRY_CACHE.get(stock_code)
    if info and info['industry']:
        return {
            'success': True,
            'data_source': 'tushare_stock_basic',
            'sector_name': info['industry'],
            'stock_name': info['name'],
            'current_price': None,
            'industry': info['industry'],
            'concept_sectors': [info['industry']]
        }
    return None


# ============ 个股关联的多个板块（东方财富 F10 核心题材） ============
# 噪音标签：指数成分 / 市值风格 / 交易状态 / 地域，这些不是「行业/题材」板块，
# 个股副标题只展示有意义的行业+概念板块，故过滤掉。
_BOARD_DENY_SUBSTR = (
    '融资融券', '证金', '重仓', '富时', 'MSCI', '标普', '标准普尔', '茅指数', '宁组合',
    '漂亮', '股通', '大盘', '中盘', '小盘', '微盘', '权重', '百元股', '低价股',
    '送转', '预增', '预减', '预盈', '预亏', '中证', '成份', '板综', 'QFII', '社保',
)
_BOARD_DENY_SUFFIX = ('板块', '特区', '_', '指数')
_BOARD_DENY_EXACT = {'深成500', '上证50', '上证180', '沪深300', '行业龙头', '机构重仓'}


def _board_is_noise(name: str) -> bool:
    n = str(name or '').strip()
    if not n or n in _BOARD_DENY_EXACT:
        return True
    if n.endswith(_BOARD_DENY_SUFFIX):
        return True
    return any(k in n for k in _BOARD_DENY_SUBSTR)


def get_stock_boards(stock_code: str, limit: int = 8) -> list:
    """获取个股关联的多个板块名称（行业 + 概念题材，已过滤指数/市值/交易类噪音）。

    数据源：东方财富 F10「核心题材」PageAjax 的 ssbk(所属板块)，按 BOARD_RANK 顺序返回。
    该接口走 emweb.securities.eastmoney.com（非 push2，本机系统代理可达）。结果用情绪
    缓存持久化（namespace=stock_boards），失败返回 []，调用方据此降级到单一行业/占位符。
    """
    code = str(stock_code or '').strip()
    if not code:
        return []

    cached = cache_manager.get('stock_boards', code)
    if isinstance(cached, list) and cached:
        return cached[:limit]

    if code.startswith(('6', '9')):
        prefix = 'SH'
    elif code.startswith(('8', '4')):
        prefix = 'BJ'
    else:
        prefix = 'SZ'

    try:
        resp = requests.get(
            "https://emweb.securities.eastmoney.com/PC_HSF10/CoreConception/PageAjax",
            params={'code': f"{prefix}{code}"},
            headers={
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                'Referer': 'https://emweb.securities.eastmoney.com/',
            },
            timeout=8,
        )
        data = resp.json()
    except Exception as e:  # noqa: BLE001
        print(f"   ⚠️ 获取个股板块失败: {str(e)[:80]}")
        return []

    boards: list = []
    seen = set()
    for item in (data.get('ssbk') or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get('BOARD_NAME') or '').strip()
        if not name or name in seen or _board_is_noise(name):
            continue
        seen.add(name)
        boards.append(name)

    if boards:
        try:
            cache_manager.set('stock_boards', boards, code)
        except Exception:  # noqa: BLE001
            pass
    return boards[:limit]


# 全局缓存板块列表，避免重复请求
_SECTOR_LIST_CACHE = None
_SECTOR_LIST_CACHE_TIME = 0
_SECTOR_LIST_CACHE_TTL = 3600  # 1小时缓存
_SECTOR_LIST_LOCK = threading.Lock()
_SECTOR_LIST_FAILURE_TIME = None
_SECTOR_LIST_FAILURE_TTL = 30  # 失败后等待一个重试窗口，防止同批每只股票重复重试

def _get_all_sectors() -> list:
    global _SECTOR_LIST_FAILURE_TIME
    with _SECTOR_LIST_LOCK:
        now = time.time()
        if _SECTOR_LIST_CACHE and now - _SECTOR_LIST_CACHE_TIME < _SECTOR_LIST_CACHE_TTL:
            return _SECTOR_LIST_CACHE
        if (_SECTOR_LIST_FAILURE_TIME is not None
                and now - _SECTOR_LIST_FAILURE_TIME < _SECTOR_LIST_FAILURE_TTL):
            return []
        result = _load_all_sectors()
        _SECTOR_LIST_FAILURE_TIME = None if result else time.time()
        return result


def _load_all_sectors_from_sina() -> list:
    """Fallback to Sina Finance industry board snapshot when Eastmoney returns 502/incomplete."""
    from zoneinfo import ZoneInfo

    url = "https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php"
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Referer': 'https://finance.sina.com.cn/',
    }
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code != 200 or not resp.text:
            return []
        resp.encoding = 'gbk'
        text = resp.text
        idx = text.find('{')
        ridx = text.rfind('}')
        if idx < 0 or ridx <= idx:
            return []
        raw_map = json.loads(text[idx:ridx + 1])
        if not isinstance(raw_map, dict) or not raw_map:
            return []

        now_sh = datetime.now(ZoneInfo("Asia/Shanghai"))
        as_of_day = now_sh.date().isoformat()
        try:
            from data_store.official_calendar import calendar_rows
            cal_rows, _ = calendar_rows((now_sh.date() - timedelta(days=20)).isoformat(), now_sh.date().isoformat())
            open_days = [f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d, is_open in cal_rows if is_open == 1]
            if open_days:
                if open_days[-1] == now_sh.date().isoformat() and (now_sh.hour, now_sh.minute) < (15, 5):
                    open_days = open_days[:-1]
                if open_days:
                    as_of_day = open_days[-1]
        except Exception:
            pass
        as_of_iso = f"{as_of_day}T15:00:00+08:00"

        sectors = []
        for code_key, raw_val in raw_map.items():
            if not isinstance(raw_val, str):
                continue
            parts = raw_val.split(',')
            if len(parts) < 8:
                continue
            name = parts[1].strip()
            try:
                avg_price = float(parts[3])
                change_pct = float(parts[5])
            except (TypeError, ValueError):
                continue
            if not name or not math.isfinite(change_pct):
                continue
            sectors.append({
                'f12': str(parts[0] or code_key).strip(),
                'f14': name,
                'f2': avg_price if math.isfinite(avg_price) else None,
                'f3': round(change_pct, 2),
                'f8': None,
                'data_as_of': as_of_iso,
                'data_source': 'sina_industry',
            })
        return sectors
    except Exception as exc:
        print(f"   ⚠️ 新浪行业板块回退获取失败: {exc}")
        return []


def _load_all_sectors() -> list:
    """
    获取所有行业板块列表（带缓存和重试）
    """
    global _SECTOR_LIST_CACHE, _SECTOR_LIST_CACHE_TIME
    
    current_time = time.time()
    if _SECTOR_LIST_CACHE and (current_time - _SECTOR_LIST_CACHE_TIME < _SECTOR_LIST_CACHE_TTL):
        return _SECTOR_LIST_CACHE

    url = "http://push2.eastmoney.com/api/qt/clist/get"
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Referer': 'https://quote.eastmoney.com/',
    }

    from zoneinfo import ZoneInfo
    tz_sh = ZoneInfo("Asia/Shanghai")

    def _enrich_as_of(rows: list) -> list:
        enriched = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            raw_ts = row.get('f124')
            if isinstance(raw_ts, (int, float)) and raw_ts > 1_000_000_000:
                try:
                    row['data_as_of'] = datetime.fromtimestamp(float(raw_ts), tz=tz_sh).isoformat(timespec='seconds')
                except (OSError, OverflowError, ValueError):
                    pass
            enriched.append(row)
        return enriched

    # 若东方财富板块接口近期已明确不可达，直接跳过重试走新浪回退，避免每只股票白耗 10~30s
    global _EASTMONEY_SECTOR_LIST_DOWN_UNTIL
    if current_time < globals().get('_EASTMONEY_SECTOR_LIST_DOWN_UNTIL', 0.0):
        sina_sectors = _load_all_sectors_from_sina()
        if sina_sectors:
            _SECTOR_LIST_CACHE = sina_sectors
            _SECTOR_LIST_CACHE_TIME = current_time
            return sina_sectors
        return []

    # 最多尝试2次（单次4s超时），按接口返回的 total 动态分页拉取全部行业板块；缺页或总数不符时不缓存为完整列表
    for attempt in range(2):
        try:
            all_sectors: list = []
            seen_codes: set = set()
            total_expected = None
            page_size = 100
            max_pages = 30
            incomplete = False
            page = 1
            while page <= max_pages:
                params = {
                    'pn': str(page),
                    'pz': str(page_size),
                    'po': '1',
                    'np': '1',
                    'fltt': '2',
                    'invt': '2',
                    'fid': 'f3',
                    'fs': 'm:90 t:2',
                    'fields': 'f12,f14,f2,f3,f8,f124'
                }
                response = requests.get(url, params=params, headers=headers, timeout=4)
                data = response.json()
                block = data.get('data') if isinstance(data, dict) else None
                diff = block.get('diff') if isinstance(block, dict) else None
                if total_expected is None and isinstance(block, dict) and isinstance(block.get('total'), int) and block['total'] > 0:
                    total_expected = block['total']
                    effective_page_size = max(1, len(diff)) if isinstance(diff, list) and diff else page_size
                    max_pages = min(30, math.ceil(total_expected / effective_page_size))
                if not diff:
                    if total_expected is None or len(all_sectors) < total_expected:
                        incomplete = True
                    break
                for item in _enrich_as_of(diff):
                    code_key = str(item.get('f12') or item.get('f14') or '')
                    if code_key and code_key in seen_codes:
                        continue
                    if code_key:
                        seen_codes.add(code_key)
                    all_sectors.append(item)
                if total_expected is not None and len(all_sectors) >= total_expected:
                    break
                page += 1

            is_complete = (
                bool(all_sectors)
                and not incomplete
                and total_expected is not None
                and len(all_sectors) >= total_expected
            )
            if is_complete:
                _SECTOR_LIST_CACHE = all_sectors
                _SECTOR_LIST_CACHE_TIME = current_time
                return all_sectors
            print(
                f"   ⚠️ 获取板块列表不完整 (尝试 {attempt+1}/3): "
                f"got={len(all_sectors)}, expected={total_expected}"
            )
        except Exception as e:
            print(f"   ⚠️ 获取板块列表失败 (尝试 {attempt+1}/2): {e}")
        time.sleep(0.3)

    _EASTMONEY_SECTOR_LIST_DOWN_UNTIL = time.time() + 300.0
    sina_sectors = _load_all_sectors_from_sina()
    if sina_sectors:
        _SECTOR_LIST_CACHE = sina_sectors
        _SECTOR_LIST_CACHE_TIME = current_time
        return sina_sectors

    return []


def get_sector_sentiment(stock_code: str, *, sector_info: Optional[Dict] = None) -> Dict:
    """
    获取板块情绪数据

    Args:
        stock_code: 股票代码 (例如: '688343', '000001')

    Returns:
        dict: 板块情绪数据
    """
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Referer': 'https://quote.eastmoney.com/'
    }

    try:
        if sector_info is None:
            sector_info = get_stock_sector_info(stock_code)
        if not isinstance(sector_info, dict):
            sector_info = {}
        sector_name = sector_info.get('sector_name', '未知')
        sector_code = sector_info.get('sector_code', '')

        if sector_name == '未知':
            return _get_default_sector_sentiment(sector_name)

        # 方法1: 优先尝试从东方财富网站抓取板块指数实时涨幅
        index_change = _get_sector_index_change(sector_name)

        if index_change is not None:
            change_pct = round(index_change, 2)
            turnover_rate = None  # 指数涨幅接口未提供换手率，保持缺失。

            sentiment_score = round(50 + (change_pct / 5.0) * 50, 1)
            sentiment_score = max(0, min(100, sentiment_score))

            if sentiment_score >= 65:
                overall = '强势领涨'
                emotion = 'bullish'
            elif sentiment_score >= 52:
                overall = '偏强'
                emotion = 'slightly_bullish'
            elif sentiment_score >= 48:
                overall = '震荡'
                emotion = 'neutral'
            elif sentiment_score >= 35:
                overall = '偏弱'
                emotion = 'slightly_bearish'
            else:
                overall = '弱势下跌'
                emotion = 'bearish'

            return {
                'sector_name': sector_name,
                'sentiment_score': sentiment_score,
                'overall': overall,
                'change_pct': change_pct,
                'turnover_rate': turnover_rate,
                'emotion': emotion,
                'data_source': 'eastmoney_index'
            }

        # 方法2: 如果抓取失败，使用成分股平均涨幅
        if sector_code:
            try:
                constituents_url = "http://push2.eastmoney.com/api/qt/clist/get"
                constituents_params = {
                    'pn': '1',
                    'pz': '200',
                    'po': '1',
                    'np': '1',
                    'fltt': '2',
                    'invt': '2',
                    'fid': 'f3',
                    'fs': f"b:{sector_code}",  # 使用板块代码
                    'fields': 'f12,f14,f3,f8'  # 代码、名称、涨跌幅、换手率
                }

                resp = requests.get(constituents_url, params=constituents_params, headers=headers, timeout=10)
                resp_data = resp.json()

                if resp_data.get('data') and resp_data['data'].get('diff'):
                    stocks = resp_data['data']['diff']
                    if stocks:
                        # 计算板块平均涨跌幅和换手率
                        changes = [s.get('f3') for s in stocks if isinstance(s.get('f3'), (int, float))]
                        turns = [s.get('f8') for s in stocks if isinstance(s.get('f8'), (int, float))]

                        if changes:
                            change_pct = round(sum(changes) / len(changes), 2)
                            turnover_rate = round(sum(turns) / len(turns), 2) if turns else None

                            # 计算板块情绪分数 (0-100)
                            sentiment_score = round(50 + (change_pct / 5.0) * 50, 1)
                            sentiment_score = max(0, min(100, sentiment_score))

                            # 情绪判断
                            if sentiment_score >= 65:
                                overall = '强势领涨'
                                emotion = 'bullish'
                            elif sentiment_score >= 52:
                                overall = '偏强'
                                emotion = 'slightly_bullish'
                            elif sentiment_score >= 48:
                                overall = '震荡'
                                emotion = 'neutral'
                            elif sentiment_score >= 35:
                                overall = '偏弱'
                                emotion = 'slightly_bearish'
                            else:
                                overall = '弱势下跌'
                                emotion = 'bearish'

                            return {
                                'sector_name': sector_name if sector_name != '未知' else '行业板块',
                                'sentiment_score': sentiment_score,
                                'overall': overall,
                                'change_pct': change_pct,
                                'turnover_rate': turnover_rate,
                                'emotion': emotion,
                                'data_source': 'eastmoney_constituents'
                            }
            except Exception as e:
                print(f"   ⚠️  通过板块代码获取数据失败: {str(e)}")

        # 方法2: 通过行业板块列表匹配（作为备选）
        # 优化: 使用全局缓存的板块列表，避免重复请求
        sectors = _get_all_sectors()

        if sectors:
            matched_sector = _match_sector_from_list(sectors, sector_name, sector_code)
            if matched_sector is not None:
                return _extract_sector_sentiment(matched_sector, sector_name)

        # 如果都失败，返回默认值
        return _get_default_sector_sentiment(sector_name)

    except Exception as e:
        print(f"   ⚠️  获取板块情绪失败: {str(e)}")
        return _get_default_sector_sentiment('未知')


_SECTOR_ALIAS_MAP = {
    # 电子与半导体
    '半导体': ['电子器件', '电子信息'],
    '元件': ['电子器件'],
    '消费电子': ['电子器件', '电子信息'],
    '光学光电子': ['电子器件'],
    '其他电子': ['电子器件'],
    '电子化学品': ['电子器件', '化工行业'],
    '军工电子': ['电子器件', '电子信息'],
    # 计算机与通信
    '软件开发': ['电子信息'],
    'IT服务': ['电子信息'],
    '计算机设备': ['电子信息'],
    '互联网服务': ['电子信息'],
    '通信设备': ['电子信息'],
    '通信服务': ['电子信息'],
    '电信运营': ['电子信息'],
    # 汽车与交运设备
    '汽车整车': ['汽车制造'],
    '商用车': ['汽车制造'],
    '乘用车': ['汽车制造'],
    '汽车零部件': ['汽车制造'],
    '汽车服务': ['汽车制造'],
    '摩托车及其他': ['摩托车', '汽车制造'],
    # 电力设备与新能源
    '光伏设备': ['发电设备', '电力行业'],
    '风电设备': ['发电设备', '电力行业'],
    '电源设备': ['发电设备', '电器行业'],
    '电网设备': ['发电设备', '电器行业'],
    '电机': ['电器行业', '机械行业'],
    '电池': ['电器行业', '化工行业'],
    '其他电源设备': ['发电设备', '电器行业'],
    # 有色与能源金属
    '锂': ['有色金属'],
    '能源金属': ['有色金属'],
    '小金属': ['有色金属'],
    '工业金属': ['有色金属'],
    '贵金属': ['有色金属'],
    '金属新材料': ['有色金属'],
    '稀土': ['有色金属'],
    '铜': ['有色金属'],
    '铝': ['有色金属'],
    '黄金': ['有色金属'],
    # 建筑与建材
    '基础建设': ['建筑建材', '公路桥梁'],
    '路桥施工': ['建筑建材', '公路桥梁'],
    '基建市政工程': ['建筑建材', '公路桥梁'],
    '房屋建设': ['建筑建材'],
    '装修装饰': ['建筑建材'],
    '专业工程': ['建筑建材'],
    '工程咨询服务': ['建筑建材'],
    '装修建材': ['建筑建材'],
    '水泥': ['水泥行业', '建筑建材'],
    '玻璃玻纤': ['玻璃行业', '建筑建材'],
    # 医药生物
    '化学制药': ['生物制药'],
    '中药': ['生物制药'],
    '生物制品': ['生物制药'],
    '医药商业': ['生物制药', '商业百货'],
    '医疗服务': ['生物制药', '医疗器械'],
    '医疗器械': ['医疗器械', '生物制药'],
    # 金融
    '银行': ['金融行业'],
    '城商行': ['金融行业'],
    '股份制银行': ['金融行业'],
    '国有大型银行': ['金融行业'],
    '农商行': ['金融行业'],
    '证券': ['金融行业'],
    '券商': ['金融行业'],
    '保险': ['金融行业'],
    '多元金融': ['金融行业'],
    # 食品饮料与酿酒
    '白酒': ['酿酒行业'],
    '非白酒': ['酿酒行业'],
    '啤酒': ['酿酒行业'],
    '饮料乳品': ['食品行业'],
    '食品加工': ['食品行业'],
    '休闲食品': ['食品行业'],
    '调味发酵品': ['食品行业'],
    '宠物食品': ['食品行业', '农林牧渔'],
    # 化工与材料
    '化学原料': ['化工行业'],
    '化学制品': ['化工行业'],
    '农化制品': ['农药化肥', '化工行业'],
    '化肥': ['农药化肥', '化工行业'],
    '农药': ['农药化肥', '化工行业'],
    '化学纤维': ['化纤行业', '化工行业'],
    '塑料': ['塑料制品', '化工行业'],
    '橡胶': ['化工行业', '塑料制品'],
    '非金属材料': ['化工行业', '玻璃行业'],
    '煤化工': ['化工行业', '煤炭行业'],
    '盐湖提锂': ['化工行业', '有色金属'],
    # 机械与军工
    '工程机械': ['机械行业'],
    '通用设备': ['机械行业'],
    '专用设备': ['机械行业'],
    '自动化设备': ['机械行业'],
    '轨交设备': ['机械行业'],
    '仪器仪表': ['仪器仪表', '机械行业'],
    '航空装备': ['飞机制造'],
    '航天装备': ['飞机制造'],
    '地面兵装': ['机械行业'],
    '航海装备': ['船舶制造'],
    # 煤炭、石油、钢铁、公用事业与环保
    '煤炭开采': ['煤炭行业'],
    '焦炭': ['煤炭行业'],
    '油气开采': ['石油行业'],
    '炼化及贸易': ['石油行业'],
    '油服工程': ['石油行业'],
    '普钢': ['钢铁行业'],
    '特钢': ['钢铁行业'],
    '冶钢原料': ['钢铁行业'],
    '电力': ['电力行业'],
    '火力发电': ['电力行业'],
    '水力发电': ['电力行业'],
    '光伏发电': ['电力行业'],
    '风力发电': ['电力行业'],
    '核力发电': ['电力行业'],
    '燃气': ['供水供气'],
    '水务': ['供水供气', '环保行业'],
    '环境治理': ['环保行业'],
    '环保设备': ['环保行业'],
    # 轻工、农林、商贸、地产、交运、传媒、家电、纺服
    '造纸': ['造纸行业'],
    '包装印刷': ['印刷包装'],
    '家居用品': ['家具行业'],
    '文娱用品': ['其它行业'],
    '养殖业': ['农林牧渔'],
    '种植业': ['农林牧渔'],
    '农产品加工': ['农林牧渔', '食品行业'],
    '饲料': ['农林牧渔'],
    '渔业': ['农林牧渔'],
    '动物保健': ['农林牧渔', '生物制药'],
    '一般零售': ['商业百货'],
    '商贸零售': ['商业百货'],
    '专业连锁': ['商业百货'],
    '旅游零售': ['商业百货', '酒店旅游'],
    '贸易': ['物资外贸', '商业百货'],
    '饰品': ['商业百货'],
    '珠宝首饰': ['商业百货'],
    '房地产开发': ['房地产'],
    '房地产服务': ['房地产'],
    '物流': ['交通运输'],
    '航运港口': ['交通运输'],
    '航空机场': ['交通运输'],
    '铁路公路': ['公路桥梁', '交通运输'],
    '游戏': ['传媒娱乐'],
    '影视院线': ['传媒娱乐'],
    '广告营销': ['传媒娱乐'],
    '出版': ['传媒娱乐'],
    '数字媒体': ['传媒娱乐'],
    '电视广播': ['传媒娱乐'],
    '旅游及景区': ['酒店旅游'],
    '酒店餐饮': ['酒店旅游'],
    '白色家电': ['家电行业'],
    '黑色家电': ['家电行业'],
    '小家电': ['家电行业'],
    '厨卫电器': ['家电行业'],
    '照明设备': ['家电行业', '电器行业'],
    '家电零部件': ['家电行业', '电器行业'],
    '纺织制造': ['纺织行业'],
    '服装家纺': ['服装鞋类'],
    '综合': ['综合行业'],
}

_SECTOR_KEYWORD_RULES = (
    (('锂', '钴', '镍', '稀土', '有色', '铜', '铝', '黄金', '金属'), ('有色金属',)),
    (('路桥', '基建', '施工', '建筑', '工程', '装饰', '建材'), ('建筑建材', '公路桥梁')),
    (('光伏', '风电', '电源', '储能', '电网'), ('发电设备', '电力行业')),
    (('证券', '券商', '银行', '保险', '信托', '期货', '金融'), ('金融行业',)),
    (('白酒', '啤酒', '黄酒', '红酒', '酿酒', '酒'), ('酿酒行业',)),
    (('医药', '制药', '中药', '药业', '生物'), ('生物制药',)),
    (('医疗器械', '医疗'), ('医疗器械', '生物制药')),
    (('半导体', '芯片', '集成电路', '元件', '光学', '面板', '电子'), ('电子器件', '电子信息')),
    (('软件', '通信', '计算机', '互联网', '算力', '数据', '信息'), ('电子信息',)),
    (('汽车', '乘用车', '商用车', '汽配', '车'), ('汽车制造',)),
    (('化肥', '农药', '农化'), ('农药化肥', '化工行业')),
    (('化工', '化学', '钾', '磷', '氟', '氯碱', '纯碱', '聚氨酯'), ('化工行业',)),
    (('造纸', '纸业'), ('造纸行业',)),
    (('煤炭', '煤电', '焦炭'), ('煤炭行业',)),
    (('电力', '发电', '火电', '水电', '核电', '绿电', '热电'), ('电力行业',)),
    (('环保', '环境', '固废', '水务'), ('环保行业', '供水供气')),
    (('机械', '重工', '设备', '轴承', '机床'), ('机械行业',)),
    (('钢铁', '特钢', '普钢'), ('钢铁行业',)),
    (('石油', '油气', '炼化', '石化'), ('石油行业',)),
    (('食品', '乳品', '调味', '宠物', '零食'), ('食品行业',)),
    (('农', '牧', '渔', '养殖', '种植', '饲料'), ('农林牧渔',)),
    (('家电', '电器', '照明'), ('家电行业', '电器行业')),
    (('百货', '零售', '商贸', '珠宝', '黄金珠宝'), ('商业百货',)),
    (('传媒', '影视', '游戏', '出版', '文旅', '文化', '广告'), ('传媒娱乐', '酒店旅游')),
    (('旅游', '景区', '酒店', '餐饮'), ('酒店旅游',)),
    (('地产', '物业', '园区'), ('房地产', '开发区')),
    (('物流', '港口', '航运', '航空', '机场', '铁路', '高速'), ('交通运输', '公路桥梁')),
    (('纺织', '印染'), ('纺织行业',)),
    (('服装', '家纺', '鞋'), ('服装鞋类',)),
)


def _match_sector_from_list(sectors: list, sector_name: str, sector_code: str = '') -> Optional[Dict]:
    """Match a stock's industry name/code against Eastmoney or Sina industry board rows."""
    import re

    # 1. Exact name or board code match
    for sector in sectors:
        if not isinstance(sector, dict):
            continue
        if sector.get('f14', '') == sector_name or (sector_code and sector.get('f12', '') == sector_code):
            return sector

    normalized_name = re.sub(r'(行业|板块|指数|概念|产业|Ⅱ|Ⅰ)', '', str(sector_name or '')).strip()
    if not normalized_name:
        return None

    # 2. Explicit alias mapping (Eastmoney & Shenwan L2/L3 -> Sina 49 industry boards)
    alias_targets = list(_SECTOR_ALIAS_MAP.get(sector_name, [])) + list(_SECTOR_ALIAS_MAP.get(normalized_name, []))
    # 3. Keyword fallback rules for sub-industry labels not listed verbatim
    for keywords, boards in _SECTOR_KEYWORD_RULES:
        if any(kw in normalized_name for kw in keywords):
            for board in boards:
                if board not in alias_targets:
                    alias_targets.append(board)

    target_candidates = [normalized_name] + [
        re.sub(r'(行业|板块|指数|概念|产业|Ⅱ|Ⅰ)', '', a).strip()
        for a in alias_targets
    ]
    seen = set()
    for cand in target_candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        for sector in sectors:
            if not isinstance(sector, dict):
                continue
            sector_title = sector.get('f14', '')
            normalized_title = re.sub(r'(行业|板块|指数|概念|产业|Ⅱ|Ⅰ)', '', str(sector_title or '')).strip()
            if normalized_title and (cand in normalized_title or normalized_title in cand):
                return sector
    return None


def _extract_sector_sentiment(sector: Dict, sector_name: str) -> Dict:
    """
    从板块数据中提取情绪信息

    Args:
        sector: 板块数据字典
        sector_name: 板块名称

    Returns:
        dict: 板块情绪数据
    """
    raw_change = sector.get('f3')
    raw_turnover = sector.get('f8')
    try:
        change_pct = float(raw_change)
        if not math.isfinite(change_pct):
            raise ValueError('non-finite change')
    except (TypeError, ValueError, OverflowError):
        unavailable = _get_default_sector_sentiment(sector_name)
        unavailable.update({'data_source': 'eastmoney', 'reason': 'missing_or_invalid_f3'})
        return unavailable
    change_pct = round(change_pct, 2)
    try:
        turnover_rate = float(raw_turnover)
        if not math.isfinite(turnover_rate):
            turnover_rate = None
        else:
            turnover_rate = round(turnover_rate, 2)
    except (TypeError, ValueError, OverflowError):
        turnover_rate = None

    raw_as_of = sector.get('data_as_of') or sector.get('as_of')
    try:
        raw_as_of_str = str(raw_as_of or '').strip()
        if not raw_as_of_str:
            raise ValueError('empty timestamp')
        parsed_as_of = datetime.fromisoformat(raw_as_of_str.replace('Z', '+00:00'))
        source_as_of = raw_as_of_str if len(raw_as_of_str) > 10 else parsed_as_of.date().isoformat()
    except (TypeError, ValueError):
        unavailable = _get_default_sector_sentiment(sector_name)
        unavailable.update({
            'change_pct': change_pct, 'turnover_rate': turnover_rate,
            'data_source': 'eastmoney', 'data_scope': 'sector',
            'reason': 'sector_quote_timestamp_missing',
        })
        return unavailable

    # 东财行业板块接口 f3/f8 是百分比数值（如 2.34 表示 2.34%）；缺换手率时不补0。
    # 计算板块情绪分数 (0-100)
    sentiment_score = round(50 + (change_pct / 5.0) * 50, 1)
    sentiment_score = max(0, min(100, sentiment_score))

    # 情绪判断
    if sentiment_score >= 65:
        overall = '强势领涨'
        emotion = 'bullish'
    elif sentiment_score >= 52:
        overall = '偏强'
        emotion = 'slightly_bullish'
    elif sentiment_score >= 48:
        overall = '震荡'
        emotion = 'neutral'
    elif sentiment_score >= 35:
        overall = '偏弱'
        emotion = 'slightly_bearish'
    else:
        overall = '弱势下跌'
        emotion = 'bearish'

    return {
        'sector_name': sector_name if sector_name != '未知' else sector.get('f14', '未知'),
        'sentiment_score': sentiment_score,
        'overall': overall,
        'change_pct': change_pct,
        'turnover_rate': turnover_rate,
        'emotion': emotion,
        'data_source': str(sector.get('data_source') or 'eastmoney'),
        'available': True,
        'data_status': 'available',
        'data_scope': 'sector',
        'data_as_of': source_as_of,
    }


def _get_stock_name(stock_code: str, headers: Dict) -> str:
    """
    获取股票名称

    Args:
        stock_code: 股票代码
        headers: 请求头

    Returns:
        str: 股票名称
    """
    try:
        # 使用 ulist.np 替代 stock/get
        url = "http://push2.eastmoney.com/api/qt/ulist.np/get"
        params = {
            'secids': f"{'1' if stock_code.startswith('6') else '0'}.{stock_code}",
            'fltt': '2',
            'fields': 'f14'  # 股票名称
        }

        response = requests.get(url, params=params, headers=headers, timeout=10)
        data = response.json()

        if data and data.get('data') and data['data'].get('diff'):
            return data['data']['diff'][0].get('f14', '')
        return ''
    except Exception:
        return ''


def _get_market_average_sector_sentiment() -> Dict:
    """
    获取市场整体行业平均情绪
    当无法获取个股所属行业时的备用方案

    Returns:
        dict: 市场整体行业情绪
    """
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Referer': 'http://quote.eastmoney.com/'
    }

    try:
        pro = _get_tushare_pro()
        if pro and hasattr(pro, 'moneyflow_mkt_dc'):
            trade_date = _resolve_latest_trade_date(pro, datetime.now())
            rows = _fetch_moneyflow_mkt_dc_all(trade_date)
            if not rows:
                trade_date = _resolve_latest_trade_date(pro, datetime.now() - timedelta(days=1))
                rows = _fetch_moneyflow_mkt_dc_all(trade_date)
            if rows:
                picked = None
                for r in rows:
                    if not isinstance(r, dict):
                        continue
                    name = str(r.get('name', '') or '')
                    observed_change = r.get('pct_change')
                    if observed_change is None:
                        observed_change = r.get('change_pct')
                    try:
                        observed_change = float(observed_change)
                        valid_change = math.isfinite(observed_change)
                    except (TypeError, ValueError, OverflowError):
                        valid_change = False
                    if not valid_change:
                        continue
                    if not picked:
                        picked = r
                    if name and ('沪' in name or '上证' in name):
                        picked = r
                        break

                if picked:
                    net_amount_wan = None
                    try:
                        if picked.get('net_amount') is not None:
                            net_amount_wan = round(float(picked.get('net_amount')) / 10000.0, 2)
                    except Exception:
                        net_amount_wan = None

                    change_pct = picked.get('pct_change')
                    if change_pct is None:
                        change_pct = picked.get('change_pct')
                    change_pct = round(float(change_pct), 2)

                    sentiment_score = round(50 + (change_pct / 5.0) * 50, 1)
                    sentiment_score = max(0, min(100, sentiment_score))

                    if sentiment_score >= 65:
                        overall = '市场强势'
                        emotion = 'bullish'
                    elif sentiment_score >= 52:
                        overall = '市场偏强'
                        emotion = 'slightly_bullish'
                    elif sentiment_score >= 48:
                        overall = '市场震荡'
                        emotion = 'neutral'
                    elif sentiment_score >= 35:
                        overall = '市场偏弱'
                        emotion = 'slightly_bearish'
                    else:
                        overall = '市场弱势'
                        emotion = 'bearish'

                    return {
                        'sector_name': str(picked.get('name', '') or '市场整体'),
                        'sentiment_score': sentiment_score,
                        'overall': overall,
                        'change_pct': change_pct,
                        'turnover_rate': None,
                        'emotion': emotion,
                        'data_source': 'tushare_moneyflow_mkt_dc',
                        'trade_date': trade_date,
                        'net_amount': net_amount_wan,
                        '_amount_unit': '万元',
                        'net_amount_rate': picked.get('net_amount_rate'),
                    }

        # 获取所有行业板块涨跌数据
        sector_url = "http://push2.eastmoney.com/api/qt/clist/get"
        sector_params = {
            'pn': '1',
            'pz': '100',
            'po': '1',
            'np': '1',
            'fltt': '2',
            'invt': '2',
            'fid': 'f3',
            'fs': 'm:90 t:2',  # 行业板块
            'fields': 'f12,f14,f3,f8'  # 代码、名称、涨跌幅、换手率
        }

        response = requests.get(sector_url, params=sector_params, headers=headers, timeout=10)

        if response.status_code == 200:
            data = response.json()
            if data and data.get('data') and data['data'].get('diff'):
                sectors = data['data']['diff']

                # 计算所有行业平均涨跌和换手
                changes = [s.get('f3') for s in sectors if isinstance(s.get('f3'), (int, float))]
                turns = [s.get('f8') for s in sectors if isinstance(s.get('f8'), (int, float))]

                if changes:
                    avg_change = round(sum(changes) / len(changes), 2)
                    avg_turnover = round(sum(turns) / len(turns), 2) if turns else None

                    # 计算情绪分数
                    sentiment_score = round(50 + (avg_change / 5.0) * 50, 1)
                    sentiment_score = max(0, min(100, sentiment_score))

                    # 情绪判断
                    if sentiment_score >= 65:
                        overall = '市场强势'
                        emotion = 'bullish'
                    elif sentiment_score >= 52:
                        overall = '市场偏强'
                        emotion = 'slightly_bullish'
                    elif sentiment_score >= 48:
                        overall = '市场震荡'
                        emotion = 'neutral'
                    elif sentiment_score >= 35:
                        overall = '市场偏弱'
                        emotion = 'slightly_bearish'
                    else:
                        overall = '市场弱势'
                        emotion = 'bearish'

                    return {
                        'sector_name': '市场整体',
                        'sentiment_score': sentiment_score,
                        'overall': overall,
                        'change_pct': avg_change,
                        'turnover_rate': avg_turnover,
                        'emotion': emotion,
                        'data_source': 'market_average'
                    }

    except Exception as e:
        print(f"   ⚠️  获取市场整体情绪失败: {str(e)}")

    return _get_default_sector_sentiment()


def _get_default_sector_sentiment(sector_name: str = '未知') -> Dict:
    """
    返回明确不可用的板块情绪状态。

    没有可核验的个股所属板块行情时，不用 50 分/0 涨幅伪装成中性实测值。

    Args:
        sector_name: 板块名称

    Returns:
        dict: 默认板块情绪数据
    """
    return {
        'sector_name': str(sector_name) if sector_name else '未知',
        'sentiment_score': None,
        'overall': '数据不足',
        'change_pct': None,
        'turnover_rate': None,
        'emotion': 'unknown',
        'data_source': 'default',
        'data_status': 'unavailable',
        'data_scope': 'unknown',
        'available': False,
        'reason': 'no_verified_sector_observation',
    }


# ============ 备用数据源: 新浪财经 ============

def _scrape_sina_industry(stock_code: str) -> str:
    """
    从新浪财经网页抓取行业信息
    """
    try:
        url = f"http://vip.stock.finance.sina.com.cn/corp/go.php/vCI_CorpInfo/stockid/{stock_code}.phtml"
        resp = requests.get(url, timeout=5)
        resp.encoding = 'gbk'
        
        if resp.status_code != 200:
            return '未知'
            
        soup = BeautifulSoup(resp.text, 'html.parser')
        target = soup.find(string=re.compile("所属行业"))
        
        if target:
            parent = target.parent
            if parent.name == 'a':
                href = parent.get('href')
                if href:
                    try:
                        resp2 = requests.get(href, timeout=5)
                        resp2.encoding = 'gbk'
                        if resp2.status_code == 200:
                            soup2 = BeautifulSoup(resp2.text, 'html.parser')
                            tables = soup2.find_all('table')
                            
                            for table in tables:
                                if "所属行业" in table.get_text():
                                    rows = table.find_all('tr')
                                    
                                    # Helper to get clean text
                                    def get_clean_text(r_idx, c_idx):
                                        if r_idx < len(rows):
                                            r = rows[r_idx]
                                            cs = r.find_all(['td', 'th'])
                                            if c_idx < len(cs):
                                                return cs[c_idx].get_text().strip()
                                        return None

                                    for k, row in enumerate(rows):
                                        cols = row.find_all(['td', 'th'])
                                        for j, col in enumerate(cols):
                                            if "所属行业" in col.get_text():
                                                # Strategy 1: Check next column in same row
                                                val = get_clean_text(k, j+1)
                                                if val and "同行业" not in val and "所属行业" not in val:
                                                    return val
                                                
                                                # Strategy 2: Check same column in next row
                                                val = get_clean_text(k+1, j)
                                                if val:
                                                    if "所属行业" in val or "同行业" in val:
                                                        # It's likely another header, try row k+2
                                                        val2 = get_clean_text(k+2, j)
                                                        if val2:
                                                            return val2
                                                    else:
                                                        return val
                                                    
                                                # Strategy 3: Check first column of next row (if j > 0)
                                                if j > 0:
                                                    val = get_clean_text(k+1, 0)
                                                    if val:
                                                        if "所属行业" in val or "同行业" in val:
                                                             val2 = get_clean_text(k+2, 0)
                                                             if val2:
                                                                 return val2
                                                        else:
                                                            return val
                    except Exception:
                        pass
            
            # Fallback: Check if it's in a table row on the main page
            table_row = target.find_parent('tr')
            if table_row:
                cells = table_row.find_all('td')
                for i, cell in enumerate(cells):
                    if "所属行业" in cell.get_text():
                        if i + 1 < len(cells):
                            return cells[i+1].get_text().strip()
                            
    except Exception as e:
        print(f"   ⚠️  新浪网页抓取失败: {str(e)}")
        
    return '未知'

def _get_sector_info_from_sina(stock_code: str) -> Dict:
    """
    从新浪财经获取板块信息(备用数据源)

    Args:
        stock_code: 股票代码

    Returns:
        dict: 板块信息
    """
    try:
        # 新浪财经股票详情API
        # 需要添加市场前缀: sh/sz/bj
        if stock_code.startswith('6') or stock_code.startswith('900'):
            prefix = 'sh'
        elif stock_code.startswith(('0', '3', '200')):
            prefix = 'sz'
        elif stock_code.startswith(('8', '4', '92')):
            prefix = 'bj'
        else:
            prefix = 'sh' if stock_code.startswith('6') else 'sz'

        market_code = f"{prefix}{stock_code}"

        url = f"http://hq.sinajs.cn/list={market_code}"
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Referer': 'http://finance.sina.com.cn/'
        }

        response = requests.get(url, headers=headers, timeout=10)

        if response.status_code != 200:
            return {'success': False}

        # 解析返回数据
        content = response.text
        if not content or 'var hq_str' not in content:
            return {'success': False}

        # 提取数据: var hq_str_sz301308="数据";
        match = re.search(r'var hq_str_.*?="(.*?)"', content)
        if not match:
            return {'success': False}

        data = match.group(1).split(',')
        if len(data) < 30:
            return {'success': False}

        # 新浪数据格式: 0=name, 1=开盘, 2=昨收, 3=当前, ...
        stock_name = data[0] if len(data) > 0 else ''
        try:
            price_candidate = float(data[3]) if len(data) > 3 and data[3] else None
            current_price = price_candidate if price_candidate is not None and math.isfinite(price_candidate) and price_candidate > 0 else None
        except (TypeError, ValueError, OverflowError):
            current_price = None

        # 使用网页抓取获取行业信息
        industry = _scrape_sina_industry(stock_code)

        # 如果行业为未知，返回失败以尝试其他数据源
        if industry == '未知':
            return {'success': False}

        return {
            'success': True,
            'data_source': 'sina',
            'sector_name': industry,
            'stock_name': stock_name,
            'current_price': round(current_price, 2) if current_price is not None else None,
            'industry': industry,
            'concept_sectors': [industry]
        }

    except Exception as e:
        print(f"   ⚠️  新浪财经获取失败: {str(e)}")
        return {'success': False}


def _get_sector_info_from_tencent(stock_code: str) -> Dict:
    """
    从腾讯财经获取板块信息(备用数据源)

    Args:
        stock_code: 股票代码

    Returns:
        dict: 板块信息
    """
    try:
        # 腾讯财经API
        if stock_code.startswith('6') or stock_code.startswith('900'):
            prefix = 'sh'
        elif stock_code.startswith(('0', '3', '200')):
            prefix = 'sz'
        elif stock_code.startswith(('8', '4', '92')):
            prefix = 'bj'
        else:
            prefix = 'sh' if stock_code.startswith('6') else 'sz'

        market_code = f"{prefix}{stock_code}"

        url = f"http://qt.gtimg.cn/q={market_code}"
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Referer': 'http://gu.qq.com/'
        }

        response = requests.get(url, headers=headers, timeout=10)

        if response.status_code != 200:
            return {'success': False}

        # 解析返回数据
        content = response.text
        if not content or 'v_' not in content:
            return {'success': False}

        # 提取数据: v_sz301308="xx~name~..."
        match = re.search(r'v_.*?="(.*?)"', content)
        if not match:
            return {'success': False}

        data = match.group(1).split('~')
        if len(data) < 45:
            return {'success': False}

        # 腾讯数据格式: 1=name, 3=当前价, ...
        stock_name = data[1] if len(data) > 1 else ''
        try:
            price_candidate = float(data[3]) if len(data) > 3 and data[3] else None
            current_price = price_candidate if price_candidate is not None and math.isfinite(price_candidate) and price_candidate > 0 else None
        except (TypeError, ValueError, OverflowError):
            current_price = None

        # 打印调试信息，查看行业字段位置
        if len(data) > 47:
            print(f"   🔍 腾讯API返回数据长度: {len(data)}, 部分字段: ")
            print(f"       字段1: {data[1] if len(data) > 1 else 'N/A'}")
            print(f"       字段45(行业代码): {data[45] if len(data) > 45 else 'N/A'}")
            print(f"       字段46(行业名称): {data[46] if len(data) > 46 else 'N/A'}")

        # 尝试多个位置的行业字段
        industry = '未知'
        candidate_fields = []
        if len(data) > 45:
            candidate_fields.append(data[45])
        if len(data) > 46:
            candidate_fields.append(data[46])
        if len(data) > 47:
            candidate_fields.append(data[47])

        for field in candidate_fields:
            if _is_placeholder_text(field) or _is_numeric_text(field):
                continue
            industry = str(field).strip()
            if industry:
                break

        if industry == '未知' or _is_numeric_text(industry):
            return {'success': False}

        return {
            'success': True,
            'data_source': 'tencent',
            'sector_name': industry,
            'stock_name': stock_name,
            'current_price': round(current_price, 2) if current_price is not None else None,
            'industry': industry,
            'concept_sectors': [industry]
        }

    except Exception as e:
        print(f"   ⚠️  腾讯财经获取失败: {str(e)}")
        return {'success': False}


def _get_industry_from_web(stock_code: str) -> Optional[str]:
    """
    从网页爬取行业信息(最后的兜底方案)

    Args:
        stock_code: 股票代码

    Returns:
        str: 行业名称或None
    """
    try:
        # 使用东方财富网页版
        market_code = f"{'1' if stock_code.startswith('6') else '0'}.{stock_code}"
        url = f"http://quote.eastmoney.com/{market_code}.html"

        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        }

        response = requests.get(url, headers=headers, timeout=10)

        if response.status_code == 200:
            content = response.text

            # 尝试从网页中提取行业信息
            # 方法1: 查找"所属行业"或"行业"标签
            patterns = [
                r'所属行业[：:]\s*<[^>]*>(.*?)</',
                r'行业[：:]\s*<[^>]*>(.*?)</',
                r'所属行业.*?title="(.*?)"',
            ]

            for pattern in patterns:
                match = re.search(pattern, content)
                if match:
                    industry = match.group(1).strip()
                    if industry and industry != '' and len(industry) < 20:
                        return industry

        return None

    except Exception:
        return None


# ============ 集成多数据源 ============

def get_stock_sector_info_multi_source(stock_code: str) -> Dict:
    """
    多数据源获取板块信息(自动切换)
    优先级: 缓存 -> Tushare -> 东方财富 -> 新浪财经 -> 腾讯财经

    Args:
        stock_code: 股票代码

    Returns:
        dict: 板块信息
    """
    cached_name = cache_manager.get('sector_name', stock_code)
    if isinstance(cached_name, str) and cached_name.strip() and cached_name.strip() != '未知':
        return {
            'success': True,
            'data_source': 'cache',
            'sector_name': cached_name,
            'stock_name': '',
            'current_price': None,
            'industry': cached_name,
            'concept_sectors': [cached_name]
        }

    # 优先从tushare缓存获取 (稳定,一次加载全部)
    tushare_result = _get_industry_from_tushare(stock_code)
    if tushare_result:
        sector_name = tushare_result.get('sector_name', '')
        if sector_name and sector_name != '未知':
            cache_manager.set('sector_name', sector_name, stock_code)
            print(f"   ✅ Tushare行业缓存命中: {sector_name}")
        return tushare_result

    print(f"   🔄 尝试多数据源获取板块信息...")

    # 1. 尝试东方财富
    print(f"   📊 [1/3] 尝试东方财富API...")
    try:
        result = get_stock_sector_info(stock_code)
        if isinstance(result, dict) and result.get('sector_name', '未知') != '未知':
            sector_name = result.get('sector_name')
            if isinstance(sector_name, str) and sector_name.strip() and sector_name.strip() != '未知':
                cache_manager.set('sector_name', sector_name, stock_code)

            source = result.get('data_source') or 'eastmoney'
            if source == 'sina':
                print(f"   ✅ 新浪财经获取成功: {result.get('sector_name')}")
            elif source == 'tencent':
                print(f"   ✅ 腾讯财经获取成功: {result.get('sector_name')}")
            else:
                print(f"   ✅ 东方财富获取成功: {result.get('sector_name')}")
            return result
    except Exception as e:
        print(f"   ⚠️ 东方财富API失败: {str(e)}")

    # 2. 尝试新浪财经
    print(f"   📊 [2/3] 尝试新浪财经API...")
    result = _get_sector_info_from_sina(stock_code)
    if result.get('success') and result.get('sector_name', '未知') != '未知':
        sector_name = result.get('sector_name')
        if isinstance(sector_name, str) and sector_name.strip() and sector_name.strip() != '未知':
            cache_manager.set('sector_name', sector_name, stock_code)
        print(f"   ✅ 新浪财经获取成功: {result.get('sector_name')}")
        return result
    else:
        print(f"   ⚠️ 新浪财经未获取到板块信息")

    # 3. 尝试腾讯财经
    print(f"   📊 [3/3] 尝试腾讯财经API...")
    result = _get_sector_info_from_tencent(stock_code)
    if result.get('success') and result.get('sector_name', '未知') != '未知':
        sector_name = result.get('sector_name')
        if isinstance(sector_name, str) and sector_name.strip() and sector_name.strip() != '未知':
            cache_manager.set('sector_name', sector_name, stock_code)
        print(f"   ✅ 腾讯财经获取成功: {result.get('sector_name')}")
        return result
    else:
        print(f"   ⚠️ 腾讯财经未获取到板块信息")

    # 全部失败，返回默认值
    print(f"   ❌ 所有数据源均失败")
    return {
        'success': False,
        'data_source': 'none',
        'sector_name': '未知',
        'stock_name': '',
        'current_price': None,
        'industry': '未知',
        'concept_sectors': []
    }


def get_sector_sentiment_multi_source(stock_code: str, *, sector_info: Optional[Dict] = None) -> Dict:
    """
    多数据源获取板块情绪(自动切换)
    策略: 如果无法获取个股所属行业，使用全市场行业平均情绪

    Args:
        stock_code: 股票代码

    Returns:
        dict: 板块情绪
    """
    try:
        cached = cache_manager.get('sector', stock_code)
        if isinstance(cached, dict):
            cached_source = str(cached.get('data_source') or '').strip().lower()
            cached_scope = str(cached.get('data_scope') or 'sector').strip().lower()
            cached_name = str(cached.get('sector_name') or '').strip()
            if (cached_source not in ('', 'default', 'none', 'market_average',
                                      'tushare_moneyflow_mkt_dc')
                    and cached_scope != 'market'
                    and cached.get('available') is not False
                    and cached_name not in ('', '未知', 'N/A', '综合')):
                return cached
    except Exception:
        pass

    result = _get_sector_sentiment_from_moneyflow_ind_dc(stock_code)
    if isinstance(result, dict) and result.get('data_source') == 'tushare_moneyflow_ind_dc':
        try:
            cache_manager.set('sector', result, stock_code)
        except Exception:
            pass
        return result

    result = (get_sector_sentiment(stock_code, sector_info=sector_info)
              if sector_info is not None else get_sector_sentiment(stock_code))
    if result.get('data_source') != 'default':
        try:
            cache_manager.set('sector', result, stock_code)
        except Exception:
            pass
        return result

    print(f"   ⚠️  无法获取个股板块情绪，使用市场整体情绪")
    result = _get_market_average_sector_sentiment()
    result = dict(result or {})
    result.update(data_scope='market', available=False)
    # A market-wide fallback is not a per-stock sector observation. Keep it
    # out of the stock-keyed cache so it cannot suppress a later real retry.
    return result


def _get_sector_index_change(sector_name: str) -> Optional[float]:
    """
    使用Playwright从东方财富网站抓取板块指数实时涨幅

    Args:
        sector_name: 板块名称（如"光伏设备"）

    Returns:
        float: 板块指数涨跌幅，失败返回None
    """
    try:
        from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

        sector_url_map = {
            '光伏设备': 'https://quote.eastmoney.com/bk/0907001.html',
        }

        target_url = sector_url_map.get(sector_name)
        if not target_url:
            return None

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                viewport={'width': 1920, 'height': 1080}
            )
            page = context.new_page()

            try:
                page.goto(target_url, wait_until='domcontentloaded', timeout=30000)
                page.wait_for_timeout(5000)

                content = page.content()

                patterns = [
                    r'当前涨跌幅["\']?\s*[:：]\s*["\']?([+-]?\d+\.?\d*)%?',
                    r'"f3"\s*:\s*([+-]?\d+\.?\d*)',
                    r'data-value\s*=\s*["\']?([+-]?\d+\.?\d*)',
                    r'change["\']?\s*[:＝=]\s*["\']?([+-]?\d+\.?\d*)',
                    r'涨幅["\']?\s*[:：]\s*([+-]?\d+\.?\d*)',
                ]

                for pattern in patterns:
                    match = re.search(pattern, content)
                    if match:
                        change_str = match.group(1)
                        try:
                            change = float(change_str)
                            if abs(change) <= 15:
                                return change
                        except Exception:
                            continue

                return None

            except PlaywrightTimeout:
                return None
            finally:
                browser.close()

    except ImportError:
        print("   ⚠️  Playwright未安装，无法抓取板块指数数据")
        return None
    except Exception as e:
        print(f"   ⚠️  抓取板块指数数据失败: {str(e)}")
        return None


if __name__ == "__main__":
    # 测试代码
    test_code = "688343"

    print(f"测试获取股票 {test_code} 的板块信息...")
    sector_info = get_stock_sector_info(test_code)
    print(f"板块信息: {sector_info}")

    print(f"\n测试获取股票 {test_code} 的板块情绪...")
    sector_sentiment = get_sector_sentiment(test_code)
    print(f"板块情绪: {sector_sentiment}")
