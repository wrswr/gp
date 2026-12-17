import pytest

from webui.services.http_security import (
    configured_cors_origins,
    peer_is_loopback,
    remote_write_is_authorized,
    route_has_existing_write_auth,
)


def test_cors_requires_exact_origins():
    assert configured_cors_origins("https://trade.example, http://localhost:7070") == [
        "https://trade.example", "http://localhost:7070"
    ]
    assert configured_cors_origins("") == []
    with pytest.raises(ValueError, match="wildcard_cors_origin_forbidden"):
        configured_cors_origins("*")
    with pytest.raises(ValueError, match="cors_origin_must_be_exact_http_origin"):
        configured_cors_origins("https://trade.example/path")


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1"])
def test_loopback_writes_remain_available(peer):
    assert peer_is_loopback(peer)
    assert remote_write_is_authorized(peer, "", token="")


def test_non_loopback_write_requires_explicit_bearer_token():
    peer = "192.168.1.20"
    assert not remote_write_is_authorized(peer, "", token="")
    assert not remote_write_is_authorized(peer, "Bearer wrong", token="secret")
    assert remote_write_is_authorized(peer, "Bearer secret", token="secret")
    assert not remote_write_is_authorized("unknown-peer", "Bearer secret", token="secret")


def test_existing_authenticated_write_routes_keep_their_own_auth_contract():
    assert route_has_existing_write_auth("/api/c6/auth/login")
    assert route_has_existing_write_auth("/api/portfolio/build")
    assert route_has_existing_write_auth("/api/research/knowledge/*path")
    assert route_has_existing_write_auth("/api/settings/jvquant")
    assert not route_has_existing_write_auth("/api/watchlist/add")
