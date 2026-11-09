"""Stream-audit a Qlib TAR.GZ archive without extracting it."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.c6_qlib_tar_audit import (  # noqa: E402
    MAX_ENTRIES,
    MAX_UNPACKED_BYTES,
    QlibTarAuditError,
    audit_qlib_tar_archive,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True,
                        help="new report path; existing files are never overwritten")
    parser.add_argument("--max-unpacked-bytes", type=int, default=MAX_UNPACKED_BYTES)
    parser.add_argument("--max-entries", type=int, default=MAX_ENTRIES)
    parser.add_argument("--expected-release-tag",
                        help="require the exact upstream release tag in the publisher manifest")
    parser.add_argument("--sample-security", action="append", default=[],
                        help="Qlib symbol to check for close/volume files; repeatable")
    args = parser.parse_args()
    output = args.output.absolute()
    if output.exists():
        parser.error("output already exists; choose a new path")
    if output in {args.archive.absolute(), args.manifest.absolute()}:
        parser.error("output must not overwrite archive or manifest")
    try:
        print("QLIB_TAR_AUDIT_START stage=manifest archive_sha256_and_size stream_tar_safety_and_layout",
              flush=True)
        report = audit_qlib_tar_archive(
            args.archive, args.manifest,
            max_unpacked_bytes=args.max_unpacked_bytes,
            max_entries=args.max_entries,
            sample_securities=tuple(args.sample_security),
            expected_release_tag=args.expected_release_tag,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        with output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
        print(json.dumps({
            "structure_status": report["structure_status"],
            "schema": report["schema"],
            "acceptance_status": report["acceptance_status"],
            "source_acceptance_status": report["source_acceptance_status"],
            "license_status": report["license_status"],
            "point_in_time_eligibility": report["point_in_time_eligibility"],
            "calendar": report["structure"]["calendar"],
            "unique_securities": report["structure"]["instruments"]["unique_securities"],
            "membership_coverage": [report["structure"]["instruments"]["first_membership_date"],
                                    report["structure"]["instruments"]["last_membership_date"]],
            "feature_close_instruments": report["structure"]["features"]["instrument_count_with_close"],
            "feature_volume_instruments": report["structure"]["features"]["instrument_count_with_volume"],
            "coverage_alerts": report["coverage_alerts"],
            "output": str(output),
        }, ensure_ascii=False, sort_keys=True), flush=True)
        return 0 if report["structure_status"] == "consistent" else 3
    except (QlibTarAuditError, OSError, ValueError) as exc:
        print(f"QLIB_TAR_AUDIT_REFUSED:{exc}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
