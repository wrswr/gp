"""Read-only C5 session authentication against the configured account database.

The caller must pass every raw Authorization field value, preserving duplicates.
This module never creates an account database, changes session state, or logs a
credential. It returns only a validated non-legacy user ID; failures are raised
as :class:`PortfolioAuthError` with an HTTP status and stable reason code.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from collections.abc import Iterable


# AuthService._new_session() currently issues secrets.token_urlsafe(40): 54
# unpadded base64url characters. Bind acceptance to that existing issuer.
_BEARER = re.compile(r"(?i:Bearer) ([A-Za-z0-9_-]{54})\Z")
_USER_ID = re.compile(r"[0-9a-f]{32}\Z")
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class PortfolioAuthError(Exception):
    """Authentication failure safe to map to an HTTP error response."""

    def __init__(self, status_code: int, reason_code: str) -> None:
        self.status_code = status_code
        self.reason_code = reason_code
        super().__init__(reason_code)


def _unauthorized(reason_code: str) -> PortfolioAuthError:
    return PortfolioAuthError(401, reason_code)


def _has_reparse_component(path: Path) -> bool:
    """Reject symlinks and platform reparse points along an absolute path."""
    absolute = Path(os.path.abspath(os.fspath(path)))
    current = Path(absolute.anchor)
    if not current.anchor:
        return True
    if _is_reparse(os.lstat(current)):
        return True
    for part in absolute.parts[1:]:
        current = current / part
        if _is_reparse(os.lstat(current)):
            return True
    return False


def _is_reparse(info: os.stat_result) -> bool:
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT))


def _strictly_below(root: Path, candidate: Path) -> bool:
    """Return true only when candidate is a strict descendant of root."""
    root_text = os.path.normcase(os.path.abspath(os.fspath(root)))
    candidate_text = os.path.normcase(os.path.abspath(os.fspath(candidate)))
    try:
        return (candidate_text != root_text
                and os.path.commonpath((root_text, candidate_text)) == root_text)
    except (OSError, ValueError):
        return False


def _authorization_token(values: Iterable[str] | str | None) -> str:
    """Parse one Authorization value; callers must preserve duplicate fields."""
    if values is None:
        raise _unauthorized("authorization_missing")
    if isinstance(values, str):
        raw_values = (values,)
    else:
        try:
            raw_values = tuple(values)
        except TypeError:
            raise _unauthorized("authorization_header_invalid") from None

    if not raw_values:
        raise _unauthorized("authorization_missing")
    if len(raw_values) != 1:
        raise _unauthorized("authorization_header_duplicate")
    value = raw_values[0]
    if not isinstance(value, str):
        raise _unauthorized("authorization_header_invalid")
    match = _BEARER.fullmatch(value)
    if match is None:
        raise _unauthorized("authorization_header_invalid")
    return match.group(1)


def _readonly_database_uri() -> str:
    raw_root = os.environ.get("C5_AUTH_ROOT")
    if raw_root is None or not raw_root.strip():
        raise PortfolioAuthError(503, "auth_root_not_configured")

    root = Path(raw_root).expanduser()
    if not root.is_absolute():
        raise PortfolioAuthError(503, "auth_root_invalid")
    try:
        configured_root = Path(os.path.abspath(os.fspath(root)))
        database = configured_root / "data" / "accounts.sqlite3"
        if (_has_reparse_component(configured_root)
                or _has_reparse_component(database)):
            raise PortfolioAuthError(503, "auth_store_unavailable")
        if (not configured_root.is_dir()
                or not stat.S_ISREG(os.lstat(database).st_mode)):
            raise PortfolioAuthError(503, "auth_store_unavailable")
        canonical_root = configured_root.resolve(strict=True)
        canonical_database = database.resolve(strict=True)
        if (not canonical_database.is_file()
                or not _strictly_below(canonical_root, canonical_database)):
            raise PortfolioAuthError(503, "auth_store_unavailable")
        return canonical_database.as_uri() + "?mode=ro"
    except PortfolioAuthError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise PortfolioAuthError(503, "auth_store_unavailable") from None


def resolve_portfolio_user_id(authorization_values: Iterable[str] | str | None) -> str:
    """Validate one bearer session and return its strict, non-legacy user ID.

    ``authorization_values`` must contain every Authorization header field
    value, not a value selected by a last-wins mapping. No value or multiple
    values fail with 401. A coalesced value (for example, comma-separated
    credentials) also fails the exact Bearer grammar.

    Error classes: missing/malformed/duplicate/unknown/expired credentials are
    401; the legacy shared identity is 403; configuration, storage, schema, or
    persisted identity faults are 503. Root configuration is checked first,
    so a missing/invalid auth root returns 503 even when credentials are also
    absent. No exception contains or logs the token.
    """
    database_uri = _readonly_database_uri()
    token = _authorization_token(authorization_values)
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()

    try:
        connection = sqlite3.connect(database_uri, uri=True, timeout=3.0)
        try:
            connection.execute("PRAGMA query_only = ON")
            row = connection.execute(
                """SELECT u.id, s.expires_at
                   FROM sessions AS s
                   LEFT JOIN users AS u ON u.id = s.user_id
                   WHERE s.token_hash = ?""",
                (token_hash,),
            ).fetchone()
        finally:
            connection.close()
    except (sqlite3.Error, OSError, ValueError):
        raise PortfolioAuthError(503, "auth_store_unavailable") from None

    if row is None:
        raise _unauthorized("session_token_invalid")
    user_id, expires_at = row
    if type(expires_at) is not int:
        raise PortfolioAuthError(503, "auth_session_record_invalid")
    if expires_at <= int(time.time()):
        raise _unauthorized("session_token_expired")
    if user_id == "legacy":
        raise PortfolioAuthError(403, "legacy_identity_forbidden")
    if not isinstance(user_id, str) or _USER_ID.fullmatch(user_id) is None:
        raise PortfolioAuthError(503, "auth_identity_invalid")
    return user_id
