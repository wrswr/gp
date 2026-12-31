# data_store/akshare_adapter.py
"""统一 akshare 取数适配器（fallback / 限流 / 熔断）。

provider 层不直接 import akshare —— 通过 AkshareAdapter.fetch(key, *args, **kwargs)。
失败时按 FALLBACK_CHAINS[key] 依次试，全失败抛 AkshareUnavailable，并对该 key
开启 5 分钟熔断窗口。
"""
from __future__ import annotations

import logging
import hashlib
import json
import importlib
import multiprocessing
import os
import pickle
import re
import socket
import threading
import tempfile
import time
from datetime import date, timedelta
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import pandas as pd
import requests
from data_store.network_environment import clear_invalid_sslkeylogfile

logger = logging.getLogger(__name__)
EASTMONEY_JGDY_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
DEFAULT_TOTAL_TIMEOUT_SECONDS = 45.0
_SDK_PROCESS_LIMIT = 4
_SDK_PROCESS_SEMAPHORE = threading.BoundedSemaphore(_SDK_PROCESS_LIMIT)


class AkshareUnavailable(RuntimeError):
    """所有 fallback 源均失败 / 熔断窗口内。"""


class AkshareDeadlineExceeded(AkshareUnavailable):
    """A bounded request exhausted its absolute wall-clock budget."""


