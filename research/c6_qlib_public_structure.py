"""Bounded structural audit for a Qlib-formatted public C6 data archive.

The result checks publisher-package consistency, not publisher authenticity,
redistribution rights, point-in-time correctness, or forecast performance.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from research.c6_public_parquet_audit import AuditError, verify_public_zip_against_manifest


SCHEMA = "c6-public-qlib-structure-audit-v1"
_CODE = re.compile(r"^[0-9]{6}\.(?:SZ|SH)$")
_MAX_METADATA_MEMBER = 8 * 1024 * 1024
_GROUPS = {
    "calendars": "cn_data/calendars/",
    "features": "cn_data/features/",
    "financial": "cn_data/financial/",
    "industry": "cn_data/industry/",
    "instruments": "cn_data/instruments/",
}


class StructureAuditError(ValueError):
    pass


def _hash_items(values: set[str]) -> str:
    payload = "\n".join(sorted(values)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _safe_metadata(zf: zipfile.ZipFile, name: str) -> bytes:
    try:
        info = zf.getinfo(name)
    except KeyError as exc:
        raise StructureAuditError("REQUIRED_METADATA_MISSING:" + name) from exc
    if info.file_size > _MAX_METADATA_MEMBER:
        raise StructureAuditError("METADATA_MEMBER_SIZE_LIMIT:" + name)
    try:
        data = zf.read(info)
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise StructureAuditError("METADATA_MEMBER_READ_FAILURE:" + name) from exc
    if len(data) != info.file_size:
        raise StructureAuditError("METADATA_MEMBER_SIZE_MISMATCH:" + name)
    return data


def _parse_interval_lines(raw: bytes, calendar: set[str], *, allow_repeated: bool) -> tuple[list[tuple[str, str, str]], list[str]]:
    records: list[tuple[str, str, str]] = []
    errors: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise StructureAuditError("INSTRUMENT_LIST_NOT_UTF8") from exc
    for line_number, line in enumerate(lines, 1):
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) != 3 or not _CODE.fullmatch(parts[0]):
            errors.append(f"invalid_record:{line_number}")
            continue
        code, start, end = parts
        try:
            if date.fromisoformat(start).isoformat() != start or date.fromisoformat(end).isoformat() != end:
                raise ValueError
        except ValueError:
            errors.append(f"invalid_date:{line_number}")
            continue
        if start not in calendar or end not in calendar or start > end:
            errors.append(f"date_outside_calendar_or_reversed:{line_number}")
            continue
        record = (code, start, end)
        if record in seen:
            errors.append(f"duplicate_interval:{line_number}")
            continue
        seen.add(record)
        records.append(record)

    by_code: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for code, start, end in records:
        by_code[code].append((start, end))
    for code, intervals in by_code.items():
        intervals.sort()
        if not allow_repeated and len(intervals) > 1:
            errors.append("repeated_security:" + code)
        for left, right in zip(intervals, intervals[1:]):
            if right[0] <= left[1]:
                errors.append("overlapping_intervals:" + code)
    return records, errors


def audit_qlib_public_archive(archive_path: Path, manifest_path: Path) -> dict[str, Any]:
    byte_audit = verify_public_zip_against_manifest(archive_path, manifest_path)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StructureAuditError("MANIFEST_UNREADABLE") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise StructureAuditError("MANIFEST_INVALID")

    path_set = {row["path"] for row in manifest["files"]}
    if len(path_set) != len(manifest["files"]):
        raise StructureAuditError("MANIFEST_PATH_DUPLICATE")
    actual_group_counts = {
        group: sum(name.startswith(prefix) for name in path_set)
        for group, prefix in _GROUPS.items()
    }
    actual_group_counts["industry_names.json"] = int("cn_data/industry_names.json" in path_set)
    actual_group_counts["stock_basic.csv"] = int("cn_data/stock_basic.csv" in path_set)
    published_group_counts = manifest.get("counts")
    if not isinstance(published_group_counts, dict):
        raise StructureAuditError("MANIFEST_COUNTS_MISSING")
    manifest_count_mismatches = {
        key: {"manifest": published_group_counts.get(key), "archive": actual_group_counts[key]}
        for key in actual_group_counts
        if published_group_counts.get(key) != actual_group_counts[key]
    }

    try:
        with zipfile.ZipFile(archive_path) as zf:
            calendar_raw = _safe_metadata(zf, "cn_data/calendars/day.txt")
            calendar_text = calendar_raw.decode("utf-8")
            sessions = [line for line in calendar_text.splitlines() if line]
            calendar_errors: list[str] = []
            for i, value in enumerate(sessions):
                try:
                    if date.fromisoformat(value).isoformat() != value:
                        raise ValueError
                except ValueError:
                    calendar_errors.append(f"invalid_session:{i + 1}")
            if sessions != sorted(set(sessions)):
                calendar_errors.append("sessions_not_unique_sorted")
            calendar_set = set(sessions)
            if not calendar_set:
                calendar_errors.append("calendar_empty")

            basic_path = "cn_data/stock_basic.csv"
            basic_codes: set[str] = set()
            basic_errors: list[str] = []
            try:
                with zf.open(basic_path) as raw_stream:
                    wrapper = io.TextIOWrapper(raw_stream, encoding="utf-8-sig", newline="")
                    reader = csv.DictReader(wrapper)
                    if not reader.fieldnames or "ts_code" not in reader.fieldnames:
                        basic_errors.append("ts_code_column_missing")
                    else:
                        for line_number, row in enumerate(reader, 2):
                            code = row.get("ts_code")
                            if not isinstance(code, str) or not _CODE.fullmatch(code):
                                basic_errors.append(f"invalid_code:{line_number}")
                                continue
                            if code in basic_codes:
                                basic_errors.append(f"duplicate_code:{line_number}")
                            basic_codes.add(code)
                    wrapper.detach()
            except (OSError, UnicodeDecodeError, csv.Error, KeyError) as exc:
                raise StructureAuditError("STOCK_BASIC_READ_FAILURE") from exc

            all_records, all_errors = _parse_interval_lines(
                _safe_metadata(zf, "cn_data/instruments/all.txt"), calendar_set, allow_repeated=False
            )
            all_codes = {code for code, _, _ in all_records}
            instrument_reports: dict[str, Any] = {}
            instrument_errors: list[str] = []
            instrument_paths = sorted(name for name in path_set
                                      if name.startswith("cn_data/instruments/") and name.endswith(".txt"))
            for name in instrument_paths:
                records, errors = _parse_interval_lines(_safe_metadata(zf, name), calendar_set, allow_repeated=True)
                codes = {code for code, _, _ in records}
                instrument_reports[Path(name).stem] = {
                    "rows": len(records), "codes": len(codes),
                    "codes_sha256": _hash_items(codes), "validation_errors": errors,
                }
                instrument_errors.extend(f"{name}:{error}" for error in errors)

            daily_fields = manifest.get("daily_fields")
            if not isinstance(daily_fields, list) or not daily_fields or any(not isinstance(x, str) for x in daily_fields):
                raise StructureAuditError("DAILY_FIELDS_INVALID")
            feature_fields: dict[str, set[str]] = defaultdict(set)
            feature_path_errors: list[str] = []
            for name in path_set:
                prefix = "cn_data/features/"
                if not name.startswith(prefix):
                    continue
                relative = name[len(prefix):]
                pieces = relative.split("/")
                if len(pieces) != 2 or not pieces[1].endswith(".day.bin") or not _CODE.fullmatch(pieces[0]):
                    feature_path_errors.append("invalid_feature_path:" + name)
                    continue
                field = pieces[1][:-len(".day.bin")]
                if field not in daily_fields or field in feature_fields[pieces[0]]:
                    feature_path_errors.append("unexpected_or_duplicate_feature:" + name)
                    continue
                feature_fields[pieces[0]].add(field)
            incomplete_feature_codes = sorted(code for code, fields in feature_fields.items()
                                              if fields != set(daily_fields))
            feature_codes = set(feature_fields)

            financial_files: dict[str, set[str]] = defaultdict(set)
            for name in path_set:
                if name.startswith("cn_data/financial/"):
                    pieces = name.split("/")
                    if len(pieces) == 4 and pieces[3] in {"pit.data", "pit.index"}:
                        financial_files[pieces[2]].add(pieces[3])
            incomplete_financial_codes = sorted(code for code, files in financial_files.items()
                                                if files != {"pit.data", "pit.index"})
            financial_codes = set(financial_files)
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise StructureAuditError("ZIP_STRUCTURE_READ_FAILURE") from exc

    declared_mismatches = {}
    declared_values = {
        "stock_basic_count": len(basic_codes),
        "daily_stock_count": len(feature_codes),
        "pit_stock_count": len(financial_codes),
        "file_count": len(path_set),
        "uncompressed_bytes": byte_audit["uncompressed_bytes_verified"],
    }
    for key, actual in declared_values.items():
        if manifest.get(key) != actual:
            declared_mismatches[key] = {"manifest": manifest.get(key), "observed": actual}

    set_differences = {
        "stock_basic_not_in_all_instruments": basic_codes - all_codes,
        "all_instruments_not_in_stock_basic": all_codes - basic_codes,
        "all_instruments_without_daily_features": all_codes - feature_codes,
        "daily_features_without_all_instrument": feature_codes - all_codes,
        "stock_basic_without_pit_financial": basic_codes - financial_codes,
        "pit_financial_without_stock_basic": financial_codes - basic_codes,
        "pit_financial_not_in_all_instruments": financial_codes - all_codes,
    }
    differences = {
        name: {"count": len(values), "codes_sha256": _hash_items(values), "codes": sorted(values)}
        for name, values in set_differences.items()
    }
    errors = calendar_errors + basic_errors + all_errors + instrument_errors + feature_path_errors
    fatal = bool(errors or incomplete_feature_codes or incomplete_financial_codes
                 or manifest_count_mismatches or declared_mismatches)
    alerts = []
    if len(all_codes) != manifest.get("daily_stock_count"):
        alerts.append("all_instrument_intervals_do_not_match_declared_daily_stock_count")
    if any(value["count"] for value in differences.values()):
        alerts.append("security_sets_differ_across_basic_all_daily_and_pit_tables")

    return {
        "schema": SCHEMA,
        "dataset": manifest.get("dataset"),
        "integrity_audit": byte_audit,
        "structure_status": "validation_errors" if fatal else ("discrepancies_reported" if alerts else "consistent"),
        "source_acceptance_status": "not_accepted",
        "publisher_authenticity": "not_confirmed",
        "redistribution_rights": "not_confirmed",
        "point_in_time_semantics": "not_confirmed",
        "forecast_effect": "not_confirmed",
        "calendar": {"sessions": len(sessions), "first": sessions[0] if sessions else None,
                     "last": sessions[-1] if sessions else None, "validation_errors": calendar_errors},
        "stock_basic": {"codes": len(basic_codes), "validation_errors": basic_errors},
        "all_instruments": {"interval_rows": len(all_records), "codes": len(all_codes),
                             "validation_errors": all_errors},
        "instrument_lists": instrument_reports,
        "daily_features": {"codes": len(feature_codes), "fields_per_code": daily_fields,
                            "incomplete_codes_count": len(incomplete_feature_codes),
                            "incomplete_codes": incomplete_feature_codes,
                            "validation_errors": feature_path_errors},
        "pit_financial": {"codes": len(financial_codes),
                          "incomplete_file_pairs_count": len(incomplete_financial_codes),
                          "incomplete_file_pairs": incomplete_financial_codes},
        "manifest_count_mismatches": manifest_count_mismatches,
        "declared_value_mismatches": declared_mismatches,
        "cross_table_differences": differences,
        "alerts": alerts,
        "validation_errors": errors,
        "limitations": [
            "This audit only compares internal package structure and publisher-declared counts.",
            "It does not independently verify Tushare access rights, source identity, PIT membership semantics, feature availability time, or corporate-action knowledge time.",
            "A consistent schema is not a complete PIT universe and cannot confirm Lumo forecast accuracy.",
        ],
    }
