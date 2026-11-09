"""Block-length sensitivity for saved walk-forward daily diagnostics.

This script does not fit a model or alter the main results. It resamples saved
per-session paired gains within the four chronological folds, so the test
windows stay disjoint. The circular boundary is a bootstrap assumption and is
reported as such.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RUN_DIR = ROOT / "runtime/research/intraday_walkforward_20261021"
BLOCK_LENGTHS = (1, 3, 5)
BOOTSTRAPS = 10_000
SEED = 20261022


def stratified_bootstrap(daily_by_fold: list[list[float]], block: int, seed: int) -> dict:
    pooled = np.asarray([x for fold in daily_by_fold for x in fold], dtype=float)
    if not len(pooled):
        return {"sessions": 0, "mean_daily_gain": None, "ci95": None, "positive_session_pct": None}
    rng = np.random.default_rng(seed)
    means = np.empty(BOOTSTRAPS, dtype=float)
    for rep in range(BOOTSTRAPS):
        sample: list[float] = []
        for values in daily_by_fold:
            n = len(values)
            if not n:
                continue
            blocks = int(np.ceil(n / block))
            starts = rng.integers(0, n, size=blocks)
            indices = ((starts[:, None] + np.arange(block)[None, :]) % n).reshape(-1)[:n]
            sample.extend(np.asarray(values, dtype=float)[indices].tolist())
        means[rep] = float(np.mean(sample))
    low, high = np.quantile(means, [0.025, 0.975])
    return {"sessions": int(len(pooled)), "mean_daily_gain": float(pooled.mean()),
            "ci95": [float(low), float(high)],
            "positive_session_pct": float((pooled > 0).mean() * 100)}


def main() -> None:
    results = json.loads((RUN_DIR / "results.json").read_text(encoding="utf-8"))
    report: dict = {
        "experiment": "saved per-session block-length sensitivity; no model refit",
        "block_lengths_sessions": list(BLOCK_LENGTHS),
        "bootstrap_replicates": BOOTSTRAPS,
        "seed": SEED,
        "fold_stratified": True,
        "circular_blocks_within_each_test_fold": True,
        "results": {},
        "limitations": [
            "all test dates were previously viewed; this is exploratory only",
            "the four folds have 19, 15, 11, and 8 sessions; longer blocks have weak support in short folds",
            "circular resampling joins the end and start of each test fold by assumption",
            "bootstrap intervals quantify session variation, not model-selection uncertainty or trading profitability",
        ],
    }
    for horizon in (5, 15, 30, 60):
        report["results"][str(horizon)] = {}
        for metric, field in (("brier_gain", "paired_daily_brier_gain_ci"),
                              ("accuracy_gain_vs_recent_momentum", "paired_daily_accuracy_gain_candidate_vs_naive_ci")):
            daily_by_fold = []
            for fold in results["folds"].values():
                stat = fold["horizons"][str(horizon)].get(field, {})
                daily_by_fold.append([x["gain"] for x in stat.get("daily_gain_by_session", [])])
            report["results"][str(horizon)][metric] = {
                str(block): stratified_bootstrap(daily_by_fold, block,
                                                  SEED + horizon * 100 + (0 if metric == "brier_gain" else 50) + block)
                for block in BLOCK_LENGTHS
            }
    (RUN_DIR / "block_sensitivity.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    lines = [
        "# 逐交易日配对增益：块长度敏感性",
        "",
        "只重采样主 walk-forward 结果中已保存的逐日配对损失差；没有重新拟合模型、改阈值或挑选模型。按四个测试折分层抽取，折内使用循环块；1日为逐日 bootstrap，3日与5日检查时间依赖设定。正增益代表候选优于对应基线。",
        "",
        "所有日期都已在本项目中查看，所以下表只是探索性不确定度诊断。折次分别只有19、15、11、8个交易日；5日块尤其在短折中支持有限。循环抽样还假定折内首尾可以衔接。区间不覆盖模型/特征选择偏差，不代表交易收益。",
        "",
        "| 周期 | 指标 | 块长 | 日数 | 平均日增益 | 95%区间 | 正增益日 |",
        "|---:|---|---:|---:|---:|---|---:|",
    ]
    for horizon in (5, 15, 30, 60):
        for metric, label in (("brier_gain", "Brier候选减频率基准损失"),
                              ("accuracy_gain_vs_recent_momentum", "准确率候选减最近动量")):
            for block in BLOCK_LENGTHS:
                stat = report["results"][str(horizon)][metric][str(block)]
                ci = stat["ci95"]
                unit = "百分点" if metric.startswith("accuracy") else "Brier点"
                if unit == "百分点":
                    mean, lower, upper = (stat["mean_daily_gain"] * 100, ci[0] * 100, ci[1] * 100)
                else:
                    mean, lower, upper = stat["mean_daily_gain"], ci[0], ci[1]
                lines.append(f"| +{horizon}m | {label} | {block} | {stat['sessions']} | {mean:+.5f} {unit} | [{lower:+.5f}, {upper:+.5f}] | {stat['positive_session_pct']:.1f}% |")
    lines += ["", "复现：`scripts/summarize_intraday_walkforward_uncertainty.py`；机器结果：`runtime/research/intraday_walkforward_20261021/block_sensitivity.json`。", ""]
    (RUN_DIR / "block_sensitivity.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"saved block sensitivity for {len(BLOCK_LENGTHS)} block lengths; no model refit")


if __name__ == "__main__":
    main()
