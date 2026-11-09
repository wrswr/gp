"""Print a read-only, preregistered forward-monitor report from JSON inputs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.ashare_forward_monitor import evaluate_json  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--card", required=True, type=Path, help="冻结的假设卡 JSON")
    parser.add_argument("--observations", required=True, type=Path, help="每日观测汇总 JSON 数组")
    parser.add_argument("--completed-through", required=True, help="已完成并应有归档的最后交易日 YYYY-MM-DD")
    args = parser.parse_args()
    report = evaluate_json(str(args.card), str(args.observations), completed_through=args.completed_through)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
