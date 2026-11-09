"""Verify signed, canonical F4 requested-slot preregistration manifests.

The CLI trusts only a root-owned, non-group/world-writable system policy at
``/etc/lumo/c6/preregistration-trust-policy.json``. The schedule caller cannot
choose the trust pin on the command line. This local policy check is distinct
from market-data provenance, PIT membership, or forecast-effect acceptance.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from typing import Any


SCHEMA_VERSION = "lumo-c6-f5-requested-slots-preregistered-v1"
TRUST_POLICY_SCHEMA_VERSION = "lumo-c6-preregistration-trust-policy-v1"
TRUST_POLICY_PATH = Path("/etc/lumo/c6/preregistration-trust-policy.json")
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_PUBLIC_KEY_BYTES = 4096
MAX_TRUST_POLICY_BYTES = 64 * 1024
SIGNATURE_BYTES = 64
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class PreregistrationError(ValueError):
    """Stable failure for an untrustworthy requested-slot preregistration."""


@dataclass(frozen=True)
class VerifiedSlotSchedule:
    requested_slots: list[dict[str, Any]]
    preregistered_at: datetime
    preregistration_id: str
    manifest_sha256: str
    public_key_sha256: str
    signature_sha256: str
    trust_policy_id: str
    trust_policy_sha256: str


@dataclass(frozen=True)
class TrustedSigner:
    key_sha256: str
    purpose: str
    valid_from: datetime
    valid_until: datetime | None


@dataclass(frozen=True)
class TrustedSignerPolicy:
    policy_id: str
    policy_sha256: str
    signers: tuple[TrustedSigner, ...]

    def authorizes(self, key_sha256: str, purpose: str, at: datetime) -> bool:
        instant = at.astimezone(timezone.utc)
        return any(
            signer.key_sha256 == key_sha256
            and signer.purpose == purpose
            and signer.valid_from <= instant
            and (signer.valid_until is None or instant <= signer.valid_until)
            for signer in self.signers
        )


def _read_regular_file(path: Path, *, max_bytes: int, exact_bytes: int | None = None) -> bytes:
    path = Path(path)
    try:
        info = path.lstat()
    except OSError as exc:
        raise PreregistrationError("preregistration_file_unavailable") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes or path.is_symlink():
        raise PreregistrationError("preregistration_file_invalid")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise PreregistrationError("preregistration_file_unavailable") from exc
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode)
                or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
                or opened.st_size > max_bytes):
            raise PreregistrationError("preregistration_file_changed")
        chunks: list[bytes] = []
        total = 0
        with os.fdopen(fd, "rb", closefd=False) as stream:
            while True:
                block = stream.read(min(65536, max_bytes + 1 - total))
                if not block:
                    break
                chunks.append(block)
                total += len(block)
                if total > max_bytes:
                    raise PreregistrationError("preregistration_file_too_large")
        after = os.fstat(fd)
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise PreregistrationError("preregistration_file_changed")
        result = b"".join(chunks)
        if exact_bytes is not None and len(result) != exact_bytes:
            raise PreregistrationError("preregistration_signature_size_invalid")
        return result
    finally:
        os.close(fd)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PreregistrationError("preregistration_duplicate_json_key")
        result[key] = value
    return result


def _verify_ed25519(payload: bytes, signature: bytes, public_key: bytes) -> None:
    try:
        with tempfile.TemporaryDirectory(prefix="lumo-c6-f4-prereg-") as temp:
            root = Path(temp)
            paths = ((root / "schedule.json", payload),
                     (root / "schedule.sig", signature),
                     (root / "signer.pem", public_key))
            for path, data in paths:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            result = subprocess.run(
                ["openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-inkey",
                 str(root / "signer.pem"), "-in", str(root / "schedule.json"),
                 "-sigfile", str(root / "schedule.sig")],
                check=False, capture_output=True, timeout=5,
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PreregistrationError("preregistration_verifier_unavailable") from exc
    if result.returncode != 0:
        raise PreregistrationError("preregistration_signature_invalid")


def _parse_utc(value: Any) -> datetime:
    if not isinstance(value, str):
        raise PreregistrationError("preregistered_at_invalid")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PreregistrationError("preregistered_at_invalid") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise PreregistrationError("preregistered_at_timezone_required")
    return result.astimezone(timezone.utc)


def _parse_trust_policy(raw: bytes) -> TrustedSignerPolicy:
    try:
        payload = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=lambda _: (_ for _ in ()).throw(
                PreregistrationError("trusted_policy_nonfinite_json")),
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PreregistrationError("trusted_policy_json_invalid") from exc
    if (not isinstance(payload, dict)
            or set(payload) != {"schema_version", "policy_id", "approved_signers"}
            or payload.get("schema_version") != TRUST_POLICY_SCHEMA_VERSION
            or not isinstance(payload.get("policy_id"), str)
            or not payload["policy_id"].strip()
            or not isinstance(payload.get("approved_signers"), list)
            or not payload["approved_signers"]):
        raise PreregistrationError("trusted_policy_schema_invalid")
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
    if raw not in (canonical, canonical + b"\n"):
        raise PreregistrationError("trusted_policy_not_canonical")
    signers: list[TrustedSigner] = []
    seen: set[tuple[str, str]] = set()
    for row in payload["approved_signers"]:
        if (not isinstance(row, dict)
                or set(row) != {"key_sha256", "purpose", "valid_from", "valid_until"}
                or not isinstance(row.get("key_sha256"), str)
                or not _SHA256_RE.fullmatch(row["key_sha256"])
                or row.get("purpose") != "f4_preregistration"):
            raise PreregistrationError("trusted_policy_signer_invalid")
        key = (row["key_sha256"], row["purpose"])
        if key in seen:
            raise PreregistrationError("trusted_policy_signer_duplicate")
        seen.add(key)
        valid_from = _parse_utc(row.get("valid_from"))
        valid_until_value = row.get("valid_until")
        valid_until = None if valid_until_value is None else _parse_utc(valid_until_value)
        if valid_until is not None and valid_until < valid_from:
            raise PreregistrationError("trusted_policy_validity_interval_invalid")
        signers.append(TrustedSigner(row["key_sha256"], row["purpose"],
                                     valid_from, valid_until))
    return TrustedSignerPolicy(
        policy_id=payload["policy_id"],
        policy_sha256=hashlib.sha256(raw).hexdigest(),
        signers=tuple(signers),
    )


def load_system_trust_policy(path: Path = TRUST_POLICY_PATH) -> TrustedSignerPolicy:
    """Load the Linux system policy only when its path chain is root-controlled."""
    if not sys.platform.startswith("linux") or not Path(path).is_absolute():
        raise PreregistrationError("trusted_policy_protection_unverifiable")
    path = Path(path)
    parts = [path.anchor, *path.parts[1:]]
    current = Path(path.anchor)
    for component in parts[1:-1]:
        current = current / component
        try:
            info = current.lstat()
        except OSError as exc:
            raise PreregistrationError("trusted_policy_unavailable") from exc
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or info.st_uid != 0 or info.st_mode & 0o022):
            raise PreregistrationError("trusted_policy_path_not_system_protected")
    try:
        info = path.lstat()
    except OSError as exc:
        raise PreregistrationError("trusted_policy_unavailable") from exc
    if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0 or info.st_mode & 0o022
            or info.st_size > MAX_TRUST_POLICY_BYTES):
        raise PreregistrationError("trusted_policy_not_system_protected")
    raw = _read_regular_file(path, max_bytes=MAX_TRUST_POLICY_BYTES)
    return _parse_trust_policy(raw)


def verify_signed_slot_schedule(
    manifest_path: Path,
    signature_path: Path,
    public_key_path: Path,
    *,
    trust_policy_path: Path = TRUST_POLICY_PATH,
    now: datetime | None = None,
) -> VerifiedSlotSchedule:
    """Verify a schedule against the protected local signer policy."""
    manifest = _read_regular_file(Path(manifest_path), max_bytes=MAX_MANIFEST_BYTES)
    signature = _read_regular_file(Path(signature_path), max_bytes=SIGNATURE_BYTES,
                                   exact_bytes=SIGNATURE_BYTES)
    public_key = _read_regular_file(Path(public_key_path), max_bytes=MAX_PUBLIC_KEY_BYTES)
    public_key_sha256 = hashlib.sha256(public_key).hexdigest()
    trust_policy = load_system_trust_policy(trust_policy_path)
    try:
        payload = json.loads(
            manifest.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=lambda _: (_ for _ in ()).throw(
                PreregistrationError("preregistration_nonfinite_json")),
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PreregistrationError("preregistration_json_invalid") from exc
    if (not isinstance(payload, dict)
            or set(payload) != {"schema_version", "preregistration_id", "preregistered_at",
                                "requested_slots"}
            or payload.get("schema_version") != SCHEMA_VERSION
            or not isinstance(payload.get("preregistration_id"), str)
            or not payload["preregistration_id"].strip()
            or not isinstance(payload.get("requested_slots"), list)
            or not payload["requested_slots"]):
        raise PreregistrationError("preregistration_schema_invalid")
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
    if manifest not in (canonical, canonical + b"\n"):
        raise PreregistrationError("preregistration_not_canonical")
    preregistered_at = _parse_utc(payload.get("preregistered_at"))
    current = now or datetime.now(timezone.utc)
    if (current.tzinfo is None or current.utcoffset() is None
            or preregistered_at > current.astimezone(timezone.utc)):
        raise PreregistrationError("preregistration_time_is_future_or_clock_invalid")
    if not trust_policy.authorizes(public_key_sha256, "f4_preregistration", preregistered_at):
        raise PreregistrationError("trusted_policy_signer_not_authorized_at_preregistration")
    _verify_ed25519(manifest, signature, public_key)
    return VerifiedSlotSchedule(
        requested_slots=payload["requested_slots"],
        preregistered_at=preregistered_at,
        preregistration_id=payload["preregistration_id"],
        manifest_sha256=hashlib.sha256(manifest).hexdigest(),
        public_key_sha256=public_key_sha256,
        signature_sha256=hashlib.sha256(signature).hexdigest(),
        trust_policy_id=trust_policy.policy_id,
        trust_policy_sha256=trust_policy.policy_sha256,
    )


def verify_schedule_precedes_forecasts(
    preregistered_at: datetime, generated_at_values: list[str],
) -> str:
    """Return temporal status; require every observed forecast after preregistration."""
    if preregistered_at.tzinfo is None or preregistered_at.utcoffset() is None:
        raise PreregistrationError("preregistered_at_timezone_required")
    if not generated_at_values:
        return "signed_schedule_waiting_for_first_forecast"
    for value in generated_at_values:
        generated_at = _parse_utc(value)
        if generated_at <= preregistered_at.astimezone(timezone.utc):
            raise PreregistrationError("forecast_not_after_preregistration")
    return "all_observed_forecasts_after_preregistration"
