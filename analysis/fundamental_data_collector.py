#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
基本面财务数据采集模块
采集股票的关键财务指标和基本面数据
"""

import os
import hashlib
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup
import json
import time
import random
from pathlib import Path
import sys

# 添加项目根目录到路径 - 优先使用环境变量
# 尝试多个可能的路径位置
possible_roots = []
if 'KRONOS_PROJECT_ROOT' in os.environ:
    possible_roots.append(os.environ['KRONOS_PROJECT_ROOT'])
possible_roots.append(str(Path(__file__).parent.parent))  # analysis 的父目录
possible_roots.append(str(Path(__file__).parent.parent.parent))  # Frameworks 的父目录
possible_roots.append(str(Path(__file__).parent))  # 当前目录

# 查找有效的根目录
project_root = None
for root in possible_roots:
    root_path = Path(root)
    utils_path = root_path / 'utils'
    if root_path.exists() and utils_path.exists():
        project_root = str(root_path)
        break

if project_root is None:
    # 最后尝试从当前工作目录查找
    project_root = os.getcwd()

sys.path.insert(0, project_root)
# 也添加 utils 目录
utils_path = Path(project_root) / 'utils'
if utils_path.exists():
    sys.path.insert(0, str(utils_path))

from utils.retry_utils import (
    exponential_backoff_with_jitter,
    retry_with_fallback,
    validate_data_quality,
    handle_missing_fields
)
from data_store.network_environment import clear_invalid_sslkeylogfile

import logging
logger = logging.getLogger(__name__)


def _safe_exception_text(exc):
    text = str(exc)
    encoding = getattr(sys.stderr, "encoding", None) or "utf-8"
    return text.encode(encoding, errors="backslashreplace").decode(encoding, errors="replace")

_INDUSTRY_COMPARISON_CACHE = {}
_INDUSTRY_COMPARISON_CACHE_TTL = 3600
_COMPREHENSIVE_DATA_CACHE = {}
_COMPREHENSIVE_DATA_CACHE_TTL = 900


class FundamentalDataCollector:
    """基本面财务数据采集器"""

    def __init__(
        self, stock_code, minimal_api_mode: bool = None, *,
        valuation_received_at_cutoff: str | None = None,
        valuation_trade_date: str | None = None,
    ):
        """
        初始化基本面数据采集器

        Args:
            stock_code: 股票代码 (例如: '688343', '000001')
        """
        self.stock_code = stock_code
        # Historical/replay callers may set an explicit receipt-time watermark.
        # None preserves the live current-review lookup behavior.
        self.valuation_received_at_cutoff = valuation_received_at_cutoff
        self.valuation_trade_date = str(valuation_trade_date or "").strip()[:10] or None
        if minimal_api_mode is None:
            env_flag = os.environ.get('KRONOS_MINIMAL_FUNDAMENTAL_API', '1').strip().lower()
            minimal_api_mode = env_flag in {'1', 'true', 'yes', 'on'}
        self.minimal_api_mode = bool(minimal_api_mode)
        self.headers = {
            'User-Agent': 'curl/8.6.0',
            'Connection': 'close'
        }
        self.last_financial_indicator_attempts = []

    def _request_get(self, url, *, params=None, headers=None, timeout=10):
        """Make a direct provider request; do not route domestic quote hosts through a stale system proxy."""
        clear_invalid_sslkeylogfile()
        with requests.Session() as session:
            session.trust_env = False
            response = session.get(
                url, params=params, headers=headers or self.headers, timeout=timeout,
            )
            response.raise_for_status()
            return response

    def _get_data_via_curl(self, url, params):
        """使用curl命令行工具获取数据（作为requests的fallback）"""
        import subprocess
        import time
        
        max_retries = 3
        for attempt in range(max_retries):
            try:
                # 构建完整的URL参数
                query_string = "&".join([f"{k}={v}" for k, v in params.items()])
                full_url = f"{url}?{query_string}"
                
                cmd = ['curl', '-s', full_url, '-H', 'User-Agent: curl/8.6.0']
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
                
                if result.returncode == 0:
                    try:
                        return json.loads(result.stdout)
                    except json.JSONDecodeError:
                        if attempt < max_retries - 1:
                            time.sleep(1)
                            continue
                        return None
                else:
                    if attempt < max_retries - 1:
                        time.sleep(1)
                        continue
                    logger.warning("curl request failed: %s", _safe_exception_text(Exception(result.stderr)))
                    return None
            except Exception as e:
                if attempt < max_retries - 1:
                    time.sleep(1)
                    continue
                logger.warning("curl/provider request failed for %s: %s", self.stock_code, _safe_exception_text(e))
                return None
        return None

    def _get_market_code(self):
        """获取市场代码"""
        if self.stock_code.startswith('6') or self.stock_code.startswith('900'):
            return 'sh' + self.stock_code  # 沪市
        elif self.stock_code.startswith(('8', '4', '92')):
            return 'bj' + self.stock_code  # 北交所
        else:
            return 'sz' + self.stock_code  # 深市 (0, 3, 200等)

    def _get_market_id(self):
        """获取市场标识 (沪市1, 深市/北交所0)"""
        # 沪市: 6开头(主板/科创板), 900开头(B股)
        # 注意: 92开头是北交所, 应归为0
        if self.stock_code.startswith('6') or self.stock_code.startswith('900'):
            return '1'
        # 深市: 0开头(主板), 3开头(创业板), 2开头(B股)
        # 北交所: 8开头, 4开头, 92开头 -> 也在东方财富接口中通常归为0
        else:
            return '0'

    def _to_ts_code(self) -> str:
        """6 位代码 → 带交易所后缀的 ts_code（与 daily_basic 入库格式一致）。"""
        code = str(self.stock_code).strip()
        if code.startswith('6') or code.startswith('900'):
            return f"{code}.SH"
        if code.startswith(('4', '8', '92')):
            return f"{code}.BJ"
        return f"{code}.SZ"

    def _get_indicators_from_daily_basic(self):
        """Reject legacy snapshots until row-level source lineage is available.

        The current ``daily_basic`` schema stores values and a trade date only;
        it cannot establish provider, contract, rights decision, receipt time,
        units, or payload hash. A fresh date is not enough evidence for a
        current review, so values from that table must remain unused here.
        """
        return None

    def _attach_local_baostock_valuation(self, indicators, *, trade_date=None):
        """Fill only missing same-session fields from the local BaoStock adapter.

        This read path never fetches. A dated provider value is joined only to
        the same market session; cross-date valuation values are not mixed.
        Per-field provenance is retained because the primary quote may come
        from Tencent/Eastmoney while PS(TTM) comes from BaoStock.
        """
        if not isinstance(indicators, dict):
            return indicators
        target_day = str(
            trade_date or indicators.get("data_as_of") or indicators.get("pe_data_as_of") or ""
        ).strip()[:10]
        if len(target_day) != 10:
            return indicators
        try:
            from data_store.daily_valuation_repo import read_daily_valuation_for_date

            row = read_daily_valuation_for_date(
                self.stock_code, target_day, source="baostock",
                received_at_cutoff=self.valuation_received_at_cutoff,
            )
        except Exception as exc:  # noqa: BLE001 — unavailable local table keeps fields missing
            logger.debug("local BaoStock daily valuation read failed for %s: %s", self.stock_code, exc)
            return indicators
        if not row:
            return indicators

        out = dict(indicators)
        provenance = out.get("field_provenance")
        provenance = dict(provenance) if isinstance(provenance, dict) else {}
        row_meta = {
            "source": row.get("source"),
            "source_url": row.get("source_url"),
            "source_payload_sha256": row.get("raw_payload_sha256"),
            "contract_version": row.get("contract_version"),
            "data_as_of": row.get("as_of"),
            "received_at": row.get("received_at"),
        }

        def is_missing(value):
            if value is None:
                return True
            try:
                if pd.isna(value):
                    return True
            except (TypeError, ValueError):
                pass
            return str(value).strip().lower() in {"", "-", "--", "n/a", "none", "null", "nan"}

        def attach(fields, value, provenance_key):
            missing_fields = [field for field in fields if is_missing(out.get(field))]
            if value is None or not missing_fields:
                return False
            for field in missing_fields:
                out[field] = value
            provenance[provenance_key] = dict(row_meta)
            return True

        # PS aliases must describe one observation. If a primary provider has
        # already supplied either alias, mirror that value without relabeling it
        # as BaoStock; only fill both from BaoStock when both are absent.
        ps_current = next(
            (out.get(field) for field in ("ps_ratio", "ps_ttm")
             if not is_missing(out.get(field))),
            None,
        )
        if ps_current is None and row.get("ps_ttm") is not None:
            out["ps_ratio"] = out["ps_ttm"] = row["ps_ttm"]
            provenance["ps_ttm"] = dict(row_meta)
            out["ps_data_source"] = "baostock"
            out["ps_data_as_of"] = row.get("as_of")
            out["ps_data_received_at"] = row.get("received_at")
        elif ps_current is not None:
            if is_missing(out.get("ps_ratio")):
                out["ps_ratio"] = ps_current
            if is_missing(out.get("ps_ttm")):
                out["ps_ttm"] = ps_current

        turnover_attached = attach(
            ("turnover_rate",), row.get("turnover_rate"), "turnover_rate"
        )
        if is_missing(out.get("pb_ratio")):
            pb = row.get("pb_mrq")
            if pb is not None:
                out["pb_ratio"] = out["pb"] = pb
                provenance["pb_mrq"] = dict(row_meta)
        if is_missing(out.get("pe_value")):
            pe = row.get("pe_ttm")
            if pe is not None:
                out["pe_value"] = out["pe_ttm"] = pe
                out["pe_ratio"] = out["pe"] = f"亏损({pe:g})" if pe < 0 else round(pe, 2)
                out["pe_basis"] = "ttm"
                out["pe_data_source"] = "baostock"
                out["pe_data_as_of"] = row.get("as_of")
                provenance["pe_ttm"] = dict(row_meta)
        if provenance:
            out["field_provenance"] = provenance
        if turnover_attached:
            out["turnover_rate_data_source"] = "baostock"
            out["turnover_rate_data_as_of"] = row.get("as_of")
        return out

    def _get_local_baostock_daily_valuation(self):
        """Use one local BaoStock row for the explicitly requested session or live session."""
        try:
            from data_store.daily_valuation_repo import read_daily_valuation_for_date

            target_day = self.valuation_trade_date
            if not target_day and self.valuation_received_at_cutoff:
                # A historical cutoff without its target session is ambiguous;
                # never substitute the machine's latest completed session.
                return None
            if not target_day:
                from data_store.official_calendar import latest_completed_session
                target_day = str(latest_completed_session() or "").strip()[:10]
            row = read_daily_valuation_for_date(
                self.stock_code, target_day, source="baostock",
                received_at_cutoff=self.valuation_received_at_cutoff,
            ) if len(target_day) == 10 else None
        except Exception as exc:  # noqa: BLE001 — no local snapshot leaves the source unavailable
            logger.debug("local BaoStock daily valuation lookup failed for %s: %s", self.stock_code, exc)
            return None
        if not row:
            return None
        indicators = self._format_indicators(
            row.get("pe_ttm") if row.get("pe_ttm") is not None else "-",
            row.get("pb_mrq") if row.get("pb_mrq") is not None else "-",
            "-", "-",
            turnover_rate=row.get("turnover_rate"),
            data_source="baostock",
            data_as_of=row.get("as_of"),
            pe_basis="ttm" if row.get("pe_ttm") is not None else "unknown",
        )
        indicators["ps_ratio"] = row.get("ps_ttm")
        indicators["ps_ttm"] = row.get("ps_ttm")
        indicators["ps_data_source"] = "baostock" if row.get("ps_ttm") is not None else None
        indicators["ps_data_as_of"] = row.get("as_of") if row.get("ps_ttm") is not None else None
        indicators["ps_data_received_at"] = row.get("received_at") if row.get("ps_ttm") is not None else None
        indicators["turnover_rate_data_source"] = "baostock" if row.get("turnover_rate") is not None else None
        indicators["turnover_rate_data_as_of"] = row.get("as_of") if row.get("turnover_rate") is not None else None
        indicators["field_provenance"] = {
            key: {
                "source": row.get("source"),
                "source_url": row.get("source_url"),
                "source_payload_sha256": row.get("raw_payload_sha256"),
                "contract_version": row.get("contract_version"),
                "data_as_of": row.get("as_of"),
                "received_at": row.get("received_at"),
            }
            for key, present in (
                ("pe_ttm", row.get("pe_ttm") is not None),
                ("pb_mrq", row.get("pb_mrq") is not None),
                ("ps_ttm", row.get("ps_ttm") is not None),
                ("turnover_rate", row.get("turnover_rate") is not None),
            ) if present
        }
        return indicators if self._has_valid_indicator_values(indicators) else None

    def get_financial_indicators(self):
        """Read valuation fields from actual providers; missing source data stays unavailable."""
        attempts = []
        self.last_financial_indicator_attempts = attempts

        def record(source, status, error=None):
            item = {'source': source, 'status': status}
            if error is not None:
                item['error_type'] = type(error).__name__
                item['reason'] = _safe_exception_text(error)
            attempts.append(item)

        # A historical receipt cutoff cannot use current provider endpoints or
        # the legacy daily_basic table (which has no row-level receipt lineage).
        # Only the dated local valuation repository can satisfy this read.
        if self.valuation_received_at_cutoff:
            if not self.valuation_trade_date:
                record('historical_valuation', 'blocked_missing_trade_date')
                return None
            try:
                local = self._get_local_baostock_daily_valuation()
            except Exception as exc:  # noqa: BLE001 — fail closed on local read errors
                record('baostock_local_daily_valuation', 'error', exc)
                return None
            if self._has_valid_indicator_values(local):
                record('baostock_local_daily_valuation', 'available')
                return local
            record('baostock_local_daily_valuation', 'missing_or_stale')
            return None

        try:
            db_data = self._get_indicators_from_daily_basic()
            if self._has_valid_indicator_values(db_data):
                record('daily_basic', 'available')
                return self._attach_local_baostock_valuation(db_data)
            record('daily_basic', 'blocked_missing_lineage')
        except Exception as exc:  # noqa: BLE001
            record('daily_basic', 'error', exc)
            logger.warning("daily_basic read failed for %s: %s", self.stock_code, _safe_exception_text(exc))

        try:
            tencent_data = self._get_financial_indicators_tencent()
            if self._has_valid_indicator_values(tencent_data):
                record('tencent', 'available')
                return self._attach_local_baostock_valuation(tencent_data)
            record('tencent', 'empty')
        except Exception as exc:  # noqa: BLE001
            record('tencent', 'error', exc)
            logger.warning("Tencent indicator request failed for %s: %s", self.stock_code, _safe_exception_text(exc))

        url = "https://push2.eastmoney.com/api/qt/stock/get"
        secid = f"{self._get_market_id()}.{self.stock_code}"
        params = {
            'secid': secid,
            'ut': 'bd1d9ddb04089700cf9c27f6f7426281',
            'fields': 'f8,f9,f20,f21,f23,f162,f167,f116,f117,f124',
            'invt': '2',
            'fltt': '2'
        }
        headers = self.headers.copy()
        headers['Referer'] = 'https://quote.eastmoney.com/'
        try:
            response = self._request_get(url, params=params, headers=headers, timeout=5)
            response.raise_for_status()
            payload = response.json()
            stock_data = payload.get('data') if isinstance(payload, dict) else None
            if isinstance(stock_data, dict):
                pe_ttm = stock_data.get('f162')
                candidate = self._format_indicators(
                    pe_ttm if pe_ttm is not None else stock_data.get('f9'),
                    stock_data.get('f167') if stock_data.get('f167') is not None else stock_data.get('f23'),
                    stock_data.get('f116') if stock_data.get('f116') is not None else stock_data.get('f20'),
                    stock_data.get('f117') if stock_data.get('f117') is not None else stock_data.get('f21'),
                    turnover_rate=stock_data.get('f8'),
                    data_source='eastmoney',
                    pe_basis='ttm' if pe_ttm is not None else 'unknown',
                    data_as_of=stock_data.get('f124'),
                )
                if self._has_valid_indicator_values(candidate):
                    record('eastmoney_stock_get', 'available')
                    return self._attach_local_baostock_valuation(candidate)
            record('eastmoney_stock_get', 'empty')
        except Exception as exc:  # noqa: BLE001
            record('eastmoney_stock_get', 'error', exc)
            logger.warning("Eastmoney stock/get failed for %s: %s", self.stock_code, _safe_exception_text(exc))

        try:
            fallback = self._get_financial_indicators_fallback()
            if self._has_valid_indicator_values(fallback):
                record('eastmoney_list_fallback', 'available')
                return self._attach_local_baostock_valuation(fallback)
            record('eastmoney_list_fallback', 'empty')
        except Exception as exc:  # noqa: BLE001
            record('eastmoney_list_fallback', 'error', exc)
            logger.warning("Financial indicator fallback failed for %s: %s", self.stock_code, _safe_exception_text(exc))
        local_baostock = self._get_local_baostock_daily_valuation()
        if self._has_valid_indicator_values(local_baostock):
            record('baostock_local_daily_valuation', 'available')
            return local_baostock
        record('baostock_local_daily_valuation', 'missing_or_stale')
        return None

    def _get_financial_indicators_fallback(self):
        """Try Eastmoney's single-code list and then its active-stock list."""
        url = "https://push2.eastmoney.com/api/qt/ulist.np/get"
        params = {
            'fltt': '2',
            'secids': f"{self._get_market_id()}.{self.stock_code}",
            'fields': 'f12,f14,f8,f9,f23,f20,f21,f162',
            'ut': 'bd1d9ddb04089700cf9c27f6f7426281'
        }
        try:
            response = self._request_get(url, params=params, headers=self.headers, timeout=5)
            response.raise_for_status()
            payload = response.json()
            diff = (((payload or {}).get('data') or {}).get('diff') or []) if isinstance(payload, dict) else []
            stock_data = next((item for item in diff if str(item.get('f12')) == self.stock_code), None)
            if stock_data:
                pe_ttm = stock_data.get('f162')
                candidate = self._format_indicators(
                    pe_ttm if pe_ttm is not None else stock_data.get('f9'),
                    stock_data.get('f23'), stock_data.get('f20'), stock_data.get('f21'),
                    turnover_rate=stock_data.get('f8'), data_source='eastmoney',
                    pe_basis='ttm' if pe_ttm is not None else 'unknown',
                )
                if self._has_valid_indicator_values(candidate):
                    return candidate
        except Exception as exc:  # noqa: BLE001
            logger.warning("Eastmoney ulist failed for %s: %s", self.stock_code, _safe_exception_text(exc))
        return self._get_from_top_active_stocks()

    def _get_financial_indicators_tencent(self):
        """从腾讯财经获取实时指标"""
        try:
            # 确定前缀
            if self.stock_code.startswith('6') or self.stock_code.startswith('900'):
                prefix = 'sh'
            elif self.stock_code.startswith(('0', '3', '2')):
                prefix = 'sz'
            elif self.stock_code.startswith(('4', '8', '92')):
                prefix = 'bj'
            else:
                return None
            
            url = f"http://qt.gtimg.cn/q={prefix}{self.stock_code}"
            resp = self._request_get(url, timeout=5)
            if resp.status_code == 200:
                content = resp.text
                if f"v_{prefix}{self.stock_code}=" in content:
                    data_str = content.split('="')[1].strip('";')
                    data = data_str.split('~')
                    if len(data) > 53:
                        # Index 52: PE (TTM)
                        # Index 46: PB
                        # Index 44: Total Market Cap (100M)
                        # Index 45: Circulating Market Cap (100M)
                        
                        pe = data[52]
                        pb = data[46]
                        total_mv = float(data[44]) * 100000000 if data[44] else None
                        circ_mv = float(data[45]) * 100000000 if data[45] else None
                        
                        candidate = {
                            'pe_ratio': float(pe) if pe else None,
                            'pe': float(pe) if pe else None,
                            'pe_ttm': float(pe) if pe else None,
                            'pe_value': float(pe) if pe else None,
                            'pe_basis': 'ttm' if pe else 'unknown',
                            'pb_ratio': float(pb) if pb else None,
                            'pb': float(pb) if pb else None,
                            'total_market_cap': total_mv,
                            'circulation_market_cap': circ_mv,
                            'turnover_rate': self._optional_float(data[38] if len(data) > 38 else None),
                            'turnover_rate_f': None,
                            'data_source': 'tencent',
                            'data_as_of': self._normalize_data_as_of(data[30] if len(data) > 30 else None),
                            'pe_data_source': 'tencent',
                            'pe_data_as_of': self._normalize_data_as_of(data[30] if len(data) > 30 else None),
                            'pe_source_url': url,
                            'pe_source_payload_sha256': hashlib.sha256(
                                content.encode('utf-8', errors='replace')
                            ).hexdigest(),
                            'pe_contract_version': 'tencent_gtimg_qt_fields_v1',
                            'pe_basis': 'ttm' if pe else 'unknown',
                            'pe_value': float(pe) if pe else None,
                            'pe_forward': None,
                            'share_data_source': None,
                            'share_data_as_of': None,
                            'total_shares': None,
                            'circulating_shares': None,
                            'free_float_shares': None,
                            'share_count_unit': 'shares',
                            # Fields not supplied by this endpoint remain unavailable.
                            'ps_ratio': None,
                            'roe': None,
                            'gross_margin': None,
                            'net_margin': None,
                            'debt_ratio': None,
                            'current_ratio': None
                        }
                        return candidate if self._has_valid_indicator_values(candidate) else None
        except Exception as e:
            logger.warning("Tencent indicator request failed for %s: %s", self.stock_code, _safe_exception_text(e))
        return None

    def _get_from_top_active_stocks(self):
        """从全市场成交额前200名中查找 (兜底方案)"""
        try:
            url = "https://push2.eastmoney.com/api/qt/clist/get"
            params = {
                'pn': '1',
                'pz': '200', # 前200名
                'po': '1',   # 降序
                'np': '1',
                'ut': 'bd1d9ddb04089700cf9c27f6f7426281',
                'fltt': '2',
                'invt': '2',
                'fid': 'f6', # 按成交额排序 (f6)
                'fs': 'm:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23',
                    'fields': 'f12,f8,f9,f23,f20,f21,f162'
            }
            
            response = self._request_get(url, params=params, headers=self.headers, timeout=8)
            data = response.json()
            
            if data and data.get('data') and data['data'].get('diff'):
                for stock in data['data']['diff']:
                    if str(stock.get('f12')) == self.stock_code:
                        logger.info("Active-stock list matched %s", self.stock_code)
                        return self._format_indicators(
                            stock.get('f162') if stock.get('f162') is not None else stock.get('f9'),
                            stock.get('f23'), 
                            stock.get('f20'), 
                            stock.get('f21'),
                            turnover_rate=stock.get('f8'),
                            data_source='eastmoney',
                            pe_basis='ttm' if stock.get('f162') is not None else 'unknown',
                        )
        except Exception as e:
            logger.warning("Active-stock fallback failed for %s: %s", self.stock_code, _safe_exception_text(e))
            
        return None

    @staticmethod
    def _optional_float(value):
        try:
            result = float(value)
            return result if np.isfinite(result) else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _normalize_data_as_of(value):
        if value in (None, '', '-'):
            return None
        text = str(value).strip()
        market_tz = ZoneInfo('Asia/Shanghai')
        try:
            if text.isdigit():
                if len(text) == 14:
                    parsed = datetime.strptime(text, '%Y%m%d%H%M%S')
                elif len(text) == 8:
                    parsed = datetime.strptime(text, '%Y%m%d')
                elif len(text) in (10, 13):
                    stamp = float(text)
                    if len(text) == 13:
                        stamp /= 1000.0
                    parsed = datetime.fromtimestamp(stamp, tz=market_tz)
                else:
                    return None
                date_only = len(text) == 8
            else:
                parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
                date_only = len(text) == 10
            local = parsed.replace(tzinfo=market_tz) if parsed.tzinfo is None else parsed.astimezone(market_tz)
            if local > datetime.now(market_tz):
                return None
            return local.date().isoformat() if date_only else local.strftime('%Y-%m-%d %H:%M:%S')
        except (TypeError, ValueError, OSError, OverflowError):
            return None

    @staticmethod
    def _has_numeric_evidence(payload, fields):
        if not isinstance(payload, dict):
            return False
        for field in fields:
            value = payload.get(field)
            if isinstance(value, bool) or value is None:
                continue
            try:
                if np.isfinite(float(value)):
                    return True
            except (TypeError, ValueError, OverflowError):
                continue
        return False

    def _has_valid_indicator_values(self, payload):
        return self._has_numeric_evidence(payload, (
            'pe_value', 'pe_ttm', 'pb_ratio', 'ps_ratio',
            'total_market_cap', 'circulation_market_cap', 'turnover_rate',
            'turnover_rate_f', 'roe', 'gross_margin', 'net_margin',
            'debt_ratio', 'current_ratio',
        ))

    def _has_valid_report_values(self, payload):
        return self._has_numeric_evidence(payload, (
            'revenue', 'net_profit', 'revenue_yoy', 'net_profit_yoy',
            'roe', 'gross_margin', 'net_margin', 'debt_ratio', 'cash_flow',
        ))

    def _format_indicators(self, pe, pb, total_mv, circ_mv, *, turnover_rate=None,
                           turnover_rate_f=None, data_source=None, data_as_of=None,
                           pe_basis='unknown'):
        """格式化指标数据"""
        # 处理PE
        pe_ratio = None
        pe_val = None
        if pe != '-':
            try:
                pe_val = float(pe)
                if pe_val < 0:
                    pe_ratio = f"亏损({pe_val})"
                else:
                    pe_ratio = round(pe_val, 2)
            except (ValueError, TypeError):
                pass

        # 处理PB
        pb_ratio = None
        if pb != '-':
            try:
                pb_ratio = round(float(pb), 2)
            except (ValueError, TypeError):
                pass

        # 处理市值 (API通常返回的是元，需要确认)
        # clist返回的通常是元
        total_market_cap = None
        if total_mv != '-':
            try:
                total_market_cap = float(total_mv)
            except (ValueError, TypeError):
                pass
                
        circulation_market_cap = None
        if circ_mv != '-':
            try:
                circulation_market_cap = float(circ_mv)
            except (ValueError, TypeError):
                pass

        normalized_pe_basis = str(pe_basis or 'unknown').strip().lower()
        if normalized_pe_basis not in {'ttm', 'forward', 'unknown'}:
            normalized_pe_basis = 'unknown'

        return {
            'pe_ratio': pe_ratio,
            'pe': pe_ratio,
            'pe_value': pe_val,
            'pe_basis': normalized_pe_basis,
            'pe_ttm': pe_val if normalized_pe_basis == 'ttm' else None,
            'pe_forward': None,
            'pb_ratio': pb_ratio,
            'pb': pb_ratio,
            'ps_ratio': None,
            'total_market_cap': total_market_cap,
            'circulation_market_cap': circulation_market_cap,
            'turnover_rate': self._optional_float(turnover_rate),
            'turnover_rate_f': self._optional_float(turnover_rate_f),
            'data_source': data_source,
            'data_as_of': self._normalize_data_as_of(data_as_of),
            'pe_data_source': data_source,
            'pe_data_as_of': self._normalize_data_as_of(data_as_of),
            'share_data_source': None,
            'share_data_as_of': None,
            'total_shares': None,
            'circulating_shares': None,
            'free_float_shares': None,
            'share_count_unit': 'shares',
            'roe': None,
            'gross_margin': None,
            'net_margin': None,
            'debt_ratio': None,
            'current_ratio': None,
        }

    @staticmethod
    def _cash_flow_pit_valid(items, observation_received_at):
        from data_store.financial_report_pit_repo import _instant
        published = _instant(items.get("cash_flow_published_at"))
        received = _instant(items.get("cash_flow_received_at"))
        bound = _instant(observation_received_at)
        return bool(published and received and bound and published <= received <= bound)

    def get_financial_reports(self):
        """
        获取最新财报数据 - 使用可靠的东方财富API

        Returns:
            dict: 财报数据
        """
        if self.valuation_received_at_cutoff:
            # Only an explicitly received, versioned report can satisfy a frozen read.
            from data_store.connection import readonly_conn
            from data_store.financial_report_pit_repo import read_financial_observations
            try:
                with readonly_conn() as conn:
                    rows = read_financial_observations(
                        conn, self.stock_code, "report_summary", self.valuation_received_at_cutoff
                    ) if conn is not None else []
                if not rows:
                    return None
                first = rows[0]
                peers = [r for r in rows if r["report_date"] == first["report_date"]]
                if len({r["payload_sha256"] for r in peers}) != 1:
                    return None
                return {**first["payload"], "report_date": first["report_date"],
                        "published_at": first["published_at"], "received_at": first["received_at"],
                        "data_source": first["source"], "source_url": first["source_url"],
                        "payload_sha256": first["payload_sha256"]}
            except Exception as exc:
                logger.warning("Frozen financial report unavailable for %s: %s", self.stock_code, type(exc).__name__)
                return None
        try:
            # 使用东方财富业绩报表API - 最可靠的数据源
            url = "http://datacenter-web.eastmoney.com/api/data/v1/get"
            params = {
                'reportName': 'RPT_LICO_FN_CPD',
                'columns': 'ALL',
                'filter': f'(SECURITY_CODE="{self.stock_code}")',
                'pageNumber': '1',
                'pageSize': '12',  # 获取最近12期用于TTM计算
                'sortColumns': 'UPDATE_DATE',
                'sortTypes': '-1'
            }

            response = self._request_get(url, params=params, headers=self.headers, timeout=10)
            data = response.json()

            # 未被上游实际返回的字段保持 None。
            reports = {
                'report_date': None,
                'revenue': None,
                'net_profit': None,
                'revenue_yoy': None,
                'net_profit_yoy': None,
                'roe': None,
                'gross_margin': None,
                'net_margin': None,
                'debt_ratio': None,
                'accounts_receivable': None,  # 应收账款
                'cash_flow': None,  # 现金流
                'cash_flow_report_date': None,
            }

            if data.get('success') and data.get('result'):
                records = data['result'].get('data', [])
                if records:
                    # 按报告期排序（降序）
                    try:
                        records_sorted = sorted(records, key=lambda r: str(r.get('REPORTDATE', '')), reverse=True)
                    except Exception:
                        records_sorted = records
                    latest = records_sorted[0]

                    reports['data_source'] = '东方财富财务报表'
                    reports['source_url'] = f'https://data.eastmoney.com/bbsj/{self.stock_code}.html'
                    reports['published_at'] = str(latest.get('NOTICE_DATE') or latest.get('NOTICE_DATE_NEW') or '')[:10]

                    # 提取报告期
                    report_date = latest.get('REPORTDATE', 'N/A')
                    if report_date != 'N/A':
                        reports['report_date'] = report_date[:10]  # 格式化日期

                    # 营业总收入 (元 -> 亿元)
                    revenue = latest.get('TOTAL_OPERATE_INCOME')
                    if revenue is not None:
                        reports['revenue'] = round(float(revenue) / 100000000, 2)

                    # 净利润 (元 -> 亿元)
                    net_profit = latest.get('PARENT_NETPROFIT')
                    if net_profit is not None:
                        reports['net_profit'] = round(float(net_profit) / 100000000, 2)

                    if not self.minimal_api_mode:
                        cash_flow = self._get_cash_flow_data()
                        if isinstance(cash_flow, dict):
                            reports['cash_flow'] = cash_flow.get('value')
                            reports['cash_flow_report_date'] = cash_flow.get('report_date')

                    # 同比增长率（接口提供）
                    revenue_yoy = latest.get('YSTZ')  # 营收同比增长
                    if revenue_yoy is not None:
                        reports['revenue_yoy'] = round(float(revenue_yoy), 2)

                    net_profit_yoy = latest.get('SJLTZ')  # 净利润同比增长
                    if net_profit_yoy is not None:
                        reports['net_profit_yoy'] = round(float(net_profit_yoy), 2)

                    # Provider performance reports are YTD totals, not single quarters.
                    from analysis.financial_periods import calculate_ytd_ttm
                    reports.update(calculate_ytd_ttm(records_sorted))

                    # ROE (加权平均)
                    roe = latest.get('WEIGHTAVG_ROE')
                    if roe is not None:
                        reports['roe'] = round(float(roe), 2)

                    # 毛利率
                    gross_margin = latest.get('XSMLL')  # 销售毛利率
                    if gross_margin is not None:
                        reports['gross_margin'] = round(float(gross_margin), 2)
                        # 以去年同一报告期作同比对照，避免把 Q2→Q3 的累计报表
                        # 变动误当成单季趋势。没有同报告期真实值就继续标缺失。
                        latest_period = str(latest.get('REPORTDATE') or '')[:10]
                        try:
                            latest_dt = datetime.strptime(latest_period, '%Y-%m-%d')
                        except ValueError:
                            latest_dt = None
                        if latest_dt is not None:
                            previous_same_period = next((row for row in records_sorted[1:]
                                if str(row.get('REPORTDATE') or '')[:10][5:] == latest_period[5:]
                                and str(row.get('REPORTDATE') or '')[:4] == str(latest_dt.year - 1)
                                and row.get('XSMLL') is not None), None)
                            if previous_same_period is not None:
                                reports['gross_margin_prev'] = round(float(previous_same_period['XSMLL']), 2)
                                reports['gross_margin_prev_report_date'] = str(
                                    previous_same_period.get('REPORTDATE') or '')[:10]
                                reports['gross_margin_prev_published_at'] = str(
                                    previous_same_period.get('NOTICE_DATE')
                                    or previous_same_period.get('NOTICE_DATE_NEW')
                                    or '')[:10]

                    # 资产负债率与同报告期经营现金流只读已核验的 key_indicators 快照。
                    if reports.get('debt_ratio') is None or reports.get('cash_flow') is None:
                        try:
                            from data_store.connection import readonly_conn
                            with readonly_conn() as conn:
                                if conn is not None:
                                    rep_day = str(reports.get('report_date') or '')[:10]
                                    from datetime import timezone
                                    from data_store.financial_report_pit_repo import read_financial_observations
                                    observations = read_financial_observations(
                                        conn, self.stock_code, "key_indicators",
                                        datetime.now(timezone.utc).isoformat(),
                                    )
                                    matching = [item for item in observations if
                                        item["report_date"] == rep_day
                                        and item["source"] == "eastmoney_f10_zyzb"]
                                    row = None
                                    if len(matching) == 1:
                                        item = matching[0]
                                        fields = {**item["payload"], "source_url": item["source_url"],
                                            "published_at": item["published_at"],
                                            "received_at": item["received_at"]}
                                        row = (rep_day, item["source"], item["received_at"], json.dumps(fields))
                                    if row and row[1]:
                                        import json as _json
                                        local_rep_day = self._normalize_data_as_of(row[0])
                                        published_at = None
                                        received_at = None
                                        created_at = self._normalize_data_as_of(row[2])
                                        items = _json.loads(row[3])
                                        if isinstance(items, dict):
                                            published_at = self._normalize_data_as_of(items.get('published_at'))
                                            received_at = self._normalize_data_as_of(items.get('received_at'))
                                            cash_flow_received_at = self._normalize_data_as_of(
                                                items.get('cash_flow_received_at')
                                            )
                                            cash_flow_report_day = self._normalize_data_as_of(
                                                items.get('cash_flow_report_date') or local_rep_day
                                            )
                                        else:
                                            cash_flow_report_day = None
                                            cash_flow_received_at = None
                                        source_url = str(items.get('source_url') or '') if isinstance(items, dict) else ''
                                        today = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
                                        local_snapshot_valid = bool(
                                            isinstance(items, dict)
                                            and local_rep_day and local_rep_day[:10] == rep_day
                                            and source_url.startswith(
                                                f'https://data.eastmoney.com/bbsj/{self.stock_code}.html'
                                            )
                                            and published_at and published_at[:10] >= rep_day
                                            and published_at[:10] <= today
                                            and received_at and received_at[:10] <= today
                                            and created_at and created_at[:10] <= today
                                        )
                                        if local_snapshot_valid:
                                            reports['local_key_indicators_provenance'] = {
                                                'source': row[1],
                                                'source_url': source_url,
                                                'report_date': rep_day,
                                                'published_at': published_at,
                                                'received_at': received_at,
                                                'created_at': created_at,
                                            }
                                        debt_ratio = self._optional_float(items.get('debt_ratio')) if local_snapshot_valid else None
                                        if (reports.get('debt_ratio') is None and debt_ratio is not None
                                                and 0 <= debt_ratio <= 100):
                                            reports['debt_ratio'] = round(debt_ratio, 2)
                                        if (
                                            local_snapshot_valid
                                            and reports.get('cash_flow') is None
                                            and self._optional_float(items.get('cash_flow')) is not None
                                            and str(items.get('cash_flow_source') or '').strip()
                                            and cash_flow_received_at
                                            and cash_flow_received_at[:10] <= today
                                            and self._cash_flow_pit_valid(items, items.get('received_at'))
                                            and cash_flow_report_day
                                            and cash_flow_report_day[:10] == rep_day
                                        ):
                                            reports['cash_flow'] = round(
                                                self._optional_float(items['cash_flow']), 2
                                            )
                                            reports['cash_flow_report_date'] = rep_day
                                            reports['cash_flow_source'] = str(items.get('cash_flow_source')).strip()
                                            reports['cash_flow_source_url'] = source_url
                                            reports['cash_flow_published_at'] = published_at
                                            reports['cash_flow_received_at'] = cash_flow_received_at
                        except Exception as exc:
                            logger.debug(
                                "Local key-indicator fallback skipped for %s: %s",
                                self.stock_code, _safe_exception_text(exc),
                            )
                    if reports.get('debt_ratio') is None and not self.minimal_api_mode:
                        try:
                            zyzb_resp = self._request_get(
                                'https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/ZYZBAjaxNew',
                                params={'type': '0', 'code': self._get_market_code()},
                                headers=self.headers,
                                timeout=6,
                            )
                            zyzb_rows = (zyzb_resp.json() or {}).get('data') or []
                            if isinstance(zyzb_rows, list) and zyzb_rows:
                                zcfzl = zyzb_rows[0].get('ZCFZL')
                                if zcfzl is not None:
                                    reports['debt_ratio'] = round(float(zcfzl), 2)
                        except Exception as exc:
                            logger.debug("Eastmoney ZYZB debt_ratio fetch skipped for %s: %s", self.stock_code, type(exc).__name__)

                    logger.info("Eastmoney report returned data for %s at %s", self.stock_code, reports.get('report_date'))
                    return reports

            logger.warning("Eastmoney report returned no records for %s", self.stock_code)
            return None

        except Exception as e:
            logger.warning("Financial report request failed for %s: %s", self.stock_code, _safe_exception_text(e))
            return None

    def _get_reports_from_api(self):
        """使用API获取财报数据作为备用方案"""
        try:
            # 东方财富业绩快报API
            url = "http://emweb.securities.eastmoney.com/PC_HSF10/BusinessAnalysis/PageAjax"
            params = {
                'code': self._get_market_code()
            }

            response = self._request_get(url, params=params, headers=self.headers, timeout=10)
            data = response.json()

            if data and isinstance(data, dict):
                # 提取最新一期数据
                reports = {
                    'report_date': data.get('date'),
                    'revenue': self._parse_financial_value(str(data.get('yysr') or '')),
                    'net_profit': self._parse_financial_value(str(data.get('jlr') or '')),
                    'revenue_yoy': self._parse_percentage(str(data.get('yysrtbzz') or '')),
                    'net_profit_yoy': self._parse_percentage(str(data.get('jlrtbzz') or '')),
                    'roe': self._parse_percentage(str(data.get('roe') or '')),
                    'gross_margin': self._parse_percentage(str(data.get('xsmll') or '')),
                    'net_margin': self._parse_percentage(str(data.get('xsjll') or '')),
                    'debt_ratio': self._parse_percentage(str(data.get('zcfzl') or '')),
                }
                return reports

        except Exception as e:
            logger.warning("Fallback financial report request failed for %s: %s", self.stock_code, _safe_exception_text(e))

        return None

    def _get_cash_flow_data(self):
        """获取现金流数据"""
        try:
            url = "http://datacenter-web.eastmoney.com/api/data/v1/get"
            params = {
                'reportName': 'RPT_DMSK_FN_CASHFLOW',  # 现金流量表
                'columns': 'REPORT_DATE,NETCASH_OPERATE',
                'filter': f'(SECURITY_CODE="{self.stock_code}")',
                'pageNumber': '1',
                'pageSize': '1',
                'sortColumns': 'REPORT_DATE',
                'sortTypes': '-1'
            }

            response = self._request_get(url, params=params, headers=self.headers, timeout=10)
            data = response.json()

            if data.get('success') and data.get('result'):
                records = data['result'].get('data', [])
                if records:
                    record = records[0]
                    cash_flow = record.get('NETCASH_OPERATE')
                    if cash_flow is not None:
                        report_date = record.get('REPORT_DATE')
                        return {
                            'value': round(float(cash_flow) / 100000000, 2),
                            'report_date': str(report_date)[:10] if report_date else None,
                        }

        except Exception as e:
            logger.warning("Operating cash flow request failed for %s: %s", self.stock_code, _safe_exception_text(e))

        return None

    def _parse_financial_value(self, value_str):
        """解析财务数值(转换为亿元)"""
        try:
            # 移除逗号和空格
            value_str = value_str.replace(',', '').replace(' ', '').strip()

            # 处理单位
            if '亿' in value_str:
                return round(float(re.sub(r'[^0-9.-]', '', value_str)), 2)
            elif '万' in value_str:
                return round(float(re.sub(r'[^0-9.-]', '', value_str)) / 10000, 2)
            elif value_str and value_str != 'N/A':
                # 假设原始单位是元,转换为亿元
                return round(float(value_str) / 100000000, 2)
            else:
                return None
        except (TypeError, ValueError, AttributeError, OverflowError):
            return None

    def _parse_percentage(self, value_str):
        """解析百分比值"""
        try:
            value_str = value_str.replace('%', '').replace(' ', '').strip()
            if value_str and value_str != 'N/A':
                return round(float(value_str), 2)
            else:
                return None
        except (TypeError, ValueError, AttributeError, OverflowError):
            return None

    def get_shareholder_info(self):
        """
        获取股东信息

        Returns:
            dict: 股东信息
        """
        try:
            # 东方财富股东数据API
            url = "http://emweb.securities.eastmoney.com/PC_HSF10/ShareholderResearch/PageSDGD"
            params = {
                'code': self.stock_code
            }

            response = self._request_get(url, params=params, headers=self.headers, timeout=10)
            data = response.json()

            if data.get('gdrs') and len(data['gdrs']) > 0:
                latest_shareholder = data['gdrs'][0]

                info = {
                    'end_date': latest_shareholder.get('END_DATE'),
                    'shareholder_count': latest_shareholder.get('HOLDER_NUM'),  # 股东数
                    'shareholder_change': latest_shareholder.get('HOLDER_NUM_CHANGE'),  # 股东数变化
                    'avg_shares_per_holder': latest_shareholder.get('AVG_HOLD_NUM'),  # 户均持股
                }

                # 转换股东数单位；如果接口只返回日期/空字段，不伪装成已取得股东数据。
                if isinstance(info['shareholder_count'], (int, float)):
                    info['shareholder_count'] = int(info['shareholder_count'])
                observed_numeric_value = False
                for key in ('shareholder_count', 'shareholder_change', 'avg_shares_per_holder'):
                    value = info.get(key)
                    try:
                        observed_numeric_value = value is not None and np.isfinite(float(value))
                    except (TypeError, ValueError, OverflowError):
                        observed_numeric_value = False
                    if observed_numeric_value:
                        break
                return info if observed_numeric_value else None

        except Exception as e:
            logger.warning("Shareholder request failed for %s: %s", self.stock_code, _safe_exception_text(e))

        return self._get_default_shareholder_info()

    def get_industry_comparison(self):
        """
        获取行业对比数据

        Returns:
            dict: 行业对比数据
        """
        try:
            cached = _INDUSTRY_COMPARISON_CACHE.get(self.stock_code)
            if cached and time.time() - cached['timestamp'] < _INDUSTRY_COMPARISON_CACHE_TTL:
                return cached['data']

            # 东方财富行业数据API - 使用ulist.np替代stock/get
            url = "http://push2.eastmoney.com/api/qt/ulist.np/get"
            market_id = '1' if self.stock_code.startswith('6') or self.stock_code.startswith('900') else '0'
            params = {
                'secids': f"{market_id}.{self.stock_code}",
                'fltt': '2',
                'fields': 'f100'  # f100: 所属行业
            }

            response = self._request_get(url, params=params, headers=self.headers, timeout=10)
            data = None
            if response.status_code == 200 and response.text and response.text.strip():
                try:
                    data = response.json()
                except Exception:
                    data = None
            if data is None:
                data = self._get_data_via_curl(url, params)

            if data and data.get('data') and data['data'].get('diff'):
                stock_data = data['data']['diff'][0]

                comparison = {
                    'industry': stock_data.get('f100') or stock_data.get('f102'),  # provider field
                    'industry_rank': None,  # not provided by this endpoint
                    'industry_pe': None,  # not provided by this endpoint
                    'industry_pb': None,  # not provided by this endpoint
                    'vs_industry_pe': None,  # not provided by this endpoint
                }
                
                if not isinstance(comparison.get('industry'), str) or not comparison['industry'].strip():
                    return None

                _INDUSTRY_COMPARISON_CACHE[self.stock_code] = {
                    'timestamp': time.time(),
                    'data': comparison
                }
                return comparison

        except Exception as e:
            logger.warning("Industry comparison request failed for %s: %s", self.stock_code, _safe_exception_text(e))

        return self._get_default_industry_comparison()

    def _augment_with_tushare(self, data: dict) -> dict:
        """本机 eastmoney/腾讯 取数失败时，用 Tushare 填补缺失的 PE/PB/市值/ROE/净利同比。

        只填补缺失项：不覆盖已取到的真值，也不动「亏损(x)」这类有效非数值。目的是让
        多空评审团·价值派 能在 ROE / 净利润同比上正常裁决（这两项原本仅来自被本机屏蔽的
        eastmoney datacenter）。Tushare 不可用时原样返回，绝不抛错。
        """
        if self.valuation_received_at_cutoff:
            # This path performs live requests and has no receipt-time archive.
            # A historical cutoff must not be satisfied by a value fetched now,
            # even if the provider reports the requested trade date.
            acquisition = data.setdefault('financial_indicator_acquisition', {
                'status': 'unavailable', 'attempts': [],
            })
            if isinstance(acquisition, dict):
                acquisition.setdefault('attempts', []).append({
                    'source': 'tushare_daily_basic',
                    'status': 'blocked_historical_receipt_archive_unavailable',
                    'requested_as_of': self.valuation_trade_date,
                    'received_at_cutoff': self.valuation_received_at_cutoff,
                })
            return data
        try:
            tushare_client = None  # Tushare removed
        except Exception:  # noqa: BLE001
            return data
        try:
            from data_store.source_rights_gate import check_source_rights
            rights = check_source_rights(
                'tushare_pro', 'fundamental', 'current_review',
                frequency='snapshot', development_use='fetch_and_cache',
            )
        except Exception as exc:  # noqa: BLE001 — gate errors fail closed
            logger.info("Tushare fundamental fallback blocked for %s: rights check failed (%s)",
                        self.stock_code, type(exc).__name__)
            return data
        if not rights.allowed:
            logger.info("Tushare fundamental fallback blocked for %s: %s",
                        self.stock_code, rights.reason_code)
            return data
        def _f(v):
            try:
                if v is None:
                    return None
                f = float(v)
                return f if f == f else None  # NaN → None
            except (TypeError, ValueError):
                return None

        def _missing(v):
            if v is None:
                return True
            if isinstance(v, str):
                return v.strip().lower() in {'n/a', '-', '', 'nan', 'none'}
            try:
                missing = pd.isna(v)
                return bool(missing) if isinstance(missing, (bool, np.bool_)) else False
            except (TypeError, ValueError):
                return False

        fi_value = data.get('financial_indicators')
        fr_value = data.get('financial_reports')
        fi = dict(fi_value) if isinstance(fi_value, dict) else {}
        fr = dict(fr_value) if isinstance(fr_value, dict) else {}
        code = tushare_client.to_ts_code(self.stock_code)

        # Fetch daily_basic through the shared adapter and pin it to the
        # provider snapshot date already used by this review. Never ask for
        # "latest" here: historical analysis must not see a future row.
        daily_basic_fields = (
            'pe', 'pb', 'ps_ratio', 'total_market_cap', 'circulation_market_cap',
            'turnover_rate', 'turnover_rate_f', 'total_shares',
            'circulating_shares', 'free_float_shares',
        )
        if any(_missing(fi.get(field)) for field in daily_basic_fields):
            target_day = self._normalize_data_as_of(
                fi.get('data_as_of') or fi.get('pe_data_as_of')
                or fi.get('turnover_rate_data_as_of')
            )
            try:
                from data_store.data_acquisition_adapter import acquire_dataset

                bundle = acquire_dataset(
                    "daily_basic",
                    {"ts_code": code, "trade_date": target_day},
                    strategy="first_usable",
                )
            except Exception as exc:  # noqa: BLE001
                bundle = {"status": "error", "records": [], "error": type(exc).__name__}
                logger.info("tushare daily_basic adapter failed %s: %s", code, exc)
            acquisition = data.setdefault("financial_indicator_acquisition", {
                "status": "unavailable", "attempts": [],
            })
            if isinstance(acquisition, dict):
                acquisition.setdefault("attempts", []).append({
                    "source": "tushare_daily_basic",
                    "status": bundle.get("status", "unknown"),
                    "requested_as_of": target_day,
                    "reason": bundle.get("error") or next((
                        provider.get("metadata", {}).get("reason")
                        for provider in bundle.get("providers", [])
                        if provider.get("metadata", {}).get("reason")
                    ), None),
                })
            rows = bundle.get("records") or []
            if rows:
                r = rows[0]
                db_as_of = self._normalize_data_as_of(r.get('trade_date'))
                returned_code = str(r.get('ts_code') or '').strip().upper()
                returned_source = str(r.get('source_id') or '').strip()
                returned_contract = str(r.get('source_contract_version') or '').strip()
                if (
                    returned_code != str(code).strip().upper()
                    or db_as_of != target_day
                    or returned_source != 'tushare_daily_basic'
                    or returned_contract != 'tushare-daily-basic-v1'
                ):
                    rows = []
                    if isinstance(acquisition, dict):
                        acquisition['status'] = 'error'
                        acquisition['attempts'][-1].update({
                            'status': 'error',
                            'reason': 'provider_row_identity_date_or_contract_mismatch',
                            'returned_as_of': db_as_of,
                            'returned_source': returned_source or None,
                            'returned_contract': returned_contract or None,
                        })
            if rows:
                r = rows[0]
                db_as_of = self._normalize_data_as_of(r.get('trade_date'))
                pe_ttm = _f(r.get('pe_ttm'))
                pe = pe_ttm if pe_ttm is not None else _f(r.get('pe'))
                pb = _f(r.get('pb'))
                ps = _f(r.get('ps_ttm'))
                if pe is not None and _missing(fi.get('pe')):
                    fi['pe'] = fi['pe_ratio'] = round(pe, 2)
                    fi['pe_value'] = pe
                    fi['pe_basis'] = 'ttm' if pe_ttm is not None else 'unknown'
                    fi['pe_ttm'] = pe_ttm
                    fi['pe_forward'] = None
                    fi['pe_data_source'] = 'tushare_daily_basic'
                    fi['pe_data_as_of'] = db_as_of
                if pb is not None and _missing(fi.get('pb')):
                    fi['pb'] = fi['pb_ratio'] = round(pb, 2)
                if ps is not None and _missing(fi.get('ps_ratio')):
                    fi['ps_ratio'] = round(ps, 2)
                tmv = _f(r.get('total_market_cap_cny'))
                cmv = _f(r.get('circulating_market_cap_cny'))
                if tmv is not None and _missing(fi.get('total_market_cap')):
                    fi['total_market_cap'] = round(tmv, 2)
                if cmv is not None and _missing(fi.get('circulation_market_cap')):
                    fi['circulation_market_cap'] = round(cmv, 2)
                for field, column in (
                    ('turnover_rate', 'turnover_rate_pct'),
                    ('turnover_rate_f', 'turnover_rate_free_pct'),
                ):
                    value = _f(r.get(column))
                    if value is not None and _missing(fi.get(field)):
                        fi[field] = value
                        fi[f'{field}_data_source'] = 'tushare_daily_basic'
                        fi[f'{field}_data_as_of'] = db_as_of
                for field, column in (
                    ('total_shares', 'total_shares'),
                    ('circulating_shares', 'circulating_shares'),
                    ('free_float_shares', 'free_float_shares'),
                ):
                    share_value = _f(r.get(column))
                    if share_value is not None and _missing(fi.get(field)):
                        fi[field] = share_value
                        fi[f'{field}_data_source'] = 'tushare_daily_basic'
                        fi[f'{field}_data_as_of'] = db_as_of
                if any(fi.get(field) is not None for field in
                       ('total_shares', 'circulating_shares', 'free_float_shares')):
                    fi['share_count_unit'] = 'shares'
                    share_sources = {
                        fi.get(f'{field}_data_source') or fi.get('share_data_source')
                        for field in ('total_shares', 'circulating_shares', 'free_float_shares')
                        if fi.get(field) is not None
                    }
                    share_dates = {
                        fi.get(f'{field}_data_as_of') or fi.get('share_data_as_of')
                        for field in ('total_shares', 'circulating_shares', 'free_float_shares')
                        if fi.get(field) is not None
                    }
                    if len(share_sources) == 1 and None not in share_sources:
                        fi['share_data_source'] = next(iter(share_sources))
                    elif len(share_sources) > 1:
                        fi['share_data_source'] = 'mixed'
                    if len(share_dates) == 1 and None not in share_dates:
                        fi['share_data_as_of'] = next(iter(share_dates))
                    elif len(share_dates) > 1 or None in share_dates:
                        fi['share_data_as_of'] = None
                if db_as_of and _missing(fi.get('data_as_of')):
                    fi['data_as_of'] = db_as_of
                fi.setdefault('data_source', 'tushare')
                if isinstance(acquisition, dict):
                    acquisition['status'] = 'available'

        # ROE / 净利同比 / 毛利率 / 负债率 ← fina_indicator（roe、各 margin、yoy 均为百分数）
        pro = None
        if pro is not None and (_missing(fi.get('roe')) or _missing(fr.get('roe')) or _missing(fr.get('net_profit_yoy'))):
            try:
                fin = pro.fina_indicator(ts_code=code, limit=1,
                                         fields="roe,netprofit_yoy,grossprofit_margin,netprofit_margin,debt_to_assets")
            except Exception as exc:  # noqa: BLE001
                fin = None
                logger.info("tushare fina_indicator augment failed %s: %s", code, exc)
            if fin is not None and not fin.empty:
                r = fin.iloc[0]
                roe = _f(r.get('roe'))
                if roe is not None:
                    if _missing(fi.get('roe')):
                        fi['roe'] = round(roe, 2)
                    if _missing(fr.get('roe')):
                        fr['roe'] = round(roe, 2)
                ny = _f(r.get('netprofit_yoy'))
                if ny is not None and _missing(fr.get('net_profit_yoy')):
                    fr['net_profit_yoy'] = round(ny, 2)
                gm = _f(r.get('grossprofit_margin'))
                if gm is not None:
                    if _missing(fi.get('gross_margin')):
                        fi['gross_margin'] = round(gm, 2)
                    if _missing(fr.get('gross_margin')):
                        fr['gross_margin'] = round(gm, 2)
                da = _f(r.get('debt_to_assets'))
                if da is not None and _missing(fr.get('debt_ratio')):
                    fr['debt_ratio'] = round(da, 2)
        data['financial_indicators'] = fi if self._has_valid_indicator_values(fi) else None
        # Keep an actually returned report period/source even when some metrics are absent.
        report_has_metadata = isinstance(fr, dict) and bool(fr.get('report_date') or fr.get('data_source'))
        data['financial_reports'] = fr if self._has_valid_report_values(fr) or report_has_metadata else None
        return data

    def get_comprehensive_data(self):
        """
        获取综合基本面数据 - 新增重试机制和数据验证

        Returns:
            dict: 综合基本面数据
        """
        if self.valuation_received_at_cutoff:
            # Never reuse the unversioned live cache or call live providers in replay.
            indicators = self.get_financial_indicators()
            reports = self.get_financial_reports()
            return {
                "stock_code": self.stock_code,
                "financial_indicators": indicators,
                "financial_reports": reports,
                "shareholder_info": None,
                "industry_comparison": None,
                "financial_indicator_acquisition": {
                    "status": "available" if indicators else "unavailable",
                    "attempts": list(self.last_financial_indicator_attempts),
                },
                "financial_report_status": "available" if reports else "missing_verified_pit_observation",
                "received_at_cutoff": self.valuation_received_at_cutoff,
            }
        cache_key = f"{self.stock_code}:{int(self.minimal_api_mode)}"
        cached = _COMPREHENSIVE_DATA_CACHE.get(cache_key)
        if cached and time.time() - cached['timestamp'] < _COMPREHENSIVE_DATA_CACHE_TTL:
            return cached['data']

        logger.info(f" 正在采集 {self.stock_code} 的基本面数据...")

        try:
            # 采集各维度数据（带重试机制）
            data = {
                'stock_code': self.stock_code,
                'update_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            }

            # 财务指标（已添加@exponential_backoff_with_jitter装饰器）
            try:
                indicators = self.get_financial_indicators()
                # 验证数据质量
                is_valid, error_msg = validate_data_quality(
                    indicators,
                    required_fields=['pe_ratio', 'pb_ratio'],
                    min_rows=0,  # 字典类型检查
                    data_type="财务指标"
                )
                if not is_valid:
                    logger.warning("Financial indicators unavailable for %s: %s", self.stock_code, error_msg)
                    indicators = None
                if not self._has_valid_indicator_values(indicators):
                    indicators = None
                data['financial_indicators'] = indicators
                data['financial_indicator_acquisition'] = {
                    'status': 'available' if indicators is not None else 'unavailable',
                    'attempts': list(self.last_financial_indicator_attempts),
                }
            except Exception as e:
                logger.warning("Financial indicators unavailable for %s: %s", self.stock_code, _safe_exception_text(e))
                data['financial_indicators'] = None
                data['financial_indicator_acquisition'] = {
                    'status': 'error', 'attempts': list(self.last_financial_indicator_attempts),
                    'error_type': type(e).__name__, 'reason': _safe_exception_text(e),
                }

            # 财务报告
            try:
                reports = self.get_financial_reports()
                data['financial_reports'] = reports
            except Exception as e:
                logger.warning(f"财务报告采集失败: {e}")
                data['financial_reports'] = None

            if self.minimal_api_mode:
                data['shareholder_info'] = None
                data['industry_comparison'] = None
            else:
                try:
                    shareholder = self.get_shareholder_info()
                    data['shareholder_info'] = shareholder
                except Exception as e:
                    logger.warning(f"股东信息采集失败: {e}")
                    data['shareholder_info'] = None

                try:
                    industry = self.get_industry_comparison()
                    data['industry_comparison'] = industry
                except Exception as e:
                    logger.warning(f"行业对比采集失败: {e}")
                    data['industry_comparison'] = None

            # Tushare 兜底填补：本机 eastmoney/腾讯 常失败，确保 价值派 拿到 ROE/净利同比。
            try:
                data = self._augment_with_tushare(data)
            except Exception as e:  # noqa: BLE001
                logger.info(f"Tushare 基本面兜底跳过: {e}")

            logger.info("Fundamental collection completed for %s", self.stock_code)
            cacheable = (
                self._has_valid_indicator_values(data.get('financial_indicators'))
                or self._has_valid_report_values(data.get('financial_reports'))
                or bool(data.get('shareholder_info'))
                or bool(data.get('industry_comparison'))
            )
            if cacheable:
                _COMPREHENSIVE_DATA_CACHE[cache_key] = {
                    'timestamp': time.time(),
                    'data': data
                }
            else:
                _COMPREHENSIVE_DATA_CACHE.pop(cache_key, None)
            return data

        except Exception as e:
            logger.exception("Fundamental collection failed for %s: %s", self.stock_code, _safe_exception_text(e))
            raise

    def _get_default_indicators(self):
        """Compatibility sentinel: no provider data means unavailable, not defaults."""
        return None
    def _get_default_reports(self):
        """Compatibility sentinel: no provider report means unavailable."""
        return None
    def _get_default_shareholder_info(self):
        """Compatibility sentinel: no provider shareholder data means unavailable."""
        return None
    def _get_default_industry_comparison(self):
        """Compatibility sentinel: no provider industry data means unavailable."""
        return None

if __name__ == "__main__":
    # 测试代码
    collector = FundamentalDataCollector("688343")
    data = collector.get_comprehensive_data()

    print("\n" + "=" * 60)
    print("基本面数据采集结果:")
    print("=" * 60)

    import json

    print(json.dumps(data, indent=2, ensure_ascii=False))
