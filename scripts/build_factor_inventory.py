#!/usr/bin/env python3
"""Write the read-only production factor/source inventory.

The command never contacts a provider and never opens the runtime database.
Optional evidence is a user-supplied JSON object keyed by ``factor_id``; when
it is absent, source rights, PIT and history coverage remain explicitly
unknown in the output.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.factor_inventory import build_factor_inventory  # noqa: E402


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="JSON output path")
    parser.add_argument("--evidence", type=Path, help="optional audited evidence JSON keyed by factor_id")
    parser.add_argument("--as-of", dest="inventory_as_of", help="ISO timestamp with timezone for reproducible inventory metadata")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    evidence = None
    if args.evidence is not None:
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
        if not isinstance(evidence, dict):
            raise SystemExit("--evidence must contain a JSON object keyed by factor_id")
    report = build_factor_inventory(evidence=evidence, inventory_as_of=args.inventory_as_of)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output), "content_sha256": report["content_sha256"], "summary": report["summary"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
