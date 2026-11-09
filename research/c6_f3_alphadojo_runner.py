"""One-use, offline Docker approval gate for AlphaDojo Qlib plumbing only.

This runner is Linux/WSL-only. It binds a signed approval to the exact source,
prepared bundle, immutable local image ID, command policy, caller, and one run ID.
It never upgrades exploratory inputs to accepted data or forecast effects.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Mapping

from research import c6_f3_linux_docker_runner as base
from research import c6_f3_alphadojo_container_entrypoint as entrypoint


WORKSPACE = Path(__file__).resolve().parents[1]
BUNDLE_ROOT = WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104" / "prepared" / \
    "alphadojo-qlib-plumbing-seed-20261104-v2"
RUNNER_ROOT = WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104" / "f3-alphadojo-runner"
APPROVALS_ROOT = RUNNER_ROOT / "approval-requests"
RUNS_ROOT = RUNNER_ROOT / "runs"
IMAGE_ID = "sha256:6d92ddeabd3c46d1d6fa4e7c549a70bfdd1aedb866d8c165e8304fb8c374cab1"
IMAGE_REF = IMAGE_ID
APPROVAL_SCHEMA = "c6-f3-alphadojo-qlib-one-use-approval-v1"
RECEIPT_SCHEMA = "c6-f3-alphadojo-docker-launch-receipt-v1"
RUN_LIMITS = {
    "cpus": "2", "memory": "2g", "pids": "64", "fsize_bytes": 104_857_600,
    "timeout_seconds": 900, "tmpfs_bytes": 67_108_864,
    "stdout_stderr_bytes": 10_485_760,
}
SOURCE_PATHS = (
    "research/c6_f3_alphadojo_runner.py",
    "research/c6_f3_linux_docker_runner.py",
    "research/c6_f3_alphadojo_dataset.py",
    "research/c6_f3_alphadojo_container_entrypoint.py",
    "research/Dockerfile.c6-f3-alphadojo",
)
INPUT_FILES = ("manifest.json", "bars.jsonl", "selection.json", "preparation-receipt.json")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
RESULT_MARKER = b"C6_ALPHADOJO_QLIB_RESULT="


class ApprovalError(ValueError):
    """Stable fail-closed approval or run error."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha_file(path: Path) -> str:
    base._no_symlink(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    digest = hashlib.sha256()
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ApprovalError("HASH_INPUT_NOT_REGULAR_FILE")
        while True:
            block = os.read(fd, 1 << 20)
            if not block:
                break
            digest.update(block)
        after = os.fstat(fd)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise ApprovalError("HASH_INPUT_CHANGED_DURING_READ")
    finally:
        os.close(fd)
    return digest.hexdigest()


def _source_hashes() -> dict[str, str]:
    return {name: _sha_file(WORKSPACE / name) for name in SOURCE_PATHS}


def _input_hashes() -> dict[str, str]:
    base._no_symlink(BUNDLE_ROOT)
    return {name: _sha_file(BUNDLE_ROOT / name) for name in INPUT_FILES}


def _mkdir_checked(path: Path, *, mode: int = 0o700) -> None:
    if not base._under(path, WORKSPACE):
        raise ApprovalError("OUTPUT_PATH_OUTSIDE_WORKSPACE")
    relative = path.absolute().relative_to(WORKSPACE.absolute())
    current = WORKSPACE.absolute()
    base._no_symlink(current)
    for part in relative.parts:
        current = current / part
        try:
            current.mkdir(mode=mode)
        except FileExistsError:
            pass
        item = current.lstat()
        if stat.S_ISLNK(item.st_mode) or not stat.S_ISDIR(item.st_mode):
            raise ApprovalError("OUTPUT_PATH_COMPONENT_INVALID")


def _read_bounded(path: Path, maximum: int) -> bytes:
    base._no_symlink(path)
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_size > maximum:
        raise ApprovalError("METADATA_FILE_TYPE_OR_SIZE_INVALID")
    data = base._read_regular(path)
    if len(data) != st.st_size or len(data) > maximum:
        raise ApprovalError("METADATA_SIZE_CHANGED_DURING_READ")
    return data


def _docker_image_id(*, runner=subprocess.run) -> str:
    try:
        result = runner(["docker", "image", "inspect", "--format",
                         "{{.Id}}|{{.Os}}|{{.Architecture}}|{{.Config.User}}", IMAGE_REF],
                        check=False, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ApprovalError("DOCKER_IMAGE_INSPECT_FAILED") from exc
    value = (result.stdout or "").strip()
    expected = f"{IMAGE_ID}|linux|amd64|65532:65532"
    if result.returncode != 0 or value != expected:
        raise ApprovalError("APPROVED_LOCAL_IMAGE_ID_NOT_AVAILABLE")
    return IMAGE_ID


def _docker_linux_ready(*, runner=subprocess.run) -> None:
    try:
        result = runner(["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"],
                        check=False, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ApprovalError("DOCKER_DAEMON_UNAVAILABLE") from exc
    if result.returncode != 0 or (result.stdout or "").strip() not in {"linux/amd64", "linux/x86_64"}:
        raise ApprovalError("LINUX_DOCKER_ENGINE_REQUIRED")


def _preflight() -> tuple[dict[str, Any], dict[str, str], set[tuple[str, str]]]:
    base._no_symlink(BUNDLE_ROOT)
    input_hashes = _input_hashes()
    manifest_path = BUNDLE_ROOT / "manifest.json"
    rows_path = BUNDLE_ROOT / "bars.jsonl"
    if manifest_path.stat().st_size > entrypoint.MAX_MANIFEST_BYTES:
        raise ApprovalError("MANIFEST_SIZE_LIMIT")
    if rows_path.stat().st_size > entrypoint.MAX_ROWS_BYTES:
        raise ApprovalError("ROWS_SIZE_LIMIT")
    try:
        manifest, rows = entrypoint._load(
            manifest_path, rows_path, input_hashes["manifest.json"], input_hashes["bars.jsonl"])
        receipt = json.loads(_read_bounded(BUNDLE_ROOT / "preparation-receipt.json", 64 * 1024))
        selection = json.loads(_read_bounded(BUNDLE_ROOT / "selection.json", 64 * 1024))
    except (OSError, ValueError, TypeError, AttributeError, UnicodeError, json.JSONDecodeError) as exc:
        raise ApprovalError(f"BUNDLE_PREFLIGHT_FAILED:{type(exc).__name__}:{exc}") from exc
    if (not isinstance(receipt, dict)
            or receipt.get("schema") != "c6-f3-alphadojo-preparation-receipt-v1"
            or receipt.get("manifest_sha256") != input_hashes["manifest.json"]
            or receipt.get("rows_sha256") != input_hashes["bars.jsonl"]
            or receipt.get("selection_sha256") != input_hashes["selection.json"]
            or receipt.get("row_denominator") != manifest["expected_denominator"]
            or receipt.get("source_sha256") != manifest["source_sha256"]
            or receipt.get("acceptance_status") != "not_accepted"
            or receipt.get("effect_status") != "not_confirmed"):
        raise ApprovalError("BUNDLE_RECEIPT_OR_STATUS_MISMATCH")
    selected = selection.get("selected") if isinstance(selection, dict) else None
    if (not isinstance(selected, list) or len(selected) != 32
            or selection.get("schema") != "c6-alphadojo-deterministic-symbol-selection-v1"
            or selection.get("selected_symbol_count") != 32
            or selection.get("instrument_type") != "not_proven_by_suffix"):
        raise ApprovalError("BUNDLE_SELECTION_CONTRACT_MISMATCH")
    if any(not isinstance(item, dict) or set(item) != {"code", "symbol"}
           or not isinstance(item.get("code"), str)
           or not entrypoint.CODE_RE.fullmatch(item["code"])
           or not isinstance(item.get("symbol"), str)
           or not re.fullmatch(r"[0-9]{6}\.(?:SS|SZ)", item["symbol"])
           or item["code"] != ("CN:SSE:" if item["symbol"].endswith(".SS") else "CN:SZSE:")
               + item["symbol"][:6]
           for item in selected):
        raise ApprovalError("BUNDLE_SELECTION_ROW_INVALID")
    selected_codes = {item["code"] for item in selected}
    selected_symbols = {item["symbol"] for item in selected}
    row_codes = {row["code"] for row in rows}
    if len(selected_codes) != 32 or len(selected_symbols) != 32 or selected_codes != row_codes:
        raise ApprovalError("BUNDLE_SELECTION_ROW_DENOMINATOR_MISMATCH")
    if hashlib.sha256(_read_bounded(BUNDLE_ROOT / "selection.json", 64 * 1024)).hexdigest() != manifest.get("selection_sha256"):
        raise ApprovalError("BUNDLE_SELECTION_HASH_MISMATCH")
    expected_keys = {(row["code"], row["session"]) for row in rows if row["split"] == "forecast"}
    return manifest, input_hashes, expected_keys


def _command_sha256(payload: Mapping[str, Any]) -> str:
    command = {
        "template": "c6-f3-alphadojo-qlib-run-v1",
        "image_id": payload["image_id"], "run_id": payload["run_id"],
        "input_hashes": payload["input_hashes"], "source_hashes": payload["source_hashes"],
        "mounts": ["prepared-bundle:/opt/c6/input:ro", "no-host-output-mount"],
        "entrypoint": ["/usr/local/bin/python", "-I", "/opt/c6/alphadojo_entrypoint.py",
                       "/opt/c6/input/manifest.json", "/opt/c6/input/bars.jsonl",
                       payload["run_id"], payload["input_hashes"]["manifest.json"],
                       payload["input_hashes"]["bars.jsonl"]],
        "docker_policy": ["--pull=never", "--network=none", "--read-only",
                          "--user=65532:65532", "--cap-drop=ALL",
                          "--security-opt=no-new-privileges:true", "--pids-limit=64",
                          "--memory=2g", "--memory-swap=2g", "--cpus=2",
                          "--ulimit=fsize:104857600:104857600",
                          "--tmpfs:/tmp:noexec,nosuid,nodev:67108864",
                          "no-published-ports", "no-host-output-mount"],
        "environment": ["PYTHONHASHSEED=0", "LC_ALL=C.UTF-8", "TZ=UTC",
                        "OMP_NUM_THREADS=2", "HOME=/tmp/c6-home",
                        "MLFLOW_TRACKING_URI=file:///tmp/c6-mlruns"],
        "limits": RUN_LIMITS,
        "runner_uid": payload["runner_uid"], "runner_gid": payload["runner_gid"],
        "claim_root": payload["claim_root"], "output_relative": payload["output_relative"],
    }
    return hashlib.sha256(_canonical(command)).hexdigest()


def create_approval_request(*, run_id: str | None, claim_root: str) -> dict[str, Any]:
    if not sys.platform.startswith("linux") or not hasattr(os, "getuid") or os.getuid() == 0:
        raise ApprovalError("LINUX_NONROOT_WSL_HOST_REQUIRED")
    if run_id is None:
        run_id = str(uuid.uuid4())
    if not RUN_ID_RE.fullmatch(run_id):
        raise ApprovalError("RUN_ID_INVALID")
    claim_path = Path(claim_root)
    if (not claim_path.is_absolute() or ".." in claim_path.parts
            or base._under(claim_path, WORKSPACE)):
        raise ApprovalError("CLAIM_ROOT_MUST_BE_ABSOLUTE")
    base._no_symlink(claim_path)
    claim_stat = claim_path.stat()
    if claim_stat.st_uid != os.getuid() or stat.S_IMODE(claim_stat.st_mode) != 0o700:
        raise ApprovalError("CLAIM_ROOT_OWNER_OR_MODE_INVALID")
    _docker_linux_ready()
    manifest, input_hashes, _ = _preflight()
    source_hashes = _source_hashes()
    if manifest.get("transform_script_sha256") != source_hashes["research/c6_f3_alphadojo_dataset.py"]:
        raise ApprovalError("TRANSFORM_SOURCE_HASH_MISMATCH")
    image_id = _docker_image_id()
    if image_id != IMAGE_ID:
        raise ApprovalError("IMAGE_ID_MISMATCH")
    now = int(time.time())
    payload: dict[str, Any] = {
        "schema": APPROVAL_SCHEMA, "run_id": run_id,
        "scope": "offline_qlib_plumbing_forecast_only_no_effect_claim",
        "issued_at_epoch": now, "expires_at_epoch": now + 1800,
        "image_ref": IMAGE_REF, "image_id": image_id,
        "source_hashes": source_hashes, "input_hashes": input_hashes,
        "market_data_source_sha256": manifest["source_sha256"],
        "selection_sha256": input_hashes["selection.json"],
        "limits": RUN_LIMITS, "output_relative": f"runs/{run_id}",
        "runner_uid": os.getuid(), "runner_gid": os.getgid(),
        "claim_root": str(claim_path),
        "acceptance_status": "not_accepted", "effect_status": "not_confirmed",
        "trading_artifacts_allowed": False,
    }
    payload["command_sha256"] = _command_sha256(payload)
    for path in (RUNNER_ROOT, APPROVALS_ROOT, RUNS_ROOT, RUNS_ROOT / "container_ids"):
        _mkdir_checked(path)
    request_dir = APPROVALS_ROOT / run_id
    request_dir.mkdir(mode=0o700, exist_ok=False)
    payload_bytes = _canonical(payload)
    payload_path = request_dir / "approval.payload"
    payload_fd = os.open(payload_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(payload_fd, "wb") as stream:
        stream.write(payload_bytes)
        stream.flush()
        os.fsync(stream.fileno())
    return {"approval_request_dir": str(request_dir),
            "approval_payload_sha256": hashlib.sha256(payload_bytes).hexdigest(),
            "approval": payload, "docker_execution": "not_started"}


def _claim_once(claim_root: Path, run_id: str, payload_sha: str) -> Path:
    base._no_symlink(claim_root)
    if base._under(claim_root, WORKSPACE):
        raise ApprovalError("CLAIM_ROOT_MUST_BE_OUTSIDE_WORKSPACE")
    root_stat = claim_root.stat()
    if root_stat.st_uid != os.getuid() or stat.S_IMODE(root_stat.st_mode) != 0o700:
        raise ApprovalError("CLAIM_ROOT_OWNER_OR_MODE_INVALID")
    root_fd = os.open(claim_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                      | getattr(os, "O_NOFOLLOW", 0))
    name = f"{run_id}.claim"
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                     0o600, dir_fd=root_fd)
    except FileExistsError as exc:
        os.close(root_fd)
        raise ApprovalError("APPROVAL_ALREADY_CLAIMED") from exc
    try:
        content = _canonical({"schema": APPROVAL_SCHEMA, "run_id": run_id,
                              "approval_payload_sha256": payload_sha,
                              "claimed_at_epoch": int(time.time()), "state": "consumed"}) + b"\n"
        offset = 0
        while offset < len(content):
            offset += os.write(fd, content[offset:])
        os.fsync(fd)
    finally:
        os.close(fd)
        os.fsync(root_fd)
        os.close(root_fd)
    return claim_root / name


def _docker_argv(*, run_id: str, cidfile: Path, input_hashes: Mapping[str, str]) -> list[str]:
    return [
        "docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
        "--user=65532:65532", "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
        "--pids-limit=64", "--memory=2g", "--memory-swap=2g", "--cpus=2",
        "--ulimit", "fsize=104857600:104857600",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=67108864,uid=65532,gid=65532",
        "--stop-timeout=5", f"--cidfile={cidfile}", f"--label=lumo.c6.run_id={run_id}",
        "--workdir=/tmp", "--env=PYTHONHASHSEED=0", "--env=LC_ALL=C.UTF-8",
        "--env=TZ=UTC", "--env=OMP_NUM_THREADS=2", "--env=HOME=/tmp/c6-home",
        "--env=MLFLOW_TRACKING_URI=file:///tmp/c6-mlruns",
        "--mount", f"type=bind,src={BUNDLE_ROOT},dst=/opt/c6/input,readonly",
        "--entrypoint=/usr/local/bin/python", IMAGE_REF, "-I",
        "/opt/c6/alphadojo_entrypoint.py", "/opt/c6/input/manifest.json",
        "/opt/c6/input/bars.jsonl", run_id,
        input_hashes["manifest.json"], input_hashes["bars.jsonl"],
    ]


def _verify_result(stdout_path: Path, *, run_id: str, input_hashes: Mapping[str, str],
                   expected_keys: set[tuple[str, str]]) -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    with stdout_path.open("rb") as stream:
        for line in stream:
            if line.startswith(RESULT_MARKER):
                value = json.loads(line[len(RESULT_MARKER):].decode("utf-8"))
                if isinstance(value, dict):
                    matches.append(value)
    if len(matches) != 1:
        raise ApprovalError("CONTAINER_RESULT_MARKER_MISSING_OR_DUPLICATED")
    result = matches[0]
    required_result_fields = {
        "acceptance_status", "dataset_kind", "effect_status", "forecast_count",
        "input_manifest_sha256", "input_rows_sha256", "license_status",
        "native_provider_data_used", "pit_eligibility", "predictions", "qlib_executed",
        "qlib_integration_scope", "qlib_version", "run_id", "schema",
        "trading_artifacts_allowed",
    }
    if (set(result) != required_result_fields
            or result.get("schema") != "c6-f3-alphadojo-qlib-run-receipt-v1"
            or result.get("run_id") != run_id
            or result.get("dataset_kind") != "exploratory_public_market"
            or result.get("qlib_executed") is not True
            or result.get("qlib_version") != "0.9.7"
            or result.get("input_manifest_sha256") != input_hashes["manifest.json"]
            or result.get("input_rows_sha256") != input_hashes["bars.jsonl"]
            or result.get("forecast_count") != len(expected_keys)
            or result.get("license_status") != "not_confirmed"
            or result.get("pit_eligibility") != "not_proven"
            or result.get("effect_status") != "not_confirmed"
            or result.get("acceptance_status") != "not_accepted"
            or result.get("qlib_integration_scope") != "lgbmodel_dataset_api_smoke_without_native_provider"
            or result.get("native_provider_data_used") is not False
            or result.get("trading_artifacts_allowed") is not False):
        raise ApprovalError("CONTAINER_RESULT_CONTRACT_MISMATCH")
    predictions = result.get("predictions")
    if not isinstance(predictions, list) or len(predictions) != len(expected_keys):
        raise ApprovalError("CONTAINER_FORECAST_DENOMINATOR_MISMATCH")
    seen: set[tuple[str, str]] = set()
    for row in predictions:
        if not isinstance(row, dict) or set(row) != {"code", "session", "prediction"}:
            raise ApprovalError("CONTAINER_OUTPUT_FIELDS_INVALID")
        key = (row["code"], row["session"])
        if key in seen or key not in expected_keys:
            raise ApprovalError("CONTAINER_OUTPUT_KEY_INVALID_OR_DUPLICATED")
        value = row["prediction"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ApprovalError("CONTAINER_OUTPUT_NONFINITE")
        seen.add(key)
    if seen != expected_keys:
        raise ApprovalError("CONTAINER_OUTPUT_KEY_DENOMINATOR_MISMATCH")
    return result


def execute_approved_run(*, run_id: str, public_key: Path, claim_root: Path,
                         runner=subprocess.run) -> dict[str, Any]:
    if not sys.platform.startswith("linux") or not hasattr(os, "getuid") or os.getuid() == 0:
        raise ApprovalError("LINUX_NONROOT_WSL_HOST_REQUIRED")
    if not RUN_ID_RE.fullmatch(run_id):
        raise ApprovalError("RUN_ID_INVALID")
    _docker_linux_ready(runner=runner)
    request_dir = APPROVALS_ROOT / run_id
    payload_bytes = base._read_regular(request_dir / "approval.payload")
    signature = base._read_regular(request_dir / "approval.sig")
    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ApprovalError("APPROVAL_PAYLOAD_INVALID") from exc
    required = {
        "acceptance_status", "claim_root", "command_sha256", "effect_status", "expires_at_epoch",
        "image_id", "image_ref", "input_hashes", "issued_at_epoch", "limits",
        "market_data_source_sha256", "output_relative", "runner_gid", "runner_uid", "run_id",
        "schema", "scope", "selection_sha256", "source_hashes", "trading_artifacts_allowed",
    }
    now = int(time.time())
    if (not isinstance(payload, dict) or _canonical(payload) != payload_bytes or set(payload) != required
            or payload.get("schema") != APPROVAL_SCHEMA or payload.get("run_id") != run_id
            or payload.get("scope") != "offline_qlib_plumbing_forecast_only_no_effect_claim"
            or payload.get("acceptance_status") != "not_accepted"
            or payload.get("effect_status") != "not_confirmed"
            or payload.get("trading_artifacts_allowed") is not False
            or isinstance(payload.get("issued_at_epoch"), bool)
            or not isinstance(payload.get("issued_at_epoch"), int)
            or isinstance(payload.get("expires_at_epoch"), bool)
            or not isinstance(payload.get("expires_at_epoch"), int)
            or payload["issued_at_epoch"] > now or payload["expires_at_epoch"] <= now
            or payload["expires_at_epoch"] - payload["issued_at_epoch"] > 1800):
        raise ApprovalError("APPROVAL_SCOPE_FIELDS_OR_EXPIRY_INVALID")
    if (payload.get("image_id") != IMAGE_ID or payload.get("image_ref") != IMAGE_REF
            or payload.get("limits") != RUN_LIMITS
            or payload.get("output_relative") != f"runs/{run_id}"
            or payload.get("claim_root") != str(claim_root.absolute())
            or payload.get("runner_uid") != os.getuid() or payload.get("runner_gid") != os.getgid()):
        raise ApprovalError("APPROVAL_EXECUTION_POLICY_MISMATCH")
    manifest, input_hashes, expected_keys = _preflight()
    source_hashes = _source_hashes()
    if (payload.get("source_hashes") != source_hashes
            or payload.get("input_hashes") != input_hashes
            or payload.get("market_data_source_sha256") != manifest["source_sha256"]
            or payload.get("selection_sha256") != input_hashes["selection.json"]
            or manifest.get("transform_script_sha256") != source_hashes["research/c6_f3_alphadojo_dataset.py"]):
        raise ApprovalError("APPROVAL_SOURCE_OR_INPUT_HASH_MISMATCH")
    if _docker_image_id(runner=runner) != IMAGE_ID:
        raise ApprovalError("APPROVAL_IMAGE_ID_MISMATCH")
    core = dict(payload)
    expected_command_sha = core.pop("command_sha256")
    if expected_command_sha != _command_sha256(core):
        raise ApprovalError("APPROVAL_COMMAND_HASH_MISMATCH")
    fingerprint = base._trusted_fingerprint()
    base._verify_signature(payload_bytes, signature, public_key, fingerprint, runner=runner)
    output_dir = RUNS_ROOT / run_id
    cid_dir = RUNS_ROOT / "container_ids"
    cidfile = cid_dir / f"{run_id}.cid"
    for path in (RUNS_ROOT, cid_dir, output_dir.parent):
        base._no_symlink(path)
    if output_dir.exists() or output_dir.is_symlink() or cidfile.exists() or cidfile.is_symlink():
        raise ApprovalError("RUN_ID_ALREADY_EXISTS")
    claim = _claim_once(claim_root, run_id, hashlib.sha256(payload_bytes).hexdigest())
    output_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
    argv = _docker_argv(run_id=run_id, cidfile=cidfile, input_hashes=input_hashes)
    stdout_path, stderr_path = output_dir / "launcher.stdout.log", output_dir / "launcher.stderr.log"
    started = time.monotonic()
    try:
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True, bufsize=0)
    except OSError as exc:
        stdout_path.write_bytes(b"")
        stderr_path.write_text(f"DOCKER_RUNNER_UNAVAILABLE:{type(exc).__name__}\n", encoding="utf-8")
        exit_code, exceeded, timed_out, cleanup = 127, False, False, "not_started"
    else:
        exit_code, exceeded, timed_out, cleanup = base._stream_docker_process(
            process, cidfile, stdout_path, stderr_path, runner=runner,
            timeout=RUN_LIMITS["timeout_seconds"], byte_limit=RUN_LIMITS["stdout_stderr_bytes"])
    receipt: dict[str, Any] = {
        "schema": RECEIPT_SCHEMA, "run_id": run_id,
        "approval_payload_sha256": hashlib.sha256(payload_bytes).hexdigest(),
        "approval_claim": str(claim), "image_id": IMAGE_ID,
        "source_hashes": source_hashes, "input_hashes": input_hashes,
        "exit_code": exit_code, "timed_out": timed_out,
        "output_limit_exceeded": exceeded, "cleanup_status": cleanup,
        "elapsed_seconds": round(time.monotonic() - started, 6),
        "effect_status": "not_confirmed", "acceptance_status": "not_accepted",
        "trading_artifacts_allowed": False,
    }
    if exit_code == 0 and not exceeded and not timed_out:
        try:
            result = _verify_result(stdout_path, run_id=run_id, input_hashes=input_hashes,
                                    expected_keys=expected_keys)
            result_bytes = _canonical(result) + b"\n"
            with (output_dir / "result.json").open("xb") as stream:
                stream.write(result_bytes)
                stream.flush()
                os.fsync(stream.fileno())
            receipt["container_result_verified"] = True
            receipt["result_sha256"] = hashlib.sha256(result_bytes).hexdigest()
            receipt["forecast_count"] = result["forecast_count"]
            receipt["qlib_version"] = result["qlib_version"]
        except (OSError, ValueError, KeyError, TypeError, ApprovalError) as exc:
            receipt["container_result_verified"] = False
            receipt["container_result_error"] = str(exc)[:240]
            receipt["exit_code"] = 65
    else:
        receipt["container_result_verified"] = False
    receipt_bytes = _canonical(receipt) + b"\n"
    with (output_dir / "launcher_receipt.json").open("xb") as stream:
        stream.write(receipt_bytes)
        stream.flush()
        os.fsync(stream.fileno())
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    request = commands.add_parser("request-approval")
    request.add_argument("--run-id", default=None)
    request.add_argument("--claim-root", required=True)
    execute = commands.add_parser("execute")
    execute.add_argument("--run-id", required=True)
    execute.add_argument("--public-key", required=True, type=Path)
    execute.add_argument("--claim-root", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "request-approval":
            result = create_approval_request(run_id=args.run_id, claim_root=args.claim_root)
        else:
            result = execute_approved_run(run_id=args.run_id, public_key=args.public_key,
                                          claim_root=args.claim_root)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        if args.command == "execute" and result.get("exit_code") != 0:
            return 1
        return 0
    except (ApprovalError, OSError, ValueError, RuntimeError) as exc:
        print(f"C6_ALPHADOJO_APPROVAL_GATE_FAILED:{type(exc).__name__}:{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
