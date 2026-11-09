"""Run a bounded structural audit of the quarantined public Qlib archive."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.c6_qlib_public_structure import StructureAuditError, audit_qlib_public_archive


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists; choose a new path")
    try:
        print("STRUCTURE_AUDIT_START byte_verify=full member_hashes=enabled", flush=True)
        result = audit_qlib_public_archive(args.archive, args.manifest)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
        print(json.dumps({"status": result["structure_status"],
                          "output": str(args.output),
                          "calendar_sessions": result["calendar"]["sessions"],
                          "all_instruments": result["all_instruments"]["codes"],
                          "feature_codes": result["daily_features"]["codes"],
                          "pit_financial_codes": result["pit_financial"]["codes"],
                          "alerts": result["alerts"]}, ensure_ascii=False, sort_keys=True))
        return 0 if result["structure_status"] != "validation_errors" else 3
    except (StructureAuditError, OSError, json.JSONDecodeError) as exc:
        print(f"STRUCTURE_AUDIT_REFUSED:{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
