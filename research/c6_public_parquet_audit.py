"""Bounded, offline structural audit for the isolated C6 public Parquet intake.

This is a research qualification tool only. It does not admit a source for the
product, create forecasts, or estimate Lumo forecast quality.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import stat
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable


SCHEMA = "c6-public-parquet-structural-audit-v1"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_MEMORY_RE = re.compile(r"^[1-9][0-9]*(?:MB|GB)$", re.IGNORECASE)
_MAX_ARCHIVE_ENTRIES = 100_000
_MAX_ARCHIVE_UNCOMPRESSED_BYTES = 4_000_000_000
_MAX_ARCHIVE_MEMBER_BYTES = 1_000_000_000


class AuditError(ValueError):
    pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def verify_public_zip_against_manifest(
    archive_path: Path,
    manifest_path: Path,
    *,
    progress_callback: Callable[[int, int, int], None] | None = None,
) -> dict[str, Any]:
    """Stream-check a quarantined ZIP against per-member hashes without extracting it.

    This verifies byte integrity and archive inventory only. It deliberately does
    not authenticate the publisher, establish upstream redistribution rights, or
    qualify point-in-time semantics for product use.
    """
    try:
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AuditError("ARCHIVE_MANIFEST_UNREADABLE") from exc
    if not isinstance(manifest, dict):
        raise AuditError("ARCHIVE_MANIFEST_INVALID")
    entries = manifest.get("files")
    archive_meta = manifest.get("archive")
    if not isinstance(entries, list) or not entries or len(entries) > _MAX_ARCHIVE_ENTRIES:
        raise AuditError("ARCHIVE_MANIFEST_ENTRY_COUNT_INVALID")
    if manifest.get("file_count") != len(entries):
        raise AuditError("ARCHIVE_MANIFEST_FILE_COUNT_MISMATCH")
    if not isinstance(archive_meta, dict):
        raise AuditError("ARCHIVE_MANIFEST_ARCHIVE_METADATA_MISSING")
    expected_archive_size = archive_meta.get("bytes")
    expected_archive_sha = archive_meta.get("sha256")
    if (not isinstance(expected_archive_size, int) or expected_archive_size <= 0
            or not isinstance(expected_archive_sha, str) or not _SHA_RE.fullmatch(expected_archive_sha)):
        raise AuditError("ARCHIVE_MANIFEST_ARCHIVE_METADATA_INVALID")
    expected: dict[str, tuple[int, str]] = {}
    total_uncompressed = 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise AuditError("ARCHIVE_MANIFEST_ENTRY_INVALID")
        name, size, digest = entry.get("path"), entry.get("size"), entry.get("sha256")
        if (not isinstance(name, str) or not name
                or not isinstance(size, int) or size < 0 or size > _MAX_ARCHIVE_MEMBER_BYTES
                or not isinstance(digest, str) or not _SHA_RE.fullmatch(digest)):
            raise AuditError("ARCHIVE_MANIFEST_ENTRY_FIELDS_INVALID")
        if "\\" in name or "\x00" in name:
            raise AuditError("ARCHIVE_MANIFEST_PATH_UNSAFE")
        posix = PurePosixPath(name)
        if posix.is_absolute() or any(part in ("", ".", "..") for part in posix.parts):
            raise AuditError("ARCHIVE_MANIFEST_PATH_UNSAFE")
        normalized = posix.as_posix()
        if normalized in expected:
            raise AuditError("ARCHIVE_MANIFEST_PATH_DUPLICATE")
        expected[normalized] = (size, digest)
        total_uncompressed += size
        if total_uncompressed > _MAX_ARCHIVE_UNCOMPRESSED_BYTES:
            raise AuditError("ARCHIVE_MANIFEST_EXPANSION_LIMIT")
    declared_total = manifest.get("uncompressed_bytes")
    if declared_total != total_uncompressed:
        raise AuditError("ARCHIVE_MANIFEST_TOTAL_SIZE_MISMATCH")

    try:
        actual_archive_size = archive_path.stat().st_size
        if actual_archive_size != expected_archive_size:
            raise AuditError("ARCHIVE_SIZE_MISMATCH")
        archive_digest = _sha256_file(archive_path)
        if archive_digest != expected_archive_sha:
            raise AuditError("ARCHIVE_HASH_MISMATCH")
        with zipfile.ZipFile(archive_path) as archive:
            infos = archive.infolist()
            actual: dict[str, zipfile.ZipInfo] = {}
            for info in infos:
                if info.is_dir():
                    continue
                name = info.filename
                if "\\" in name or "\x00" in name:
                    raise AuditError("ARCHIVE_MEMBER_PATH_UNSAFE")
                posix = PurePosixPath(name)
                if posix.is_absolute() or any(part in ("", ".", "..") for part in posix.parts):
                    raise AuditError("ARCHIVE_MEMBER_PATH_UNSAFE")
                normalized = posix.as_posix()
                if normalized in actual:
                    raise AuditError("ARCHIVE_MEMBER_DUPLICATE")
                mode = (info.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode):
                    raise AuditError("ARCHIVE_MEMBER_SYMLINK")
                if info.flag_bits & 0x1:
                    raise AuditError("ARCHIVE_MEMBER_ENCRYPTED")
                if info.file_size > _MAX_ARCHIVE_MEMBER_BYTES:
                    raise AuditError("ARCHIVE_MEMBER_SIZE_LIMIT")
                actual[normalized] = info
            if set(actual) != set(expected):
                raise AuditError("ARCHIVE_MEMBER_INVENTORY_MISMATCH")

            verified_bytes = 0
            for member_index, (name, (expected_size, expected_sha)) in enumerate(expected.items(), 1):
                info = actual[name]
                if info.file_size != expected_size:
                    raise AuditError("ARCHIVE_MEMBER_SIZE_MISMATCH:" + name)
                digest = hashlib.sha256()
                read_bytes = 0
                with archive.open(info, "r") as member:
                    while chunk := member.read(4 * 1024 * 1024):
                        read_bytes += len(chunk)
                        if read_bytes > expected_size or read_bytes > _MAX_ARCHIVE_MEMBER_BYTES:
                            raise AuditError("ARCHIVE_MEMBER_STREAM_SIZE_LIMIT:" + name)
                        digest.update(chunk)
                if read_bytes != expected_size:
                    raise AuditError("ARCHIVE_MEMBER_SIZE_MISMATCH:" + name)
                if digest.hexdigest() != expected_sha:
                    raise AuditError("ARCHIVE_MEMBER_HASH_MISMATCH:" + name)
                verified_bytes += read_bytes
                if progress_callback and (member_index % 250 == 0 or member_index == len(expected)):
                    progress_callback(member_index, len(expected), verified_bytes)
    except AuditError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError, EOFError) as exc:
        raise AuditError("ARCHIVE_READ_OR_CRC_FAILURE") from exc

    return {
        "schema": "c6-public-zip-integrity-audit-v1",
        "dataset": manifest.get("dataset"),
        "archive_name": archive_meta.get("name"),
        "archive_size_bytes": actual_archive_size,
        "archive_sha256": archive_digest,
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "members_expected": len(expected),
        "members_verified": len(actual),
        "uncompressed_bytes_expected": total_uncompressed,
        "uncompressed_bytes_verified": verified_bytes,
        "integrity_status": "verified_against_publisher_manifest",
        "publisher_authenticity": "not_confirmed",
        "redistribution_rights": "not_confirmed",
        "point_in_time_semantics": "not_confirmed",
        "product_source_admission": "not_accepted",
        "forecast_effect": "not_confirmed",
    }


def verify_extraction_manifest(extracted_root: Path, manifest_path: Path) -> dict[str, Any]:
    """Verify every listed file's safe relative path, size, and SHA-256."""
    root = extracted_root.resolve(strict=True)
    if not root.is_dir():
        raise AuditError("EXTRACTED_ROOT_NOT_DIRECTORY")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise AuditError("MANIFEST_FILES_MISSING")
    seen: set[str] = set()
    total_bytes = 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise AuditError("MANIFEST_ENTRY_INVALID")
        relative = entry.get("path")
        expected_size = entry.get("size")
        expected_sha = entry.get("sha256")
        if not isinstance(relative, str) or not isinstance(expected_size, int) or expected_size < 0:
            raise AuditError("MANIFEST_ENTRY_FIELDS_INVALID")
        posix = PurePosixPath(relative)
        if posix.is_absolute() or not posix.parts or any(part in ("", ".", "..") for part in posix.parts):
            raise AuditError("MANIFEST_PATH_UNSAFE")
        normalized = posix.as_posix()
        if normalized in seen:
            raise AuditError("MANIFEST_PATH_DUPLICATE")
        seen.add(normalized)
        candidate = root.joinpath(*posix.parts)
        # Reject symlinks in every component, including the leaf.
        current = root
        for part in posix.parts:
            current = current / part
            if current.is_symlink():
                raise AuditError("MANIFEST_PATH_SYMLINK")
        if not candidate.is_file() or candidate.stat().st_size != expected_size:
            raise AuditError("MANIFEST_FILE_SIZE_MISMATCH")
        if not isinstance(expected_sha, str) or not _SHA_RE.fullmatch(expected_sha):
            raise AuditError("MANIFEST_SHA_INVALID")
        if _sha256_file(candidate) != expected_sha:
            raise AuditError("MANIFEST_FILE_HASH_MISMATCH")
        total_bytes += expected_size
    actual_paths: set[str] = set()
    for candidate in root.rglob("*.parquet"):
        if candidate.is_symlink():
            raise AuditError("UNMANIFESTED_PARQUET_SYMLINK")
        actual_paths.add(candidate.relative_to(root).as_posix())
    if actual_paths != seen:
        raise AuditError("PARQUET_FILE_INVENTORY_MISMATCH")
    if len(entries) != manifest.get("parquet_files") or total_bytes != manifest.get("expanded_bytes"):
        raise AuditError("MANIFEST_DENOMINATOR_MISMATCH")
    return {
        "manifest_sha256": _sha256_file(manifest_path),
        "archive_sha256": manifest.get("archive_sha256"),
        "archive_size_bytes": manifest.get("archive_size_bytes"),
        "files_verified": len(entries),
        "expanded_bytes_verified": total_bytes,
    }


