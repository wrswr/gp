# tests/test_akshare_adapter.py
"""AkshareAdapter 的 fallback、限流、熔断行为。"""
from __future__ import annotations

import os
import json
import time

import pandas as pd
import pytest

from data_store.akshare_adapter import (
    AkshareAdapter,
    AkshareDeadlineExceeded,
    AkshareUnavailable,
)


class _StubClient:
    """模拟 akshare 客户端：按函数名分发，每个函数可设置返回值或异常。"""

    def __init__(self, behaviors: dict):
        self.behaviors = behaviors
        self.call_log: list[str] = []

    def __getattr__(self, name):
        def _call(*args, **kwargs):
            self.call_log.append(name)
            beh = self.behaviors.get(name, "ok")
            if isinstance(beh, BaseException):
                raise beh
            if isinstance(beh, str) and beh == "raise":
                raise RuntimeError(f"stub raise from {name}")
            if isinstance(beh, pd.DataFrame):
                return beh
            return pd.DataFrame({"col": [1]})
        return _call


class _FakeSocket:
    def settimeout(self, _seconds):
        pass

    def shutdown(self, _how):
        pass

    def close(self):
        pass


class _FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.raw = type("Raw", (), {
            "_connection": type("Connection", (), {"sock": _FakeSocket()})(),
        })()

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        yield json.dumps(self.payload).encode("utf-8")

    def close(self):
        pass


def test_primary_source_success_no_fallback():
    stub = _StubClient({"stock_lhb_detail_em": pd.DataFrame({"x": [1, 2]})})
    adapter = AkshareAdapter(client_factory=lambda: stub, rate_limit_per_min=999)
    df = adapter.fetch("lhb_detail", symbol="000001")
    assert len(df) == 2
    assert stub.call_log == ["stock_lhb_detail_em"]


def test_invalid_sslkeylogfile_is_cleared_before_adapter_request(monkeypatch, tmp_path):
    """A removed local key-log directory must not block otherwise valid TLS requests."""
    missing_path = tmp_path / "removed-capture-tool" / "sslkeylogfile.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(missing_path))
    stub = _StubClient({"stock_lhb_detail_em": pd.DataFrame({"x": [1]})})
    adapter = AkshareAdapter(client_factory=lambda: stub, rate_limit_per_min=999)

    result = adapter.fetch("lhb_detail")

    assert not result.empty
    assert os.environ.get("SSLKEYLOGFILE") is None
    assert stub.call_log == ["stock_lhb_detail_em"]


def test_jgdy_stock_uses_single_stock_eastmoney_filter_without_akshare(monkeypatch):
    import requests

    calls = []

    class _Response(_FakeResponse):
        def __init__(self):
            super().__init__({
                "success": True,
                "result": {
                    "pages": 1,
                    "data": [{
                        "SECURITY_CODE": "600460",
                        "RECEIVE_START_DATE": "2026-12-03 00:00:00",
                    }],
                },
            })

    class _Session:
        def get(self, url, *, params, timeout, stream):
            calls.append((url, params, timeout, stream))
            return _Response()

        def close(self):
            pass

    monkeypatch.setattr(requests, "Session", _Session)
    adapter = AkshareAdapter(client_factory=lambda: pytest.fail("HTTP adapter must not import AkShare"),
                             rate_limit_per_min=999, retry_per_source=1)
    result = adapter.fetch("jgdy_stock", "600460.SH", start_date="2026-12-03")

    assert len(result) == 1
    assert len(calls) == 1
    assert '(SECURITY_CODE="600460")' in calls[0][1]["filter"]
    assert "(RECEIVE_START_DATE>'2026-12-02')" in calls[0][1]["filter"]
    assert calls[0][3] is True


def test_jgdy_stock_accepts_eastmoney_verified_empty(monkeypatch):
    import requests

    class _Response(_FakeResponse):
        def __init__(self):
            super().__init__({"success": False, "code": 9201, "message": "返回数据为空", "result": None})

    class _Session:
        def get(self, *args, **kwargs):
            return _Response()

        def close(self):
            pass

    monkeypatch.setattr(requests, "Session", _Session)
    adapter = AkshareAdapter(client_factory=lambda: pytest.fail("empty HTTP result must not import AkShare"),
                             rate_limit_per_min=999, retry_per_source=1)

    result = adapter.fetch("jgdy_stock", "600460", start_date="2026-12-03")

    assert result.empty
    assert "jgdy_stock" not in adapter._breakers


def test_empty_provider_response_uses_fallback_without_repeating_same_source():
    stub = _StubClient({
        "stock_lhb_detail_em": pd.DataFrame(),
        "stock_lhb_detail_daily_sina": pd.DataFrame({"y": [9]}),
    })
    adapter = AkshareAdapter(
        client_factory=lambda: stub, rate_limit_per_min=999, retry_per_source=3,
    )

    result = adapter.fetch("lhb_detail")

    assert result["y"].tolist() == [9]
    assert stub.call_log == ["stock_lhb_detail_em", "stock_lhb_detail_daily_sina"]


