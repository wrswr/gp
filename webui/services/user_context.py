"""Request-scoped account identity and per-account storage roots."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator

_user_id: ContextVar[str | None] = ContextVar("lumo_user_id", default=None)
_base_root: ContextVar[Path | None] = ContextVar("lumo_base_root", default=None)


def current_user_id() -> str | None:
    return _user_id.get()


def tenant_root(base_root: Path, user_id: str | None = None) -> Path:
    base = Path(base_root).expanduser()
    uid = user_id if user_id is not None else current_user_id()
    # The shared/legacy context keeps the original single-user data directory.
    root = base if uid == "legacy" else (base / "accounts" / uid if uid else base)
    root.mkdir(parents=True, exist_ok=True)
    return root


@contextmanager
def user_scope(user_id: str | None, base_root: Path | None = None) -> Iterator[None]:
    user_token = _user_id.set(user_id)
    base_token = _base_root.set(Path(base_root) if base_root else None)
    try:
        yield
    finally:
        _base_root.reset(base_token)
        _user_id.reset(user_token)


def active_root() -> Path | None:
    base = _base_root.get()
    uid = current_user_id()
    return tenant_root(base, uid) if base is not None and uid else None
