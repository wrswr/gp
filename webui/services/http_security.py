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


def peer_is_loopback(peer: object) -> bool:
    """Trust only the socket peer address, never forwarded headers."""
    try:
        return ipaddress.ip_address(str(peer).strip()).is_loopback
    except ValueError:
        return False


def _peer_is_valid_ip(peer: object) -> bool:
    try:
        ipaddress.ip_address(str(peer).strip())
        return True
    except ValueError:
        return False


def remote_write_is_authorized(peer: object, authorization: object, token: str | None = None) -> bool:
    """Allow loopback writes or an explicit constant-time bearer-token match."""
    if peer_is_loopback(peer):
        return True
    if not _peer_is_valid_ip(peer):
        return False
    configured = os.environ.get("LUMO_REMOTE_WRITE_TOKEN", "") if token is None else token
    configured = str(configured or "").strip()
    supplied = str(authorization or "").strip()
    if not configured or not supplied.startswith("Bearer "):
        return False
    return hmac.compare_digest(supplied, f"Bearer {configured}")


def route_has_existing_write_auth(route: str) -> bool:
    """Routes below already enforce their own session/credential contract."""
    path = str(route or "")
    return path.startswith((
        "/api/c6/",
        "/api/portfolio/",
        "/api/research/knowledge/",
        "/api/settings/jvquant",
    ))
