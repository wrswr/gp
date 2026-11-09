"""Bounded, non-extracting structural audit for public Qlib TAR.GZ bundles.

This checks archive integrity and basic Qlib layout only. It deliberately does
not admit data rights, point-in-time correctness, or forecast effectiveness.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tarfile
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO


SCHEMA = "c6-qlib-tar-structural-audit-v3"
CHUNK_BYTES = 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_METADATA_BYTES = 32 * 1024 * 1024
MAX_TOTAL_METADATA_BYTES = 64 * 1024 * 1024
MAX_VALIDATION_ERROR_DETAILS = 200
MAX_MEMBER_BYTES = 256 * 1024 * 1024
MAX_UNPACKED_BYTES = 4 * 1024 * 1024 * 1024
MAX_ENTRIES = 1_000_000
MAX_SECURITIES = 250_000
MAX_MEMBER_PATH_CHARS = 4096
MAX_PATH_COMPONENTS = 16
MAX_TOTAL_PATH_BYTES = 64 * 1024 * 1024
MAX_TOTAL_PATH_PREFIXES = 2_000_000
MAX_TOTAL_PATH_PREFIX_BYTES = 64 * 1024 * 1024
_SECURITY = re.compile(r"^[A-Za-z]{2,4}[0-9]{5,6}$")
_SHA256 = re.compile(r"^(?:sha256:)?([0-9a-fA-F]{64})$")
_GIT_SHA = re.compile(r"^[0-9a-f]{40}$")
_DOLT_SHA = re.compile(r"^[0-9a-v]{32}$")
_QLIB_COMMIT = "b87a2c294d364a33fb739359886acffe8ec907d1"
_MANIFEST_FIELDS = {
    "release_tag", "target_trade_date", "future_start_date", "future_end_date",
    "dolt_commit", "investment_data_commit", "qlib_commit", "image_digest",
    "archive_size_bytes", "archive_sha256",
}
_REQUIRED_METADATA = (
    "qlib_bin/calendars/day.txt", "qlib_bin/calendars/day_future.txt",
    "qlib_bin/instruments/all.txt", "qlib_bin/instruments/csi300.txt",
    "qlib_bin/instruments/csi500.txt", "qlib_bin/instruments/csi800.txt",
    "qlib_bin/instruments/csi1000.txt", "qlib_bin/instruments/csiall.txt",
)


class QlibTarAuditError(ValueError):
    """Stable failure from the public Qlib archive structural audit."""


def _pairs_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise QlibTarAuditError("MANIFEST_DUPLICATE_JSON_KEY:" + key)
        result[key] = value
    return result


def _file_identity(path: Path) -> tuple[int, int, int, int, int]:
    try:
        info = path.lstat()
    except OSError as exc:
        raise QlibTarAuditError("FILE_STAT_FAILED:" + path.name) from exc
    if not stat.S_ISREG(info.st_mode) or path.is_symlink():
        raise QlibTarAuditError("INPUT_NOT_REGULAR_FILE:" + path.name)
    attrs = getattr(info, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if attrs & reparse_flag:
        raise QlibTarAuditError("INPUT_REPARSE_POINT:" + path.name)
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, attrs)


def _sha256_stream(stream: BinaryIO) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = stream.read(CHUNK_BYTES)
        if not chunk:
            break
        size += len(chunk)
        digest.update(chunk)
    return digest.hexdigest(), size


def _read_manifest(path: Path, *, expected_release_tag: str | None) -> tuple[dict[str, Any], str]:
    before = _file_identity(path)
    if before[2] > MAX_MANIFEST_BYTES:
        raise QlibTarAuditError("MANIFEST_SIZE_LIMIT")
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_MANIFEST_BYTES + 1)
            opened = os.fstat(stream.fileno())
    except OSError as exc:
        raise QlibTarAuditError("MANIFEST_READ_FAILED") from exc
    after = _file_identity(path)
    opened_identity = (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns,
                       getattr(opened, "st_file_attributes", 0))
    if before != after or before != opened_identity:
        raise QlibTarAuditError("MANIFEST_CHANGED_WHILE_READING")
    if len(raw) > MAX_MANIFEST_BYTES:
        raise QlibTarAuditError("MANIFEST_SIZE_LIMIT")
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs_no_duplicates,
                           parse_constant=lambda _value: (_ for _ in ()).throw(
                               QlibTarAuditError("MANIFEST_NONFINITE_NUMBER")))
    except QlibTarAuditError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise QlibTarAuditError("MANIFEST_INVALID_JSON") from exc
    if not isinstance(value, dict):
        raise QlibTarAuditError("MANIFEST_NOT_OBJECT")
    missing, unknown = _MANIFEST_FIELDS - value.keys(), value.keys() - _MANIFEST_FIELDS
    if missing or unknown:
        details = []
        if missing:
            details.append("missing=" + ",".join(sorted(missing)))
        if unknown:
            details.append("unknown=" + ",".join(sorted(unknown)))
        raise QlibTarAuditError("MANIFEST_FIELDS_INVALID:" + ";".join(details))
    if not isinstance(value["release_tag"], str) or not value["release_tag"].strip():
        raise QlibTarAuditError("MANIFEST_RELEASE_TAG_INVALID")
    if expected_release_tag is not None and value["release_tag"] != expected_release_tag:
        raise QlibTarAuditError("MANIFEST_RELEASE_TAG_MISMATCH")
    try:
        if date.fromisoformat(value["target_trade_date"]).isoformat() != value["target_trade_date"]:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise QlibTarAuditError("MANIFEST_TARGET_TRADE_DATE_INVALID") from exc
    for field in ("future_start_date", "future_end_date"):
        try:
            if date.fromisoformat(value[field]).isoformat() != value[field]:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise QlibTarAuditError("MANIFEST_FUTURE_DATE_INVALID:" + field) from exc
    if value["future_start_date"] > value["future_end_date"]:
        raise QlibTarAuditError("MANIFEST_FUTURE_RANGE_INVALID")
    if not isinstance(value["dolt_commit"], str) or not _DOLT_SHA.fullmatch(value["dolt_commit"]):
        raise QlibTarAuditError("MANIFEST_DOLT_COMMIT_INVALID")
    if (not isinstance(value["investment_data_commit"], str)
            or not _GIT_SHA.fullmatch(value["investment_data_commit"])):
        raise QlibTarAuditError("MANIFEST_INVESTMENT_COMMIT_INVALID")
    if value["qlib_commit"] != _QLIB_COMMIT:
        raise QlibTarAuditError("MANIFEST_QLIB_COMMIT_INVALID")
    image_digest = value["image_digest"]
    if image_digest is None:
        raise QlibTarAuditError("MANIFEST_IMAGE_DIGEST_REQUIRED")
    if not isinstance(image_digest, str) or not _SHA256.fullmatch(image_digest):
        raise QlibTarAuditError("MANIFEST_IMAGE_DIGEST_INVALID")
    expected_size = value["archive_size_bytes"]
    if isinstance(expected_size, bool) or not isinstance(expected_size, int) or expected_size <= 0:
        raise QlibTarAuditError("MANIFEST_ARCHIVE_SIZE_INVALID")
    digest_text = value["archive_sha256"]
    if not isinstance(digest_text, str):
        raise QlibTarAuditError("MANIFEST_ARCHIVE_SHA256_INVALID")
    match = _SHA256.fullmatch(digest_text.strip())
    if not match:
        raise QlibTarAuditError("MANIFEST_ARCHIVE_SHA256_INVALID")
    value["archive_sha256"] = match.group(1).lower()
    return value, hashlib.sha256(raw).hexdigest()


def _verify_archive_bytes(path: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    before = _file_identity(path)
    digest, size = hashlib.sha256(), 0
    try:
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            opened_identity = (opened.st_dev, opened.st_ino, opened.st_size,
                               opened.st_mtime_ns, getattr(opened, "st_file_attributes", 0))
            if opened_identity != before:
                raise QlibTarAuditError("ARCHIVE_CHANGED_BEFORE_READ")
            while True:
                chunk = stream.read(CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
    except OSError as exc:
        raise QlibTarAuditError("ARCHIVE_READ_FAILED") from exc
    after = _file_identity(path)
    if before != after:
        raise QlibTarAuditError("ARCHIVE_CHANGED_WHILE_HASHING")
    actual_sha = digest.hexdigest()
    if size != manifest["archive_size_bytes"]:
        raise QlibTarAuditError("ARCHIVE_SIZE_MISMATCH")
    if actual_sha != manifest["archive_sha256"]:
        raise QlibTarAuditError("ARCHIVE_SHA256_MISMATCH")
    return {"sha256": actual_sha, "size_bytes": size,
            "stable_identity_verified": True}


def _safe_member_path(name: str) -> tuple[str, ...]:
    if (not name or len(name) > MAX_MEMBER_PATH_CHARS
            or "\\" in name or "\x00" in name):
        raise QlibTarAuditError("ARCHIVE_PATH_INVALID")
    try:
        name.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise QlibTarAuditError("ARCHIVE_PATH_INVALID") from exc
    raw_parts = name.rstrip("/").split("/")
    if len(raw_parts) > MAX_PATH_COMPONENTS:
        raise QlibTarAuditError("ARCHIVE_PATH_COMPONENT_LIMIT")
    if any(part in {"", ".", ".."} for part in raw_parts):
        raise QlibTarAuditError("ARCHIVE_PATH_UNSAFE:" + name[:160])
    pure = PurePosixPath(name)
    parts = pure.parts
    if pure.is_absolute() or not parts or any(part in {"", ".", ".."} for part in parts):
        raise QlibTarAuditError("ARCHIVE_PATH_UNSAFE:" + name[:160])
    if parts[0] != "qlib_bin":
        raise QlibTarAuditError("ARCHIVE_TOP_LEVEL_UNEXPECTED:" + parts[0][:80])
    return parts


def _parse_iso_calendar(raw: bytes, member: str) -> tuple[list[str], list[str]]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise QlibTarAuditError("CALENDAR_NOT_UTF8:" + member) from exc
    errors: list[str] = []
    if not text or "\r" in text or not text.endswith("\n"):
        _add_validation_error(errors, "calendar_text_terminator_invalid:" + member)
    values = text[:-1].split("\n") if text.endswith("\n") else text.split("\n")
    if not values or any(not value for value in values):
        _add_validation_error(errors, "calendar_blank_line:" + member)
    for index, value in enumerate(values, 1):
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except ValueError:
            _add_validation_error(errors, f"invalid_date:{member}:{index}")
    if values != sorted(set(values)):
        _add_validation_error(errors, "calendar_not_unique_sorted:" + member)
    return values, errors


def _add_validation_error(errors: list[str], value: str) -> None:
    if len(errors) < MAX_VALIDATION_ERROR_DETAILS:
        errors.append(value)
    elif len(errors) == MAX_VALIDATION_ERROR_DETAILS:
        errors.append("validation_error_details_truncated")


def _parse_instrument_intervals(raw: bytes, member: str,
                                target_date: str) -> tuple[list[tuple[str, str, str]], list[str]]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise QlibTarAuditError("INSTRUMENTS_NOT_UTF8:" + member) from exc
    errors: list[str] = []
    if not text or "\r" in text or not text.endswith("\n"):
        _add_validation_error(errors, "instrument_text_terminator_invalid:" + member)
    lines = text[:-1].split("\n") if text.endswith("\n") else text.split("\n")
    if not lines or any(not line for line in lines):
        _add_validation_error(errors, "instrument_blank_line:" + member)
    rows: list[tuple[str, str, str]] = []
    for line_number, line in enumerate(lines, 1):
        fields = line.split("\t")
        if len(fields) != 3 or not _SECURITY.fullmatch(fields[0]):
            _add_validation_error(errors, f"instrument_row_invalid:{member}:{line_number}")
            continue
        code, start_raw, end_raw = fields
        try:
            start, end = date.fromisoformat(start_raw).isoformat(), date.fromisoformat(end_raw).isoformat()
            if start != start_raw or end != end_raw or start > end:
                raise ValueError
        except ValueError:
            _add_validation_error(errors, f"instrument_interval_invalid:{member}:{line_number}")
            continue
        rows.append((code, start, end))
    if rows != sorted(set(rows)):
        _add_validation_error(errors, "instrument_rows_not_unique_sorted:" + member)
    if not rows or max(row[2] for row in rows) != target_date:
        _add_validation_error(errors, "instrument_target_date_mismatch:" + member)
    return rows, errors


def _scan_tar(path: Path, *, manifest_target_date: str, manifest_future_start: str,
              manifest_future_end: str, max_unpacked_bytes: int, max_entries: int,
              sample_securities: set[str]) -> dict[str, Any]:
    seen_paths: set[str] = set()
    seen_path_prefixes: set[str] = set()
    file_paths: set[str] = set()
    directories = regular_files = unpacked = 0
    largest = 0
    metadata: dict[str, bytes] = {}
    calendar_info: dict[str, Any] = {}
    metadata_errors: list[str] = []
    feature_codes_close: set[str] = set()
    feature_codes_volume: set[str] = set()
    feature_fields: set[str] = set()
    sample_fields: dict[str, set[str]] = {code: set() for code in sample_securities}
    unexpected_features_sample: list[str] = []
    unexpected_features_count = 0
    metadata_bytes = 0
    total_path_bytes = 0
    total_path_prefixes = 0
    total_path_prefix_bytes = 0
    entry_count = 0
    try:
        with tarfile.open(path, mode="r|gz") as archive:
            for member in archive:
                entry_count += 1
                if entry_count > max_entries:
                    raise QlibTarAuditError("ARCHIVE_ENTRY_COUNT_LIMIT")
                parts = _safe_member_path(member.name)
                canonical_name = "/".join(parts)
                total_path_bytes += len(canonical_name.encode("utf-8"))
                if total_path_bytes > MAX_TOTAL_PATH_BYTES:
                    raise QlibTarAuditError("ARCHIVE_TOTAL_PATH_SIZE_LIMIT")
                if canonical_name in seen_paths:
                    raise QlibTarAuditError("ARCHIVE_DUPLICATE_PATH:" + canonical_name[:160])
                prefixes = ["/".join(parts[:index]) for index in range(1, len(parts))]
                total_path_prefixes += len(prefixes)
                total_path_prefix_bytes += sum(len(prefix.encode("utf-8")) for prefix in prefixes)
                if total_path_prefixes > MAX_TOTAL_PATH_PREFIXES:
                    raise QlibTarAuditError("ARCHIVE_PATH_PREFIX_COUNT_LIMIT")
                if total_path_prefix_bytes > MAX_TOTAL_PATH_PREFIX_BYTES:
                    raise QlibTarAuditError("ARCHIVE_PATH_PREFIX_SIZE_LIMIT")
                if any(prefix in file_paths for prefix in prefixes):
                    raise QlibTarAuditError("ARCHIVE_PATH_TYPE_CONFLICT:" + canonical_name[:160])
                if canonical_name in seen_path_prefixes and not member.isdir():
                    raise QlibTarAuditError("ARCHIVE_PATH_TYPE_CONFLICT:" + canonical_name[:160])
                seen_paths.add(canonical_name)
                seen_path_prefixes.update(prefixes)
                if member.isdir():
                    directories += 1
                    continue
                if not member.isreg() or member.issparse():
                    raise QlibTarAuditError("ARCHIVE_NONREGULAR_MEMBER:" + canonical_name[:160])
                if member.size < 0 or member.size > MAX_MEMBER_BYTES:
                    raise QlibTarAuditError("ARCHIVE_MEMBER_SIZE_LIMIT:" + canonical_name[:160])
                file_paths.add(canonical_name)
                unpacked += member.size
                if unpacked > max_unpacked_bytes:
                    raise QlibTarAuditError("ARCHIVE_UNPACKED_SIZE_LIMIT")
                regular_files += 1
                largest = max(largest, member.size)
                if canonical_name in _REQUIRED_METADATA:
                    if member.size > MAX_METADATA_BYTES:
                        raise QlibTarAuditError("METADATA_MEMBER_SIZE_LIMIT:" + canonical_name)
                    metadata_bytes += member.size
                    if metadata_bytes > MAX_TOTAL_METADATA_BYTES:
                        raise QlibTarAuditError("METADATA_TOTAL_SIZE_LIMIT")
                    source = archive.extractfile(member)
                    if source is None:
                        raise QlibTarAuditError("METADATA_MEMBER_READ_FAILED:" + canonical_name)
                    with source:
                        raw = source.read(MAX_METADATA_BYTES + 1)
                    if len(raw) != member.size or len(raw) > MAX_METADATA_BYTES:
                        raise QlibTarAuditError("METADATA_MEMBER_SIZE_MISMATCH:" + canonical_name)
                    metadata[canonical_name] = raw
                    if canonical_name.endswith("/day.txt") or canonical_name.endswith("/day_future.txt"):
                        values, errors = _parse_iso_calendar(raw, canonical_name)
                        calendar_info[canonical_name.rsplit("/", 1)[-1]] = {
                            "sessions": len(values), "first": values[0] if values else None,
                            "last": values[-1] if values else None,
                            "sha256": hashlib.sha256(raw).hexdigest(),
                        }
                        if not values:
                            errors.append("calendar_empty:" + canonical_name)
                        metadata_errors.extend(errors)
                    continue

                if len(parts) == 4 and parts[1] == "features" and parts[3].endswith(".day.bin"):
                    security = parts[2].upper()
                    field = parts[3][:-len(".day.bin")]
                    if not _SECURITY.fullmatch(security) or not field:
                        unexpected_features_count += 1
                        if len(unexpected_features_sample) < 20:
                            unexpected_features_sample.append(canonical_name)
                    else:
                        feature_fields.add(field)
                        if field == "close":
                            feature_codes_close.add(security)
                        elif field == "volume":
                            feature_codes_volume.add(security)
                        if security in sample_fields:
                            sample_fields[security].add(field)
                elif len(parts) > 1 and parts[1] == "features":
                    unexpected_features_count += 1
                    if len(unexpected_features_sample) < 20:
                        unexpected_features_sample.append(canonical_name)
                # tarfile advances to the next header on the next iteration;
                # unneeded feature bytes are never materialized in memory.
    except QlibTarAuditError:
        raise
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise QlibTarAuditError("TAR_STREAM_INVALID") from exc

    missing_metadata = sorted(set(_REQUIRED_METADATA) - metadata.keys())
    if missing_metadata:
        metadata_errors.extend("required_metadata_missing:" + name for name in missing_metadata)
    calendar = metadata.get("qlib_bin/calendars/day.txt")
    day_sessions: list[str] = []
    day_future_sessions: list[str] = []
    if calendar is not None:
        day_sessions, errors = _parse_iso_calendar(calendar, "qlib_bin/calendars/day.txt")
        metadata_errors.extend(errors)
    future_calendar = metadata.get("qlib_bin/calendars/day_future.txt")
    if future_calendar is not None:
        day_future_sessions, errors = _parse_iso_calendar(future_calendar, "qlib_bin/calendars/day_future.txt")
        metadata_errors.extend(errors)
    instrument_reports: dict[str, Any] = {}
    instrument_rows: dict[str, list[tuple[str, str, str]]] = {}
    for member_path in _REQUIRED_METADATA:
        if not member_path.startswith("qlib_bin/instruments/"):
            continue
        raw = metadata.get(member_path)
        if raw is None:
            continue
        name = member_path.rsplit("/", 1)[-1]
        rows, errors = _parse_instrument_intervals(raw, member_path, manifest_target_date)
        metadata_errors.extend(errors)
        codes = {row[0] for row in rows}
        instrument_rows[name] = rows
        instrument_reports[name] = {
            "rows": len(rows), "unique_securities": len(codes),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    if len(instrument_rows.get("all.txt", [])) > MAX_SECURITIES:
        raise QlibTarAuditError("SECURITY_COUNT_LIMIT")
    instrument_records = instrument_rows.get("all.txt", [])
    instrument_codes = {row[0] for row in instrument_records}
    interval_count = len(instrument_records)
    interval_min = min((row[1] for row in instrument_records), default=None)
    interval_max = max((row[2] for row in instrument_records), default=None)
    index_mismatches = {}
    for name, rows in instrument_rows.items():
        if name == "all.txt":
            continue
        outside = {row[0] for row in rows} - instrument_codes
        if outside:
            index_mismatches[name] = {"count": len(outside), "sample": sorted(outside)[:20]}
    if day_sessions and day_sessions[-1] != manifest_target_date:
        metadata_errors.append("calendar_target_date_mismatch")
    future_calendar_errors = []
    if day_future_sessions:
        if len(day_future_sessions) <= len(day_sessions) or day_future_sessions[:len(day_sessions)] != day_sessions:
            future_calendar_errors.append("future_calendar_not_historical_prefix")
        elif (day_future_sessions[len(day_sessions)] != manifest_future_start
              or day_future_sessions[-1] != manifest_future_end):
            future_calendar_errors.append("future_calendar_manifest_range_mismatch")
        metadata_errors.extend(future_calendar_errors)
    sample_report = {
        code: {"fields": sorted(fields), "has_close_volume": {"close", "volume"}.issubset(fields)}
        for code, fields in sorted(sample_fields.items())
    }
    missing_close = instrument_codes - feature_codes_close
    missing_volume = instrument_codes - feature_codes_volume
    close_without_instrument = feature_codes_close - instrument_codes
    volume_without_instrument = feature_codes_volume - instrument_codes
    coverage_alerts = []
    if index_mismatches:
        coverage_alerts.append("index_symbols_not_in_all_instruments")
    if missing_close:
        coverage_alerts.append("instrument_missing_close_feature")
    if missing_volume:
        coverage_alerts.append("instrument_missing_volume_feature")
    if close_without_instrument or volume_without_instrument:
        coverage_alerts.append("feature_security_not_in_instruments_all")
    if set(day_sessions) - set(day_future_sessions):
        coverage_alerts.append("future_calendar_does_not_cover_day_calendar")
    if unexpected_features_count:
        metadata_errors.append("unexpected_feature_path_present")
    return {
        "member_count": entry_count,
        "regular_file_count": regular_files,
        "directory_count": directories,
        "uncompressed_regular_bytes": unpacked,
        "largest_regular_file_bytes": largest,
        "top_level": ["qlib_bin"] if entry_count else [],
        "calendar": calendar_info,
        "instruments": {"interval_rows": interval_count, "unique_securities": len(instrument_codes),
                         "first_membership_date": interval_min, "last_membership_date": interval_max,
                         "files": instrument_reports,
                         "index_symbols_missing_from_all": index_mismatches},
        "features": {"distinct_fields": sorted(feature_fields),
                     "instrument_count_with_close": len(feature_codes_close),
                     "instrument_count_with_volume": len(feature_codes_volume),
                     "close_volume_instrument_count": len(feature_codes_close & feature_codes_volume),
                     "coverage": {
                         "instrument_missing_close_count": len(missing_close),
                         "instrument_missing_close_sample": sorted(missing_close)[:20],
                         "instrument_missing_volume_count": len(missing_volume),
                         "instrument_missing_volume_sample": sorted(missing_volume)[:20],
                         "close_not_in_instruments_count": len(close_without_instrument),
                         "volume_not_in_instruments_count": len(volume_without_instrument),
                     },
                     "sample_securities": sample_report,
                     "unexpected_paths_count": unexpected_features_count,
                     "unexpected_paths_sample": unexpected_features_sample},
        "validation_errors": metadata_errors,
        "coverage_alerts": coverage_alerts,
    }


def audit_qlib_tar_archive(archive_path: Path, manifest_path: Path, *,
                           max_unpacked_bytes: int = MAX_UNPACKED_BYTES,
                           max_entries: int = MAX_ENTRIES,
                           sample_securities: tuple[str, ...] = (),
                           expected_release_tag: str | None = None) -> dict[str, Any]:
    """Hash and stream-audit a Qlib TAR.GZ without extracting its contents."""
    archive_path, manifest_path = Path(archive_path), Path(manifest_path)
    if max_unpacked_bytes <= 0 or max_entries <= 0:
        raise QlibTarAuditError("LIMITS_MUST_BE_POSITIVE")
    if archive_path.resolve() == manifest_path.resolve():
        raise QlibTarAuditError("ARCHIVE_AND_MANIFEST_MUST_DIFFER")
    for code in sample_securities:
        if not isinstance(code, str) or not _SECURITY.fullmatch(code):
            raise QlibTarAuditError("SAMPLE_SECURITY_INVALID")
    manifest, manifest_sha = _read_manifest(
        manifest_path, expected_release_tag=expected_release_tag,
    )
    byte_audit = _verify_archive_bytes(archive_path, manifest)
    structure = _scan_tar(
        archive_path,
        manifest_target_date=manifest["target_trade_date"],
        manifest_future_start=manifest["future_start_date"],
        manifest_future_end=manifest["future_end_date"],
        max_unpacked_bytes=max_unpacked_bytes, max_entries=max_entries,
        sample_securities=set(sample_securities),
    )
    # Catch replacement between the hash pass and TAR pass.
    identity_before_scan = _file_identity(archive_path)
    current_byte_audit = _verify_archive_bytes(archive_path, manifest)
    identity_after_scan = _file_identity(archive_path)
    if current_byte_audit != byte_audit or identity_before_scan != identity_after_scan:
        raise QlibTarAuditError("ARCHIVE_CHANGED_BETWEEN_PASSES")
    sample_missing = [code for code, detail in structure["features"]["sample_securities"].items()
                      if not detail["has_close_volume"]]
    errors = (structure["validation_errors"]
              + ["sample_security_missing_close_or_volume:" + code for code in sample_missing])
    consistent = not errors and structure["regular_file_count"] > 0
    coverage_alerts = list(structure["coverage_alerts"])
    return {
        "schema": SCHEMA,
        "dataset": {"release_tag": manifest["release_tag"],
                    "manifest_sha256": manifest_sha,
                    "manifest_target_trade_date": manifest["target_trade_date"],
                    "manifest_future_start_date": manifest["future_start_date"],
                    "manifest_future_end_date": manifest["future_end_date"],
                    "dolt_commit": manifest["dolt_commit"],
                    "investment_data_commit": manifest["investment_data_commit"],
                    "qlib_commit": manifest["qlib_commit"],
                    "image_digest": manifest["image_digest"]},
        "archive_integrity": {**byte_audit, "stable_after_scan": True},
        "structure": structure,
        "coverage_alerts": coverage_alerts,
        "structure_status": ("validation_errors" if not consistent else
                              "discrepancies_reported" if coverage_alerts else "consistent"),
        "data_scope": "public_integration_fixture_only",
        "source_acceptance_status": "not_accepted",
        "license_status": "not_confirmed",
        "point_in_time_eligibility": "not_proven",
        "forecast_effect": "not_confirmed",
        "acceptance_status": "not_accepted",
        "limitations": [
            "manifest/archive hashes establish byte consistency, not publisher authenticity",
            "archive layout does not establish data rights, point-in-time correctness, or label availability",
            "no files were extracted, no model was trained, and no forecast accuracy was measured",
        ],
    }
