from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from research.c6_public_parquet_audit import AuditError, verify_public_zip_against_manifest


def _bundle(tmp_path: Path, *, manifest_paths: dict[str, bytes] | None = None) -> tuple[Path, Path, dict]:
    files = manifest_paths or {"cn_data/raw/sample.bin": b"streamed sample payload"}
    archive_path = tmp_path / "cn_data.zip"
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    entries = [
        {"path": name, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        for name, content in files.items()
    ]
    archive_bytes = archive_path.read_bytes()
    manifest = {
        "dataset": "fixture/public",
        "archive": {
            "name": "cn_data.zip",
            "bytes": len(archive_bytes),
            "sha256": hashlib.sha256(archive_bytes).hexdigest(),
        },
        "file_count": len(entries),
        "uncompressed_bytes": sum(len(content) for content in files.values()),
        "files": entries,
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return archive_path, manifest_path, manifest


def test_stream_verifies_archive_and_each_member_without_extracting(tmp_path: Path) -> None:
    archive, manifest_path, _ = _bundle(tmp_path)

    result = verify_public_zip_against_manifest(archive, manifest_path)

    assert result["members_expected"] == result["members_verified"] == 1
    assert result["uncompressed_bytes_expected"] == result["uncompressed_bytes_verified"]
    assert result["integrity_status"] == "verified_against_publisher_manifest"
    assert result["redistribution_rights"] == "not_confirmed"
    assert result["product_source_admission"] == "not_accepted"
    assert not (tmp_path / "cn_data").exists()


def test_refuses_member_hash_that_does_not_match_publisher_manifest(tmp_path: Path) -> None:
    archive, manifest_path, manifest = _bundle(tmp_path)
    manifest["files"][0]["sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(AuditError, match="ARCHIVE_MEMBER_HASH_MISMATCH"):
        verify_public_zip_against_manifest(archive, manifest_path)


def test_refuses_unlisted_or_missing_archive_member(tmp_path: Path) -> None:
    archive, manifest_path, manifest = _bundle(tmp_path)
    manifest["files"].append({"path": "cn_data/extra", "size": 1, "sha256": "0" * 64})
    manifest["file_count"] = len(manifest["files"])
    manifest["uncompressed_bytes"] += 1
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(AuditError, match="ARCHIVE_MEMBER_INVENTORY_MISMATCH"):
        verify_public_zip_against_manifest(archive, manifest_path)


@pytest.mark.parametrize("name", ["../escape", "/absolute", "cn_data/../escape", "cn_data\\escape"])
def test_refuses_unsafe_manifest_paths(tmp_path: Path, name: str) -> None:
    archive, manifest_path, manifest = _bundle(tmp_path)
    manifest["files"][0]["path"] = name
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(AuditError, match="ARCHIVE_MANIFEST_PATH_UNSAFE"):
        verify_public_zip_against_manifest(archive, manifest_path)


def test_refuses_duplicate_manifest_paths(tmp_path: Path) -> None:
    archive, manifest_path, manifest = _bundle(tmp_path)
    manifest["files"].append(dict(manifest["files"][0]))
    manifest["file_count"] = len(manifest["files"])
    manifest["uncompressed_bytes"] *= 2
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(AuditError, match="ARCHIVE_MANIFEST_PATH_DUPLICATE"):
        verify_public_zip_against_manifest(archive, manifest_path)


def test_refuses_manifest_file_count_disagreement(tmp_path: Path) -> None:
    archive, manifest_path, manifest = _bundle(tmp_path)
    manifest["file_count"] = 2
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(AuditError, match="ARCHIVE_MANIFEST_FILE_COUNT_MISMATCH"):
        verify_public_zip_against_manifest(archive, manifest_path)
