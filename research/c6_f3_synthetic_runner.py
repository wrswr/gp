"""Local synthetic pipeline smoke runner; deliberately not a Qlib runner.

This exercises fixture loading, F2 validation, denominator preservation, a
fixed zero-return placeholder forecast, and fresh evidence output. It never
imports Qlib, reads market data, trains a model, uses the network, or starts a
container. It is not the security boundary for a future Docker runner; that
runner must independently defend its execution-time filesystem operations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

from research import c6_f3_synthetic_preflight as preflight
from research import c6_prospective_forecast_contract as contract


_FIXTURE_FILES = {"manifest.json", "rows.json"}
_FORBIDDEN_KEYS = {
    "account", "action", "buy", "fill", "order", "portfolio", "position",
    "sell", "side", "turnover", "weight",
}


class F3RunnerError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _dirfd_supported() -> bool:
    return (os.name == "posix" and os.open in os.supports_dir_fd
            and os.mkdir in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW")
            and hasattr(os, "O_DIRECTORY"))


def _open_dir_chain(path: Path) -> int:
    """Open every component without following symlinks (Linux/POSIX mode)."""
    absolute = path.absolute()
    if not absolute.is_absolute():
        raise F3RunnerError("path_not_absolute")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(absolute.anchor, flags)
    try:
        for component in absolute.parts[1:]:
            next_fd = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except OSError as exc:
        os.close(fd)
        raise F3RunnerError("symlink_or_path_component_refused") from exc


def _read_at(directory_fd: int, name: str) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(name, flags, dir_fd=directory_fd)
    try:
        before = os.fstat(fd)
        if not __import__("stat").S_ISREG(before.st_mode):
            raise F3RunnerError("fixture_file_not_regular")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(fd)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise F3RunnerError("fixture_changed_during_read")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_new(path: Path, data: bytes, *, directory_fd: int | None = None) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if directory_fd is not None:
        flags |= os.O_NOFOLLOW
        fd = os.open(path.name, flags, 0o600, dir_fd=directory_fd)
    else:
        fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(fd)


def _canonical_bytes(value: Any) -> bytes:
    return (contract.canonical_json(value) + "\n").encode("utf-8")


def verify_receipt_bytes(raw: bytes) -> bool:
    """Verify receipt_canonical_sha256 (canonical JSON excluding that field)."""
    try:
        receipt = contract.load_json_no_duplicates(raw)
        if not isinstance(receipt, dict):
            return False
        claimed = receipt.pop("receipt_canonical_sha256", None)
        if not isinstance(claimed, str):
            return False
        actual = _sha256(contract.canonical_json(receipt).encode("utf-8"))
        return claimed == actual
    except contract.ForecastContractError:
        return False


def _partial_inventory(output_root: Path, directory_fd: int | None) -> list[dict[str, Any]]:
    inventory: list[dict[str, Any]] = []
    try:
        names = os.listdir(directory_fd) if directory_fd is not None else [
            item.name for item in output_root.iterdir()
        ]
        for name in sorted(names):
            try:
                if directory_fd is not None:
                    raw = _read_at(directory_fd, name)
                else:
                    item = output_root / name
                    if preflight._link_like(item) or not item.is_file():
                        inventory.append({"name": name, "status": "not_regular_file"})
                        continue
                    raw = item.read_bytes()
                inventory.append({"name": name, "size": len(raw), "sha256": _sha256(raw)})
            except (OSError, F3RunnerError):
                inventory.append({"name": name, "status": "unreadable_or_changed"})
    except OSError:
        inventory.append({"status": "inventory_failed"})
    return inventory


def _assert_no_forbidden_keys(value: Any) -> None:
    if isinstance(value, dict):
        if _FORBIDDEN_KEYS.intersection(key.lower() for key in value if isinstance(key, str)):
            raise F3RunnerError("prohibited_trading_artifact")
        for item in value.values():
            _assert_no_forbidden_keys(item)
    elif isinstance(value, list):
        for item in value:
            _assert_no_forbidden_keys(item)


def _read_fixture(fixture_root: Path, *, secure: bool) -> tuple[bytes, bytes, dict[str, Any], list[dict[str, Any]]]:
    try:
        root = preflight._resolved_existing_dir(fixture_root, "fixture_root_invalid")
        entries = list(root.iterdir())
        if {entry.name for entry in entries} != _FIXTURE_FILES or len(entries) != 2:
            raise F3RunnerError("fixture_file_set_invalid")
        payloads: dict[str, bytes] = {}
        if secure:
            directory_fd = _open_dir_chain(root)
            try:
                for name in sorted(_FIXTURE_FILES):
                    payloads[name] = _read_at(directory_fd, name)
            finally:
                os.close(directory_fd)
        else:
            for entry in entries:
                if preflight._link_like(entry) or not entry.is_file():
                    raise F3RunnerError("fixture_file_not_regular")
                if entry.resolve(strict=True).parent != root:
                    raise F3RunnerError("fixture_file_escaped_root")
                payloads[entry.name] = entry.read_bytes()
        manifest = contract.load_json_no_duplicates(payloads["manifest.json"])
        rows = contract.load_json_no_duplicates(payloads["rows.json"])
        if not isinstance(manifest, dict) or not isinstance(rows, list):
            raise F3RunnerError("fixture_shape_invalid")
        return payloads["manifest.json"], payloads["rows.json"], manifest, rows
    except (OSError, RuntimeError, contract.ForecastContractError) as exc:
        if isinstance(exc, contract.ForecastContractError):
            raise F3RunnerError(f"fixture_json:{exc.code}") from exc
        raise F3RunnerError("fixture_read_failed") from exc


def run_synthetic_fixture(*, workspace_root: str | Path,
                          fixture_root: str | Path,
                          allow_nonsecure_local_smoke: bool = False) -> dict[str, Any]:
    """Run only the allowlisted fixture through a deterministic smoke pipeline.

    Linux/POSIX uses directory-fd-relative no-follow operations. On platforms
    without those primitives, callers must explicitly opt into a single-user
    local smoke; the CLI does not expose that opt-in.
    """
    started = time.monotonic()
    directory_fd: int | None = None
    runs_fd: int | None = None
    output_root: Path | None = None
    run_id: str | None = None
    output_hashes: dict[str, str] = {}
    try:
        secure_fs = _dirfd_supported()
        if not secure_fs and not allow_nonsecure_local_smoke:
            raise F3RunnerError("secure_dirfd_unavailable")
        workspace = preflight._resolved_existing_dir(workspace_root, "workspace_root_invalid")
        fixture = preflight._resolved_existing_dir(fixture_root, "fixture_root_invalid")
        manifest_raw, rows_raw, manifest, rows = _read_fixture(fixture, secure=secure_fs)
        # Path supplied to the preflight is the caller's original path so its
        # component-by-component symlink/reparse checks are exercised.
        root = Path(workspace_root).absolute()
        if workspace != root.resolve(strict=True):
            raise F3RunnerError("workspace_path_not_canonical")
        run_id = manifest.get("run_id")
        if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", run_id):
            raise F3RunnerError("run_id_path_unsafe")
        output_root = root / "runs" / str(run_id)
        checked = preflight.validate_synthetic_preflight(
            manifest, rows,
            workspace_root=workspace_root,
            fixture_root=fixture_root,
            output_root=output_root,
        )

        # Create the run directory relative to a pinned runs directory handle
        # where supported. This prevents path-component replacement between
        # validation and the writes below.
        if secure_fs:
            runs_fd = _open_dir_chain(root / "runs")
            try:
                os.mkdir(run_id, mode=0o700, dir_fd=runs_fd)
            except FileExistsError as exc:
                raise F3RunnerError("output_root_not_fresh") from exc
            except OSError as exc:
                raise F3RunnerError("output_root_create_failed") from exc
            try:
                directory_fd = os.open(
                    run_id, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=runs_fd
                )
            except OSError as exc:
                raise F3RunnerError("output_directory_open_failed") from exc
        else:
            runs = preflight._resolved_existing_dir(root / "runs", "runs_root_invalid")
            if runs.parent != workspace or runs.name != "runs" or preflight._link_like(root / "runs"):
                raise F3RunnerError("runs_root_not_canonical")
            try:
                output_root.mkdir(mode=0o700, parents=False, exist_ok=False)
            except FileExistsError as exc:
                raise F3RunnerError("output_root_not_fresh") from exc
            except OSError as exc:
                raise F3RunnerError("output_root_create_failed") from exc

        try:
            # Zero is a plumbing baseline, not a learned model or forecast claim.
            predictions = [
                {
                    "security_id": row["security_id"],
                    "prediction_session": row["prediction_session"],
                    "horizon_sessions": row["horizon_sessions"],
                    "split": row["split"],
                    "state": row["state"],
                    "prediction": 0.0 if row["state"] == "eligible" else None,
                }
                for row in rows
            ]
            _assert_no_forbidden_keys(predictions)
            outputs = {
                "input_manifest.json": manifest_raw,
                "input_rows.json": rows_raw,
                "predictions.json": _canonical_bytes(predictions),
                "denominator.json": _canonical_bytes(checked["denominator"]),
                "stdout.log": b"synthetic forecast pipeline smoke completed; not Qlib\n",
                "stderr.log": b"",
            }
            output_hashes: dict[str, str] = {}
            for name, payload in outputs.items():
                _write_new(output_root / name, payload, directory_fd=directory_fd)
                output_hashes[name] = _sha256(payload)

            receipt: dict[str, Any] = {
                "schema_version": "lumo-c6-f3-synthetic-smoke-v1",
                "run_id": run_id,
                "run_status": "completed",
                "run_type": "synthetic_pipeline_smoke",
                "model": "constant_zero_plumbing_baseline",
                "manifest_sha256": _sha256(manifest_raw),
                "rows_sha256": checked["denominator"]["rows_sha256"],
                "runner_sha256": _sha256(Path(__file__).read_bytes()),
                "contract_sha256": _sha256(Path(contract.__file__).read_bytes()),
                "preflight_sha256": checked["preflight_sha256"],
                "denominator": checked["denominator"],
                "output_sha256": output_hashes,
                "elapsed_ms": max(0, int((time.monotonic() - started) * 1000)),
                "receipt_hash_spec": "sha256(canonical_json(receipt_without_receipt_canonical_sha256)); stored JSON has one trailing LF",
                "filesystem_security_mode": (
                    "posix_dirfd_no_follow" if secure_fs
                    else "nonsecure_single_user_test_only"
                ),
                "secure_path_operations": secure_fs,
                "execution_performed": True,
                "qlib_executed": False,
                "container_started": False,
                "real_data_accepted": False,
                "container_start_approved": False,
                "forecast_effect": "not_confirmed",
                "portfolio_order_execution_artifacts": False,
            }
            receipt["receipt_canonical_sha256"] = _sha256(contract.canonical_json(receipt).encode("utf-8"))
            _write_new(output_root / "run_receipt.json", _canonical_bytes(receipt),
                       directory_fd=directory_fd)
            return receipt
        except Exception as exc:
            failure = {
                "run_id": run_id,
                "run_status": "failed",
                "error_type": type(exc).__name__,
                "error_code": getattr(exc, "code", "evidence_write_failed"),
                "execution_performed": True,
                "qlib_executed": False,
                "container_started": False,
                "real_data_accepted": False,
                "partial_artifacts": _partial_inventory(output_root, directory_fd),
                "failure_record_hash_spec": "sha256(canonical_json(failure_without_failure_sha256))",
            }
            failure["failure_sha256"] = _sha256(contract.canonical_json(failure).encode("utf-8"))
            try:
                _write_new(output_root / "failure.json", _canonical_bytes(failure),
                           directory_fd=directory_fd)
            except OSError as write_exc:
                raise F3RunnerError("failure_evidence_write_failed") from write_exc
            if isinstance(exc, F3RunnerError):
                raise
            raise F3RunnerError("evidence_write_failed") from exc
    except F3RunnerError:
        raise
    except preflight.F3PreflightError as exc:
        raise F3RunnerError(f"preflight:{exc.code}") from exc
    finally:
        if directory_fd is not None:
            os.close(directory_fd)
        if runs_fd is not None:
            os.close(runs_fd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-root", required=True)
    parser.add_argument("--fixture-root", required=True)
    args = parser.parse_args(argv)
    try:
        receipt = run_synthetic_fixture(
            workspace_root=args.workspace_root,
            fixture_root=args.fixture_root,
        )
    except F3RunnerError as exc:
        print(contract.canonical_json({"status": "refused_or_failed", "code": exc.code}),
              file=sys.stderr)
        return 2
    print(contract.canonical_json(receipt))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
