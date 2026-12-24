"""Verified range and timing contracts for minute forecast capture."""

from __future__ import annotations

import datetime
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from analysis.limit_up_patterns import bars_from_records, detect_kline_patterns
from analysis.operation_models import analyze_operations
from data_store.efinance_fallback import fetch_efinance_ohlcv
from data_store import kline_cache_repo
from data_store.market_data_service import read_scheduled_daily_history
from data_store.kline_range_contract import (
    RangeProviderCapability, TrustedBarTimeline, merge_records_by_timestamp,
    missing_key_runs, normalize_bar_key, source_is_allowed, target_key_runs,
    validate_purpose,
)
from data_store.ohlcv_range_contract import RangeRequest, assess_range
from webui.services.analysis_jobs import normalize_stock_codes, safe_int
from webui.services.http_client import request_json


_TZ = ZoneInfo("Asia/Shanghai")


def _expected_latest_eod_session(now: datetime.datetime) -> str | None:
    """Return the latest session whose scheduled close snapshot can exist.

    Before the collector's 16:30 close-after run, today's open-calendar row is
    not yet a completed EOD input; use the prior calendar day and let the
    official calendar find its most recent open session.
    """
    from data_store.official_calendar import calendar_rows

    today = now.astimezone(_TZ).date()
    minute_of_day = now.astimezone(_TZ).hour * 60 + now.astimezone(_TZ).minute
    end_day = today if minute_of_day >= (16 * 60 + 30) else today - datetime.timedelta(days=1)
    start_day = end_day - datetime.timedelta(days=21)
    sessions, _ = calendar_rows(start_day.isoformat(), end_day.isoformat())
    return next((
        datetime.datetime.strptime(day, "%Y%m%d").date().isoformat()
        for day, is_open in reversed(sessions) if is_open
    ), None)


