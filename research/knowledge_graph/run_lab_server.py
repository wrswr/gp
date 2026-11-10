"""Opt-in local HTTP entry point for the research API.

The primary web application mounts the same research app in-process; this
runner remains a standalone local entry point and does not alter the formal
prediction or trading chain.
"""
from __future__ import annotations

import base64
import binascii
import hmac
import os
from pathlib import Path

from flask import Response, request

from .lab_app import create_isolated_lab_app

_PREFIX = "/api/research/knowledge"


def _authorization_matches(header: str, expected_token: str) -> bool:
    """Accept API Bearer tokens and browser Basic-auth passwords."""
    if not isinstance(header, str):
        return False
    scheme, separator, credential = header.partition(" ")
    if not separator:
        return False
    if scheme.lower() == "bearer":
        return hmac.compare_digest(credential.strip(), expected_token)
    if scheme.lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(credential.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    username, separator, password = decoded.partition(":")
    user_ok = hmac.compare_digest(username, "research")
    password_ok = hmac.compare_digest(password, expected_token)
    return bool(separator and user_ok and password_ok)


def create_research_http_app(
    *, token: str, research_root: str | Path | None = None,
    allowed_root: str | Path | None = None,
    enable_local_semantic_index: bool = False,
):
    """Create the separately served research app; reject weak/missing tokens."""
    if not isinstance(token, str) or len(token) < 32:
        raise ValueError("research_token_must_be_at_least_32_characters")

    def authorize_request() -> bool:
        return _authorization_matches(request.headers.get("Authorization", ""), token)

    app = create_isolated_lab_app(
        authorize_request=authorize_request,
        enable_local_semantic_index=enable_local_semantic_index,
        research_root=research_root,
        allowed_root=allowed_root,
    )

    @app.before_request
    def _browser_auth_challenge():
        if request.path == _PREFIX or request.path.startswith(_PREFIX + "/"):
            if not authorize_request():
                return Response(
                    "Research authentication required\n",
                    status=401,
                    headers={"WWW-Authenticate": 'Basic realm="Lumo Trade research", charset="UTF-8"'},
                    mimetype="text/plain",
                )
        return None

    app.config["LUMO_RESEARCH_HTTP_ONLY"] = True
    return app


def main() -> None:
    token = os.environ.get("LUMO_RESEARCH_TOKEN", "")
    if len(token) < 32:
        raise SystemExit("Set a random LUMO_RESEARCH_TOKEN (at least 32 characters) in the untracked .env file.")
    root_value = os.environ.get("LUMO_KG_RESEARCH_ROOT", "")
    research_root = Path(root_value) if root_value else None
    allowed_value = os.environ.get("LUMO_KG_RESEARCH_ALLOWED_ROOT", "")
    allowed_root = Path(allowed_value) if allowed_value else None
    if research_root is not None and allowed_root is None:
        raise SystemExit("LUMO_KG_RESEARCH_ALLOWED_ROOT is required when LUMO_KG_RESEARCH_ROOT is configured.")
    enable_semantic = os.environ.get("LUMO_RESEARCH_ENABLE_LOCAL_SEMANTIC_INDEX", "0") == "1"
    host = os.environ.get("LUMO_RESEARCH_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("LUMO_RESEARCH_PORT", "7071"))
    except ValueError as exc:
        raise SystemExit("LUMO_RESEARCH_PORT must be an integer") from exc
    if not 1 <= port <= 65535:
        raise SystemExit("LUMO_RESEARCH_PORT must be between 1 and 65535")
    app = create_research_http_app(
        token=token,
        research_root=research_root,
        allowed_root=allowed_root,
        enable_local_semantic_index=enable_semantic,
    )
    from waitress import serve
    serve(app, host=host, port=port, threads=4)


if __name__ == "__main__":
    main()
