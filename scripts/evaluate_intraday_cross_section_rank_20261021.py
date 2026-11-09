"""Exploratory cross-sectional ranking diagnostic for frozen 5m return model.

This reads only the already-seen test split and frozen portable artifact. It does
not tune parameters or modify the serving model. See the adjacent preregistration.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from scipy.stats import spearmanr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DATA_DIR = ROOT / "runtime/research/intraday_calibration_v2"
OUT_DIR = ROOT / "runtime/research/intraday_cross_section_rank_20261021"
OUT_DIR.mkdir(parents=True, exist_ok=True)
PREREG = json.loads((OUT_DIR / "preregistration.json").read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest().upper()


def block_interval(values: np.ndarray, seed: int = 20261021, n_boot: int = 10000) -> list[float] | None:
    if len(values) < 10:
        return None
    rng = np.random.default_rng(seed)
    block = 3
    nblocks = int(np.ceil(len(values) / block))
    starts = rng.integers(0, len(values), size=(n_boot, nblocks))
    idx = ((starts[:, :, None] + np.arange(block)[None, None, :]) % len(values)).reshape(n_boot, -1)[:, :len(values)]
    draws = values[idx].mean(axis=1)
    return [float(x) for x in np.quantile(draws, [0.025, 0.975])]


def main() -> None:
    data_path = DATA_DIR / "feature_dataset.npz"
    artifact_path = DATA_DIR / "candidate_model.json"
    model_path = ROOT / "runtime/models/intraday/mainboard_v2.json"
    assert sha256(data_path) == PREREG["data"]["dataset_sha256"]
    assert sha256(artifact_path) == PREREG["data"]["candidate_model_sha256"]
    prod_hash_before = sha256(model_path)
    d = np.load(data_path, allow_pickle=False)
    x = d["test_x"].astype(np.float32, copy=False)
    y = d["test_y"].astype(np.float64, copy=False)[:, 0]
    days = d["test_day"].astype(str)
    codes = d["test_code"].astype(np.int64)
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))

    from analysis.intraday_calibrated_model import forest_predict

    model = artifact["horizons"]["5"]
    score = forest_predict(model["regressor"], x)[:, 0] * float(model["return_shrinkage"])
    momentum = x[:, 0].astype(np.float64)
    slots = np.rint(x[:, 17].astype(np.float64) * 47).astype(np.int16)
    valid = np.isfinite(y) & np.isfinite(score) & np.isfinite(momentum) & np.isfinite(x[:, 17])
    excluded_incomplete_rows = int((~valid).sum())
    x, y, days, codes, score, momentum, slots = (a[valid] for a in (x, y, days, codes, score, momentum, slots))

    groups: list[dict] = []
    keys = np.rec.fromarrays([days, slots], names="day,slot")
    unique, inverse = np.unique(keys, return_inverse=True)
    for group_id, key in enumerate(unique):
        ix = np.flatnonzero(inverse == group_id)
        if len(ix) < 100:
            continue
        truth = y[ix]
        names = codes[ix]
        s = score[ix]
        m = momentum[ix]
        base = float(truth.mean())
        sorted_score = np.lexsort((names, -s))
        sorted_momentum = np.lexsort((names, -m))
        ic = float(spearmanr(s, truth).statistic) if len(ix) > 1 else float("nan")
        row = {"day": str(key["day"]), "slot": int(key["slot"]), "n": int(len(ix)),
               "universe_return_pct": base, "rank_ic": ic}
        for k in (5, 10):
            top_pred = float(truth[sorted_score[:k]].mean())
            top_mom = float(truth[sorted_momentum[:k]].mean())
            row[f"top{k}_model_pct"] = top_pred
            row[f"top{k}_momentum_pct"] = top_mom
            row[f"top{k}_model_excess_pct"] = top_pred - base
            row[f"top{k}_momentum_excess_pct"] = top_mom - base
            row[f"top{k}_model_minus_momentum_pct"] = top_pred - top_mom
        groups.append(row)

    if not groups:
        raise RuntimeError("No cross-section met preregistered minimum coverage")
    group_days = sorted({r["day"] for r in groups})
    daily: list[dict] = []
    for day in group_days:
        rows = [r for r in groups if r["day"] == day]
        item: dict = {"day": day, "cross_sections": len(rows), "mean_names": float(np.mean([r["n"] for r in rows])),
                      "mean_rank_ic": float(np.nanmean([r["rank_ic"] for r in rows]))}
        for k in (5, 10):
            for metric in (f"top{k}_model_excess_pct", f"top{k}_momentum_excess_pct", f"top{k}_model_minus_momentum_pct"):
                item[metric] = float(np.mean([r[metric] for r in rows]))
                item[f"{metric}_positive_share"] = float(np.mean([r[metric] > 0 for r in rows]))
        daily.append(item)

    summary: dict = {"eligible_rows": int(len(y)), "excluded_incomplete_rows": excluded_incomplete_rows,
                     "eligible_sessions": len(daily), "eligible_cross_sections": len(groups),
                     "excluded_below_minimum_names": int(len(unique) - len(groups)),
                     "dates": [group_days[0], group_days[-1]], "daily": daily,
                     "mean_names_per_cross_section": float(np.mean([r["n"] for r in groups])),
                     "daily_mean_rank_ic": float(np.mean([r["mean_rank_ic"] for r in daily])),
                     "protocol": PREREG["frozen_protocol"]}
    for k in (5, 10):
        for metric in (f"top{k}_model_excess_pct", f"top{k}_momentum_excess_pct", f"top{k}_model_minus_momentum_pct"):
            values = np.asarray([r[metric] for r in daily], dtype=float)
            summary[metric] = {
                "mean_session_pct": float(values.mean()),
                "mean_session_bps": float(values.mean() * 100),
                "positive_sessions": int((values > 0).sum()),
                "positive_session_share": float((values > 0).mean()),
                "circular_3_session_block_bootstrap_95pct_pct": block_interval(values),
            }
    summary["sha256"] = {"dataset": sha256(data_path), "candidate_model": sha256(artifact_path),
                         "production_before": prod_hash_before, "production_after": sha256(model_path),
                         "production_unchanged": prod_hash_before == sha256(model_path)}
    summary["confirmatory"] = False
    summary["trade_profitability_claim"] = False
    (OUT_DIR / "results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# 沪深主板 5 分钟横截面选股排序诊断", "",
             "**仅为已查看日期上的探索性诊断，不是独立样本外验收，不构成交易收益或可执行性结论。**",
             "", f"- 日期：{group_days[0]} 至 {group_days[-1]}；有效交易日 {len(daily)} 天；横截面锚点 {len(groups):,} 个。",
             f"- 计分行：{len(y):,}；未成熟或非有限目标行排除：{excluded_incomplete_rows:,}。",
             f"- 每个锚点平均证券数：{summary['mean_names_per_cross_section']:.1f}；每个锚点少于100只时按预注册规则排除。",
             "- 主评分：冻结模型 +5 分钟回归输出；目标：随后一个 5 分钟槽的实际收益；基准：同一锚点全部股票等权收益。",
             "- 次基准：固定最近一根 5 分钟动量排序。未搜索参数，未更改生产模型。", "",
             "## 核心结果", "", "均值先按日内锚点平均，再按交易日平均；区间按交易日作 3 日循环块 bootstrap。", "",
             "| 选股规则 | 相对全市场均值 | 正收益日 | 95% 块区间 |", "|---|---:|---:|---:|"]
    for k in (5, 10):
        for label, metric in ((f"模型 Top {k}", f"top{k}_model_excess_pct"),
                              (f"动量 Top {k}", f"top{k}_momentum_excess_pct"),
                              (f"模型 Top {k} - 动量 Top {k}", f"top{k}_model_minus_momentum_pct")):
            v = summary[metric]
            ci = v["circular_3_session_block_bootstrap_95pct_pct"]
            ci_text = "不足10天" if ci is None else f"[{ci[0]*100:.2f}, {ci[1]*100:.2f}] bp"
            lines.append(f"| {label} | {v['mean_session_bps']:+.2f} bp | {v['positive_sessions']}/{len(daily)} ({v['positive_session_share']:.1%}) | {ci_text} |")
    lines += ["", f"- 每日平均横截面 rank IC：{summary['daily_mean_rank_ic']:+.4f}。",
              "- 收益是毛收益诊断：没有费用、买卖价差、滑点、冲击成本、涨跌停、停牌、T+1 或成交队列。结果不能解释为5分钟可交易策略。",
              "- 日期和标签在本项目中此前已查看；即使结果好，也不能用于发布决策或重新命名为盲测。",
              "- 生产模型保持不变：" + str(summary["sha256"]["production_unchanged"]) + "。", "",
              "复现：`scripts/evaluate_intraday_cross_section_rank_20261021.py`；冻结协议：`preregistration.json`；机器结果：`results.json`。"]
    (OUT_DIR / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
