"""Offline, fail-closed runner boundary for the isolated P6 Qlib package.

The runner validates a frozen input through :mod:`qlib_adapter`, checks local
Qlib availability, and records an auditable run status under the P6 sandbox.
It never installs packages, accesses a service, starts a process, or provides
a substitute model. The current environment has no Qlib installation, so it
will produce a blocked run record and no prediction rows.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import json
import os
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping

try:  # Support both package import and direct research-script use.
    from . import qlib_adapter
except ImportError:  # pragma: no cover - exercised when run as a script
    import qlib_adapter  # type: ignore[no-redef]


RUNNER_VERSION = "p6.qlib-runner.v1"
DEFAULT_MAX_THREADS = 2
DEFAULT_MAX_RSS_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 120
_SANDBOX_RELATIVE = Path("lab_tmp") / "p6_qlib_20261027"


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _qlib_metadata() -> dict[str, Any]:
    """Read installed metadata only; do not probe or access package indexes."""
    try:
        spec = importlib.util.find_spec("qlib")
    except (ImportError, ValueError):
        spec = None
    if spec is None:
        return {"available": False, "distribution": None, "version": None}

    for distribution_name in ("pyqlib", "qlib"):
        try:
            distribution = importlib.metadata.distribution(distribution_name)
        except importlib.metadata.PackageNotFoundError:
            continue
        return {
            "available": True,
            "distribution": distribution.metadata.get("Name", distribution_name),
            "version": distribution.version,
        }
    # A module without verifiable distribution metadata is not trusted as an
    # executable dependency for the frozen P6 run.
    return {"available": False, "distribution": None, "version": None}


def _sandbox_root() -> Path:
    return Path(__file__).resolve().parents[1] / _SANDBOX_RELATIVE


def _safe_run_directory(output_root: str | os.PathLike[str] | None, run_id: str) -> Path:
    sandbox = _sandbox_root().resolve()
    requested = (Path(output_root).resolve() if output_root is not None else sandbox)
    try:
        requested.relative_to(sandbox)
    except ValueError as exc:
        raise ValueError("OUTPUT_PATH_OUTSIDE_P6_SANDBOX") from exc
    if not run_id or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for ch in run_id):
        raise ValueError("INVALID_RUN_ID")
    run_directory = (requested / "runs" / run_id).resolve()
    try:
        run_directory.relative_to(sandbox)
    except ValueError as exc:
        raise ValueError("OUTPUT_PATH_OUTSIDE_P6_SANDBOX") from exc
    return run_directory


def _resource_status() -> dict[str, Any]:
    """Describe requested limits without claiming enforcement.

    No model execution is permitted unless the host can enforce all three
    frozen hard limits. This P6 runner intentionally does not impose process
    affinity, process memory limits, or a wall-clock watchdog on its caller;
    those require a separately isolated execution host. It therefore always
    reports the execution gate as blocked until that host is supplied.
    """
    return {
        "requested": {
            "max_cpu_threads": DEFAULT_MAX_THREADS,
            "max_rss_bytes": DEFAULT_MAX_RSS_BYTES,
            "timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
            "cpu_only": True,
            "single_process": True,
            "serial": True,
        },
        "enforced": False,
        "status": "blocked",
        "reason": "HARD_RESOURCE_LIMITS_NOT_ENFORCED",
        "details": [
            "process CPU/thread cap is not enforced by this runner",
            "process RSS cap is not enforced by this runner",
            "wall-clock timeout is not enforced by this runner",
        ],
    }


def _request_manifest(batch: Any) -> tuple[list[str], list[str]] | None:
    """Return exact normalized members/dates, or None if the manifest is invalid."""
    if not isinstance(batch, Mapping):
        return None
    raw_members = batch.get("universe_members")
    raw_dates = batch.get("requested_dates")
    if not isinstance(raw_members, (list, tuple)) or not raw_members:
        return None
    members: list[str] = []
    for code in raw_members:
        if not isinstance(code, str) or not code.strip():
            return None
        members.append(code.strip())
    if len(members) != len(set(members)):
        return None
    if not isinstance(raw_dates, (list, tuple)) or not raw_dates:
        return None
    dates: list[str] = []
    try:
        for item in raw_dates:
            if not isinstance(item, str):
                return None
            parsed = date.fromisoformat(item)
            if parsed.isoformat() != item:
                return None
            dates.append(item)
    except ValueError:
        return None
    if dates != sorted(set(dates)):
        return None
    return sorted(members), dates


def _known_denominator_summary(task: Any, horizon: Any, dispositions: list[dict[str, Any]]) -> dict[str, Any]:
    requested = len(dispositions)
    fields = ("valid", "blocked", "rejected", "purged", "missing", "immature")
    counts = {field: sum(item["status"] == field for item in dispositions) for field in fields}
    if sum(counts.values()) != requested:
        raise RuntimeError("DENOMINATOR_STATUS_TOTAL_MISMATCH")
    if task == qlib_adapter.TASK_DAILY_RETURN:
        per_horizon = {str(value): 0 for value in qlib_adapter.SUPPORTED_HORIZONS}
        if horizon in qlib_adapter.SUPPORTED_HORIZONS:
            per_horizon[str(horizon)] = requested
        return {
            "daily_return": {"requested": requested, "by_horizon": per_horizon, **counts},
            "effect_status": "not_confirmed",
        }
    if task == qlib_adapter.TASK_CROSS_SECTION_RANK:
        return {"cross_section_rank": {"requested": requested, **counts},
                "effect_status": "not_confirmed"}
    return {"requested": requested, **counts, "effect_status": "not_confirmed"}


def _unknown_denominator_summary(task: Any) -> dict[str, Any]:
    unknown = {"requested": None, "valid": None, "blocked": None, "rejected": None,
               "purged": None, "missing": None, "immature": None}
    if task == qlib_adapter.TASK_DAILY_RETURN:
        unknown["by_horizon"] = {str(value): None for value in qlib_adapter.SUPPORTED_HORIZONS}
        return {"daily_return": unknown, "effect_status": "not_confirmed"}
    if task == qlib_adapter.TASK_CROSS_SECTION_RANK:
        return {"cross_section_rank": unknown, "effect_status": "not_confirmed"}
    return {**unknown, "effect_status": "not_confirmed"}


def _slot_accounting(
    batch: Any,
    adapted: Mapping[str, Any],
    task: Any,
    error_code: str | None,
) -> tuple[str, list[dict[str, Any]], dict[str, Any], dict[str, Any] | None, str | None]:
    """Preserve adapter slot states and recompute only their additive totals."""
    manifest = _request_manifest(batch)
    if manifest is None:
        return "unknown_manifest_invalid", [], _unknown_denominator_summary(task), None, None
    members, requested_dates = manifest
    expected_keys = [(code, day) for day in requested_dates for code in members]
    expected_set = set(expected_keys)
    raw_dispositions = adapted.get("sample_dispositions")
    disposition_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    accounting_error = None
    if isinstance(raw_dispositions, (list, tuple)):
        for item in raw_dispositions:
            if not isinstance(item, Mapping):
                accounting_error = "ADAPTER_DISPOSITIONS_INVALID"
                break
            code, trading_day = item.get("code"), item.get("trading_date")
            state = item.get("status")
            if not isinstance(code, str) or not isinstance(trading_day, str) or not isinstance(state, str):
                accounting_error = "ADAPTER_DISPOSITIONS_INVALID"
                break
            key = (code, trading_day)
            if (key not in expected_set or key in disposition_by_key
                    or state not in {"valid", "blocked", "rejected", "purged", "missing", "immature"}):
                accounting_error = "ADAPTER_DISPOSITIONS_INVALID"
                break
            disposition_by_key[key] = dict(item)
    else:
        accounting_error = "ADAPTER_DISPOSITIONS_INVALID"
    if accounting_error is None and set(disposition_by_key) != expected_set:
        accounting_error = "ADAPTER_DISPOSITIONS_INVALID"

    if accounting_error is None:
        # Adapter dispositions are authoritative. Ordering is normalized to
        # manifest date/member order without changing slot state or reason.
        dispositions = [disposition_by_key[key] for key in expected_keys]
    else:
        # Do not silently infer candidate validity when the authoritative
        # adapter census is incomplete or malformed.
        dispositions = [
            {"code": code, "trading_date": day, "status": "rejected",
             "reason": accounting_error}
            for code, day in expected_keys
        ]
    try:
        validated = qlib_adapter.validate_batch(batch)
    except qlib_adapter.BatchValidationError as exc:
        validated = None
    return ("known", dispositions,
            _known_denominator_summary(task, batch.get("horizon") if isinstance(batch, Mapping) else None,
                                       dispositions),
            validated, accounting_error)


def _run_record(batch: Mapping[str, Any], run_id: str) -> dict[str, Any]:
    try:
        adapted = qlib_adapter.adapt_batch(batch)
    except Exception as exc:
        # Adapter failures are explicit rejected runs; accounting below still
        # uses a valid request manifest when one can be established.
        adapted = {"status": "rejected", "error_code": "ADAPTER_FAILURE",
                   "error_detail": type(exc).__name__, "task_type": batch.get("task_type")}
    resource = _resource_status()
    task_type = adapted.get("task_type", batch.get("task_type"))
    input_hash = adapted.get("input_hash")
    universe_hash = adapted.get("universe_hash") if task_type == qlib_adapter.TASK_CROSS_SECTION_RANK else None
    qlib = _qlib_metadata()

    if adapted.get("status") == "rejected":
        status = "rejected"
        error_code = adapted.get("error_code", "INPUT_REJECTED")
        missing_reasons = list(adapted.get("missing_reasons") or [error_code])
    else:
        status = "blocked"
        error_code = adapted.get("error_code", "DEPENDENCY_UNAVAILABLE" if not qlib["available"] else "MODEL_EXECUTION_NOT_IMPLEMENTED")
        missing_reasons = list(adapted.get("missing_reasons") or [])
        if not qlib["available"] and "qlib_not_installed" not in missing_reasons:
            missing_reasons.append("qlib_not_installed")
        if not resource["enforced"] and resource["reason"] not in missing_reasons:
            missing_reasons.append(resource["reason"])
    implementation_blockers = ["MODEL_EXECUTION_NOT_IMPLEMENTED"]

    denominator_status, dispositions, denominator_summary, validated, accounting_error = _slot_accounting(
        batch, adapted, task_type, error_code,
    )
    if accounting_error and accounting_error not in missing_reasons:
        missing_reasons.append(accounting_error)
    record: dict[str, Any] = {
        "schema_version": "p6.qlib-run-record.v1",
        "runner_version": RUNNER_VERSION,
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "task_type": task_type,
        "model_id": None,
        "model_hash": None,
        "factor_version": None,
        "factor_hash": None,
        "input_hash": input_hash,
        "universe_hash": universe_hash,
        "training_end": None,
        "target_definition": None,
        "horizon": batch.get("horizon") if isinstance(batch, Mapping) else None,
        "prediction_origin": qlib_adapter.PREDICTION_ORIGIN_RETROSPECTIVE,
        "status": status,
        "error_code": error_code,
        "error_codes": sorted(set([error_code, *missing_reasons, *implementation_blockers])),
        "missing_reasons": missing_reasons,
        "implementation_blockers": implementation_blockers,
        "resource_usage": {
            "cpu_seconds": None,
            "max_rss_bytes": None,
            "wall_seconds": None,
            "enforcement": resource,
        },
        "dependency_versions": {"qlib": qlib["version"]},
        "outputs": [],
        "denominator_status": denominator_status,
        "denominator_summary": denominator_summary,
        "sample_dispositions": dispositions,
    }
    if validated is not None:
        source = validated["batch"]
        record["input_hash"] = validated["input_hash"]
        record["universe_hash"] = validated["universe_hash"] if task_type == qlib_adapter.TASK_CROSS_SECTION_RANK else None
        record["factor_version"] = source["feature_version"]
        record["factor_hash"] = source["feature_hash"]
        record["training_end"] = source["training_end"]
        record["target_definition"] = source["target_definition"]
        record["horizon"] = validated["horizon"]
    return record


class RunRecordWriteError(OSError):
    """Stable run-record write failure with lab-only logging status."""

    code = "RUN_RECORD_WRITE_FAILED"

    def __init__(self, *, run_id: str, log_status: str, detail: str) -> None:
        self.run_id = run_id
        self.log_status = log_status
        self.detail = detail
        super().__init__(f"{self.code}: {detail}; lab_failure_log={log_status}")


class RunIdAlreadyExistsError(FileExistsError):
    """Raised when an immutable run ID has already been reserved or written."""

    code = "RUN_ID_ALREADY_EXISTS"

    def __init__(self, *, run_id: str) -> None:
        self.run_id = run_id
        super().__init__(f"{self.code}: {run_id}")


def _log_write_failure(run_id: str, detail: str) -> str:
    """Append a failed manifest write only under the fixed P6 sandbox."""
    sandbox = _sandbox_root().resolve()
    failure_record = {
        "schema_version": "p6.qlib-run-write-failure.v1",
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "error_code": "RUN_RECORD_WRITE_FAILED",
        "detail": detail,
    }
    failure_log = sandbox / "run_failures.jsonl"
    try:
        sandbox.mkdir(parents=True, exist_ok=True)
        # Re-resolve after mkdir to reject a symlink redirect before writing.
        if failure_log.is_symlink() or failure_log.resolve().parent != sandbox:
            return "unable_to_persist"
        with failure_log.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(_canonical_json(failure_record) + "\n")
    except (OSError, ValueError):
        return "unable_to_persist"
    return "recorded_in_p6_lab"


def run_batch(
    batch: Mapping[str, Any],
    *,
    output_root: str | os.PathLike[str] | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Create a fail-closed run record for one frozen batch.

    Output is restricted to ``lab_tmp/p6_qlib_20261027``. Qlib absence,
    unverified package metadata, and unenforced resource caps all prevent
    training and yield no prediction rows. This function performs no network,
    package installation, subprocess, or online/product operation.
    """
    resolved_run_id = run_id or uuid.uuid4().hex
    record = _run_record(batch, resolved_run_id)
    run_directory = _safe_run_directory(output_root, resolved_run_id)
    manifest = run_directory / "run_record.json"
    record["record_path"] = str(manifest)
    record["record_hash"] = _sha256({
        key: value for key, value in record.items()
        if key not in {"run_id", "created_at", "record_path", "record_hash"}
    })
    temporary = run_directory / f".run_record.{uuid.uuid4().hex}.tmp"
    directory_reserved = False
    try:
        # Reserving the directory with exclusive creation makes run IDs
        # immutable across retries and concurrent callers.
        run_directory.mkdir(parents=True, exist_ok=False)
        directory_reserved = True
        # Re-resolve after directory creation to catch a path redirected by a
        # symlink between the earlier validation and the write.
        if run_directory.resolve() != run_directory or manifest.resolve().parent != run_directory:
            raise OSError("OUTPUT_PATH_OUTSIDE_P6_SANDBOX")
        if temporary.is_symlink() or temporary.resolve().parent != run_directory:
            raise OSError("OUTPUT_PATH_OUTSIDE_P6_SANDBOX")
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(_canonical_json(record) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        # A same-directory hard link atomically publishes the fully written
        # inode and fails if the final name already exists; it cannot replace
        # a prior run record.
        try:
            os.link(temporary, manifest)
        except FileExistsError as exc:
            raise RunIdAlreadyExistsError(run_id=resolved_run_id) from exc
        try:
            temporary.unlink()
        except OSError:
            # The immutable manifest is already atomically published. A
            # leftover temporary hard link does not invalidate that record.
            pass
    except RunIdAlreadyExistsError:
        # Never append a duplicate-ID error under the existing run ID.
        raise
    except FileExistsError as exc:
        # The exclusive directory reservation failed because this run ID is
        # already in use. Do not touch its contents or write a failure entry.
        if not directory_reserved:
            raise RunIdAlreadyExistsError(run_id=resolved_run_id) from exc
        log_status = _log_write_failure(resolved_run_id, str(exc))
        raise RunRecordWriteError(run_id=resolved_run_id, log_status=log_status,
                                  detail=str(exc)) from exc
    except (OSError, UnicodeError, TypeError, ValueError) as exc:
        try:
            if temporary.exists() and temporary.resolve().parent == run_directory:
                temporary.unlink()
        except OSError:
            pass
        log_status = _log_write_failure(resolved_run_id, str(exc))
        raise RunRecordWriteError(
            run_id=resolved_run_id,
            log_status=log_status,
            detail=str(exc),
        ) from exc
    return record


__all__ = ["RUNNER_VERSION", "RunIdAlreadyExistsError", "RunRecordWriteError", "run_batch"]

