# data_store/akshare_adapter.py
"""统一 akshare 取数适配器（fallback / 限流 / 熔断）。

provider 层不直接 import akshare —— 通过 AkshareAdapter.fetch(key, *args, **kwargs)。
失败时按 FALLBACK_CHAINS[key] 依次试，全失败抛 AkshareUnavailable，并对该 key
开启 5 分钟熔断窗口。
"""
from __future__ import annotations

import logging
import re
import time
from datetime import date, timedelta
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import pandas as pd
import requests
from data_store.network_environment import clear_invalid_sslkeylogfile

logger = logging.getLogger(__name__)


class AkshareUnavailable(RuntimeError):
    """所有 fallback 源均失败 / 熔断窗口内。"""


@dataclass
class _BreakerState:
    opened_at: float = 0.0


# 瞬时网络/代理错误标记：这类失败下一秒可能就恢复（如系统代理 Clash 抖动），
# 不应像真正的接口/数据错误那样一次失败就黑掉数据源 5 分钟。
_TRANSIENT_MARKERS = (
    "proxy", "connection", "timeout", "timed out", "remotedisconnected",
    "max retries", "connection reset", "broken pipe", "temporarily",
    "ssl", "newconnectionerror", "connectionreset",
)


def _is_transient(exc: BaseException | None) -> bool:
    """是否为可立即重试的瞬时网络/代理错误（区别于真正的数据/接口错误）。"""
    if exc is None:
        return False
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(marker in text for marker in _TRANSIENT_MARKERS)


def _is_rate_limited(exc: BaseException | None) -> bool:
    """识别上游明确限流，避免对同一接口立即重试并加重封禁。"""
    if exc is None:
        return False
    text = f"{type(exc).__name__}: {exc}".lower()
    markers = (
        "429", "too many requests", "rate limit", "rate_limit", "ratelimit",
        "too frequent", "请求过多", "请求频繁", "访问频繁", "限流",
    )
    return any(marker in text for marker in markers)


def _now() -> float:
    return time.time()


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _default_client_factory():
    import akshare as ak
    return ak