def test_jgdy_total_budget_caps_each_page_and_stops_before_next_page(monkeypatch):
    import requests

    now = [100.0]
    calls = []

    class _Response(_FakeResponse):
        def __init__(self):
            super().__init__({
                "success": True,
                "result": {"pages": 3, "data": [{
                    "SECURITY_CODE": "600460",
                    "RECEIVE_START_DATE": "2026-12-03 00:00:00",
                }]},
            })

    class _Session:
        def get(self, url, *, params, timeout, stream):
            calls.append((params["pageNumber"], timeout))
            now[0] += 1.0
            return _Response()

        def close(self):
            pass

    monkeypatch.setattr("data_store.akshare_adapter.time.monotonic", lambda: now[0])
    monkeypatch.setattr(requests, "Session", _Session)
    adapter = AkshareAdapter(
        client_factory=lambda: pytest.fail("HTTP adapter must not import AkShare"),
        rate_limit_per_min=999, retry_per_source=1,
    )

    with pytest.raises(AkshareDeadlineExceeded, match="budget exhausted"):
        adapter.fetch("jgdy_stock", "600460", total_timeout_seconds=2.0)

    assert calls == [("1", (1.0, 1.0)), ("2", (0.5, 0.5))]


def test_jgdy_slow_drip_body_is_aborted_at_absolute_deadline(monkeypatch):
    import http.server
    import threading
    from data_store import akshare_adapter as adapter_module

    payload = b'{"success":true,"result":{"pages":1,"data":[]}}'

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                for byte in payload:
                    self.wfile.write(bytes((byte,)))
                    self.wfile.flush()
                    time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    monkeypatch.setattr(
        adapter_module,
        "EASTMONEY_JGDY_URL",
        f"http://127.0.0.1:{server.server_address[1]}/slow",
    )
    adapter = AkshareAdapter(rate_limit_per_min=999, retry_per_source=1)
    started = time.monotonic()
    try:
        with pytest.raises(AkshareDeadlineExceeded, match="budget exhausted"):
            adapter.fetch("jgdy_stock", "600460", total_timeout_seconds=0.35)
        elapsed = time.monotonic() - started
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=1)

    assert elapsed < 0.9


def test_default_sdk_subprocess_timeout_terminates_blocked_call_without_orphan():
    import multiprocessing
    from data_store.akshare_adapter import AkshareAdapter

    before = {child.pid for child in multiprocessing.active_children()}
    started = time.monotonic()
    with pytest.raises(AkshareDeadlineExceeded, match="terminated"):
        AkshareAdapter._call_default_provider_isolated(
            "sleep", (5.0,), {}, time.monotonic() + 0.25, module_name="time",
        )
    elapsed = time.monotonic() - started
    time.sleep(0.05)
    after = {child.pid for child in multiprocessing.active_children()}

    assert elapsed < 1.2
    assert after <= before


def test_default_sdk_subprocess_concurrency_is_bounded(monkeypatch):
    import concurrent.futures
    import multiprocessing
    import threading
    from data_store import akshare_adapter as adapter_module
    from data_store.akshare_adapter import AkshareAdapter

    monkeypatch.setattr(adapter_module, "_SDK_PROCESS_SEMAPHORE", threading.BoundedSemaphore(1))
    before = {child.pid for child in multiprocessing.active_children()}
    stop = threading.Event()
    maximum = [0]

    def observe():
        while not stop.is_set():
            active = {child.pid for child in multiprocessing.active_children()} - before
            maximum[0] = max(maximum[0], len(active))
            time.sleep(0.01)

    watcher = threading.Thread(target=observe, daemon=True)
    watcher.start()
    # Windows spawn startup can take a few seconds in a loaded CI/workstation.
    # Keep enough wall time to test semaphore behavior rather than startup jitter.
    deadline = time.monotonic() + 20.0
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(
                AkshareAdapter._call_default_provider_isolated,
                "sleep", (0.2,), {}, deadline, module_name="time",
            ) for _ in range(2)]
            assert [future.result(timeout=20.0) for future in futures] == [None, None]
    finally:
        stop.set()
        watcher.join(timeout=1)

    assert maximum[0] <= 1


