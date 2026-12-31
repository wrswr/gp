"""Read-only PIT empirical evaluation for daily-p1-structure-v1 candidate factors.

Opens lumo_data.sqlite strictly in read-only mode (mode=ro), samples SH/SZ
mainboard stocks, enforces strict as_of truncation, excludes unbuyable next-day
limit-up opens (>= +9.5%), deducts 0.20% round-trip transaction cost, and
reports T+3 / T+5 win rate and net mean/median return per signal bucket.
"""
from __future__ import annotations

import argparse
import sqlite3
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from analysis.factors.daily_structure import compute_daily_structure_factors

MAINBOARD_PREFIXES = ("000", "001", "002", "003", "600", "601", "603", "605")
ROUND_TRIP_COST = 0.0020  # 0.20% round-trip commission + stamp tax + slippage


def _is_mainboard(code: str) -> bool:
    c = str(code or "").strip()
    return len(c) == 6 and c.isdigit() and c.startswith(MAINBOARD_PREFIXES)


def _summarize(returns: list[float]) -> dict[str, float | int]:
    if not returns:
        return {"n": 0, "win_rate": 0.0, "mean_pct": 0.0, "median_pct": 0.0}
    wins = sum(1 for r in returns if r > 0)
    return {
        "n": len(returns),
        "win_rate": round(wins / len(returns) * 100.0, 2),
        "mean_pct": round(sum(returns) / len(returns) * 100.0, 3),
        "median_pct": round(statistics.median(returns) * 100.0, 3),
    }


def run_eval(db_path: Path, max_stocks: int, stride: int) -> dict[str, dict[str, dict]]:
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT code, COUNT(*) as cnt FROM ohlcv "
            "WHERE frequency IN ('1d', 'daily', 'd') "
            "GROUP BY code HAVING cnt >= 120 ORDER BY code"
        )
        codes = [row[0] for row in cur.fetchall() if _is_mainboard(row[0])][:max_stocks]

        buckets_3d: dict[str, list[float]] = defaultdict(list)
        buckets_5d: dict[str, list[float]] = defaultdict(list)
        skipped_limit_up = 0
        total_evals = 0

        for code in codes:
            cur.execute(
                "SELECT ts, open, high, low, close, volume, amount "
                "FROM ohlcv WHERE code = ? AND frequency IN ('1d', 'daily', 'd') ORDER BY ts ASC",
                (code,),
            )
            rows = [
                {
                    "date": r[0], "open": r[1], "high": r[2],
                    "low": r[3], "close": r[4], "volume": r[5], "amount": r[6],
                }
                for r in cur.fetchall()
            ]
            n = len(rows)
            # Evaluate every `stride` sessions starting from index 65 up to n - 6
            for t in range(65, n - 5, stride):
                c0 = rows[t]["close"]
                o1 = rows[t + 1]["open"]
                c3 = rows[t + 3]["close"]
                c5 = rows[t + 5]["close"]
                if not (c0 and o1 and c3 and c5 and c0 > 0 and o1 > 0):
                    continue
                # Exclude unbuyable limit-up next-day open
                if o1 / c0 - 1.0 >= 0.095:
                    skipped_limit_up += 1
                    continue

                # Strict PIT slice: only bars up to t
                window = rows[max(0, t - 69) : t + 1]
                res = compute_daily_structure_factors(window)
                if res.get("overall_status") not in ("ready", "partial"):
                    continue
                vals = res["values"]
                ret3 = (c3 / c0 - 1.0) - ROUND_TRIP_COST
                ret5 = (c5 / c0 - 1.0) - ROUND_TRIP_COST
                total_evals += 1

                def add(tag: str) -> None:
                    buckets_3d[tag].append(ret3)
                    buckets_5d[tag].append(ret5)

                add("baseline_all")
                if vals.get("tpo20_position"):
                    add(f"tpo20:{vals['tpo20_position']}")
                if vals.get("tpo60_position"):
                    add(f"tpo60:{vals['tpo60_position']}")
                b_state = vals.get("bottom_structure_state")
                if b_state and b_state != "none":
                    add(f"bottom:{b_state}")
                t_state = vals.get("top_structure_state")
                if t_state and t_state != "none":
                    add(f"top:{t_state}")
                if vals.get("resistance_low_vol_stall") is True:
                    add("stall:resistance_low_vol_stall")
                d_reg = vals.get("drop_volume_regime")
                if d_reg and d_reg not in ("none", "unknown"):
                    add(f"drop:{d_reg}")
    finally:
        conn.close()

    return {
        "meta": {
            "stocks_evaluated": len(codes),
            "total_observations": total_evals,
            "skipped_next_day_limit_up": skipped_limit_up,
            "round_trip_cost_pct": ROUND_TRIP_COST * 100.0,
        },
        "t3": {k: _summarize(v) for k, v in sorted(buckets_3d.items())},
        "t5": {k: _summarize(v) for k, v in sorted(buckets_5d.items())},
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="E:/lumo-trade/runtime/data/lumo_data.sqlite")
    parser.add_argument("--max-stocks", type=int, default=150)
    parser.add_argument("--stride", type=int, default=3)
    parser.add_argument(
        "--out",
        default="E:/lumo-trade/docs/research/W哥候选因子实证回测报告_2026-12-03.md",
    )
    args = parser.parse_args()

    summary = run_eval(Path(args.db), args.max_stocks, args.stride)
    meta = summary["meta"]
    lines = [
        "# W哥 3 项候选研判机制只读实证回测报告（2026-12-03）",
        "",
        f"> **数据源**：`{args.db}`（只读 `mode=ro`，规范表 `ohlcv`，沪深主板前 {meta['stocks_evaluated']} 只样本股）  ",
        f"> **口径**：严格 PIT 截断（无前视）、剔除次日开盘 ≥+9.5% 不可成交一字板（剔除 {meta['skipped_next_day_limit_up']} 条）、扣除双向交易成本 **{meta['round_trip_cost_pct']:.2f}%**  ",
        f"> **总有效观测样本**：**{meta['total_observations']}** 条",
        "",
        "## 一、T+3 与 T+5 扣费净收益分层结果",
        "",
        "| 信号分组 | 样本数 | T+3 胜率 | T+3 净均值 | T+3 中位数 | T+5 胜率 | T+5 净均值 | T+5 中位数 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key in summary["t3"]:
        s3 = summary["t3"][key]
        s5 = summary["t5"][key]
        lines.append(
            f"| `{key}` | {s3['n']} | {s3['win_rate']:.2f}% | {s3['mean_pct']:+.3f}% | {s3['median_pct']:+.3f}% "
            f"| {s5['win_rate']:.2f}% | {s5['mean_pct']:+.3f}% | {s5['median_pct']:+.3f}% |"
        )
    lines.extend([
        "",
        "## 二、口径说明",
        "- 本报告为 **研究候选因子初步筛选证据**，未修改正式 70/20/10 研判权重；",
        "- 注意历史 `ohlcv` 表包含未绑定新口径的既有日线记录（见交接文档），后续晋级仍需在统一冻结前复权快照上复验。",
    ])
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
