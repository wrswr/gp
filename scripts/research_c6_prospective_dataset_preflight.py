"""Read-only streaming preflight for a C6 prospective dataset package.

This command validates the frozen F2 manifest and JSONL denominator contract.
It does not download data, access SQLite, run a model, start Qlib, or confirm
forecast effectiveness. A successful receipt is contract evidence only.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from research import c6_prospective_forecast_contract as contract


MAX_MANIFEST_BYTES = 32 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class DatasetPreflightError(ValueError):
    """Stable local-package refusal; no report is written on failure."""


def _reject_reparse_components(path: Path) -> None:
    absolute = Path(os.path.abspath(path))
    probe = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        probe = probe / part
        try:
            info = probe.lstat()
        except FileNotFoundError:
            # Future output components are allowed; existing ancestors have
            # already been checked.
            break
        except OSError as exc:
            raise DatasetPreflightError("path_inspection_failed") from exc
        attributes = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or attributes & _REPARSE_POINT:
            raise DatasetPreflightError("reparse_path_component_forbidden")


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _regular_file(path: Path) -> tuple[Path, tuple[int, ...]]:
    _reject_reparse_components(path)
    try:
        info = path.lstat()
    except OSError as exc:
        raise DatasetPreflightError("input_file_unavailable") from exc
    attributes = getattr(info, "st_file_attributes", 0)
    if (stat.S_ISLNK(info.st_mode) or attributes & _REPARSE_POINT
            or not stat.S_ISREG(info.st_mode)):
        raise DatasetPreflightError("input_must_be_regular_nonlink_file")
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise DatasetPreflightError("input_file_unavailable") from exc
    return resolved, _identity(info)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_manifest(path: Path) -> tuple[dict[str, Any], str, tuple[int, ...]]:
    resolved, before = _regular_file(path)
    if before[3] > MAX_MANIFEST_BYTES:
        raise DatasetPreflightError("manifest_too_large")
    try:
        with resolved.open("rb") as stream:
            raw = stream.read(MAX_MANIFEST_BYTES + 1)
            opened = os.fstat(stream.fileno())
    except OSError as exc:
        raise DatasetPreflightError("manifest_read_failed") from exc
    if len(raw) > MAX_MANIFEST_BYTES:
        raise DatasetPreflightError("manifest_too_large")
    if _identity(opened) != before:
        raise DatasetPreflightError("manifest_changed_while_reading")
    try:
        value = contract.load_json_no_duplicates(raw)
    except contract.ForecastContractError:
        raise
    if not isinstance(value, dict):
        raise DatasetPreflightError("manifest_not_object")
    contract.validate_manifest(value)
    digest = hashlib.sha256(raw).hexdigest()
    return value, digest, before


def build_report(manifest_path: Path, rows_path: Path) -> dict[str, Any]:
    """Validate one manifest and stream its rows without materializing JSONL."""
    manifest_file, rows_file = Path(manifest_path), Path(rows_path)
    manifest, manifest_sha256, manifest_identity = _load_manifest(manifest_file)
    rows_resolved, rows_identity_before = _regular_file(rows_file)
    rows_sha256_before = _sha256_file(rows_resolved)
    if _identity(rows_resolved.stat()) != rows_identity_before:
        raise DatasetPreflightError("rows_changed_before_validation")

    try:
        with rows_resolved.open("r", encoding="utf-8", newline="") as stream:
            opened_identity = _identity(os.fstat(stream.fileno()))
            if opened_identity != rows_identity_before:
                raise DatasetPreflightError("rows_changed_before_validation")
            denominator = contract.validate_rows_jsonl(manifest, stream)
    except UnicodeDecodeError as exc:
        raise DatasetPreflightError("rows_utf8_invalid") from exc
    except OSError as exc:
        raise DatasetPreflightError("rows_read_failed") from exc

    rows_resolved_after, rows_identity_after = _regular_file(rows_file)
    rows_sha256_after = _sha256_file(rows_resolved_after)
    if (rows_identity_after != rows_identity_before
            or rows_sha256_after != rows_sha256_before):
        raise DatasetPreflightError("rows_changed_during_validation")
    manifest_resolved_after, manifest_identity_after = _regular_file(manifest_file)
    if (manifest_identity_after != manifest_identity
            or _sha256_file(manifest_resolved_after) != manifest_sha256):
        raise DatasetPreflightError("manifest_changed_during_validation")

    return {
        "schema_version": "lumo-c6-prospective-dataset-preflight-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "run_id": manifest["run_id"],
        "task_id": manifest["task_id"],
        "dataset_kind": manifest["dataset_kind"],
        "validation_status": "contract_validated",
        "acceptance_status": "not_accepted",
        "effect_status": "not_confirmed",
        "execution_performed": False,
        "network_accessed": False,
        "model_started": False,
        "manifest_sha256": manifest_sha256,
        "rows_file_sha256": rows_sha256_before,
        "rows_canonical_sha256": denominator["rows_sha256"],
        "validator_sha256": _sha256_file(Path(contract.__file__).resolve()),
        "denominator": denominator,
    }


def write_new_report(path: Path, report: dict[str, Any]) -> str:
    """Write a fresh report exclusively; never overwrite a previous receipt."""
    output = Path(path).absolute()
    _reject_reparse_components(output.parent)
    if output.exists() or output.is_symlink():
        raise DatasetPreflightError("report_path_already_exists")
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with output.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(report, stream, ensure_ascii=False, sort_keys=True,
                      indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise DatasetPreflightError("report_path_already_exists") from exc
    return _sha256_file(output)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path,
                        help="frozen C6 prospective manifest JSON")
    parser.add_argument("--rows-jsonl", required=True, type=Path,
                        help="strictly sorted requested-slot rows JSONL")
    parser.add_argument("--report", required=True, type=Path,
                        help="new output path; existing reports are never overwritten")
    args = parser.parse_args(argv)
    try:
        if args.report.absolute() in {args.manifest.absolute(), args.rows_jsonl.absolute()}:
            raise DatasetPreflightError("report_must_not_overwrite_input")
        report = build_report(args.manifest, args.rows_jsonl)
        report_sha256 = write_new_report(args.report, report)
    except (DatasetPreflightError, contract.ForecastContractError,
            OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"C6_PROSPECTIVE_PREFLIGHT_REJECTED {exc}", file=sys.stderr)
        return 2

    denominator = report["denominator"]
    print("C6_PROSPECTIVE_PREFLIGHT_OK contract_only=true")
    print(f"run_id={report['run_id']}")
    print(f"requested={denominator['requested']} rows={denominator['rows']} "
          f"denominator_conserved={str(denominator['denominator_conserved']).lower()}")
    print("acceptance_status=not_accepted effect_status=not_confirmed")
    print(f"report={args.report.absolute()}")
    print(f"report_sha256={report_sha256}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
