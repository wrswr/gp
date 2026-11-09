"""Fail-closed Linux Docker launcher for an isolated C6 Qlib forecast run.

This module is the host-side execution boundary, not a model implementation.
It requires a reviewed, digest-pinned local image, a hash-bound Ed25519
one-use approval, a fixed synthetic fixture directory, and an external claim
root. It never pulls images or installs dependencies on the host. The image lock is validated separately; runtime still requires a reviewed image digest, signer trust pin, and one-use approval.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import selectors
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence


SCHEMA = "lumo-c6-f3-docker-approval-v2"
WORKSPACE = Path(__file__).resolve().parents[1]
F3_ROOT = WORKSPACE / "lab_tmp" / "portfolio_c6_20261031" / "f3_docker_work"
FIXTURE_ROOT = F3_ROOT / "fixtures"
RUNS_ROOT = F3_ROOT / "runs"
LOCK_PATH = WORKSPACE / "research" / "requirements-qlib.lock"
TRUST_PIN_PATH = Path("/etc/lumo-c6/approved-signer.sha256")
SOURCE_PATHS = (
    "research/c6_f3_linux_docker_runner.py",
    "research/requirements-qlib.lock",
    "research/c6_f3_container_entrypoint.py",
    "research/c6_f3_synthetic_fixture.py",
    "research/Dockerfile.c6-f3-synthetic",
)
RUN_LIMITS = {
    "cpus": "2",
    "memory": "2g",
    "pids": "64",
    "fsize_bytes": 104857600,
    "timeout_seconds": 900,
    "tmpfs_bytes": 67108864,
    "stdout_stderr_bytes": 10485760,
}
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")
IMAGE_RE = re.compile(r"^.+@sha256:[0-9a-f]{64}$")


class GateError(RuntimeError):
    """Stable fail-closed gate error."""


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _no_symlink(path: Path) -> None:
    """Reject symlinks and non-regular path components on the Linux host."""
    absolute = path.absolute()
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            st = current.lstat()
        except FileNotFoundError:
            raise GateError(f"PATH_COMPONENT_MISSING:{current}") from None
        if stat.S_ISLNK(st.st_mode):
            raise GateError(f"SYMLINK_PATH_COMPONENT:{current}")


def _read_regular(path: Path) -> bytes:
    _no_symlink(path)
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise GateError(f"NOT_REGULAR_FILE:{path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
            raise GateError(f"FILE_CHANGED_DURING_OPEN:{path}")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(fd)
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
            opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns
        ):
            raise GateError(f"FILE_CHANGED_DURING_READ:{path}")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _under(path: Path, root: Path) -> bool:
    try:
        path.absolute().relative_to(root.absolute())
        return True
    except ValueError:
        return False


def _readiness_lock(lock_bytes: bytes) -> str:
    text = lock_bytes.decode("utf-8")
    # Refuse the current explanatory blocker and any floating/unhashed lock.
    entries = [line.strip() for line in text.splitlines()
               if line.strip() and not line.lstrip().startswith("#")]
    if not entries:
        raise GateError("QLIB_DEPENDENCY_LOCK_BLOCKED")
    pin_re = re.compile(r"^[A-Za-z0-9_.-]+==[0-9][A-Za-z0-9.!+_-]*\s+--hash=sha256:[0-9a-f]{64}$")
    if not all(pin_re.fullmatch(entry) for entry in entries):
        raise GateError("QLIB_DEPENDENCY_LOCK_NOT_EXACT_AND_HASHED")
    if not any(entry.lower().startswith("pyqlib==") for entry in entries):
        raise GateError("PYQLIB_PIN_MISSING_FROM_LOCK")
    return sha256_bytes(lock_bytes)


def _locked_qlib_version(lock_bytes: bytes) -> str:
    entries = [line.strip() for line in lock_bytes.decode("utf-8").splitlines()
               if line.strip() and not line.lstrip().startswith("#")]
    matches = [re.fullmatch(r"pyqlib==([0-9][A-Za-z0-9.!+_-]*)\s+--hash=sha256:[0-9a-f]{64}", line)
               for line in entries]
    versions = [match.group(1) for match in matches if match]
    if len(versions) != 1:
        raise GateError("PYQLIB_PIN_MISSING_OR_AMBIGUOUS")
    return versions[0]


def _approval_command_sha256(image_ref: str, image_id: str, run_id: str,
                             fixture_hashes: Mapping[str, str], uid: int, gid: int) -> str:
    return sha256_bytes(canonical_json({
        "argv_template": "c6-f3-docker-v5",
        "image_ref": image_ref,
        "image_id": image_id,
        "run_id": run_id,
        "entrypoint": ["/usr/local/bin/python", "-I", "/opt/c6/container_entrypoint.py",
                       "/opt/c6/fixtures/manifest.json", "/opt/c6/fixtures/rows.json",
                       run_id, fixture_hashes["manifest.json"], fixture_hashes["rows.json"]],
        "embedded_fixture": "/opt/c6/fixtures:ro",
        "host_output": "host-created-only-after-validated-stdout-result",
        "environment": ["PYTHONHASHSEED=0", "LC_ALL=C.UTF-8", "TZ=UTC",
                         "OMP_NUM_THREADS=2", "HOME=/tmp/c6-home",
                         "MLFLOW_TRACKING_URI=file:///tmp/c6-mlruns"],
        "docker_policy": ["--pull=never", "--network=none", "--read-only",
                           "--entrypoint=/usr/local/bin/python", "--cap-drop=ALL",
                           "no-new-privileges:true", "--pids-limit=64", "--memory=2g",
                           "--memory-swap=2g", "--cpus=2", "--ulimit=fsize:104857600",
                           "--tmpfs:/tmp:noexec,nosuid,nodev:67108864", "--workdir=/tmp",
                          f"--label=lumo.c6.run_id={run_id}", "--stop-timeout=5",
                          "no-host-bind-mounts", "no-published-ports"],
        "limits": RUN_LIMITS,
        "uid": uid,
        "gid": gid,
        "output_relative": f"runs/{run_id}",
    }))


def _verify_signature(payload: bytes, signature: bytes, public_key: Path,
                      expected_fingerprint: str, *, runner=subprocess.run) -> None:
    if _under(public_key, WORKSPACE):
        raise GateError("APPROVER_PUBLIC_KEY_MUST_BE_EXTERNAL")
    key_bytes = _read_regular(public_key)
    fingerprint = sha256_bytes(key_bytes)
    if not SHA_RE.fullmatch(expected_fingerprint) or fingerprint != expected_fingerprint.lower():
        raise GateError("APPROVAL_PUBLIC_KEY_FINGERPRINT_MISMATCH")
    # Use a private temporary directory and argv-only subprocess invocation.
    import tempfile
    with tempfile.TemporaryDirectory(prefix="c6-f3-verify-") as td:
        payload_path = Path(td) / "payload.json"
        sig_path = Path(td) / "approval.sig"
        key_path = Path(td) / "approval-public.pem"
        for target, data in ((payload_path, payload), (sig_path, signature), (key_path, key_bytes)):
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        try:
            result = runner(
                ["openssl", "pkeyutl", "-verify", "-rawin", "-pubin",
                 "-inkey", str(key_path), "-sigfile", str(sig_path), "-in", str(payload_path)],
                check=False, capture_output=True, timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GateError("OPENSSL_SIGNATURE_VERIFIER_UNAVAILABLE") from exc
        if result.returncode != 0:
            raise GateError("APPROVAL_SIGNATURE_INVALID")


def _trusted_fingerprint(path: Path = TRUST_PIN_PATH) -> str:
    if path != TRUST_PIN_PATH:
        raise GateError("TRUST_PIN_PATH_IS_FIXED_BY_POLICY")
    if _under(path, WORKSPACE):
        raise GateError("TRUST_PIN_MUST_BE_EXTERNAL")
    _no_symlink(path)
    # Every ancestor must be root-owned and not writable by group/other. The
    # fingerprint is public, so the root-owned pin must be read-only but
    # readable by this non-root runner (0444); a 0400 pin would make the
    # intended non-root execution impossible. A caller cannot supply its own
    # fingerprint file or choose a self-signed key.
    current = Path(path.anchor)
    for part in path.parts[1:-1]:
        current = current / part
        parent_st = current.lstat()
        if parent_st.st_uid != 0 or stat.S_IMODE(parent_st.st_mode) & 0o022:
            raise GateError("TRUST_PIN_PARENT_PERMISSION_OR_OWNER_INVALID")
    st = path.lstat()
    if not _trusted_pin_stat_valid(st):
        raise GateError("TRUST_PIN_PERMISSION_OR_OWNER_INVALID")
    value = _read_regular(path).decode("ascii").strip().lower()
    if not SHA_RE.fullmatch(value):
        raise GateError("TRUST_PIN_FORMAT_INVALID")
    return value


def _trusted_pin_stat_valid(st: os.stat_result) -> bool:
    """The public trust pin is root-owned, read-only, and readable by users."""
    # This policy validator is also exercised by the Windows-hosted test
    # suite.  The decision depends on the stat record itself, not on whether
    # the host exposes POSIX ``getuid``; the Docker runner separately refuses
    # to launch outside Linux.
    return st.st_uid == 0 and stat.S_IMODE(st.st_mode) == 0o444


def _docker_image_id(image_ref: str, *, runner=subprocess.run) -> str:
    if not IMAGE_RE.fullmatch(image_ref):
        raise GateError("IMAGE_REFERENCE_MUST_USE_IMMUTABLE_DIGEST")
    try:
        result = runner(["docker", "image", "inspect", "--format", "{{.Id}}", image_ref],
                        check=False, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GateError("LOCAL_DOCKER_IMAGE_INSPECT_FAILED") from exc
    image_id = (result.stdout or "").strip()
    if result.returncode != 0 or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise GateError("PINNED_IMAGE_NOT_AVAILABLE_LOCALLY_NO_PULL")
    return image_id


def build_docker_argv(image_ref: str, output_dir: Path, run_id: str,
                      cidfile: Path, uid: int, gid: int,
                      fixture_hashes: Mapping[str, str]) -> list[str]:
    """Return the only permitted container invocation; never accept caller flags."""
    if not IMAGE_RE.fullmatch(image_ref):
        raise GateError("IMAGE_REFERENCE_MUST_USE_IMMUTABLE_DIGEST")
    for path in (output_dir, cidfile.parent):
        _no_symlink(path)
    if uid <= 0 or gid < 0:
        raise GateError("NON_ROOT_LINUX_ID_REQUIRED")
    return [
        "docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
        f"--user={uid}:{gid}", "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
        "--pids-limit=64", "--memory=2g", "--memory-swap=2g", "--cpus=2",
        "--ulimit", f"fsize={RUN_LIMITS['fsize_bytes']}:{RUN_LIMITS['fsize_bytes']}",
        "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,size={RUN_LIMITS['tmpfs_bytes']},uid={uid},gid={gid}",
        "--stop-timeout=5", f"--cidfile={cidfile.absolute()}",
        f"--label=lumo.c6.run_id={run_id}",
        # Qlib 0.9.7's MLflowExpManager builds a relative FileLock path by
        # stripping the leading slash from file:/tmp/... . Run with cwd=/tmp
        # so that lock and MLflow files stay on the bounded tmpfs, not the
        # read-only image workdir.
        "--workdir=/tmp", "--env=PYTHONHASHSEED=0", "--env=LC_ALL=C.UTF-8",
        "--env=TZ=UTC", "--env=OMP_NUM_THREADS=2", "--env=HOME=/tmp/c6-home",
        "--env=MLFLOW_TRACKING_URI=file:///tmp/c6-mlruns",
        "--entrypoint=/usr/local/bin/python", image_ref,
        "-I", "/opt/c6/container_entrypoint.py",
        "/opt/c6/fixtures/manifest.json", "/opt/c6/fixtures/rows.json", run_id,
        fixture_hashes["manifest.json"], fixture_hashes["rows.json"],
    ]


def _claim_once(claim_root: Path, run_id: str, payload_hash: str) -> Path:
    if not sys.platform.startswith("linux") or not hasattr(os, "getuid"):
        raise GateError("CLAIM_REQUIRES_LINUX")
    _no_symlink(claim_root)
    if _under(claim_root, WORKSPACE):
        raise GateError("CLAIM_ROOT_MUST_BE_OUTSIDE_WORKSPACE")
    root_fd = os.open(claim_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                      | getattr(os, "O_NOFOLLOW", 0))
    root_st = os.fstat(root_fd)
    if root_st.st_uid != os.getuid() or stat.S_IMODE(root_st.st_mode) != 0o700:
        os.close(root_fd)
        raise GateError("CLAIM_ROOT_MUST_BE_CURRENT_USER_0700")
    claim_path = claim_root / f"{run_id}.claim"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(claim_path.name, flags, 0o600, dir_fd=root_fd)
    except FileExistsError as exc:
        os.close(root_fd)
        raise GateError("APPROVAL_ALREADY_CLAIMED") from exc
    try:
        payload = canonical_json({"schema": SCHEMA, "run_id": run_id,
                                  "approval_payload_sha256": payload_hash,
                                  "claimed_at_epoch": int(time.time()), "state": "consumed"}) + b"\n"
        offset = 0
        while offset < len(payload):
            offset += os.write(fd, payload[offset:])
        os.fsync(fd)
    finally:
        os.close(fd)
        os.fsync(root_fd)
        os.close(root_fd)
    return claim_path


def execute_approved_run(*, approval_payload_path: Path, approval_signature_path: Path,
                         public_key_path: Path,
                         image_ref: str, claim_root: Path, runner=subprocess.run) -> dict[str, Any]:
    """Verify all gates, consume a one-use claim, and launch exactly one Docker run."""
    if not sys.platform.startswith("linux"):
        raise GateError("LINUX_HOST_REQUIRED")
    payload_bytes = _read_regular(approval_payload_path)
    signature = _read_regular(approval_signature_path)
    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise GateError("APPROVAL_PAYLOAD_INVALID_JSON") from exc
    if not isinstance(payload, Mapping) or canonical_json(payload) != payload_bytes:
        raise GateError("APPROVAL_PAYLOAD_NOT_CANONICAL")
    required = {"schema", "run_id", "scope", "issued_at_epoch", "expires_at_epoch",
                "image_ref", "image_id", "source_hashes", "fixture_hashes",
                "lock_sha256", "command_sha256", "limits", "output_relative",
                "execution_uid", "execution_gid", "claim_root"}
    if set(payload) != required or payload.get("schema") != SCHEMA:
        raise GateError("APPROVAL_FIELDS_MISMATCH")
    run_id = payload.get("run_id")
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise GateError("INVALID_RUN_ID")
    if payload.get("scope") != "synthetic_only_forecast_only":
        raise GateError("SCOPE_NOT_SYNTHETIC_FORECAST_ONLY")
    now = int(time.time())
    if (isinstance(payload.get("issued_at_epoch"), bool) or
            not isinstance(payload.get("issued_at_epoch"), int) or
            isinstance(payload.get("expires_at_epoch"), bool) or
            not isinstance(payload.get("expires_at_epoch"), int) or
            payload["issued_at_epoch"] > now or payload["expires_at_epoch"] <= now or
            payload["expires_at_epoch"] - payload["issued_at_epoch"] > 3600):
        raise GateError("APPROVAL_EXPIRED_OR_INVALID_WINDOW")
    if payload.get("image_ref") != image_ref:
        raise GateError("APPROVAL_IMAGE_REF_MISMATCH")
    if payload.get("limits") != RUN_LIMITS:
        raise GateError("APPROVAL_RESOURCE_LIMITS_MISMATCH")
    if (not hasattr(os, "getuid") or payload.get("execution_uid") != os.getuid()
            or payload.get("execution_gid") != os.getgid() or os.getuid() == 0):
        raise GateError("APPROVAL_EXECUTION_IDENTITY_MISMATCH_OR_ROOT")
    if payload.get("output_relative") != f"runs/{run_id}":
        raise GateError("APPROVAL_OUTPUT_PATH_MISMATCH")
    if payload.get("claim_root") != str(claim_root.absolute()):
        raise GateError("APPROVAL_CLAIM_ROOT_MISMATCH")

    lock_bytes = _read_regular(LOCK_PATH)
    lock_hash = _readiness_lock(lock_bytes)
    if payload.get("lock_sha256") != lock_hash:
        raise GateError("APPROVAL_LOCK_HASH_MISMATCH")
    source_hashes: dict[str, str] = {}
    for relative in SOURCE_PATHS:
        path = WORKSPACE / Path(relative)
        data = _read_regular(path)
        source_hashes[relative] = sha256_bytes(data)
    if payload.get("source_hashes") != source_hashes:
        raise GateError("APPROVAL_SOURCE_HASH_MISMATCH")

    _no_symlink(FIXTURE_ROOT)
    _no_symlink(RUNS_ROOT)
    manifest_path = FIXTURE_ROOT / "manifest.json"
    rows_path = FIXTURE_ROOT / "rows.json"
    fixture_hashes = {"manifest.json": sha256_bytes(_read_regular(manifest_path)),
                      "rows.json": sha256_bytes(_read_regular(rows_path))}
    if payload.get("fixture_hashes") != fixture_hashes:
        raise GateError("APPROVAL_FIXTURE_HASH_MISMATCH")
    _validate_synthetic_fixture(manifest_path, rows_path)
    if not RUNS_ROOT.is_dir():
        raise GateError("RUNS_ROOT_MUST_BE_PRECREATED")
    cid_root = RUNS_ROOT / "container_ids"
    if not cid_root.is_dir() or cid_root.is_symlink():
        raise GateError("CIDFILE_ROOT_MUST_BE_PRECREATED")
    if _under(claim_root, WORKSPACE):
        raise GateError("CLAIM_ROOT_MUST_BE_OUTSIDE_WORKSPACE")
    image_id = _docker_image_id(image_ref, runner=runner)
    if payload.get("image_id") != image_id:
        raise GateError("APPROVAL_IMAGE_ID_MISMATCH")
    output_dir = RUNS_ROOT / run_id
    if payload.get("command_sha256") != _approval_command_sha256(
            image_ref, image_id, run_id, fixture_hashes, os.getuid(), os.getgid()):
        raise GateError("APPROVAL_COMMAND_HASH_MISMATCH")
    _verify_signature(payload_bytes, signature, public_key_path,
                      _trusted_fingerprint(), runner=runner)

    if output_dir.exists() or output_dir.is_symlink():
        raise GateError("OUTPUT_RUN_ID_ALREADY_EXISTS")
    cidfile = cid_root / f"{run_id}.cid"
    if cidfile.exists() or cidfile.is_symlink():
        raise GateError("CIDFILE_RUN_ID_ALREADY_EXISTS")
    _claim_once(claim_root, run_id, sha256_bytes(payload_bytes))
    try:
        output_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
    except FileExistsError as exc:
        raise GateError("OUTPUT_RUN_ID_ALREADY_EXISTS_APPROVAL_CONSUMED") from exc
    except OSError as exc:
        raise GateError("OUTPUT_ROOT_NOT_WRITABLE_APPROVAL_CONSUMED") from exc
    argv = build_docker_argv(image_ref, output_dir, run_id,
                             cidfile, os.getuid(), os.getgid(), fixture_hashes)
    started = time.monotonic()
    stdout_path = output_dir / "launcher.stdout.log"
    stderr_path = output_dir / "launcher.stderr.log"
    exit_code = 127
    timed_out = False
    docker_run_invoked = False
    output_limit_exceeded = False
    cleanup_status = "not_needed"
    try:
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True, bufsize=0)
        docker_run_invoked = True
    except OSError as exc:
        for path in (stdout_path, stderr_path):
            _write_exclusive(path, f"DOCKER_RUNNER_UNAVAILABLE:{type(exc).__name__}\n".encode("utf-8"))
        process = None
    if process is not None:
        exit_code, output_limit_exceeded, timed_out, cleanup_status = _stream_docker_process(
            process, cidfile, stdout_path, stderr_path, runner=runner,
            timeout=RUN_LIMITS["timeout_seconds"], byte_limit=RUN_LIMITS["stdout_stderr_bytes"])
    elapsed = round(time.monotonic() - started, 6)
    # Stream logs to disk to avoid buffering unbounded child output in memory.
    receipt = {
        "schema": "lumo-c6-f3-docker-launch-receipt-v1", "run_id": run_id,
        "approval_payload_sha256": sha256_bytes(payload_bytes),
        "image_ref": image_ref, "image_id": image_id,
        "container_id": _read_cidfile(cidfile),
        "fixture_hashes": fixture_hashes, "source_hashes": source_hashes,
        "lock_sha256": lock_hash, "exit_code": exit_code, "timed_out": timed_out,
        "elapsed_seconds": elapsed, "qlib_effect": "not_confirmed",
        "docker_run_invoked": docker_run_invoked,
        "container_started": "unknown_without_engine_events" if docker_run_invoked else False,
        "output_limit_exceeded": output_limit_exceeded,
        "cleanup_status": cleanup_status,
        "trading_artifacts_allowed": False,
    }
    if exit_code == 0 and not output_limit_exceeded and not timed_out:
        try:
            _materialize_container_result(stdout_path, output_dir)
            container_result = _verify_container_result(output_dir, run_id, fixture_hashes,
                                                        lock_bytes, manifest_path, rows_path)
            receipt["container_result"] = container_result
            receipt["container_result_verified"] = True
        except (OSError, ValueError, GateError, KeyError, TypeError) as exc:
            receipt["container_result_verified"] = False
            receipt["container_result_error"] = str(exc)[:240]
            receipt["exit_code"] = 65
    else:
        receipt["container_result_verified"] = False
    _write_exclusive(output_dir / "launcher_receipt.json", canonical_json(receipt) + b"\n")
    return receipt


def _read_cidfile(path: Path) -> str | None:
    try:
        value = _read_regular(path).decode("ascii").strip()
    except (OSError, UnicodeError, GateError):
        return None
    return value if re.fullmatch(r"[0-9a-f]{64}", value) else None


def _stream_docker_process(process: subprocess.Popen, cidfile: Path, stdout_path: Path,
                           stderr_path: Path, *, runner=subprocess.run,
                           timeout: int, byte_limit: int) -> tuple[int, bool, bool, str]:
    """Drain both pipes without unbounded RAM or log growth; kill on cap/timeout."""
    if process.stdout is None or process.stderr is None:
        raise GateError("DOCKER_STREAM_PIPES_UNAVAILABLE")
    selector = selectors.DefaultSelector()
    streams = {process.stdout: stdout_path, process.stderr: stderr_path}
    output_bytes = {process.stdout: 0, process.stderr: 0}
    opened: dict[Any, Any] = {}
    exceeded = False
    timed_out = False
    cleanup_status = "not_needed"
    started = time.monotonic()
    try:
        for pipe, path in streams.items():
            file_obj = open(path, "xb", buffering=0)
            os.chmod(path, 0o600)
            opened[pipe] = file_obj
            os.set_blocking(pipe.fileno(), False)
            selector.register(pipe, selectors.EVENT_READ)
        while selector.get_map():
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                timed_out = True
                cleanup_status = _terminate_docker(process, cidfile, runner=runner)
                break
            events = selector.select(min(0.25, remaining))
            if not events and process.poll() is not None:
                # Pipes can still contain buffered tail data; continue draining.
                continue
            for key, _ in events:
                pipe = key.fileobj
                try:
                    chunk = os.read(pipe.fileno(), 65536)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(pipe)
                    continue
                aggregate_used = sum(output_bytes.values())
                allowed = max(0, byte_limit - aggregate_used)
                if len(chunk) > allowed:
                    if allowed:
                        opened[pipe].write(chunk[:allowed])
                    output_bytes[pipe] += min(len(chunk), allowed)
                    exceeded = True
                    cleanup_status = _terminate_docker(process, cidfile, runner=runner)
                    break
                opened[pipe].write(chunk)
                output_bytes[pipe] += len(chunk)
            if exceeded:
                break
        if timed_out or exceeded:
            # Drain any remaining bytes only up to the per-stream cap, then close.
            for pipe in streams:
                try:
                    selector.unregister(pipe)
                except Exception:
                    pass
        try:
            exit_code = process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
            process.kill()
            exit_code = process.wait()
            cleanup_status = "client_killed_container_state_unknown"
        for file_obj in opened.values():
            file_obj.flush()
            os.fsync(file_obj.fileno())
        if timed_out:
            exit_code = 124
        elif exceeded:
            exit_code = 125
        return exit_code, exceeded, timed_out, cleanup_status
    except BaseException:
        _terminate_docker(process, cidfile, runner=runner)
        raise
    finally:
        selector.close()
        for file_obj in opened.values():
            file_obj.close()
        for pipe in streams:
            try:
                pipe.close()
            except OSError:
                pass


def _terminate_docker(process: subprocess.Popen, cidfile: Path, *, runner=subprocess.run) -> str:
    """Kill the container by verified cid and process group; report verification."""
    cid = _read_cidfile(cidfile)
    docker_kill_ok = False
    run_id = cidfile.stem
    label = f"lumo.c6.run_id={run_id}"
    container_ids: list[str] = [cid] if cid else []
    try:
        listed = runner(["docker", "ps", "-aq", "--filter", f"label={label}"],
                        check=False, capture_output=True, text=True, timeout=10)
        if listed.returncode == 0:
            container_ids.extend(value for value in listed.stdout.splitlines()
                                 if re.fullmatch(r"[0-9a-f]{64}", value.strip()))
    except (OSError, subprocess.TimeoutExpired):
        pass
    container_ids = sorted(set(container_ids))
    for container_id in container_ids:
        try:
            killed = runner(["docker", "kill", container_id], check=False,
                            capture_output=True, text=True, timeout=10)
            docker_kill_ok = docker_kill_ok or killed.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
        process.kill()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            return "cleanup_unverified_client_process_alive"
    try:
        running = runner(["docker", "ps", "-q", "--filter", f"label={label}",
                          "--filter", "status=running"], check=False,
                         capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return "cleanup_unverified_running_check_failed"
    if not cid and not container_ids:
        return "cleanup_unverified_missing_cid_no_container_seen"
    if running.returncode == 0 and not running.stdout.strip():
        return "container_stopped_verified_by_unique_label"
    if not container_ids and not docker_kill_ok:
        return "cleanup_unverified_missing_cid_and_label_scan"
    return "cleanup_unverified_container_may_be_running"


def _verify_container_result(output_dir: Path, run_id: str, fixture_hashes: Mapping[str, str],
                             lock_bytes: bytes, manifest_path: Path,
                             rows_path: Path) -> dict[str, Any]:
    manifest = json.loads(_read_regular(manifest_path).decode("utf-8"))
    rows = json.loads(_read_regular(rows_path).decode("utf-8"))
    expected_pairs = sorted((row["code"], row["session"]) for row in rows
                            if row["split"] == "forecast")
    predictions_path = output_dir / "synthetic_predictions.json"
    receipt_path = output_dir / "container_receipt.json"
    prediction_bytes = _read_regular_bounded(predictions_path, 10 * 1024 * 1024)
    receipt_bytes = _read_regular_bounded(receipt_path, 1024 * 1024)
    predictions = json.loads(prediction_bytes.decode("utf-8"))
    inner = json.loads(receipt_bytes.decode("utf-8"))
    if not isinstance(predictions, list) or len(predictions) != len(expected_pairs):
        raise GateError("CONTAINER_PREDICTION_DENOMINATOR_MISMATCH")
    actual_pairs: list[tuple[str, str]] = []
    for row in predictions:
        if not isinstance(row, Mapping) or set(row) != {"code", "session", "prediction"}:
            raise GateError("CONTAINER_PREDICTION_SCHEMA_MISMATCH")
        if not isinstance(row["code"], str) or not isinstance(row["session"], str):
            raise GateError("CONTAINER_PREDICTION_KEY_INVALID")
        if isinstance(row["prediction"], bool) or not isinstance(row["prediction"], (int, float)):
            raise GateError("CONTAINER_PREDICTION_VALUE_INVALID")
        if not __import__("math").isfinite(float(row["prediction"])):
            raise GateError("CONTAINER_PREDICTION_VALUE_NONFINITE")
        actual_pairs.append((row["code"], row["session"]))
    if sorted(actual_pairs) != expected_pairs or len(set(actual_pairs)) != len(actual_pairs):
        raise GateError("CONTAINER_PREDICTION_REQUEST_DENOMINATOR_MISMATCH")
    expected_version = _locked_qlib_version(lock_bytes)
    if not isinstance(inner, Mapping) or set(inner) != {
            "schema", "run_id", "fixture_id", "dataset_kind", "qlib_executed",
            "manifest_sha256", "rows_sha256", "qlib_version", "prediction_count",
            "predictions_sha256", "forecast_effect",
            "portfolio_order_execution_artifacts"}:
        raise GateError("CONTAINER_RECEIPT_SCHEMA_MISMATCH")
    if (inner.get("schema") != "lumo-c6-f3-synthetic-qlib-receipt-v1"
            or inner.get("run_id") != run_id
            or inner.get("fixture_id") != manifest.get("fixture_id")
            or inner.get("dataset_kind") != "synthetic"
            or inner.get("manifest_sha256") != fixture_hashes.get("manifest.json")
            or inner.get("rows_sha256") != fixture_hashes.get("rows.json")
            or inner.get("qlib_executed") is not True
            or inner.get("qlib_version") != expected_version
            or inner.get("prediction_count") != len(expected_pairs)
            or inner.get("predictions_sha256") != sha256_bytes(prediction_bytes)
            or inner.get("forecast_effect") != "not_confirmed"
            or inner.get("portfolio_order_execution_artifacts") is not False):
        raise GateError("CONTAINER_RECEIPT_BINDING_MISMATCH")
    return {"container_receipt_sha256": sha256_bytes(receipt_bytes),
            "predictions_sha256": sha256_bytes(prediction_bytes),
            "prediction_count": len(predictions), "fixture_hashes": dict(fixture_hashes),
            "expected_qlib_version": expected_version, "forecast_effect": "not_confirmed"}


def _materialize_container_result(stdout_path: Path, output_dir: Path) -> None:
    """Accept one bounded result envelope from stdout; container has no host write mount."""
    stdout_bytes = _read_regular_bounded(stdout_path, RUN_LIMITS["stdout_stderr_bytes"])
    try:
        lines = stdout_bytes.decode("utf-8").splitlines()
    except UnicodeError as exc:
        raise GateError("CONTAINER_STDOUT_NOT_UTF8") from exc
    marker = "C6_F3_RESULT="
    payloads = [line[len(marker):] for line in lines if line.startswith(marker)]
    if len(payloads) != 1:
        raise GateError("CONTAINER_RESULT_MARKER_COUNT_INVALID")
    try:
        envelope = json.loads(payloads[0])
    except json.JSONDecodeError as exc:
        raise GateError("CONTAINER_RESULT_ENVELOPE_INVALID_JSON") from exc
    if (not isinstance(envelope, Mapping) or set(envelope) != {"predictions", "receipt"}
            or canonical_json(envelope).decode("utf-8") != payloads[0]
            or not isinstance(envelope.get("predictions"), list)
            or not isinstance(envelope.get("receipt"), Mapping)):
        raise GateError("CONTAINER_RESULT_ENVELOPE_SCHEMA_MISMATCH")
    prediction_bytes = canonical_json(envelope["predictions"]) + b"\n"
    receipt_bytes = canonical_json(envelope["receipt"]) + b"\n"
    _write_exclusive(output_dir / "synthetic_predictions.json", prediction_bytes)
    _write_exclusive(output_dir / "container_receipt.json", receipt_bytes)


def _read_regular_bounded(path: Path, limit: int) -> bytes:
    _no_symlink(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise GateError("CONTAINER_OUTPUT_NOT_REGULAR")
    if before.st_size > limit:
        raise GateError("CONTAINER_OUTPUT_FILE_TOO_LARGE")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode)
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)):
            raise GateError("CONTAINER_OUTPUT_CHANGED_DURING_OPEN")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, limit + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise GateError("CONTAINER_OUTPUT_FILE_TOO_LARGE")
            chunks.append(chunk)
        after = os.fstat(fd)
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
                opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns):
            raise GateError("CONTAINER_OUTPUT_CHANGED_DURING_READ")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _validate_synthetic_fixture(manifest_path: Path, rows_path: Path) -> None:
    """Require the dedicated synthetic Qlib smoke schema before any launch."""
    try:
        names = sorted(path.name for path in FIXTURE_ROOT.iterdir())
    except OSError as exc:
        raise GateError("SYNTHETIC_FIXTURE_DIRECTORY_UNREADABLE") from exc
    if names != ["manifest.json", "rows.json"]:
        raise GateError("SYNTHETIC_FIXTURE_DIRECTORY_CONTENT_MISMATCH")
    try:
        manifest = json.loads(_read_regular(manifest_path).decode("utf-8"))
        rows = json.loads(_read_regular(rows_path).decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise GateError("F2_INPUT_JSON_INVALID") from exc
    if not isinstance(rows, list) or not rows:
        raise GateError("F2_ROWS_INVALID")
    if not all(isinstance(row, Mapping) for row in rows):
        raise GateError("SYNTHETIC_ROW_NOT_OBJECT")
    if not isinstance(manifest, Mapping) or manifest.get("schema_version") != "lumo-c6-f3-synthetic-qlib-v1":
        raise GateError("SYNTHETIC_FIXTURE_SCHEMA_MISMATCH")
    if manifest.get("dataset_kind") != "synthetic" or manifest.get("market_data") is not False:
        raise GateError("NON_SYNTHETIC_FIXTURE_REJECTED")
    if manifest.get("rows_sha256") != sha256_bytes(_read_regular(rows_path)):
        raise GateError("SYNTHETIC_ROWS_HASH_MISMATCH")
    feature_ids = manifest.get("feature_ids")
    if not isinstance(feature_ids, list) or not feature_ids or not all(isinstance(x, str) for x in feature_ids):
        raise GateError("F2_FEATURE_SCHEMA_INVALID")
    missing = [index for index, row in enumerate(rows)
               if not isinstance(row, Mapping) or not isinstance(row.get("features"), Mapping)
               or set(row["features"]) != set(feature_ids)
               or any(isinstance(row["features"].get(name), bool)
                      or not isinstance(row["features"].get(name), (int, float))
                      for name in feature_ids)]
    if missing:
        raise GateError(f"SYNTHETIC_FEATURE_VALUES_MISSING_OR_INVALID:{len(missing)}")
    expected = {split: sum(1 for row in rows if isinstance(row, Mapping) and row.get("split") == split)
                for split in ("train", "validation", "forecast")}
    if manifest.get("expected_denominator") != expected or not all(expected.values()):
        raise GateError("SYNTHETIC_DENOMINATOR_MISMATCH")
    if any(row.get("split") == "forecast" and row.get("label") is not None for row in rows):
        raise GateError("SYNTHETIC_FORECAST_LABEL_PRESENT")
    if any(row.get("split") not in expected for row in rows if isinstance(row, Mapping)):
        raise GateError("SYNTHETIC_SPLIT_INVALID")
    try:
        from . import c6_f3_container_entrypoint
    except ImportError:  # pragma: no cover - direct-script fallback
        import c6_f3_container_entrypoint  # type: ignore[no-redef]
    try:
        c6_f3_container_entrypoint._load_inputs(manifest_path, rows_path)
    except (ValueError, OSError) as exc:
        raise GateError(f"SYNTHETIC_FIXTURE_REJECTED:{exc}") from exc


def _write_exclusive(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        offset = 0
        while offset < len(data):
            offset += os.write(fd, data[offset:])
        os.fsync(fd)
    finally:
        os.close(fd)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval-payload", type=Path, required=True)
    parser.add_argument("--approval-signature", type=Path, required=True)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--image-ref", required=True)
    parser.add_argument("--claim-root", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = execute_approved_run(
            approval_payload_path=args.approval_payload,
            approval_signature_path=args.approval_signature,
            public_key_path=args.public_key,
            image_ref=args.image_ref,
            claim_root=args.claim_root,
        )
    except GateError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0 if result["exit_code"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