class AkshareAdapter:
    """单一 akshare 取数入口。"""

    FALLBACK_CHAINS: dict[str, list[str]] = {
        "lhb_detail":   ["stock_lhb_detail_em", "stock_lhb_detail_daily_sina"],
        "lhb_jgmm":    ["stock_lhb_jgmmtj_em"],
        "hsgt_hold":    ["stock_hsgt_individual_em", "stock_hsgt_hold_stock_em"],
        "top10_float":  ["stock_circulate_stock_holder", "stock_main_stock_holder"],
        "gdhs":         ["stock_zh_a_gdhs_detail_em", "stock_zh_a_gdhs"],
        "jgdy":         ["stock_jgdy_detail_em"],
        # Eastmoney's public survey endpoint supports SECURITY_CODE filtering;
        # AkShare's market-wide wrapper does not and can paginate thousands of
        # pages for a single-stock review.
        "jgdy_stock":   ["__eastmoney_jgdy_stock"],
        "fund_hold":    ["stock_report_fund_hold_detail"],
        "fund_stock_holder": ["stock_fund_stock_holder"],
        "cyq":          ["stock_cyq_em"],
        "minute":       ["stock_zh_a_minute", "stock_zh_a_hist_min_em"],
    }

    def __init__(
        self,
        client_factory: Callable[[], object] | None = None,
        rate_limit_per_min: int = 30,
        breaker_cooldown_sec: int = 300,
        retry_per_source: int = 2,
        transient_breaker_threshold: int = 3,
    ):
        self._client_factory = client_factory or _default_client_factory
        self._client = None
        self._rate_limit = rate_limit_per_min
        self._call_times: deque[float] = deque(maxlen=rate_limit_per_min)
        self._cooldown = breaker_cooldown_sec
        self._breakers: dict[str, _BreakerState] = {}
        self._retries = retry_per_source
        # 瞬时失败需连续累计到该阈值才熔断（单次代理抖动不黑数据源）
        self._transient_threshold = max(1, transient_breaker_threshold)
        self._transient_fails: dict[str, int] = {}

    def fetch(self, key: str, *args, **kwargs) -> pd.DataFrame:
        """按 key 查找 fallback chain 并依次尝试取数。"""
        if key not in self.FALLBACK_CHAINS:
            raise KeyError(f"AkshareAdapter: unknown key '{key}'")

        if self._is_breaker_open(key):
            raise AkshareUnavailable(f"circuit breaker open for {key}")

        clear_invalid_sslkeylogfile()

        self._throttle()

        last_err: Exception | None = None
        for fn_name in self.FALLBACK_CHAINS[key]:
            for attempt in range(self._retries):
                try:
                    if fn_name == "__eastmoney_jgdy_stock":
                        df = self._fetch_eastmoney_jgdy_stock(*args, **kwargs)
                    else:
                        if self._client is None:
                            try:
                                self._client = self._client_factory()
                            except ImportError as exc:
                                self._open_breaker(key)
                                raise AkshareUnavailable(
                                    f"akshare not installed: {exc}"
                                ) from exc
                        fn = getattr(self._client, fn_name)
                        df = fn(*args, **kwargs)
                    if df is None or (isinstance(df, pd.DataFrame) and df.empty):
                        if key == "jgdy_stock" and isinstance(df, pd.DataFrame):
                            # A successful, code-filtered empty response is a
                            # verified absence for this query window.
                            self._transient_fails[key] = 0
                            return df
                        last_err = RuntimeError(f"{fn_name} returned empty")
                        continue
                    self._transient_fails[key] = 0  # 成功 -> 清零瞬时失败计数
                    return df
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    logger.warning(
                        "akshare %s attempt %d failed: %s",
                        fn_name, attempt + 1, exc,
                    )
                    if _is_rate_limited(exc):
                        # Skip further attempts for this endpoint. A separate
                        # fallback provider may still work, but an immediate
                        # retry against the limited endpoint only adds load.
                        break
                    if attempt < self._retries - 1:
                        _sleep(2 ** attempt)

        # 瞬时网络/代理错误：连续累计到阈值才熔断；真正的接口/数据错误立即熔断。
        if _is_transient(last_err):
            self._transient_fails[key] = self._transient_fails.get(key, 0) + 1
            if self._transient_fails[key] >= self._transient_threshold:
                self._open_breaker(key)
        else:
            self._open_breaker(key)
        raise AkshareUnavailable(
            f"all sources failed for {key}: {last_err}"
        ) from last_err

    def _fetch_eastmoney_jgdy_stock(
        self, ts_code: str, *, start_date: str | None = None,
    ) -> pd.DataFrame:
        """Fetch Eastmoney institutional-survey rows for one stock, not all A shares.

        The AkShare wrapper paginates the full market by receive date. The
        Eastmoney endpoint accepts a security-code filter; this adapter fetches
        only that security, then applies the requested start date locally.
        Raw vendor columns are returned for provider-level normalization.
        """
        digits = re.sub(r"\D", "", str(ts_code))
        if len(digits) != 6:
            raise ValueError(f"invalid stock code for jgdy_stock: {ts_code!r}")

        columns = (
            "SECUCODE,SECURITY_CODE,SECURITY_NAME_ABBR,NOTICE_DATE,RECEIVE_START_DATE,"
            "RECEIVE_OBJECT,RECEIVE_PLACE,RECEIVE_WAY_EXPLAIN,INVESTIGATORS,RECEPTIONIST,ORG_TYPE"
        )
        filter_parts = [f'(IS_SOURCE="1")', f'(SECURITY_CODE="{digits}")']
        start_text = None
        if start_date:
            start_text = re.sub(r"\D", "", str(start_date))
            if len(start_text) != 8:
                raise ValueError(f"invalid jgdy start_date: {start_date!r}")
            # The upstream report uses a strict greater-than date predicate.
            # Shift the requested inclusive start back one calendar day.
            start_day = date.fromisoformat(
                f"{start_text[:4]}-{start_text[4:6]}-{start_text[6:8]}"
            )
            lower_bound = (start_day - timedelta(days=1)).isoformat()
            filter_parts.append(f"(RECEIVE_START_DATE>'{lower_bound}')")

        params = {
            "sortColumns": "NOTICE_DATE,RECEIVE_START_DATE,SECURITY_CODE,NUMBERNEW",
            "sortTypes": "-1,-1,1,-1",
            "pageSize": "50",
            "pageNumber": "1",
            "reportName": "RPT_ORG_SURVEY",
            "columns": columns,
            "quoteType": "0",
            "source": "WEB",
            "client": "WEB",
            # Keep the source's published IS_SOURCE=1 scope and use server-side
            # code/date predicates to avoid paging years of unrelated history.
            "filter": "".join(filter_parts),
        }
        url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
        session = requests.Session()
        try:
            response = session.get(url, params=params, timeout=15)
            response.raise_for_status()
            payload = response.json()
            result = payload.get("result") or {}
            if payload.get("success") is not True:
                if (payload.get("code") == 9201
                        and str(payload.get("message") or "").strip() == "返回数据为空"):
                    # Eastmoney uses a non-zero response code for a valid query
                    # with no matching rows. Preserve that as a verified-empty
                    # result rather than opening the circuit breaker.
                    return pd.DataFrame(columns=columns.split(","))
                raise RuntimeError(
                    f"Eastmoney jgdy query failed: {payload.get('message') or payload.get('code') or 'unknown'}"
                )
            page_count = int(result.get("pages") or 0)
            if page_count > 100:
                raise RuntimeError(f"Eastmoney jgdy stock page count unreasonable: {page_count}")
            rows = list(result.get("data") or [])
            if page_count == 0 and not rows:
                return pd.DataFrame(columns=columns.split(","))
            for page in range(2, page_count + 1):
                self._throttle()
                page_params = {**params, "pageNumber": str(page)}
                response = session.get(url, params=page_params, timeout=15)
                response.raise_for_status()
                page_payload = response.json()
                page_result = page_payload.get("result") or {}
                if page_payload.get("success") is not True:
                    raise RuntimeError(
                        f"Eastmoney jgdy page {page} failed: "
                        f"{page_payload.get('message') or page_payload.get('code') or 'unknown'}"
                    )
                rows.extend(page_result.get("data") or [])
        finally:
            session.close()

        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        if "SECURITY_CODE" not in frame.columns or "RECEIVE_START_DATE" not in frame.columns:
            raise RuntimeError("Eastmoney jgdy response missing code/date columns")
        frame = frame[frame["SECURITY_CODE"].astype(str).str.zfill(6) == digits].copy()
        if start_text:
            dates = pd.to_datetime(frame["RECEIVE_START_DATE"], errors="coerce")
            frame = frame[dates.dt.strftime("%Y%m%d") >= start_text]
        return frame.reset_index(drop=True)

    def _throttle(self) -> None:
        """滑动窗口限流：每分钟最多 rate_limit_per_min 次调用。"""
        now = _now()
        while self._call_times and now - self._call_times[0] > 60:
            self._call_times.popleft()
        if len(self._call_times) >= self._rate_limit:
            wait = 60 - (now - self._call_times[0]) + 0.01
            if wait > 0:
                logger.info("AkshareAdapter throttle sleep %.2fs", wait)
                _sleep(wait)
        self._call_times.append(_now())

    def _is_breaker_open(self, key: str) -> bool:
        """检查 key 的熔断器是否处于打开状态。"""
        state = self._breakers.get(key)
        if not state:
            return False
        if _now() - state.opened_at < self._cooldown:
            return True
        del self._breakers[key]
        return False

    def _open_breaker(self, key: str) -> None:
        """打开 key 的熔断器。"""
        self._breakers[key] = _BreakerState(opened_at=_now())
        self._transient_fails[key] = 0  # 熔断后清零，冷却结束重新计数
        logger.warning("AkshareAdapter breaker opened for %s", key)
