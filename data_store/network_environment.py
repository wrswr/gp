"""Small process-level guards for provider network access."""
from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


def clear_invalid_sslkeylogfile() -> bool:
    """Clear a stale TLS key-log path that prevents all Python TLS requests.

    OpenSSL opens ``SSLKEYLOGFILE`` while creating an SSL context. If a local
    capture tool was removed and the configured parent directory no longer
    exists, HTTPS fails with ``FileNotFoundError`` before a provider is reached.
    Valid user configuration is preserved; only an impossible target is cleared.
    """
    raw_path = os.environ.get("SSLKEYLOGFILE", "").strip()
    if not raw_path:
        return False
    try:
        path = Path(raw_path).expanduser()
        invalid = not path.parent.is_dir() or (path.exists() and not path.is_file())
    except (OSError, ValueError):
        invalid = True
    if not invalid:
        return False
    os.environ.pop("SSLKEYLOGFILE", None)
    logger.warning(
        "Ignoring SSLKEYLOGFILE because its target path is unavailable; "
        "TLS requests would otherwise fail before reaching data providers"
    )
    return True
