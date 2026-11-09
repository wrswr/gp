"""Resolve signed, administrator-pinned evidence for formal C6 forecasts.

The resolver is intentionally dormant until an administrator provisions an
out-of-tree signer pin, signed source-evidence bundle and signature. It never
accepts provenance from an HTTP payload and fails closed on unsupported hosts,
missing files, weak permissions, bad signatures, expired evidence or scope
mismatches. A successful resolution establishes input-readiness evidence only;
it does not establish forecast accuracy.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import Any, Mapping


SCHEMA = "lumo-c6-daily-source-evidence-v1"
SIGNER_PIN = Path("/etc/lumo-c6/daily-evidence/approved-signer.sha256")
BUNDLE_PATH = Path("/etc/lumo-c6/daily-evidence/source-bundle.json")
SIGNATURE_PATH = Path("/etc/lumo-c6/daily-evidence/source-bundle.sig")
PUBLIC_KEY_PATH = Path("/etc/lumo-c6/daily-evidence/approved-signer.pem")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class EvidenceBundleError(ValueError):
    """Stable, non-sensitive error for unusable administrator evidence."""


def _parse_instant(value: Any) -> datetime:
    if not isinstance(value, str):
        raise EvidenceBundleError("evidence_timestamp_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EvidenceBundleError("evidence_timestamp_invalid") from exc
    if parsed.tzinfo is None:
        raise EvidenceBundleError("evidence_timestamp_timezone_required")
    return parsed.astimezone(timezone.utc)


def _read_pinned_file(path: Path, *, expected_uid: int = 0,
                      readable_mode: int = 0o444, writable_mode: int = 0o022,
                      max_bytes: int = 1_000_000) -> bytes:
    """Read a regular, non-symlink root-owned file under a protected tree.

    Parent directories may be writable by their trusted owner (normally root),
    as standard system directories such as ``/etc`` are mode 0755. They must
    not be group- or world-writable, which would let an untrusted principal
    replace a pinned file or redirect path traversal. The evidence files
    themselves remain exact-mode 0444 and root-owned.
    """
    if not sys.platform.startswith("linux"):
        raise EvidenceBundleError("trusted_evidence_requires_linux_posix")
    absolute = path.absolute()
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            info = current.lstat()
        except OSError as exc:
            raise EvidenceBundleError("trusted_evidence_file_missing") from exc
        if stat.S_ISLNK(info.st_mode):
            raise EvidenceBundleError("trusted_evidence_symlink_forbidden")
        if current != absolute and (info.st_uid != expected_uid or
                                    stat.S_IMODE(info.st_mode) & writable_mode):
            raise EvidenceBundleError("trusted_evidence_parent_permissions_invalid")
    info = absolute.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid or
            stat.S_IMODE(info.st_mode) != readable_mode or info.st_size > max_bytes):
        raise EvidenceBundleError("trusted_evidence_file_permissions_invalid")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(absolute, flags)
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != expected_uid or
                (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)):
            raise EvidenceBundleError("trusted_evidence_file_changed")
        if opened.st_size > max_bytes:
            raise EvidenceBundleError("trusted_evidence_file_too_large")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise EvidenceBundleError("trusted_evidence_file_too_large")
        after = os.fstat(fd)
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise EvidenceBundleError("trusted_evidence_file_changed")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _verify_ed25519(payload: bytes, signature: bytes, public_key: bytes) -> None:
    """Verify an Ed25519 signature with argv-only OpenSSL invocation."""
    import tempfile

    try:
        with tempfile.TemporaryDirectory(prefix="lumo-c6-evidence-") as temp:
            root = Path(temp)
            files = ((root / "payload.json", payload), (root / "bundle.sig", signature),
                     (root / "signer.pem", public_key))
            for path, data in files:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            result = subprocess.run(
                ["openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-inkey",
                 str(root / "signer.pem"), "-in", str(root / "payload.json"),
                 "-sigfile", str(root / "bundle.sig")],
                check=False, capture_output=True, timeout=5,
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EvidenceBundleError("trusted_evidence_signature_verifier_unavailable") from exc
    if result.returncode != 0:
        raise EvidenceBundleError("trusted_evidence_signature_invalid")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise EvidenceBundleError("trusted_evidence_duplicate_json_key")
        result[key] = value
    return result


def _validate_bundle(raw: bytes, *, signature: bytes, public_key: bytes,
                     pinned_fingerprint: str, now: datetime) -> dict[str, Any]:
    fingerprint = hashlib.sha256(public_key).hexdigest()
    pin = pinned_fingerprint.strip().lower()
    if not SHA_RE.fullmatch(pin) or pin != fingerprint:
        raise EvidenceBundleError("trusted_evidence_signer_pin_mismatch")
    try:
        bundle = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                            parse_constant=lambda _: (_ for _ in ()).throw(
                                EvidenceBundleError("trusted_evidence_nonfinite_json")))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceBundleError("trusted_evidence_bundle_invalid_json") from exc
    if not isinstance(bundle, dict):
        raise EvidenceBundleError("trusted_evidence_bundle_invalid_shape")
    canonical = json.dumps(bundle, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
    if canonical != raw:
        raise EvidenceBundleError("trusted_evidence_bundle_not_canonical")
    _verify_ed25519(raw, signature, public_key)
    if bundle.get("schema_version") != SCHEMA:
        raise EvidenceBundleError("trusted_evidence_schema_unsupported")
    issued = _parse_instant(bundle.get("issued_at"))
    expires = _parse_instant(bundle.get("expires_at"))
    current = now.astimezone(timezone.utc)
    if issued > current or expires <= current or expires <= issued:
        raise EvidenceBundleError("trusted_evidence_bundle_outside_validity")
    return bundle


class SignedDailyEvidenceResolver:
    """Load and apply one root-pinned admin bundle to an authenticated request.

    Path and verifier injection exists for deterministic tests. Production
    construction uses immutable system paths and the OpenSSL verifier above.
    """

    def __init__(self, *, pin_path: Path = SIGNER_PIN, bundle_path: Path = BUNDLE_PATH,
                 signature_path: Path = SIGNATURE_PATH, public_key_path: Path = PUBLIC_KEY_PATH,
                 expected_uid: int = 0, verifier=_verify_ed25519):
        self.pin_path = Path(pin_path)
        self.bundle_path = Path(bundle_path)
        self.signature_path = Path(signature_path)
        self.public_key_path = Path(public_key_path)
        self.expected_uid = expected_uid
        self.verifier = verifier

    def _load(self, now: datetime) -> dict[str, Any]:
        pin = _read_pinned_file(self.pin_path, expected_uid=self.expected_uid,
                                readable_mode=0o444, max_bytes=256).decode("ascii").strip()
        bundle_raw = _read_pinned_file(self.bundle_path, expected_uid=self.expected_uid,
                                       readable_mode=0o444)
        signature = _read_pinned_file(self.signature_path, expected_uid=self.expected_uid,
                                      readable_mode=0o444, max_bytes=256)
        public_key = _read_pinned_file(self.public_key_path, expected_uid=self.expected_uid,
                                       readable_mode=0o444, max_bytes=4096)
        # Keep verification injectable without allowing request data to select it.
        if self.verifier is _verify_ed25519:
            return _validate_bundle(bundle_raw, signature=signature, public_key=public_key,
                                    pinned_fingerprint=pin, now=now)
        fingerprint = hashlib.sha256(public_key).hexdigest()
        if not SHA_RE.fullmatch(pin.lower()) or fingerprint != pin.lower():
            raise EvidenceBundleError("trusted_evidence_signer_pin_mismatch")
        try:
            bundle = json.loads(
                bundle_raw.decode("utf-8"), object_pairs_hook=_unique_object,
                parse_constant=lambda _: (_ for _ in ()).throw(
                    EvidenceBundleError("trusted_evidence_nonfinite_json")),
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EvidenceBundleError("trusted_evidence_bundle_invalid_json") from exc
        if not isinstance(bundle, dict):
            raise EvidenceBundleError("trusted_evidence_bundle_invalid_shape")
        canonical = json.dumps(bundle, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False).encode("utf-8")
        if canonical != bundle_raw:
            raise EvidenceBundleError("trusted_evidence_bundle_not_canonical")
        self.verifier(bundle_raw, signature, public_key)
        if bundle.get("schema_version") != SCHEMA:
            raise EvidenceBundleError("trusted_evidence_schema_unsupported")
        issued = _parse_instant(bundle.get("issued_at"))
        expires = _parse_instant(bundle.get("expires_at"))
        current = now.astimezone(timezone.utc)
        if issued > current or expires <= current or expires <= issued:
            raise EvidenceBundleError("trusted_evidence_bundle_outside_validity")
        return bundle

    def __call__(self, *, code: str, start: str, end: str,
                 user_id: str) -> Mapping[str, Any] | None:
        """Return server evidence only when the signed bundle covers the request."""
        try:
            return self.resolve(code=code, start=start, end=end, user_id=user_id)
        except (EvidenceBundleError, OSError, ValueError, TypeError):
            return None

    def resolve(self, *, code: str, start: str, end: str, user_id: str,
                now: datetime | None = None) -> dict[str, Any]:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise EvidenceBundleError("resolver_clock_timezone_required")
        try:
            code = str(code).strip()
            start_day = date.fromisoformat(start).isoformat()
            end_day = date.fromisoformat(end).isoformat()
        except (TypeError, ValueError) as exc:
            raise EvidenceBundleError("request_scope_invalid") from exc
        if not code or start_day > end_day or not user_id:
            raise EvidenceBundleError("request_scope_invalid")
        bundle = self._load(current)
        scope = bundle.get("scope")
        contract = bundle.get("source_contract")
        calendar = bundle.get("calendar")
        hashes = bundle.get("hashes")
        if not all(isinstance(item, Mapping) for item in (scope, contract, calendar, hashes)):
            raise EvidenceBundleError("trusted_evidence_bundle_incomplete")
        allowed_users = scope.get("user_ids")
        allowed_instruments = scope.get("instruments")
        if (not isinstance(allowed_users, list) or not allowed_users or
                not all(isinstance(value, str) and value for value in allowed_users) or
                not isinstance(allowed_instruments, list) or not allowed_instruments or
                not all(isinstance(value, str) and value for value in allowed_instruments)):
            raise EvidenceBundleError("trusted_evidence_scope_invalid")
        if user_id not in allowed_users or ("*" not in allowed_instruments and
                                            code not in allowed_instruments):
            raise EvidenceBundleError("trusted_evidence_request_out_of_scope")
        if (contract.get("dataset") != "ohlcv_daily" or
                contract.get("capability_status") != "available" or
                contract.get("permission_status") != "verified" or
                contract.get("event_time_semantics") != "daily_bar_date" or
                contract.get("receipt_time_semantics") != "system_observed_only" or
                contract.get("adjustment_basis") not in {"raw", "qfq", "hfq"}):
            raise EvidenceBundleError("trusted_source_contract_not_eligible")
        if (not isinstance(contract.get("source_id"), str) or not contract["source_id"] or
                not isinstance(contract.get("contract_version"), str) or
                not contract["contract_version"] or not contract.get("evidence_ref")):
            raise EvidenceBundleError("trusted_source_contract_incomplete")
        contract_checked = _parse_instant(contract.get("checked_at"))
        contract_valid_until = _parse_instant(contract.get("valid_until"))
        if (contract_checked > current.astimezone(timezone.utc) or
                contract_valid_until <= current.astimezone(timezone.utc)):
            raise EvidenceBundleError("trusted_source_contract_outside_validity")
        if not all(SHA_RE.fullmatch(str(hashes.get(name, ""))) for name in
                   ("adjustment_definition_sha256", "source_sha256", "feature_sha256")):
            raise EvidenceBundleError("trusted_evidence_hash_missing")
        sessions = calendar.get("session_dates")
        if not isinstance(sessions, list) or not sessions:
            raise EvidenceBundleError("trusted_calendar_missing")
        try:
            parsed = [date.fromisoformat(item).isoformat() for item in sessions]
        except (TypeError, ValueError) as exc:
            raise EvidenceBundleError("trusted_calendar_invalid") from exc
        if parsed != sorted(set(parsed)) or parsed != sessions:
            raise EvidenceBundleError("trusted_calendar_invalid")
        if not calendar.get("evidence_ref"):
            raise EvidenceBundleError("trusted_calendar_evidence_reference_missing")
        calendar_exchange = str(calendar.get("exchange") or "").strip().upper()
        calendar_source = str(calendar.get("source") or "").strip()
        calendar_version = str(calendar.get("version") or "").strip()
        if not calendar_exchange or not calendar_source or not calendar_version:
            raise EvidenceBundleError("trusted_calendar_identity_missing")
        calendar_as_of = _parse_instant(calendar.get("as_of"))
        if calendar_as_of > current.astimezone(timezone.utc):
            raise EvidenceBundleError("trusted_calendar_as_of_after_resolution")
        try:
            covered_from = date.fromisoformat(str(calendar.get("covered_from"))).isoformat()
            covered_through = date.fromisoformat(str(calendar.get("covered_through"))).isoformat()
        except (TypeError, ValueError) as exc:
            raise EvidenceBundleError("trusted_calendar_coverage_invalid") from exc
        if (covered_from != calendar.get("covered_from")
                or covered_through != calendar.get("covered_through")
                or covered_from > sessions[0] or covered_through < sessions[-1]):
            raise EvidenceBundleError("trusted_calendar_coverage_invalid")
        if start_day < sessions[0] or end_day > sessions[-1]:
            raise EvidenceBundleError("trusted_calendar_does_not_cover_requested_range")
        range_sessions = [day for day in sessions if start_day <= day <= end_day]
        future_sessions = [day for day in sessions if day > end_day][:3]
        if len(future_sessions) != 3 or not range_sessions:
            raise EvidenceBundleError("trusted_calendar_does_not_cover_request_and_targets")
        closes = calendar.get("session_closes_at")
        if not isinstance(closes, Mapping):
            raise EvidenceBundleError("trusted_calendar_closes_missing")
        for day in range_sessions:
            close_at = _parse_instant(closes.get(day))
            if close_at > current.astimezone(timezone.utc):
                raise EvidenceBundleError("requested_session_not_closed")
        feature_times = bundle.get("feature_available_at")
        if not isinstance(feature_times, Mapping) or not feature_times:
            raise EvidenceBundleError("trusted_feature_availability_missing")
        for value in feature_times.values():
            if _parse_instant(value) > current.astimezone(timezone.utc):
                raise EvidenceBundleError("feature_available_after_cutoff")
        max_age = bundle.get("max_input_age_seconds")
        if isinstance(max_age, bool) or not isinstance(max_age, int) or not 0 < max_age <= 7 * 86400:
            raise EvidenceBundleError("trusted_input_freshness_policy_invalid")
        return {
            "identity_context_verified": True,
            "source_contract_version": contract.get("contract_version"),
            # The reader compares this signed contract with its persisted
            # contract row; a valid signature alone must not bless drifted DB metadata.
            "signed_source_contract": dict(contract),
            "decision_cutoff": current.isoformat(),
            "adjustment_definition_sha256": hashes["adjustment_definition_sha256"],
            "source_sha256": hashes["source_sha256"],
            "feature_sha256": hashes["feature_sha256"],
            "source_evidence_signature_verified": True,
            "input_freshness_verified": True,
            "max_input_age_seconds": max_age,
            "session_closed_verified": True,
            "calendar": {
                "verified": True,
                "session_dates": range_sessions,
                "calendar_sha256": hashlib.sha256(json.dumps(
                    range_sessions, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")).hexdigest(),
                "evidence_ref": calendar.get("evidence_ref"),
            },
            "target_calendar": {
                "verified": True,
                "session_dates": sessions,
                "calendar_sha256": hashlib.sha256(json.dumps(
                    sessions, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")).hexdigest(),
                "evidence_ref": calendar.get("evidence_ref"),
                # The P3 forecast service needs the full, signed calendar
                # identity to resolve exchange-session targets. A bare evidence
                # ID is insufficient and must never be promoted into a calendar.
                "calendar_ref": {
                    "exchange": calendar_exchange,
                    "source": calendar_source,
                    "version": calendar_version,
                    "as_of": calendar_as_of.isoformat(),
                    "covered_from": covered_from,
                    "covered_through": covered_through,
                    "open_dates": list(sessions),
                    "complete": True,
                },
            },
            "target_dates": future_sessions,
            "feature_available_at": dict(feature_times),
        }


def configured_daily_evidence_resolver() -> SignedDailyEvidenceResolver | None:
    """Return the Linux resolver only when all administrator files exist.

    Existence is not treated as trust: every request still verifies ownership,
    modes, signer pin, signature, expiry, calendar and request scope. Missing
    configuration preserves the route's explicit 503 fail-closed response.
    """
    if not sys.platform.startswith("linux") or not all(path.is_file() for path in
                                     (SIGNER_PIN, BUNDLE_PATH, SIGNATURE_PATH, PUBLIC_KEY_PATH)):
        return None
    return SignedDailyEvidenceResolver()