def test_jgdy_paginated_empty_page_is_incomplete_not_verified_empty(monkeypatch):
    import requests

    class _Response(_FakeResponse):
        def __init__(self, page):
            self.page = page
            if self.page == "1":
                rows = [{"SECURITY_CODE": "600460", "RECEIVE_START_DATE": "2026-12-03"}]
            else:
                rows = []
            super().__init__({"success": True, "result": {"pages": 2, "data": rows}})

    class _Session:
        def get(self, _url, *, params, timeout, stream):
            return _Response(params["pageNumber"])

        def close(self):
            pass

    monkeypatch.setattr(requests, "Session", _Session)
    adapter = AkshareAdapter(rate_limit_per_min=999, retry_per_source=1)

    with pytest.raises(AkshareUnavailable, match="page 2 is empty or malformed"):
        adapter.fetch("jgdy_stock", "600460", total_timeout_seconds=5.0)


def test_jgdy_repeated_full_page_is_rejected_as_no_progress(monkeypatch):
    import requests

    repeated_row = {"SECURITY_CODE": "600460", "RECEIVE_START_DATE": "2026-12-03"}

    class _Response(_FakeResponse):
        def __init__(self):
            super().__init__({"success": True, "result": {"pages": 2, "data": [repeated_row]}})

    class _Session:
        def get(self, _url, *, params, timeout, stream):
            return _Response()

        def close(self):
            pass

    monkeypatch.setattr(requests, "Session", _Session)
    adapter = AkshareAdapter(rate_limit_per_min=999, retry_per_source=1)

    with pytest.raises(AkshareUnavailable, match="duplicate page 2"):
        adapter.fetch("jgdy_stock", "600460", total_timeout_seconds=5.0)


def test_fallback_chain_triggered_on_primary_failure():
    stub = _StubClient({
        "stock_lhb_detail_em": "raise",
        "stock_lhb_detail_daily_sina": pd.DataFrame({"y": [9]}),
    })
    adapter = AkshareAdapter(
        client_factory=lambda: stub, rate_limit_per_min=999, retry_per_source=1,
    )
    df = adapter.fetch("lhb_detail")
    assert df.iloc[0]["y"] == 9
    assert stub.call_log == ["stock_lhb_detail_em", "stock_lhb_detail_daily_sina"]


def test_all_sources_fail_raises_unavailable():
    stub = _StubClient({
        "stock_lhb_detail_em": "raise",
        "stock_lhb_detail_daily_sina": "raise",
    })
    adapter = AkshareAdapter(
        client_factory=lambda: stub, rate_limit_per_min=999, retry_per_source=1,
    )
    with pytest.raises(AkshareUnavailable):
        adapter.fetch("lhb_detail")


def test_explicit_provider_rate_limit_skips_same_endpoint_retry(monkeypatch):
    """上游明确返回限流时，不应立即重复请求同一个接口。"""
    stub = _StubClient({
        "stock_cyq_em": RuntimeError(
            "东方财富 push2 行情服务器断开连接，检测到请求过多并触发限流"
        ),
    })
    sleep_calls: list[float] = []
    monkeypatch.setattr(
        "data_store.akshare_adapter._sleep",
        lambda seconds: sleep_calls.append(seconds),
    )
    adapter = AkshareAdapter(
        client_factory=lambda: stub,
        rate_limit_per_min=999,
        retry_per_source=2,
    )

    with pytest.raises(AkshareUnavailable):
        adapter.fetch("cyq", symbol="600460")

    assert stub.call_log == ["stock_cyq_em"]
    assert sleep_calls == []


def test_unknown_key_raises_keyerror():
    adapter = AkshareAdapter(client_factory=lambda: _StubClient({}))
    with pytest.raises(KeyError):
        adapter.fetch("not_a_key")


def test_circuit_breaker_opens_after_failure_window(monkeypatch):
    """全链路失败后进入 5 分钟熔断，期间直接 raise AkshareUnavailable
    且不再调用 client。"""
    stub = _StubClient({
        "stock_lhb_detail_em": "raise",
        "stock_lhb_detail_daily_sina": "raise",
    })
    fake_now = {"t": 0.0}
    monkeypatch.setattr(
        "data_store.akshare_adapter._now",
        lambda: fake_now["t"],
    )
    monkeypatch.setattr(
        "data_store.akshare_adapter._sleep",
        lambda s: None,
    )
    adapter = AkshareAdapter(
        client_factory=lambda: stub,
        rate_limit_per_min=999,
        breaker_cooldown_sec=300,
        retry_per_source=1,
    )
    # 第一次：触发熔断
    with pytest.raises(AkshareUnavailable):
        adapter.fetch("lhb_detail")
    n1 = len(stub.call_log)
    # 第二次（熔断窗口内）：直接 raise，不调用 client
    fake_now["t"] = 30.0
    with pytest.raises(AkshareUnavailable):
        adapter.fetch("lhb_detail")
    assert len(stub.call_log) == n1
    # 熔断过期后：重新尝试
    fake_now["t"] = 400.0
    with pytest.raises(AkshareUnavailable):
        adapter.fetch("lhb_detail")
    assert len(stub.call_log) > n1


