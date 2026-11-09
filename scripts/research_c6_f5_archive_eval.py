"""Create a read-only exploratory report from a local P3 forecast archive."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_store.daily_forecast_repo import DailyForecastRepository
from research.c6_f5_archive_evaluator import evaluate_archive_repository
from research.c6_f4_preregistered_slots import (
    PreregistrationError,
    _read_regular_file,
    verify_schedule_precedes_forecasts,
    verify_signed_slot_schedule,
)


_SCHEDULE_SCHEMA = "lumo-c6-f5-requested-slots-v1"
_PREREGISTERED_SCHEDULE_SCHEMA = "lumo-c6-f5-requested-slots-preregistered-v1"
_MAX_SCHEDULE_BYTES = 4 * 1024 * 1024


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _load_requested_slots(path: Path):
    raw = _read_regular_file(path, max_bytes=_MAX_SCHEDULE_BYTES)
    payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON")))
    old_schema = (isinstance(payload, dict)
                  and set(payload) == {"schema_version", "requested_slots"}
                  and payload.get("schema_version") == _SCHEDULE_SCHEMA)
    if (isinstance(payload, dict)
            and payload.get("schema_version") == _PREREGISTERED_SCHEDULE_SCHEMA):
        raise ValueError("preregistered schedule requires signature and system-trusted signer key")
    if (not old_schema
            or not isinstance(payload.get("requested_slots"), list)):
        raise ValueError("requested-slot manifest schema invalid")
    return payload["requested_slots"]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-root", required=True, type=Path,
                        help="explicit repository root containing daily-forecast-v1/")
    parser.add_argument("--output", required=True, type=Path,
                        help="new report path; existing files are never overwritten")
    parser.add_argument("--requested-slots", type=Path,
                        help="optional frozen JSON schedule; omitted forecast slots remain in the denominator")
    parser.add_argument("--requested-slots-signature", type=Path,
                        help="Ed25519 signature for a canonical preregistered schedule")
    parser.add_argument("--requested-slots-public-key", type=Path,
                        help="PEM public key used to verify the preregistered schedule")
    args = parser.parse_args()
    root = args.archive_root.resolve()
    output = args.output.resolve()
    if not root.exists() or not root.is_dir():
        parser.error("archive root must be an existing directory")
    if output.exists():
        parser.error("output already exists; choose a fresh evidence path")
    signed_args = (args.requested_slots_signature, args.requested_slots_public_key)
    if any(value is not None for value in signed_args) and not all(
            value is not None for value in signed_args):
        parser.error("signed schedule requires signature and public key authorized by the system policy")
    if all(value is not None for value in signed_args) and args.requested_slots is None:
        parser.error("signed schedule options require --requested-slots")
    requested_slots = None
    verified_schedule = None
    if args.requested_slots is not None:
        try:
            if all(value is not None for value in signed_args):
                verified_schedule = verify_signed_slot_schedule(
                    args.requested_slots, args.requested_slots_signature,
                    args.requested_slots_public_key,
                )
                requested_slots = verified_schedule.requested_slots
            else:
                requested_slots = _load_requested_slots(args.requested_slots)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError,
                PreregistrationError) as exc:
            parser.error(f"requested-slot manifest invalid: {exc}")
    result = evaluate_archive_repository(DailyForecastRepository(root),
                                         requested_slots=requested_slots)
    if verified_schedule is not None:
        try:
            if result["invalid_forecast_generated_at_count"]:
                raise PreregistrationError("archive_forecast_generation_time_invalid")
            temporal_status = verify_schedule_precedes_forecasts(
                verified_schedule.preregistered_at,
                ([result["first_forecast_generated_at"]]
                 if result["first_forecast_generated_at"] else []),
            )
        except PreregistrationError as exc:
            parser.error(f"signed requested-slot schedule rejected: {exc}")
        result["requested_slot_contract_status"] = "signature_verified_pre_registered"
        result["preregistration_evidence"] = {
            "status": temporal_status,
            "schedule_chronology_status": (
                "waiting_for_first_forecast" if temporal_status == "signed_schedule_waiting_for_first_forecast"
                else "manifest_time_precedes_unverified_archive_metadata"
            ),
            "preregistration_id": verified_schedule.preregistration_id,
            "preregistered_at": verified_schedule.preregistered_at.isoformat(),
            "manifest_sha256": verified_schedule.manifest_sha256,
            "signature_sha256": verified_schedule.signature_sha256,
            "public_key_sha256": verified_schedule.public_key_sha256,
            "trust_policy_id": verified_schedule.trust_policy_id,
            "trust_policy_sha256": verified_schedule.trust_policy_sha256,
            "public_key_fingerprint_source": "root_owned_system_policy",
            "trusted_signer_policy_verified": True,
            "organization_authorization_verified": False,
            "trusted_timestamp_verified": False,
            "archive_forecast_times_authenticated": False,
        }
    evaluator_path = Path(__file__).resolve().parents[1] / "research" / "c6_f5_archive_evaluator.py"
    result["evaluator_sha256"] = _sha256_file(evaluator_path)
    result["runner_sha256"] = _sha256_file(Path(__file__).resolve())
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    print("F5_ARCHIVE_METRICS_WRITTEN_NOT_ACCEPTED")
    print("effect_status=" + result["effect_status"])
    print("acceptance_status=" + result["acceptance_status"])
    print("requested_forecasts=" + str(result["requested_forecast_denominator"]))
    print("provided_forecasts=" + str(result["provided_forecast_count"]))
    print("missing_forecasts=" + str(result["missing_forecast_count"]))
    print("requested_slot_contract_status=" + result["requested_slot_contract_status"])
    print("archive_sha256=" + result["archive_sha256"])
    print("report_sha256=" + _sha256_file(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
