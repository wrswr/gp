"""Sanitize optional TLS debug settings before HTTP libraries initialize."""
from __future__ import annotations

import logging
import os
from pathlib import Path


logger = logging.getLogger(__name__)


def disable_unavailable_ssl_keylogfile() -> bool:
    """Remove SSLKEYLOGFILE only when its configured destination is unusable.

    Some TLS libraries create their default SSL context during import. If a
    stale key-log path is inherited from a desktop environment, that import
    can fail before an adapter gets a chance to issue its first request.
    """
    keylog = os.environ.get("SSLKEYLOGFILE")
    if not keylog:
        return False
    try:
        target = Path(keylog).expanduser()
        parent = target.parent
        unavailable = (
            not parent.exists()
            or not parent.is_dir()
            or not os.access(parent, os.W_OK)
            or target.is_dir()
            or (target.exists() and not os.access(target, os.W_OK))
        )
    except (OSError, RuntimeError, ValueError):
        unavailable = True
    if not unavailable:
        return False

    os.environ.pop("SSLKEYLOGFILE", None)
    logger.warning(
        "Ignoring an unavailable SSLKEYLOGFILE path; TLS key logging is optional"
    )
    return True
