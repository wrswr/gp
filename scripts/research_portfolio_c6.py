"""Run an isolated C6 trend/multifactor candidate study from explicit local inputs.

The CLI creates an immutable research receipt under lab_tmp only. It does not
fetch market data, invoke Qlib, train a model, backtest, or emit trade orders.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any

from research.c6_trend_factor_candidate import (
    C6CandidateError,
    build_trend_factor_candidate,
)


_ROOT = Path(__file__).resolve().parents[1]
_C6_ROOT = _ROOT / "lab_tmp" / "portfolio_c6_20261031"
_INPUT_ROOT = _C6_ROOT / "inputs"
_RUN_ROOT = _C6_ROOT / "runs"
_MAX_INPUT_BYTES = 64 * 1024 * 1024
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class CliError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail[:240]
        super().__init__(f"{code}:{self.detail}" if self.detail else code)


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ) + "\n").encode("utf-8")


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid_json_constant:{value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key, value in pairs:
        if key in output:
            raise ValueError(f"duplicate_json_key:{key}")
        output[key] = value
    return output


def _is_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError as exc:
        raise CliError("path_stat_failed", type(exc).__name__) from None
    attrs = getattr(info, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(attrs & reparse_flag)


def _contained_regular_file(path_text: str, base: Path, field: str) -> tuple[Path, bytes]:
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        raise CliError(f"{field}_must_be_absolute")
    lexical_base = Path(os.path.abspath(base))
    lexical_path = Path(os.path.abspath(path))
    try:
        lexical_path.relative_to(lexical_base)
    except ValueError:
        raise CliError(f"{field}_outside_input_root") from None
    current = lexical_path
    while current != lexical_base:
        if current.exists() or current.is_symlink():
            if _is_reparse(current):
                raise CliError(f"{field}_reparse_component")
        current = current.parent
    if lexical_base.exists() and _is_reparse(lexical_base):
        raise CliError(f"{field}_reparse_input_root")
    base_real = base.resolve(strict=True)
    try:
        candidate = path.resolve(strict=True)
        candidate.relative_to(base_real)
    except (OSError, ValueError):
        raise CliError(f"{field}_outside_input_root") from None
    current = candidate
    while current != base_real:
        if _is_reparse(current):
            raise CliError(f"{field}_reparse_component")
        current = current.parent
    if _is_reparse(base_real):
        raise CliError(f"{field}_reparse_input_root")
    if not candidate.is_file():
        raise CliError(f"{field}_not_regular_file")
    try:
        size = candidate.stat().st_size
        if size > _MAX_INPUT_BYTES:
            raise CliError(f"{field}_too_large")
        raw = candidate.read_bytes()
    except OSError as exc:
        raise CliError(f"{field}_read_failed", type(exc).__name__) from None
    return candidate, raw


def _parse_json(raw: bytes, field: str) -> Any:
    try:
        text = raw.decode("utf-8", errors="strict")
        return json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise CliError(f"{field}_invalid_json", str(exc)) from None


def _create_run_dir(run_id: str) -> Path:
    if not _RUN_ID_RE.fullmatch(run_id):
        raise CliError("run_id_invalid")
    if not _ROOT.is_dir():
        raise CliError("project_root_missing")
    lab_tmp = _ROOT / "lab_tmp"
    if lab_tmp.exists() and _is_reparse(lab_tmp):
        raise CliError("output_root_reparse_component")
    for directory in (_C6_ROOT, _RUN_ROOT):
        if directory.exists() and _is_reparse(directory):
            raise CliError("output_root_reparse_component")
    _C6_ROOT.mkdir(parents=True, exist_ok=True)
    _RUN_ROOT.mkdir(exist_ok=True)
    for directory in (_C6_ROOT, _RUN_ROOT):
        if _is_reparse(directory):
            raise CliError("output_root_reparse_component")
    run_dir = _RUN_ROOT / run_id
    try:
        run_dir.mkdir(exist_ok=False)
    except FileExistsError:
        raise CliError("run_id_already_exists") from None
    except OSError as exc:
        raise CliError("run_directory_create_failed", type(exc).__name__) from None
    if _is_reparse(run_dir):
        raise CliError("run_directory_reparse")
    return run_dir


def _exclusive_write(path: Path, payload: bytes) -> str:
    if _is_reparse(path.parent):
        raise CliError("artifact_parent_reparse")
    try:
        with path.open("xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        raise CliError("artifact_already_exists", path.name) from None
    except OSError as exc:
        raise CliError("artifact_write_failed", f"{path.name}:{type(exc).__name__}") from None
    if _is_reparse(path) or not path.is_file():
        raise CliError("artifact_not_regular_file", path.name)
    return _sha256_bytes(path.read_bytes())


def run(manifest_path: str, records_path: str, run_id: str) -> dict[str, Any]:
    manifest_file, manifest_bytes = _contained_regular_file(manifest_path, _INPUT_ROOT, "manifest")
    records_file, records_bytes = _contained_regular_file(records_path, _INPUT_ROOT, "factor_records")
    manifest = _parse_json(manifest_bytes, "manifest")
    factor_records = _parse_json(records_bytes, "factor_records")
    if not isinstance(manifest, dict):
        raise CliError("manifest_not_object")
    if not isinstance(factor_records, list):
        raise CliError("factor_records_not_array")
    candidate = build_trend_factor_candidate(manifest, factor_records)

    run_dir = _create_run_dir(run_id)
    manifest_copy_hash = _exclusive_write(run_dir / "manifest.json", manifest_bytes)
    records_copy_hash = _exclusive_write(run_dir / "factor_records.json", records_bytes)
    candidate_bytes = _json_bytes(candidate)
    candidate_hash = _exclusive_write(run_dir / "candidate.json", candidate_bytes)
    runner_hash = _sha256_bytes(Path(__file__).read_bytes())
    receipt = {
        "schema_version": "lumo-c6-cli-receipt-v1",
        "run_id": run_id,
        "status": "completed_research_candidate",
        "argv": list(sys.argv),
        "working_directory": str(Path.cwd()),
        "completed_at_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "input_paths": {"manifest": str(manifest_file), "factor_records": str(records_file)},
        "input_sha256": {
            "manifest": _sha256_bytes(manifest_bytes),
            "factor_records": _sha256_bytes(records_bytes),
        },
        "artifact_sha256": {
            "manifest.json": manifest_copy_hash,
            "factor_records.json": records_copy_hash,
            "candidate.json": candidate_hash,
        },
        "runner_sha256": runner_hash,
        "denominator": candidate["denominator"],
        "effect_status": "not_confirmed",
        "external_gate": "pending",
    }
    receipt_hash = _exclusive_write(run_dir / "run_receipt.json", _json_bytes(receipt))
    receipt["receipt_sha256"] = receipt_hash
    return {"status": "completed_research_candidate", "run_id": run_id,
            "run_directory": str(run_dir), "receipt": receipt,
            "effect_status": "not_confirmed", "external_gate": "pending"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, help="absolute JSON path under C6 inputs/")
    parser.add_argument("--factor-records", required=True, help="absolute JSON array path under C6 inputs/")
    parser.add_argument("--run-id", required=True, help="new unique C6 run ID; existing runs are never overwritten")
    args = parser.parse_args(argv)
    try:
        result = run(args.manifest, args.factor_records, args.run_id)
    except (CliError, C6CandidateError) as exc:
        code = exc.code if isinstance(exc, CliError) else exc.code
        detail = getattr(exc, "detail", "")
        sys.stderr.write(json.dumps({"status": "failed", "error": {"code": code, "detail": detail},
                                     "effect_status": "not_confirmed", "external_gate": "pending"},
                                    ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
        return 2
    sys.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
