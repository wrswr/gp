#!/usr/bin/env python3
"""Dry-run or rights-gated import of Ping An terminal current-table exports."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_store.pingan_terminal_source import (
    PingAnExportError,
    parse_terminal_exports,
    stage_eod_batch,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", required=True, help="交易日，YYYYMMDD 或 YYYY-MM-DD")
    parser.add_argument("--input", action="append", required=True, help="终端导出的 .xls 制表文本，可重复传")
    parser.add_argument(
        "--mode", choices=("dry-run", "eod"), default="dry-run",
        help="dry-run 只解析统计；eod 写入正式批次并先经过 W0 权限与收盘后校验",
    )
    parser.add_argument("--output-root", help="仅供隔离测试指定正式批次根目录")
    args = parser.parse_args()

    try:
        if args.mode == "eod":
            result = stage_eod_batch(args.input, args.trade_date, output_root=args.output_root)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        rows, report = parse_terminal_exports(args.input, args.trade_date)
        report["status"] = "dry_run"
        report["sample_codes"] = [row["ts_code"] for row in rows[:30]]
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if rows else 2
    except (PingAnExportError, PermissionError, OSError, ValueError) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
