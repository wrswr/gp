"""One-use approval-gated, offline Qlib run for the pinned BaoStock R05 bundle.

This profile is intentionally independent of the earlier 2024 DuckDB sample.
It runs on a Linux/WSL host, consumes only the prepared, hash-pinned JSONL
bundle, and emits forecast-only exploratory output. It cannot establish data
rights, point-in-time completeness, or predictive effectiveness.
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
from pathlib import Path
from typing import Any, Mapping

WORKSPACE = Path(__file__).resolve().parents[1]
PROFILE_ID = "baostock-r05-random100-261sessions-exploratory-v1"
PROFILE_ROOT = WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104" / "baostock_qlib_runner_r05"
INPUT_ROOT = (WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104" /
              "baostock_r05_qlib_inputs" / "r05-run02-workspace-fix-20261107")
APPROVALS_ROOT = PROFILE_ROOT / "approval-requests"
RUNS_ROOT = PROFILE_ROOT / "runs"
LOCK_PATH = WORKSPACE / "research" / "requirements-qlib.lock"
TRUST_PIN_PATH = Path("/etc/lumo-c6/approved-signer.sha256")
# Replaced with the exact local image ID after the offline R05 image build.
IMAGE_REF = "sha256:6fa3bb84509a2f3c32c55db685eb9d029aebabac66a5558557f2446c9963b1a1"
EXPECTED_IMAGE_ID = IMAGE_REF
APPROVAL_SCHEMA = "c6-f3-baostock-r05-qlib-approval-v1"
RESULT_MARKER = b"C6_F3_BAOSTOCK_R05_RESULT="
EXPECTED_RESULT_KEYS = {
    "schema", "run_id", "profile_id", "dataset_kind", "input_hashes", "qlib_executed",
    "qlib_version", "qlib_native_provider", "forecast_count", "predictions",
    "source_rights_status", "pit_status",
    "effect_status", "acceptance_status", "trading_artifacts_allowed",
}
EXPECTED_QLIB_PROVIDER = {
    "format": "qlib-file-provider-day-v1",
    "calendar_sessions": 261,
    "instrument_count": 100,
    "calendar_lattice_rows": 26_100,
    "source_model_rows": 25_498,
    "feature_cells": 104_400,
    "label_cells": 26_100,
    "features": ["close_return_1d", "intraday_range", "log_volume", "log_amount"],
    "readback_verified": True,
}
RUN_LIMITS = {
    "cpus": "2", "memory": "2g", "pids": "64",
    "fsize_bytes": 104857600, "timeout_seconds": 900,
    "tmpfs_bytes": 67108864, "stdout_stderr_bytes": 10485760,
}
SOURCE_PATHS = (
    "research/c6_f3_baostock_r05_linux_runner.py",
    "research/c6_f3_baostock_r05_container_entrypoint.py",
    "research/Dockerfile.c6-f3-baostock-r05",
    "research/c6_f3_linux_docker_runner.py",
    "research/c6_f3_baostock_r05_qlib_adapter.py",
    "research/requirements-qlib.lock",
)
INPUT_NAMES = ("manifest.json", "rows.jsonl", "coverage.jsonl", "preparation-receipt.json")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
IMAGE_RE = re.compile(r"^(?:sha256:[0-9a-f]{64}|.+@sha256:[0-9a-f]{64})$")
EXPECTED_INPUT_HASHES = {
    "manifest.json": "012a23f72fb94c0714e04d0ad7452eff876d5d184c21fc59578eed294b1ebad7",
    "rows.jsonl": "63c8f6ba7581ac38cdd5ea05a47c293e5b0da2f466cfb52541f439f4640d0e57",
    "coverage.jsonl": "ac25573fb16749bf5c43d3fe820d6a1f6326fb3ac5e0adb0a10e4231016fc0e5",
    "preparation-receipt.json": "0ef04b7dff6612f44880679085921937260440e004ff19de9e3b5815ac271797",
}


class RunnerError(RuntimeError):
    pass


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_file(path: Path, maximum: int) -> bytes:
    import research.c6_f3_linux_docker_runner as base
    base._no_symlink(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
        raise RunnerError("INPUT_FILE_TOO_LARGE")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode)
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)):
            raise RunnerError("INPUT_CHANGED_DURING_OPEN")
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = os.read(fd, min(1 << 20, maximum + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > maximum:
                raise RunnerError("INPUT_SIZE_LIMIT_EXCEEDED")
        after = os.fstat(fd)
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise RunnerError("INPUT_CHANGED_DURING_READ")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _file_sha(path: Path) -> str:
    import research.c6_f3_linux_docker_runner as base
    base._no_symlink(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise RunnerError("HASH_TARGET_NOT_REGULAR")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise RunnerError("HASH_TARGET_CHANGED_DURING_OPEN")
        while block := stream.read(1 << 20):
            digest.update(block)
        after = os.fstat(stream.fileno())
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise RunnerError("HASH_TARGET_CHANGED_DURING_READ")
    return digest.hexdigest()


def _source_hashes() -> dict[str, str]:
    return {relative: _file_sha(WORKSPACE / relative) for relative in SOURCE_PATHS}


def _adapter_sha256(source_hashes: Mapping[str, str]) -> str:
    """Bind the exact transformation adapter from the frozen source tree.

    R05 input manifests intentionally do not claim a `transform_script_sha256`;
    the executable adapter is pinned as source code in SOURCE_PATHS instead.
    """
    relative = "research/c6_f3_baostock_r05_qlib_adapter.py"
    digest = source_hashes.get(relative)
    if not isinstance(digest, str) or not SHA_RE.fullmatch(digest):
        raise RunnerError("PINNED_R05_ADAPTER_SOURCE_HASH_MISSING_OR_INVALID")
    return digest


def _input_hashes() -> dict[str, str]:
    return {name: _file_sha(INPUT_ROOT / name) for name in INPUT_NAMES}


def _image_id(image_ref: str, *, runner=subprocess.run) -> str:
    if not IMAGE_RE.fullmatch(image_ref):
        raise RunnerError("IMAGE_REFERENCE_MUST_BE_DIGEST_PINNED")
    try:
        result = runner(["docker", "image", "inspect", "--format", "{{.Id}}", image_ref],
                        check=False, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RunnerError("LOCAL_DOCKER_IMAGE_INSPECT_FAILED") from exc
    value = (result.stdout or "").strip()
    if result.returncode != 0 or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise RunnerError("PINNED_BAOSTOCK_R05_IMAGE_NOT_AVAILABLE_LOCALLY")
    return value


def _validate_bundle() -> tuple[dict[str, str], dict[str, str]]:
    import research.c6_f3_baostock_r05_container_entrypoint as entry
    manifest_bytes = _check_file(INPUT_ROOT / "manifest.json", entry.MAX_MANIFEST_BYTES)
    rows_bytes = _check_file(INPUT_ROOT / "rows.jsonl", entry.MAX_ROWS_BYTES)
    coverage_bytes = _check_file(INPUT_ROOT / "coverage.jsonl", entry.MAX_COVERAGE_BYTES)
    receipt_bytes = _check_file(INPUT_ROOT / "preparation-receipt.json", entry.MAX_RECEIPT_BYTES)
    hashes = {"manifest.json": _sha(manifest_bytes), "rows.jsonl": _sha(rows_bytes),
              "coverage.jsonl": _sha(coverage_bytes),
              "preparation-receipt.json": _sha(receipt_bytes)}
    if hashes != EXPECTED_INPUT_HASHES:
        raise RunnerError("PINNED_BAOSTOCK_R05_INPUT_HASH_MISMATCH")
    entry._load(INPUT_ROOT / "manifest.json", INPUT_ROOT / "rows.jsonl",
                INPUT_ROOT / "coverage.jsonl", INPUT_ROOT / "preparation-receipt.json",
                "preflight-run-0001", hashes)
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    return hashes, manifest


def _command_spec(core: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "profile": PROFILE_ID,
        "image_ref": core["image_ref"], "image_id": core["image_id"],
        "run_id": core["run_id"], "input_hashes": core["input_hashes"],
        "source_hashes": core["source_hashes"], "lock_sha256": core["lock_sha256"],
        "entrypoint": ["/usr/local/bin/python", "-I", "/opt/c6/baostock_r05_entrypoint.py",
                       "/opt/c6/input/manifest.json", "/opt/c6/input/rows.jsonl",
                       "/opt/c6/input/coverage.jsonl", "/opt/c6/input/preparation-receipt.json",
                       core["run_id"], *[core["input_hashes"][name] for name in INPUT_NAMES]],
        "mounts": ["prepared-input:/opt/c6/input:ro", "no-host-output-mount"],
        "policy": ["--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
                   "no-new-privileges:true", "--pids-limit=64", "--memory=2g",
                   "--memory-swap=2g", "--cpus=2", "--ulimit=fsize=104857600:104857600",
                   "--tmpfs:/tmp:size=67108864", "no-published-ports"],
        "limits": RUN_LIMITS, "uid": core["execution_uid"], "gid": core["execution_gid"],
        "claim_root": core["claim_root"], "output_relative": core["output_relative"],
    }


def create_approval_request(*, run_id: str, claim_root: str,
                            image_ref: str | None = None) -> dict[str, Any]:
    """Freeze the exact one-run approval payload; does not start a container."""
    if not sys.platform.startswith("linux") or not hasattr(os, "getuid"):
        raise RunnerError("APPROVAL_REQUEST_MUST_BE_CREATED_IN_LINUX_WSL")
    if not RUN_ID_RE.fullmatch(run_id):
        raise RunnerError("RUN_ID_INVALID")
    if os.getuid() == 0:
        raise RunnerError("NON_ROOT_LINUX_USER_REQUIRED")
    claim_path = Path(claim_root)
    if not claim_path.is_absolute() or ".." in claim_path.parts or not claim_root.startswith("/"):
        raise RunnerError("CLAIM_ROOT_MUST_BE_ABSOLUTE_LINUX_PATH")
    import research.c6_f3_linux_docker_runner as base
    base._no_symlink(claim_path)
    if base._under(claim_path, WORKSPACE):
        raise RunnerError("CLAIM_ROOT_MUST_BE_OUTSIDE_WORKSPACE")
    claim_stat = claim_path.lstat()
    if (not stat.S_ISDIR(claim_stat.st_mode) or claim_stat.st_uid != os.getuid()
            or stat.S_IMODE(claim_stat.st_mode) != 0o700):
        raise RunnerError("CLAIM_ROOT_MUST_BE_USER_OWNED_0700")
    ref = image_ref or IMAGE_REF
    if ref != IMAGE_REF or not IMAGE_RE.fullmatch(ref):
        raise RunnerError("PINNED_BAOSTOCK_R05_IMAGE_REF_MISMATCH")
    if not INPUT_ROOT.is_dir() or INPUT_ROOT.is_symlink():
        raise RunnerError("PREPARED_INPUT_DIRECTORY_MISSING_OR_SYMLINK")
    input_hashes, manifest = _validate_bundle()
    image_id = _image_id(ref)
    source_hashes = _source_hashes()
    now = int(time.time())
    core: dict[str, Any] = {
        "schema": APPROVAL_SCHEMA, "profile_id": PROFILE_ID, "run_id": run_id,
        "scope": "offline_exploratory_forecast_only_no_effect_claim",
        "issued_at_epoch": now, "expires_at_epoch": now + 3600,
        "image_ref": ref, "image_id": image_id,
        "source_hashes": source_hashes, "input_hashes": input_hashes,
        "source_bundle_hashes": manifest["source_bundle_hashes"],
        "adapter_sha256": _adapter_sha256(source_hashes),
        "lock_sha256": _file_sha(LOCK_PATH), "limits": RUN_LIMITS,
        "output_relative": f"runs/{run_id}", "execution_uid": os.getuid(),
        "execution_gid": os.getgid(), "claim_root": str(claim_path),
        "rights_status": "not_independently_confirmed", "pit_status": "not_proven",
        "effect_status": "not_confirmed", "acceptance_status": "not_accepted",
    }
    core["command_sha256"] = _sha(_canonical(_command_spec(core)))
    request_dir = APPROVALS_ROOT / run_id
    APPROVALS_ROOT.mkdir(parents=True, exist_ok=True)
    RUNS_ROOT.mkdir(parents=True, exist_ok=True)
    (RUNS_ROOT / "container_ids").mkdir(parents=True, exist_ok=True)
    import research.c6_f3_linux_docker_runner as base
    for path in (APPROVALS_ROOT, RUNS_ROOT, RUNS_ROOT / "container_ids"):
        base._no_symlink(path)
    request_dir.mkdir(mode=0o700, exist_ok=False)
    payload = _canonical(core)
    with (request_dir / "approval.payload").open("xb") as stream:
        stream.write(payload); stream.flush(); os.fsync(stream.fileno())
    return {"approval_request_dir": str(request_dir),
            "approval_payload_sha256": _sha(payload), "approval": core,
            "docker_execution": "not_started"}


def _claim_once(claim_root: Path, run_id: str, payload_sha: str) -> Path:
    import research.c6_f3_linux_docker_runner as base
    base._no_symlink(claim_root)
    if base._under(claim_root, WORKSPACE):
        raise RunnerError("CLAIM_ROOT_MUST_BE_OUTSIDE_WORKSPACE")
    fd_root = os.open(claim_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                       | getattr(os, "O_NOFOLLOW", 0))
    try:
        st = os.fstat(fd_root)
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise RunnerError("CLAIM_ROOT_MUST_BE_USER_OWNED_0700")
        name = run_id + ".claim"
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                     0o600, dir_fd=fd_root)
        try:
            body = _canonical({"schema": APPROVAL_SCHEMA, "run_id": run_id,
                               "approval_payload_sha256": payload_sha,
                               "claimed_at_epoch": int(time.time()), "state": "consumed"}) + b"\n"
            view = memoryview(body)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(fd_root)
    except FileExistsError as exc:
        raise RunnerError("APPROVAL_ALREADY_CLAIMED") from exc
    finally:
        os.close(fd_root)
    return claim_root / (run_id + ".claim")


def _docker_argv(*, image_ref: str, run_id: str, cidfile: Path,
                 uid: int, gid: int, input_hashes: Mapping[str, str]) -> list[str]:
    import research.c6_f3_linux_docker_runner as base
    if not IMAGE_RE.fullmatch(image_ref) or uid <= 0 or gid < 0:
        raise RunnerError("DOCKER_IDENTITY_OR_IMAGE_INVALID")
    base._no_symlink(INPUT_ROOT); base._no_symlink(RUNS_ROOT); base._no_symlink(cidfile.parent)
    entry_args = ["/opt/c6/input/" + name for name in INPUT_NAMES]
    entry_args += [run_id] + [input_hashes[name] for name in INPUT_NAMES]
    return [
        "docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
        f"--user={uid}:{gid}", "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
        "--pids-limit=64", "--memory=2g", "--memory-swap=2g", "--cpus=2",
        "--ulimit", "fsize=104857600:104857600",
        f"--tmpfs=/tmp:rw,noexec,nosuid,nodev,size={RUN_LIMITS['tmpfs_bytes']},uid={uid},gid={gid}",
        "--stop-timeout=5", f"--cidfile={cidfile.absolute()}",
        f"--label=lumo.c6.profile={PROFILE_ID}", f"--label=lumo.c6.run_id={run_id}",
        "--workdir=/tmp", "--env=PYTHONHASHSEED=0", "--env=LC_ALL=C.UTF-8",
        "--env=TZ=UTC", "--env=OMP_NUM_THREADS=2", "--env=HOME=/tmp/c6-home",
        "--env=MLFLOW_TRACKING_URI=file:///tmp/c6-mlruns",
        "--mount", f"type=bind,src={INPUT_ROOT.absolute()},dst=/opt/c6/input,readonly",
        "--entrypoint=/usr/local/bin/python", image_ref,
        "-I", "/opt/c6/baostock_r05_entrypoint.py", *entry_args,
    ]


def _verify_result(stdout_path: Path, *, run_id: str, input_hashes: Mapping[str, str]) -> dict[str, Any]:
    import research.c6_f3_baostock_r05_container_entrypoint as entry
    found: list[dict[str, Any]] = []
    with stdout_path.open("rb") as stream:
        for line in stream:
            if line.startswith(RESULT_MARKER):
                value = json.loads(line[len(RESULT_MARKER):].decode("utf-8"))
                if isinstance(value, dict):
                    found.append(value)
    if len(found) != 1:
        raise RunnerError("R05_CONTAINER_RESULT_MISSING_OR_DUPLICATED")
    result = found[0]
    if (set(result) != EXPECTED_RESULT_KEYS
            or result.get("schema") != entry.RECEIPT_SCHEMA or result.get("run_id") != run_id
            or result.get("profile_id") != PROFILE_ID
            or result.get("dataset_kind") != "exploratory_public_market"
            or result.get("qlib_executed") is not True or result.get("qlib_version") != "0.9.7"
            or result.get("qlib_native_provider") != EXPECTED_QLIB_PROVIDER
            or result.get("input_hashes") != dict(input_hashes)
            or result.get("forecast_count") != 3866
            or result.get("source_rights_status") != "not_independently_confirmed"
            or result.get("pit_status") != "not_proven"
            or result.get("effect_status") != "not_confirmed"
            or result.get("acceptance_status") != "not_accepted"
            or result.get("trading_artifacts_allowed") is not False):
        raise RunnerError("R05_CONTAINER_RESULT_CONTRACT_MISMATCH")
    predictions = result.get("predictions")
    if not isinstance(predictions, list) or len(predictions) != 3866:
        raise RunnerError("R05_FORECAST_DENOMINATOR_MISMATCH")
    seen: set[tuple[str, str]] = set()
    for row in predictions:
        if not isinstance(row, dict) or set(row) != {"code", "session", "prediction"}:
            raise RunnerError("FORECAST_FIELDS_INVALID")
        key = (row["code"], row["session"])
        if (key in seen or not isinstance(key[0], str) or not entry.CODE_RE.fullmatch(key[0])
                or not isinstance(key[1], str) or not entry.DATE_RE.fullmatch(key[1])):
            raise RunnerError("FORECAST_KEY_DUPLICATED_OR_INVALID")
        value = row["prediction"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise RunnerError("FORECAST_VALUE_NONFINITE")
        seen.add(key)
    forecast_rows = []
    with (INPUT_ROOT / "rows.jsonl").open("rb") as stream:
        for line in stream:
            row = json.loads(line.decode("utf-8"))
            if row.get("split") == "forecast":
                forecast_rows.append((row.get("code"), row.get("session")))
    if seen != set(forecast_rows):
        raise RunnerError("FORECAST_KEYS_DO_NOT_MATCH_INPUT_DENOMINATOR")
    return result


def execute_approved_run(*, run_id: str, public_key_path: Path,
                         claim_root: Path, runner=subprocess.run) -> dict[str, Any]:
    if not sys.platform.startswith("linux") or not hasattr(os, "getuid"):
        raise RunnerError("EXECUTION_REQUIRES_LINUX_WSL")
    if os.getuid() == 0 or not RUN_ID_RE.fullmatch(run_id):
        raise RunnerError("NONROOT_IDENTITY_OR_RUN_ID_INVALID")
    import research.c6_f3_linux_docker_runner as base
    request_dir = APPROVALS_ROOT / run_id
    payload_bytes = base._read_regular(request_dir / "approval.payload")
    signature = base._read_regular(request_dir / "approval.sig")
    payload = json.loads(payload_bytes.decode("utf-8"))
    if not isinstance(payload, dict) or _canonical(payload) != payload_bytes:
        raise RunnerError("APPROVAL_PAYLOAD_NOT_CANONICAL")
    required = {"schema", "profile_id", "run_id", "scope", "issued_at_epoch", "expires_at_epoch",
                "image_ref", "image_id", "source_hashes", "input_hashes", "source_bundle_hashes",
                "adapter_sha256", "lock_sha256", "limits", "output_relative", "execution_uid",
                "execution_gid", "claim_root", "rights_status", "pit_status", "effect_status",
                "acceptance_status", "command_sha256"}
    if set(payload) != required or payload.get("schema") != APPROVAL_SCHEMA:
        raise RunnerError("APPROVAL_FIELDS_OR_SCHEMA_INVALID")
    now = int(time.time())
    if (payload["run_id"] != run_id or payload["profile_id"] != PROFILE_ID
            or payload["scope"] != "offline_exploratory_forecast_only_no_effect_claim"
            or isinstance(payload["issued_at_epoch"], bool) or not isinstance(payload["issued_at_epoch"], int)
            or isinstance(payload["expires_at_epoch"], bool) or not isinstance(payload["expires_at_epoch"], int)
            or payload["issued_at_epoch"] > now or payload["expires_at_epoch"] <= now
            or payload["expires_at_epoch"] - payload["issued_at_epoch"] > 3600):
        raise RunnerError("APPROVAL_WINDOW_OR_SCOPE_INVALID")
    if (payload["image_ref"] != IMAGE_REF
            or payload["limits"] != RUN_LIMITS or payload["output_relative"] != f"runs/{run_id}"
            or payload["claim_root"] != str(claim_root.absolute())
            or payload["execution_uid"] != os.getuid() or payload["execution_gid"] != os.getgid()
            or payload["rights_status"] != "not_independently_confirmed"
            or payload["pit_status"] != "not_proven" or payload["effect_status"] != "not_confirmed"
            or payload["acceptance_status"] != "not_accepted"):
        raise RunnerError("APPROVAL_EXECUTION_POLICY_MISMATCH")
    input_hashes, manifest = _validate_bundle()
    source_hashes = _source_hashes()
    if (payload["source_hashes"] != source_hashes or payload["input_hashes"] != input_hashes
            or payload["source_bundle_hashes"] != manifest["source_bundle_hashes"]
            or payload["adapter_sha256"] != _adapter_sha256(source_hashes)
            or payload["lock_sha256"] != _file_sha(LOCK_PATH)):
        raise RunnerError("APPROVAL_SOURCE_OR_INPUT_HASH_MISMATCH")
    image_id = _image_id(payload["image_ref"])
    if payload["image_id"] != image_id:
        raise RunnerError("APPROVAL_IMAGE_ID_MISMATCH")
    core = dict(payload); command_hash = core.pop("command_sha256")
    if command_hash != _sha(_canonical(_command_spec(core))):
        raise RunnerError("APPROVAL_COMMAND_HASH_MISMATCH")
    fingerprint = base._trusted_fingerprint()
    base._verify_signature(payload_bytes, signature, public_key_path, fingerprint, runner=runner)
    output_dir = RUNS_ROOT / run_id
    cid_dir = RUNS_ROOT / "container_ids"
    cidfile = cid_dir / f"{run_id}.cid"
    for path in (APPROVALS_ROOT, RUNS_ROOT, cid_dir):
        base._no_symlink(path)
    if output_dir.exists() or output_dir.is_symlink() or cidfile.exists() or cidfile.is_symlink():
        raise RunnerError("RUN_ID_ALREADY_USED")
    claim = _claim_once(claim_root, run_id, _sha(payload_bytes))
    output_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
    argv = _docker_argv(image_ref=payload["image_ref"], run_id=run_id, cidfile=cidfile,
                       uid=os.getuid(), gid=os.getgid(), input_hashes=input_hashes)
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
        "schema": "c6-f3-baostock-r05-docker-launch-receipt-v1", "run_id": run_id,
        "approval_payload_sha256": _sha(payload_bytes), "approval_claim": str(claim),
        "image_ref": payload["image_ref"], "image_id": image_id,
        "input_hashes": input_hashes, "source_hashes": source_hashes,
        "exit_code": exit_code, "timed_out": timed_out,
        "output_limit_exceeded": exceeded, "cleanup_status": cleanup,
        "elapsed_seconds": round(time.monotonic() - started, 6),
        "effect_status": "not_confirmed", "acceptance_status": "not_accepted",
        "trading_artifacts_allowed": False,
    }
    if exit_code == 0 and not exceeded and not timed_out:
        try:
            result = _verify_result(stdout_path, run_id=run_id, input_hashes=input_hashes)
            result_bytes = _canonical(result) + b"\n"
            with (output_dir / "result.json").open("xb") as stream:
                stream.write(result_bytes); stream.flush(); os.fsync(stream.fileno())
            receipt["container_result_verified"] = True
            receipt["result_sha256"] = _sha(result_bytes)
            receipt["forecast_count"] = 3866
            receipt["qlib_version"] = "0.9.7"
        except (OSError, ValueError, KeyError, TypeError, RunnerError) as exc:
            receipt["container_result_verified"] = False
            receipt["container_result_error"] = str(exc)[:240]
            receipt["exit_code"] = 65
    else:
        receipt["container_result_verified"] = False
    data = _canonical(receipt) + b"\n"
    with (output_dir / "launcher_receipt.json").open("xb") as stream:
        stream.write(data); stream.flush(); os.fsync(stream.fileno())
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare-approval")
    prep.add_argument("--run-id", required=True)
    prep.add_argument("--claim-root", required=True)
    execute = sub.add_parser("execute")
    execute.add_argument("--run-id", required=True)
    execute.add_argument("--public-key", required=True)
    execute.add_argument("--claim-root", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare-approval":
            result = create_approval_request(run_id=args.run_id, claim_root=args.claim_root)
        else:
            result = execute_approved_run(run_id=args.run_id, public_key_path=Path(args.public_key),
                                          claim_root=Path(args.claim_root))
        print(json.dumps(result, sort_keys=True, indent=2))
        return 0 if args.command == "prepare-approval" or result.get("container_result_verified") else 1
    except Exception as exc:
        print(json.dumps({"status": "failed", "reason": f"{type(exc).__name__}:{exc}"},
                         sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
