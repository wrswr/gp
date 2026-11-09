from __future__ import annotations

import hashlib
import json
import tarfile
from io import BytesIO
from pathlib import Path

import pytest

from research.c6_qlib_tar_audit import (
    _QLIB_COMMIT,
    _parse_instrument_intervals,
    _safe_member_path,
    QlibTarAuditError,
    audit_qlib_tar_archive,
)


def _write_tar(path: Path, members: list[tuple[str, bytes, str]]) -> None:
    with tarfile.open(path, mode="w:gz") as archive:
        for name, payload, kind in members:
            info = tarfile.TarInfo(name)
            if kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = "../outside"
                info.size = 0
                archive.addfile(info)
                continue
            info.size = len(payload)
            archive.addfile(info, BytesIO(payload))


def _bundle(tmp_path: Path, *, target_date: str = "2024-01-03",
            extra: list[tuple[str, bytes, str]] | None = None,
            prepend: list[tuple[str, bytes, str]] | None = None,
            omit_volume: bool = False,
            omit_metadata: str | None = None,
            index_extra: bool = False,
            future_start: str = "2024-01-04",
            future_end: str = "2024-01-04") -> tuple[Path, Path]:
    archive_path = tmp_path / "qlib_bin.tar.gz"
    members = [
        ("qlib_bin/calendars/day.txt", b"2024-01-02\n2024-01-03\n", "file"),
        ("qlib_bin/calendars/day_future.txt", b"2024-01-02\n2024-01-03\n2024-01-04\n", "file"),
        ("qlib_bin/instruments/all.txt", b"SH600000\t2024-01-02\t2024-01-03\n", "file"),
        ("qlib_bin/features/SH600000/close.day.bin", b"12345678", "file"),
    ]
    for name in ("csi300.txt", "csi500.txt", "csi800.txt", "csi1000.txt", "csiall.txt"):
        payload = b"SH600000\t2024-01-02\t2024-01-03\n"
        if name == "csi300.txt" and index_extra:
            payload += b"SHT00018\t2024-01-02\t2024-01-03\n"
        members.append((f"qlib_bin/instruments/{name}", payload, "file"))
    if omit_metadata:
        members = [item for item in members if item[0] != omit_metadata]
    if not omit_volume:
        members.append(("qlib_bin/features/SH600000/volume.day.bin", b"abcdefgh", "file"))
    members = list(prepend or []) + members
    members.extend(extra or [])
    _write_tar(archive_path, members)
    archive_bytes = archive_path.read_bytes()
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps({
        "release_tag": "test-fixture",
        "target_trade_date": target_date,
        "future_start_date": future_start,
        "future_end_date": future_end,
        "dolt_commit": "0123456789abcdefghijklmnopqrstuv",
        "investment_data_commit": "b8c129b4d9b838f050eac8b1135111b3b79fc894",
        "qlib_commit": _QLIB_COMMIT,
        "image_digest": "sha256:" + "a" * 64,
        "archive_size_bytes": len(archive_bytes),
        "archive_sha256": "sha256:" + hashlib.sha256(archive_bytes).hexdigest(),
    }), encoding="utf-8")
    return archive_path, manifest_path


def test_consistent_archive_stays_not_accepted_and_checks_sample(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path)

    report = audit_qlib_tar_archive(
        archive, manifest, sample_securities=("SH600000",),
        expected_release_tag="test-fixture",
    )

    assert report["structure_status"] == "consistent"
    assert report["structure"]["calendar"]["day.txt"]["sessions"] == 2
    assert report["structure"]["calendar"]["day_future.txt"]["sessions"] == 3
    assert report["structure"]["instruments"]["unique_securities"] == 1
    assert len(report["structure"]["instruments"]["files"]) == 6
    assert report["structure"]["features"]["sample_securities"]["SH600000"]["has_close_volume"]
    assert report["acceptance_status"] == "not_accepted"
    assert report["license_status"] == "not_confirmed"
    assert report["point_in_time_eligibility"] == "not_proven"
    assert report["forecast_effect"] == "not_confirmed"


