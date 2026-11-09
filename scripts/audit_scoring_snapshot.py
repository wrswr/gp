"""Audit one JSON factor snapshot through the production shared rules."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analysis.scoring_rule_audit import audit_shared_rules
from analysis.scoring_rules import LIVE_PATTERN_COVERED_RULES


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="JSON object containing shared factor values")
    parser.add_argument("--penalty-cap", type=float, default=25)
    parser.add_argument("--production-skip", action="store_true",
                        help="Skip pattern rewards handled separately by the production scorer")
    args = parser.parse_args()
    factors = json.loads(args.input.read_text(encoding="utf-8-sig"))
    if not isinstance(factors, dict):
        parser.error("input must be a JSON object")
    result = audit_shared_rules(factors, penalty_cap=args.penalty_cap,
                                skip=LIVE_PATTERN_COVERED_RULES if args.production_skip else ())
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
