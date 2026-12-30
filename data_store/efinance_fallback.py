"""Bounded efinance adapters for OHLCV and single-stock money-flow fallback.

The adapter is deliberately lazy: importing the application does not import
efinance or make network requests. Failed calls return an empty frame so the
existing provider chain can continue to its next source.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)

OHLCV_COLUMNS = ["timestamps", "open", "high", "low", "close", "volume", "amount"]
REQUEST_WAIT_SECONDS = 7.0
CACHE_TTL_SECONDS = 180.0
FAILURE_TTL_SECONDS = 30.0
CIRCUIT_BREAKER_THRESHOLD = 3
CIRCUIT_OPEN_SECONDS = 600.0
_consecutive_failures = 0
_circuit_open_until = 0.0

_cache: dict[tuple[str, str, str, int, str], tuple[float, pd.DataFrame]] = {}
_failures: dict[tuple[str, str, str, int, str], float] = {}
_cache_lock = threading.Lock()
_request_lock = threading.Lock()
_session_lock = threading.Lock()
_session_is_bounded = False
_bounded_session: Any | None = None
_request_context = threading.local()
_flow_cache: dict[tuple[str, str], tuple[float, pd.DataFrame]] = {}
_flow_failures: dict[tuple[str, str], float] = {}


def _empty_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=OHLCV_COLUMNS)


def _date_bound(value: Any, fallback: str) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return fallback
    return parsed.strftime("%Y%m%d")


def _bound_efinance_http() -> None:
    """Prevent efinance's 180s default timeout and retry adapter from stalling a request.

    efinance keeps its own requests.Session. We only bound that session; the
    rest of the application's HTTP clients are untouched.
    """
    global _session_is_bounded, _bounded_session
    from efinance.shared import session as ef_session

    if _session_is_bounded and _bounded_session is ef_session:
        return
    with _session_lock:
        from efinance.shared import session as ef_session
        if _session_is_bounded and _bounded_session is ef_session:
            return
        from requests.adapters import HTTPAdapter

        original_request = ef_session.request

        def request_with_timeout(method, url, *args, **kwargs):
            # efinance exposes its own Session; keep TLS verification enabled
            # even if a caller tries to opt out.
            kwargs["verify"] = True
            # Do not follow provider-controlled redirects, and never inherit
            # efinance's very long (180s) per-request default timeout.
            kwargs["allow_redirects"] = False
            deadline_at = getattr(_request_context, "deadline_at", None)
            if deadline_at is None:
                budget = (3.0, 5.0)
            else:
                remaining = float(deadline_at) - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("deadline expired before efinance HTTP call")
                budget = (min(3.0, remaining), min(5.0, remaining))
            requested = kwargs.get("timeout")
            if isinstance(requested, tuple):
                budget = tuple(min(float(value), budget[index]) for index, value in enumerate(requested[:2]))
            elif requested is not None:
                budget = (min(float(requested), budget[0]), min(float(requested), budget[1]))
            kwargs["timeout"] = budget
            return original_request(method, url, *args, **kwargs)

        ef_session.request = request_with_timeout
        ef_session.mount("http://", HTTPAdapter(max_retries=0))
        ef_session.mount("https://", HTTPAdapter(max_retries=0))
        _bounded_session = ef_session
        _session_is_bounded = True


def _fetch_sync(code: str, start: str, end: str, klt: int) -> pd.DataFrame:
    import efinance as ef  # type: ignore

    _bound_efinance_http()
    raw = ef.stock.get_quote_history(
        code,
        beg=_date_bound(start, "19000101"),
        end=_date_bound(end, "20500101"),
        klt=int(klt),
        fqt=1,
        suppress_error=True,
    )
    if not isinstance(raw, pd.DataFrame) or raw.empty:
        return _empty_frame()

    aliases = {
        "timestamps": ("timestamps", "timestamp", "date", "datetime", "日期"),
        "open": ("open", "开盘"),
        "high": ("high", "最高"),
        "low": ("low", "最低"),
        "close": ("close", "收盘"),
        "volume": ("volume", "成交量"),
        "amount": ("amount", "成交额"),
    }
    rename: dict[Any, str] = {}
    for target, candidates in aliases.items():
        source = next((column for column in candidates if column in raw.columns), None)
        if source is not None:
            rename[source] = target
    frame = raw.rename(columns=rename).copy()
    if not all(column in frame.columns for column in ("timestamps", "open", "high", "low", "close")):
        logger.warning("efinance returned unexpected columns for %s: %s", code, list(raw.columns))
        return _empty_frame()

    dates = pd.to_datetime(frame["timestamps"], errors="coerce")
    frame = frame.assign(_parsed_date=dates).dropna(subset=["_parsed_date"])
    start_date = pd.to_datetime(start, errors="coerce")
    end_date = pd.to_datetime(end, errors="coerce")
    if not pd.isna(start_date):
        frame = frame[frame["_parsed_date"].dt.date >= start_date.date()]
    if not pd.isna(end_date):
        frame = frame[frame["_parsed_date"].dt.date <= end_date.date()]
    if frame.empty:
        return _empty_frame()

    frame["timestamps"] = frame["_parsed_date"].dt.strftime("%Y-%m-%d %H:%M:%S")
    for column in ("open", "high", "low", "close", "volume", "amount"):
        if column not in frame.columns:
            frame[column] = pd.NA if column == "amount" else 0.0
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["open", "high", "low", "close"])
    frame = frame[(frame[["open", "high", "low", "close"]] > 0).all(axis=1)]
    frame = frame[frame["high"] >= frame["low"]]
    if frame.empty:
        return _empty_frame()
    frame["volume"] = frame["volume"].fillna(0.0)
    #成交额 is optional in efinance responses; preserve missingness so the
    # source contract can distinguish unknown from a real zero turnover.
    # efinance daily history reports volume in lots (手); the project-wide
    # OHLCV contract stores shares.  Intraday intervals already use shares.
    if int(klt) == 101:
        frame["volume"] = frame["volume"] * 100.0
    return frame[OHLCV_COLUMNS].sort_values("timestamps").drop_duplicates("timestamps").reset_index(drop=True)


def fetch_efinance_ohlcv(
    code: str,
    start: str,
    end: str,
    klt: int = 101,
    *,
    purpose: str = "display_history",
    deadline_at: float | None = None,
) -> pd.DataFrame:
    """Fetch 前复权 bars with a bounded wait; return empty when unavailable.

    Only one efinance network call is allowed at a time. A timed-out call runs
    in a daemon worker and may populate the short-lived cache if it later
    succeeds; other requests skip the library while that worker is still busy.
    """
    normalized_code = str(code or "").strip().zfill(6)
    start_bound = _date_bound(start, "19000101")
    end_bound = _date_bound(end, "20500101")
    interval = int(klt)
    purpose = str(purpose or "display_history").strip().lower()
    frequency = "1d" if interval == 101 else f"{interval}m"
    from data_store.source_rights_gate import require_source_rights
    require_source_rights("eastmoney", "ohlcv", purpose, frequency=frequency)
    if deadline_at is not None and time.monotonic() >= float(deadline_at):
        return _empty_frame()

    key = (normalized_code, start_bound, end_bound, interval, purpose)
    now = time.monotonic()
    with _cache_lock:
        if now < _circuit_open_until:
            return _empty_frame()
        cached = _cache.get(key)
        if cached and now - cached[0] < CACHE_TTL_SECONDS:
            return cached[1].copy()
        if _failures.get(key, 0.0) > now:
            return _empty_frame()
        _failures.pop(key, None)

    if not _request_lock.acquire(blocking=False):
        return _empty_frame()
    if deadline_at is not None:
        remaining = float(deadline_at) - time.monotonic()
        if remaining <= 0:
            _request_lock.release()
            return _empty_frame()
        wait_seconds = min(REQUEST_WAIT_SECONDS, remaining)
    else:
        wait_seconds = REQUEST_WAIT_SECONDS

    result: dict[str, Any] = {}

    def worker() -> None:
        old_deadline = getattr(_request_context, "deadline_at", None)
        if deadline_at is not None:
            _request_context.deadline_at = float(deadline_at)
        try:
            data = _fetch_sync(normalized_code, start_bound, end_bound, interval)
            late = deadline_at is not None and time.monotonic() >= float(deadline_at)
            result["data"] = _empty_frame() if late else data
            with _cache_lock:
                global _consecutive_failures, _circuit_open_until
                if not late and not data.empty:
                    _cache[key] = (time.monotonic(), data.copy())
                    _failures.pop(key, None)
                    _consecutive_failures = 0
                elif not late:
                    _failures[key] = time.monotonic() + FAILURE_TTL_SECONDS
        except Exception as exc:  # noqa: BLE001 — a fallback must not break callers
            logger.info("efinance fallback unavailable for %s: %s", normalized_code, exc)
            result["data"] = _empty_frame()
            with _cache_lock:
                _failures[key] = time.monotonic() + FAILURE_TTL_SECONDS
                _consecutive_failures += 1
                if _consecutive_failures >= CIRCUIT_BREAKER_THRESHOLD:
                    _circuit_open_until = time.monotonic() + CIRCUIT_OPEN_SECONDS
                    logger.warning(
                        "efinance circuit breaker opened for %.0fs after %d consecutive failures",
                        CIRCUIT_OPEN_SECONDS, _consecutive_failures,
                    )
        finally:
            if old_deadline is None:
                try:
                    del _request_context.deadline_at
                except AttributeError:
                    pass
            else:
                _request_context.deadline_at = old_deadline
            _request_lock.release()

    thread = threading.Thread(target=worker, name="efinance-fallback", daemon=True)
    thread.start()
    thread.join(wait_seconds)
    if thread.is_alive():
        logger.info("efinance fallback exceeded %.1fs for %s", wait_seconds, normalized_code)
        return _empty_frame()
    data = result.get("data")
    return data.copy() if isinstance(data, pd.DataFrame) else _empty_frame()


def fetch_efinance_moneyflow_history(
    code: str,
    limit: int = 20,
    *,
    purpose: str = "current_review",
) -> pd.DataFrame:
    """Fetch a single stock's historical money-flow rows from efinance.

    efinance exposes this as a per-stock query, not a full-market money-flow
    snapshot. Amounts are returned in CNY by the package and normalized here
    into the same CNY unit expected by ``moneyflow_dc`` (万元 is handled by the
    caller). The lazy import keeps startup independent from the provider.
    """
    normalized_code = str(code or "").strip().split(".")[0].zfill(6)
    if not normalized_code.isdigit() or len(normalized_code) != 6:
        return pd.DataFrame()

    # Money-flow observations feed the sentiment/fund-flow analysis path.
    # Check rights before even consulting process-local cached rows.
    from data_store.source_rights_gate import require_source_rights
    # The registered EastMoney sentiment scope uses the snapshot frequency.
    # This provider returns a short, current-review history window, but its
    # access classification is registered as a snapshot in the rights registry.
    require_source_rights("eastmoney", "sentiment", purpose, frequency="snapshot")

    def with_status(
        frame: pd.DataFrame,
        status: str,
        reason: str | None = None,
        error_type: str | None = None,
    ) -> pd.DataFrame:
        result = frame.copy()
        result.attrs["source_fetch_status"] = status
        if reason:
            result.attrs["source_reason_code"] = reason
        if error_type:
            result.attrs["source_error_type"] = error_type
        result.attrs["source_id"] = "eastmoney_efinance"
        return result

    now = time.monotonic()
    # Current-review and historical-research permissions/results must not be
    # interchangeable. Keep their caches and negative-cache windows separate.
    cache_key = (normalized_code, purpose)
    with _cache_lock:
        cached = _flow_cache.get(cache_key)
        if cached and now - cached[0] < CACHE_TTL_SECONDS:
            return with_status(cached[1].tail(max(1, int(limit))).reset_index(drop=True), "ready")
        if _flow_failures.get(cache_key, 0.0) > now:
            return with_status(pd.DataFrame(), "unavailable", "provider_recent_failure_cache")
        _flow_failures.pop(cache_key, None)

    if not _request_lock.acquire(blocking=False):
        return with_status(pd.DataFrame(), "unavailable", "provider_adapter_busy")

    result: dict[str, Any] = {}

    def worker() -> None:
        try:
            import efinance as ef  # type: ignore

            _bound_efinance_http()
            raw = ef.stock.get_history_bill(normalized_code)
            if not isinstance(raw, pd.DataFrame) or raw.empty:
                result["data"] = with_status(pd.DataFrame(), "empty", "provider_response_empty")
                return
            aliases = {
                "date": ("date", "日期"),
                "code": ("code", "股票代码", "代码"),
                "name": ("name", "股票名称", "名称"),
                "net_amount": ("net_amount", "主力净流入"),
                "super_large_net": ("super_large_net", "超大单净流入"),
                "large_net": ("large_net", "大单净流入"),
                "medium_net": ("medium_net", "中单净流入"),
                "small_net": ("small_net", "小单净流入"),
                "pct_change": ("pct_change", "涨跌幅"),
                "close": ("close", "收盘价", "收盘"),
            }
            rename: dict[Any, str] = {}
            for target, candidates in aliases.items():
                source = next((column for column in candidates if column in raw.columns), None)
                if source is not None:
                    rename[source] = target
            frame = raw.rename(columns=rename).copy()
            required = ("date", "net_amount")
            if not all(column in frame.columns for column in required):
                logger.warning("efinance money-flow columns missing for %s: %s", normalized_code, list(raw.columns))
                result["data"] = with_status(pd.DataFrame(), "error", "provider_schema_unrecognized")
                return
            frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.strftime("%Y-%m-%d")
            if "code" in frame.columns:
                frame["code"] = frame["code"].astype(str).str.extract(r"(\d{6})", expand=False).fillna(normalized_code)
            else:
                frame["code"] = normalized_code
            if "name" in frame.columns:
                frame["name"] = frame["name"].fillna("").astype(str)
            else:
                frame["name"] = ""
            for column in (
                "net_amount", "super_large_net", "large_net", "medium_net", "small_net",
                "pct_change", "close",
            ):
                if column not in frame.columns:
                    frame[column] = None
                frame[column] = pd.to_numeric(frame[column], errors="coerce")
            frame = frame.dropna(subset=["date", "net_amount"])
            frame = frame[frame["code"] == normalized_code]
            frame = frame.sort_values("date").drop_duplicates("date", keep="last")
            frame = frame[[
                "date", "code", "name", "net_amount", "super_large_net", "large_net",
                "medium_net", "small_net", "pct_change", "close",
            ]].reset_index(drop=True)
            if frame.empty:
                result["data"] = with_status(frame, "error", "provider_code_or_date_mismatch")
                return
            frame.attrs["source_fetch_status"] = "ready"
            frame.attrs["source_id"] = "eastmoney_efinance"
            result["data"] = frame
            with _cache_lock:
                if not frame.empty:
                    _flow_cache[cache_key] = (time.monotonic(), frame.copy())
                    _flow_failures.pop(cache_key, None)
                else:
                    _flow_failures[cache_key] = time.monotonic() + FAILURE_TTL_SECONDS
        except Exception as exc:  # noqa: BLE001 — provider failure must not break the primary source
            logger.info("efinance money-flow fallback unavailable for %s: %s", normalized_code, exc)
            try:
                import requests
                if isinstance(exc, requests.exceptions.ProxyError):
                    reason = "provider_proxy_unavailable"
                elif isinstance(exc, requests.exceptions.Timeout):
                    reason = "provider_request_timeout"
                elif type(exc).__name__ == "JSONDecodeError":
                    reason = "provider_response_invalid_json"
                else:
                    reason = "provider_request_failed"
            except ImportError:
                reason = "provider_request_failed"
            if isinstance(exc, ModuleNotFoundError):
                reason = "provider_dependency_missing"
            result["data"] = with_status(
                pd.DataFrame(), "unavailable", reason, type(exc).__name__,
            )
            with _cache_lock:
                _flow_failures[cache_key] = time.monotonic() + FAILURE_TTL_SECONDS
        finally:
            _request_lock.release()

    thread = threading.Thread(target=worker, name="efinance-moneyflow-fallback", daemon=True)
    thread.start()
    thread.join(REQUEST_WAIT_SECONDS)
    if thread.is_alive():
        logger.info("efinance money-flow fallback exceeded %.1fs for %s", REQUEST_WAIT_SECONDS, normalized_code)
        return with_status(pd.DataFrame(), "unavailable", "provider_request_timeout")
    frame = result.get("data")
    if not isinstance(frame, pd.DataFrame):
        return with_status(pd.DataFrame(), "unavailable", "provider_result_invalid")
    output = frame.tail(max(1, int(limit))).copy().reset_index(drop=True)
    output.attrs.update(frame.attrs)
    return output
