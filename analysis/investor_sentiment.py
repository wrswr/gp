#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
股民情绪分析模块
分析股吧评论、社交媒体讨论等股民情绪指标
"""

import os
import pandas as pd
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

import requests
import json
import time
import random
import logging
from pathlib import Path
import sys
import re
import unicodedata

# 添加项目根目录到路径
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from analysis.dynamic_crawler import DynamicCrawler
from analysis.sector_api import (
    get_stock_sector_info_multi_source,  # 多数据源版本
    get_sector_sentiment_multi_source    # 多数据源版本
)
from analysis.sentiment_cache_manager import get_sentiment_cache
import threading
import math

logger = logging.getLogger(__name__)

# 【优化】全局请求锁字典，避免并发重复查询同一股票
_request_locks = {}
_locks_lock = threading.Lock()


class InvestorSentimentAnalyzer:
    """股民情绪分析器"""

    def __init__(self, stock_code):
        """
        初始化股民情绪分析器

        Args:
            stock_code: 股票代码 (例如: '688343', '000001')
        """
        self.stock_code = stock_code
        self.headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'application/json, text/plain, */*',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Accept-Encoding': 'gzip, deflate, br',
            'Connection': 'keep-alive',
            'Referer': 'http://quote.eastmoney.com/',
            'Origin': 'http://quote.eastmoney.com',
            'Cache-Control': 'no-cache',
            'Pragma': 'no-cache',
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-site'
        }

        # 使用全局缓存管理器
        self.global_cache = get_sentiment_cache()
        flag = os.environ.get('KRONOS_DISABLE_PLAYWRIGHT_GUBA', '1').strip().lower()
        self.disable_playwright_guba = flag in {'1', 'true', 'yes', 'on'}

        # 轻量缓存目录（用于网络不稳定时的短期回退）
        try:
            self.cache_dir = project_root / 'cache'
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            # 缓存目录创建失败不影响主流程
            self.cache_dir = project_root

        # 直连 HTTP 行情/快讯兜底，懒加载（见 _get_http_fallback）
        self._http_fallback = None

    def _get_http_fallback(self):
        """直连 HTTP 兜底实例（懒加载）：Tencent/Sina 行情 + 金十/东财快讯。"""
        if self._http_fallback is None:
            from analysis.data_sources_fallback import DirectHTTPFallback
            self._http_fallback = DirectHTTPFallback()
        return self._http_fallback

    # === 缓存与备用源工具方法 ===
    def _get_data_via_curl(self, url, params):
        """HTTP fallback; keep the legacy method name for existing callers.

        The Docker runtime does not require a separate curl executable. Requests
        retries the same provider URL with the fallback User-Agent and lets the
        HTTP client encode query parameters safely.
        """
        max_retries = 3
        last_error = None
        fallback_headers = {
            'User-Agent': 'curl/8.6.0',
            'Accept': 'application/json, text/plain, */*',
            'Referer': self.headers.get('Referer', 'http://quote.eastmoney.com/'),
        }
        for attempt in range(max_retries):
            try:
                response = requests.get(
                    url, params=params, headers=fallback_headers, timeout=10,
                )
                response.raise_for_status()
                payload = response.json()
                return payload if isinstance(payload, dict) else None
            except Exception as exc:
                last_error = exc
                # A refused local proxy is a deterministic environment failure;
                # repeating the same request only stalls every stock review.
                if isinstance(exc, requests.exceptions.ProxyError):
                    break
                if attempt < max_retries - 1:
                    time.sleep(0.25)
        if last_error is not None:
            logger.warning("Fallback HTTP request failed: %s", type(last_error).__name__)
        return None

    def _cache_path(self, key: str) -> Path:
        try:
            return (self.cache_dir / f"{key}.json")
        except Exception:
            return (project_root / f"{key}.json")

    def _read_cache(self, key: str, max_age_sec: int = 600):
        try:
            p = self._cache_path(key)
            if not p.exists():
                return None
            mtime = p.stat().st_mtime
            if (time.time() - mtime) > max_age_sec:
                return None
            with p.open('r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return None

    def _write_cache(self, key: str, data):
        try:
            p = self._cache_path(key)
            with p.open('w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False)
        except Exception:
            # 写缓存失败不影响主流程
            pass

    def _to_float(self, v):
        try:
            if v is None:
                return None
            if isinstance(v, (int, float)):
                return float(v)
            s = str(v).strip()
            if s in ('', 'N/A', 'None'):
                return None
            return float(s)
        except Exception:
            return None

    def _normalize_sector_name(self, name: str) -> str:
        """
        规范化中文板块名称，移除常见后缀与标点，便于模糊匹配。
        """
        try:
            if not name:
                return ''
            s = unicodedata.normalize('NFKC', str(name)).strip()
            # 去除常见词与符号：行业/板块/指数/概念/产业/Ⅱ/Ⅰ/及/与 以及空白与标点
            s = re.sub(r'(行业|板块|指数|概念|产业|Ⅱ|Ⅰ|及|与)', '', s)
            s = re.sub(r'[\s·•、，,;；:：\-—_\/]', '', s)
            return s
        except Exception:
            return str(name or '')

    def _get_index_from_sina(self, code: str):
        """
        从新浪行情接口获取指数当前价与涨跌幅（作为备用数据源）。
        Args:
            code: 指数代码，如 'sh000001', 'sz399001', 'sz399006', 'sh000688'
        Returns:
            dict 或 None: { 'current': float, 'change_pct': float }
        """
        try:
            # 新浪接口支持同样格式代码，直接使用
            url = f"http://hq.sinajs.cn/list={code}"
            headers = {
                'User-Agent': self.headers.get('User-Agent', 'Mozilla/5.0'),
                'Referer': 'http://finance.sina.com.cn/'
            }
            resp = requests.get(url, headers=headers, timeout=6)
            # 新浪返回通常为 GBK 编码
            try:
                resp.encoding = resp.encoding or 'gbk'
            except Exception as _exc:
                logger.warning("investor_sentiment.py:200 non-fatal exception: %s", _exc)
            text = resp.text or ''
            m = re.search(r'="([^"]+)"', text)
            if not m:
                return None
            parts = m.group(1).split(',')
            # 对于指数：parts[2] 昨收，parts[3] 当前价（多数情况）
            prev_close = self._to_float(parts[2] if len(parts) > 2 else None)
            current = self._to_float(parts[3] if len(parts) > 3 else None)
            if prev_close and current:
                change_pct = round((current - prev_close) / prev_close * 100, 2)
                return {
                    'current': round(current, 2),
                    'change_pct': change_pct
                }
            return None
        except Exception:
            return None

    @staticmethod
    def _parse_source_day(value):
        """Parse source dates used for point-in-time review filtering."""
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        raw = str(value or "").strip()[:10]
        if not raw or raw == "N/A":
            return None
        for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(raw, fmt).date()
            except ValueError:
                continue
        return None

    def _get_capital_flow_from_adapters(self, anchor, max_age_days: int):
        """Use the canonical PingAn-first provider chain when the legacy route fails."""
        try:
            import math
            from data_store.market_data_service import acquire_dataset
            from data_store.security_identity_adapter import _normalize_ts_code

            target_code = _normalize_ts_code(self.stock_code)
            if not target_code:
                return None

            bundle = acquire_dataset(
                "capital_flow",
                {"code": self.stock_code, "ts_codes": [target_code],
                 "trade_date": anchor.isoformat()},
                strategy="fill_missing_codes",
            )
            adapter_records = bundle.get("records") or []
            from data_store.external_moneyflow_repo import append_efinance_observations
            archived = append_efinance_observations(adapter_records)
            conflict_keys = {
                (item["source_id"], item["trade_date"], item["ts_code"])
                for item in archived.get("conflicts", [])
            }
            if archived.get("inserted") or archived.get("conflicts"):
                logger.info(
                    "External flow archive source=%s inserted=%s identical=%s conflicts=%s",
                    "eastmoney_efinance", archived.get("inserted", 0),
                    archived.get("identical_existing", 0), len(conflict_keys),
                )
            cutoff = anchor - timedelta(days=max_age_days)
            candidates = []
            for row in adapter_records:
                if not isinstance(row, dict):
                    continue
                # PingAn adapter batches are market-wide; never let another
                # ticker's flow become this stock's sentiment input.
                if _normalize_ts_code(row.get("ts_code")) != target_code:
                    continue
                source_id = str(row.get("source_id") or "").strip()
                if source_id not in {"pingan_terminal", "eastmoney_efinance"}:
                    continue
                row_day = self._parse_source_day(row.get("trade_date"))
                try:
                    amount = float(row.get("net_flow_amount_cny"))
                except (TypeError, ValueError):
                    continue
                row_key = (source_id, row_day.isoformat() if row_day else "",
                           str(row.get("ts_code") or ""))
                if (row_day is None or not cutoff <= row_day <= anchor
                        or not math.isfinite(amount) or row_key in conflict_keys):
                    continue
                source_priority = 1 if source_id == "pingan_terminal" else 0
                candidates.append((row_day, source_priority, row, amount))
            if not candidates:
                # A main-flow archive conflict must not hide a separately
                # validated order-size observation or overwrite the old row.
                from data_store.external_moneyflow_repo import get_eastmoney_order_size_observation

                archived = get_eastmoney_order_size_observation(
                    target_code, anchor.isoformat(), max_age_days=max_age_days
                )
                if archived:
                    row_day = self._parse_source_day(archived.get("data_as_of") or archived.get("trade_date"))
                    try:
                        amount = float(archived.get("main_net_cny"))
                    except (TypeError, ValueError, OverflowError):
                        amount = math.nan
                    if (row_day is not None and row_day <= anchor
                            and (anchor - row_day).days <= max_age_days
                            and math.isfinite(amount)):
                        row = {
                            "source_id": archived.get("source_id") or "eastmoney_efinance",
                            "ts_code": target_code,
                            "trade_date": row_day.isoformat(),
                            "net_flow_amount_cny": amount,
                            "buy_super_large_net_cny": archived.get("super_large_net_cny"),
                            "buy_large_net_cny": archived.get("large_net_cny"),
                            "buy_medium_net_cny": archived.get("medium_net_cny"),
                            "buy_small_net_cny": archived.get("small_net_cny"),
                            "flow_basis": archived.get("method"),
                            "source_url": archived.get("source_url"),
                            "provider_published_at": archived.get("provider_published_at"),
                            "captured_at": archived.get("captured_at"),
                            "schema_version": "capital-flow-observation-v1",
                            "raw_record": {"raw_row_sha256": archived.get("raw_row_sha256")},
                        }
                        candidates.append((row_day, 0, row, amount))
            if not candidates:
                return None

            row_day, _priority, row, amount = max(candidates, key=lambda item: (item[0], item[1]))
            flow = {
                "date": row_day.isoformat(),
                "data_source": row.get("source_id"),
                "source_id": row.get("source_id"),
                "source_url": row.get("source_url"),
                "provider_published_at": row.get("provider_published_at"),
                "retrieved_at": row.get("captured_at") or bundle.get("captured_at"),
                "data_status": "available",
                "freshness_status": "source_date_available",
                "amount_unit": "CNY",
                "flow_basis": row.get("flow_basis"),
                "measure_semantics": (
                    "按来源报告的订单规模资金流代理；不识别交易者身份"
                ),
                "investor_identity_observed": False,
                "main_inflow": amount,
                "retail_inflow": (
                    row.get("buy_medium_net_cny") + row.get("buy_small_net_cny")
                    if isinstance(row.get("buy_medium_net_cny"), (int, float))
                    and isinstance(row.get("buy_small_net_cny"), (int, float)) else None
                ),
                "retail_inflow_semantics": "medium_plus_small_order_size_proxy_not_retail_identity",
                "main_inflow_rate": None,
                "super_large_inflow": row.get("buy_super_large_net_cny"),
                "large_inflow": row.get("buy_large_net_cny"),
                "medium_inflow": row.get("buy_medium_net_cny"),
                "small_inflow": row.get("buy_small_net_cny"),
                "order_size_basis": (
                    "provider_order_size_net_proxy"
                    if all(row.get(key) is not None for key in (
                        "buy_super_large_net_cny", "buy_large_net_cny",
                        "buy_medium_net_cny", "buy_small_net_cny",
                    )) else None
                ),
                "formal_usable_for_prediction": False,
                "trend": "流入" if amount > 0 else "流出" if amount < 0 else "持平",
                "strength": self._classify_capital_strength(0, amount),
                "adapter_schema_version": row.get("schema_version"),
                "raw_record": row.get("raw_record"),
            }
            self.global_cache.set_capital_flow(self.stock_code, flow)
            return flow
        except Exception as exc:  # noqa: BLE001 — keep the existing analysis path available
            logger.warning(
                "Canonical capital-flow adapter fallback failed for %s: %s",
                self.stock_code, type(exc).__name__,
            )
            return None

    def get_capital_flow(self, *, review_day=None, max_age_days: int = 15):
        """
        通过统一适配器获取资金流向数据。

        Returns:
            dict: 资金流向数据
        """
        anchor = self._parse_source_day(review_day) if review_day else _cn_now().date()
        if anchor is None or max_age_days < 0:
            return self._get_default_capital_flow()

        # Adapter acquisition is the only network path. It checks source rights,
        # preserves provider provenance, and archives external observations.
        # Prefer a newly acquired observation over the older sentiment cache so
        # the page does not keep showing (for example) a 12/04 row when an
        # adapter can verify 12/07. PingAn local exports remain first in the
        # configured adapter chain; Eastmoney efinance is the online fallback.
        adapted = self._get_capital_flow_from_adapters(anchor, max_age_days)
        if adapted is not None:
            return adapted

        # Only reuse cache entries that came through the canonical adapter
        # contract. Legacy direct-HTTP cache rows have no stable source_id and
        # are deliberately left untouched but not consumed as verified input.
        cached = self.global_cache.get_capital_flow(self.stock_code)
        if cached:
            cached = dict(cached)
            cached_day = self._parse_source_day(cached.get('date') or cached.get('trade_date'))
            cached_source = str(cached.get('source_id') or '').strip()
            if (cached_source in {'pingan_terminal', 'eastmoney_efinance'}
                    and cached_day and cached_day <= anchor
                    and (anchor - cached_day).days <= max_age_days):
                cached.setdefault('data_status', 'unknown')
                cached.setdefault('freshness_status', 'source_date_available')
                cached.setdefault('investor_identity_observed', False)
                cached.setdefault('measure_semantics', '按订单大小分类的资金流代理；不识别交易者身份')
                return cached

        return self._get_default_capital_flow()

    def get_dragon_tiger_list(self, limit: int = 10, days: int = 1, *, review_day=None):
        """获取近期龙虎榜公开记录：东财与新浪分别采集，统一输出且保留来源。"""
        anchor = self._parse_source_day(review_day) if review_day else None
        if review_day and anchor is None:
            return self._get_default_dragon_tiger()
        request = {"code": self.stock_code, "days": max(1, int(days))}
        if anchor:
            request["review_day"] = anchor.isoformat()
        try:
            from data_store.data_acquisition_adapter import acquire_dataset
            bundle = acquire_dataset(
                "dragon_tiger", request,
                source_order=("eastmoney_lhb", "sina_lhb"),
                strategy="merge_all",
            )
        except Exception as exc:
            logger.warning("Dragon-tiger adapter failed for %s: %s", self.stock_code, type(exc).__name__)
            unavailable = self._get_default_dragon_tiger()
            unavailable["error"] = f"{type(exc).__name__}: {exc}"
            unavailable["data_status"] = "unavailable"
            return unavailable

        providers = bundle.get("providers") or []
        records = [dict(row) for row in (bundle.get("records") or []) if isinstance(row, dict)]
        source_priority = {"eastmoney_lhb": 2, "sina_lhb": 1}
        records.sort(
            key=lambda row: (
                str(row.get("trade_date") or ""),
                source_priority.get(str(row.get("source_id") or ""), 0),
            ),
            reverse=True,
        )
        has_records = bool(records)
        bundle_status = str(bundle.get("status") or "unavailable")
        any_complete_empty = any(
            isinstance(item, dict)
            and item.get("status") == "empty"
            and bool((item.get("metadata") or {}).get("query_complete"))
            for item in providers
        )
        if has_records:
            data_status = "available" if bundle_status == "ready" else "partial"
        elif bundle_status == "empty" or (bundle_status == "partial" and any_complete_empty):
            data_status = "verified_empty"
        elif bundle_status == "partial":
            data_status = "partial"
        else:
            data_status = "unavailable"

        latest = records[0] if records else {}
        query_end = next(
            (str(item.get("metadata", {}).get("query_end") or "")
             for item in providers if isinstance(item, dict) and item.get("metadata", {}).get("query_end")),
            "",
        )
        query_start = next(
            (str(item.get("metadata", {}).get("query_start") or "")
             for item in providers if isinstance(item, dict) and item.get("metadata", {}).get("query_start")),
            "",
        )
        successful_sources = [
            str(item.get("source_id")) for item in providers
            if isinstance(item, dict) and item.get("status") in {"ready", "empty", "partial"}
        ]
        source_names = {
            "eastmoney_lhb": "东方财富",
            "sina_lhb": "新浪财经",
        }
        data_source = " + ".join(source_names.get(item, item) for item in successful_sources) or None
        per_source_limit = max(1, int(limit))
        recent_records = []
        for source_id in ("eastmoney_lhb", "sina_lhb"):
            recent_records.extend(
                row for row in records if row.get("source_id") == source_id
            )
            source_rows = [row for row in records if row.get("source_id") == source_id]
            recent_records = [
                row for row in recent_records if row.get("source_id") != source_id
            ] + source_rows[:per_source_limit]
        recent_records.sort(
            key=lambda row: (str(row.get("trade_date") or ""), source_priority.get(str(row.get("source_id") or ""), 0)),
            reverse=True,
        )
        direction_by_day = {}
        for row in records:
            day_key = str(row.get("trade_date") or "")
            signal = row.get("signal")
            if day_key and signal in {"positive", "negative"}:
                if day_key not in direction_by_day or row.get("source_id") == "eastmoney_lhb":
                    direction_by_day[day_key] = signal
        result = {
            "has_records": has_records,
            "data_status": data_status,
            "data_source": data_source,
            "source_ids": successful_sources,
            "provider_status": providers,
            "source_urls": {
                "eastmoney_lhb": "https://data.eastmoney.com/stock/tradedetail.html",
                "sina_lhb": "https://vip.stock.finance.sina.com.cn/q/go.php/vInvestConsult/kind/lhb/index.phtml",
            },
            "source_url": latest.get("source_url"),
            "last_date": latest.get("trade_date") or query_end or "N/A",
            "retrieved_at": _cn_now().astimezone().isoformat(timespec="seconds"),
            "freshness_status": (
                "source_date_available" if has_records else
                "query_complete_no_records" if data_status == "verified_empty" else
                "incomplete_provider_responses" if data_status == "partial" else "unknown"
            ),
            "query_start": query_start,
            "query_end": query_end,
            "last_reason": latest.get("reason"),
            "last_signal": latest.get("signal") if latest.get("signal") != "unknown" else None,
            "last_strength_ratio": None,
            "recent_positive": sum(1 for value in direction_by_day.values() if value == "positive"),
            "recent_negative": sum(1 for value in direction_by_day.values() if value == "negative"),
            "records": recent_records,
            "error": None if data_status in {"available", "verified_empty"} else bundle_status,
        }
        try:
            from data_store import dragon_tiger_coverage_repo

            dragon_tiger_coverage_repo.save_query_result(self.stock_code, result)
        except Exception as exc:  # noqa: BLE001 — archival failure must not erase live adapter output
            logger.warning(
                "Dragon-tiger coverage archival failed for %s: %s",
                self.stock_code, type(exc).__name__,
            )
        return result

    def get_market_sentiment(self):
        """
        获取市场情绪指标 (个股)

        Returns:
            dict: 市场情绪数据
        """
        try:
            # 东方财富市场情绪数据
            # 使用 ulist.np 替代 stock/get (stock/get 已失效)
            url = "http://push2.eastmoney.com/api/qt/ulist.np/get"
            market_id = '1' if self.stock_code.startswith('6') or self.stock_code.startswith('900') else '0'
            params = {
                'secids': f"{market_id}.{self.stock_code}",
                'fltt': '2',
                'fields': 'f8,f10,f7'  # f8:换手率, f10:量比, f7:振幅
            }

            data = None
            try:
                response = requests.get(url, params=params, headers=self.headers, timeout=10)
                if response.status_code == 200:
                    data = response.json()
                else:
                    print(f"   ⚠️  API请求失败: HTTP {response.status_code}，尝试使用Curl...")
                    data = self._get_data_via_curl(url, params)
            except Exception as e:
                print(f"   ⚠️  Requests请求出错: {e}，尝试使用Curl...")
                data = self._get_data_via_curl(url, params)

            if data and data.get('data') and data['data'].get('diff'):
                stock_data = data['data']['diff'][0]

                sentiment = {
                    'turnover_rate': stock_data.get('f8', 'N/A'),  # 换手率
                    'volume_ratio': stock_data.get('f10', 'N/A'),  # 量比
                    'amplitude': stock_data.get('f7', 'N/A'),  # 振幅
                    'up_down_ratio': 'N/A',  # 涨跌家数比(需要板块数据)
                    'market_cap_rank': 'N/A',  # 市值排名
                }

                # 换手率情绪判断
                if isinstance(sentiment['turnover_rate'], (int, float)):
                    if sentiment['turnover_rate'] > 10:
                        sentiment['turnover_emotion'] = '活跃'
                    elif sentiment['turnover_rate'] > 5:
                        sentiment['turnover_emotion'] = '正常'
                    else:
                        sentiment['turnover_emotion'] = '低迷'
                else:
                    sentiment['turnover_emotion'] = '未知'

                return sentiment

        except Exception as e:
            print(f"⚠️ 获取市场情绪失败: {str(e)}")

        return self._get_default_market_sentiment()

    def get_overall_market_sentiment(self, *, review_day=None):
        """
        获取大盘整体情绪 (上证、深证、创业板)

        Returns:
            dict: 大盘情绪数据
        """
        # 1. 尝试全局缓存(大盘数据是全局共享的)
        if review_day:
            return self._completed_market_sentiment(review_day)
        cached = self.global_cache.get_overall_market()
        if cached:
            # Rebind the shared cache to this stock's board; otherwise the
            # first stock that populated it dictates every later stock's index.
            indices = cached.get('indices') or {}
            code = str(self.stock_code or '')
            primary_key = (
                'sh000688' if code.startswith('688') else
                'sh000001' if code.startswith('6') else
                'sz399006' if code.startswith('300') else 'sz399001'
            )
            primary = indices.get(primary_key) or {}
            change = primary.get('change_pct')
            source = primary.get('data_source')
            as_of = primary.get('data_as_of') or primary.get('as_of')
            if (isinstance(change, (int, float)) and not isinstance(change, bool)
                    and math.isfinite(float(change)) and isinstance(source, str) and source.strip()
                    and isinstance(as_of, str) and self._parse_source_day(as_of) is not None
                    and self._parse_source_day(as_of) <= _cn_now().date()):
                score = max(0, min(100, round(50 + float(change) / 3.0 * 50, 1)))
                bands = (
                    (65, '强势上涨', 'bullish'), (52, '偏强', 'slightly_bullish'),
                    (48, '震荡', 'neutral'), (35, '偏弱', 'slightly_bearish'),
                    (0, '弱势下跌', 'bearish'),
                )
                overall, emotion = next((label, state) for floor, label, state in bands if score >= floor)
                rebound = dict(cached)
                rebound.update({
                    'sentiment_score': score, 'overall': overall, 'emotion': emotion,
                    'primary_index': {
                        'key': primary_key, 'name': primary.get('name', '所属大盘'),
                        'change_pct': float(change),
                    },
                    'primary_change_pct': round(float(change), 2),
                    'data_as_of': as_of,
                    'data_source': source,
                    'data_status': 'available',
                    'freshness_status': 'dated_provider_observation',
                })
                return rebound

        try:
            # 主要指数代码
            indices = {
                'sh000001': {'name': '上证指数', 'secid': '1.000001'},
                'sh000688': {'name': '科创板', 'secid': '1.000688'},  # 科创板主指数（科创50）
                'sz399001': {'name': '深证成指', 'secid': '0.399001'},
                'sz399006': {'name': '创业板指', 'secid': '0.399006'},
            }

            # 根据股票代码推断所属大盘
            def _infer_primary_index(code: str) -> str:
                try:
                    c = code or ''
                    # 先识别科创板（688开头）
                    if c.startswith('688'):
                        return 'sh000688'  # 科创板
                    # 6开头视为上证主板
                    if c.startswith('6'):
                        return 'sh000001'  # 上证指数
                    # 创业板
                    if c.startswith('300'):
                        return 'sz399006'  # 创业板指
                    # 其他默认深证主板/中小板
                    return 'sz399001'
                except Exception:
                    return 'sz399001'

            primary_key = _infer_primary_index(self.stock_code)

            market_data = {}

            for code, info in indices.items():
                try:
                    # 使用 kline/get 替代 stock/get (stock/get 已失效)
                    url = "http://push2his.eastmoney.com/api/qt/stock/kline/get"
                    params = {
                        'secid': info['secid'],
                        'klt': '101',
                        'fqt': '1',
                        'lmt': '1',
                        'fields1': 'f1,f2,f3,f4,f5,f6',
                        'fields2': 'f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61'
                    }

                    response = requests.get(url, params=params, headers=self.headers, timeout=10)
                    data = response.json()

                    if data.get('data') and data['data'].get('klines'):
                        kline_str = data['data']['klines'][0]
                        parts = kline_str.split(',')
                        # f51(Date), f52(Open), f53(Close), f54(High), f55(Low), f56(Vol), f57(Amt), f58(Amp), f59(Chg%), f60(ChgAmt), f61(Turnover)
                        
                        try:
                            current = float(parts[2]) # f53 Close
                            change_pct = float(parts[8]) # f59 Change Pct
                        except (IndexError, ValueError):
                            continue
                        if not math.isfinite(current) or current <= 0 or not math.isfinite(change_pct):
                            continue
                        
                        market_data[code] = {
                            'name': info['name'],
                            'current': round(current, 2),
                            'change_pct': round(change_pct, 2),
                            'volume_ratio': 'N/A', # kline中无量比
                            # Keep provider session date with the observation; callers must
                            # not turn an undated cache into a "current" score.
                            'data_as_of': parts[0].strip(),
                            'data_source': 'eastmoney_index_kline',
                        }

                except Exception as e:
                    market_data[code] = {
                        'name': info['name'],
                        'current': 'N/A',
                        'change_pct': 'N/A',
                        'volume_ratio': 'N/A',
                    }

            # 尝试用新浪备用源补齐缺失的指数涨跌与当前价
            try:
                for code in indices.keys():
                    v = market_data.get(code)
                    # 如果涨跌幅缺失或非数值，尝试备用源
                    if (not v) or (not isinstance(v.get('change_pct'), (int, float))):
                        backup = self._get_index_from_sina(code)
                        if backup:
                            market_data[code] = {
                                'name': (v.get('name') if v and v.get('name') else indices[code]['name']),
                                'current': backup.get('current', (v.get('current') if v else 'N/A')),
                                'change_pct': backup.get('change_pct', (v.get('change_pct') if v else 'N/A')),
                                'volume_ratio': (v.get('volume_ratio') if v else 'N/A'),
                                'data_source': backup.get('data_source') or backup.get('source'),
                                'data_as_of': backup.get('data_as_of') or backup.get('as_of') or backup.get('date'),
                            }
            except Exception as _exc:
                logger.warning("investor_sentiment.py:759 non-fatal exception: %s", _exc)
            # 直连 HTTP 兜底：东财/新浪仍取不到的指数，用 Tencent/Sina 直连补齐
            try:
                for code in indices.keys():
                    v = market_data.get(code)
                    if (not v) or (not isinstance(v.get('change_pct'), (int, float))):
                        quote = self._get_http_fallback().fetch_index_quote(code)
                        if quote and isinstance(quote.get('change_pct'), (int, float)):
                            market_data[code] = {
                                'name': (v.get('name') if v and v.get('name') else indices[code]['name']),
                                'current': quote.get('current', (v.get('current') if v else 'N/A')),
                                'change_pct': quote.get('change_pct'),
                                'volume_ratio': (v.get('volume_ratio') if v else 'N/A'),
                                'data_source': quote.get('data_source') or quote.get('source'),
                                'data_as_of': quote.get('data_as_of') or quote.get('as_of') or quote.get('date'),
                            }
            except Exception as _exc:
                logger.warning("investor_sentiment.py:777 non-fatal exception: %s", _exc)
            # Score only the stock's own index; market-wide averages or zero are
            # not substitutes when that index observation is missing.
            valid_changes = [v['change_pct'] for v in market_data.values()
                           if isinstance(v.get('change_pct'), (int, float))
                           and not isinstance(v.get('change_pct'), bool)
                           and math.isfinite(float(v['change_pct']))]

            avg_change = None
            primary_change = None
            if valid_changes:
                try:
                    avg_change = sum(valid_changes) / len(valid_changes)
                except Exception:
                    avg_change = None

                # 主指数涨跌（所属大盘）
                pk_data = market_data.get(primary_key, {})
                pc = pk_data.get('change_pct')
                primary_source = pk_data.get('data_source')
                primary_as_of = pk_data.get('data_as_of') or pk_data.get('as_of')
                if (isinstance(pc, (int, float)) and not isinstance(pc, bool)
                        and math.isfinite(float(pc))
                        and isinstance(primary_source, str) and primary_source.strip()
                        and isinstance(primary_as_of, str)
                        and self._parse_source_day(primary_as_of) is not None
                        and self._parse_source_day(primary_as_of) <= _cn_now().date()):
                    primary_change = float(pc)
                else:
                    return self._get_default_overall_market_sentiment()

                # 情绪评分 (0-100) 基于主指数
                # 涨幅 +3% 对应 100分, -3% 对应 0分
                sentiment_score = round(50 + (primary_change / 3.0) * 50, 1)
                sentiment_score = max(0, min(100, sentiment_score))

                # 情绪判断
                if sentiment_score >= 65:
                    overall = '强势上涨'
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
            else:
                return self._get_default_overall_market_sentiment()

            result = {
                'indices': market_data,
                'sentiment_score': sentiment_score,
                'overall': overall,
                'emotion': emotion,
                'primary_index': {
                    'key': primary_key,
                    'name': indices.get(primary_key, {}).get('name', market_data.get(primary_key, {}).get('name', '所属大盘')),
                    'change_pct': primary_change,
                },
                'primary_change_pct': round(float(primary_change), 2),
                'avg_change_pct': round(avg_change, 2) if isinstance(avg_change, (int, float)) else None,
                'data_status': 'available',
                'data_source': primary_source,
                'data_as_of': primary_as_of,
                'freshness_status': 'dated_provider_observation',
            }

            # 成功获取到有效数据时写入全局缓存
            try:
                if result.get('data_status') == 'available':
                    self.global_cache.set_overall_market(result)
            except Exception as _exc:
                logger.warning("investor_sentiment.py:856 non-fatal exception: %s", _exc)
            return result

        except Exception as e:
            print(f"⚠️ 获取大盘情绪失败: {str(e)}")
            # Undated or stale cache entries are not evidence for a current review.
            return self._get_default_overall_market_sentiment()

    def _completed_market_sentiment(self, review_day):
        from datetime import date
        from analysis.market_regime import INDEX_SYMBOLS, load_index_bars_from_observations
        from data_store.connection import readonly_conn

        try:
            review_day = date.fromisoformat(review_day).isoformat()
            with readonly_conn() as conn:
                if conn is None:
                    return self._get_default_overall_market_sentiment()
                days = conn.execute(
                    "SELECT cal_date FROM trade_calendar WHERE is_open=1 AND cal_date<=? "
                    "ORDER BY cal_date DESC LIMIT 2", (review_day.replace("-", ""),),
                ).fetchall()
            expected = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for (d,) in reversed(days)]
        except (TypeError, ValueError):
            return self._get_default_overall_market_sentiment()
        if len(expected) != 2 or expected[-1] != review_day:
            return self._get_default_overall_market_sentiment()

        market = {}
        for symbol in ("sh000001", "sz399001", "sh000688", "sz399006"):
            bars = load_index_bars_from_observations(symbol, limit=2, as_of=review_day)
            if [bar["day"] for bar in bars] != expected or any(bar.get("source_conflict") for bar in bars):
                continue
            previous, latest = (float(bar["close"] or 0) for bar in bars)
            if not all(math.isfinite(value) and value > 0 for value in (previous, latest)):
                continue
            market[symbol] = {
                "name": INDEX_SYMBOLS[symbol][1],
                "current": latest,
                "change_pct": round((latest / previous - 1) * 100, 4),
                "volume_ratio": "N/A",
                "sources": [bar["source"] for bar in bars],
            }
        primary_key = "sh000001" if self.stock_code.startswith("6") else "sz399001"
        primary = market.get(primary_key)
        if primary is None:
            return self._get_default_overall_market_sentiment()
        change = primary["change_pct"]
        score = max(0, min(100, round(50 + change / 3 * 50, 1)))
        bands = (
            (65, "强势上涨", "bullish"), (52, "偏强", "slightly_bullish"),
            (48, "震荡", "neutral"), (35, "偏弱", "slightly_bearish"),
            (0, "弱势下跌", "bearish"),
        )
        overall, emotion = next((label, state) for floor, label, state in bands if score >= floor)
        return {
            "indices": market, "sentiment_score": score, "overall": overall, "emotion": emotion,
            "primary_index": {"key": primary_key, "name": primary["name"], "change_pct": change},
            "primary_change_pct": change,
            "avg_change_pct": round(sum(item["change_pct"] for item in market.values()) / len(market), 2),
            "data_source": "verified_index_daily_observations", "data_as_of": review_day,
            "freshness_status": "completed_session",
        }

    def _safe_request_with_retry(self, url, params=None, max_retries=3, timeout=15):
        """
        带重试机制的安全请求方法
        
        Args:
            url: 请求URL
            params: 请求参数
            max_retries: 最大重试次数
            timeout: 超时时间
            
        Returns:
            dict: 解析后的JSON数据，失败时返回None
        """
        for attempt in range(max_retries):
            try:
                # 使用会话保持连接（上下文管理器确保连接释放，不泄漏套接字）
                with requests.Session() as session:
                    # 设置完整的请求头
                    session.headers.update(self.headers)
                    
                    # 添加随机延迟，避免被识别为机器人
                    if attempt > 0:
                        time.sleep(random.uniform(1, 3))
                    
                    response = session.get(
                        url, 
                        params=params, 
                        timeout=timeout,
                        verify=True,
                        allow_redirects=True
                    )
                
                # 检查HTTP状态码
                if response.status_code == 200:
                    # 检查响应内容是否为空
                    if response.text.strip():
                        try:
                            return response.json()
                        except json.JSONDecodeError as e:
                            print(f"   ⚠️  JSON解析错误 (尝试 {attempt + 1}/{max_retries}): {str(e)}")
                            print(f"   📄 响应内容: {response.text[:200]}...")
                    else:
                        print(f"   ⚠️  响应内容为空 (尝试 {attempt + 1}/{max_retries})")
                else:
                    print(f"   ⚠️  HTTP错误 {response.status_code} (尝试 {attempt + 1}/{max_retries})")
                    print(f"   📄 响应内容: {response.text[:200]}...")
                    
            except requests.exceptions.ConnectionError as e:
                print(f"   ⚠️  连接错误 (尝试 {attempt + 1}/{max_retries}): {str(e)}")
            except requests.exceptions.Timeout as e:
                print(f"   ⚠️  请求超时 (尝试 {attempt + 1}/{max_retries}): {str(e)}")
            except requests.exceptions.RequestException as e:
                print(f"   ⚠️  请求异常 (尝试 {attempt + 1}/{max_retries}): {str(e)}")
            except Exception as e:
                print(f"   ⚠️  未知错误 (尝试 {attempt + 1}/{max_retries}): {str(e)}")
            
            # 重试前等待，避免频繁请求
            if attempt < max_retries - 1:
                wait_time = (attempt + 1) * 2  # 递增等待时间：2s, 4s, 6s
                print(f"   🔄 等待 {wait_time}s 后重试...")
                time.sleep(wait_time)
        
        return None

    @staticmethod
    def _is_usable_sector_sentiment(value):
        if not isinstance(value, dict):
            return False
        if value.get('available') is not True or value.get('data_scope') != 'sector':
            return False
        try:
            change = float(value.get('change_pct'))
        except (TypeError, ValueError, OverflowError):
            return False
        source = value.get('data_source')
        as_of = value.get('data_as_of') or value.get('as_of')
        sector_name = value.get('sector_name')
        score = value.get('sentiment_score')
        return (
            math.isfinite(change)
            and isinstance(source, str) and bool(source.strip())
            and source.strip().casefold() not in {'default', 'none'}
            and isinstance(as_of, str)
            and InvestorSentimentAnalyzer._parse_source_day(as_of) is not None
            and InvestorSentimentAnalyzer._parse_source_day(as_of) <= _cn_now().date()
            and isinstance(score, (int, float)) and not isinstance(score, bool)
            and math.isfinite(float(score))
            and isinstance(sector_name, str)
            and bool(sector_name.strip())
            and sector_name.strip() not in {'未知', 'N/A', '综合'}
        )

    def get_sector_info_and_sentiment(self):
        """
        获取股票所属板块及板块情绪 - 使用新的API获取真实数据(支持多数据源)

        Returns:
            dict: 板块信息和情绪数据
        """
        # 【优化】使用线程锁避免并发重复查询
        lock_key = f"sector_{self.stock_code}"
        with _locks_lock:
            if lock_key not in _request_locks:
                _request_locks[lock_key] = threading.Lock()
        lock = _request_locks[lock_key]
        
        with lock:
            # 先检查缓存（避免重复查询）
            sector_name_cache_key = f"sector_name_{self.stock_code}"
            cached_sector_name = self.global_cache.get(sector_name_cache_key) if hasattr(self.global_cache, 'get') else None
            
            if cached_sector_name:
                cached_sentiment = self.global_cache.get_sector(cached_sector_name)
                if self._is_usable_sector_sentiment(cached_sentiment):
                    return {
                        'sector_name': cached_sector_name,
                        'sector_sentiment': cached_sentiment,
                        'stock_name': None,
                        'current_price': None,
                        'industry': cached_sector_name,
                        'concept_sectors': [],
                        'data_source': cached_sentiment.get('data_source')
                    }
        
        # 未命中缓存，执行查询（锁保护下）
        with lock:
            # 双重检查：可能其他线程已经查询并缓存了
            if cached_sector_name:
                cached_sentiment = self.global_cache.get_sector(cached_sector_name)
                if self._is_usable_sector_sentiment(cached_sentiment):
                    return {
                        'sector_name': cached_sector_name,
                        'sector_sentiment': cached_sentiment,
                        'stock_name': None,
                        'current_price': None,
                        'industry': cached_sector_name,
                        'concept_sectors': [],
                        'data_source': cached_sentiment.get('data_source')
                    }
            
            try:
                # 使用多数据源API获取真实数据(自动切换)
                sector_info = get_stock_sector_info_multi_source(self.stock_code)
                sector_sentiment = get_sector_sentiment_multi_source(self.stock_code, sector_info=sector_info)

                if sector_info.get('success'):
                    # 先尝试从全局缓存获取板块情绪(按板块名称缓存,多只股票可共享)
                    sector_name = sector_info.get('sector_name')
                    cached_sentiment = self.global_cache.get_sector(sector_name) if sector_name else None

                    if self._is_usable_sector_sentiment(cached_sentiment):
                        sector_sentiment = cached_sentiment
                    else:
                        sentiment_data = dict(sector_sentiment or {})
                        is_valid = self._is_usable_sector_sentiment(sentiment_data)
                        sentiment_data.update({
                            'available': is_valid,
                            'data_status': 'available' if is_valid else 'unavailable',
                            'sector_name': sentiment_data.get('sector_name') or sector_name,
                            'sentiment_score': sentiment_data.get('sentiment_score'),
                            'overall': sentiment_data.get('overall') or '数据不足',
                            'change_pct': sentiment_data.get('change_pct'),
                            'turnover_rate': sentiment_data.get('turnover_rate'),
                            'emotion': sentiment_data.get('emotion') or 'unknown',
                            'data_source': sentiment_data.get('data_source'),
                        })
                        if is_valid and sector_name:
                            self.global_cache.set_sector(sector_name, sentiment_data)
                        sector_sentiment = sentiment_data

                    return {
                        'sector_name': sector_name,
                        'sector_sentiment': sector_sentiment,
                        'stock_name': sector_info.get('stock_name'),
                        'current_price': sector_info.get('current_price'),
                        'industry': sector_info.get('industry') or sector_name,
                        'concept_sectors': sector_info.get('concept_sectors') or [],
                        'data_source': sector_info.get('data_source')
                    }
                else:
                    print(f"   ⚠️ API获取失败，板块情绪不可用")
                    return self._get_sector_info_fallback()

            except Exception as e:
                print(f"   ❌ 板块API调用失败: {e}")
                import traceback
                traceback.print_exc()
                return self._get_sector_info_fallback()
    
    # Sector data is provided by analysis.sector_api multi-source adapters.

    def get_guba_sentiment(self, limit=50):
        """
        获取股吧情绪 - 使用Playwright爬取动态页面

        Args:
            limit: 采样评论数

        Returns:
            dict: 股吧情绪数据
        """
        posts = []
        if not self.disable_playwright_guba:
            posts = DynamicCrawler.crawl_guba_posts(self.stock_code, limit)

        if not posts:
            return self._get_guba_from_api(limit)

        # 标题规范化工具（全角转半角，去除多余空白）
        def _normalize_text(s: str) -> str:
            if not s:
                return ''
            s = unicodedata.normalize('NFKC', s)
            s = s.strip()
            return s

        # 过滤广告/垃圾帖关键词（不区分大小写）
        spam_keywords = [
            '荐股', '老师', '课程', '培训', '私募', '开户', '佣金', '带盘', '风控',
            '福利', '抽奖', '活动', '推广', '点击', '链接', '加我', '关注', '实盘',
            '交流群', '加群', '群号', 'vx', 'v信', '微信', 'qq', 'qq群', 'q群',
            '收徒', '收学员', '指导', '内参', '牛股', '打赏', '转发', '置顶'
        ]

        def _is_spam(title: str) -> bool:
            t = title.lower()
            if any(k in t for k in spam_keywords):
                return True
            # 联系方式模式（手机号/微信号/QQ群号）
            if re.search(r'(vx|v信|微信|qq|群)[^\w]*[\d]{5,}', t):
                return True
            if re.search(r'(\d{3}[- ]?\d{4}[- ]?\d{4})', t):  # 电话
                return True
            return False

        # 去重并过滤垃圾帖
        seen_titles = set()
        filtered_posts = []
        spam_removed = 0
        for p in posts:
            title = _normalize_text(p.get('title', ''))
            if not title:
                continue
            if _is_spam(title):
                spam_removed += 1
                continue
            if title in seen_titles:
                continue
            seen_titles.add(title)
            p['title'] = title
            filtered_posts.append(p)

        # 如果过滤过后为空，降级到API
        if not filtered_posts:
            return self._get_guba_from_api(limit)
        posts = filtered_posts

        # 增强的情绪关键词库
        bullish_keywords = {
            # 直接看多词汇
            '看多': 3, '买入': 3, '加仓': 3, '抄底': 3, '建仓': 2,
            # 涨势词汇
            '涨': 2, '上涨': 2, '暴涨': 4, '大涨': 3, '飙涨': 4, '拉升': 2, '冲高': 2,
            # 利好词汇
            '利好': 3, '好消息': 2, '利多': 3, '重大利好': 4,
            # 技术词汇
            '突破': 2, '新高': 3, '强势': 2, '反弹': 2, '回升': 1,
            # 市场情绪
            '牛': 2, '牛市': 3, '看好': 2, '乐观': 2, '推荐': 2,
            # 分红相关
            '分红': 1, '派息': 1, '高股息': 2,
            # 板块与交易术语
            '涨停': 4, '封板': 3, '连板': 3, '反包': 3, '一字板': 3, '妖股': 3
        }

        bearish_keywords = {
            # 直接看空词汇
            '看空': 3, '卖出': 3, '减仓': 3, '清仓': 4, '止损': 3,
            # 跌势词汇
            '跌': 2, '下跌': 2, '暴跌': 4, '大跌': 3, '跳水': 4, '闪崩': 4, '破位': 3,
            # 利空词汇
            '利空': 3, '坏消息': 2, '利淡': 3, '重大利空': 4,
            # 风险词汇
            '风险': 2, '危险': 3, '警惕': 2, '小心': 2, '谨慎': 1,
            # 市场情绪
            '熊': 2, '熊市': 3, '悲观': 2, '恐慌': 3,
            # 退市相关
            '退市': 3, '摘牌': 3, '割肉': 4, '腰斩': 4,
            # 跌停与极端负面
            '跌停': 4, '天地板': 4, '开盘跌停': 4, '大阴': 3, '黑天鹅': 4
        }

        neutral_keywords = {
            '观望': 2, '持有': 1, '等待': 1, '震荡': 2, '横盘': 2,
            '整理': 1, '调整': 1, '盘整': 2, '分化': 1, '轮动': 1
        }

        # 扩展否定词和疑问词
        negations = ['不', '不是', '无', '未', '没', '没有', '别', '莫', '勿', '非']
        questions = ['吗', '呢', '？', '?', '什么时候', '如何', '怎么', '为什么']

        # 强化词汇（增强情绪强度）
        intensifiers = ['非常', '特别', '极其', '超级', '巨', '狂', '疯狂', '史上', '创纪录', '重磅', '实锤', '官方']

        # 削弱词汇（降低确定性）
        downtoners = ['可能', '或许', '也许', '大概', '估计', '疑似']

        def _negation_scope_score(text: str, keywords: dict) -> float:
            """计算带否定词近邻作用的关键词得分（返回累加得分）"""
            score = 0.0
            for kw, w in keywords.items():
                start = 0
                while True:
                    idx = text.find(kw, start)
                    if idx == -1:
                        break
                    # 在关键词前3个字符内出现否定词则反向计分（降低权重）
                    window = text[max(0, idx - 3):idx]
                    if any(n in window for n in negations):
                        score -= w * 0.8
                    else:
                        score += w
                    start = idx + len(kw)
            return score

        def _classify_title_sentiment(title: str) -> str:
            """增强版标题情绪分类，考虑权重、上下文和语义"""
            if not title:
                return 'neutral'

            t = title.strip().lower()
            # 保留标点符号用于上下文分析

            # 检查是否为疑问句（疑问句通常为中性）
            has_question = any(q in t for q in questions)
            if has_question and not any(
                    kw in t for kw in list(bullish_keywords.keys()) + list(bearish_keywords.keys())):
                return 'neutral'

            # 计算情绪得分
            bull_score = 0.0
            bear_score = 0.0
            neu_score = 0.0

            # 检查强化词
            intensity_multiplier = 1.0
            for intensifier in intensifiers:
                if intensifier in t:
                    intensity_multiplier = 1.35
                    break
            # 削弱词处理
            if any(d in t for d in downtoners):
                intensity_multiplier *= 0.85

            # 计算看多得分
            bull_score += _negation_scope_score(t, bullish_keywords) * intensity_multiplier

            # 计算看空得分
            bear_score += _negation_scope_score(t, bearish_keywords) * intensity_multiplier

            # 计算中性得分
            for keyword, weight in neutral_keywords.items():
                if keyword in t:
                    neu_score += weight

            # 标点作用：感叹号增强，问号弱化
            exclamations = t.count('!') + t.count('！')
            questions_cnt = t.count('?') + t.count('？')
            if exclamations:
                bull_score *= (1 + 0.1 * min(exclamations, 2))
                bear_score *= (1 + 0.1 * min(exclamations, 2))
            if questions_cnt:
                bull_score *= (1 - 0.1 * min(questions_cnt, 2))
                bear_score *= (1 - 0.1 * min(questions_cnt, 2))

            # 上下文分析：检查数字和百分比
            import re
            numbers = re.findall(r'\d+(?:\.\d+)?%?', t)
            if numbers:
                # 如果有大数字（>20%），增强情绪
                for num_str in numbers:
                    try:
                        num = float(num_str.replace('%', ''))
                        if num > 20:
                            if bull_score > bear_score:
                                bull_score *= 1.3
                            elif bear_score > bull_score:
                                bear_score *= 1.3
                    except Exception:
                        pass

            # 决策逻辑
            total_score = bull_score + bear_score + neu_score

            # 如果总得分太低，判为中性
            if total_score < 1:
                return 'neutral'

            # 如果看多看空得分接近，判为中性
            if abs(bull_score - bear_score) < 1 and max(bull_score, bear_score) > 0:
                return 'neutral'

            # 中性得分占主导
            if neu_score > max(bull_score, bear_score) * 1.5:
                return 'neutral'

            # 最终判断
            if bull_score > bear_score:
                return 'bullish'
            elif bear_score > bull_score:
                return 'bearish'
            else:
                return 'neutral'

        # 统计热词时也使用新的关键词库
        all_keywords = {**bullish_keywords, **bearish_keywords, **neutral_keywords}

        bullish_count = 0
        bearish_count = 0
        neutral_count = 0
        total_posts = len(posts)
        hot_keywords = {}

        # 分析帖子标题情绪
        decisive_count = 0
        for post in posts:
            title = post.get('title', '')
            sentiment_cls = _classify_title_sentiment(title)
            if sentiment_cls == 'bullish':
                bullish_count += 1
                decisive_count += 1
            elif sentiment_cls == 'bearish':
                bearish_count += 1
                decisive_count += 1
            else:
                neutral_count += 1

            # 统计热词
            for keyword in all_keywords:
                if keyword in title:
                    hot_keywords[keyword] = hot_keywords.get(keyword, 0) + 1

        # 计算比例
        bullish_ratio = round(bullish_count / total_posts * 100, 1) if total_posts > 0 else 0
        bearish_ratio = round(bearish_count / total_posts * 100, 1) if total_posts > 0 else 0
        neutral_ratio = round(neutral_count / total_posts * 100, 1) if total_posts > 0 else 0

        # 归一化
        total_ratio = bullish_ratio + bearish_ratio + neutral_ratio
        if total_ratio > 0:
            bullish_ratio = round(bullish_ratio / total_ratio * 100, 1)
            bearish_ratio = round(bearish_ratio / total_ratio * 100, 1)
            neutral_ratio = round(neutral_ratio / total_ratio * 100, 1)

        # 新增：根据有效样本比例计算置信度衰减系数
        confidence = round(decisive_count / total_posts * 100, 1) if total_posts else 0.0
        amp = max(0.25, min(1.0, confidence / 100))

        # 情绪得分 (0-100, 基于看涨比例，叠加置信度衰减)
        sentiment_score = round(50 + ((bullish_ratio - bearish_ratio) / 2) * amp, 1)

        # 提取top5热词
        top_keywords = sorted(hot_keywords.items(), key=lambda x: x[1], reverse=True)[:5]
        hot_keywords_list = [kw for kw, count in top_keywords]

        guba_sentiment = {
            'total_posts': total_posts,
            # The crawler does not reliably identify distinct authors. Never
            # present a post-count-derived guess as an observed user count.
            'active_users': None,
            'active_users_available': False,
            'sample_scope': '本次抓取到的近期帖子标题样本',
            'historical_attention_available': False,
            'interpretation': '仅作弱情绪/关注度线索；无历史基线时不判断热度异动，不作为利好事实或独立看涨信号。',
            'bullish_ratio': bullish_ratio,
            'bearish_ratio': bearish_ratio,
            'neutral_ratio': neutral_ratio,
            'hot_keywords': hot_keywords_list,
            'sentiment_score': sentiment_score,
            'effective_posts': total_posts,
            'spam_removed': spam_removed,
            'confidence': round(decisive_count / total_posts * 100, 1) if total_posts else 0.0,
        }

        # 综合判断
        if bullish_ratio > 60:
            guba_sentiment['overall'] = '强烈看多'
        elif bullish_ratio > 50:
            guba_sentiment['overall'] = '看多'
        elif bearish_ratio > 60:
            guba_sentiment['overall'] = '强烈看空'
        elif bearish_ratio > 50:
            guba_sentiment['overall'] = '看空'
        else:
            guba_sentiment['overall'] = '中性'

        return self._attach_guba_proxy_metadata(
            guba_sentiment, 'eastmoney_guba_dynamic_crawl', posts, limit)

    @staticmethod
    def _attach_guba_proxy_metadata(result, data_source, posts, requested_count=None):
        """Attach provenance without implying authors' identities or positions."""
        retrieved_at = _cn_now().astimezone().isoformat(timespec='seconds')
        source_dates = []
        for post in posts or []:
            if not isinstance(post, dict):
                continue
            raw = next((post.get(key) for key in
                        ('publish_time', 'post_time', 'create_time', 'time')
                        if post.get(key)), None)
            parsed = pd.to_datetime(raw, errors='coerce') if raw is not None else pd.NaT
            if not pd.isna(parsed):
                source_dates.append(parsed)
        as_of = max(source_dates).isoformat() if source_dates else None
        sample_count = len(posts or [])
        status = 'available' if sample_count else 'unavailable'
        metadata = {
            'data_status': status,
            'data_source': data_source if sample_count else None,
            'as_of': as_of,
            'retrieved_at': retrieved_at if sample_count else None,
            'freshness_status': 'source_time_known' if as_of else 'source_time_unknown',
            'sample_count': sample_count,
            'requested_count': requested_count,
            'proxy_type': 'recent_discussion_title_sentiment_and_attention',
            'author_identity_observed': False,
            'investor_position_or_cost_observed': False,
            'limitations': '帖子标题样本不是散户人数、净买入、账户持仓或套牢成本；未提供源端发布时间时，内容新鲜度未知。',
        }
        result.update({
            'data_status': metadata['data_status'],
            'data_source': metadata['data_source'],
            'data_as_of': metadata['as_of'],
            'retrieved_at': metadata['retrieved_at'],
            'freshness_status': metadata['freshness_status'],
            'proxy_metadata': metadata,
        })
        return result

    def _get_guba_from_api(self, limit=50):
        """使用API获取股吧情绪作为备用方案"""
        try:
            # 东方财富股吧API
            url = f"http://gbapi.eastmoney.com/post/api/v1/posts"
            params = {
                'code': self.stock_code,
                'ps': limit,
                'pn': 1
            }

            response = requests.get(url, params=params, headers=self.headers, timeout=10)
            if response.status_code != 200 or not response.text or not response.text.strip():
                return self._get_default_guba_sentiment()
            try:
                data = response.json()
            except Exception:
                return self._get_default_guba_sentiment()

            if data and data.get('data') and data['data'].get('list'):
                posts = data['data']['list']

                bullish_keywords = ['看多', '买入', '加仓', '涨', '利好', '牛', '突破', '上涨', '暴涨']
                bearish_keywords = ['看空', '卖出', '减仓', '跌', '利空', '熊', '破位', '下跌', '暴跌']

                bullish_count = 0
                bearish_count = 0

                for post in posts:
                    title = post.get('title', '')
                    is_bullish = any(kw in title for kw in bullish_keywords)
                    is_bearish = any(kw in title for kw in bearish_keywords)

                    if is_bullish and not is_bearish:
                        bullish_count += 1
                    elif is_bearish and not is_bullish:
                        bearish_count += 1

                total_posts = len(posts)
                bullish_ratio = round(bullish_count / total_posts * 100, 1) if total_posts > 0 else 0
                bearish_ratio = round(bearish_count / total_posts * 100, 1) if total_posts > 0 else 0
                neutral_ratio = round((total_posts - bullish_count - bearish_count) / total_posts * 100,
                                      1) if total_posts > 0 else 0

                # 新增：根据有效样本比例计算置信度衰减系数
                effective_posts = bullish_count + bearish_count
                amp = max(0.25, min(1.0, (effective_posts / total_posts) if total_posts > 0 else 0.0))

                sentiment_score = round(50 + ((bullish_ratio - bearish_ratio) / 2) * amp, 1)

                guba_sentiment = {
                    'total_posts': total_posts,
                    'active_users': None,
                    'active_users_available': False,
                    'sample_scope': '本次抓取到的近期帖子标题样本',
                    'historical_attention_available': False,
                    'interpretation': '仅作弱情绪/关注度线索；无历史基线时不判断热度异动，不作为利好事实或独立看涨信号。',
                    'bullish_ratio': bullish_ratio,
                    'bearish_ratio': bearish_ratio,
                    'neutral_ratio': neutral_ratio,
                    'hot_keywords': [],
                    'sentiment_score': sentiment_score,
                    'confidence': round((effective_posts / total_posts) * 100, 1) if total_posts > 0 else 0.0,
                    'overall': '强烈看多' if bullish_ratio > 60 else (
                        '偏多' if bullish_ratio > 50 else ('偏空' if bearish_ratio > 50 else '中性'))
                }

                return self._attach_guba_proxy_metadata(
                    guba_sentiment, 'eastmoney_guba_posts_api', posts, limit)

        except Exception:
            return self._get_default_guba_sentiment()

        return self._get_default_guba_sentiment()

    def get_institutional_activity(self):
        """
        获取机构活动数据 - 已移除(股民情绪只关注评论)

        Returns:
            dict: 机构活动数据
        """
        # 根据用户要求,股民情绪分析只需要展示评论情绪
        # 机构活动数据已移除
        return self._get_default_institutional_activity()

    def _classify_capital_strength(self, inflow_rate, inflow_amount=None):
        """分类资金流向强度"""
        # 优先使用流入率判断
        if inflow_rate and abs(inflow_rate) > 0.1: # 简单的非零检查
            if abs(inflow_rate) > 10:
                return '强'
            elif abs(inflow_rate) > 5:
                return '中'
            else:
                return '弱'
        
        # 如果流入率不可用，使用绝对金额判断 (单位: 元)
        if inflow_amount is not None:
            amount_abs = abs(inflow_amount)
            if amount_abs > 100_000_000: # 1亿
                return '强'
            elif amount_abs > 30_000_000: # 3000万
                return '中'
            else:
                return '弱'
                
        return '弱'

    def get_comprehensive_sentiment(self, verbose: bool = True, include_guba: bool = True, *, review_day=None, include_dragon_tiger: bool = True):
        """Get the unified multi-source sentiment result through the adapter layer."""
        bundle = None
        try:
            from data_store.market_data_service import acquire_dataset

            bundle = acquire_dataset(
                "stock_sentiment",
                {"code": self.stock_code, "verbose": verbose, "include_guba": include_guba, "review_day": review_day, "include_dragon_tiger": include_dragon_tiger},
                source_order=("investor_sentiment",),
                strategy="first_usable",
            )
            records = bundle.get("records") or []
            if records and isinstance(records[0], dict):
                result = records[0].get("data")
                if isinstance(result, dict):
                    result = dict(result)
                    result["acquisition_status"] = bundle.get("status")
                    result["source_status"] = bundle.get("providers") or []
                    return result
        except Exception:
            logger.warning("Sentiment adapter unavailable for %s", self.stock_code, exc_info=True)

        unavailable_components = {
            name: {
                "data_status": "unavailable", "data_source": None, "as_of": None,
                "freshness_status": "unknown",
            }
            for name in (
                "discussion_attention", "market_state", "sector_state",
                "order_size_flow", "dragon_tiger_public_record",
            )
        }
        source_status = bundle.get("providers") or [] if isinstance(bundle, dict) else []
        acquisition_status = bundle.get("status") or "unavailable" if isinstance(bundle, dict) else "unavailable"
        guba = self._get_default_guba_sentiment()
        guba.update({"bullish_ratio": None, "bearish_ratio": None, "neutral_ratio": None,
                     "sentiment_score": None, "overall": "数据不可用"})
        if not include_guba:
            guba.update({
                "excluded": True, "data_status": "excluded",
                "overall": "未采集（个人评论不纳入）",
            })
        market = self._get_default_overall_market_sentiment()
        market.update({"sentiment_score": None, "overall": "数据不可用", "emotion": "unknown"})
        sector = self._get_default_sector_sentiment()
        sector.update({"sentiment_score": None, "overall": "数据不可用", "emotion": "unknown"})
        flow = self._get_default_capital_flow()
        for key in ("main_inflow", "retail_inflow", "main_inflow_rate", "super_large_inflow",
                    "large_inflow", "medium_inflow", "small_inflow"):
            flow[key] = None
        dragon_tiger = self._get_default_dragon_tiger()
        dragon_tiger["last_signal"] = None
        return {
            "stock_code": self.stock_code,
            "update_time": _cn_now().strftime("%Y-%m-%d %H:%M:%S"),
            "guba_sentiment": guba,
            "overall_market_sentiment": market,
            "sector_sentiment": sector,
            "capital_flow": flow,
            "dragon_tiger": dragon_tiger,
            "sentiment_proxy": {
                "data_status": "unavailable", "components": unavailable_components,
                "as_of": None, "retrieved_at": None, "freshness_status": "unknown",
                "author_identity_observed": False,
                "investor_position_or_cost_observed": False,
            },
            "comprehensive_score": None,
            "comprehensive_score_type": "heuristic_proxy_score_not_probability",
            "comprehensive_sentiment": "未知",
            "comprehensive_validation_status": "unavailable",
            "acquisition_status": acquisition_status,
            "source_status": source_status,
        }

    def _collect_comprehensive_sentiment(
        self, verbose: bool = True, include_guba: bool = True, *, review_day=None,
        include_dragon_tiger: bool = True,
    ):
        """
        获取综合情绪分析 - 专注于评论情绪分析

        Returns:
            dict: 综合情绪数据
        """
        if verbose:
            print(f"😊 正在分析 {self.stock_code} 的股民评论情绪...")

        # 快速研判可明确排除个人股吧评论，避免把情绪化、不可核验的 UGC 当成信息面依据。
        # 其他调用方保留既有默认行为；仅 include_guba=False 时不触发股吧 API/页面抓取。
        if include_guba:
            guba_sentiment = self.get_guba_sentiment()
        else:
            excluded_guba = self._get_default_guba_sentiment()
            excluded_meta = dict(excluded_guba.get('proxy_metadata') or {})
            excluded_meta.update({
                'data_status': 'excluded',
                'data_source': None,
                'as_of': None,
                'retrieved_at': None,
                'freshness_status': 'not_collected',
                'limitations': '当前调用明确排除了个人股吧评论；没有讨论样本可供判断。',
            })
            excluded_guba.update({
                'overall': '未采集（个人评论不纳入）',
                'excluded': True,
                'data_status': 'excluded',
                'data_source': None,
                'data_as_of': None,
                'retrieved_at': None,
                'freshness_status': 'not_collected',
                'proxy_metadata': excluded_meta,
            })
            guba_sentiment = {
                **excluded_guba,
            }

        # 获取大盘整体情绪与所属板块情绪
        try:
            overall_market_sentiment = self.get_overall_market_sentiment(review_day=review_day)
        except Exception as e:
            if verbose:
                print(f"   ⚠️  获取大盘情绪失败，使用默认值: {str(e)}")
            overall_market_sentiment = self._get_default_overall_market_sentiment()

        try:
            sector_sentiment = self.get_sector_info_and_sentiment()
        except Exception as e:
            if verbose:
                print(f"   ⚠️  获取板块情绪失败，使用默认值: {str(e)}")
            sector_sentiment = self._get_default_sector_sentiment()

        data = {
            'stock_code': self.stock_code,
            'update_time': _cn_now().strftime('%Y-%m-%d %H:%M:%S'),
            'guba_sentiment': guba_sentiment,
            'overall_market_sentiment': overall_market_sentiment,
            'sector_sentiment': sector_sentiment,
        }
        # Only observed score-bearing inputs can form a baseline. Flow/LHB are
        # modifiers; they cannot manufacture a neutral score when baselines are missing.
        guba_score = guba_sentiment.get('sentiment_score')
        guba_status = guba_sentiment.get('data_status')
        guba_meta_for_score = guba_sentiment.get('proxy_metadata') or {}
        score_anchor_day = self._parse_source_day(review_day) if review_day else _cn_now().date()

        def has_source_clock(source, as_of):
            observed_day = self._parse_source_day(as_of)
            return (
                isinstance(source, str) and bool(source.strip())
                and observed_day is not None and score_anchor_day is not None
                and observed_day <= score_anchor_day
            )

        score_inputs = []
        if (include_guba and guba_status in ('available', 'fresh', 'partial')
                and isinstance(guba_score, (int, float)) and not isinstance(guba_score, bool)
                and math.isfinite(float(guba_score))
                and has_source_clock(guba_meta_for_score.get('data_source'), guba_meta_for_score.get('as_of'))):
            score_inputs.append(('discussion_attention', float(guba_score)))

        market_score = overall_market_sentiment.get('sentiment_score') if isinstance(overall_market_sentiment, dict) else None
        market_source = overall_market_sentiment.get('data_source') if isinstance(overall_market_sentiment, dict) else None
        market_as_of = (
            (overall_market_sentiment.get('data_as_of') or overall_market_sentiment.get('as_of'))
            if isinstance(overall_market_sentiment, dict) else None
        )
        if (isinstance(market_score, (int, float)) and not isinstance(market_score, bool)
                and math.isfinite(float(market_score))
                and has_source_clock(market_source, market_as_of)):
            score_inputs.append(('market_state', float(market_score)))

        sector_outer_for_score = sector_sentiment if isinstance(sector_sentiment, dict) else {}
        sector_inner_for_score = sector_outer_for_score.get('sector_sentiment')
        if not isinstance(sector_inner_for_score, dict):
            sector_inner_for_score = sector_outer_for_score
        sector_score = sector_inner_for_score.get('sentiment_score') if isinstance(sector_inner_for_score, dict) else None
        if (not review_day and self._is_usable_sector_sentiment(sector_inner_for_score)
                and has_source_clock(
                    sector_inner_for_score.get('data_source'),
                    sector_inner_for_score.get('data_as_of') or sector_inner_for_score.get('as_of'),
                )):
            score_inputs.append(('sector_state', float(sector_score)))

        sentiment_score = sum(value for _, value in score_inputs) / len(score_inputs) if score_inputs else None
        sentiment_base_basis = ','.join(name for name, _ in score_inputs) if score_inputs else None

        # 资金流与龙虎榜加分（轻权重）
        bonus_points = 0.0
        bonus_reasons = []

        # 主力资金流向
        try:
            capital_flow = self.get_capital_flow(review_day=review_day, max_age_days=15)
        except Exception as e:
            if verbose:
                print(f"   ⚠️  获取资金流向失败，使用默认值: {str(e)}")
            capital_flow = self._get_default_capital_flow()

        data['capital_flow'] = capital_flow
        capital_flow.setdefault('measure_semantics', '按订单大小分类的资金流代理；不识别交易者身份')
        capital_flow.setdefault('investor_identity_observed', False)

        try:
            inflow_raw = capital_flow.get('main_inflow')
            inflow = (
                float(inflow_raw)
                if isinstance(inflow_raw, (int, float)) and math.isfinite(float(inflow_raw))
                and capital_flow.get('data_status') in ('available', 'fresh', 'partial')
                else None
            )
            strength = capital_flow.get('strength')

            # 加分策略：流入为正，按强度微调（上限+4）
            if inflow is not None and inflow > 0:
                if strength == '强':
                    bonus_points += 4
                    bonus_reasons.append('大单规模资金流代理强势净流入 +4')
                elif strength == '中':
                    bonus_points += 2.5
                    bonus_reasons.append('大单规模资金流代理净流入(中) +2.5')
                elif strength == '弱':
                    bonus_points += 1
                    bonus_reasons.append('大单规模资金流代理净流入(弱) +1')
            elif inflow is not None and inflow < 0:
                # 负流出轻微扣分（下限-3）
                if strength == '强':
                    bonus_points -= 3
                    bonus_reasons.append('大单规模资金流代理强势净流出 -3')
                elif strength == '中':
                    bonus_points -= 2
                    bonus_reasons.append('大单规模资金流代理净流出(中) -2')
                elif strength == '弱':
                    bonus_points -= 1
                    bonus_reasons.append('大单规模资金流代理净流出(弱) -1')
        except Exception as _exc:
            logger.warning("investor_sentiment.py:1806 non-fatal exception: %s", _exc)
        # 龙虎榜由独立评分维度采集，避免情绪维度重复发起同一多源请求。
        if include_dragon_tiger:
            try:
                dragon_tiger = self.get_dragon_tiger_list(limit=10, days=15, review_day=review_day)
            except Exception as e:
                if verbose:
                    print(f"   ⚠️  获取龙虎榜失败，使用默认值: {str(e)}")
                dragon_tiger = self._get_default_dragon_tiger()
        else:
            dragon_tiger = self._get_default_dragon_tiger()
            dragon_tiger.update({
                "data_status": "not_collected",
                "last_date": None,
                "last_reason": None,
                "last_signal": None,
                "collection_note": "由独立龙虎榜评分维度采集，避免重复请求。",
            })

        data['dragon_tiger'] = dragon_tiger

        try:
            if dragon_tiger.get('has_records'):
                last_signal = dragon_tiger.get('last_signal', '中性')
                if last_signal == '正面':
                    bonus_points += 3
                    bonus_reasons.append('近期龙虎榜净买入 +3')
                elif last_signal == '负面':
                    bonus_points -= 3
                    bonus_reasons.append('近期龙虎榜净卖出 -3')
        except Exception as _exc:
            logger.warning("investor_sentiment.py:1838 non-fatal exception: %s", _exc)
        guba_meta = guba_sentiment.get('proxy_metadata') or {}
        market_overall = overall_market_sentiment if isinstance(overall_market_sentiment, dict) else {}
        sector_outer = sector_sentiment if isinstance(sector_sentiment, dict) else {}
        sector_inner = sector_outer.get('sector_sentiment')
        if not isinstance(sector_inner, dict):
            sector_inner = sector_outer
        flow_status = capital_flow.get('data_status') or 'unknown'
        lhb_status = dragon_tiger.get('data_status') or (
            'unknown' if dragon_tiger.get('has_records') else 'unavailable')
        market_change = market_overall.get('primary_change_pct')
        market_status = market_overall.get('data_status') or (
            'available' if isinstance(market_change, (int, float))
            and math.isfinite(float(market_change)) and market_overall.get('data_source')
            else 'unavailable'
        )
        sector_status = sector_inner.get('data_status') or (
            'available' if self._is_usable_sector_sentiment(sector_inner) else 'unavailable'
        )
        components = {
            'discussion_attention': {
                'data_status': guba_meta.get('data_status', 'unavailable'),
                'data_source': guba_meta.get('data_source'),
                'as_of': guba_meta.get('as_of'),
                'retrieved_at': guba_meta.get('retrieved_at'),
                'sample_count': guba_meta.get('sample_count'),
                'freshness_status': guba_meta.get('freshness_status', 'unknown'),
                'semantics': '近期帖子标题情绪/关注度代理；不能识别作者身份、持仓或成本',
            },
            'market_state': {
                'data_status': market_status,
                'data_source': market_overall.get('data_source'),
                'as_of': market_overall.get('data_as_of') or market_overall.get('as_of'),
                'freshness_status': market_overall.get('freshness_status', 'unknown'),
                'semantics': '大盘情绪/状态代理，不是个股方向概率',
            },
            'sector_state': {
                'data_status': sector_status,
                'data_source': (
                    sector_inner.get('data_source')
                    if str(sector_outer.get('data_source') or '').strip().lower() in ('', 'cache')
                    else sector_outer.get('data_source')
                ) or sector_outer.get('data_source'),
                'as_of': sector_inner.get('data_as_of') or sector_inner.get('as_of'),
                'freshness_status': 'unknown',
                'semantics': '所属板块状态代理，不代表个股收益概率',
            },
            'order_size_flow': {
                'data_status': flow_status,
                'data_source': capital_flow.get('data_source'),
                'as_of': capital_flow.get('date'),
                'retrieved_at': capital_flow.get('retrieved_at'),
                'freshness_status': capital_flow.get('freshness_status', 'unknown'),
                'semantics': capital_flow.get('measure_semantics') or '订单大小分类代理，不识别交易者身份',
            },
            'dragon_tiger_public_record': {
                'data_status': lhb_status,
                'data_source': dragon_tiger.get('data_source'),
                'as_of': dragon_tiger.get('last_date'),
                'retrieved_at': dragon_tiger.get('retrieved_at'),
                'freshness_status': dragon_tiger.get('freshness_status', 'unknown'),
                'semantics': '公开龙虎榜席位记录；席位记录不等于全部主力持仓',
            },
        }
        observed_components = sum(
            bool(component.get('data_status') in ('available', 'fresh', 'partial', 'verified_empty')
                 and has_source_clock(component.get('data_source'), component.get('as_of')))
            for name, component in components.items()
            if not review_day or name in {
                'discussion_attention', 'order_size_flow', 'dragon_tiger_public_record',
            }
        )
        data['sentiment_proxy'] = {
            'data_status': 'partial' if observed_components else 'unavailable',
            'components': components,
            'score_base_basis': sentiment_base_basis,
            'score_base_note': (
                '基线仅由带来源和时间戳的已观测分项组成；资金流和龙虎榜只作修正项。'
                if sentiment_base_basis else '没有带来源和时间戳的可评分分项，不生成综合分。'
            ),
            'as_of': None,  # components have different source clocks
            'retrieved_at': _cn_now().astimezone().isoformat(timespec='seconds'),
            'freshness_status': 'component_specific; aggregate_as_of_not_defined',
            'proxy_type': 'market/sector state, discussion attention, order-size flow and public records; not investor identity or positions',
            'author_identity_observed': False,
            'investor_position_or_cost_observed': False,
            'limitations': '各组件来源和时间口径不同，不能合并成真实散户持仓、净买入或套牢成本；该综合分是启发式代理分，不是校准概率。',
        }

        # 没有任何可核验观测时，中性参考基线不得伪装成情绪分。
        if not observed_components or sentiment_score is None:
            data['comprehensive_score'] = None
            data['comprehensive_sentiment'] = '数据不足'
            data['comprehensive_score_type'] = 'unavailable_no_observed_components'
            data['comprehensive_validation_status'] = 'unavailable'
        else:
            sentiment_score_adj = max(0, min(100, round(sentiment_score + bonus_points, 1)))
            data['comprehensive_score'] = sentiment_score_adj
            data['comprehensive_score_type'] = 'heuristic_proxy_score_not_probability'
            data['comprehensive_validation_status'] = 'research_only'
        if bonus_reasons:
            data['bonus_reasons'] = bonus_reasons

        # 综合情绪判断
        if data['comprehensive_score'] is not None:
            if data['comprehensive_score'] >= 70:
                data['comprehensive_sentiment'] = '强烈看多'
            elif data['comprehensive_score'] >= 55:
                data['comprehensive_sentiment'] = '偏多'
            elif data['comprehensive_score'] >= 45:
                data['comprehensive_sentiment'] = '中性'
            elif data['comprehensive_score'] >= 30:
                data['comprehensive_sentiment'] = '偏空'
            else:
                data['comprehensive_sentiment'] = '强烈看空'

        if verbose:
            print(f"✅ 情绪分析完成")
            print(f"   - 综合情绪: {data['comprehensive_sentiment']} ({data['comprehensive_score']}分)")
            print(f"   - 股吧评论: {data['guba_sentiment']['overall']}")
            print(f"   - 看多比例: {data['guba_sentiment']['bullish_ratio']}%")
            print(f"   - 看空比例: {data['guba_sentiment']['bearish_ratio']}%")
            # 额外输出市场与板块情绪摘要
            try:
                om = data['overall_market_sentiment']
                primary_name = om.get('primary_index', {}).get('name', '所属大盘')
                primary_chg = om.get('primary_change_pct', 'N/A')
                print(f"   - 大盘情绪: {om.get('overall', 'N/A')} 所属大盘: {primary_name} 涨跌: {primary_chg}%")
            except Exception as _exc:
                logger.warning("investor_sentiment.py:1964 non-fatal exception: %s", _exc)
            try:
                sector_info = data['sector_sentiment']
                if isinstance(sector_info, dict) and 'sector_sentiment' in sector_info:
                    # 新的数据结构：有嵌套的sector_sentiment
                    inner_sector = sector_info['sector_sentiment']
                    sector_name = sector_info.get('sector_name', 'N/A')
                    overall = inner_sector.get('overall', 'N/A')
                    change_pct = inner_sector.get('change_pct', 'N/A')
                    print(f"   - 板块情绪: {overall} ({sector_name}) 涨跌: {change_pct}%")
                else:
                    # 旧的数据结构：直接访问
                    sector_name = sector_info.get('sector_name', 'N/A')
                    overall = sector_info.get('overall', 'N/A')
                    change_pct = sector_info.get('change_pct', 'N/A')
                    print(f"   - 板块情绪: {overall} ({sector_name}) 涨跌: {change_pct}%")
            except Exception as e:
                print(f"   - 板块情绪: 获取失败 - {str(e)}")
                pass
            try:
                cf = data.get('capital_flow', {})
                dt = data.get('dragon_tiger', {})
                if cf:
                    print(f"   - 资金流向: {cf.get('trend','未知')}({cf.get('strength','未知')}) 主力净流入率: {cf.get('main_inflow_rate', 0)}%")
                if dt and dt.get('has_records'):
                    print(f"   - 龙虎榜: {dt.get('last_signal','中性')}({dt.get('last_date','N/A')}) 原因: {dt.get('last_reason','N/A')}")
            except Exception as _exc:
                logger.warning("investor_sentiment.py:1991 non-fatal exception: %s", _exc)
        return data

    def _get_default_dragon_tiger(self):
        """返回默认龙虎榜数据"""
        return {
            'data_status': 'unavailable',
            'data_source': None,
            'retrieved_at': None,
            'freshness_status': 'unknown',
            'has_records': None,
            'last_date': None,
            'last_reason': None,
            'last_signal': None,
            'last_strength_ratio': None,
            'recent_positive': None,
            'recent_negative': None,
            'records': []
        }

    def _get_default_capital_flow(self):
        """返回默认资金流向数据"""
        return {
            'date': 'N/A',
            'data_status': 'unavailable',
            'data_source': None,
            'retrieved_at': None,
            'freshness_status': 'unknown',
            'measure_semantics': '按订单大小分类的资金流代理；不识别交易者身份',
            'investor_identity_observed': False,
            'main_inflow': None,
            'retail_inflow': None,
            'retail_inflow_semantics': 'small_plus_medium_order_size_proxy_not_retail_identity',
            'main_inflow_rate': None,
            'super_large_inflow': None,
            'large_inflow': None,
            'medium_inflow': None,
            'small_inflow': None,
            'trend': 'unknown',
            'strength': '未知',
        }

    def _get_default_market_sentiment(self):
        """返回默认市场情绪数据"""
        return {
            'turnover_rate': 'N/A',
            'volume_ratio': 'N/A',
            'amplitude': 'N/A',
            'up_down_ratio': 'N/A',
            'market_cap_rank': 'N/A',
            'turnover_emotion': '未知',
        }

    def _get_default_overall_market_sentiment(self):
        """返回默认大盘整体情绪数据"""
        return {
            'indices': {},
            'data_status': 'unavailable',
            'sentiment_score': None,
            'overall': '数据不足',
            'emotion': 'unknown',
            'primary_index': None,
            'primary_change_pct': None,
            'avg_change_pct': None,
        }

    def _get_sector_info_fallback(self):
        """
        备用方案：从其他数据源获取板块信息
        
        Returns:
            dict: 板块信息和情绪数据
        """
        return {
            'sector_name': None,
            'sector_sentiment': self._get_default_sector_sentiment(),
            'stock_name': None,
            'current_price': None,
            'industry': None,
            'concept_sectors': [],
            'data_source': None,
            'data_status': 'unavailable',
            'reason': 'sector_source_unavailable',
        }
    
    def _get_default_sector_sentiment(self):
        """返回默认板块情绪数据"""
        return {
            'available': False,
            'data_status': 'unavailable',
            'data_scope': 'sector',
            'data_source': None,
            'sector_name': None,
            'sector_code': None,
            'change_pct': None,
            'turnover_rate': None,
            'sentiment_score': None,
            'overall': '数据不足',
            'emotion': 'unknown',
        }

    def _get_default_guba_sentiment(self):
        """返回默认股吧情绪数据"""
        return {
            'total_posts': None,
            'active_users': None,
            'active_users_available': False,
            'sample_scope': '无可用帖子样本',
            'historical_attention_available': False,
            'interpretation': '股吧历史帖子时间序列不可用；缺失不按中性或利好处理。',
            'bullish_ratio': None,
            'bearish_ratio': None,
            'neutral_ratio': None,
            'hot_keywords': [],
            'sentiment_score': None,
            'overall': '数据不足',
            'data_status': 'unavailable',
            'data_source': None,
            'data_as_of': None,
            'retrieved_at': None,
            'freshness_status': 'unknown',
            'proxy_metadata': {
                'data_status': 'unavailable',
                'data_source': None,
                'as_of': None,
                'retrieved_at': None,
                'freshness_status': 'unknown',
                'sample_count': None,
                'proxy_type': 'recent_discussion_title_sentiment_and_attention',
                'author_identity_observed': False,
                'investor_position_or_cost_observed': False,
                'limitations': '帖子标题样本不是散户人数、净买入、账户持仓或套牢成本。',
            },
        }

    def _get_default_institutional_activity(self):
        """返回默认机构活动数据"""
        return {
            'data_status': 'unavailable',
            'recent_research': None,
            'institutional_buyers': None,
            'institutional_sellers': None,
            'net_institutional_buy': None,
            'activity_level': '未知',
            'last_research_date': 'N/A',
        }


if __name__ == "__main__":
    # 测试代码
    analyzer = InvestorSentimentAnalyzer("688343")
    data = analyzer.get_comprehensive_sentiment()

    print("\n" + "=" * 60)
    print("股民情绪分析结果:")
    print("=" * 60)

    import json

    print(json.dumps(data, indent=2, ensure_ascii=False))