def _received_at(epoch: float | None = None) -> str:
    moment = datetime.datetime.fromtimestamp(epoch, _TZ) if epoch is not None else datetime.datetime.now(_TZ)
    return moment.isoformat(timespec="seconds")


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
    EFINANCE_CACHE_TTL = 60.0
    # A warm cache only fetches an overlapping tail. If the process was down
    # long enough to risk missing a session, fetch the requested window again.
    SINA_DAILY_BACKFILL_SECONDS = 14 * 24 * 60 * 60
    SINA_INTRADAY_BACKFILL_SECONDS = 2 * 24 * 60 * 60
    SINA_DAILY_OVERLAP = 24
    SINA_INTRADAY_OVERLAP = 100

    def __init__(
        self,
        data_dir: Path,
        *,
        source_policy: Optional[Callable[[dict[str, str]], bool]] = None,
        bar_timeline_provider: Optional[Callable[[str, str, int], TrustedBarTimeline | None]] = None,
        range_fetcher: Optional[Callable[..., list[dict[str, Any]]]] = None,
        range_provider_capability: Optional[RangeProviderCapability] = None,
    ):
        self.data_dir = Path(data_dir)
        # W0 is the hard default admission gate. An injected app/test policy may
        # narrow access further, but cannot override a W0 denial.
        self._source_policy = source_policy
        # Exact gap filling remains disabled unless the caller supplies both a
        # trusted completed-bar timeline and an explicit range-provider contract.
        self._bar_timeline_provider = bar_timeline_provider
        self._range_fetcher = range_fetcher
        self._range_provider_capability = range_provider_capability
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

        for col in ['open', 'high', 'low', 'close', 'volume', 'amount', 'pct_chg']:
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
            if 'pct_chg' in row and pd.notna(row.get('pct_chg')):
                pct_chg = float(row['pct_chg'])
            elif preserve_time:
                # Keep the legacy intraday candle body change for 5-minute
                # bars.  For a daily bar, open-to-close is not daily change;
                # without a provider pct_chg/previous-close basis leave null.
                pct_chg = ((close_price - open_price) / open_price * 100) if open_price else None
            else:
                pct_chg = None
            records.append({
                'date': date_text,
                'open': open_price,
                'close': close_price,
                'high': float(row['high']),
                'low': float(row['low']),
                'volume': float(row['volume']) if 'volume' in row and pd.notna(row.get('volume')) else None,
                'amount': float(row['amount']) if 'amount' in row and pd.notna(row.get('amount')) else None,
                'pct_chg': round(pct_chg, 2) if pct_chg is not None else None,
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
            timestamp_field = next((key for key in ('day', 'date') if item.get(key)), None)
            timestamp_raw = str(item.get(timestamp_field) or '') if timestamp_field else ''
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
                'date': timestamp_raw,
                '_provider_timestamp_field': timestamp_field,
                '_provider_timestamp_raw': timestamp_raw,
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

    @staticmethod
    def _kline_frequency(period: str) -> str:
        normalized = str(period or "daily").lower()
        if normalized in {"5m", "5"}:
            return "5m"
        if normalized in {"15m", "15"}:
            return "15m"
        if normalized in {"30m", "30"}:
            return "30m"
        if normalized in {"60m", "1h", "60"}:
            return "60m"
        return "1d"

    @staticmethod
    def _fetch_error_category(exc: BaseException) -> str:
        """Classify provider errors without storing potentially sensitive text."""
        status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        try:
            status = int(status)
        except (TypeError, ValueError):
            status = None
        name = type(exc).__name__.lower()
        message = str(exc).lower()
        if status == 429 or "rate limit" in message or "too many requests" in message:
            return "rate_limited"
        if status in {401, 403} or "permission" in message or "unauthorized" in message:
            return "permission_denied"
        if status == 404 or "unsupported" in message or "not implemented" in message:
            return "unsupported"
        if "timeout" in name or "timed out" in message:
            return "timeout"
        if "json" in name or "decode" in name or "invalid payload" in message:
            return "invalid_payload"
        if any(token in name or token in message for token in (
            "connection", "proxy", "remote disconnected", "network"
        )):
            return "network"
        return "unknown"

    def _record_kline_fetch(
        self,
        stock_code: str,
        period: str,
        limit: int,
        source: str,
        records: list[dict[str, Any]],
        *,
        error: BaseException | None = None,
        requested_start: str | None = None,
        requested_end: str | None = None,
        source_contract_version: str | None = None,
    ) -> dict[str, Any]:
        """Append the provider event to the shared immutable OHLCV observation store."""
        from data_store import data_coverage_repo
        import pandas as pd

        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")
        frequency = self._kline_frequency(period)
        interval = self.period_to_sina_scale(period)
        provider = "eastmoney" if source == "efinance" else source
        contract = {
            "provider": provider,
            "adjustment_mode": "qfq" if source == "efinance" else "unknown",
            "parameters": {
                "period": str(period),
                "scale": interval,
                "limit": int(limit),
                "requested_start": requested_start,
                "requested_end": requested_end,
                "client": source,
                "timestamp_convention": "unknown",
                "timezone": "unknown",
                "volume_unit": "unknown",
                "amount_unit": "unknown",
            },
            "basis_reference_status": "unknown",
            "basis_reference": None,
        }
        if error is not None:
            category = self._fetch_error_category(error)
            batch_id = data_coverage_repo.record_fetch_failure(
                code=stock_code,
                frequency=frequency,
                source=source,
                adjustment_contract=contract,
                requested_start=requested_start,
                requested_end=requested_end,
                received_at=now,
                error_category=category,
                provider_payload=[],
            )
            return {
                "batch_id": batch_id,
                "received_at": now,
                "payload_sha256": None,
                "fetch_status": "failed",
                "error_category": category,
                "persisted": True,
            }
        if not records:
            batch_id = data_coverage_repo.record_fetch_failure(
                code=stock_code,
                frequency=frequency,
                source=source,
                adjustment_contract=contract,
                requested_start=requested_start,
                requested_end=requested_end,
                received_at=now,
                error_category="empty_response",
                fetch_status="empty",
                provider_payload=[],
            )
            return {
                "batch_id": batch_id,
                "received_at": now,
                "payload_sha256": None,
                "fetch_status": "empty",
                "error_category": "empty_response",
                "persisted": True,
            }

        provider_payload = [dict(row) for row in records]
        frame_rows = []
        for item in provider_payload:
            frame_rows.append({
                "timestamps": item.get("date") or item.get("timestamp") or item.get("datetime"),
                "open": item.get("open"),
                "high": item.get("high"),
                "low": item.get("low"),
                "close": item.get("close"),
                "volume": item.get("volume"),
                "amount": item.get("amount"),
            })
        frame = pd.DataFrame(frame_rows)
        # A non-empty provider response can still be unusable (for example, a
        # missing or unparsable timestamp). Record that outcome explicitly and
        # never put the malformed rows into either cache or canonical storage.
        parsed_timestamps = pd.to_datetime(frame.get("timestamps"), errors="coerce")
        if (
            parsed_timestamps.isna().any()
            or parsed_timestamps.duplicated().any()
            or frame_rows and any(
                not item.get("timestamps") for item in frame_rows
            )
        ):
            batch_id = data_coverage_repo.record_fetch_failure(
                code=stock_code,
                frequency=frequency,
                source=source,
                adjustment_contract=contract,
                requested_start=requested_start,
                requested_end=requested_end,
                received_at=now,
                error_category="invalid_payload",
                fetch_status="invalid_payload",
                provider_payload=provider_payload,
            )
            return {
                "batch_id": batch_id,
                "received_at": now,
                "payload_sha256": None,
                "fetch_status": "invalid_payload",
                "error_category": "invalid_payload",
                "persisted": True,
            }
        batch_id = data_coverage_repo.record_observation_only(
            code=stock_code,
            frequency=frequency,
            source=source,
            adjustment_contract=contract,
            requested_start=requested_start,
            requested_end=requested_end,
            received_at=now,
            frame=frame,
            provider_contract_version=source_contract_version,
            provider_payload=provider_payload,
        )
        return {
            "batch_id": batch_id,
            "received_at": now,
            "payload_sha256": data_coverage_repo.payload_sha256(frame),
            "fetch_status": "success",
            "error_category": None,
            "persisted": True,
        }

    @staticmethod
    def _provenance_metadata(cache_payload: Any, records: list[dict[str, Any]]) -> dict[str, Any]:
        """Report whether every returned bar maps to an immutable fetch batch.

        Older provider-cache rows predate the observation ledger. They remain
        displayable under the existing freshness policy, but are explicitly
        marked as having incomplete provenance rather than attributed to the
        most recent unrelated fetch.
        """
        cache_payload = cache_payload if isinstance(cache_payload, dict) else {}
        mapping = cache_payload.get("provenance_by_timestamp")
        mapping = mapping if isinstance(mapping, dict) else {}
        timestamps = [str(row.get("date") or "") for row in records]
        mapped_ids = [str(mapping[stamp]) for stamp in timestamps if stamp in mapping]
        return {
            "provenance_complete": bool(timestamps) and len(mapped_ids) == len(timestamps),
            "provenance_batch_ids": sorted(set(mapped_ids)),
        }

    @staticmethod
    def _range_metadata(
        records: list[dict[str, Any]],
        cache_meta: dict[str, Any],
        limit: int,
        *,
        stock_code: str = "unknown",
        period: str = "daily",
        purpose: str = "display_history",
        adjustment: str | None = None,
    ) -> dict[str, Any]:
        """Return a shared range assessment without inventing a chart timeline.

        The chart providers expose a rolling ``limit`` rather than a dated
        request, and their expected minute-bar timestamps are not yet backed by
        a verified session/timestamp contract.  Keep coverage explicitly
        unknown until an adapter can provide a trusted expected timeline.
        """
        normalized_limit = max(1, int(limit))
        timestamps = sorted({
            str(row.get("date") or row.get("timestamp") or row.get("timestamps") or "").strip()
            for row in records or []
            if str(row.get("date") or row.get("timestamp") or row.get("timestamps") or "").strip()
        })
        request = RangeRequest(
            dataset="ohlcv",
            instrument=str(stock_code or "unknown").zfill(6) if str(stock_code or "").isdigit() else str(stock_code or "unknown"),
            start=None,
            end=None,
            frequency=StockKlineService._kline_frequency(period),
            adjustment=adjustment,
            freshness_policy=(
                "force_refresh" if purpose == "current_review"
                else "cache_ttl_with_stale_display_fallback"
            ),
            purpose=purpose,
            requested_limit=normalized_limit,
        )
        assessment = assess_range(
            request,
            expected_keys=None,
            available_keys=timestamps,
        )
        assessment_payload = assessment.as_dict()
        range_coverage = cache_meta.get("range_coverage")
        range_coverage = range_coverage if isinstance(range_coverage, dict) else None
        if range_coverage:
            expected_count = range_coverage.get("expected_bar_count")
            observed_count = range_coverage.get("observed_bar_count", len(timestamps))
            coverage_status = range_coverage.get("coverage_status", "unknown")
            missing_ranges = range_coverage.get("missing_ranges")
            gap_status = range_coverage.get("gap_status", "unknown_expected_timeline")
            assessment_payload = {
                **assessment_payload,
                "expected_count": expected_count,
                "available_count": observed_count,
                "coverage_status": coverage_status,
                "complete": range_coverage.get("complete") is True,
                "missing_ranges": missing_ranges,
                "timeline_source": range_coverage.get("timeline_source"),
                "timeline_version": range_coverage.get("timeline_version"),
                "timeline_as_of": range_coverage.get("timeline_as_of"),
                "provider_state": range_coverage.get("provider_state"),
            }
        else:
            expected_count = assessment.expected_count
            observed_count = assessment.available_count
            coverage_status = assessment.coverage_status
            missing_ranges = (
                None if assessment.coverage_status == "unknown"
                else [list(bounds) for bounds in assessment.missing_ranges]
            )
            gap_status = (
                "unknown_expected_timeline"
                if assessment.coverage_status == "unknown"
                else assessment.coverage_status
            )
        return {
            "coverage": {
                "observed_bar_count": observed_count,
                "requested_bar_count": normalized_limit,
                "expected_bar_count": expected_count,
                "completeness": coverage_status,
                "coverage_status": coverage_status,
                "complete": range_coverage.get("complete") is True if range_coverage else assessment.complete,
            },
            "range_assessment": assessment_payload,
            "observed_range": (
                {"start": timestamps[0], "end": timestamps[-1]} if timestamps else None
            ),
            # Preserve the old nullable field: [] would be misread as proven no gaps.
            "missing_ranges": missing_ranges,
            "gap_status": gap_status,
            "bar_timeline_trusted": range_coverage.get("timeline_trusted") is True if range_coverage else False,
            "bar_timeline_as_of": range_coverage.get("timeline_as_of") if range_coverage else None,
            "range_provider_source": range_coverage.get("provider_source") if range_coverage else None,
            "range_provider_state": range_coverage.get("provider_state") if range_coverage else "unknown",
            "range_fill_persisted": range_coverage.get("persisted") is True if range_coverage else False,
            "range_latest_refreshed": range_coverage.get("latest_refreshed") is True if range_coverage else False,
            "range_requested_ranges": range_coverage.get("requested_ranges", []) if range_coverage else [],
            "range_resolved_ranges": range_coverage.get("resolved_ranges", []) if range_coverage else [],
            "fill_status": str(cache_meta.get("cache_status") or "unknown"),
            "received_at": cache_meta.get("received_at"),
        }

    def _trusted_bar_timeline(self, stock_code: str, period: str, limit: int) -> TrustedBarTimeline | None:
        if not callable(self._bar_timeline_provider):
            return None
        try:
            snapshot = self._bar_timeline_provider(stock_code, period, limit)
        except Exception:
            return None
        if not isinstance(snapshot, TrustedBarTimeline) or snapshot.trusted is not True:
            return None
        if not str(snapshot.source or "").strip() or not str(snapshot.version or "").strip():
            return None
        as_of = normalize_bar_key(snapshot.as_of)
        if as_of is None:
            return None
        keys = [normalize_bar_key(value) for value in snapshot.keys]
        if any(value is None for value in keys):
            return None
        normalized = tuple(value for value in keys if value is not None)
        if (not normalized or len(normalized) != len(set(normalized))
                or tuple(sorted(normalized)) != normalized
                or any(value > as_of for value in normalized)):
            return None
        return TrustedBarTimeline(
            normalized[-max(1, int(limit)):], snapshot.source, snapshot.version, True, as_of=as_of
        )

    def _range_capability_ready(self, period: str, source: str) -> bool:
        cap = self._range_provider_capability
        frequency = self._kline_frequency(period)
        return bool(
            isinstance(cap, RangeProviderCapability)
            and cap.source == source
            and frequency in {self._kline_frequency(item) for item in cap.periods}
            and cap.supports_time_range is True
            and cap.supports_pagination is True
            and isinstance(cap.max_page_bars, int)
            and cap.max_page_bars > 0
            and str(cap.contract_version or "").strip().lower() not in {"", "unknown", "pending"}
            and callable(self._range_fetcher)
        )

    @staticmethod
    def _bar_record_key(record: dict[str, Any]) -> str | None:
        return normalize_bar_key(record.get("date") or record.get("timestamp") or record.get("timestamps"))

    def _fill_trusted_bar_gaps(
        self,
        stock_code: str,
        period: str,
        limit: int,
        *,
        cache_source: str,
        cached_payload: dict[str, Any] | None,
        cached_records: list[dict[str, Any]],
        timeline: TrustedBarTimeline | None,
        purpose: str,
        source_policy: Any,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any] | None]:
        """Fill only trusted, missing bar ranges using an explicitly capable provider.

        The callback contract is keyword-only in effect:
        ``range_fetcher(source, code, period, start, end, expected_keys, limit)``.
        Results outside the requested expected keys are discarded before the
        immutable observation and provider cache are updated.
        """
        cap = self._range_provider_capability
        if timeline is None:
            coverage = {
                "timeline_trusted": False, "expected_bar_count": None,
                "observed_bar_count": len(cached_records), "missing_ranges": None,
                "coverage_status": "unknown", "complete": False,
                "gap_status": "unknown_expected_timeline", "timeline_source": None,
                "timeline_version": None, "timeline_as_of": None,
                "provider_source": getattr(cap, "source", None),
                "provider_state": "blocked_no_trusted_timeline", "persisted": False,
                "latest_refreshed": False, "requested_ranges": [], "resolved_ranges": [],
            }
            return cached_records[-limit:], {"range_coverage": coverage}, cached_payload

        expected = list(timeline.keys)
        if (
            isinstance(cap, RangeProviderCapability)
            and (cached_payload or {}).get("range_contract_version") != cap.contract_version
        ):
            cached_records = []
            cached_payload = None
        cached_records = [
            {**row, "date": key}
            for row in cached_records if (key := self._bar_record_key(row))
        ]
        available = {key for row in cached_records if (key := self._bar_record_key(row))}
        missing_runs = missing_key_runs(expected, available)
        latest_key = expected[-1] if expected else None
        target_keys = {key for start, end in missing_runs for key in expected[expected.index(start):expected.index(end) + 1]}
        provenance_mapping = (cached_payload or {}).get("provenance_by_timestamp") or {}
        target_keys.update(key for key in expected if not provenance_mapping.get(key))
        if purpose == "current_review" and latest_key:
            target_keys.add(latest_key)
        cap_ready = self._range_capability_ready(period, cache_source)
        permission = bool(
            cap_ready
            and source_is_allowed(
                source_policy,
                source=cap.source,
                use="fetch_and_cache",
                purpose=purpose,
                dataset=f"ohlcv:{self._kline_frequency(period)}",
                source_contract_version=cap.contract_version,
            )
        )
        requested_runs = target_key_runs(expected, target_keys)
        requested_ranges: list[dict[str, Any]] = []
        resolved_ranges: list[dict[str, Any]] = []
        fetched_records: list[dict[str, Any]] = []
        refreshed_keys: set[str] = set()
        fetch_page_ok = True
        provider_state = "reused_complete" if not target_keys else "ready"
        should_persist = False

        if target_keys and not cap_ready:
            provider_state = "blocked_no_range_capability"
        elif target_keys and not permission:
            provider_state = "blocked_source_rights"
        elif target_keys:
            for run_start, run_end, run_keys in requested_runs:
                for offset in range(0, len(run_keys), cap.max_page_bars):
                    page_keys = tuple(run_keys[offset:offset + cap.max_page_bars])
                    page_start, page_end = page_keys[0], page_keys[-1]
                    request_range = {"start": page_start, "end": page_end, "expected_count": len(page_keys)}
                    requested_ranges.append(request_range)
                    fetch_error = None
                    page_records: list[dict[str, Any]] = []
                    try:
                        raw_records = self._range_fetcher(
                            source=cap.source,
                            code=stock_code,
                            period=period,
                            start=page_start,
                            end=page_end,
                            expected_keys=page_keys,
                            limit=len(page_keys),
                        )
                        if not isinstance(raw_records, list):
                            raise TypeError("range provider must return a list of bar records")
                        allowed_keys = set(page_keys)
                        for raw in raw_records:
                            if not isinstance(raw, dict):
                                continue
                            row = dict(raw)
                            key = self._bar_record_key(row)
                            if key not in allowed_keys:
                                continue
                            opening, high = _safe_float(row.get("open")), _safe_float(row.get("high"))
                            low, close = _safe_float(row.get("low")), _safe_float(row.get("close"))
                            if min(opening, high, low, close) <= 0 or high < max(opening, close) or low > min(opening, close):
                                continue
                            row["date"] = key
                            page_records.append(row)
                        page_records = merge_records_by_timestamp(page_records)
                    except Exception as exc:  # provider and contract failures fail closed
                        fetch_error = exc
                        page_records = []
                    observation = self._record_kline_fetch(
                        stock_code,
                        period,
                        len(page_keys),
                        cap.source,
                        page_records,
                        error=fetch_error,
                        requested_start=page_start,
                        requested_end=page_end,
                        source_contract_version=cap.contract_version,
                    )
                    if observation.get("fetch_status") != "success" or not observation.get("persisted"):
                        fetch_page_ok = False
                        continue
                    for row in page_records:
                        row["_observation_batch_id"] = observation["batch_id"]
                    fetched_records.extend(page_records)
                    refreshed_keys.update(key for row in page_records if (key := self._bar_record_key(row)))
                    if {self._bar_record_key(row) for row in page_records} == set(page_keys):
                        resolved_ranges.append(request_range)
                    else:
                        fetch_page_ok = False
                    should_persist = True

        if not fetch_page_ok:
            provider_state = "partial_or_failed"
        merged = merge_records_by_timestamp(cached_records, fetched_records)
        merged_keys = {key for row in merged if (key := self._bar_record_key(row))}
        expected_available_count = sum(1 for key in expected if key in merged_keys)
        remaining_runs = missing_key_runs(expected, merged_keys)
        remaining_payload = [{"start": start, "end": end} for start, end in remaining_runs]
        if remaining_runs and provider_state == "ready":
            provider_state = "partial_or_failed"
        latest_refreshed = bool(latest_key and latest_key in refreshed_keys) if purpose == "current_review" else True
        cache_persisted = bool(cached_payload) if not target_keys else False
        payload = cached_payload
        if should_persist:
            provenance_by_timestamp = dict((cached_payload or {}).get("provenance_by_timestamp") or {})
            provenance_by_timestamp.update({
                key: str(row.get("_observation_batch_id"))
                for row in fetched_records
                if (key := self._bar_record_key(row)) and row.get("_observation_batch_id")
            })
            coverage = {
                "timeline_trusted": True, "expected_bar_count": len(expected),
                "observed_bar_count": expected_available_count, "missing_ranges": remaining_payload,
                "coverage_status": "complete" if not remaining_runs and latest_refreshed and fetch_page_ok else "incomplete",
                "complete": not remaining_runs and latest_refreshed and fetch_page_ok,
                "gap_status": "complete" if not remaining_runs and latest_refreshed and fetch_page_ok else "incomplete",
                "timeline_source": timeline.source, "timeline_version": timeline.version,
                "timeline_as_of": timeline.as_of,
                "provider_source": cap.source, "provider_state": provider_state,
                "provider_contract_version": cap.contract_version,
                "persisted": False, "latest_refreshed": latest_refreshed,
                "requested_ranges": requested_ranges, "resolved_ranges": resolved_ranges,
                "batch_ids": [],
            }
            interval = self.period_to_sina_scale(period)
            payload = {
                **(cached_payload or {}),
                "schema_version": 1,
                "source": cache_source,
                "interval": interval,
                "range_contract_version": cap.contract_version,
                "records": [
                    {key: value for key, value in row.items() if key != "_observation_batch_id"}
                    for row in merged[-max(1000, limit):]
                ],
                "provenance_by_timestamp": provenance_by_timestamp,
                "range_coverage": coverage,
            }
            try:
                kline_cache_repo.set_(stock_code, interval, payload, source=cache_source)
                cache_persisted = True
            except Exception as exc:  # storage failure means no complete/usable range result
                cache_persisted = False
                provider_state = "cache_write_failed"
                logger_error = f"K-line range cache write failed for {stock_code}/{period}: {exc}"
                print(logger_error)
            coverage["persisted"] = cache_persisted
            coverage["provider_state"] = provider_state
            if not cache_persisted:
                coverage["complete"] = False
                coverage["coverage_status"] = "incomplete"
                coverage["gap_status"] = "incomplete"
            payload["range_coverage"] = coverage
            if cache_persisted:
                coverage["batch_ids"] = sorted({
                    str(row.get("_observation_batch_id"))
                    for row in fetched_records if row.get("_observation_batch_id")
                })
                # Persist the final state as well as the repaired records.
                try:
                    kline_cache_repo.set_(stock_code, interval, payload, source=cache_source)
                except Exception:
                    coverage["persisted"] = False
                    coverage["complete"] = False
                    coverage["coverage_status"] = "incomplete"
                    coverage["gap_status"] = "incomplete"
                    cache_persisted = False
        else:
            complete = not remaining_runs
            if purpose == "current_review":
                complete = False  # no forced latest-bar refresh was persisted
            coverage = {
                "timeline_trusted": True, "expected_bar_count": len(expected),
                "observed_bar_count": expected_available_count, "missing_ranges": remaining_payload,
                "coverage_status": "complete" if complete else "incomplete",
                "complete": complete,
                "gap_status": "complete" if complete else "incomplete",
                "timeline_source": timeline.source, "timeline_version": timeline.version,
                "timeline_as_of": timeline.as_of,
                "provider_source": getattr(cap, "source", None),
                "provider_contract_version": getattr(cap, "contract_version", None),
                "provider_state": provider_state if not target_keys else provider_state,
                "persisted": cache_persisted, "latest_refreshed": latest_refreshed,
                "requested_ranges": requested_ranges, "resolved_ranges": resolved_ranges,
                "batch_ids": [],
            }
        if payload is not None:
            payload["range_coverage"] = coverage
        coverage_record_persisted = False
        try:
            coverage["coverage_record_persisted"] = True
            kline_cache_repo.set_range_coverage(
                stock_code,
                self.period_to_sina_scale(period),
                coverage,
                source=cache_source,
                expected_payload=payload,
            )
            coverage_record_persisted = True
        except Exception as exc:  # a missing audit record prevents current-review admission
            print(f"K-line coverage metadata write failed for {stock_code}/{period}: {exc}")
            coverage["provider_state"] = "coverage_write_failed"
            coverage["complete"] = False
            coverage["coverage_status"] = "incomplete"
            coverage["gap_status"] = "incomplete"
        coverage["coverage_record_persisted"] = coverage_record_persisted
        meta = {
            "range_coverage": coverage,
            "range_fill_attempted": bool(requested_ranges),
            "range_fill_persisted": cache_persisted and coverage_record_persisted,
            "range_latest_refreshed": latest_refreshed,
        }
        returned = [
            {key: value for key, value in row.items() if key != "_observation_batch_id"}
            for row in merged if self._bar_record_key(row) in set(expected)
        ]
        return returned[-limit:], meta, payload

    def _fetch_sina_kline_cached(
        self, stock_code: str, period: str, limit: int, *, force_refresh: bool = False,
        purpose: str = "display_history", source_policy: Any = None,
        timeline: TrustedBarTimeline | None = None,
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
            cached_records, range_meta, repaired_payload = self._fill_trusted_bar_gaps(
                code,
                period,
                limit,
                cache_source="sina",
                cached_payload=cached,
                cached_records=cached_records,
                timeline=timeline,
                purpose=purpose,
                source_policy=source_policy,
            )
            if repaired_payload is not None:
                cached = repaired_payload
            if timeline is not None and purpose != "current_review":
                return cached_records[-limit:], {
                    **range_meta,
                    "cache_status": "range_reused_or_repaired",
                    "cache_source": "sina",
                    "cache_age_seconds": int(age) if age is not None else None,
                    "received_at": _received_at(fetched_at) if fetched_at else None,
                    "data_stale": range_meta.get("range_coverage", {}).get("complete") is not True,
                    **self._provenance_metadata(cached, cached_records[-limit:]),
                }
            if range_meta.get("range_fill_persisted"):
                fetched_at = time.time()
                age = 0.0
            if (
                purpose == "current_review"
                and range_meta.get("range_coverage", {}).get("complete") is True
                and range_meta.get("range_coverage", {}).get("latest_refreshed") is True
                and range_meta.get("range_fill_persisted") is True
            ):
                returned_records = cached_records[-limit:]
                return returned_records, {
                    **range_meta,
                    "cache_status": "range_repaired",
                    "cache_age_seconds": 0,
                    "cache_source": "sina",
                    "received_at": range_meta.get("received_at") or _received_at(),
                    "data_stale": False,
                    "provenance_batch_id": (cached or {}).get("provenance_batch_id"),
                    **self._provenance_metadata(cached, returned_records),
                }
            if purpose == "current_review":
                return [], {
                    **range_meta,
                    "cache_status": "range_incomplete",
                    "cache_age_seconds": int(age) if age is not None else None,
                    "cache_source": "sina",
                    "received_at": _received_at(fetched_at) if fetched_at else None,
                    "data_stale": True,
                    "provenance_persisted": bool((cached or {}).get("provenance_batch_id")),
                    "provenance_complete": False,
                    "provenance_batch_ids": [],
                }
            if cached_records and age is not None and age < self.SINA_CACHE_TTL and not force_refresh:
                returned_records = cached_records[-limit:]
                return cached_records[-limit:], {
                    "cache_status": "hit",
                    "cache_age_seconds": int(age),
                    "cache_source": "sina",
                    "received_at": _received_at(fetched_at),
                    "data_stale": False,
                    "provenance_batch_id": (cached or {}).get("provenance_batch_id"),
                    "provenance_payload_sha256": (cached or {}).get("provenance_payload_sha256"),
                    "provenance_persisted": bool((cached or {}).get("provenance_batch_id")),
                    **range_meta,
                    **self._provenance_metadata(cached, returned_records),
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
            fetch_error = None
            try:
                fresh_records, _name = self.fetch_sina_kline(code, period, fetch_limit)
            except Exception as exc:
                fetch_error = exc
                fresh_records = []
            observation = self._record_kline_fetch(
                code, period, fetch_limit, "sina", fresh_records, error=fetch_error
            )
            if observation["fetch_status"] != "success":
                fresh_records = []

            if fresh_records:
                merged_records = merge_records_by_timestamp(cached_records, fresh_records)
                # Keep enough rows for larger requests, with a ceiling to
                # bound SQLite payload growth per stock and interval.
                retained = merged_records[-max(1000, limit):]
                provenance_by_timestamp = dict((cached or {}).get("provenance_by_timestamp") or {})
                for row in fresh_records:
                    timestamp = str(row.get("date") or "")
                    if timestamp:
                        provenance_by_timestamp[timestamp] = observation["batch_id"]
                payload = {
                    "schema_version": 1,
                    "source": "sina",
                    "interval": interval,
                    "records": retained,
                    "provenance_batch_id": observation["batch_id"],
                    "provenance_payload_sha256": observation["payload_sha256"],
                    "provenance_by_timestamp": provenance_by_timestamp,
                }
                try:
                    kline_cache_repo.set_(code, interval, payload)
                except Exception as exc:  # cache failure must not break a live response
                    print(f"K-line cache write failed for {code}/{interval}: {exc}")
                returned_records = [dict(row) for row in retained[-limit:]]
                return returned_records, {
                    "cache_status": "incremental" if can_increment else "seeded",
                    "cache_age_seconds": 0,
                    "cache_source": "sina",
                    "received_at": observation["received_at"],
                    "data_stale": False,
                    "provenance_batch_id": observation["batch_id"],
                    "provenance_payload_sha256": observation["payload_sha256"],
                    "provenance_persisted": observation["persisted"],
                    **range_meta,
                    **self._provenance_metadata(payload, returned_records),
                }

            if cached_records:
                returned_records = cached_records[-limit:]
                return cached_records[-limit:], {
                    "cache_status": "stale_fallback",
                    "cache_age_seconds": int(age) if age is not None else None,
                    "cache_source": "sina",
                    "received_at": _received_at(fetched_at),
                    "data_stale": True,
                    "provenance_batch_id": (cached or {}).get("provenance_batch_id"),
                    "provenance_payload_sha256": (cached or {}).get("provenance_payload_sha256"),
                    "provenance_persisted": bool((cached or {}).get("provenance_batch_id")),
                    **range_meta,
                    **self._provenance_metadata(cached, returned_records),
                }
            return [], {
                "cache_status": "miss",
                "cache_age_seconds": None,
                "cache_source": "sina",
                "received_at": None,
                "data_stale": True,
                    "provenance_persisted": False,
                    "provenance_complete": False,
                    "provenance_batch_ids": [],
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

    def fetch_efinance_kline(
        self, stock_code: str, period: str, limit: int, *,
        purpose: str = "display_history",
    ) -> list[dict[str, Any]]:
        """Use efinance only after Sina misses; retain the chart's source label."""
        klt = self.period_to_efinance_klt(period)
        if klt is None:
            return []
        # Fetch enough calendar days for the requested bars without asking the
        # library for the entire listing history on every fallback.
        days_by_interval = {1: 10, 5: 30, 15: 60, 30: 120, 60: 240, 101: 1460}
        end_date = datetime.date.today()
        start_date = end_date - datetime.timedelta(days=days_by_interval[klt])
        frame = fetch_efinance_ohlcv(
            stock_code,
            start_date.strftime('%Y%m%d'),
            end_date.strftime('%Y%m%d'),
            klt=klt,
            purpose=purpose,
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
        purpose: str = "display_history", source_policy: Any = None,
        timeline: TrustedBarTimeline | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Persist efinance fallback separately so it can be reused without source mixing."""
        code = str(stock_code).zfill(6)
        interval = self.period_to_sina_scale(period)
        key = (code, f"efinance:{interval}")
        with self._sina_cache_locks_guard:
            key_lock = self._sina_cache_locks.setdefault(key, threading.Lock())

        with key_lock:
            now = time.time()
            try:
                cached, fetched_at = kline_cache_repo.get(code, interval, source="efinance")
            except Exception as exc:  # a broken cache must not suppress an online fallback
                print(f"efinance K-line cache read failed for {code}/{interval}: {exc}")
                cached, fetched_at = None, None
            cached_records = [dict(row) for row in (cached or {}).get("records", [])]
            age = max(0.0, now - fetched_at) if fetched_at else None
            cached_records, range_meta, repaired_payload = self._fill_trusted_bar_gaps(
                code,
                period,
                limit,
                cache_source="efinance",
                cached_payload=cached,
                cached_records=cached_records,
                timeline=timeline,
                purpose=purpose,
                source_policy=source_policy,
            )
            if repaired_payload is not None:
                cached = repaired_payload
            if timeline is not None and purpose != "current_review":
                return cached_records[-limit:], {
                    **range_meta,
                    "cache_status": "range_reused_or_repaired",
                    "cache_source": "efinance",
                    "cache_age_seconds": int(age) if age is not None else None,
                    "received_at": _received_at(fetched_at) if fetched_at else None,
                    "data_stale": range_meta.get("range_coverage", {}).get("complete") is not True,
                    **self._provenance_metadata(cached, cached_records[-limit:]),
                }
            if range_meta.get("range_fill_persisted"):
                fetched_at = time.time()
                age = 0.0
            if (
                purpose == "current_review"
                and range_meta.get("range_coverage", {}).get("complete") is True
                and range_meta.get("range_coverage", {}).get("latest_refreshed") is True
                and range_meta.get("range_fill_persisted") is True
            ):
                returned_records = cached_records[-limit:]
                return returned_records, {
                    **range_meta,
                    "cache_status": "range_repaired",
                    "cache_age_seconds": 0,
                    "cache_source": "efinance",
                    "received_at": range_meta.get("received_at") or _received_at(),
                    "data_stale": False,
                    "provenance_batch_id": (cached or {}).get("provenance_batch_id"),
                    **self._provenance_metadata(cached, returned_records),
                }
            if purpose == "current_review":
                return [], {
                    **range_meta,
                    "cache_status": "range_incomplete",
                    "cache_age_seconds": int(age) if age is not None else None,
                    "cache_source": "efinance",
                    "received_at": _received_at(fetched_at) if fetched_at else None,
                    "data_stale": True,
                    "provenance_persisted": bool((cached or {}).get("provenance_batch_id")),
                    "provenance_complete": False,
                    "provenance_batch_ids": [],
                }
            if (
                cached_records
                and age is not None
                and age < self.EFINANCE_CACHE_TTL
                and not force_refresh
            ):
                returned_records = cached_records[-limit:]
                return cached_records[-limit:], {
                    "cache_status": "hit",
                    "cache_age_seconds": int(age),
                    "cache_source": "efinance",
                    "received_at": _received_at(fetched_at),
                    "data_stale": False,
                    "provenance_batch_id": (cached or {}).get("provenance_batch_id"),
                    "provenance_payload_sha256": (cached or {}).get("provenance_payload_sha256"),
                    "provenance_persisted": bool((cached or {}).get("provenance_batch_id")),
                    **range_meta,
                    **self._provenance_metadata(cached, returned_records),
                }

            fetch_error = None
            try:
                fresh_records = self.fetch_efinance_kline(
                    code, period, limit, purpose=purpose,
                )
            except Exception as exc:  # provider failure may still leave a stale display fallback
                fetch_error = exc
                print(f"efinance K-line fetch failed for {code}/{interval}: {exc}")
                fresh_records = []
            observation = self._record_kline_fetch(
                code, period, limit, "efinance", fresh_records, error=fetch_error
            )
            if observation["fetch_status"] != "success":
                fresh_records = []

            if fresh_records:
                provenance_by_timestamp = dict((cached or {}).get("provenance_by_timestamp") or {})
                for row in fresh_records:
                    timestamp = str(row.get("date") or "")
                    if timestamp:
                        provenance_by_timestamp[timestamp] = observation["batch_id"]
                payload = {
                    "schema_version": 1,
                    "source": "efinance",
                    "interval": interval,
                    "records": [dict(row) for row in fresh_records[-max(1000, limit):]],
                    "provenance_batch_id": observation["batch_id"],
                    "provenance_payload_sha256": observation["payload_sha256"],
                    "provenance_by_timestamp": provenance_by_timestamp,
                }
                try:
                    kline_cache_repo.set_(code, interval, payload, source="efinance")
                except Exception as exc:  # cache failure must not break a live response
                    print(f"efinance K-line cache write failed for {code}/{interval}: {exc}")
                returned_records = [dict(row) for row in fresh_records[-limit:]]
                return returned_records, {
                    "cache_status": "provider_fallback",
                    "cache_age_seconds": 0,
                    "cache_source": "efinance",
                    "received_at": observation["received_at"],
                    "data_stale": False,
                    "provenance_batch_id": observation["batch_id"],
                    "provenance_payload_sha256": observation["payload_sha256"],
                    "provenance_persisted": observation["persisted"],
                    **range_meta,
                    **self._provenance_metadata(payload, returned_records),
                }

            if cached_records:
                returned_records = cached_records[-limit:]
                return cached_records[-limit:], {
                    "cache_status": "stale_fallback",
                    "cache_age_seconds": int(age) if age is not None else None,
                    "cache_source": "efinance",
                    "received_at": _received_at(fetched_at),
                    "data_stale": True,
                    "provenance_batch_id": (cached or {}).get("provenance_batch_id"),
                    "provenance_payload_sha256": (cached or {}).get("provenance_payload_sha256"),
                    "provenance_persisted": bool((cached or {}).get("provenance_batch_id")),
                    **range_meta,
                    **self._provenance_metadata(cached, returned_records),
                }
            return [], {
                "cache_status": "miss",
                "cache_age_seconds": None,
                "cache_source": "efinance",
                "received_at": None,
                "data_stale": True,
                    "provenance_persisted": False,
                    "provenance_complete": False,
                    "provenance_batch_ids": [],
            }

    @staticmethod
    def _apply_quote_to_records(records: list[dict[str, Any]], quote: Any, today: str) -> bool:
        """把实时报价就地叠加到「当日」那根日K上(close/high/low/pct_chg)。

        仅当最后一根的日期 == today 才改写——盘前/隔日(当日bar尚未生成)时不伪造，
        避免凭空造出一根没有真实 OHLC 的当日K。返回是否发生了改写。
        """
        if not records or not isinstance(quote, dict):
            return False
        price = _safe_float(quote.get('price'))
        if price <= 0:  # 0 价 = 停牌/无效，按未取到处理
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
        if price <= 0:
            return None
        today = datetime.date.today().strftime('%Y-%m-%d')
        applied = self._apply_quote_to_records(records, quote, today)
        return {
            'name': str(quote.get('name') or '').strip(),
            'price': price,
            'change_pct': round(_safe_float(quote.get('change_pct')), 2),
            'change_amount': _safe_float(quote.get('change_amount')),
            'updated_at': datetime.datetime.now().isoformat(timespec='seconds'),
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
        *,
        force_refresh: bool = False,
        purpose: str = "display_history",
        prefer_adjusted: bool = False,
        local_only: bool = False,
        observation_cutoff_at: str | None = None,
        expected_trade_date: str | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Return the legacy K-line payload plus a versioned input contract.

        The contract is built only after the existing result has been fully
        assembled (including any eligible daily quote overlay). Existing tuple
        semantics and every legacy payload field remain unchanged.
        """
        request_at = datetime.datetime.now(_TZ)
        payload, error = self._get_payload_impl(
            stock_code,
            period=period,
            limit=limit,
            force_refresh=force_refresh,
            purpose=purpose,
            prefer_adjusted=prefer_adjusted,
            local_only=local_only,
            observation_cutoff_at=observation_cutoff_at,
            expected_trade_date=expected_trade_date,
        )
        if payload is None:
            return None, error
        from analysis.quant_contracts import build_kline_input_contract

        enriched = dict(payload)
        if self._kline_frequency(str(period or 'daily')) == '1d':
            records = enriched.get("records")
            if isinstance(records, list):
                try:
                    if observation_cutoff_at is not None:
                        # Preserve the exact QFQ bars scored by the batch. A
                        # supplemental raw-turnover observation was not part of
                        # that frozen input, even if it predates the cutoff.
                        enriched["supplemental_fields"] = {
                            "field": "amount", "status": "not_applied",
                            "reason": "batch_frozen_input_identity_preserved",
                            "cutoff_at": observation_cutoff_at,
                        }
                    else:
                        from data_store.market_data_service import supplement_kline_amount
                        normalized_codes = normalize_stock_codes([stock_code])
                        records, supplemental_fields = supplement_kline_amount(
                            records,
                            normalized_codes[0] if normalized_codes else "",
                            purpose=validate_purpose(purpose),
                            cutoff_at=request_at.isoformat(),
                        )
                        enriched["records"] = records
                        enriched["supplemental_fields"] = supplemental_fields
                except Exception as exc:  # supplementation must not break chart/review availability
                    enriched["supplemental_fields"] = {
                        "field": "amount", "status": "unavailable",
                        "reason": f"supplement_lookup_failed:{type(exc).__name__}",
                    }
        contract_payload = dict(enriched)
        if observation_cutoff_at is not None and isinstance(enriched.get("market_input_ref"), dict):
            try:
                import pandas as pd
                from data_store.data_coverage_repo import payload_sha256
                frame = pd.DataFrame(enriched.get("records") or [])
                if "date" in frame.columns and "timestamps" not in frame.columns:
                    frame = frame.rename(columns={"date": "timestamps"})
                frozen_ref = dict(enriched["market_input_ref"])
                frozen_ref["input_sha256"] = payload_sha256(frame)
                enriched["market_input_ref"] = frozen_ref
            except (TypeError, ValueError, KeyError):
                frozen_ref = dict(enriched["market_input_ref"])
                frozen_ref["input_sha256"] = None
                enriched["market_input_ref"] = frozen_ref
        if not contract_payload.get("code"):
            parsed_codes = normalize_stock_codes([stock_code])
            if parsed_codes:
                contract_payload["code"] = parsed_codes[0]
        if not contract_payload.get("period"):
            contract_payload["period"] = str(period or "daily")
        if not contract_payload.get("purpose"):
            contract_payload["purpose"] = validate_purpose(purpose)
        contract_request_at = request_at
        if observation_cutoff_at is not None:
            try:
                contract_request_at = datetime.datetime.fromisoformat(
                    observation_cutoff_at.replace("Z", "+00:00")
                )
            except ValueError:
                contract_request_at = request_at
        enriched["input_contract"] = build_kline_input_contract(
            contract_payload, request_at=contract_request_at
        )
        if self._kline_frequency(str(period or 'daily')) == '1d':
            # The K-line chart and three-day scenario share the same persisted
            # status evidence as the EOD collector. This lets callers suppress
            # a current scenario when the security is confirmed suspended and
            # the displayed bars end before the suspension date.
            try:
                from data_store.market_data_service import get_latest_security_status
                enriched['security_status'] = get_latest_security_status(stock_code)
            except Exception as exc:  # status enrichment must not break chart reads
                enriched['security_status'] = None
                enriched['security_status_error'] = type(exc).__name__
        return enriched, error

    def _local_qfq_current_review_payload(
        self, code: str, period: str, limit: int, *, observation_cutoff_at: str | None = None,
        expected_trade_date: str | None = None,
    ) -> dict[str, Any] | None:
        """Read immutable, verified QFQ history for current review without fetching.

        Current-review input stays unavailable for scoring unless the latest
        completed exchange session is present and the requested range is
        complete. Older verified bars are still returned with explicit gap and
        freshness metadata so the UI can explain what is in the local database.
        """
        if self._kline_frequency(period) != "1d":
            return None

        from data_store.daily_market_data_service import get_daily
        from data_store.official_calendar import calendar_rows
        from data_store.ohlcv_fetch import DailyRangeUnavailableError
        from data_store.source_rights_gate import SourceRightsBlocked

        now = datetime.datetime.now(_TZ)
        expected_session = (
            str(expected_trade_date).replace("-", "")
            if expected_trade_date is not None
            else _expected_latest_eod_session(now)
        )
        if not expected_session:
            return None
        try:
            expected_session_iso = datetime.datetime.strptime(
                expected_session.replace("-", ""), "%Y%m%d"
            ).date().isoformat()
        except ValueError:
            return None
        if expected_trade_date is not None and expected_trade_date != expected_session_iso:
            return None
        expected_session = expected_session_iso.replace("-", "")
        window_start = (
            datetime.date.fromisoformat(expected_session) - datetime.timedelta(days=730)
        ).isoformat()
        calendar, schedule = calendar_rows(window_start, expected_session)
        if not calendar:
            return None
        open_sessions = [day for day, is_open in calendar if is_open == 1]
        requested_sessions = open_sessions[-max(1, int(limit)):]
        if not requested_sessions:
            return None
        requested_start = datetime.datetime.strptime(
            requested_sessions[0], "%Y%m%d"
        ).date().isoformat()

        try:
            frame, metadata = get_daily(
                code,
                requested_start,
                expected_session,
                purpose="current_review",
                allow_fetch=False,
                required_adjustment_mode="qfq",
                allow_partial=True,
                observation_cutoff_at=observation_cutoff_at,
            )
        except SourceRightsBlocked as exc:
            return {
                "code": code, "name": "", "period": period,
                "purpose": "current_review", "source": "none",
                "records": [], "available": False, "data_stale": True,
                "provisional": False, "read_only": True,
                "permission_state": "unknown_or_denied",
                "gap_status": "blocked_source_rights",
                "message": f"本地行情读取被来源权限门禁阻止（{exc.reason_code}）。",
            }
        except DailyRangeUnavailableError:
            return None

        if frame is None or frame.empty or not isinstance(metadata, dict):
            return None
        raw_contract = metadata.get("adjustment_contract")
        if not isinstance(raw_contract, dict):
            return None
        source_id = str(raw_contract.get("source") or metadata.get("source") or "").strip()
        basis_reference = str(raw_contract.get("basis_reference") or "").strip()
        qfq_verified = bool(
            raw_contract.get("adjustment_mode") == "qfq"
            and raw_contract.get("basis_reference_status") == "known"
            and basis_reference.startswith("front_adjusted_as_of_")
            and source_id
        )
        if not qfq_verified:
            return None

        records = self.frame_to_kline_records(frame, limit)
        if not records:
            return None
        observed_sessions = {
            str(row.get("date") or "")[:10].replace("-", "")
            for row in records if isinstance(row, dict)
        }
        # get_daily only exposes suspensions accepted by the source-rights
        # gate and the point-in-time status contract. A verified suspended
        # session has no expected OHLCV bar; unresolved or conflicting status
        # remains in the expected set and therefore still fails closed.
        verified_suspended_sessions = {
            str(day or "").replace("-", "")[:8]
            for day in metadata.get("suspended_sessions", [])
            if str(day or "").replace("-", "")[:8].isdigit()
        }
        coverage_suspensions = sorted(
            day for day in verified_suspended_sessions
            if day in requested_sessions
        )
        coverage_start = min(observed_sessions) if observed_sessions else None
        # A security may have listed after the two-year window began. Treat
        # its first observed session as the left edge of available history.
        # Only verified suspended sessions are removed from expected bars;
        # every other missing exchange session remains visible and fail-closed.
        coverage_sessions = [
            day for day in requested_sessions
            if coverage_start is not None
            and day >= coverage_start
            and day not in verified_suspended_sessions
        ]
        missing_sessions = [day for day in coverage_sessions if day not in observed_sessions]
        latest_date = str(records[-1].get("date") or "")[:10]
        latest_expected_stock_session = next(
            (day for day in reversed(requested_sessions) if day not in verified_suspended_sessions),
            None,
        )
        latest_expected_stock_session_iso = (
            datetime.datetime.strptime(latest_expected_stock_session, "%Y%m%d").date().isoformat()
            if latest_expected_stock_session else None
        )
        latest_refreshed = (
            latest_date == latest_expected_stock_session_iso
            and metadata.get("data_stale") is False
            and latest_expected_stock_session in observed_sessions
        )
        coverage_complete = (
            bool(coverage_sessions)
            and not missing_sessions
            and len(observed_sessions & set(coverage_sessions)) == len(coverage_sessions)
        )
        observation_refs = raw_contract.get("_observation_batches")
        observation_refs = observation_refs if isinstance(observation_refs, list) else []
        observation_ref_by_trade_date = raw_contract.get("_observation_ref_by_trade_date")
        observation_ref_by_trade_date = (
            observation_ref_by_trade_date if isinstance(observation_ref_by_trade_date, dict) else {}
        )
        source_observation_refs = [
            {
                "code": code,
                "source": source_id,
                "batch_id": str(ref.get("batch_id") or ""),
                "payload_sha256": str(ref.get("payload_sha256") or ""),
                "received_at": ref.get("received_at"),
            }
            for ref in observation_refs if isinstance(ref, dict)
        ]
        market_input_sha256 = None
        try:
            from data_store.data_coverage_repo import payload_sha256
            market_input_sha256 = payload_sha256(frame.tail(max(1, int(limit))))
        except (TypeError, ValueError, KeyError):
            pass
        market_input_ref = {
            "code": code,
            "source": source_id,
            "trade_date": expected_session_iso,
            "adjustment_mode": "qfq",
            "basis_reference_status": str(raw_contract.get("basis_reference_status") or "unknown"),
            "basis_reference": basis_reference,
            "data_as_of": latest_date or None,
            "input_sha256": market_input_sha256,
            "observation_cutoff_at": observation_cutoff_at,
            "observation_batch_refs": source_observation_refs,
        }
        persisted = metadata.get("cache_status") in {"hit", "partial_hit"}
        expected_count = len(coverage_sessions)
        observed_count = len(observed_sessions & set(coverage_sessions))
        if coverage_complete:
            gap_status = None
            provider_state = "ready"
        elif expected_session.replace("-", "") in missing_sessions:
            gap_status = "latest_expected_qfq_bar_missing"
            provider_state = "latest_bar_missing"
        else:
            gap_status = "qfq_history_incomplete"
            provider_state = "partial_local_history"
        public_contract = {
            key: value for key, value in raw_contract.items()
            if not str(key).startswith("_")
        }
        range_coverage = {
            "timeline_trusted": True,
            "expected_bar_count": expected_count,
            "observed_bar_count": observed_count,
            "coverage_status": "complete" if coverage_complete else "incomplete",
            "complete": coverage_complete,
            "missing_ranges": missing_sessions,
            "gap_status": gap_status,
            "timeline_source": "official_exchange_calendar",
            "timeline_version": schedule.get("version") if isinstance(schedule, dict) else None,
            "timeline_as_of": expected_session,
            "expected_latest_stock_session": latest_expected_stock_session_iso,
            "verified_suspended_session_count": len(coverage_suspensions),
            "verified_suspended_sessions": [
                datetime.datetime.strptime(day, "%Y%m%d").date().isoformat()
                for day in coverage_suspensions
            ],
            "requested_start": requested_start,
            "coverage_start": (
                datetime.datetime.strptime(coverage_start, "%Y%m%d").date().isoformat()
                if coverage_start else None
            ),
            "history_window_truncated": bool(
                coverage_start and coverage_start > requested_sessions[0]
            ),
            "provider_source": source_id,
            "provider_contract_version": raw_contract.get("provider_contract_version"),
            "provider_state": provider_state,
            "persisted": persisted,
            "latest_refreshed": latest_refreshed,
            "requested_ranges": [{"start": requested_start, "end": expected_session}],
            "resolved_ranges": [],
            "batch_ids": [ref["batch_id"] for ref in source_observation_refs if ref["batch_id"]],
        }
        received_at_values = [
            ref["received_at"] for ref in source_observation_refs if ref["received_at"]
        ]
        received_at = max(received_at_values) if received_at_values else None
        data_field_coverage = {
            field: sum(1 for row in records if row.get(field) is not None)
            for field in ("volume", "amount", "pct_chg")
        }
        message = (
            "已使用本地可追溯的前复权观测。"
            if coverage_complete and latest_refreshed and persisted and len(records) >= 30
            else (
                f"本地已有前复权行情（截至 {latest_date or '未知'}），"
                f"最近应有交易日为 {expected_session}；缺口或覆盖状态未满足当前研判准入，未按当前数据评分。"
            )
        )
        return {
            "code": code,
            "name": "",
            "period": period,
            "purpose": "current_review",
            "source": source_id,
            "source_id": source_id,
            "source_observation_refs": source_observation_refs,
            "source_observation_ref_by_trade_date": observation_ref_by_trade_date,
            "source_observation_batch_ids": range_coverage["batch_ids"],
            "market_input_ref": market_input_ref,
            "cache_status": metadata.get("cache_status") or "local_observation",
            "cache_source": "immutable_observation",
            "received_at": received_at,
            "data_received_at": received_at,
            "data_as_of": latest_date or None,
            "data_stale": not latest_refreshed,
            "price_adjustment": "qfq",
            "adjustment_contract": public_contract,
            "price_adjustment_evidence": basis_reference,
            "bar_timestamp_convention": "end",
            "data_field_coverage": data_field_coverage,
            "range_coverage": range_coverage,
            "range_fill_persisted": persisted,
            "range_latest_refreshed": latest_refreshed,
            "missing_ranges": missing_sessions,
            "gap_status": gap_status,
            "available": True,
            "records": records,
            "patterns": self._pattern_payload(records, code, ""),
            "operation": analyze_operations(records, period=period),
            "quote": None,
            "quoted": False,
            "quote_updated_at": None,
            "quote_overlay_applied": False,
            "provisional": False,
            "read_only": True,
            "message": message,
        }

    def _get_payload_impl(
        self,
        stock_code: str,
        period: str = 'daily',
        limit: int | str = 120,
        *,
        force_refresh: bool = False,
        purpose: str = "display_history",
        prefer_adjusted: bool = False,
        local_only: bool = False,
        observation_cutoff_at: str | None = None,
        expected_trade_date: str | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        purpose = validate_purpose(purpose)
        force_refresh = bool(force_refresh or purpose == "current_review")
        codes = normalize_stock_codes([stock_code])
        if not codes:
            return None, 'Invalid stock code'
        code = codes[0]
        normalized_limit = safe_int(limit, 120, minimum=30, maximum=500) or 120
        normalized_period = str(period or 'daily')
        prefer_adjusted = bool(
            prefer_adjusted
            and purpose == "display_history"
            and self._kline_frequency(normalized_period) == "1d"
        )

        if observation_cutoff_at is not None:
            # Batch-frozen reads bypass the mutable scheduled snapshot selector
            # and every provider path. The append-only observation resolver
            # filters source batches by the shared receipt cutoff.
            if (purpose != "current_review" or not local_only
                    or not isinstance(expected_trade_date, str)):
                return None, "batch_frozen_input_requires_local_current_review"
            local_qfq = self._local_qfq_current_review_payload(
                code, normalized_period, normalized_limit,
                observation_cutoff_at=observation_cutoff_at,
                expected_trade_date=expected_trade_date,
            )
            if local_qfq is not None:
                return local_qfq, None
            return {
                "code": code, "period": normalized_period, "purpose": purpose,
                "source": "none", "records": [], "available": False,
                "provisional": False, "read_only": True,
                "gap_status": "batch_frozen_input_missing",
                "message": "评分冻结时点前没有匹配的本地前复权输入；未在线回退。",
            }, None

        if prefer_adjusted:
            from data_store.official_calendar import prospective_target_session

            now = datetime.datetime.now(_TZ)
            target_session = prospective_target_session(now)
            local_qfq = self._local_qfq_current_review_payload(
                code, normalized_period, normalized_limit
            )
            if local_qfq and local_qfq.get("price_adjustment") == "qfq" and local_qfq.get("records"):
                return {
                    **local_qfq,
                    "purpose": purpose,
                    "forecast_target_session": target_session,
                    "next_session_after_data": prospective_target_session(now, after_date=local_qfq["data_as_of"]),
                }, None
            return {
                **(local_qfq or {}),
                "code": code, "name": "", "period": normalized_period,
                "purpose": purpose, "source": "none", "available": False,
                "data_stale": True, "price_adjustment": "unknown",
                "price_adjustment_required": "qfq", "records": [],
                "forecast_target_session": target_session,
                "gap_status": (local_qfq or {}).get("gap_status") or "verified_qfq_missing",
                "message": (local_qfq or {}).get("message") or "本地没有可核验的前复权日线。",
            }, None

        # The scheduled close-after collector is the primary daily input for
        # review/replay.  It is checked before any provider/cache path so a
        # completed local snapshot cannot be silently replaced by a later
        # online backfill.  Historical display/replay may show an unverified
        # legacy snapshot; current review still requires a ready snapshot for
        # today's session and otherwise returns an explicit unavailable state.
        if (self._kline_frequency(normalized_period) == "1d"
                and purpose in {"current_review", "historical_research"}):
            eod = read_scheduled_daily_history(code, limit=normalized_limit)
            if eod is not None:
                records = list(eod.get("records") or [])
                latest = str(eod.get("data_as_of") or "")
                from data_store.official_calendar import calendar_rows

                now = datetime.datetime.now(_TZ)
                try:
                    expected_session = _expected_latest_eod_session(now)
                except (OSError, ValueError, KeyError, TypeError):
                    expected_session = None
                latest_refreshed = expected_session is not None and latest == expected_session
                snapshot_adjustment_contract = eod.get("adjustment_contract")
                snapshot_basis_reference = (
                    snapshot_adjustment_contract.get("basis_reference")
                    if isinstance(snapshot_adjustment_contract, dict) else None
                )
                snapshot_qfq_verified = bool(
                    eod.get("adjustment_mode_verified") is True
                    and isinstance(snapshot_adjustment_contract, dict)
                    and snapshot_adjustment_contract.get("adjustment_mode") == "qfq"
                    and snapshot_adjustment_contract.get("basis_reference_status") == "known"
                    and isinstance(snapshot_basis_reference, str)
                    and snapshot_basis_reference.startswith("front_adjusted_as_of_")
                )
                snapshot_ready = (
                    eod.get("formal_usable_for_prediction") is True
                    and snapshot_qfq_verified
                )
                current_ready = snapshot_ready and latest_refreshed and len(records) >= 30
                coverage_status = "complete" if snapshot_ready else "unknown"
                range_coverage = {
                    "timeline_trusted": snapshot_ready,
                    "expected_bar_count": len(records),
                    "observed_bar_count": len(records),
                    "coverage_status": coverage_status,
                    "complete": snapshot_ready,
                    "missing_ranges": [],
                    "gap_status": None if snapshot_ready else "snapshot_manifest_not_ready",
                    "timeline_source": "eod_snapshot",
                    "timeline_version": "eod-snapshot-v1",
                    "timeline_as_of": latest or None,
                    "provider_source": "eod_snapshot",
                    "provider_state": "ready" if snapshot_ready else "unverified",
                    "persisted": True,
                    "latest_refreshed": latest_refreshed,
                    "requested_ranges": [],
                    "resolved_ranges": [],
                    "batch_ids": list(eod.get("snapshot_ids") or []),
                }
                base = {
                    "code": code,
                    "name": "",
                    "period": normalized_period,
                    "purpose": purpose,
                    "source": "eod_snapshot",
                    "source_id": eod.get("source_id"),
                    "source_snapshot_ids": list(eod.get("snapshot_ids") or []),
                    "source_snapshot_by_date": dict(eod.get("snapshot_by_date") or {}),
                    "source_snapshot_created_at_by_date": dict(eod.get("snapshot_created_at_by_date") or {}),
                    "source_snapshot_input_sha256_by_date": dict(
                        eod.get("snapshot_input_sha256_by_date") or {}
                    ),
                    "source_manifest_statuses": list(eod.get("manifest_statuses") or []),
                    "provenance_status": eod.get("provenance_status"),
                    "source_reconciliation_statuses": list(
                        eod.get("source_reconciliation_statuses") or []
                    ),
                    "data_field_coverage": {
                        field: sum(1 for row in records if row.get(field) is not None)
                        for field in ("volume", "amount", "pct_chg")
                    },
                    "cache_status": "daily_snapshot",
                    "cache_source": "eod_snapshot",
                    "received_at": records[-1].get("received_at") if records else None,
                    "data_received_at": records[-1].get("received_at") if records else None,
                    "data_as_of": latest or None,
                    "data_stale": not latest_refreshed,
                    "price_adjustment": (
                        eod.get("adjustment_mode")
                        if eod.get("adjustment_mode_verified") is True else "unknown"
                    ),
                    "adjustment_contract": (
                        dict(eod.get("adjustment_contract"))
                        if eod.get("adjustment_mode_verified") is True
                        and isinstance(eod.get("adjustment_contract"), dict) else None
                    ),
                    "adjustment_evidence_ref": (
                        dict(eod.get("adjustment_evidence_ref"))
                        if eod.get("adjustment_mode_verified") is True
                        and isinstance(eod.get("adjustment_evidence_ref"), dict) else None
                    ),
                    "price_adjustment_evidence": (
                        eod.get("adjustment_contract", {}).get("basis_reference")
                        if eod.get("adjustment_mode_verified") is True
                        and isinstance(eod.get("adjustment_contract"), dict) else None
                    ),
                    "bar_timestamp_convention": "end",
                    "range_coverage": range_coverage,
                    "range_fill_persisted": True,
                    "range_latest_refreshed": latest_refreshed,
                    "available": True,
                    "records": records,
                    "patterns": self._pattern_payload(records, code, ""),
                    "operation": analyze_operations(records, period=normalized_period),
                    "quote": None,
                    "quoted": False,
                    "quote_updated_at": None,
                    "quote_overlay_applied": False,
                    "provisional": False,
                    "read_only": True,
                    "message": "已优先使用定时收盘快照；该快照只读且按 manifest 追溯。",
                }
                if purpose == "current_review" and not current_ready:
                    local_qfq = self._local_qfq_current_review_payload(
                        code, normalized_period, normalized_limit
                    )
                    if local_qfq is not None:
                        return local_qfq, None
                    base.update({
                        "available": False,
                        "data_stale": True,
                        "records": [],
                        "message": (
                            "每日收盘快照尚未达到当前研判准入条件（需要 ready、最近交易日快照和至少30根日K）；"
                            "未回退到在线行情。"
                        ),
                    })
                return base, None

        if local_only:
            local_qfq = self._local_qfq_current_review_payload(
                code, normalized_period, normalized_limit
            )
            if local_qfq is not None:
                return local_qfq, None
            return {
                "code": code, "period": normalized_period, "purpose": purpose,
                "source": "eod_snapshot", "records": [], "available": False,
                "provisional": False, "read_only": True,
                "message": "本地收盘快照缺失；请等待定时采集补齐。",
                "gap_status": "scheduled_snapshot_missing",
            }, None

        timeline = self._trusted_bar_timeline(code, normalized_period, normalized_limit)
        cap = self._range_provider_capability

        def blocked_current_review(message: str, status: str) -> tuple[dict[str, Any], None]:
            coverage = {
                "timeline_trusted": timeline is not None,
                "expected_bar_count": len(timeline.keys) if timeline else None,
                "observed_bar_count": None,
                "missing_ranges": None,
                "coverage_status": "unknown",
                "complete": False,
                "gap_status": status,
                "timeline_source": timeline.source if timeline else None,
                "timeline_version": timeline.version if timeline else None,
                "provider_source": cap.source if isinstance(cap, RangeProviderCapability) else None,
                "provider_contract_version": cap.contract_version if isinstance(cap, RangeProviderCapability) else None,
                "provider_state": status,
                "persisted": False,
                "coverage_record_persisted": False,
                "latest_refreshed": False,
                "requested_ranges": [],
                "resolved_ranges": [],
                "batch_ids": [],
            }
            source_key = coverage["provider_source"] or "none"
            try:
                kline_cache_repo.set_range_coverage(
                    code, self.period_to_sina_scale(normalized_period), coverage, source=source_key
                )
                coverage["coverage_record_persisted"] = True
            except Exception as exc:
                print(f"K-line blocked-review metadata write failed for {code}/{normalized_period}: {exc}")
            return {
                "code": code, "name": "", "period": normalized_period,
                "purpose": purpose, "source": "none", "available": False,
                "permission_state": "unknown_or_denied" if status == "blocked_source_rights" else "unknown",
                "data_stale": True, "records": [], "missing_ranges": None,
                "gap_status": status, "range_coverage": coverage,
                "range_fill_persisted": False,
                "coverage": {"expected_bar_count": coverage["expected_bar_count"],
                             "observed_bar_count": None, "completeness": "unknown", "complete": False},
                "message": message,
            }, None

        if purpose == "current_review":
            if timeline is None:
                return blocked_current_review(
                    "缺少可信的已完成分钟 K 时间线；未请求或使用行情数据。",
                    "unknown_expected_timeline",
                )
            if not isinstance(cap, RangeProviderCapability) or cap.source not in {"sina", "efinance"}:
                return blocked_current_review(
                    "没有声明支持区间与分页补取的 K 线来源；未请求或使用行情数据。",
                    "blocked_no_range_capability",
                )
            if not self._range_capability_ready(normalized_period, cap.source):
                return blocked_current_review(
                    "来源未提供完整的区间/分页能力声明；未请求行情数据。",
                    "blocked_provider_capability_incomplete",
                )
            if not source_is_allowed(
                self._source_policy,
                source=cap.source,
                use="fetch_and_cache",
                purpose=purpose,
                dataset=f"ohlcv:{self._kline_frequency(normalized_period)}",
            ):
                return blocked_current_review(
                    "该分钟 K 数据未达到当前研判输入条件；未读取本地缓存或请求行情源。",
                    "blocked_source_rights",
                )

        def range_metadata(
            records: list[dict[str, Any]],
            cache_meta: dict[str, Any],
            *,
            adjustment: str | None = None,
        ) -> dict[str, Any]:
            return self._range_metadata(
                records,
                cache_meta,
                normalized_limit,
                stock_code=code,
                period=normalized_period,
                purpose=purpose,
                adjustment=adjustment,
            )

        sina_records: list[dict[str, Any]] = []
        sina_cache_meta: dict[str, Any] = {}
        sina_error: str | None = None
        sina_allowed = source_is_allowed(
            self._source_policy, source="sina", use="fetch_and_cache",
            purpose=purpose, dataset=f"ohlcv:{normalized_period}",
        ) and (purpose != "current_review" or cap.source == "sina")
        if sina_allowed:
            try:
                sina_records, sina_cache_meta = self._fetch_sina_kline_cached(
                    code, normalized_period, normalized_limit, force_refresh=force_refresh,
                    purpose=purpose, source_policy=self._source_policy,
                    timeline=timeline if cap and cap.source == "sina" else None,
                )
            except Exception as exc:
                sina_error = str(exc)
        else:
            sina_cache_meta = {"cache_status": "permission_blocked", "data_stale": True}

        # A live quote is a display overlay for a forming daily candle only.
        # Mutating a completed minute/research bar invalidates its stored batch
        # hash and leaks later prices into frozen prediction inputs.
        quote_allowed = (
            purpose == "display_history"
            and self._kline_frequency(normalized_period) == "1d"
        ) and source_is_allowed(
            self._source_policy, source="quote_provider", use="fetch_and_cache",
            purpose=purpose, dataset="quote:realtime",
        )

        if (
            sina_records
            and not sina_cache_meta.get('data_stale')
            and not prefer_adjusted
            and (
                purpose != "current_review"
                or (
                    sina_cache_meta.get("range_coverage", {}).get("complete") is True
                    and sina_cache_meta.get("range_fill_persisted") is True
                    and sina_cache_meta.get("range_latest_refreshed") is True
                )
            )
        ):
            quote_block = self._overlay_realtime(sina_records, code) if quote_allowed else None
            name = (quote_block or {}).get('name') or ''
            return {
                'code': code,
                'name': name,
                'period': normalized_period,
                'purpose': purpose,
                'source': 'sina',
                **sina_cache_meta,
                # A single empirical sample cannot establish a provider-wide
                # timestamp contract. Keep capture/forecast admission closed
                # until an authoritative source contract is verified.
                'bar_timestamp_convention': 'unknown',
                'available': True,
                'records': sina_records,
                'patterns': self._pattern_payload(sina_records, code, name),
                'operation': analyze_operations(sina_records, period=normalized_period),
                'quote': quote_block,
                'quoted': bool(quote_block),
                'quote_updated_at': quote_block['updated_at'] if quote_block else None,
                **range_metadata(sina_records, sina_cache_meta),
            }, None

        efinance_allowed = source_is_allowed(
            self._source_policy, source="efinance", use="fetch_and_cache",
            purpose=purpose, dataset=f"ohlcv:{normalized_period}",
        ) and (purpose != "current_review" or cap.source == "efinance")
        efinance_records: list[dict[str, Any]] = []
        efinance_cache_meta: dict[str, Any] = {}
        if efinance_allowed:
            try:
                efinance_records, efinance_cache_meta = self._fetch_efinance_kline_cached(
                    code, normalized_period, normalized_limit, force_refresh=force_refresh,
                    purpose=purpose, source_policy=self._source_policy,
                    timeline=timeline if cap and cap.source == "efinance" else None,
                )
            except Exception as exc:  # noqa: BLE001 — a backup source must never break the route
                print(f"efinance K-line fallback failed for {code}: {exc}")
        else:
            efinance_cache_meta = {"cache_status": "permission_blocked", "data_stale": True}
        if purpose == "current_review" and not efinance_records and not sina_records:
            selected_meta = sina_cache_meta if cap.source == "sina" else efinance_cache_meta
            return {
                "code": code, "name": "", "period": normalized_period,
                "purpose": purpose, "source": cap.source,
                "available": False, "data_stale": True, "records": [],
                **selected_meta,
                **range_metadata([], selected_meta),
                "message": "分钟 K 缺口、最新 bar 刷新或持久化尚未完成，已停止当前研判。",
            }, None
        if (
            efinance_records
            and not efinance_cache_meta.get('data_stale')
            and (
                purpose != "current_review"
                or (
                    efinance_cache_meta.get("range_coverage", {}).get("complete") is True
                    and efinance_cache_meta.get("range_fill_persisted") is True
                    and efinance_cache_meta.get("range_latest_refreshed") is True
                )
            )
        ):
            quote_block = self._overlay_realtime(efinance_records, code) if quote_allowed else None
            name = (quote_block or {}).get('name') or ''
            return {
                'code': code,
                'name': name,
                'period': normalized_period,
                'purpose': purpose,
                'source': 'efinance',
                **efinance_cache_meta,
                'bar_timestamp_convention': 'unknown',
                'available': True,
                'records': efinance_records,
                'patterns': self._pattern_payload(efinance_records, code, name),
                'operation': analyze_operations(efinance_records, period=normalized_period),
                'quote': quote_block,
                'quoted': bool(quote_block),
                'quote_updated_at': quote_block['updated_at'] if quote_block else None,
                **range_metadata(efinance_records, efinance_cache_meta),
                'price_adjustment': 'qfq',
                'price_adjustment_evidence': 'efinance.stock.get_quote_history(fqt=1)',
            }, None

        if efinance_records:
            if purpose == "current_review":
                return {
                    'code': code, 'name': '', 'period': normalized_period,
                    'purpose': purpose, 'source': 'efinance:stale-cache',
                    'cache_status': efinance_cache_meta.get('cache_status'),
                    'cache_age_seconds': efinance_cache_meta.get('cache_age_seconds'),
                    'cache_source': 'efinance', 'received_at': efinance_cache_meta.get('received_at'),
                    'data_stale': True, 'available': False, 'records': [],
                    'message': '当前研判要求新鲜在线K线；缓存数据已过期，已拒绝作为研判输入。',
                    **range_metadata([], efinance_cache_meta),
                }, None
            quote_block = self._overlay_realtime(efinance_records, code) if quote_allowed else None
            name = (quote_block or {}).get('name') or ''
            return {
                'code': code,
                'name': name,
                'period': normalized_period,
                'purpose': purpose,
                'source': 'efinance:stale-cache',
                **efinance_cache_meta,
                'bar_timestamp_convention': 'unknown',
                'available': True,
                'records': efinance_records,
                'patterns': self._pattern_payload(efinance_records, code, name),
                'operation': analyze_operations(efinance_records, period=normalized_period),
                'quote': quote_block,
                'quoted': bool(quote_block),
                'quote_updated_at': quote_block['updated_at'] if quote_block else None,
                'message': '在线行情暂不可用，当前展示缓存行情；请留意数据更新时间。',
                **range_metadata(efinance_records, efinance_cache_meta),
                'price_adjustment': 'qfq',
                'price_adjustment_evidence': 'efinance.stock.get_quote_history(fqt=1)',
            }, None

        if sina_records:
            if purpose == "current_review":
                return {
                    'code': code, 'name': '', 'period': normalized_period,
                    'purpose': purpose, 'source': 'sina:stale-cache',
                    'cache_status': sina_cache_meta.get('cache_status'),
                    'cache_age_seconds': sina_cache_meta.get('cache_age_seconds'),
                    'cache_source': 'sina', 'received_at': sina_cache_meta.get('received_at'),
                    'data_stale': True, 'available': False, 'records': [],
                    'message': '当前研判要求新鲜在线K线；缓存数据已过期，已拒绝作为研判输入。',
                    **range_metadata([], sina_cache_meta),
                }, None
            quote_block = self._overlay_realtime(sina_records, code) if quote_allowed else None
            name = (quote_block or {}).get('name') or ''
            return {
                'code': code,
                'name': name,
                'period': normalized_period,
                'purpose': purpose,
                'source': 'sina:stale-cache',
                **sina_cache_meta,
                'bar_timestamp_convention': 'unknown',
                'available': True,
                'records': sina_records,
                'patterns': self._pattern_payload(sina_records, code, name),
                'operation': analyze_operations(sina_records, period=normalized_period),
                'quote': quote_block,
                'quoted': bool(quote_block),
                'quote_updated_at': quote_block['updated_at'] if quote_block else None,
                'message': '在线行情暂不可用，当前展示缓存行情；请留意数据更新时间。',
                **range_metadata(sina_records, sina_cache_meta),
            }, None

        local_allowed = source_is_allowed(
            self._source_policy, source="ohlcv_local_files", use="cache_read",
            purpose=purpose, dataset=f"ohlcv:{normalized_period}",
        )
        local_records, local_source = (
            self.load_local_kline(code, normalized_period, normalized_limit) if local_allowed else ([], None)
        )
        if local_records:
            if purpose == "current_review":
                return {
                    'code': code, 'name': '', 'period': normalized_period,
                    'purpose': purpose, 'source': f'local:{local_source}',
                    'cache_status': 'local_fallback', 'cache_source': 'local',
                    'received_at': _received_at(), 'data_stale': True,
                    'available': False, 'records': [],
                    'message': '当前研判要求新鲜在线K线；本地历史缓存已拒绝作为研判输入。',
                    **range_metadata([], {"cache_status": "local_fallback", "received_at": _received_at()}),
                }, None
            quote_block = self._overlay_realtime(local_records, code) if quote_allowed else None
            name = (quote_block or {}).get('name') or ''
            return {
                'code': code,
                'name': name,
                'period': normalized_period,
                'purpose': purpose,
                'source': f'local:{local_source}',
                'cache_status': 'local_fallback',
                'cache_source': 'local',
                'received_at': _received_at(),
                'data_stale': True,
                'available': True,
                'records': local_records,
                'patterns': self._pattern_payload(local_records, code, name),
                'operation': analyze_operations(local_records, period=normalized_period),
                'quote': quote_block,
                'quoted': bool(quote_block),
                'quote_updated_at': quote_block['updated_at'] if quote_block else None,
                'message': 'Sina / efinance 在线行情暂不可用，已使用本地缓存数据（可能不是最新）。',
                **range_metadata(local_records, {"cache_status": "local_fallback", "received_at": _received_at()}),
            }, None

        if sina_error:
            return {
                'code': code,
                'name': '',
                'period': normalized_period,
                'source': 'sina+efinance',
                'available': False,
                'records': [],
                'message': '暂无K线数据：Sina 与 efinance 均未取得数据，本地也没有该股票缓存。',
                'detail': sina_error,
                **range_metadata([], {"cache_status": "miss", "received_at": None}),
            }, None

        if not sina_allowed and not efinance_allowed and not local_allowed:
            return {
                'code': code, 'name': '', 'period': normalized_period, 'purpose': purpose,
                'source': 'none', 'available': False, 'data_stale': True, 'records': [],
                'message': '当前没有可展示的日线记录；请检查本地缓存、来源配置和请求日期范围。',
                **range_metadata([], {"cache_status": "permission_blocked", "received_at": None}),
            }, None

        return {
            'code': code,
            'name': '',
            'period': normalized_period,
            'source': 'sina+efinance',
            'available': False,
            'records': [],
            'message': '暂无K线数据：Sina 与 efinance 均未返回记录，本地也没有该股票缓存。',
            **range_metadata([], {"cache_status": "miss", "received_at": None}),
        }, None

