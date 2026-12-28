import pytest

from webui.services.http_security import (
    configured_cors_origins,
    peer_is_loopback,
    remote_write_is_authorized,
    remote_write_route_is_authorized,
    request_origin_is_https,
    request_origin_is_same_host,
    request_peer_is_local,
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
    assert route_has_existing_write_auth("/api/research/knowledge/*path")
    assert not route_has_existing_write_auth("/api/portfolio/build")
    assert not route_has_existing_write_auth("/api/portfolio/:portfolio_id/review")
    assert not route_has_existing_write_auth("/api/c6/auth/login")
    assert not route_has_existing_write_auth("/api/research/knowledge/some-real-path")
    assert not route_has_existing_write_auth("/api/watchlist/add")


@pytest.mark.parametrize("peer", ["192.168.1.20", "172.20.0.4"])
@pytest.mark.parametrize("authorization,token", [
    ("", ""),
    ("Bearer wrong", "secret"),
    ("Bearer secret", "secret"),
])
def test_remote_post_token_is_independent_of_login_setting(
    peer, authorization, token
):
    # A generic write has no account session contract.
    expected = authorization == "Bearer secret" and token == "secret"
    assert remote_write_route_is_authorized(
        "/api/watchlist/add", peer, authorization, token=token,
        account_session_authenticated=False,
    ) is expected


@pytest.mark.parametrize("login_required", [False, True])
@pytest.mark.parametrize("peer", ["192.168.1.20", "172.20.0.4"])
@pytest.mark.parametrize("authorization,token", [
    ("", ""),
    ("Bearer wrong", "secret"),
    ("Bearer secret", "secret"),
])
@pytest.mark.parametrize("session_authenticated", [False, True])
def test_account_route_needs_valid_session_or_remote_token(
    login_required, peer, authorization, token, session_authenticated
):
    # login_required by itself is not proof; this bit is set only after the
    # outer account wrapper has resolved a valid session.
    session_ok = bool(login_required and session_authenticated)
    bearer_matches = authorization == "Bearer secret" and token == "secret"
    expected = bearer_matches or session_ok
    assert remote_write_route_is_authorized(
        "/api/watchlist/add", peer, authorization, token=token,
        account_session_authenticated=session_ok,
    ) is expected


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
def test_loopback_post_routes_remain_available_without_remote_token(peer):
    assert remote_write_route_is_authorized(
        "/api/watchlist/add", peer, "", token="",
        account_session_authenticated=False,
    )


@pytest.mark.parametrize("route", [
    "/api/research/knowledge/*path",
])
def test_research_write_exception_remains_explicit(route):
    assert remote_write_route_is_authorized(
        route, "192.168.1.20", "", token="",
        account_session_authenticated=False,
    )


@pytest.mark.parametrize("route", [
    "/api/portfolio/build",
    "/api/portfolio/:portfolio_id/review",
])
def test_portfolio_remote_writes_no_longer_bypass_remote_token(route):
    assert not remote_write_route_is_authorized(
        route, "192.168.1.20", "", token="",
        account_session_authenticated=False,
    )
    assert remote_write_route_is_authorized(
        route, "192.168.1.20", "Bearer remote-secret", token="remote-secret",
        account_session_authenticated=False,
    )


def test_api_token_compatibility_and_auth_required_loopback_mode(monkeypatch):
    monkeypatch.delenv("LUMO_REMOTE_WRITE_TOKEN", raising=False)
    monkeypatch.setenv("LUMO_API_TOKEN", "compat-secret")
    monkeypatch.delenv("LUMO_AUTH_REQUIRED", raising=False)
    assert remote_write_is_authorized("192.168.1.20", "Bearer compat-secret")
    assert not remote_write_is_authorized("192.168.1.20", "Bearer wrong")
    assert remote_write_is_authorized("127.0.0.1", "")

    monkeypatch.setenv("LUMO_AUTH_REQUIRED", "1")
    assert not remote_write_is_authorized("127.0.0.1", "")
    assert remote_write_is_authorized("127.0.0.1", "Bearer compat-secret")
    assert not remote_write_route_is_authorized(
        "/api/research/knowledge/*path", "127.0.0.1", "",
        account_session_authenticated=False,
    )


def test_post_guard_does_not_change_get_read_contract():
    # The guard is attached only by _native_post. GET read routes retain their
    # existing account/service behavior and are audited separately.
    assert not route_has_existing_write_auth("/api/watchlist")


def test_proxy_mode_treats_loopback_tunnel_as_remote_without_trusting_forwarded_headers(monkeypatch):
    assert request_peer_is_local("127.0.0.1", trust_proxy_mode=False)
    assert not request_peer_is_local("127.0.0.1", trust_proxy_mode=True)
    assert not remote_write_is_authorized("127.0.0.1", "", token="", force_remote=True)
    assert remote_write_is_authorized(
        "127.0.0.1", "Bearer proxy-write-secret", token="proxy-write-secret", force_remote=True,
    )
    monkeypatch.delenv("LUMO_CORS_ALLOW_ORIGINS", raising=False)
    spoofed = {
        "Host": "127.0.0.1:7070",
        "Origin": "https://public.example",
        "X-Forwarded-Host": "public.example",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-For": "203.0.113.55",
    }
    assert not request_origin_is_same_host(spoofed)
    assert request_origin_is_https(spoofed)
    monkeypatch.setenv("LUMO_CORS_ALLOW_ORIGINS", "https://public.example")
    assert request_origin_is_same_host(spoofed)
