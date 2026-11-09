"""Persist one broad A-share market snapshot for research and coverage audits."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from webui.services.market_intelligence import MarketIntelligenceService

TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_OUT = ROOT / "runtime/research/all_market_daily_patterns_20261020/snapshots"


def board_of(code: str) -> str:
    value = str(code or "").strip().upper()
    digits = "".join(char for char in value if char.isdigit())[-6:].zfill(6)
    if digits.startswith(("200", "900")):
        return "B股（单独观察）"
    if digits.startswith(("43", "83", "87", "92")) or value.startswith("BJ"):
        return "北交所"
    if digits.startswith("68"):
        return "科创板"
    if digits.startswith(("30", "31")):
        return "创业板"
    if digits.startswith("6"):
        return "沪市主板"
    if digits.startswith(("00", "001", "002", "003")):
        return "深市主板"
    return "其他/待识别"


def collect(output_dir: Path) -> Path:
    started = datetime.now(TZ)
    rows = MarketIntelligenceService().fetch_market_cloud_stocks(limit=6000, force_refresh=True)
    if not rows:
        raise RuntimeError("行情源未返回股票快照")
    normalized = []
    for row in rows:
        if not isinstance(row, dict) or not str(row.get("code") or "").strip():
            continue
        normalized.append({**row, "board": board_of(str(row.get("code")))})
    if not normalized:
        raise RuntimeError("行情源返回记录，但没有可识别的证券代码")
    boards = Counter(row["board"] for row in normalized)
    sources = Counter(str(row.get("source") or "unknown") for row in normalized)
    dates = Counter(str(row.get("trade_date") or row.get("date") or "") for row in normalized)
    def breadth_summary(items):
        changes = [float(row["change_pct"]) for row in items
                   if row.get("change_pct") is not None and np.isfinite(float(row["change_pct"]))]
        return {
            "count": len(changes),
            "up": sum(value > 0 for value in changes),
            "down": sum(value < 0 for value in changes),
            "flat": sum(value == 0 for value in changes),
            "median_change_pct": round(float(np.median(changes)), 3) if changes else None,
            "mean_change_pct": round(float(np.mean(changes)), 3) if changes else None,
        }
    breadth = breadth_summary(normalized)
    breadth_by_board = {board: breadth_summary([row for row in normalized if row["board"] == board])
                        for board in sorted(boards)}
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"market_snapshot_{started:%Y%m%d_%H%M%S}.json"
    payload = {
        "captured_at": started.isoformat(timespec="seconds"),
        "completed_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "security_count": len(normalized),
        "board_counts": dict(sorted(boards.items())),
        "source_counts": dict(sorted(sources.items())),
        "trade_date_counts": dict(sorted(dates.items())),
        "breadth": breadth,
        "breadth_by_board": breadth_by_board,
        "coverage_note": "本次只保存行情服务实际返回的记录；未返回的证券不可视为零涨跌或已分析。",
        "stocks": normalized,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: payload[key] for key in (
        "captured_at", "completed_at", "security_count", "board_counts", "source_counts", "trade_date_counts",
        "breadth", "breadth_by_board"
    )}, ensure_ascii=False, indent=2))
    print(f"SNAPSHOT={path}")
    report = output_dir.parent / "market_snapshot_latest_report.md"
    lines = [
        f"# 行情快照覆盖与市场广度 · {started:%Y-%m-%d %H:%M %Z}", "",
        f"- 实际收到 {len(normalized):,} 条，来源：{', '.join(f'{source} {count:,}' for source, count in sources.items())}。",
        f"- 涨 {breadth['up']:,} / 跌 {breadth['down']:,} / 平 {breadth['flat']:,}；中位涨跌幅 {breadth['median_change_pct']}%。",
        "- 该快照不等于完整证券名册。未返回的股票不参与本次广度统计；接口未提供逐证券交易日期时，以采集时间标记快照。", "",
        "| 类别 | 返回数 | 涨 | 跌 | 平 | 中位涨跌幅 |", "|---|---:|---:|---:|---:|---:|",
    ]
    for board, count in sorted(boards.items()):
        item = breadth_by_board[board]
        lines.append(f"| {board} | {count:,} | {item['up']:,} | {item['down']:,} | {item['flat']:,} | {item['median_change_pct']}% |")
    lines.extend(["", f"原始快照：`{path}`", ""])
    report.write_text("\n".join(lines), encoding="utf-8")
    print(f"REPORT={report}")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    collect(args.output_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