def test_rejects_manifest_hash_mismatch(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["archive_sha256"] = "0" * 64
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(QlibTarAuditError, match="ARCHIVE_SHA256_MISMATCH"):
        audit_qlib_tar_archive(archive, manifest)


def test_rejects_manifest_archive_size_mismatch(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["archive_size_bytes"] += 1
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(QlibTarAuditError, match="ARCHIVE_SIZE_MISMATCH"):
        audit_qlib_tar_archive(archive, manifest)


def test_rejects_tar_path_traversal(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path, extra=[("qlib_bin/../outside.txt", b"bad", "file")])

    with pytest.raises(QlibTarAuditError, match="ARCHIVE_PATH_UNSAFE"):
        audit_qlib_tar_archive(archive, manifest)


def test_rejects_link_member(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path, extra=[("qlib_bin/features/SH600001/close.day.bin", b"", "symlink")])

    with pytest.raises(QlibTarAuditError, match="ARCHIVE_NONREGULAR_MEMBER"):
        audit_qlib_tar_archive(archive, manifest)


def test_rejects_duplicate_member_name(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path, extra=[("qlib_bin/features/SH600000/close.day.bin", b"other", "file")])

    with pytest.raises(QlibTarAuditError, match="ARCHIVE_DUPLICATE_PATH"):
        audit_qlib_tar_archive(archive, manifest)


def test_rejects_file_ancestor_before_child_member(tmp_path: Path) -> None:
    archive, manifest = _bundle(
        tmp_path, prepend=[("qlib_bin/features", b"not-a-directory", "file")]
    )

    with pytest.raises(QlibTarAuditError, match="ARCHIVE_PATH_TYPE_CONFLICT"):
        audit_qlib_tar_archive(archive, manifest)


def test_rejects_file_ancestor_after_child_member(tmp_path: Path) -> None:
    archive, manifest = _bundle(
        tmp_path, extra=[("qlib_bin/features", b"not-a-directory", "file")]
    )

    with pytest.raises(QlibTarAuditError, match="ARCHIVE_PATH_TYPE_CONFLICT"):
        audit_qlib_tar_archive(archive, manifest)


def test_rejects_excessive_tar_path_depth() -> None:
    name = "qlib_bin/" + "/".join(["x"] * 16)

    with pytest.raises(QlibTarAuditError, match="ARCHIVE_PATH_COMPONENT_LIMIT"):
        _safe_member_path(name)


def test_rejects_excessive_tar_path_length() -> None:
    name = "qlib_bin/" + ("x" * 4090)

    with pytest.raises(QlibTarAuditError, match="ARCHIVE_PATH_INVALID"):
        _safe_member_path(name)


def test_reports_stale_membership_coverage_without_accepting_data(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path, target_date="2025-01-01")

    report = audit_qlib_tar_archive(archive, manifest)

    assert "calendar_target_date_mismatch" in report["structure"]["validation_errors"]
    assert "instrument_target_date_mismatch:qlib_bin/instruments/all.txt" in report["structure"]["validation_errors"]
    assert report["structure_status"] == "validation_errors"
    assert report["acceptance_status"] == "not_accepted"


def test_reports_missing_core_feature_as_discrepancy(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path, omit_volume=True)

    report = audit_qlib_tar_archive(archive, manifest)

    assert report["structure_status"] == "discrepancies_reported"
    assert "instrument_missing_volume_feature" in report["coverage_alerts"]
    assert report["acceptance_status"] == "not_accepted"


def test_rejects_invalid_manifest_target_date(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["target_trade_date"] = "2024-1-3"
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(QlibTarAuditError, match="MANIFEST_TARGET_TRADE_DATE_INVALID"):
        audit_qlib_tar_archive(archive, manifest)


def test_rejects_unpacked_size_budget_excess(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path)

    with pytest.raises(QlibTarAuditError, match="ARCHIVE_UNPACKED_SIZE_LIMIT"):
        audit_qlib_tar_archive(archive, manifest, max_unpacked_bytes=2)


def test_rejects_missing_required_index_membership_file(tmp_path: Path) -> None:
    archive, manifest = _bundle(
        tmp_path, omit_metadata="qlib_bin/instruments/csi1000.txt"
    )

    report = audit_qlib_tar_archive(archive, manifest)

    assert "required_metadata_missing:qlib_bin/instruments/csi1000.txt" in report["structure"]["validation_errors"]
    assert report["structure_status"] == "validation_errors"


def test_rejects_future_calendar_manifest_mismatch(tmp_path: Path) -> None:
    archive, manifest = _bundle(
        tmp_path, future_start="2024-01-05", future_end="2024-01-05"
    )

    report = audit_qlib_tar_archive(archive, manifest)

    assert "future_calendar_manifest_range_mismatch" in report["structure"]["validation_errors"]
    assert report["structure_status"] == "validation_errors"


def test_rejects_release_tag_mismatch(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path)

    with pytest.raises(QlibTarAuditError, match="MANIFEST_RELEASE_TAG_MISMATCH"):
        audit_qlib_tar_archive(archive, manifest, expected_release_tag="2026-11-04")


def test_rejects_manifest_without_image_digest(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["image_digest"] = None
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(QlibTarAuditError, match="MANIFEST_IMAGE_DIGEST_REQUIRED"):
        audit_qlib_tar_archive(archive, manifest)


def test_accepts_three_letter_qlib_market_prefix() -> None:
    rows, errors = _parse_instrument_intervals(
        b"SHT00018\t2005-04-08\t2005-06-30\n",
        "qlib_bin/instruments/csi300.txt",
        "2005-06-30",
    )

    assert rows == [("SHT00018", "2005-04-08", "2005-06-30")]
    assert errors == []


def test_reports_index_member_outside_daily_universe_as_coverage_discrepancy(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path, index_extra=True)

    report = audit_qlib_tar_archive(archive, manifest)

    assert report["structure"]["instruments"]["index_symbols_missing_from_all"]["csi300.txt"]["sample"] == ["SHT00018"]
    assert "index_symbols_not_in_all_instruments" in report["coverage_alerts"]
    assert report["structure_status"] == "discrepancies_reported"