def _isolated_provider_call(module_name, function_name, args, kwargs, result_path, error_path):
    """Spawn target for provider calls whose SDK exposes no transport timeout."""
    try:
        module = importlib.import_module(module_name)
        value = getattr(module, function_name)(*args, **kwargs)
        with open(result_path, "wb") as stream:
            pickle.dump(value, stream, protocol=pickle.HIGHEST_PROTOCOL)
    except BaseException as exc:  # noqa: BLE001 - serialize child failure for parent
        try:
            with open(error_path, "w", encoding="utf-8") as stream:
                stream.write(f"{type(exc).__name__}: {str(exc)[:500]}")
        except OSError:
            pass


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

    def fetch(
        self, key: str, *args, deadline_at: float | None = None,
        total_timeout_seconds: float | None = None, **kwargs,
    ) -> pd.DataFrame:
        """按 key 查找 fallback chain 并依次尝试取数。"""
        if key not in self.FALLBACK_CHAINS:
            raise KeyError(f"AkshareAdapter: unknown key '{key}'")

        if total_timeout_seconds is None and deadline_at is None:
            total_timeout_seconds = DEFAULT_TOTAL_TIMEOUT_SECONDS
        if total_timeout_seconds is not None:
            try:
                budget = float(total_timeout_seconds)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("total_timeout_seconds must be positive and finite") from exc
            if not (0 < budget < float("inf")):
                raise ValueError("total_timeout_seconds must be positive and finite")
            computed_deadline = time.monotonic() + budget
            deadline_at = min(deadline_at, computed_deadline) if deadline_at is not None else computed_deadline

        if self._is_breaker_open(key):
            raise AkshareUnavailable(f"circuit breaker open for {key}")

        clear_invalid_sslkeylogfile()

        self._throttle(deadline_at=deadline_at)

        last_err: Exception | None = None
        for fn_name in self.FALLBACK_CHAINS[key]:
            for attempt in range(self._retries):
                try:
                    self._check_deadline(deadline_at, f"before {fn_name}")
                    if fn_name == "__eastmoney_jgdy_stock":
                        df = self._fetch_eastmoney_jgdy_stock(
                            *args, deadline_at=deadline_at, **kwargs,
                        )
                    else:
                        if self._client_factory is _default_client_factory:
                            df = self._call_default_provider_isolated(
                                fn_name, args, kwargs, deadline_at,
                            )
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
                    self._check_deadline(deadline_at, f"after {fn_name}")
                    if df is None or (isinstance(df, pd.DataFrame) and df.empty):
                        if key == "jgdy_stock" and isinstance(df, pd.DataFrame):
                            # A successful, code-filtered empty response is a
                            # verified absence for this query window.
                            self._transient_fails[key] = 0
                            return df
                        last_err = RuntimeError(f"{fn_name} returned empty")
                        # Empty means this source returned no new usable rows;
                        # don't repeat the same empty request. Try the next
                        # configured provider once, then fail closed.
                        break
                    self._transient_fails[key] = 0  # 成功 -> 清零瞬时失败计数
                    return df
                except Exception as exc:  # noqa: BLE001
                    if isinstance(exc, AkshareDeadlineExceeded):
                        raise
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
                        delay = float(2 ** attempt)
                        if deadline_at is not None and time.monotonic() + delay >= deadline_at:
                            raise AkshareDeadlineExceeded(
                                f"request budget exhausted before retrying {fn_name}"
                            ) from exc
                        _sleep(delay)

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
        deadline_at: float | None = None,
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
        url = EASTMONEY_JGDY_URL
        session = requests.Session()
        try:
            response = self._get_before_deadline(session, url, params, deadline_at, "page 1")
            response.raise_for_status()
            payload = self._response_json(response, deadline_at, "page 1")
            if not isinstance(payload, dict):
                raise RuntimeError("Eastmoney jgdy response is not an object")
            result = payload.get("result") or {}
            if not isinstance(result, dict):
                raise RuntimeError("Eastmoney jgdy response result is not an object")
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
            try:
                page_count = int(result.get("pages") or 0)
            except (TypeError, ValueError, OverflowError) as exc:
                raise RuntimeError("Eastmoney jgdy response page count is invalid") from exc
            if page_count > 100:
                raise RuntimeError(f"Eastmoney jgdy stock page count unreasonable: {page_count}")
            first_rows = result.get("data")
            if first_rows is not None and not isinstance(first_rows, list):
                raise RuntimeError("Eastmoney jgdy response data is not a list")
            rows = list(first_rows or [])
            if page_count > 1 and not rows:
                raise RuntimeError("Eastmoney jgdy page 1 is empty before remaining pages")
            if any(not isinstance(row, dict) for row in rows):
                raise RuntimeError("Eastmoney jgdy page 1 contains a malformed row")
            page_fingerprints = {
                hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
            } if rows else set()
            row_fingerprints = {
                hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
                for row in rows
            }
            if page_count == 0 and not rows:
                return pd.DataFrame(columns=columns.split(","))
            for page in range(2, page_count + 1):
                self._throttle(deadline_at=deadline_at)
                page_params = {**params, "pageNumber": str(page)}
                response = self._get_before_deadline(
                    session, url, page_params, deadline_at, f"page {page}",
                )
                response.raise_for_status()
                page_payload = self._response_json(response, deadline_at, f"page {page}")
                if not isinstance(page_payload, dict):
                    raise RuntimeError(f"Eastmoney jgdy page {page} is not an object")
                page_result = page_payload.get("result") or {}
                if not isinstance(page_result, dict):
                    raise RuntimeError(f"Eastmoney jgdy page {page} result is not an object")
                if page_payload.get("success") is not True:
                    raise RuntimeError(
                        f"Eastmoney jgdy page {page} failed: "
                        f"{page_payload.get('message') or page_payload.get('code') or 'unknown'}"
                    )
                try:
                    page_total = int(page_result.get("pages"))
                except (TypeError, ValueError, OverflowError) as exc:
                    raise RuntimeError(f"Eastmoney jgdy page {page} has no valid page total") from exc
                if page_total != page_count:
                    raise RuntimeError(f"Eastmoney jgdy page total changed at page {page}")
                page_rows = page_result.get("data")
                if not isinstance(page_rows, list) or not page_rows:
                    raise RuntimeError(f"Eastmoney jgdy page {page} is empty or malformed")
                if any(not isinstance(row, dict) for row in page_rows):
                    raise RuntimeError(f"Eastmoney jgdy page {page} contains a malformed row")
                page_fingerprint = hashlib.sha256(
                    json.dumps(page_rows, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
                ).hexdigest()
                if page_fingerprint in page_fingerprints:
                    raise RuntimeError(f"Eastmoney jgdy duplicate page {page}; pagination made no progress")
                page_fingerprints.add(page_fingerprint)
                page_row_fingerprints = [
                    hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
                    for row in page_rows
                ]
                if any(item in row_fingerprints for item in page_row_fingerprints):
                    raise RuntimeError(f"Eastmoney jgdy duplicate record across pages at page {page}")
                row_fingerprints.update(page_row_fingerprints)
                rows.extend(page_rows)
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

    @staticmethod
    def _check_deadline(deadline_at: float | None, stage: str) -> None:
        if deadline_at is not None and time.monotonic() >= deadline_at:
            raise AkshareDeadlineExceeded(f"request budget exhausted {stage}")

    @staticmethod
    def _call_default_provider_isolated(
        fn_name, args, kwargs, deadline_at, *, module_name="akshare",
    ):
        """Run a default synchronous AkShare method in a killable child process.

        AkShare's public wrappers often do not pass a timeout to requests. A
        process boundary lets the parent terminate a truly blocked request and
        also prevents orphan worker threads or locks after the request ends.
        """
        AkshareAdapter._check_deadline(deadline_at, f"before isolated provider {fn_name}")
        remaining = deadline_at - time.monotonic() if deadline_at is not None else DEFAULT_TOTAL_TIMEOUT_SECONDS
        if not _SDK_PROCESS_SEMAPHORE.acquire(timeout=max(0.0, remaining)):
            raise AkshareDeadlineExceeded("request budget exhausted waiting for provider process capacity")
        process = None
        try:
            with tempfile.TemporaryDirectory(prefix="lumo-akshare-call-") as tmp:
                result_path = f"{tmp}/result.pkl"
                error_path = f"{tmp}/error.txt"
                context = multiprocessing.get_context("spawn")
                process = context.Process(
                    target=_isolated_provider_call,
                    args=(module_name, fn_name, args, kwargs, result_path, error_path),
                    daemon=True,
                )
                process.start()
                remaining = deadline_at - time.monotonic() if deadline_at is not None else DEFAULT_TOTAL_TIMEOUT_SECONDS
                if remaining > 0:
                    process.join(remaining)
                if process.is_alive():
                    process.terminate()
                    process.join(0.25)
                    if process.is_alive() and callable(getattr(process, "kill", None)):
                        process.kill()
                        process.join(0.25)
                    raise AkshareDeadlineExceeded(
                        f"request budget exhausted; isolated provider {fn_name} terminated"
                    )
                AkshareAdapter._check_deadline(deadline_at, f"after isolated provider {fn_name}")
                if process.exitcode != 0 or not os.path.exists(result_path):
                    detail = "provider subprocess exited without a result"
                    if os.path.exists(error_path):
                        try:
                            with open(error_path, "r", encoding="utf-8") as err_fh:
                                detail = err_fh.read()[:500]
                        except OSError:
                            pass
                    raise RuntimeError(detail)
                with open(result_path, "rb") as stream:
                    return pickle.load(stream)
        finally:
            if process is not None and process.pid is not None and process.is_alive():
                process.terminate()
                process.join(0.25)
                if process.is_alive() and callable(getattr(process, "kill", None)):
                    process.kill()
                    process.join(0.25)
            if process is not None and process.pid is not None:
                try:
                    process.close()
                except ValueError:
                    pass
            _SDK_PROCESS_SEMAPHORE.release()

    def _get_before_deadline(self, session, url, params, deadline_at, stage):
        self._check_deadline(deadline_at, f"before Eastmoney {stage}")
        remaining = deadline_at - time.monotonic() if deadline_at is not None else 15.0
        timeout = min(15.0, remaining)
        if timeout <= 0:
            raise AkshareDeadlineExceeded(f"request budget exhausted before Eastmoney {stage}")
        # requests applies connect/read timeouts separately. Reserve at most
        # half the remaining budget for connection setup, then tighten the
        # active socket before each response chunk below.
        response = session.get(
            url, params=params, timeout=(max(0.01, min(5.0, timeout / 2.0)), timeout / 2.0),
            stream=True,
        )
        self._check_deadline(deadline_at, f"after Eastmoney {stage}")
        return response

    @staticmethod
    def _response_socket(response):
        raw = getattr(response, "raw", None)
        candidates = (
            getattr(getattr(getattr(raw, "_fp", None), "fp", None), "raw", None),
            getattr(raw, "_connection", None),
            raw,
        )
        for candidate in candidates:
            sock = getattr(candidate, "_sock", None) or getattr(candidate, "sock", None)
            if sock is not None and callable(getattr(sock, "settimeout", None)):
                return sock
        return None

    def _response_json(self, response, deadline_at, stage):
        if deadline_at is None:
            return response.json()
        iterator_factory = getattr(response, "iter_content", None)
        if not callable(iterator_factory):
            raise AkshareDeadlineExceeded(
                f"cannot enforce response read budget for Eastmoney {stage}"
            )
        sock = self._response_socket(response)
        if sock is None:
            raise AkshareDeadlineExceeded(
                f"cannot enforce socket read budget for Eastmoney {stage}"
            )
        body = bytearray()

        def abort_read():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
            try:
                response.close()
            except Exception:  # noqa: BLE001 - best effort cancellation
                pass

        timer = threading.Timer(max(0.0, deadline_at - time.monotonic()), abort_read)
        timer.daemon = True
        timer.start()
        try:
            iterator = iter(iterator_factory(chunk_size=1024))
            while True:
                remaining = deadline_at - time.monotonic()
                if remaining <= 0:
                    raise AkshareDeadlineExceeded(
                        f"request budget exhausted while reading Eastmoney {stage}"
                    )
                sock.settimeout(remaining)
                try:
                    chunk = next(iterator)
                except StopIteration:
                    break
                except (OSError, requests.RequestException) as exc:
                    if time.monotonic() >= deadline_at:
                        raise AkshareDeadlineExceeded(
                            f"request budget exhausted while reading Eastmoney {stage}"
                        ) from exc
                    raise
                if chunk:
                    body.extend(chunk)
                    if len(body) > 16 * 1024 * 1024:
                        raise RuntimeError(f"Eastmoney {stage} response exceeds 16 MiB")
            self._check_deadline(deadline_at, f"after reading Eastmoney {stage}")
        finally:
            timer.cancel()
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Eastmoney {stage} response JSON is invalid") from exc

    def _throttle(self, *, deadline_at: float | None = None) -> None:
        """滑动窗口限流：每分钟最多 rate_limit_per_min 次调用。"""
        now = _now()
        while self._call_times and now - self._call_times[0] > 60:
            self._call_times.popleft()
        if len(self._call_times) >= self._rate_limit:
            wait = 60 - (now - self._call_times[0]) + 0.01
            if wait > 0:
                if deadline_at is not None and now + wait >= deadline_at:
                    raise AkshareDeadlineExceeded("request budget exhausted while rate limited")
                logger.info("AkshareAdapter throttle sleep %.2fs", wait)
                _sleep(wait)
                self._check_deadline(deadline_at, "after rate limit wait")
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
