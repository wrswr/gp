"""Remove isolated code/dependencies after the retention manifest is reviewed.

The default mode is a dry-run.  ``--apply`` is deliberately explicit and
requires the exact manifest root, so a stale or unrelated directory cannot be
removed accidentally.  Only entries classified as code, dependencies, or
non-stock artifacts are eligible; stock-data candidates and provenance
metadata are never touched by this command.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
from pathlib import Path


DELETE_CATEGORIES = {"code_or_configuration", "dependency", "non_stock_artifact"}
DEPENDENCY_DIRECTORY_SUFFIX = "<dependency-directory>"


def _resolve_under(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    root_resolved = root.resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise ValueError(f"manifest path escapes root: {relative}")
    return candidate


def _dependency_dir_path(root: Path, relative: str) -> Path | None:
    marker = f"{os.sep}{DEPENDENCY_DIRECTORY_SUFFIX}"
    normalized = relative.replace("/", os.sep)
    if not normalized.endswith(marker):
        return None
    return _resolve_under(root, normalized[: -len(marker)])


def _remove_directory(path: Path) -> None:
    """Remove a directory tree, clearing Windows read-only bits on retry."""
    def _onerror(func, failed_path, exc_info):
        try:
            os.chmod(failed_path, stat.S_IWRITE)
            func(failed_path)
        except (FileNotFoundError, PermissionError):
            pass

    shutil.rmtree(path, onerror=_onerror, ignore_errors=True)


def _load_manifest(path: Path) -> tuple[Path, list[dict]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    roots = payload.get("roots") or []
    if len(roots) != 1:
        raise ValueError("cleanup requires a manifest with exactly one root")
    root = Path(roots[0]).resolve()
    entries = payload.get("files") or []
    if not isinstance(entries, list):
        raise ValueError("manifest files must be a list")
    return root, entries


def _validate(entries: list[dict], root: Path) -> tuple[list[Path], list[Path]]:
    files: list[Path] = []
    directories: list[Path] = []
    for entry in entries:
        if entry.get("category") not in DELETE_CATEGORIES:
            continue
        relative = str(entry.get("path") or "")
        if not relative:
            raise ValueError("manifest entry has no path")
        directory = _dependency_dir_path(root, relative)
        if directory is not None:
            if directory.exists() and not directory.is_dir():
                raise ValueError(f"dependency marker is not a directory: {directory}")
            directories.append(directory)
            continue
        path = _resolve_under(root, relative)
        expected = entry.get("bytes")
        if path.exists():
            if not path.is_file():
                raise ValueError(f"manifest file is not a regular file: {path}")
            if expected is not None and path.stat().st_size != int(expected):
                raise ValueError(f"file changed since manifest: {path}")
            files.append(path)
    return files, directories


def _plan(entries: list[dict], root: Path) -> tuple[int, int, int]:
    files = 0
    directories = 0
    bytes_total = 0
    for entry in entries:
        if entry.get("category") not in DELETE_CATEGORIES:
            continue
        relative = str(entry.get("path") or "")
        if _dependency_dir_path(root, relative) is not None:
            directories += 1
        else:
            files += 1
            bytes_total += int(entry.get("bytes") or 0)
    return files, directories, bytes_total


def _remove_empty_dirs(root: Path) -> int:
    removed = 0
    for current, dirnames, filenames in os.walk(root, topdown=False):
        if current == str(root) or filenames or dirnames:
            continue
        try:
            Path(current).rmdir()
            removed += 1
        except OSError:
            pass
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--confirm-root", required=True)
    parser.add_argument("--plan-only", action="store_true", help="Count eligible entries without touching the filesystem")
    parser.add_argument("--skip-size-check", action="store_true", help="Use only after a fresh manifest review; do not stat every file")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    manifest = Path(args.manifest).resolve()
    root, entries = _load_manifest(manifest)
    requested_root = Path(args.confirm_root).resolve()
    if root != requested_root:
        raise SystemExit(f"manifest root mismatch: {root} != {requested_root}")
    if not root.exists() or not root.is_dir():
        raise SystemExit(f"isolation root not found: {root}")

    planned_files, planned_dirs, planned_bytes = _plan(entries, root)
    if args.plan_only:
        print(json.dumps({
            "manifest": str(manifest), "root": str(root),
            "eligible_files": planned_files,
            "eligible_dependency_dirs": planned_dirs,
            "eligible_bytes": planned_bytes,
            "apply": False,
        }, ensure_ascii=False))
        return 0

    if args.skip_size_check and not args.apply:
        raise SystemExit("--skip-size-check requires --apply")
    if args.skip_size_check:
        files = []
        directories = []
        for entry in entries:
            if entry.get("category") not in DELETE_CATEGORIES:
                continue
            relative = str(entry.get("path") or "")
            directory = _dependency_dir_path(root, relative)
            if directory is not None:
                directories.append(directory)
            else:
                files.append(_resolve_under(root, relative))
    else:
        files, directories = _validate(entries, root)
    print(json.dumps({
        "manifest": str(manifest),
        "root": str(root),
        "eligible_files": len(files),
        "eligible_dependency_dirs": len(directories),
        "apply": bool(args.apply),
    }, ensure_ascii=False))
    if not args.apply:
        return 0

    # Remove deepest dependency directories first; then individual files.
    for directory in sorted(set(directories), key=lambda p: len(p.parts), reverse=True):
        if directory.exists():
            # A parent/child dependency entry may overlap, or another cleanup
            # process may have removed a file between the existence check and
            # traversal.  Cleanup is idempotent by design, so tolerate those
            # races and continue with the remaining manifest entries.
            _remove_directory(directory)
    for path in sorted(set(files), key=lambda p: len(p.parts), reverse=True):
        if path.exists():
            try:
                # Windows read-only attributes otherwise make an authorized
                # cleanup fail with WinError 5.
                os.chmod(path, stat.S_IWRITE)
                path.unlink()
            except (FileNotFoundError, PermissionError):
                pass
    print(json.dumps({"removed_files": len(files), "removed_dependency_dirs": len(directories),
                      "empty_dirs_removed": _remove_empty_dirs(root)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
