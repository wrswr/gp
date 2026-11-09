import pytest
import socket

from scripts import backtest_intraday_universe_year as collector


def test_baostock_collector_rejects_parallel_connections_before_io():
    with pytest.raises(ValueError, match="禁止并发连接"):
        collector.fetch(workers=2)


def test_baostock_collector_rejects_invalid_worker_count():
    with pytest.raises(ValueError, match="必须使用 workers=1"):
        collector.fetch(workers=0)


def test_baostock_collector_bounds_socket_reads(monkeypatch):
    configured = []
    monkeypatch.setattr(socket, "setdefaulttimeout", configured.append)

    collector._configure_socket_timeout()

    assert configured == [collector.BAOSTOCK_SOCKET_TIMEOUT_SECONDS]
    assert configured[0] == 180
