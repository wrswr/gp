"""Small, explicit HTTP boundary helpers for the single-owner WebUI."""

from __future__ import annotations

import hmac
import ipaddress
import os
from urllib.parse import urlsplit


def configured_cors_origins(raw: str | None = None) -> list[str]:
    """Return an exact origin allowlist; wildcard CORS is intentionally invalid."""
    value = os.environ.get("LUMO_CORS_ALLOW_ORIGINS", "") if raw is None else raw
    origins: list[str] = []
    for item in str(value or "").split(","):
        origin = item.strip().rstrip("/")
        if not origin:
            continue
        if origin == "*":
            raise ValueError("wildcard_cors_origin_forbidden")
        parsed = urlsplit(origin)
        if (parsed.scheme not in {"http", "https"} or not parsed.netloc
                or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("cors_origin_must_be_exact_http_origin")
        if origin not in origins:
            origins.append(origin)
    return origins


def request_origin_is_same_host(headers: object, allowed_origins: list[str] | None = None) -> bool:
    """Validate browser Origin against the direct Host or an exact allowlist.

    Forwarded host/proto headers are deliberately ignored. Reverse proxies
    that replace Host must configure an exact public origin allowlist.
    """
    def values(name: str) -> list[str]:
        getter = getattr(headers, "get_all", None)
        if callable(getter):
            result = getter(name)
            return [] if result is None else [str(item).strip() for item in result]
        if isinstance(headers, dict):
            return [str(value).strip() for key, value in headers.items()
                    if str(key).casefold() == name.casefold()]
        getter = getattr(headers, "get", None)
        value = getter(name) if callable(getter) else None
        return [] if value is None else [str(value).strip()]

    origins = values("origin")
    if len(origins) != 1 or not origins[0] or origins[0] == "null":
        return False
    origin = origins[0].rstrip("/")
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc
            or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment):
        return False
    exact = configured_cors_origins() if allowed_origins is None else allowed_origins
    if origin in exact:
        return True
    hosts = values("host")
    return len(hosts) == 1 and parsed.netloc.casefold() == hosts[0].casefold()


def request_origin_is_https(headers: object) -> bool:
    getter = getattr(headers, "get_all", None)
    if callable(getter):
        try:
            values = getter("origin")
        except (AssertionError, KeyError, TypeError, ValueError):
            values = None
    elif isinstance(headers, dict):
        values = [value for key, value in headers.items()
                  if str(key).casefold() == "origin"]
    else:
        getter = getattr(headers, "get", None)
        value = getter("origin") if callable(getter) else None
        values = [] if value is None else [value]
    if not values or len(values) != 1:
        return False
    try:
        return urlsplit(str(values[0]).strip()).scheme.casefold() == "https"
    except ValueError:
        return False


def peer_is_loopback(peer: object) -> bool:
    """Trust only the socket peer address, never forwarded headers."""
    try:
        address = ipaddress.ip_address(str(peer).strip())
        mapped = getattr(address, "ipv4_mapped", None)
        return bool(mapped.is_loopback) if mapped is not None else bool(address.is_loopback)
    except ValueError:
        return False


def proxy_mode_enabled(value: object | None = None) -> bool:
    raw = os.environ.get("LUMO_TRUST_PROXY_MODE", "") if value is None else value
    return str(raw or "").strip().casefold() in {"1", "true", "yes", "on"}


def api_auth_required(value: object | None = None) -> bool:
    """Enable token checks on loopback only when explicitly requested."""
    raw = os.environ.get("LUMO_AUTH_REQUIRED", "") if value is None else value
    return str(raw or "").strip().casefold() in {"1", "true", "yes", "on"}


def request_peer_is_local(peer: object, *, trust_proxy_mode: bool | None = None) -> bool:
    """Loopback is local only when the deployment has no local proxy tunnel."""
    if (proxy_mode_enabled() if trust_proxy_mode is None else bool(trust_proxy_mode)):
        return False
    return peer_is_loopback(peer)


def _peer_is_valid_ip(peer: object) -> bool:
    try:
        ipaddress.ip_address(str(peer).strip())
        return True
    except ValueError:
        return False


def remote_write_is_authorized(peer: object, authorization: object, token: str | None = None,
                               *, force_remote: bool = False) -> bool:
    """Allow local single-user access by default; remote/forced access needs a token."""
    if peer_is_loopback(peer) and not force_remote and not api_auth_required():
        return True
    if not _peer_is_valid_ip(peer):
        return False
    configured = token
    if configured is None:
        configured = (os.environ.get("LUMO_REMOTE_WRITE_TOKEN", "").strip()
                      or os.environ.get("LUMO_API_TOKEN", ""))
    configured = str(configured or "").strip()
    supplied = str(authorization or "").strip()
    if not configured or not supplied.startswith("Bearer "):
        return False
    return hmac.compare_digest(supplied, f"Bearer {configured}")


def route_has_existing_write_auth(route: str) -> bool:
    """Exact POST route templates whose handlers enforce their own auth.

    A new route must not inherit an exception merely because it shares a path
    prefix with an authenticated handler.
    """
    path = str(route or "")
    return path in {
        # Knowledge graph dispatch checks LUMO_RESEARCH_TOKEN.
        "/api/research/knowledge/*path",
    }


def remote_write_route_is_authorized(
    route: str,
    peer: object,
    authorization: object,
    token: str | None = None,
    *,
    account_session_authenticated: bool = False,
    force_remote: bool = False,
) -> bool:
    """Apply socket-peer auth unless this exact handler/session is authenticated.

    Callers may set account_session_authenticated only after the outer
    account-scope wrapper has successfully resolved a C6 user session.
    """
    if not api_auth_required() and (account_session_authenticated or route_has_existing_write_auth(route)):
        return True
    return remote_write_is_authorized(peer, authorization, token=token, force_remote=force_remote)
