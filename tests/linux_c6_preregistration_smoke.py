"""Linux container integration check; root prepares tmpfs, CLI runs as uid 65534.

Uses ephemeral synthetic signing material only. Never installs a host policy.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def run():
    if not sys.platform.startswith("linux") or os.geteuid() != 0:
        raise RuntimeError("requires disposable Linux container setup as root")
    root = Path("/tmp/c6-prereg-smoke")
    root.mkdir(mode=0o755)
    policy_dir = Path("/etc/lumo/c6")
    policy_dir.mkdir(parents=True, mode=0o755)
    os.chmod(policy_dir.parent, 0o755)
    archive = root / "archive"
    archive.mkdir(mode=0o755)
    output_dir = root / "outputs"
    output_dir.mkdir(mode=0o755)
    os.chown(output_dir, 65534, 65534)
    private, public = root / "private.pem", root / "public.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private)], check=True)
    os.chmod(private, 0o600)
    subprocess.run(["openssl", "pkey", "-in", str(private), "-pubout", "-out", str(public)], check=True)
    os.chmod(public, 0o644)
    manifest, signature = root / "schedule.json", root / "schedule.sig"
    payload = {
        "schema_version": "lumo-c6-f5-requested-slots-preregistered-v1",
        "preregistration_id": "synthetic-linux-policy-smoke",
        "preregistered_at": "2026-01-01T00:00:00Z",
        "requested_slots": [{"model_id": "fixture", "model_version": "v1",
                             "code": "600000.SH", "anchor_date": "2026-01-02"}],
    }
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    manifest.write_bytes(canonical(payload))
    subprocess.run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(private),
                    "-in", str(manifest), "-out", str(signature)], check=True)
    os.chmod(manifest, 0o644)
    os.chmod(signature, 0o644)
    policy_path = policy_dir / "preregistration-trust-policy.json"
    policy = {
        "schema_version": "lumo-c6-preregistration-trust-policy-v1",
        "policy_id": "synthetic-container-policy",
        "approved_signers": [{"key_sha256": hashlib.sha256(public.read_bytes()).hexdigest(),
                              "purpose": "f4_preregistration", "valid_from": "2025-01-01T00:00:00Z",
                              "valid_until": None}],
    }
    policy_path.write_bytes(canonical(policy))
    os.chmod(policy_path, 0o644)

    def demote():
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)

    outcomes = []
    def check(name, expected_error=None):
        output = output_dir / (name + ".json")
        command = [sys.executable, "/source/scripts/research_c6_f5_archive_eval.py",
                   "--archive-root", str(archive), "--output", str(output),
                   "--requested-slots", str(manifest), "--requested-slots-signature", str(signature),
                   "--requested-slots-public-key", str(public)]
        proc = subprocess.run(command, capture_output=True, text=True, timeout=20,
                              preexec_fn=demote, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        if expected_error:
            assert proc.returncode != 0 and expected_error in proc.stderr, (name, proc.stderr)
            assert not output.exists(), name
        else:
            assert proc.returncode == 0, proc.stderr
            result = json.loads(output.read_text())
            assert result["missing_forecast_count"] == 1
            assert result["effect_status"] == "not_confirmed"
            assert result["acceptance_status"] == "not_accepted"
            evidence = result["preregistration_evidence"]
            assert evidence["trusted_signer_policy_verified"] is True
            assert evidence["trusted_timestamp_verified"] is False
        outcomes.append({"case": name, "status": "passed", "cli_uid": 65534})

    check("protected_policy_valid_signature")
    os.chmod(policy_path, 0o666)
    check("writable_policy", "trusted_policy_not_system_protected")
    os.chmod(policy_path, 0o644)
    os.chmod(policy_dir, 0o777)
    check("writable_parent", "trusted_policy_path_not_system_protected")
    os.chmod(policy_dir, 0o755)
    original = signature.read_bytes()
    signature.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    check("tampered_signature", "preregistration_signature_invalid")
    signature.write_bytes(original)
    policy["approved_signers"][0]["key_sha256"] = "a" * 64
    policy_path.write_bytes(canonical(policy))
    check("unapproved_signer", "trusted_policy_signer_not_authorized_at_preregistration")
    print(json.dumps({"schema_version": "c6-linux-prereg-smoke-v1", "cases": outcomes,
                      "passed": len(outcomes), "data_kind": "synthetic",
                      "effect_status": "not_confirmed"}, sort_keys=True))


if __name__ == "__main__":
    run()
