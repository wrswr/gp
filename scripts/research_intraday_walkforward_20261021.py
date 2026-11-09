"""Exploratory, historical-only expanding-window test for the 5m probability model.

The dataset and all reported periods have already been inspected elsewhere in
the project. This script therefore creates retrospective diagnostics, never a
new blind/independent test and never writes to the serving model.

Protocol frozen for this run (before this script is executed):
* universe: the 292 non-stock-holdout main-board names in the existing feature set
* primary horizon: +5 minutes; +15/+30/+60 are secondary and reported separately
* model: the production candidate's fixed ExtraTrees family/configuration
* calibration: exchange-specific class prior and a 5-point prior/model mixture;
  mixture chosen by calibration Brier only
* baseline: exchange-specific class frequency estimated on that fold's calibration
* folds: four sequential, non-overlapping test windows; each uses only earlier
  dates for fitting/calibration. Hyperparameters/thresholds are not searched.
* inference: Brier/log loss/accuracy, per-exchange metrics, and paired daily
  Brier/accuracy gain with a circular 3-session block bootstrap.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
from sklearn.ensemble import ExtraTreesClassifier

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "runtime/research/intraday_calibration_v2"
OUT_DIR = ROOT / "runtime/research/intraday_walkforward_20261021"
OUT_DIR.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT))
from analysis.intraday_calibrated_model import FEATURES, HORIZONS, neutral_band  # noqa: E402

SEED = 20261021
ALPHAS = (0.0, 0.25, 0.5, 0.75, 1.0)
FOLDS = (
    {"name": "wf1_spring", "train_end": "2026-02-27", "cal_start": "2026-03-02", "cal_end": "2026-03-27", "test_start": "2026-03-30", "test_end": "2026-04-24"},
    {"name": "wf2_early_summer", "train_end": "2026-05-29", "cal_start": "2026-06-01", "cal_end": "2026-06-26", "test_start": "2026-06-29", "test_end": "2026-07-17"},
    {"name": "wf3_summer", "train_end": "2026-07-17", "cal_start": "2026-07-20", "cal_end": "2026-08-14", "test_start": "2026-08-17", "test_end": "2026-08-31"},
    {"name": "wf4_autumn", "train_end": "2026-08-31", "cal_start": "2026-09-01", "cal_end": "2026-09-30", "test_start": "2026-10-08", "test_end": "2026-10-19"},
)


def labels(x: np.ndarray, y: np.ndarray, horizon: int) -> np.ndarray:
    band = neutral_band(x, horizon)
    return np.where(y > band, 2, np.where(y < -band, 0, 1)).astype(np.int8)


def metrics(p: np.ndarray, truth: np.ndarray) -> dict:
    onehot = np.eye(3, dtype=np.float64)[truth]
    loss = np.maximum(p[np.arange(len(truth)), truth], 1e-12)
    predicted = p.argmax(axis=1)
    class_ids = {"down": 0, "neutral": 1, "up": 2}
    recalls = {name: float(((predicted == idx) & (truth == idx)).sum() / max(1, (truth == idx).sum()))
               for name, idx in class_ids.items()}
    balanced = float(np.mean([recalls[name] for name, idx in class_ids.items() if np.any(truth == idx)]))
    confidence, correct = p.max(axis=1), (predicted == truth).astype(float)
    bins = []
    for left, right in ((0.0, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 0.8), (0.8, 1.000001)):
        mask = (confidence >= left) & (confidence < right)
        if mask.any():
            bins.append({"left": left, "right": right, "n": int(mask.sum()),
                         "mean_confidence": float(confidence[mask].mean()),
                         "observed_accuracy": float(correct[mask].mean())})
    ece = sum(row["n"] * abs(row["mean_confidence"] - row["observed_accuracy"]) for row in bins) / len(truth)
    class_bins, class_ece = {}, {}
    probability_edges = np.linspace(0, 1, 6)
    for name, idx in class_ids.items():
        actual = (truth == idx).astype(float)
        rows = []
        for left, right in zip(probability_edges[:-1], probability_edges[1:]):
            mask = (p[:, idx] >= left) & (p[:, idx] < right if right < 1 else p[:, idx] <= right)
            if mask.any():
                rows.append({"left": float(left), "right": float(right), "n": int(mask.sum()),
                             "mean_probability": float(p[mask, idx].mean()),
                             "observed_frequency": float(actual[mask].mean())})
        class_bins[name] = rows
        class_ece[name] = float(sum(row["n"] * abs(row["mean_probability"] - row["observed_frequency"]) for row in rows) / len(truth))
    directional = predicted != 1
    directional_targets = truth != 1
    confusion = np.bincount(truth * 3 + predicted, minlength=9).reshape(3, 3)
    return {
        "n": int(len(truth)),
        "brier": float(np.square(p - onehot).sum(axis=1).mean()),
        "log_loss": float(-np.log(loss).mean()),
        "accuracy": float((predicted == truth).mean()),
        "balanced_accuracy": balanced,
        "class_recall_down_neutral_up": recalls,
        "top_class_ece": float(ece),
        "top_class_reliability_bins": bins,
        "classwise_ece": class_ece,
        "classwise_reliability_bins": class_bins,
        "confusion_matrix_actual_rows_predicted_columns": confusion.tolist(),
        "direction_prediction_count": int(directional.sum()),
        "direction_correct_count": int(((predicted == truth) & directional).sum()),
        "non_neutral_target_count": int(directional_targets.sum()),
        "direction_non_neutral_target_count": int((directional & directional_targets).sum()),
        "direction_non_neutral_hit_count": int(((predicted == truth) & directional & directional_targets).sum()),
        "direction_coverage": float(directional.mean()),
        "direction_precision_including_neutral_targets": float((predicted[directional] == truth[directional]).mean()) if directional.any() else None,
        "direction_hit_on_non_neutral_targets": float((predicted[directional & directional_targets] == truth[directional & directional_targets]).mean()) if (directional & directional_targets).any() else None,
        "direction_coverage_on_non_neutral_targets": float((directional & directional_targets).sum() / max(1, directional_targets.sum())),
        "observed_class_share_down_neutral_up": np.bincount(truth, minlength=3).astype(float).__truediv__(len(truth)).tolist(),
        "predicted_class_share_down_neutral_up": np.bincount(predicted, minlength=3).astype(float).__truediv__(len(truth)).tolist(),
    }


def label_metrics(predicted: np.ndarray, truth: np.ndarray) -> dict:
    class_ids = {"down": 0, "neutral": 1, "up": 2}
    recalls = {name: float(((predicted == idx) & (truth == idx)).sum() / max(1, (truth == idx).sum()))
               for name, idx in class_ids.items()}
    present = [recalls[name] for name, idx in class_ids.items() if np.any(truth == idx)]
    directional = predicted != 1
    non_neutral = truth != 1
    confusion = np.bincount(truth * 3 + predicted, minlength=9).reshape(3, 3)
    return {
        "n": int(len(truth)), "accuracy": float((predicted == truth).mean()),
        "balanced_accuracy": float(np.mean(present)), "class_recall_down_neutral_up": recalls,
        "confusion_matrix_actual_rows_predicted_columns": confusion.tolist(),
        "direction_prediction_count": int(directional.sum()),
        "direction_correct_count": int(((predicted == truth) & directional).sum()),
        "non_neutral_target_count": int(non_neutral.sum()),
        "direction_non_neutral_target_count": int((directional & non_neutral).sum()),
        "direction_non_neutral_hit_count": int(((predicted == truth) & directional & non_neutral).sum()),
        "predicted_class_share_down_neutral_up": np.bincount(predicted, minlength=3).astype(float).__truediv__(len(truth)).tolist(),
        "direction_coverage": float(directional.mean()),
        "direction_precision_including_neutral_targets": float((predicted[directional] == truth[directional]).mean()) if directional.any() else None,
        "direction_hit_on_non_neutral_targets": float((predicted[directional & non_neutral] == truth[directional & non_neutral]).mean()) if (directional & non_neutral).any() else None,
        "direction_coverage_on_non_neutral_targets": float((directional & non_neutral).sum() / max(1, non_neutral.sum())),
    }


def daily_block_ci(day: np.ndarray, gain: np.ndarray, seed: int, metric_name: str = "brier") -> dict:
    names = np.unique(day.astype(str))
    daily = np.asarray([gain[day.astype(str) == name].mean() for name in names], dtype=float)
    mean_key = f"mean_daily_{metric_name}_gain"
    if len(daily) < 10:
        return {"days": int(len(daily)), mean_key: float(daily.mean()) if len(daily) else None,
                "block3_ci95": None, "reason": "fewer than 10 test sessions",
                "daily_gain_by_session": [{"day": str(d), "gain": float(g), "n_predictions": int(np.sum(day.astype(str) == d))} for d, g in zip(np.unique(day.astype(str)), daily)]}
    rng = np.random.default_rng(seed)
    block, nboot = 3, 5000
    nblocks = int(np.ceil(len(daily) / block))
    starts = rng.integers(0, len(daily), size=(nboot, nblocks))
    ix = ((starts[:, :, None] + np.arange(block)[None, None, :]) % len(daily)).reshape(nboot, -1)[:, :len(daily)]
    low, high = np.quantile(daily[ix].mean(axis=1), [0.025, 0.975])
    return {"days": int(len(daily)), mean_key: float(daily.mean()),
            "block3_ci95": [float(low), float(high)], "positive_day_pct": float((daily > 0).mean() * 100),
            "daily_gain_by_session": [{"day": str(d), "gain": float(g), "n_predictions": int(np.sum(day.astype(str) == d))} for d, g in zip(names, daily)]}


def pooled_reliability_ece(rows: list[dict], metric: str, class_name: str | None = None) -> float:
    """Recompute ECE from same-edge bins pooled across folds."""
    aggregate: dict[tuple[float, float], list[float]] = {}
    for row in rows:
        item = row["all"][metric]
        bins = item["top_class_reliability_bins"] if class_name is None else item["classwise_reliability_bins"][class_name]
        for bucket in bins:
            key = (float(bucket["left"]), float(bucket["right"]))
            stat = aggregate.setdefault(key, [0.0, 0.0, 0.0])
            stat[0] += bucket["n"]
            if class_name is None:
                stat[1] += bucket["mean_confidence"] * bucket["n"]
                stat[2] += bucket["observed_accuracy"] * bucket["n"]
            else:
                stat[1] += bucket["mean_probability"] * bucket["n"]
                stat[2] += bucket["observed_frequency"] * bucket["n"]
    total = sum(value[0] for value in aggregate.values())
    return sum(count * abs(mean_probability / count - observed / count)
               for count, mean_probability, observed in aggregate.values()) / total if total else 0.0


def stratified_daily_block_summary(daily_by_fold: list[list[float]], seed: int) -> dict:
    values = [value for fold_values in daily_by_fold for value in fold_values]
    if not values:
        return {"sessions": 0, "mean_daily_gain": None, "block3_ci95": None, "positive_session_pct": None}
    rng = np.random.default_rng(seed)
    draws = np.empty(5000, dtype=float)
    for rep in range(len(draws)):
        sample = []
        for fold_values in daily_by_fold:
            count = len(fold_values)
            if not count:
                continue
            nblocks = int(np.ceil(count / 3))
            starts = rng.integers(0, count, size=nblocks)
            ix = ((starts[:, None] + np.arange(3)[None, :]) % count).reshape(-1)[:count]
            sample.extend(np.asarray(fold_values)[ix].tolist())
        draws[rep] = float(np.mean(sample)) if sample else np.nan
    low, high = np.nanquantile(draws, [.025, .975])
    return {"sessions": len(values), "mean_daily_gain": float(np.mean(values)),
            "block3_ci95": [float(low), float(high)],
            "positive_session_pct": float(np.mean(np.asarray(values) > 0) * 100)}


def pooled_summary(folds: dict, horizon: int) -> dict:
    """Pool mutually exclusive test dates; resample 3-session blocks within folds."""
    rows = [f["horizons"][str(horizon)] for f in folds.values()
            if f["horizons"].get(str(horizon), {}).get("status") == "scored"]
    n = sum(r["all"]["candidate"]["n"] for r in rows)
    metric_keys = ("brier", "log_loss")
    def weighted(rows_for_metric: list[dict], key: str) -> float | None:
        valid = [(r[key], r["n"]) for r in rows_for_metric if r.get(key) is not None]
        return sum(value * count for value, count in valid) / sum(count for _, count in valid) if valid else None
    def confusion_summary(items: list[dict]) -> dict:
        matrix = sum((np.asarray(item["confusion_matrix_actual_rows_predicted_columns"], dtype=np.int64) for item in items), np.zeros((3, 3), dtype=np.int64))
        total = int(matrix.sum())
        recalls = {name: float(matrix[idx, idx] / matrix[idx].sum()) if matrix[idx].sum() else 0.0
                   for name, idx in (("down", 0), ("neutral", 1), ("up", 2))}
        actual_directional = int(matrix[[0, 2], :].sum())
        predicted_directional = int(matrix[:, [0, 2]].sum())
        correct_directional = int(matrix[0, 0] + matrix[2, 2])
        directional_on_directional = int(matrix[np.ix_([0, 2], [0, 2])].sum())
        return {"n": total, "accuracy": float(np.trace(matrix) / total),
                "balanced_accuracy": float(np.mean([recalls[name] for name, idx in (("down", 0), ("neutral", 1), ("up", 2)) if matrix[idx].sum()])),
                "class_recall_down_neutral_up": recalls,
                "direction_prediction_count": predicted_directional,
                "direction_correct_count": correct_directional,
                "non_neutral_target_count": actual_directional,
                "direction_non_neutral_target_count": directional_on_directional,
                "direction_non_neutral_hit_count": correct_directional,
                "direction_coverage": predicted_directional / total,
                "direction_precision_including_neutral_targets": correct_directional / predicted_directional if predicted_directional else None,
                "direction_hit_on_non_neutral_targets": correct_directional / directional_on_directional if directional_on_directional else None,
                "direction_coverage_on_non_neutral_targets": directional_on_directional / actual_directional if actual_directional else None,
                "confusion_matrix_actual_rows_predicted_columns": matrix.tolist()}
    cand_items = [r["all"]["candidate"] for r in rows]
    base_items = [r["all"]["baseline"] for r in rows]
    naive_items = [r["naive_momentum"] for r in rows]
    cand = confusion_summary(cand_items)
    base = confusion_summary(base_items)
    naive = confusion_summary(naive_items)
    for key in metric_keys:
        cand[key] = weighted(cand_items, key)
        base[key] = weighted(base_items, key)
    for item, name in ((cand, "candidate"), (base, "baseline")):
        item["top_class_ece"] = pooled_reliability_ece(rows, name)
    classwise = {}
    for name in ("down", "neutral", "up"):
        classwise[name] = {
            "candidate_ece": pooled_reliability_ece(rows, "candidate", name),
            "baseline_ece": pooled_reliability_ece(rows, "baseline", name),
        }
    daily_by_fold = [[x["gain"] for x in r["paired_daily_brier_gain_ci"]["daily_gain_by_session"]] for r in rows]
    daily_accuracy_by_fold = [[x["gain"] for x in r["paired_daily_accuracy_gain_candidate_vs_naive_ci"]["daily_gain_by_session"]] for r in rows]
    all_daily = [g for values in daily_by_fold for g in values]
    daily_counts = [x["n_predictions"] for r in rows for x in r["paired_daily_brier_gain_ci"]["daily_gain_by_session"]]
    rng = np.random.default_rng(SEED + horizon + 90000)
    draws = np.empty(5000, dtype=float)
    for rep in range(len(draws)):
        sample = []
        for values in daily_by_fold:
            count, block = len(values), 3
            if not count:
                continue
            nblocks = int(np.ceil(count / block))
            starts = rng.integers(0, count, size=nblocks)
            ix = ((starts[:, None] + np.arange(block)[None, :]) % count).reshape(-1)[:count]
            sample.extend(np.asarray(values)[ix].tolist())
        draws[rep] = float(np.mean(sample)) if sample else np.nan
    low, high = np.nanquantile(draws, [.025, .975])
    accuracy_gain = stratified_daily_block_summary(daily_accuracy_by_fold, SEED + horizon + 100000)
    return {"candidate": cand, "baseline": base, "naive_momentum": naive, "classwise_ece": classwise, "test_sessions": len(all_daily),
            "daily_prediction_count_min_median_max": [int(min(daily_counts)), int(np.median(daily_counts)), int(max(daily_counts))],
            "mean_daily_brier_gain": float(np.mean(all_daily)), "block3_stratified_ci95": [float(low), float(high)],
            "candidate_vs_momentum_daily_accuracy_gain": accuracy_gain,
            "positive_test_session_pct": float(np.mean(np.asarray(all_daily) > 0) * 100),
            "brier_improvement_pct": float((1 - cand["brier"] / base["brier"]) * 100)}


def aligned_proba(model: ExtraTreesClassifier, x: np.ndarray) -> np.ndarray:
    raw = model.predict_proba(x)
    out = np.zeros((len(x), 3), dtype=float)
    out[:, model.classes_.astype(int)] = raw
    return out


def main() -> None:
    data = np.load(DATA_DIR / "feature_dataset.npz", allow_pickle=False)
    model_file = ROOT / "runtime/models/intraday/mainboard_v2.json"
    prod_hash = hashlib.sha256(model_file.read_bytes()).hexdigest()
    chunks: dict[str, list[np.ndarray]] = {k: [] for k in ("x", "y", "day", "code", "holdout")}
    for split in ("train", "calibration", "validation", "test"):
        for key in chunks:
            chunks[key].append(data[f"{split}_{key}"])
    all_data = {key: np.concatenate(value) for key, value in chunks.items()}
    # The historical time folds use the same 292 names that were eligible for
    # training/calibration/validation, avoiding accidental stock leakage.
    eligible_stock = ~all_data["holdout"]
    x_all, y_all = all_data["x"][eligible_stock], all_data["y"][eligible_stock]
    day_all, code_all = all_data["day"][eligible_stock].astype(str), all_data["code"][eligible_stock]
    exchange_col = FEATURES.index("shenzhen")
    result = {
        "experiment": "expanding-window chronological replay; retrospective exploratory only",
        "created_at_local": "2026-10-21",
        "candidate_only": True,
        "live_data_used": False,
        "production_model_changed": False,
        "production_model_sha256_before": prod_hash,
        "production_model_sha256_after": None,
        "universe": {"non_holdout_stocks": int(len(np.unique(code_all))), "rows": int(len(x_all)),
                     "start": str(sorted(set(day_all))[0]), "end": str(sorted(set(day_all))[-1])},
        "protocol": {"primary_horizon_minutes": 5, "secondary_horizons_minutes": list(HORIZONS[1:]),
                     "classifier": "ExtraTreesClassifier(n_estimators=32,max_depth=8,min_samples_leaf=350,max_features=.9)",
                     "calibration": "exchange-specific class prior; fixed alpha grid {0,.25,.5,.75,1} selected by calibration Brier",
                     "baseline": "exchange-specific class frequency from calibration window",
                     "ci": "circular 3-trading-session moving-block bootstrap separately within each fold, 5,000 replicates, fixed seed",
                     "limitations": ["all historical dates were previously inspected in project; this is not blind OOS",
                                     "one-year sample, only 292 non-holdout surviving names; no delisted security reconstruction",
                                     "sample rows were deterministically capped per stock/split by the upstream research dataset",
                                     "no transaction costs or executable strategy return is tested"]},
        "folds": {},
    }

    total_start = time.monotonic()
    for fold_i, fold in enumerate(FOLDS):
        fold_result = {**fold, "horizons": {}}
        train_mask = day_all <= fold["train_end"]
        cal_mask = (day_all >= fold["cal_start"]) & (day_all <= fold["cal_end"])
        test_mask = (day_all >= fold["test_start"]) & (day_all <= fold["test_end"])
        fold_result["sessions"] = {name: int(len(np.unique(day_all[mask]))) for name, mask in
                                   (("train", train_mask), ("calibration", cal_mask), ("test", test_mask))}
        for horizon in HORIZONS:
            j = HORIZONS.index(horizon)
            vm_train = train_mask & np.isfinite(y_all[:, j])
            vm_cal = cal_mask & np.isfinite(y_all[:, j])
            vm_test = test_mask & np.isfinite(y_all[:, j])
            xt, yt = x_all[vm_train], labels(x_all[vm_train], y_all[vm_train, j], horizon)
            xc, yc = x_all[vm_cal], labels(x_all[vm_cal], y_all[vm_cal, j], horizon)
            xe, ye = x_all[vm_test], labels(x_all[vm_test], y_all[vm_test, j], horizon)
            de = day_all[vm_test]
            if min(len(xt), len(xc), len(xe)) == 0:
                fold_result["horizons"][str(horizon)] = {"status": "insufficient_rows", "n_train": len(xt), "n_cal": len(xc), "n_test": len(xe)}
                continue
            prior_by_exchange = {}
            for exchange, flag in (("sh", 0), ("sz", 1)):
                m = xc[:, exchange_col] == flag
                if not m.any():
                    raise RuntimeError(f"{fold['name']} {horizon}m missing {exchange} calibration rows")
                prior_by_exchange[exchange] = (np.bincount(yc[m], minlength=3) / m.sum()).tolist()
            opts = dict(n_estimators=32, max_depth=8, min_samples_leaf=350, max_features=0.9,
                        n_jobs=4, random_state=SEED + 101 * fold_i + horizon)
            started = time.monotonic()
            estimator = ExtraTreesClassifier(**opts).fit(xt, yt)
            pc_raw = aligned_proba(estimator, xc)
            prior_c = np.asarray([prior_by_exchange["sz" if row[exchange_col] else "sh"] for row in xc])
            onehot_c = np.eye(3)[yc]
            alpha = min(ALPHAS, key=lambda a: float(np.square(a * pc_raw + (1 - a) * prior_c - onehot_c).sum(axis=1).mean()))
            pe_raw = aligned_proba(estimator, xe)
            prior_e = np.asarray([prior_by_exchange["sz" if row[exchange_col] else "sh"] for row in xe])
            pe = alpha * pe_raw + (1 - alpha) * prior_e
            h_result = {"status": "scored", "alpha": alpha, "n_train": int(len(xt)), "n_calibration": int(len(xc)),
                        "n_test": int(len(xe)), "test_sessions": int(len(np.unique(de))),
                        "n_test_stocks": int(len(np.unique(code_all[vm_test]))),
                        "by_exchange": {}, "fit_seconds": round(time.monotonic() - started, 2)}
            h_result["all"] = {"candidate": metrics(pe, ye), "baseline": metrics(prior_e, ye)}
            ret1 = xe[:, FEATURES.index("return_1")]
            band = neutral_band(xe, horizon)
            naive_prediction = np.where(ret1 > band, 2, np.where(ret1 < -band, 0, 1)).astype(np.int8)
            h_result["naive_momentum"] = label_metrics(naive_prediction, ye)
            truth_oh = np.eye(3)[ye]
            candidate_loss = np.square(pe - truth_oh).sum(axis=1)
            baseline_loss = np.square(prior_e - truth_oh).sum(axis=1)
            h_result["paired_daily_brier_gain_ci"] = daily_block_ci(de, baseline_loss - candidate_loss, SEED + fold_i * 100 + horizon)
            candidate_correct = (pe.argmax(axis=1) == ye).astype(float)
            naive_correct = (naive_prediction == ye).astype(float)
            h_result["paired_daily_accuracy_gain_candidate_vs_naive_ci"] = daily_block_ci(
                de, candidate_correct - naive_correct, SEED + fold_i * 100 + horizon + 50000, "accuracy")
            for exchange, flag in (("sh", 0), ("sz", 1)):
                m = xe[:, exchange_col] == flag
                h_result["by_exchange"][exchange] = {"candidate": metrics(pe[m], ye[m]), "baseline": metrics(prior_e[m], ye[m]),
                                                       "naive_momentum": label_metrics(naive_prediction[m], ye[m]),
                                                       "n_test_stocks": int(len(np.unique(code_all[vm_test][m])))}
            fold_result["horizons"][str(horizon)] = h_result
            print(f"{fold['name']} +{horizon}m alpha={alpha:g} test={len(xe)} sessions={h_result['test_sessions']} "
                  f"Brier {h_result['all']['candidate']['brier']:.5f} vs {h_result['all']['baseline']['brier']:.5f}", flush=True)
        result["folds"][fold["name"]] = fold_result
    result["pooled_by_horizon"] = {str(h): pooled_summary(result["folds"], h) for h in HORIZONS}
    result["runtime_seconds"] = round(time.monotonic() - total_start, 2)
    result["production_model_sha256_after"] = hashlib.sha256(model_file.read_bytes()).hexdigest()
    result["production_model_unchanged"] = result["production_model_sha256_before"] == result["production_model_sha256_after"]
    (OUT_DIR / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    lines = ["# 沪深主板五分钟概率模型：历史扩展窗口回放（研究候选）", "",
             "**性质：已查看历史数据上的探索性回放，不是新盲测或独立样本外验收。** 本实验只读既有历史特征集，不访问实时行情，不改生产模型。研究协议与窗口在本次运行前固定；这些日期已被项目历史实验看过，不能因扩展窗口形式而重新称作盲测。", "",
             f"- 历史集：{result['universe']['non_holdout_stocks']} 只沪深主板非股票留出证券，{result['universe']['rows']:,} 个抽样特征行，{result['universe']['start']} 至 {result['universe']['end']}。", "- 候选：每周期单独拟合固定 ExtraTrees 分类器；只在对应校准窗口按交易所估计类别频率，并用固定 α 网格 {0, .25, .5, .75, 1} 选择 Brier 最低混合。未搜树参数、阈值或其他模型。", "- 概率基准：校准窗口按沪/深分别估计的固定三类频率，测试期不更新。方向参考另含固定规则的最近一根 5 分钟动量基线（return_1 相对同一中性带分类），不按测试表现调阈值。", "- +5分钟为主目标；+15/+30/+60分钟为独立次要目标，不用结果挑选周期。", "- 生产模型 SHA-256 前后相同：`" + result['production_model_sha256_after'] + "`。线上模型未改变。", "", "## 扩展窗口时间边界", "", "| 窗口 | 训练截止 | 校准日期 | 测试日期 | 训练/校准/测试行数 | 测试证券 | 测试交易日 |", "|---|---|---|---|---:|---:|---:|"]
    for fold in result["folds"].values():
        h5 = fold["horizons"].get("5", {})
        if h5.get("status") == "scored":
            stock_count = h5["n_test_stocks"]
            n_train, n_cal, n_test = h5["n_train"], h5["n_calibration"], h5["n_test"]
        else:
            stock_count = 0
            n_train = n_cal = n_test = 0
        lines.append(f"| {fold['name']} | ≤{fold['train_end']} | {fold['cal_start']} 至 {fold['cal_end']} | {fold['test_start']} 至 {fold['test_end']} | {n_train:,}/{n_cal:,}/{n_test:,}（+5m） | {stock_count} | {fold['sessions']['test']} |")
    lines += ["", "切分顺序是时间扩展：训练只早于校准，校准只早于测试；同一目标标签不跨日、不跨收盘。wf1 位于原始开发训练期，wf2 位于原始校准期，wf3 位于原始验证期，wf4 位于原始年度测试期；这些都已看过。", "", "## 逐窗口结果", "", "三分类 Brier 定义为每个预测行对下跌/中性/上涨三个类别的平方误差求和，再对预测行取平均；范围为0到2，越低越好。日级增益为频率基准损失减候选损失，正值代表候选概率误差更低；区间按各折交易日序列分别循环抽取3日移动块，再分层合并。循环边界会把该折最后与最早交易日视为可衔接，是 bootstrap 假设。行样本含同日相邻且互相重叠的预测，不能按行数当独立证据。", "", "| 窗口 | 周期 | 日数 | 行数 | α | Brier 候选/频率基准 | 日级增益[95%块区间] | 准确率 候选/基准 | 平衡准确率 候选/基准 | 候选 vs 最近动量准确率 |", "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|"]
    for fold in result["folds"].values():
        for horizon in HORIZONS:
            h = fold["horizons"].get(str(horizon), {})
            if h.get("status") != "scored":
                lines.append(f"| {fold['name']} | +{horizon}m | — | — | — | — | — | — | — | — | — |")
                continue
            cand, base, ci = h["all"]["candidate"], h["all"]["baseline"], h["paired_daily_brier_gain_ci"]
            interval = "不足10日" if ci["block3_ci95"] is None else f"[{ci['block3_ci95'][0]:+.5f}, {ci['block3_ci95'][1]:+.5f}]"
            naive = h["naive_momentum"]
            lines.append(f"| {fold['name']} | +{horizon}m | {h['test_sessions']} | {cand['n']:,} | {h['alpha']:.2f} | {cand['brier']:.5f}/{base['brier']:.5f} | {ci['mean_daily_brier_gain']:+.5f} {interval} | {cand['accuracy']:.2%}/{base['accuracy']:.2%} | {cand['balanced_accuracy']:.2%}/{base['balanced_accuracy']:.2%} | {cand['accuracy']:.2%}/{naive['accuracy']:.2%} |")
    lines += ["", "## Disjoint-window pooled summary (historical, not blind)", "", "测试日期互不重叠。概率误差按样本合并；准确率从累计混淆矩阵计算，方向精确率按实际预测方向的信号数作分母，平衡准确率按汇总后的每类召回计算。ECE 从各窗口相同概率分箱重新合并。置信区间在窗口内按交易日分别做3日块抽样。不能把同一天数千个相邻预测当成数千个独立样本。每日有效预测数的最小/中位/最大值也列出。", "", "| 周期 | 测试日 | 样本 | 每日有效预测数 min/med/max | Brier 候选/基准 | Brier相对改善 | 日级增益[分层3日块95%区间] | 正增益日 | 准确率 候选/频率/动量 | 平衡准确率 候选/频率/动量 | 候选减动量准确率差[95%区间] |", "|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---|"]
    for horizon in HORIZONS:
        p = result["pooled_by_horizon"][str(horizon)]
        cand, base, naive = p["candidate"], p["baseline"], p["naive_momentum"]
        interval = p["block3_stratified_ci95"]
        accuracy_gain = p["candidate_vs_momentum_daily_accuracy_gain"]
        acc_ci = accuracy_gain["block3_ci95"]
        acc_ci_text = "不足10日" if acc_ci is None else f"[{acc_ci[0]*100:+.2f}, {acc_ci[1]*100:+.2f}] 个百分点"
        lines.append(f"| +{horizon}m | {p['test_sessions']} | {cand['n']:,} | {p['daily_prediction_count_min_median_max'][0]}/{p['daily_prediction_count_min_median_max'][1]}/{p['daily_prediction_count_min_median_max'][2]} | {cand['brier']:.5f}/{base['brier']:.5f} | {p['brier_improvement_pct']:.2f}% | {p['mean_daily_brier_gain']:+.5f} [{interval[0]:+.5f}, {interval[1]:+.5f}] | {p['positive_test_session_pct']:.1f}% | {cand['accuracy']:.2%}/{base['accuracy']:.2%}/{naive['accuracy']:.2%} | {cand['balanced_accuracy']:.2%}/{base['balanced_accuracy']:.2%}/{naive['balanced_accuracy']:.2%} | {accuracy_gain['mean_daily_gain']*100:+.2f}pp {acc_ci_text} |")
    lines += ["", "## Probability calibration and direction are separate outputs", "", "`results.json` 为每个窗口、期限保存逐类 recall、预测/实际类别占比、top-class可靠性分箱和 one-vs-rest逐类可靠性分箱。下表 ECE 由相同概率边界的分箱合并后重算（越小越好，仅诊断；小样本分箱仍不稳定）。非中性命中只在实际结果为涨/跌的子集内计算，因此必须同时看覆盖率，不能单独当作方向准确率。", "", "| 周期 | 下跌 ECE 候选/基准 | 中性 ECE 候选/基准 | 上涨 ECE 候选/基准 | top-class ECE 候选/基准 | 方向覆盖 候选/频率/动量 | 方向信号命中(中性算错) 候选/频率/动量 | 仅实际非中性目标命中 候选/频率/动量 | 非中性目标覆盖 候选/频率/动量 |", "|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for horizon in HORIZONS:
        p = result["pooled_by_horizon"][str(horizon)]
        ece = p["classwise_ece"]
        cand, base, naive = p["candidate"], p["baseline"], p["naive_momentum"]
        def pct(value): return "—" if value is None else f"{value:.2%}"
        lines.append(f"| +{horizon}m | {ece['down']['candidate_ece']:.3f}/{ece['down']['baseline_ece']:.3f} | {ece['neutral']['candidate_ece']:.3f}/{ece['neutral']['baseline_ece']:.3f} | {ece['up']['candidate_ece']:.3f}/{ece['up']['baseline_ece']:.3f} | {cand['top_class_ece']:.3f}/{base['top_class_ece']:.3f} | {pct(cand['direction_coverage'])}/{pct(base['direction_coverage'])}/{pct(naive['direction_coverage'])} | {pct(cand['direction_precision_including_neutral_targets'])}/{pct(base['direction_precision_including_neutral_targets'])}/{pct(naive['direction_precision_including_neutral_targets'])} | {pct(cand['direction_hit_on_non_neutral_targets'])}/{pct(base['direction_hit_on_non_neutral_targets'])}/{pct(naive['direction_hit_on_non_neutral_targets'])} | {pct(cand['direction_coverage_on_non_neutral_targets'])}/{pct(base['direction_coverage_on_non_neutral_targets'])}/{pct(naive['direction_coverage_on_non_neutral_targets'])} |")
    lines += ["", "方向信号命中把预测涨/跌但真实结果中性的情况算作未命中；‘仅实际非中性目标命中’只在实际涨/跌样本内计算，不能代表所有目标的方向命中。所有方向统计均未扣交易成本；最近动量只有类别预测，没有概率分数，不将其放入 Brier 或 ECE 对比。", "", "## +5分钟沪深分组", "", "| 窗口 | 市场 | 样本 | 股票数 | 候选/频率基准 Brier | 准确率 候选/基准/最近动量 | 平衡准确率 候选/基准/最近动量 |", "|---|---|---:|---:|---:|---:|---:|"]
    for fold in result["folds"].values():
        h = fold["horizons"]["5"]
        if h.get("status") != "scored":
            continue
        for exchange, market in (("sh", "沪市"), ("sz", "深市")):
            r = h["by_exchange"][exchange]
            naive = r["naive_momentum"]
            lines.append(f"| {fold['name']} | {market} | {r['candidate']['n']:,} | {r['n_test_stocks']} | {r['candidate']['brier']:.5f}/{r['baseline']['brier']:.5f} | {r['candidate']['accuracy']:.2%}/{r['baseline']['accuracy']:.2%}/{naive['accuracy']:.2%} | {r['candidate']['balanced_accuracy']:.2%}/{r['baseline']['balanced_accuracy']:.2%}/{naive['balanced_accuracy']:.2%} |")
    lines += ["", "## 市场状态与项目其他因子", "", "现有特征集没有可靠、按当时可见时间记录的宽基指数/行业状态序列。因此本报告按时间窗口和沪深市场拆分，不把它们称作牛熊市检验。本轮只使用截至预测锚点的日内量价、时段和交易所特征。新闻、政策、情绪、基本面、行业相对强弱及历史资金流无法在本数据集中按当时可见时间重放，故 **70/20/10 综合评分及这些因子在本轮均未验证**；也没有把量价字段解释为新闻影响。", "", "## 本轮证据能说明什么", "", "- 在这些此前已经查看过、经过抽样的历史日期上，固定树模型的三分类概率平方误差低于校准期沪深类别频率基准。Brier 改善仅代表概率误差对该基准更小。", "- 本轮另外计算最高概率类别准确率、平衡准确率、逐类召回、方向信号覆盖与命中、可靠性分箱，并和固定的最近动量标签规则比较。弱项和失败都保存在 `results.json`；本轮不会因此打开方向预测门槛。", "- +5分钟 top-class ECE 为候选0.013、频率基准0.009；中性类为0.027对0.001，上涨类为0.016对0.008。Brier改善不表示各类别概率都校准得更好，当前不能把概率当作可靠的实际胜率。", "- 本轮没有证明模型能选出盈利股票、给出可执行的买卖点、在组合收益上击败宽基或行业基准，也没有证明 70/20/10 有效。未测试 Top-K/RankIC、手续费滑点、T+1、涨跌停/停牌、区间覆盖/宽度或样本外组合盈亏。", "- 所有提供的日期此前已在项目中看过，多次在这些日期上试验会增加选择偏差和过拟合风险；本轮不是新留出。上游只包含存续股票样本且按股票/区间封顶，未还原退市证券及供应商当时的数据版本。", "- 检验市场状态需要按时点记录的指数/行业数据；检验新闻/基本面效应需要带发布时间的历史档案；检验交易价值需要事先冻结的成交和买卖假设。缺少这些数据时，对应结论仍是未测试。", "", "## 四道验收关状态", "", "| 验收关 | 本轮状态 | 说明 |", "|---|---|---|", "| 1. 可证伪规则 | 部分满足 | 固定了+5分钟目标、三分类阈值、训练/校准/测试边界和频率/动量基线；没有定义并测试可成交的选股或买卖策略。 |", "| 2. 当时可得数据 | 部分满足 | 特征按预测锚点构造，目标时点固定；但供应商历史修订版本、退市股和完整历史股票池未重建，不能完全证明当时信息集。 |", "| 3. 未参与调参的样本外 | 未满足 | 所有报告日期此前已被项目查看；结果仅是探索性历史诊断，不能作为独立盲测。 |", "| 4. 冻结后前瞻记录 | 本轮未运行 | 按本轮要求不取实时数据；生产模型保持冻结，未新增前瞻预测结果。 |", "", "## 留给未查看时间段的可证伪假设", "", "1. 若 Brier 改善但方向覆盖/命中或平衡准确率不改善，概率估计或许有助于表达不确定性，但类别区分能力仍不足；不应据此改成方向信号。", "2. 若不同交易所或期限表现差异明显，合并指标会掩盖微观结构和周期差异；应分别设门槛，并只在新日期上验证后再改特征。", "3. 若最近动量在准确率上胜过模型、但 Brier 不如模型，树模型可能改善概率表达而没有改善硬分类；必须分开讨论两种用途。", "4. 若冻结版本在未来未查看日期上不能重复日级 Brier 增益，历史增益可能来自特定行情或抽样股票池。新前瞻阶段必须先冻结新版本；不能继续调后再把已查看日期称为盲测。", "", "## 研究背景", "", "跨市场因子研究和中国公司新闻研究可以启发本地假设，但其市场、频率、股票范围和交易约束不同，研究中的系数、阈值和效应均未移植到本模型。主要方法依据包括 Bailey 等人的回测过拟合研究，以及按时间顺序切分样本的验证方法。", "", "## 复现", "", "- 实验协议及代码：`scripts/research_intraday_walkforward_20261021.py`。", "- 完整折次、交易所、可靠性分箱、每日预测数和指标：`runtime/research/intraday_walkforward_20261021/results.json`。", "- 方法参考：Bailey 等人 [Probability of Backtest Overfitting](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2326253)；scikit-learn [TimeSeriesSplit](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html)。", "- 因子背景研究可参考 Asness 等人的 *Value and Momentum Everywhere* 与 Liu、Wu、Zhou 的中国公司新闻语气研究；这些文献不构成本模型的效果证据。", ""]
    lines += ["", "## 外部研究给出的数据假设", "", "中国市场的订单失衡研究报告多种短周期存在可预测关系，并特别处理了订单失衡的持续性、内生性和跨股票相关性。当前特征只有 OHLCV 及时间/交易所特征，没有订单簿或主动买卖方向；因此文献仅支持将订单流作为未来增量因子假设，**不证明当前模型有效，也不授权用成交量近似订单失衡**。若后续获得带时标的历史盘口数据，需先按日期和股票分组验证增量概率、方向及成本后收益。", "Brier 是概率预报的 proper scoring rule；它衡量概率分布，不替代方向命中或经济收益。按时间先后扩展训练窗符合时间序列验证原则，但本项目这些日期都已被看过，不构成新盲测。块长1/3/5日敏感性使用完全相同的已保存逐日误差，不重训；见 [逐日块长敏感性](block_sensitivity.md)。", "", "- Narayan 等，[Do order imbalances predict Chinese stock returns?](https://doi.org/10.1016/j.pacfin.2015.07.003)。", "- Waghmare 与 Ziegel，[Proper Scoring Rules for Estimation and Forecast Evaluation](https://doi.org/10.1146/annurev-statistics-042424-050626)。", ""]
    (OUT_DIR / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"saved {OUT_DIR} in {result['runtime_seconds']:.1f}s; production_unchanged={result['production_model_unchanged']}")


if __name__ == "__main__":
    main()
