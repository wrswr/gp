"""Stock K-line data loading for WebUI routes."""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.datetime.now(_CN_TZ)

import math
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

from analysis.limit_up_patterns import bars_from_records, detect_kline_patterns
from analysis.operation_models import analyze_operations
from data_store.efinance_fallback import fetch_efinance_ohlcv
from data_store import kline_cache_repo
from webui.services.analysis_jobs import normalize_stock_codes, safe_int
from webui.services.http_client import request_json


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value in (None, '', '—', 'N/A'):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


class StockKlineService:
    # Sina日K短缓存：日K盘中只靠报价叠加更新当根bar，60s内重复请求(点开弹窗、
    # 30s盘中自刷、列表多处入口)复用同一份记录，避免每次都同步占住后端worker打Sina(超时8s)。
    SINA_CACHE_TTL = 60.0
    # A warm cache only fetches an overlapping tail. If the process was down
    # long enough to risk missing a session, fetch the requested window again.
    SINA_DAILY_BACKFILL_SECONDS = 14 * 24 * 60 * 60
    SINA_INTRADAY_BACKFILL_SECONDS = 2 * 24 * 60 * 60
    SINA_DAILY_OVERLAP = 24
    SINA_INTRADAY_OVERLAP = 100
    EFINANCE_CACHE_TTL = 60.0

    @staticmethod
    def _received_at(fetched_at: float | None = None) -> str | None:
        """Return the recorded fetch time; never infer it from the bar timestamp."""
        if fetched_at is None:
            return None
        try:
            return datetime.datetime.fromtimestamp(
                float(fetched_at), datetime.timezone.utc
            ).isoformat(timespec="seconds")
        except (TypeError, ValueError, OSError, OverflowError):
            return None

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        # 实时报价源（如 WatchlistService.quotes）。日K是隔日/盘中按天一根的快照，
        # 叠加当日最新价后，盘中那根bar与「实时价」徽章可跟随最新成交价。
        self._quote_provider: Optional[Callable[[list], dict]] = None
        self._sina_cache_locks: dict[tuple[str, str], threading.Lock] = {}
        self._sina_cache_locks_guard = threading.Lock()
        self._last_cache_prune = 0.0

    def set_quote_provider(self, provider: Optional[Callable[[list], dict]]) -> None:
        """注入/更换实时报价源（如 WatchlistService.quotes）。与自选行情共用同一行情口径。"""
        self._quote_provider = provider

    @staticmethod
    def sina_symbol_for_code(stock_code: str) -> str:
        code = str(stock_code or '').strip().zfill(6)
        if code.startswith(('43', '83', '87', '92')):
            return f'bj{code}'
        if code.startswith(('6', '9')):
            return f'sh{code}'
        return f'sz{code}'

    @staticmethod
    def period_to_sina_scale(period: str) -> str:
        period_map = {
            '5m': '5',
            '5': '5',
            '15m': '15',
            '15': '15',
            '30m': '30',
            '30': '30',
            '60m': '60',
            '1h': '60',
            'daily': '240',
            '1d': '240',
            'day': '240',
        }
        return period_map.get(str(period or 'daily'), '240')

    def local_kline_candidates(self, stock_code: str, period: str) -> list[Path]:
        if not self.data_dir.exists():
            return []
        prefixes = []
        if str(period) in ('5m', '5'):
            prefixes.extend(['5m', '5min'])
        prefixes.extend(['1d', 'daily', 'day'])
        patterns = [f'{prefix}_{stock_code}.*' for prefix in prefixes]
        candidates = []
        for pattern in patterns:
            candidates.extend(self.data_dir.glob(pattern))
        return [path for path in candidates if path.suffix.lower() in ('.csv', '.feather')]

    @staticmethod
    def frame_to_kline_records(df: Any, limit: int, *, preserve_time: bool = False) -> list[dict[str, Any]]:
        import pandas as pd

        if df is None or df.empty:
            return []

        work = df.copy()
        timestamp_col = next(
            (col for col in ['timestamps', 'timestamp', 'date', 'datetime', 'time'] if col in work.columns),
            None,
        )
        if timestamp_col:
            work[timestamp_col] = pd.to_datetime(work[timestamp_col], errors='coerce')
            work = work.dropna(subset=[timestamp_col])
            work = work.sort_values(timestamp_col)
        else:
            work['_timestamp'] = pd.RangeIndex(start=1, stop=len(work) + 1)
            timestamp_col = '_timestamp'

        for col in ['open', 'high', 'low', 'close', 'volume', 'amount']:
            if col in work.columns:
                work[col] = pd.to_numeric(work[col], errors='coerce')
        work = work.dropna(subset=[col for col in ['open', 'high', 'low', 'close'] if col in work.columns])

        records = []
        for _, row in work.tail(limit).iterrows():
            timestamp = row[timestamp_col]
            if isinstance(timestamp, pd.Timestamp):
                date_text = timestamp.strftime('%Y-%m-%d %H:%M:%S' if preserve_time else '%Y-%m-%d')
            else:
                date_text = str(timestamp)
            open_price = float(row['open'])
            close_price = float(row['close'])
            pct_chg = ((close_price - open_price) / open_price * 100) if open_price else 0.0
            records.append({
                'date': date_text,
                'open': open_price,
                'close': close_price,
                'high': float(row['high']),
                'low': float(row['low']),
                'volume': float(row['volume']) if 'volume' in row and pd.notna(row.get('volume')) else 0.0,
                'amount': float(row['amount']) if 'amount' in row and pd.notna(row.get('amount')) else 0.0,
                'pct_chg': round(pct_chg, 2),
            })
        return records

    def load_local_kline(self, stock_code: str, period: str, limit: int) -> tuple[list[dict[str, Any]], str | None]:
        import pandas as pd

        for path in self.local_kline_candidates(stock_code, period):
            try:
                if path.suffix.lower() == '.csv':
                    df = pd.read_csv(path)
                else:
                    df = pd.read_feather(path)
                records = self.frame_to_kline_records(df, limit, preserve_time=str(period).lower() in ('5m', '5'))
                if records:
                    return records, path.name
            except Exception as exc:
                print(f"Failed to load local kline {path}: {exc}")
        return [], None

    @staticmethod
    def parse_sina_klines(klines: list[Any]) -> list[dict[str, Any]]:
        records = []
        prev_close = None
        for item in klines or []:
            if not isinstance(item, dict):
                continue
            open_price = _safe_float(item.get('open'))
            close_price = _safe_float(item.get('close'))
            if open_price <= 0 or close_price <= 0:
                continue
            high_price = _safe_float(item.get('high'), max(open_price, close_price))
            low_price = _safe_float(item.get('low'), min(open_price, close_price))
            pct_chg = 0.0
            if prev_close and prev_close > 0:
                pct_chg = (close_price / prev_close - 1) * 100
            records.append({
                'date': str(item.get('day') or item.get('date') or ''),
                'open': open_price,
                'close': close_price,
                'high': high_price,
                'low': low_price,
                'volume': _safe_float(item.get('volume')),
                'amount': _safe_float(item.get('amount')),
                'pct_chg': round(pct_chg, 2),
            })
            prev_close = close_price
        return records

    def fetch_sina_kline(self, stock_code: str, period: str, limit: int) -> tuple[list[dict[str, Any]], str]:
        params = {
            'symbol': self.sina_symbol_for_code(stock_code),
            'scale': self.period_to_sina_scale(period),
            'ma': 'no',
            'datalen': str(limit),
        }
        url = (
            'http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
            'CN_MarketData.getKLineData?' + urllib.parse.urlencode(params)
        )
        payload = request_json(
            url,
            headers={
                'User-Agent': (
                    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36'
                ),
                'Accept': 'application/json,text/plain,*/*',
                'Referer': 'https://finance.sina.com.cn/',
            },
            timeout=8,
        )
        records = self.parse_sina_klines(payload if isinstance(payload, list) else [])
        return records, ''

    def _fetch_sina_kline_cached(
        self, stock_code: str, period: str, limit: int, *, force_refresh: bool = False
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Read a durable provider cache and incrementally refresh its tail.

        A new/incomplete cache fetches the full requested window. A warm cache
        fetches an overlap to catch revisions to the current bars, merges by
        timestamp, and retains enough history for the largest chart request.
        Provider failures return the last known bars with explicit stale
        metadata; stale records are never stamped as freshly fetched.
        """
        code = str(stock_code).zfill(6)
        interval = self.period_to_sina_scale(period)
        key = (code, interval)
        with self._sina_cache_locks_guard:
            key_lock = self._sina_cache_locks.setdefault(key, threading.Lock())

        with key_lock:
            now = time.time()
            if now - self._last_cache_prune >= 24 * 60 * 60:
                try:
                    kline_cache_repo.prune_older_than()
                    self._last_cache_prune = now
                except Exception as exc:  # noqa: BLE001 — pruning is best effort
                    print(f"K-line cache cleanup failed: {exc}")
            try:
                cached, fetched_at = kline_cache_repo.get(code, interval)
            except Exception as exc:  # a broken cache must not take down live data
                print(f"K-line cache read failed for {code}/{interval}: {exc}")
                cached, fetched_at = None, None
            cached_records = [dict(row) for row in (cached or {}).get("records", [])]
            age = max(0.0, now - fetched_at) if fetched_at else None
            if not force_refresh and cached_records and age is not None and age < self.SINA_CACHE_TTL:
                return cached_records[-limit:], {
                    "cache_status": "hit",
                    "cache_age_seconds": int(age),
                    "cache_source": "sina",
                    "data_received_at": self._received_at(fetched_at),
                    "data_stale": False,
                }

            is_daily = interval == "240"
            backfill_window = (
                self.SINA_DAILY_BACKFILL_SECONDS if is_daily
                else self.SINA_INTRADAY_BACKFILL_SECONDS
            )
            has_requested_history = len(cached_records) >= limit
            can_increment = (
                cached_records
                and has_requested_history
                and age is not None
                and age <= backfill_window
            )
            fetch_limit = (
                self.SINA_DAILY_OVERLAP if is_daily else self.SINA_INTRADAY_OVERLAP
            ) if can_increment else limit
            try:
                fresh_records, _name = self.fetch_sina_kline(code, period, fetch_limit)
            except Exception:
                fresh_records = []

            if fresh_records:
                merged = {str(row.get("date") or ""): dict(row) for row in cached_records if row.get("date")}
                for row in fresh_records:
                    timestamp = str(row.get("date") or "")
                    if timestamp:
                        merged[timestamp] = dict(row)
                merged_records = [merged[timestamp] for timestamp in sorted(merged)]
                # Keep enough rows for larger requests, with a ceiling to
                # bound SQLite payload growth per stock and interval.
                retained = merged_records[-max(1000, limit):]
                payload = {
                    "schema_version": 1,
                    "source": "sina",
                    "interval": interval,
                    "records": retained,
                }
                try:
                    kline_cache_repo.set_(code, interval, payload)
                except Exception as exc:  # cache failure must not break a live response
                    print(f"K-line cache write failed for {code}/{interval}: {exc}")
                return [dict(row) for row in retained[-limit:]], {
                    "cache_status": "incremental" if can_increment else "seeded",
                    "cache_age_seconds": 0,
                    "cache_source": "sina",
                    "data_received_at": self._received_at(now),
                    "data_stale": False,
                }

            if cached_records:
                return cached_records[-limit:], {
                    "cache_status": "stale_fallback",
                    "cache_age_seconds": int(age) if age is not None else None,
                    "cache_source": "sina",
                    "data_received_at": self._received_at(fetched_at),
                    "data_stale": True,
                }
            return [], {
                "cache_status": "miss",
                "cache_age_seconds": None,
                "cache_source": "sina",
                "data_received_at": None,
                "data_stale": True,
            }

    @staticmethod
    def period_to_efinance_klt(period: str) -> int | None:
        """Map the chart's supported intervals to efinance K-line intervals."""
        period_map = {
            '1m': 1,
            '1': 1,
            '5m': 5,
            '5': 5,
            '15m': 15,
            '15': 15,
            '30m': 30,
            '30': 30,
            '60m': 60,
            '1h': 60,
            'daily': 101,
            '1d': 101,
            'day': 101,
        }
        return period_map.get(str(period or 'daily').lower())

    def fetch_efinance_kline(self, stock_code: str, period: str, limit: int) -> list[dict[str, Any]]:
        """Use efinance only after Sina misses; retain the chart's source label."""
        klt = self.period_to_efinance_klt(period)
        if klt is None:
            return []
        # Fetch enough calendar days for the requested bars without asking the
        # library for the entire listing history on every fallback.
        days_by_interval = {1: 10, 5: 30, 15: 60, 30: 120, 60: 240, 101: 1460}
        end_date = _cn_now().date()
        start_date = end_date - datetime.timedelta(days=days_by_interval[klt])
        frame = fetch_efinance_ohlcv(
            stock_code,
            start_date.strftime('%Y%m%d'),
            end_date.strftime('%Y%m%d'),
            klt=klt,
        )
        records = self.frame_to_kline_records(frame, limit, preserve_time=klt != 101)
        if klt != 101 and records:
            import pandas as pd

            timestamps = pd.to_datetime(frame['timestamps'], errors='coerce').dropna().tail(len(records))
            for record, timestamp in zip(records, timestamps):
                record['date'] = timestamp.strftime('%Y-%m-%d %H:%M:%S')
        previous_close = None
        for record in records:
            close_price = _safe_float(record.get('close'))
            record['pct_chg'] = round((close_price / previous_close - 1) * 100, 2) if previous_close else 0.0
            previous_close = close_price
        return records

    def _fetch_efinance_kline_cached(
        self, stock_code: str, period: str, limit: int, *, force_refresh: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Persist efinance fallback separately so a later outage can reuse it.

        This remains a distinct source cache: efinance currently reads the
        Eastmoney endpoint and must not be treated as independent confirmation
        or merged into Sina's possibly different price basis.
        """
        code = str(stock_code).zfill(6)
        interval = self.period_to_sina_scale(period)
        try:
            cached, fetched_at = kline_cache_repo.get(code, interval, source="efinance")
        except Exception as exc:  # cache failures do not prevent an online fallback
            print(f"K-line efinance cache read failed for {code}/{interval}: {exc}")
            cached, fetched_at = None, None
        cached_records = [dict(row) for row in (cached or {}).get("records", [])]
        age = max(0.0, time.time() - fetched_at) if fetched_at else None
        if not force_refresh and cached_records and age is not None and age < self.EFINANCE_CACHE_TTL:
            return cached_records[-limit:], {
                "cache_status": "hit", "cache_age_seconds": int(age),
                "cache_source": "efinance", "data_received_at": self._received_at(fetched_at),
                "data_stale": False,
            }

        try:
            fresh_records = self.fetch_efinance_kline(code, period, limit)
        except Exception:
            fresh_records = []
        if fresh_records:
            merged = {str(row.get("date") or ""): dict(row)
                      for row in cached_records if row.get("date")}
            for row in fresh_records:
                timestamp = str(row.get("date") or "")
                if timestamp:
                    merged[timestamp] = dict(row)
            merged_records = [merged[key] for key in sorted(merged)]
            retained = merged_records[-max(1000, limit):]
            received_at = time.time()
            payload = {"schema_version": 1, "source": "efinance",
                       "interval": interval, "records": retained}
            try:
                kline_cache_repo.set_(code, interval, payload, source="efinance")
            except Exception as exc:  # persistence degradation remains visible
                print(f"K-line efinance cache write failed for {code}/{interval}: {exc}")
            return retained[-limit:], {
                "cache_status": "seeded" if not cached_records else "incremental",
                "cache_age_seconds": 0, "cache_source": "efinance",
                "data_received_at": self._received_at(received_at), "data_stale": False,
            }
        if cached_records:
            return cached_records[-limit:], {
                "cache_status": "stale_fallback",
                "cache_age_seconds": int(age) if age is not None else None,
                "cache_source": "efinance", "data_received_at": self._received_at(fetched_at),
                "data_stale": True,
            }
        return [], {"cache_status": "miss", "cache_age_seconds": None,
                    "cache_source": "efinance", "data_received_at": None,
                    "data_stale": True}

    @staticmethod
    def _apply_quote_to_records(records: list[dict[str, Any]], quote: Any, today: str) -> bool:
        """把实时报价就地叠加到「当日」那根日K上(close/high/low/pct_chg)。

        仅当最后一根的日期 == today 才改写——盘前/隔日(当日bar尚未生成)时不伪造，
        避免凭空造出一根没有真实 OHLC 的当日K。返回是否发生了改写。
        """
        if not records or not isinstance(quote, dict):
            return False
        price = _safe_float(quote.get('price'))
        if isinstance(quote.get('price'), bool) or not math.isfinite(price) or price <= 0:  # 0 价 = 停牌/无效，按未取到处理
            return False
        last = records[-1]
        if str(last.get('date') or '') != str(today):
            return False
        last['close'] = price
        last['high'] = max(_safe_float(last.get('high'), price), price)
        low_val = _safe_float(last.get('low'), price)
        last['low'] = min(low_val if low_val > 0 else price, price)
        change_pct = quote.get('change_pct')
        if change_pct is not None:  # 报价的涨跌幅是对昨收，正是日K当日涨跌口径
            last['pct_chg'] = round(_safe_float(change_pct), 2)
        return True

    def _overlay_realtime(self, records: list[dict[str, Any]], code: str) -> Optional[dict[str, Any]]:
        """取实时报价并叠加到当日bar；返回报价块(供前端徽章)或 None。

        报价源缺失/异常/无效价时静默降级，绝不阻断K线本身。
        """
        provider = self._quote_provider
        if not provider or not records:
            return None
        try:
            quote_map = provider([code]) or {}
        except Exception:  # noqa: BLE001 — 行情源不可用时降级，不应阻断K线
            return None
        quote = quote_map.get(str(code).strip()) if isinstance(quote_map, dict) else None
        if not isinstance(quote, dict):
            return None
        price = _safe_float(quote.get('price'))
        if isinstance(quote.get('price'), bool) or not math.isfinite(price) or price <= 0:
            return None
        today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()
        quote_date = str(quote.get('quote_date') or quote.get('date') or '').strip()
        applied = (not quote_date or quote_date == today) and self._apply_quote_to_records(records, quote, today)
        received_at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
        return {
            'name': str(quote.get('name') or '').strip(),
            'price': price,
            'change_pct': round(_safe_float(quote.get('change_pct')), 2),
            'change_amount': _safe_float(quote.get('change_amount')),
            'source': str(quote.get('source') or '').strip() or None,
            'quote_date': str(quote.get('quote_date') or quote.get('date') or '').strip() or None,
            # This is our receipt clock, not a provider timestamp or proof of a closing price.
            'received_at': received_at,
            'updated_at': received_at,  # Backward-compatible alias.
            'market_session_status': 'unverified',
            'post_close_verified': False,
            'forecast_input_allowed': False,
            'applied': applied,
        }

    def _pattern_payload(self, records: list[dict[str, Any]], code: str, name: str = "") -> list[dict[str, Any]]:
        try:
            bars = bars_from_records(records)
            matches = detect_kline_patterns(bars, code=code, name=name)
        except Exception:  # noqa: BLE001
            return []
        return [{
            "pattern": match.get("pattern"),
            "name": match.get("name"),
            "date": match.get("trigger_date"),
            "anchor_date": match.get("anchor_date"),
            "mark_dates": match.get("mark_dates") or [],
            "strength": match.get("strength"),
            "tone": match.get("tone"),
            "rationale": match.get("rationale"),
            "days_ago": match.get("days_ago"),
            "direction": match.get("direction"),
        } for match in matches[:12]]

    def get_payload(
        self,
        stock_code: str,
        period: str = 'daily',
        limit: int | str = 120,
        *, force_refresh: bool = False, purpose: str | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        codes = normalize_stock_codes([stock_code])
        if not codes:
            return None, 'Invalid stock code'
        code = codes[0]
        normalized_limit = safe_int(limit, 120, minimum=30, maximum=500) or 120
        normalized_period = str(period or 'daily')

        sina_records: list[dict[str, Any]] = []
        sina_cache_meta: dict[str, Any] = {}
        sina_error: str | None = None
        try:
            sina_records, sina_cache_meta = self._fetch_sina_kline_cached(
                code, normalized_period, normalized_limit,
                **({"force_refresh": True} if force_refresh else {})
            )
        except Exception as exc:
            sina_error = str(exc)

        if sina_records and not sina_cache_meta.get('data_stale'):
            provider_last_bar = dict(sina_records[-1])
            quote_block = self._overlay_realtime(sina_records, code)
            name = (quote_block or {}).get('name') or ''
            return {
                'code': code,
                'name': name,
                'period': normalized_period,
                'source': 'sina',
                **sina_cache_meta,
                'price_adjustment': None,
                'price_adjustment_evidence': 'sina_provider_adjustment_unknown',
                'bar_timestamp_convention': 'end' if normalized_period in {'5m', '5'} else 'unknown',
                'available': True,
                'records': sina_records,
                'provider_last_bar': provider_last_bar,
                'patterns': self._pattern_payload(sina_records, code, name),
                'operation': analyze_operations(sina_records, period=normalized_period),
                'quote': quote_block,
                'quoted': bool(quote_block),
                'quote_updated_at': quote_block['updated_at'] if quote_block else None,
            }, None

        efinance_records: list[dict[str, Any]] = []
        efinance_cache_meta: dict[str, Any] = {}
        try:
            efinance_records, efinance_cache_meta = self._fetch_efinance_kline_cached(
                code, normalized_period, normalized_limit,
                **({"force_refresh": True} if force_refresh else {})
            )
        except Exception as exc:  # noqa: BLE001 — a backup source must never break the route
            print(f"efinance K-line fallback failed for {code}: {exc}")

        if efinance_records:
            provider_last_bar = dict(efinance_records[-1])
            quote_block = self._overlay_realtime(efinance_records, code)
            name = (quote_block or {}).get('name') or ''
            return {
                'code': code,
                'name': name,
                'period': normalized_period,
                'source': 'efinance',
                **efinance_cache_meta,
                'price_adjustment': 'qfq',
                'price_adjustment_evidence': 'efinance_provider_contract_qfq',
                'bar_timestamp_convention': 'end' if normalized_period in {'5m', '5'} else 'unknown',
                'available': True,
                'records': efinance_records,
                'provider_last_bar': provider_last_bar,
                'patterns': self._pattern_payload(efinance_records, code, name),
                'operation': analyze_operations(efinance_records, period=normalized_period),
                'quote': quote_block,
                'quoted': bool(quote_block),
                'quote_updated_at': quote_block['updated_at'] if quote_block else None,
            }, None

        if sina_records:
            quote_block = self._overlay_realtime(sina_records, code)
            name = (quote_block or {}).get('name') or ''
            return {
                'code': code,
                'name': name,
                'period': normalized_period,
                'source': 'sina:stale-cache',
                **sina_cache_meta,
                'price_adjustment': None,
                'price_adjustment_evidence': 'sina_provider_adjustment_unknown_stale_cache',
                'bar_timestamp_convention': 'end' if normalized_period in {'5m', '5'} else 'unknown',
                'available': True,
                'records': sina_records,
                'patterns': self._pattern_payload(sina_records, code, name),
                'operation': analyze_operations(sina_records, period=normalized_period),
                'quote': quote_block,
                'quoted': bool(quote_block),
                'quote_updated_at': quote_block['updated_at'] if quote_block else None,
                'message': '在线行情暂不可用，当前展示缓存行情；请留意数据更新时间。',
            }, None

        local_records, local_source = self.load_local_kline(code, normalized_period, normalized_limit)
        if local_records:
            quote_block = self._overlay_realtime(local_records, code)
            name = (quote_block or {}).get('name') or ''
            return {
                'code': code,
                'name': name,
                'period': normalized_period,
                'source': f'local:{local_source}',
                'cache_status': 'local_fallback',
                'cache_source': 'local',
                'price_adjustment': None,
                'price_adjustment_evidence': 'legacy_local_adjustment_unknown',
                'data_received_at': None,
                'provenance_status': 'legacy_unknown',
                'data_stale': True,
                'available': True,
                'records': local_records,
                'patterns': self._pattern_payload(local_records, code, name),
                'operation': analyze_operations(local_records, period=normalized_period),
                'quote': quote_block,
                'quoted': bool(quote_block),
                'quote_updated_at': quote_block['updated_at'] if quote_block else None,
                'message': 'Sina / efinance 在线行情暂不可用，已使用本地缓存数据（可能不是最新）。',
            }, None

        if sina_error:
            return {
                'code': code,
                'name': '',
                'period': normalized_period,
                'source': 'sina+efinance',
                'price_adjustment': None,
                'price_adjustment_evidence': 'provider_adjustment_unknown',
                'available': False,
                'records': [],
                'message': '暂无K线数据：Sina 与 efinance 均未取得数据，本地也没有该股票缓存。',
                'detail': sina_error,
            }, None

        return {
            'code': code,
            'name': '',
            'period': normalized_period,
            'source': 'sina+efinance',
            'price_adjustment': None,
            'price_adjustment_evidence': 'provider_adjustment_unknown',
            'available': False,
            'records': [],
            'message': '暂无K线数据：Sina 与 efinance 均未返回记录，本地也没有该股票缓存。',
        }, None
