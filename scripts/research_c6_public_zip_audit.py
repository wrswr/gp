"""Stream-audit a public C6 research ZIP against its publisher manifest."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.c6_public_parquet_audit import AuditError, verify_public_zip_against_manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("output already exists; choose a new path")
    try:
        last_reported = time.monotonic()
        def report_progress(done: int, total: int, bytes_done: int) -> None:
            nonlocal last_reported
            now = time.monotonic()
            if now - last_reported >= 2 or done == total:
                print(f"AUDIT_PROGRESS members={done}/{total} expanded_mib={bytes_done / 1048576:.1f}", flush=True)
                last_reported = now

        result = verify_public_zip_against_manifest(args.archive, args.manifest, progress_callback=report_progress)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
        print(json.dumps({"status": "integrity_audit_complete", "output": str(args.output),
                          "members": result["members_verified"],
                          "uncompressed_bytes": result["uncompressed_bytes_verified"]}, ensure_ascii=False))
        return 0
    except (AuditError, OSError) as exc:
        print(f"AUDIT_REFUSED:{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
