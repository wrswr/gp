from __future__ import annotations

import pytest

from webui.services.c6_request_auth import (
    C6AuthenticationError,
    c6_request_user_scope,
    resolve_c6_request_identity,
)
from webui.services.user_context import current_user_id
from webui.services.auth_service import AuthService


class Headers:
    def __init__(self, values=None):
        self.values = values or []

    def get_all(self, name):
        assert name == "authorization"
        return list(self.values) or None


class Auth:
    def user_for_token(self, token):
        if token == "A" * 54:
            return {"id": "tenant-a", "username": "alice"}
        return None


def test_missing_duplicate_and_coalesced_authorization_fail_closed():
    for headers, expected in (
        (Headers(), "authorization_required"),
        (Headers([f"Bearer {'A' * 54}", f"Bearer {'B' * 54}"]),
         "authorization_header_ambiguous"),
        (Headers([f"Bearer {'A' * 54}, Bearer {'B' * 54}"]),
         "authorization_header_ambiguous"),
    ):
        with pytest.raises(C6AuthenticationError, match=expected):
            resolve_c6_request_identity(headers, Auth())


def test_robyn_headers_preserve_duplicate_authorization_and_are_rejected():
    """Exercise Robyn's real multi-value header container, not only a fake."""
    from robyn.robyn import Headers as RobynHeaders

    headers = RobynHeaders({})
    headers.append("Authorization", f"Bearer {'A' * 54}")
    headers.append("Authorization", f"Bearer {'B' * 54}")

    assert headers.get_all("authorization") == [
        f"Bearer {'A' * 54}",
        f"Bearer {'B' * 54}",
    ]
    with pytest.raises(C6AuthenticationError, match="authorization_header_ambiguous"):
        resolve_c6_request_identity(headers, Auth())


def test_invalid_expired_and_malformed_sessions_are_rejected():
    for value, expected in (
        ("Basic abc", "authorization_header_invalid"),
        ("Bearer short", "authorization_header_invalid"),
        (f"Bearer {'B' * 54}", "session_invalid_or_expired"),
    ):
        with pytest.raises(C6AuthenticationError, match=expected):
            resolve_c6_request_identity(Headers([value]), Auth())


def test_only_verified_session_binds_request_user_scope(tmp_path):
    assert current_user_id() is None


def test_real_auth_service_session_resolves_without_using_caller_user_id(tmp_path):
    auth = AuthService(tmp_path / "isolated-auth")
    user, token = auth.register("alice", "a-long-test-password")
    headers = Headers([f"Bearer {token}"])

    resolved = resolve_c6_request_identity(headers, auth)
    assert resolved == user
    with c6_request_user_scope(headers, auth, tmp_path / "isolated-data"):
        assert current_user_id() == user["id"]
    assert current_user_id() is None

    auth.logout(token)
    with pytest.raises(C6AuthenticationError, match="session_invalid_or_expired"):
        resolve_c6_request_identity(headers, auth)
    with c6_request_user_scope(Headers([f"Bearer {'A' * 54}"]), Auth(), tmp_path) as user:
        assert user == {"id": "tenant-a", "username": "alice"}
        assert current_user_id() == "tenant-a"
    assert current_user_id() is None
