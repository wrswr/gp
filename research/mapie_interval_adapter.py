"""Read-only MAPIE availability gate for the P7 interval candidate.

This module does not install, import, fit, or call MAPIE. It only checks an
explicit local lock file and the local package metadata, then returns a
separate dependency/API status. A future implementation must pin and review
the exact MAPIE API before producing candidate intervals.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import re
from pathlib import Path
from typing import Any


_PIN_RE = re.compile(r"^\s*mapie\s*==\s*([A-Za-z0-9_.+-]+)\s*(?:#.*)?$", re.IGNORECASE)


def inspect_mapie_candidate(*, candidate_requested: bool, lock_file: Path) -> dict[str, Any]:
    """Report whether a locally pinned MAPIE candidate can be considered.

    Both arguments are mandatory so callers cannot silently opt into MAPIE or
    inherit a dependency/lock-file default. The lock file is read only.
    """
    if not isinstance(candidate_requested, bool):
        return _result("rejected", "mapie_candidate_request_invalid")
    if not candidate_requested:
        return _result("skipped", "mapie_candidate_not_requested")
    if not isinstance(lock_file, Path) or not lock_file.is_file():
        return _result("blocked_mapie_dependency_unavailable", "mapie_lock_file_missing")

    try:
        raw = lock_file.read_bytes()
    except OSError:
        return _result("blocked_mapie_dependency_unavailable", "mapie_lock_file_unreadable")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _result("blocked_mapie_dependency_unavailable", "mapie_lock_file_encoding_invalid")

    pins = [match.group(1) for line in text.splitlines() if (match := _PIN_RE.fullmatch(line))]
    if len(pins) != 1:
        return _result("blocked_mapie_dependency_unavailable", "mapie_exact_pin_missing_or_ambiguous", lock_sha256=_sha256(raw))

    locked_version = pins[0]
    try:
        installed_version = importlib.metadata.version("mapie")
    except importlib.metadata.PackageNotFoundError:
        return _result(
            "blocked_mapie_dependency_unavailable",
            "mapie_package_not_installed",
            locked_version=locked_version,
            lock_sha256=_sha256(raw),
        )
    except (importlib.metadata.MetadataNotFoundError, OSError):
        return _result(
            "blocked_mapie_dependency_unavailable",
            "mapie_package_metadata_unavailable",
            locked_version=locked_version,
            lock_sha256=_sha256(raw),
        )

    if installed_version != locked_version:
        return _result(
            "blocked_mapie_dependency_unavailable",
            "mapie_installed_version_does_not_match_lock",
            locked_version=locked_version,
            installed_version=installed_version,
            lock_sha256=_sha256(raw),
        )

    # No API/version pair has been independently reviewed and frozen in this
    # isolated P7-A slice; do not guess an API or fabricate candidate output.
    return _result(
        "blocked_mapie_dependency_unavailable",
        "mapie_api_version_pair_not_frozen",
        locked_version=locked_version,
        installed_version=installed_version,
        lock_sha256=_sha256(raw),
    )


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _result(status: str, reason_code: str, **details: Any) -> dict[str, Any]:
    blocked_mapie = status == "blocked_mapie_dependency_unavailable"
    return {
        "candidate": "mapie",
        "status": status,
        "reason_code": status if blocked_mapie else reason_code,
        "detail_reason_code": reason_code if blocked_mapie else None,
        "interval": None,
        "effect_status": "not_confirmed",
        **details,
    }


__all__ = ["inspect_mapie_candidate"]
