"""Verify an extracted local Qlib dataset against its intake file manifest."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
from pathlib import Path, PurePosixPath


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def verify(root: Path, manifest_path: Path) -> dict[str, object]:
    root = root.resolve(strict=True)
    manifest_path = manifest_path.resolve(strict=True)
    # Parse from the file handle rather than materializing a second copy of a
    # potentially large manifest in memory. Hash it separately in bounded
    # 1 MiB blocks below.
    with manifest_path.open("r", encoding="utf-8") as stream:
        manifest = json.load(stream)
    manifest_sha256 = sha256(manifest_path)
    entries = manifest.get("files")
    if not isinstance(entries, list) or manifest.get("file_count") != len(entries):
        raise ValueError("intake_manifest_file_count_invalid")
    seen: set[str] = set()
    tree = hashlib.sha256()
    total_size = 0
    entries.sort(key=lambda item: item["path"])
    for entry in entries:
        rel = entry.get("path")
        expected_size = entry.get("size")
        expected_hash = entry.get("sha256")
        if not isinstance(rel, str) or not isinstance(expected_size, int) or expected_size < 0:
            raise ValueError("intake_manifest_entry_invalid")
        p = PurePosixPath(rel)
        if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts) or "\\" in rel:
            raise ValueError(f"unsafe_manifest_path:{rel}")
        if rel in seen:
            raise ValueError(f"duplicate_manifest_path:{rel}")
        seen.add(rel)
        target = root.joinpath(*p.parts)
        current = root
        for part in p.parts:
            current = current / part
            st = current.lstat()
            if stat.S_ISLNK(st.st_mode):
                raise ValueError(f"symlink_rejected:{rel}")
        st = target.stat()
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"non_regular_file:{rel}")
        if st.st_size != expected_size:
            raise ValueError(f"size_mismatch:{rel}:{st.st_size}!={expected_size}")
        actual_hash = sha256(target)
        if actual_hash != expected_hash:
            raise ValueError(f"sha256_mismatch:{rel}")
        total_size += st.st_size
        tree.update(f"{actual_hash} {st.st_size} {rel}\n".encode("utf-8"))

    actual_paths: set[str] = set()
    for parent, dirs, files in os.walk(root, followlinks=False):
        base = Path(parent)
        for name in dirs:
            if (base / name).is_symlink():
                raise ValueError(f"symlink_directory_rejected:{(base / name).relative_to(root)}")
        for name in files:
            path = base / name
            if path.is_symlink():
                raise ValueError(f"symlink_file_rejected:{path.relative_to(root)}")
            actual_paths.add(path.relative_to(root).as_posix())
    unexpected = sorted(actual_paths - seen)
    missing = sorted(seen - actual_paths)
    if unexpected or missing:
        raise ValueError(json.dumps({"unexpected_files": unexpected[:20], "missing_files": missing[:20]}))
    if total_size != manifest.get("uncompressed_bytes"):
        raise ValueError(f"total_uncompressed_size_mismatch:{total_size}")
    return {
        "schema": "c6-f4-public-data-integrity-v1",
        "status": "verified",
        "dataset": manifest.get("dataset"),
        "manifest_sha256": manifest_sha256,
        "file_count": len(entries),
        "total_bytes": total_size,
        "tree_sha256": tree.hexdigest(),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True,
                        help="directory containing the manifest's cn_data/ prefix")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = verify(args.root, args.manifest)
    rendered = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.output:
        output = args.output.resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(rendered)
    print(json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
