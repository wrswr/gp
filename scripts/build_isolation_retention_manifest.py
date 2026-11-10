"""Inventory isolated Lumo copies before code/dependency cleanup.

This command is intentionally non-destructive.  It emits a deterministic
manifest that separates market-data payloads and their provenance from source
code, dependencies, test outputs, and unrelated user files.  Cleanup is only
allowed after a human reviews the manifest and the migrated ``dev`` tree has
passed its offline regression gate.

Example (PowerShell):
    python scripts/build_isolation_retention_manifest.py \
      --root E:/lumo-trade-lab-20261022/lab_tmp \
      --root E:/lumo-trade-lab-20261022/lab_tmp/coordinator_isolated_patch_20261023 \
      --output E:/lumo-trade/docs/implementation/ISOLATION_DATA_RETENTION_MANIFEST_20261109.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Iterable


CODE_EXTENSIONS = {
    ".py", ".pyc", ".js", ".ts", ".tsx", ".jsx", ".jsonc", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".ps1", ".bat", ".cmd", ".sh", ".sql", ".html",
    ".css", ".scss", ".lock",
}
DEPENDENCY_MARKERS = {
    ".venv", "venv", "site-packages", "node_modules", "wheels", "pip-cache",
    "__pycache__", ".pytest_cache", "dist", "build", "install", "runtime",
    # Isolated acceptance bundles may vendor native headers, type stubs and
    # wheel/tooling payloads outside a conventional virtualenv directory.
    "optional-deps", "optional_deps", "vendor", "tooling", "include",
}
DATA_MARKERS = {
    "bars", "ohlcv", "kline", "market", "stock", "stocks", "prepared",
    "qlib_inputs", "public_data_intake", "source_ohlcv", "parquet", "sqlite",
}
STOCK_DATA_PATH_MARKERS = {
    "ashare", "a_share", "qlib", "5min", "1min", "daily", "bars", "kline",
    "ohlcv", "tdx", "sina", "market_data", "investment_data", "stock_data",
}
PROVENANCE_MARKERS = {
    "manifest", "receipt", "coverage", "provenance", "sha256", "hash", "integrity",
}
DATA_EXTENSIONS = {
    ".csv", ".jsonl", ".parquet", ".feather", ".sqlite", ".duckdb", ".db", ".arrow",
}
STOCK_DATA_ARCHIVE_EXTENSIONS = {".zip", ".tar", ".gz", ".tgz", ".7z", ".rar"}
BINARY_DEPENDENCY_EXTENSIONS = {
    ".pyd", ".dll", ".so", ".dylib", ".exe", ".msi", ".whl", ".pyc",
}


def _directory_size(root: Path) -> int:
    """Return a best-effort byte total without constructing Path objects for every file."""
    total = 0
    pending = [str(root)]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as items:
                for item in items:
                    try:
                        if item.is_dir(follow_symlinks=False):
                            pending.append(item.path)
                        elif item.is_file(follow_symlinks=False):
                            total += item.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _segments(path: Path) -> set[str]:
    return {part.lower() for part in path.parts}


def _classify(path: Path) -> tuple[str, str]:
    segments = _segments(path)
    name = path.name.lower()
    path_text = str(path).lower().replace("\\", "/")
    suffix = path.suffix.lower()
    if segments & DEPENDENCY_MARKERS:
        return "dependency", "delete_after_dev_regression"
    if suffix in BINARY_DEPENDENCY_EXTENSIONS:
        return "dependency", "delete_after_dev_regression"
    if suffix in CODE_EXTENSIONS:
        # JSON/YAML under a data intake directory may be data or provenance;
        # only explicit source/config/test paths are treated as code here.
        if suffix in {".json", ".yaml", ".yml"} and segments & DATA_MARKERS:
            pass
        else:
            return "code_or_configuration", "migrate_or_delete_from_isolation"
    # Stock-data archives and database snapshots often use generic archive
    # suffixes.  Keep them as reviewable data candidates when the surrounding
    # path explicitly identifies an A-share/market-data payload; binaries in
    # tooling or dependency directories were already excluded above.
    if suffix in STOCK_DATA_ARCHIVE_EXTENSIONS and any(
        marker in path_text for marker in STOCK_DATA_PATH_MARKERS
    ):
        return "stock_data_candidate", "retain_only_after_stock_data_review"
    if suffix in DATA_EXTENSIONS or segments & DATA_MARKERS:
        if any(marker in name for marker in PROVENANCE_MARKERS) or segments & PROVENANCE_MARKERS:
            return "provenance_metadata", "retain_with_stock_data"
        return "stock_data_candidate", "retain_only_after_stock_data_review"
    if any(marker in name for marker in PROVENANCE_MARKERS):
        return "provenance_metadata", "retain_with_stock_data"
    return "non_stock_artifact", "delete_after_manifest_review"


def _iter_files(roots: Iterable[Path], *, hash_dependencies: bool = False):
    seen: set[str] = set()
    for root in roots:
        root = root.resolve()
        if not root.exists():
            continue
        for current, dirnames, filenames in os.walk(root):
            current_path = Path(current)
            pruned = []
            for dirname in list(dirnames):
                candidate = current_path / dirname
                if not hash_dependencies and dirname.lower() in DEPENDENCY_MARKERS:
                    total = _directory_size(candidate)
                    yield root, candidate / "<dependency-directory>", total
                else:
                    pruned.append(dirname)
            dirnames[:] = pruned
            for filename in filenames:
                path = current_path / filename
                key = str(path).lower()
                if key in seen:
                    continue
                seen.add(key)
                yield root, path, None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", action="append", required=True, help="Isolation root to scan; repeatable")
    parser.add_argument("--output", required=True, help="JSON manifest path")
    parser.add_argument("--hash-dependencies", action="store_true", help="Hash every dependency file (slow; default records directory totals)")
    parser.add_argument("--no-file-hashes", action="store_true", help="List files without hashing payloads (for large-data inventory)")
    args = parser.parse_args()
    roots = [Path(value) for value in args.root]
    entries = []
    totals: dict[str, int] = {}
    for root, path, directory_size in _iter_files(roots, hash_dependencies=args.hash_dependencies):
        category, action = _classify(path)
        if directory_size is not None:
            size = directory_size
        else:
            try:
                size = path.stat().st_size
            except OSError:
                # Test runners can remove temporary files while an inventory is
                # in progress; record the stable files and continue.
                continue
        totals[category] = totals.get(category, 0) + size
        try:
            digest = None if directory_size is not None or args.no_file_hashes else _sha256(path)
        except OSError:
            continue
        entries.append({
            "root": str(root),
            "path": str(path.relative_to(root)),
            "bytes": size,
            "sha256": digest,
            "category": category,
            "action": action,
        })
    entries.sort(key=lambda item: (item["root"].lower(), item["path"].lower()))
    payload = {
        "manifest_version": "isolation-retention-v1",
        "generated_by": "scripts/build_isolation_retention_manifest.py",
        "destructive_cleanup_allowed": False,
        "retention_policy": {
            "retain": ["stock_data_candidate", "provenance_metadata"],
            "migrate_or_remove": ["code_or_configuration", "dependency", "non_stock_artifact"],
            "manual_review_required": ["stock_data_candidate"],
        },
        "roots": [str(root.resolve()) for root in roots],
        "totals_bytes_by_category": totals,
        "files": entries,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"files": len(entries), "totals_bytes_by_category": totals}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
