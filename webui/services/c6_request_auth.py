"""Fail-closed request identity resolution for C6 HTTP handlers.

Only a unique Bearer session token from the server's account store establishes
identity. Caller-provided user IDs, query parameters, and JSON fields are never
used to select an account data root.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from http.cookies import SimpleCookie, CookieError
import re
from typing import Any, Iterator, Mapping

from webui.services.user_context import user_scope


_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{40,128}$")


class C6AuthenticationError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _authorization_values(headers: Any) -> list[str]:
    getter = getattr(headers, "get_all", None)
    if callable(getter):
        values = getter("authorization")
        if values is None:
            return []
        return [str(value) for value in values]
    if isinstance(headers, Mapping):
        values = [value for key, value in headers.items()
                  if str(key).casefold() == "authorization"]
        return [str(value) for value in values]
    return []


def _cookie_values(headers: Any) -> list[str]:
    getter = getattr(headers, "get_all", None)
    if callable(getter):
        try:
            values = getter("cookie")
        except (AssertionError, KeyError, TypeError, ValueError):
            return []
        return [] if values is None else [str(value) for value in values]
    if isinstance(headers, Mapping):
        return [str(value) for key, value in headers.items()
                if str(key).casefold() == "cookie"]
    return []


def c6_session_cookie_from_headers(headers: Any) -> str | None:
    """Read one opaque HttpOnly session cookie without accepting duplicates."""
    values = _cookie_values(headers)
    if not values:
        return None
    if len(values) != 1:
        raise C6AuthenticationError("session_cookie_ambiguous")
    try:
        parsed = SimpleCookie()
        parsed.load(values[0])
    except CookieError as exc:
        raise C6AuthenticationError("session_cookie_invalid") from exc
    morsel = parsed.get("lumo_c6_session")
    if morsel is None:
        return None
    token = morsel.value.strip()
    if not _TOKEN_RE.fullmatch(token):
        raise C6AuthenticationError("session_cookie_invalid")
    return token


def resolve_c6_request_identity(headers: Any, auth_service: Any) -> dict[str, str]:
    """Resolve one authenticated local account or raise a stable auth error."""
    token = bearer_token_from_headers(headers)
    user = auth_service.user_for_token(token)
    if not isinstance(user, Mapping):
        raise C6AuthenticationError("session_invalid_or_expired")
    user_id = user.get("id")
    username = user.get("username")
    if not isinstance(user_id, str) or not user_id or not isinstance(username, str) or not username:
        raise C6AuthenticationError("session_identity_invalid")
    return {"id": user_id, "username": username}


def bearer_token_from_headers(headers: Any) -> str:
    values = _authorization_values(headers)
    if not values:
        token = c6_session_cookie_from_headers(headers)
        if token is None:
            raise C6AuthenticationError("authorization_required")
        return token
    if len(values) != 1 or "," in values[0]:
        raise C6AuthenticationError("authorization_header_ambiguous")
    scheme, separator, token = values[0].strip().partition(" ")
    token = token.strip()
    if not separator or scheme.casefold() != "bearer" or not _TOKEN_RE.fullmatch(token):
        raise C6AuthenticationError("authorization_header_invalid")
    return token


@contextmanager
def c6_request_user_scope(headers: Any, auth_service: Any,
                          base_root: Path) -> Iterator[dict[str, str]]:
    """Bind a verified account to service path resolution for one request."""
    user = resolve_c6_request_identity(headers, auth_service)
    with user_scope(user["id"], base_root=Path(base_root)):
        yield user