def _transient_exc():
    """模拟 requests 的代理/网络抖动（不 import requests，靠消息分类）。"""
    return ConnectionError(
        "HTTPSConnectionPool(host='push2his.eastmoney.com', port=443): "
        "Max retries exceeded (Caused by ProxyError('Unable to connect to proxy'))"
    )


def test_transient_proxy_error_does_not_open_breaker_on_first_failure(monkeypatch):
    """单次代理/网络抖动不应立即触发 5 分钟熔断，否则数据源被误黑 5 分钟。"""
    stub = _StubClient({"stock_cyq_em": _transient_exc()})
    fake_now = {"t": 0.0}
    monkeypatch.setattr("data_store.akshare_adapter._now", lambda: fake_now["t"])
    monkeypatch.setattr("data_store.akshare_adapter._sleep", lambda s: None)
    adapter = AkshareAdapter(
        client_factory=lambda: stub, rate_limit_per_min=999, retry_per_source=1,
    )
    with pytest.raises(AkshareUnavailable):
        adapter.fetch("cyq", symbol="600519")
    n1 = len(stub.call_log)
    # 熔断未打开 -> 第二次仍真正调用 client（而非被熔断直接 raise）
    fake_now["t"] = 5.0
    with pytest.raises(AkshareUnavailable):
        adapter.fetch("cyq", symbol="600519")
    assert len(stub.call_log) > n1


def test_transient_error_opens_breaker_after_threshold(monkeypatch):
    """连续多次瞬时失败后仍应熔断，避免无意义地反复打爆已确实不可用的源。"""
    stub = _StubClient({"stock_cyq_em": _transient_exc()})
    fake_now = {"t": 0.0}
    monkeypatch.setattr("data_store.akshare_adapter._now", lambda: fake_now["t"])
    monkeypatch.setattr("data_store.akshare_adapter._sleep", lambda s: None)
    adapter = AkshareAdapter(
        client_factory=lambda: stub, rate_limit_per_min=999, retry_per_source=1,
        transient_breaker_threshold=3,
    )
    for i in range(3):
        fake_now["t"] = float(i)
        with pytest.raises(AkshareUnavailable):
            adapter.fetch("cyq", symbol="600519")
    calls_before = len(stub.call_log)
    fake_now["t"] = 3.0
    with pytest.raises(AkshareUnavailable):
        adapter.fetch("cyq", symbol="600519")
    assert len(stub.call_log) == calls_before  # 熔断已开 -> 不再调用 client


def test_success_resets_transient_failure_counter(monkeypatch):
    """瞬时失败后成功一次应清零计数，避免历史抖动累积触发误熔断。"""
    behaviors = {"stock_cyq_em": _transient_exc()}
    stub = _StubClient(behaviors)
    fake_now = {"t": 0.0}
    monkeypatch.setattr("data_store.akshare_adapter._now", lambda: fake_now["t"])
    monkeypatch.setattr("data_store.akshare_adapter._sleep", lambda s: None)
    adapter = AkshareAdapter(
        client_factory=lambda: stub, rate_limit_per_min=999, retry_per_source=1,
        transient_breaker_threshold=3,
    )
    for i in range(2):
        fake_now["t"] = float(i)
        with pytest.raises(AkshareUnavailable):
            adapter.fetch("cyq", symbol="600519")
    behaviors["stock_cyq_em"] = pd.DataFrame({"x": [1]})  # 一次成功
    fake_now["t"] = 3.0
    adapter.fetch("cyq", symbol="600519")
    behaviors["stock_cyq_em"] = _transient_exc()
    n = len(stub.call_log)
    for i in range(2):  # 计数已清零，2 次仍不应熔断
        fake_now["t"] = 4.0 + i
        with pytest.raises(AkshareUnavailable):
            adapter.fetch("cyq", symbol="600519")
    assert len(stub.call_log) > n


def test_rate_limit_blocks_excess_requests(monkeypatch):
    """rate_limit_per_min=2 时，第三次请求应触发 sleep。"""
    sleep_calls: list[float] = []
    monkeypatch.setattr(
        "data_store.akshare_adapter._sleep",
        lambda s: sleep_calls.append(s),
    )
    fake_now = {"t": 0.0}
    monkeypatch.setattr(
        "data_store.akshare_adapter._now",
        lambda: fake_now["t"],
    )

    stub = _StubClient({"stock_lhb_detail_em": pd.DataFrame({"a": [1]})})
    adapter = AkshareAdapter(client_factory=lambda: stub, rate_limit_per_min=2)

    adapter.fetch("lhb_detail")  # t=0
    adapter.fetch("lhb_detail")  # t=0
    assert sleep_calls == []
    adapter.fetch("lhb_detail")  # t=0，应该触发限流 sleep
    assert sleep_calls and sleep_calls[0] > 0
