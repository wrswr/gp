"""Add independent baseline checks to a live intraday forecast session review.

This is a retrospective diagnostic. It does not change or publish model signals.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from statistics import mean


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "runtime" / "data" / "lumo_data.sqlite"
DEFAULT_OUTPUT = ROOT / "runtime" / "results"
HORIZONS = ("5", "15", "30", "60")
CLASSES = ("down", "neutral", "up")
CLASS_NAMES = {"down": "下跌", "neutral": "中性", "up": "上涨"}


def load_rows(db_path: Path, trade_date: str) -> list[tuple[str, dict, dict]]:
    connection = sqlite3.connect(db_path, timeout=15.0)
    try:
        rows = connection.execute(
            """SELECT code, predictions_json, evaluation_json
               FROM intraday_forecast_snapshot
               WHERE trade_date = ?
               ORDER BY code, anchor_bar_at""",
            (trade_date,),
        ).fetchall()
    finally:
        connection.close()
    return [(code, json.loads(predictions), json.loads(evaluation or "{}"))
            for code, predictions, evaluation in rows]


def collect_horizon(rows: list[tuple[str, dict, dict]], horizon: str) -> list[dict]:
    observations = []
    for code, predictions, evaluations in rows:
        forecast = predictions.get(horizon)
        evaluation = evaluations.get(horizon)
        if not forecast or not evaluation or evaluation.get("status") != "scored":
            continue
        change = evaluation.get("actual_change_pct")
        neutral_band = forecast.get("neutral_band_pct")
        probabilities = forecast.get("probability") or {}
        if change is None or neutral_band is None or any(k not in probabilities for k in CLASSES):
            continue
        actual = "neutral" if abs(float(change)) <= float(neutral_band) else (
            "up" if float(change) > 0 else "down"
        )
        probs = {key: float(probabilities[key]) for key in CLASSES}
        predicted = max(CLASSES, key=probs.get)
        direction = "up" if probs["up"] > probs["down"] else "down"
        observations.append({
            "code": code,
            "actual": actual,
            "predicted": predicted,
            "direction": direction,
            "probs": probs,
            "brier": evaluation.get("brier"),
            "interval_hit": evaluation.get("interval_80_hit"),
        })
    return observations


def pct(numerator: int, denominator: int) -> str:
    return "—" if denominator == 0 else f"{numerator / denominator * 100:.1f}%"


def horizon_report(horizon: str, observations: list[dict]) -> list[str]:
    if not observations:
        return [f"### +{horizon}分钟", "", "无已成熟样本。", ""]

    actual_counts = Counter(row["actual"] for row in observations)
    predicted_counts = Counter(row["predicted"] for row in observations)
    n = len(observations)
    argmax_hits = sum(row["predicted"] == row["actual"] for row in observations)
    directional = [row for row in observations if row["actual"] in ("up", "down")]
    direction_hits = sum(row["direction"] == row["actual"] for row in directional)
    majority_class = max(CLASSES, key=lambda key: actual_counts[key])
    majority_direction = max(("up", "down"), key=lambda key: actual_counts[key])
    majority_direction_n = actual_counts["up"] + actual_counts["down"]
    briers = [float(row["brier"]) for row in observations if row["brier"] is not None]
    intervals = [row["interval_hit"] for row in observations if row["interval_hit"] is not None]

    lines = [
        f"### +{horizon}分钟", "",
        f"- 成熟样本：{n}；实际类别：上涨 {actual_counts['up']}、下跌 {actual_counts['down']}、中性 {actual_counts['neutral']}。",
        f"- 概率最大类别准确率：{pct(argmax_hits, n)}；样本内多数类基线（总猜{CLASS_NAMES[majority_class]}）：{pct(actual_counts[majority_class], n)}。",
        f"- 涨跌方向准确率（仅统计实际非中性样本）：{pct(direction_hits, len(directional))}；多数方向基线（总猜{CLASS_NAMES[majority_direction]}）：{pct(actual_counts[majority_direction], majority_direction_n)}。",
        f"- 概率 Brier：{mean(briers):.5f}" + (f"；80%区间覆盖率：{pct(sum(intervals), len(intervals))}" if intervals else ""),
        "",
        "| 方向门槛（探索性） | 覆盖样本 | 覆盖率 | 涨跌方向命中率 | 误报为方向的中性样本占比 |",
        "|---|---:|---:|---:|---:|",
    ]
    for threshold in (0.40, 0.45, 0.50, 0.55):
        selected = [row for row in observations
                    if max(row["probs"]["up"], row["probs"]["down"]) >= threshold
                    and max(row["probs"]["up"], row["probs"]["down"]) - row["probs"]["neutral"] >= 0.05]
        selected_directional = [row for row in selected if row["actual"] in ("up", "down")]
        hits = sum(row["direction"] == row["actual"] for row in selected_directional)
        neutral_false = sum(row["actual"] == "neutral" for row in selected)
        lines.append(
            f"| max(P(up), P(down)) ≥ {threshold:.2f}，且领先中性概率≥0.05 | {len(selected)} | "
            f"{pct(len(selected), n)} | {pct(hits, len(selected_directional))} | {pct(neutral_false, len(selected))} |"
        )
    lines.extend(["", "置信度阈值在同一日样本上仅用于诊断，不得据此挑选生产阈值。", ""])

    by_stock: dict[str, list[dict]] = defaultdict(list)
    for row in observations:
        by_stock[row["code"]].append(row)
    lines.extend([
        "| 股票代码 | 样本 | 概率最大类别命中 | 涨跌方向命中（实际非中性） | Brier |",
        "|---|---:|---:|---:|---:|",
    ])
    for code, stock_rows in sorted(by_stock.items()):
        stock_directional = [row for row in stock_rows if row["actual"] in ("up", "down")]
        stock_hits = sum(row["direction"] == row["actual"] for row in stock_directional)
        stock_briers = [float(row["brier"]) for row in stock_rows if row["brier"] is not None]
        lines.append(
            f"| {code} | {len(stock_rows)} | {pct(sum(r['predicted'] == r['actual'] for r in stock_rows), len(stock_rows))} | "
            f"{pct(stock_hits, len(stock_directional))} | {mean(stock_briers):.4f} |"
        )
    lines.append("")
    return lines


def build_report(db_path: Path, trade_date: str) -> str:
    rows = load_rows(db_path, trade_date)
    lines = [
        f"# 盘中预测多方法诊断 · {trade_date}", "",
        f"- 数据库：`{db_path}`；当日预测记录：{len(rows)}。",
        "- 本报告将当日已成熟预测与多数类/多数方向朴素基线、概率最大类别、不同置信门槛做并列检查。",
        "- 这是同一交易日样本上的探索性诊断；阈值筛选会过拟合，不是生产信号，也不替代滚动时间切分回测。",
        "- 方向预测若被模型门槛抑制，方向命中率仍可用概率分布的最大方向作影子评估；该影子评估不代表系统已批准方向输出。", "",
    ]
    for horizon in HORIZONS:
        lines.extend(horizon_report(horizon, collect_horizon(rows, horizon)))
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=date.today().isoformat(), help="交易日 YYYY-MM-DD")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    output = args.output_dir / f"intraday_monitor_{args.date.replace('-', '')}_diagnostic.md"
    output.write_text(build_report(args.db, args.date), encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
