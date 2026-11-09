"""Exercise the real Linux C6 signed-evidence resolver with synthetic evidence.

Run in an isolated Linux container, for example:

docker run --rm --network=none --read-only --cap-drop=ALL \
  --security-opt=no-new-privileges --memory=256m --cpus=1 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m \
  --tmpfs /etc/lumo-c6:rw,noexec,nosuid,nodev,size=1m \
  --mount type=bind,src="$PWD",dst=/src,readonly \
  --workdir /src --entrypoint python \
  python:3.10.22-slim-bookworm@sha256:5be5aaecb962a41567bc8041f1e9e3432cb085b037fe057f9a562630b2e4b370 \
  /src/tests/c6_daily_evidence_linux_smoke.py

The container starts as root only to provision ephemeral root-owned test files;
all resolver calls and OpenSSL signature verification run as uid/gid 65534.
No market data, application database, provider, or production service is used.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def _run(argv: list[str]) -> None:
    subprocess.run(argv, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                   timeout=10)


def _canonical(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _write_protected(path: Path, data: bytes, mode: int = 0o444) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    os.chmod(path.parent, 0o755)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(path, mode)


def _expect_error(call, code: str) -> None:
    from webui.services.c6_daily_evidence_resolver import EvidenceBundleError

    try:
        call()
    except EvidenceBundleError as exc:
        if str(exc) != code:
            raise AssertionError(f"expected {code}, received {exc}") from exc
    else:
        raise AssertionError(f"expected resolver rejection: {code}")


def main() -> int:
    if not sys.platform.startswith("linux"):
        raise SystemExit("This smoke must run inside Linux.")
    if os.geteuid() != 0:
        raise SystemExit("Start the ephemeral container as root for test-file provisioning.")

    project = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(project))
    from webui.services import c6_daily_evidence_resolver as resolver_module

    root = Path("/etc/lumo-c6/daily-evidence")
    root.mkdir(parents=True, exist_ok=True, mode=0o755)
    os.chmod(root, 0o755)
    private_key = Path("/tmp/c6-evidence-test-private.pem")
    public_key_path = Path("/tmp/c6-evidence-test-public.pem")
    payload_path = Path("/tmp/c6-evidence-test-bundle.json")
    signature_path = Path("/tmp/c6-evidence-test-bundle.sig")
    _run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private_key)])
    _run(["openssl", "pkey", "-in", str(private_key), "-pubout", "-out",
          str(public_key_path)])
    public_key = public_key_path.read_bytes()

    sessions = ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]
    bundle = {
        "schema_version": resolver_module.SCHEMA,
        "evidence_id": "synthetic-linux-resolver-smoke",
        "issued_at": "2026-11-03T09:00:00Z",
        "expires_at": "2026-12-03T09:00:00Z",
        "scope": {"user_ids": ["tenant-a"], "instruments": ["600000.SH"]},
        "source_contract": {
            "source_id": "synthetic-test-only",
            "dataset": "ohlcv_daily",
            "contract_version": "synthetic-test-v1",
            "capability_status": "available",
            "permission_status": "verified",
            "event_time_semantics": "daily_bar_date",
            "receipt_time_semantics": "system_observed_only",
            "adjustment_basis": "qfq",
            "evidence_ref": "synthetic://source-contract",
            "checked_at": "2026-11-03T08:00:00Z",
            "valid_until": "2026-12-03T09:00:00Z",
        },
        "calendar": {
            "session_dates": sessions,
            "session_closes_at": {
                day: f"{day}T07:00:00Z" for day in sessions
            },
            "evidence_ref": "synthetic://calendar",
        },
        "hashes": {
            "adjustment_definition_sha256": "a" * 64,
            "source_sha256": "b" * 64,
            "feature_sha256": "c" * 64,
        },
        "feature_available_at": {"daily_ohlcv": "2026-11-02T07:30:00Z"},
        "max_input_age_seconds": 86400,
    }
    payload = _canonical(bundle)
    payload_path.write_bytes(payload)
    _run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(private_key),
          "-in", str(payload_path), "-out", str(signature_path)])
    signature = signature_path.read_bytes()
    pin = (hashlib.sha256(public_key).hexdigest() + "\n").encode("ascii")

    _write_protected(resolver_module.SIGNER_PIN, pin)
    _write_protected(resolver_module.BUNDLE_PATH, payload)
    _write_protected(resolver_module.SIGNATURE_PATH, signature)
    _write_protected(resolver_module.PUBLIC_KEY_PATH, public_key)

    # Create a validly shaped but signature-mismatched alternate bundle.
    tampered_dir = Path("/etc/lumo-c6/tampered")
    tampered_payload = _canonical({**bundle, "evidence_id": "tampered"})
    _write_protected(tampered_dir / "source-bundle.json", tampered_payload)
    weak_dir = Path("/etc/lumo-c6/weak-permissions")
    _write_protected(weak_dir / "approved-signer.sha256", pin, mode=0o440)
    untrusted_dir = Path("/etc/lumo-c6/untrusted-parent")
    _write_protected(untrusted_dir / "approved-signer.sha256", pin)
    os.chmod(untrusted_dir, 0o775)
    for directory in (root, tampered_dir, weak_dir, root.parent):
        os.chmod(directory, 0o555)

    # Production app workers are non-root. Exercise the actual resolver in the
    # same privilege class while protected evidence remains root-owned 0444.
    os.setgid(65534)
    os.setuid(65534)
    if os.geteuid() == 0:
        raise AssertionError("resolver unexpectedly remains root")

    now = datetime(2026, 11, 3, 10, 0, tzinfo=timezone.utc)
    configured = resolver_module.configured_daily_evidence_resolver()
    if configured is None:
        raise AssertionError("configured resolver did not load protected synthetic bundle")
    accepted = configured.resolve(code="600000.SH", start="2026-11-02", end="2026-11-02",
                                  user_id="tenant-a", now=now)
    assert accepted["identity_context_verified"] is True
    assert accepted["source_evidence_signature_verified"] is True
    assert accepted["target_dates"] == sessions[1:]
    assert accepted["source_contract_version"] == "synthetic-test-v1"
    checks_passed = 1

    _expect_error(lambda: configured.resolve(
        code="600000.SH", start="2026-11-02", end="2026-11-02",
        user_id="tenant-b", now=now), "trusted_evidence_request_out_of_scope")
    checks_passed += 1
    _expect_error(lambda: configured.resolve(
        code="600000.SH", start="2026-11-02", end="2026-11-02",
        user_id="tenant-a", now=datetime(2027, 1, 1, tzinfo=timezone.utc)),
        "trusted_evidence_bundle_outside_validity")
    checks_passed += 1

    tampered = resolver_module.SignedDailyEvidenceResolver(
        bundle_path=tampered_dir / "source-bundle.json")
    _expect_error(lambda: tampered.resolve(
        code="600000.SH", start="2026-11-02", end="2026-11-02",
        user_id="tenant-a", now=now), "trusted_evidence_signature_invalid")
    checks_passed += 1
    weak = resolver_module.SignedDailyEvidenceResolver(
        pin_path=weak_dir / "approved-signer.sha256")
    _expect_error(lambda: weak.resolve(
        code="600000.SH", start="2026-11-02", end="2026-11-02",
        user_id="tenant-a", now=now), "trusted_evidence_file_permissions_invalid")
    checks_passed += 1
    untrusted_parent = resolver_module.SignedDailyEvidenceResolver(
        pin_path=untrusted_dir / "approved-signer.sha256")
    _expect_error(lambda: untrusted_parent.resolve(
        code="600000.SH", start="2026-11-02", end="2026-11-02",
        user_id="tenant-a", now=now), "trusted_evidence_parent_permissions_invalid")
    checks_passed += 1

    print(json.dumps({
        "status": "passed",
        "scope": "real Linux file checks + real OpenSSL Ed25519 verification + signed resolver",
        "checks_expected": 6,
        "checks_passed": checks_passed,
        "evidence_kind": "synthetic_only_not_market_provenance",
        "effective_uid": os.geteuid(),
        "valid_bundle": "accepted",
        "out_of_scope_user": "rejected",
        "expired_bundle": "rejected",
        "tampered_bundle": "rejected",
        "weak_file_mode": "rejected",
        "group_writable_parent": "rejected",
        "external_network": "disabled",
        "database_or_service_access": "none",
        "forecast_accuracy_confirmed": False,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