def _literal_paths(paths: list[Path]) -> str:
    if not paths:
        raise AuditError("PARQUET_TABLE_EMPTY")
    return "[" + ",".join("'" + str(path).replace("'", "''") + "'" for path in paths) + "]"


def _scalar(con: Any, sql: str) -> tuple[Any, ...]:
    return tuple(con.execute(sql).fetchone())


def audit_parquet_tree(extracted_root: Path, manifest_path: Path, *, memory_limit: str = "512MB") -> dict[str, Any]:
    if not _MEMORY_RE.fullmatch(memory_limit):
        raise AuditError("MEMORY_LIMIT_FORMAT_INVALID")
    verification = verify_extraction_manifest(extracted_root, manifest_path)
    try:
        import duckdb
    except ImportError as exc:
        raise AuditError("DUCKDB_REQUIRED_FOR_RESEARCH_AUDIT") from exc

    raw = extracted_root.resolve(strict=True) / "raw"
    bars = sorted((raw / "bars_daily").glob("*.parquet"))
    calendars = sorted((raw / "trade_calendar").glob("*.parquet"))
    indices = sorted((raw / "index_daily").glob("*.parquet"))
    industries = sorted((raw / "industry_snapshots").glob("*.parquet"))
    factors = sorted((raw / "adj_factors").glob("*.parquet"))
    bar_files, calendar_files = _literal_paths(bars), _literal_paths(calendars)
    index_files, industry_files, factor_files = map(_literal_paths, (indices, industries, factors))

    con = duckdb.connect()
    try:
        con.execute(f"SET memory_limit='{memory_limit}'")
        con.execute("SET threads=1")
        con.execute("SET preserve_insertion_order=false")

        calendar = _scalar(con, f"""SELECT count(*), count(DISTINCT calendar_date), min(calendar_date), max(calendar_date),
            count(*) FILTER (WHERE is_trading_day='1') ,
            count(*) FILTER (WHERE is_trading_day NOT IN ('0','1'))
            FROM read_parquet({calendar_files})""")
        bars_row = _scalar(con, f"""SELECT count(*), count(DISTINCT code), count(DISTINCT date), min(date), max(date),
            count(*) FILTER (WHERE close IS NULL OR try_cast(close AS DOUBLE) IS NULL OR try_cast(close AS DOUBLE)<=0),
            count(*) FILTER (WHERE volume IS NULL OR amount IS NULL OR try_cast(volume AS DOUBLE) IS NULL OR try_cast(amount AS DOUBLE) IS NULL),
            count(*) FILTER (WHERE (volume='' OR amount='') AND tradestatus='0'),
            count(*) FILTER (WHERE (volume='' OR amount='') AND tradestatus='1'),
            count(*) FILTER (WHERE try_cast(volume AS DOUBLE)<0 OR try_cast(amount AS DOUBLE)<0),
            count(*) FILTER (WHERE try_cast(high AS DOUBLE)<try_cast(low AS DOUBLE) OR try_cast(close AS DOUBLE)<try_cast(low AS DOUBLE) OR try_cast(close AS DOUBLE)>try_cast(high AS DOUBLE))
            FROM read_parquet({bar_files})""")
        duplicate_groups = _scalar(con, f"""SELECT count(*) FROM (
            SELECT code,date FROM read_parquet({bar_files}) GROUP BY code,date HAVING count(*)>1)""")[0]
        non_session_bars = _scalar(con, f"""SELECT count(*) FROM read_parquet({bar_files}) b
            LEFT JOIN read_parquet({calendar_files}) c ON c.calendar_date=b.date
            WHERE c.calendar_date IS NULL OR c.is_trading_day<>'1'""")[0]
        empty_bar_files = _scalar(con, f"""SELECT count(*) FROM (
            SELECT filename,count(*) n FROM read_parquet({bar_files},filename=true) GROUP BY filename HAVING count(*)=0)""")[0]
        index = _scalar(con, f"""SELECT count(*),count(DISTINCT code),count(DISTINCT date),min(date),max(date)
            FROM read_parquet({index_files})""")
        industry = _scalar(con, f"""SELECT count(*),count(DISTINCT code),count(DISTINCT snapshot_date),min(snapshot_date),max(snapshot_date),
            count(*) FILTER (WHERE code IS NULL OR code='' OR snapshot_date IS NULL)
            FROM read_parquet({industry_files})""")
        factor = _scalar(con, f"""SELECT count(*),count(DISTINCT code),min(dividOperateDate),max(dividOperateDate),
            count(*) FILTER (WHERE try_cast(adjustFactor AS DOUBLE) IS NULL OR try_cast(adjustFactor AS DOUBLE)<=0)
            FROM read_parquet({factor_files})""")
        bar_file_count = len(bars)
        nonempty_file_count = _scalar(con, f"""SELECT count(*) FROM (
            SELECT filename FROM read_parquet({bar_files},filename=true) GROUP BY filename)""")[0]
    finally:
        con.close()

    return {
        "schema": SCHEMA,
        "use_class": "research_only_not_product_source_approval",
        "input_verification": verification,
        "resources": {"duckdb_memory_limit": memory_limit, "duckdb_threads": 1},
        "daily_bars": {
            "files": bar_file_count, "files_with_rows": nonempty_file_count,
            "empty_files": max(0, bar_file_count - nonempty_file_count),
            "rows": bars_row[0], "codes": bars_row[1], "dates": bars_row[2],
            "start": bars_row[3], "end": bars_row[4], "invalid_close": bars_row[5],
            "invalid_volume_or_amount": bars_row[6], "blank_values_marked_not_trading": bars_row[7],
            "blank_values_marked_trading": bars_row[8], "negative_volume_or_amount": bars_row[9],
            "invalid_ohlc_order_or_range": bars_row[10], "duplicate_code_date_groups": duplicate_groups,
            "bar_rows_outside_trading_calendar": non_session_bars,
        },
        "calendar": {"rows": calendar[0], "unique_dates": calendar[1], "start": calendar[2], "end": calendar[3],
                     "trading_sessions": calendar[4], "invalid_flags": calendar[5]},
        "indices": {"rows": index[0], "codes": index[1], "dates": index[2], "start": index[3], "end": index[4]},
        "industry": {"rows": industry[0], "codes": industry[1], "snapshots": industry[2], "start": industry[3],
                     "end": industry[4], "missing_required_fields": industry[5]},
        "adjustment_factors": {"rows": factor[0], "codes": factor[1], "start": factor[2], "end": factor[3],
                               "invalid_positive_factors": factor[4]},
        "limitations": [
            "Structural consistency only; this does not independently authenticate the publisher, license, PIT universe, corporate actions, source availability time, or Lumo forecast accuracy.",
            "Empty partitions and invalid/missing rows remain in reported denominators and must not be silently filled or dropped.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extracted-root", required=True, type=Path, help="directory containing raw/")
    parser.add_argument("--manifest", required=True, type=Path, help="extraction manifest with per-file hashes")
    parser.add_argument("--output", required=True, type=Path, help="new output JSON; existing files are never overwritten")
    parser.add_argument("--memory-limit", default="512MB")
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("output already exists; choose a new path")
    try:
        result = audit_parquet_tree(args.extracted_root, args.manifest, memory_limit=args.memory_limit)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
        print(json.dumps({"status": "audit_complete", "output": str(args.output),
                          "audit_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                          "rows": result["daily_bars"]["rows"], "codes": result["daily_bars"]["codes"],
                          "dates": result["daily_bars"]["dates"]}, ensure_ascii=False))
        return 0
    except (AuditError, OSError, json.JSONDecodeError) as exc:
        print(f"AUDIT_REFUSED:{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
