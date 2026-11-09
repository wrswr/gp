"""Offline installer for the hash-pinned C6 Kronos-mini model artifacts."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from webui.services.model_runtime import _artifact_tree_sha256


PINNED_ARTIFACTS = {
    "Kronos-mini": "eb654743c847176651d643be10fee06795123c8f2eac77852e5b78558bdb2a08",
    "Kronos-Tokenizer-2k": "2cc932c0c789aedd310cfbd3f3ad04b501157895bc7a4220df15118784547419",
}


class C6ModelArtifactInstallError(ValueError):
    pass


def install_pinned_kronos_mini(source_models: Path, user_root: Path) -> dict[str, str]:
    """Verify source artifacts and atomically install them without network access.

    Existing destinations are never overwritten. The function copies only the
    files included in the pinned tree hash (downloader `.cache` is excluded).
    """
    source_models = Path(source_models).resolve()
    destination_root = Path(user_root).resolve() / "models" / "c6-pinned"
    destination_root.mkdir(parents=True, exist_ok=True)
    installed: dict[str, str] = {}
    for name, expected_hash in PINNED_ARTIFACTS.items():
        source = source_models / name
        if _artifact_tree_sha256(source) != expected_hash:
            raise C6ModelArtifactInstallError(f"{name}_source_hash_mismatch")
        destination = destination_root / name
        if destination.exists():
            raise C6ModelArtifactInstallError(f"{name}_destination_exists")
        staging = destination_root / f".{name}.install-{uuid.uuid4().hex}"
        try:
            shutil.copytree(source, staging, ignore=shutil.ignore_patterns(".cache"))
            if _artifact_tree_sha256(staging) != expected_hash:
                raise C6ModelArtifactInstallError(f"{name}_installed_hash_mismatch")
            staging.replace(destination)
            installed[name] = expected_hash
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    return installed
