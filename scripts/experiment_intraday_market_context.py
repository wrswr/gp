"""Research-only ablation: add same-time cross-sectional market context.

Uses the frozen intraday calibration dataset and split boundaries. This writes
only to runtime/research/market_context_ablation and never changes the serving
artifact. Market-context values use only contemporaneous endpoint features from
other sampled main-board stocks; future labels are not used to build them.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runtime/research/intraday_calibration_v2"
RESULT = ROOT / "runtime/research/market_context_ablation_20261020"
sys.path.insert(0, str(ROOT))
from analysis.intraday_calibrated_model import FEATURES, HORIZONS, calibrated_values, forest_predict, neutral_band

SEED = 20261020
EXCHANGE_COL = FEATURES.index("shenzhen")
MARKET_FEATURES = ("breadth_positive_return_3", "breadth_above_vwap", "median_return_3", "dispersion_return_3")


def labels(x: np.ndarray, y: np.ndarray, horizon: int) -> np.ndarray:
    band = neutral_band(x, horizon)
    return np.where(y > band, 2, np.where(y < -band, 0, 1)).astype(np.int8)


def add_market_context(x: np.ndarray, day: np.ndarray) -> tuple[np.ndarray, dict]:
    # slot_fraction is slot / 47 in the frozen feature schema.
    slot = np.rint(x[:, FEATURES.index("slot_fraction")] * 47).astype(np.int16)
    frame = pd.DataFrame({
        "day": day.astype(str), "slot": slot,
        "return_3": x[:, FEATURES.index("return_3")],
        "vwap_gap": x[:, FEATURES.index("vwap_gap")],
    })
    grouped = frame.groupby(["day", "slot"], sort=False)
    aggregate = grouped.agg(
        breadth_positive_return_3=("return_3", lambda s: float((s > 0).mean())),
        breadth_above_vwap=("vwap_gap", lambda s: float((s > 0).mean())),
        median_return_3=("return_3", "median"),
        dispersion_return_3=("return_3", "std"),
        market_n=("return_3", "size"),
    )
    aggregate["dispersion_return_3"] = aggregate["dispersion_return_3"].fillna(0)
    # Suppress unreliable breadth estimates based on fewer than 10 sampled names.
    thin = aggregate.market_n < 10
    aggregate.loc[thin, list(MARKET_FEATURES)] = 0.0
    aggregate = aggregate[list(MARKET_FEATURES)]
    row_index = pd.MultiIndex.from_arrays([day.astype(str), slot])
    context = aggregate.reindex(row_index).to_numpy(dtype=np.float32)
    diagnostics = {"rows": int(len(x)), "unique_day_slots": int(len(aggregate)),
                   "fraction_slots_with_10plus_names": float((~thin).mean()),
                   "median_names_per_day_slot": float(frame.groupby(["day", "slot"]).size().median())}
    return np.column_stack((x, context)).astype(np.float32), diagnostics


def brier_stats(prob: np.ndarray, y: np.ndarray, x_core: np.ndarray, day: np.ndarray, horizon: int, prior_by_ex: dict) -> dict:
    truth = labels(x_core, y, horizon)
    onehot = np.eye(3)[truth]
    brier = np.sum((prob - onehot) ** 2, axis=1)
    prior = np.asarray([prior_by_ex["sz" if row[EXCHANGE_COL] else "sh"] for row in x_core])
    base = np.sum((prior - onehot) ** 2, axis=1)
    pred = prob.argmax(axis=1)
    bins = []
    confidence = prob.max(axis=1)
    for left, right in ((0, .4), (.4, .5), (.5, .6), (.6, .7), (.7, .8), (.8, 1.001)):
        mask = (confidence >= left) & (confidence < right)
        if mask.any():
            bins.append((int(mask.sum()), float(confidence[mask].mean()), float((pred[mask] == truth[mask]).mean())))
    daily = pd.DataFrame({"day": day.astype(str), "gain": base - brier}).groupby("day").gain.mean().sort_index()
    gains = daily.to_numpy()
    rng = np.random.default_rng(SEED + horizon)
    # Moving 5-session block bootstrap preserves short serial dependence.
    if len(gains) >= 10:
        block, nboot = 5, 2000
        count = int(np.ceil(len(gains) / block))
        starts = rng.integers(0, len(gains), size=(nboot, count))
        indices = ((starts[:, :, None] + np.arange(block)[None, None, :]) % len(gains)).reshape(nboot, -1)[:, :len(gains)]
        low, high = np.quantile(gains[indices].mean(axis=1), [.025, .975])
    else:
        low = high = float("nan")
    up = (prob[:, 2] >= .55) & (prob[:, 2] - prob[:, 0] >= .10)
    down = (prob[:, 0] >= .55) & (prob[:, 0] - prob[:, 2] >= .10)
    emitted = up | down
    direction = np.where(up, 2, np.where(down, 0, 1))
    matched_prior_direction = np.where(prior[:, 2] > prior[:, 0], 2, 0)
    return {
        "n": int(len(y)), "days": int(len(daily)), "brier": float(brier.mean()),
        "prior_brier": float(base.mean()), "brier_improvement_pct": float((1 - brier.mean() / base.mean()) * 100),
        "brier_gain_ci95_block5": [float(low), float(high)],
        "class_accuracy": float((pred == truth).mean()),
        "prior_accuracy": float((prior.argmax(axis=1) == truth).mean()),
        "ece_top_class": float(sum(n * abs(conf - acc) for n, conf, acc in bins) / len(y)),
        "direction": {"n": int(emitted.sum()), "coverage_pct": float(emitted.mean() * 100),
                      "precision": float((direction[emitted] == truth[emitted]).mean()) if emitted.any() else None,
                      "matched_prior_precision": float((matched_prior_direction[emitted] == truth[emitted]).mean()) if emitted.any() else None},
    }


def paired_brier_delta(candidate: np.ndarray, baseline: np.ndarray, y: np.ndarray,
                       x_core: np.ndarray, day: np.ndarray, horizon: int) -> dict:
    truth = labels(x_core, y, horizon)
    onehot = np.eye(3)[truth]
    cand_loss = np.sum((candidate - onehot) ** 2, axis=1)
    base_loss = np.sum((baseline - onehot) ** 2, axis=1)
    # Positive means candidate beats the frozen model. Aggregate to daily paired differences first.
    daily = pd.DataFrame({"day": day.astype(str), "gain": base_loss - cand_loss}).groupby("day").gain.mean().sort_index()
    values = daily.to_numpy()
    rng = np.random.default_rng(SEED + horizon + 9000)
    if len(values) >= 10:
        block, nboot = 5, 2000
        nblocks = int(np.ceil(len(values) / block))
        starts = rng.integers(0, len(values), size=(nboot, nblocks))
        ix = ((starts[:, :, None] + np.arange(block)[None, None, :]) % len(values)).reshape(nboot, -1)[:, :len(values)]
        low, high = np.quantile(values[ix].mean(axis=1), [.025, .975])
    else:
        low = high = float("nan")
    return {"days": int(len(values)), "mean_brier_gain_candidate_vs_frozen": float(values.mean()),
            "block5_ci95": [float(low), float(high)],
            "positive_days_pct": float((values > 0).mean() * 100)}


def main() -> None:
    from sklearn.ensemble import ExtraTreesClassifier

    data = np.load(OUT / "feature_dataset.npz", allow_pickle=False)
    existing = json.loads((OUT / "candidate_model.json").read_text(encoding="utf-8"))
    results = {"experiment": "same-time cross-sectional context ablation",
               "base_feature_version": existing["feature_version"], "market_features": list(MARKET_FEATURES),
               "candidate_only": True, "split_boundaries": existing["boundaries"], "horizons": {}, "context_coverage": {}}
    augmented = {}
    for split in ("train", "calibration", "validation", "test"):
        augmented[split + "_x"], results["context_coverage"][split] = add_market_context(data[split + "_x"], data[split + "_day"])
        print(f"context {split}: {results['context_coverage'][split]}", flush=True)
    for col, horizon in enumerate(HORIZONS):
        started = time.monotonic()
        valid = {split: np.isfinite(data[split + "_y"][:, col]) for split in ("train", "calibration", "validation", "test")}
        train_x = augmented["train_x"][valid["train"]]
        train_y = data["train_y"][valid["train"], col]
        train_day = data["train_day"][valid["train"]]
        train_label = labels(data["train_x"][valid["train"]], train_y, horizon)
        options = dict(n_estimators=32, max_depth=8, min_samples_leaf=350, max_features=.9, n_jobs=4,
                       random_state=SEED + horizon)
        model = ExtraTreesClassifier(**options).fit(train_x, train_label)
        cal_mask = valid["calibration"]
        cal_x = augmented["calibration_x"][cal_mask]
        cal_y = data["calibration_y"][cal_mask, col]
        cal_core = data["calibration_x"][cal_mask]
        cal_label = labels(cal_core, cal_y, horizon)
        prior_by_ex = {}
        for name, flag in (("sh", 0), ("sz", 1)):
            ex_mask = cal_core[:, EXCHANGE_COL] == flag
            prior_by_ex[name] = (np.bincount(cal_label[ex_mask], minlength=3) / ex_mask.sum()).tolist()
        raw_cal = model.predict_proba(cal_x)
        prior_cal = np.asarray([prior_by_ex["sz" if row[EXCHANGE_COL] else "sh"] for row in cal_core])
        onehot_cal = np.eye(3)[cal_label]
        alpha = min((0, .25, .5, .75, 1), key=lambda a: float(np.mean(np.sum((a * raw_cal + (1-a) * prior_cal - onehot_cal) ** 2, axis=1))))
        baseline = existing["horizons"][str(horizon)]
        result_h = {"probability_mix": alpha, "by_split": {}, "candidate_vs_frozen": {}}
        for split in ("validation", "test"):
            mask = valid[split]
            core = data[split + "_x"][mask]
            target = data[split + "_y"][mask, col]
            day = data[split + "_day"][mask]
            ids = data[split + "_code"][mask]
            held = data[split + "_holdout"][mask]
            raw = model.predict_proba(augmented[split + "_x"][mask])
            prior = np.asarray([prior_by_ex["sz" if row[EXCHANGE_COL] else "sh"] for row in core])
            prob = alpha * raw + (1-alpha) * prior
            result_h["by_split"][split] = {"all": brier_stats(prob, target, core, day, horizon, prior_by_ex)}
            base_prob = calibrated_values(baseline, core)[1]
            result_h["candidate_vs_frozen"][split] = {"all": paired_brier_delta(prob, base_prob, target, core, day, horizon)}
            if split == "test":
                for label, submask in (("seen_stocks", ~held), ("unseen_stocks", held),
                                       ("shanghai", core[:, EXCHANGE_COL] == 0),
                                       ("shenzhen", core[:, EXCHANGE_COL] == 1)):
                    result_h["by_split"][split][label] = brier_stats(prob[submask], target[submask], core[submask], day[submask], horizon, prior_by_ex)
                    result_h["candidate_vs_frozen"][split][label] = paired_brier_delta(prob[submask], base_prob[submask], target[submask], core[submask], day[submask], horizon)
        # Add same-horizon baseline model's evaluation on the exact rows.
        result_h["baseline"] = {}
        for split in ("validation", "test"):
            mask = valid[split]
            core = data[split + "_x"][mask]
            target = data[split + "_y"][mask, col]
            day = data[split + "_day"][mask]
            ids = data[split + "_code"][mask]
            held = data[split + "_holdout"][mask]
            _, prob, _ = calibrated_values(baseline, core)
            result_h["baseline"][split] = {"all": brier_stats(prob, target, core, day, horizon, baseline["prior_by_exchange"])}
            if split == "test":
                for label, submask in (("unseen_stocks", held), ("shanghai", core[:, EXCHANGE_COL] == 0),
                                       ("shenzhen", core[:, EXCHANGE_COL] == 1)):
                    result_h["baseline"][split][label] = brier_stats(prob[submask], target[submask], core[submask], day[submask], horizon, baseline["prior_by_exchange"])
        results["horizons"][str(horizon)] = result_h
        write_json(RESULT / "market_context_ablation.json", results)
        print(f"horizon {horizon} done in {time.monotonic()-started:.1f}s", flush=True)
    results["conclusion"] = "Exploratory only. Do not deploy unless both validation and final-time/unseen-stock Brier gains, calibration, and direction coverage beat the frozen baseline under predeclared gates."
    write_json(RESULT / "market_context_ablation.json", results)
    write_markdown(RESULT / "report.md", results)
    print(f"wrote {RESULT / 'report.md'}", flush=True)


def write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def write_markdown(path: Path, obj: dict) -> None:
    lines = ["# 同时点横截面特征消融（研究候选）", "", "未修改线上模型。特征：" + "、".join(MARKET_FEATURES) + "。训练、校准、验证、最终时间留出和未见股票使用冻结数据切分。Brier配对增益为‘冻结模型损失 - 候选损失’，正数才表示候选优于旧模型。", "",
             "| 周期 | 分区 | 样本 | 候选相对先验改善 | 配对Brier增益 | 配对95%区间 | 正增益日期 | 候选准确率 | 旧模型准确率 | 候选ECE |", "|---|---|---:|---:|---:|---|---:|---:|---:|---:|"]
    for horizon, h in obj["horizons"].items():
        for split in ("validation", "test"):
            groups = ("all", "unseen_stocks") if split == "test" else ("all",)
            for group in groups:
                candidate = h["by_split"][split][group]
                baseline = h["baseline"][split][group]
                ci = candidate["brier_gain_ci95_block5"]
                delta = h["candidate_vs_frozen"][split][group]
                lines.append(f"| +{horizon}m | {split}/{group} | {candidate['n']} | {candidate['brier_improvement_pct']:.3f}% | {delta['mean_brier_gain_candidate_vs_frozen']:.6f} | [{delta['block5_ci95'][0]:.6f}, {delta['block5_ci95'][1]:.6f}] | {delta['positive_days_pct']:.1f}% | {candidate['class_accuracy']:.3%} | {baseline['class_accuracy']:.3%} | {candidate['ece_top_class']:.4f} |")
    lines += ["", "## 同时点横截面覆盖", ""]
    for split, value in obj["context_coverage"].items():
        lines.append(f"- {split}: {value['fraction_slots_with_10plus_names']:.1%} 的日内时间槽含至少10只抽样股票；每槽样本数中位数 {value['median_names_per_day_slot']:.0f}。")
    lines += ["", "## 使用边界", "", "这是一次离线消融；统计收益不是交易盈利，分区测试在此前模型研究中已被查看，属于回溯开发证据而非盲测。候选需在验证期、最终时间留出期和整股留出子集一致优于冻结基线，且需进一步跨日、跨市场状态前瞻验证。"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
