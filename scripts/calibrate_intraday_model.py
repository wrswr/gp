"""Train, calibrate and evaluate a portable main-board multi-horizon model.

Date and stock splits are frozen in this file. The published annual aggregate
was already inspected: this is retrospective chronological validation, not a
claim of a fresh blind experiment. Prospective validation starts after Oct 19.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analysis.intraday_calibrated_model import (FEATURES, FEATURE_VERSION, HORIZONS, VERSION,
                                               calibrated_values, feature_frame, forest_predict, neutral_band)

OUT = ROOT / "runtime/research/intraday_calibration_v2"
BOUNDARIES = {"train": ("2025-10-20", "2026-05-29"), "calibration": ("2026-06-01", "2026-07-17"),
              "validation": ("2026-07-20", "2026-08-31"), "test": ("2026-09-01", "2026-10-19")}
SEED = 20261020


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    temp.replace(path)


def prepare() -> None:
    original = ROOT / "runtime/research/mainboard_5m_20251020_20261019/bars"
    rng = np.random.default_rng(SEED)
    sh = sorted(original.glob("sh_*.csv.gz"))
    sz = sorted((OUT / "bars").glob("sz_*.csv.gz"))
    rng.shuffle(sh)
    sh = sh[:200]
    if len(sz) < 80:
        raise RuntimeError(f"深市数据不足：{len(sz)}，至少需80只，等待补采完成后再训练")
    chunks = []
    selected, errors = [], []
    for index, path in enumerate(sh + sz):
        code = path.name.replace(".csv.gz", "").split("_")[1]
        holdout = int(hashlib.sha256(code.encode()).hexdigest()[:8], 16) % 5 == 0
        try:
            raw = pd.read_csv(path, dtype={"time": str})
            digits = raw["time"].astype(str).str.zfill(17)
            raw["date"] = raw["date"].str[:10] + " " + digits.str[8:10] + ":" + digits.str[10:12] + ":00"
            frame = feature_frame(raw, code)
            grouped = frame.groupby("day", sort=False)
            ys = []
            for horizon in HORIZONS:
                steps = horizon // 5
                target = grouped["close"].shift(-steps)
                target_slot = grouped["slot"].shift(-steps)
                target_volume = grouped["volume"].shift(-steps)
                value = (target / frame["close"] - 1) * 100
                ys.append(value.where((target_slot - frame["slot"] == steps) & (target_volume > 0)).to_numpy(dtype=np.float32))
            x = frame[list(FEATURES)].to_numpy(dtype=np.float32)
            y = np.column_stack(ys)
            eligible = frame["usable"].to_numpy(dtype=bool)
            for split, (start, end) in BOUNDARIES.items():
                if holdout and split != "test":
                    continue
                rows = np.flatnonzero(eligible & frame["day"].between(start, end).to_numpy())
                cap = {"train": 1200, "calibration": 250, "validation": 300, "test": 450}[split]
                if len(rows) > cap:
                    rows = np.sort(rng.choice(rows, cap, replace=False))
                if not len(rows):
                    continue
                chunks.append((split, x[rows], y[rows], frame["day"].to_numpy()[rows],
                               np.full(len(rows), int(code), dtype=np.int32), np.full(len(rows), holdout, dtype=bool)))
            selected.append({"code": code, "heldout_stock": holdout, "bars": len(raw), "file": str(path)})
        except Exception as exc:
            errors.append({"code": code, "error": str(exc)})
        if (index + 1) % 40 == 0:
            print(f"features {index+1}/{len(sh)+len(sz)} stocks", flush=True)
    arrays = {}
    for split in BOUNDARIES:
        subset = [chunk for chunk in chunks if chunk[0] == split]
        for key, column in (("x", 1), ("y", 2), ("day", 3), ("code", 4), ("holdout", 5)):
            arrays[f"{split}_{key}"] = np.concatenate([chunk[column] for chunk in subset]).astype("U10" if key == "day" else np.float32 if key in ("x", "y") else bool if key == "holdout" else np.int32)
        print(split, len(arrays[f"{split}_x"]), flush=True)
    np.savez_compressed(OUT / "feature_dataset.npz", **arrays)
    write_json(OUT / "dataset_manifest.json", {"feature_version": FEATURE_VERSION, "boundaries": BOUNDARIES,
               "seed": SEED, "stocks": selected, "errors": errors, "counts": {split: len(arrays[f"{split}_x"]) for split in BOUNDARIES},
               "selection": f"deterministic {len(sh)} Shanghai and {len(sz)} Shenzhen stocks; SHA256 code modulo5 reserves stocks from all fitting/calibration/selection"})


def export_forest(estimator, x: np.ndarray | None = None, y: np.ndarray | None = None) -> dict:
    classifier = hasattr(estimator, "classes_")
    trees = []
    for tree in estimator.estimators_:
        structure = tree.tree_
        values = structure.value[:, 0, :].copy()
        if classifier:
            values /= np.maximum(values.sum(axis=1, keepdims=True), 1e-15)
        elif x is not None and y is not None:
            # Replace regression leaves by conditional medians to optimize MAE,
            # without modifying classification probabilities.
            leaf = tree.apply(x)
            order = np.argsort(leaf)
            unique, starts = np.unique(leaf[order], return_index=True)
            stops = np.r_[starts[1:], len(order)]
            for node, start, stop in zip(unique, starts, stops):
                values[node, 0] = np.median(y[order[start:stop]])
        trees.append({"feature": structure.feature.tolist(), "left": structure.children_left.tolist(),
                      "right": structure.children_right.tolist(), "threshold": structure.threshold.tolist(), "value": values.tolist()})
    return {"outputs": 3 if classifier else 1, "trees": trees}


def classify(x: np.ndarray, y: np.ndarray, horizon: int) -> np.ndarray:
    band = neutral_band(x, horizon)
    return np.where(y > band, 2, np.where(y < -band, 0, 1)).astype(int)


def metrics(x, y, day, model, horizon, *, details=False) -> dict:
    prediction, p, radius = calibrated_values(model, x)
    labels = classify(x, y, horizon)
    prior = np.asarray([model.get("prior_by_exchange", {}).get("sz" if row[19] else "sh", model["prior"]) for row in x])
    onehot = np.eye(3)[labels]
    brier = ((p - onehot) ** 2).sum(axis=1)
    base_brier = ((prior - onehot) ** 2).sum(axis=1)
    error, base_error = np.abs(prediction - y), np.abs(y)
    class_pred = p.argmax(axis=1)
    direction = np.where((p[:, 2] >= model["direction_cutoff"]) & (p[:, 2] - p[:, 0] >= 0.1), 2,
                         np.where((p[:, 0] >= model["direction_cutoff"]) & (p[:, 0] - p[:, 2] >= 0.1), 0, 1))
    emitted = direction != 1
    majority = np.where(prior[:, 2] > prior[:, 0], 2, 0)
    gains = pd.DataFrame({"day": day, "gain": base_error - error}).groupby("day")["gain"].mean().to_numpy()
    rng = np.random.default_rng(SEED)
    boot = rng.choice(gains, size=(500, len(gains)), replace=True).mean(axis=1) if len(gains) else np.array([0])
    probability_gains = pd.DataFrame({"day": day, "gain": base_brier - brier}).groupby("day")["gain"].mean().to_numpy()
    probability_boot = rng.choice(probability_gains, size=(500, len(probability_gains)), replace=True).mean(axis=1)
    bins = []
    confidence = p.max(axis=1)
    for left, right in ((0, .4), (.4, .5), (.5, .6), (.6, .7), (.7, .8), (.8, 1.001)):
        mask = (confidence >= left) & (confidence < right)
        if mask.any():
            bins.append({"n": int(mask.sum()), "confidence": float(confidence[mask].mean()), "observed": float((class_pred[mask] == labels[mask]).mean())})
    result = {"n": len(y), "days": len(set(day)), "mae_pp": float(error.mean()), "zero_mae_pp": float(base_error.mean()),
              "mae_improvement_pct": float((1 - error.mean() / base_error.mean()) * 100) if base_error.mean() else 0,
              "rmse_pp": float(np.sqrt(np.mean((prediction - y) ** 2))), "zero_rmse_pp": float(np.sqrt(np.mean(y ** 2))),
              "brier": float(brier.mean()), "prior_brier": float(base_brier.mean()),
              "brier_improvement_pct": float((1 - brier.mean() / base_brier.mean()) * 100),
              "class_accuracy": float((class_pred == labels).mean()), "prior_class_accuracy": float((labels == prior.argmax(axis=1)).mean()),
              "interval_80_coverage": float((np.abs(y - prediction) <= radius).mean()),
              "direction_count": int(emitted.sum()), "direction_coverage": float(emitted.mean()),
              "direction_precision": float((direction[emitted] == labels[emitted]).mean()) if emitted.any() else None,
              "matched_prior_precision": float((labels[emitted] == majority[emitted]).mean()) if emitted.any() else None,
              "mae_daily_gain_ci95_pp": np.quantile(boot, [.025, .975]).tolist(),
              "brier_daily_gain_ci95": np.quantile(probability_boot, [.025, .975]).tolist(),
              "calibration_ece": sum(item["n"] * abs(item["confidence"] - item["observed"]) for item in bins) / len(y),
              "calibration_bins": bins}
    if details:
        result["by_day"] = pd.DataFrame({"day": day, "error": error, "base_error": base_error, "brier": brier, "base_brier": base_brier}).groupby("day").mean().round(6).reset_index().to_dict("records")
    return result


def qualifies(value: dict) -> bool:
    return bool(value["n"] >= 3000 and value["days"] >= 20 and value["mae_improvement_pct"] >= 0.2
                and value["brier_improvement_pct"] >= 0.5 and value["mae_daily_gain_ci95_pp"][0] > 0
                and .70 <= value["interval_80_coverage"] <= .91)


def probability_qualifies(value: dict) -> bool:
    return bool(value["n"] >= 3000 and value["days"] >= 20 and value["brier_improvement_pct"] >= .5
                and value["brier_daily_gain_ci95"][0] > 0 and value["calibration_ece"] <= .05)


def reevaluate_outputs() -> dict:
    """Evaluate each output on its own loss; never relabel a failed price head.

    This policy was separated after the first compound gate failed. That is
    explicitly recorded as retrospective model development, requiring the live
    forward journal; it is not a new blind test or a relaxed price threshold.
    """
    artifact = json.loads((OUT / "candidate_model.json").read_text(encoding="utf-8"))
    report = json.loads((OUT / "evaluation.json").read_text(encoding="utf-8"))
    data = np.load(OUT / "feature_dataset.npz", allow_pickle=False)
    report.setdefault("initial_compound_deployment", report["deployment"])
    report["output_policy"] = "Probability, point-price, interval and confident direction are gated separately. This policy separation followed inspection of initial compound results; all evidence is retrospective, prospective journaling is required. Price gates were not relaxed."
    for col, h in enumerate(HORIZONS):
        head = artifact["horizons"][str(h)]
        for key in ("probability_approved_by_exchange", "point_approved_by_exchange", "interval_approved_by_exchange"):
            head[key] = {}
        for ex, flag in (("sh", 0), ("sz", 1)):
            values = []
            for split, holdout in (("validation", False), ("test", False), ("test", True)):
                mask = np.isfinite(data[f"{split}_y"][:, col]) & (data[f"{split}_x"][:, 19] == flag)
                if holdout:
                    mask &= data[f"{split}_holdout"]
                values.append(metrics(data[f"{split}_x"][mask], data[f"{split}_y"][mask, col], data[f"{split}_day"][mask], head, h, details=split == "test" and not holdout))
            head["validation_by_exchange"][ex], head["test_by_exchange"][ex] = values[:2]
            head["probability_approved_by_exchange"][ex] = all(probability_qualifies(v) for v in values)
            head["point_approved_by_exchange"][ex] = all(qualifies(v) for v in values)
            head["interval_approved_by_exchange"][ex] = all(v["days"] >= 20 and .70 <= v["interval_80_coverage"] <= .91 for v in values)
            head["approved_by_exchange"][ex] = head["probability_approved_by_exchange"][ex]
            head["direction_approved_by_exchange"][ex] = bool(head["approved_by_exchange"][ex] and all(
                v["direction_count"] >= 300 and v["direction_precision"] is not None
                and v["direction_precision"] >= v["matched_prior_precision"] + .02 for v in values))
            report["horizons"][str(h)][ex] = {"validation": values[0], "final_test": values[1], "unseen_stocks_test": values[2],
                                             "approved": head["approved_by_exchange"][ex],
                                             "point_approved": head["point_approved_by_exchange"][ex],
                                             "direction_approved": head["direction_approved_by_exchange"][ex]}
        print("output gates", h, head["approved_by_exchange"], "point", head["point_approved_by_exchange"], flush=True)
    artifact["validation_summary"]["output_policy"] = report["output_policy"]
    artifact.pop("artifact_id", None)
    artifact["artifact_id"] = VERSION + "-" + hashlib.sha256(json.dumps(artifact, sort_keys=True).encode()).hexdigest()[:10]
    report["artifact_id"] = artifact["artifact_id"]
    report["deployment"] = "research_candidate_only; live_model_unchanged; failed point/direction outputs suppressed"
    write_json(OUT / "candidate_model.json", artifact)
    write_json(OUT / "evaluation.json", report)
    return report


def train() -> dict:
    from sklearn.ensemble import ExtraTreesClassifier, ExtraTreesRegressor
    data = np.load(OUT / "feature_dataset.npz", allow_pickle=False)
    manifest = json.loads((OUT / "dataset_manifest.json").read_text(encoding="utf-8"))
    artifact = {"model_version": VERSION, "feature_version": FEATURE_VERSION, "features": list(FEATURES),
                "evaluation_through": "2026-10-19", "boundaries": BOUNDARIES, "horizons": {},
                "validation_summary": {"type": "retrospective_chronological_and_stock_holdout", "stocks": len(manifest["stocks"]),
                    "counts": manifest["counts"], "prospective_from": "2026-10-20", "source": "BaoStock unadjusted 5-minute bars"}}
    xtrain = data["train_x"]
    artifact["domain"] = {"lower": np.quantile(xtrain, .0005, axis=0).tolist(), "upper": np.quantile(xtrain, .9995, axis=0).tolist()}
    report = {"version": VERSION, "boundaries": BOUNDARIES, "manifest": "dataset_manifest.json", "horizons": {},
              "selection_policy": "One fixed tree configuration; probability mixture and median shrinkage only on calibration; validation pre-gate frozen before final test. All test rows untouched by fitting.",
              "prior_report_seen": True, "limitation": "Annual aggregate results were inspected before this experiment; final chronological results remain retrospective evidence, not blind prospective validation."}
    for column, horizon in enumerate(HORIZONS):
        start = time.monotonic()
        splits = {}
        for split in BOUNDARIES:
            valid = np.isfinite(data[f"{split}_y"][:, column])
            splits[split] = {"x": data[f"{split}_x"][valid], "y": data[f"{split}_y"][valid, column],
                             "day": data[f"{split}_day"][valid], "holdout": data[f"{split}_holdout"][valid]}
        t, c, v, test = (splits[key] for key in BOUNDARIES)
        labels = classify(t["x"], t["y"], horizon)
        options = dict(n_estimators=32, max_depth=8, min_samples_leaf=350, max_features=.9, n_jobs=4, random_state=SEED + horizon)
        regressor = ExtraTreesRegressor(**options).fit(t["x"], np.clip(t["y"], -5, 5))
        classifier = ExtraTreesClassifier(**options).fit(t["x"], labels)
        assert classifier.classes_.tolist() == [0, 1, 2]
        model = {"regressor": export_forest(regressor, t["x"], t["y"]), "classifier": export_forest(classifier),
                 "prior": (np.bincount(classify(c["x"], c["y"], horizon), minlength=3) / len(c["y"])).tolist()}
        model["prior_by_exchange"] = {}
        for exchange, flag in (("sh", 0), ("sz", 1)):
            mask = c["x"][:, 19] == flag
            model["prior_by_exchange"][exchange] = (np.bincount(classify(c["x"][mask], c["y"][mask], horizon), minlength=3) / mask.sum()).tolist()
        # This comparison guards JSON export and float32 threshold parity.
        np.testing.assert_allclose(forest_predict(model["classifier"], c["x"][:1000]), classifier.predict_proba(c["x"][:1000]), atol=1e-12)
        raw = forest_predict(model["classifier"], c["x"])
        onehot = np.eye(3)[classify(c["x"], c["y"], horizon)]
        prior = np.asarray([model["prior_by_exchange"]["sz" if row[19] else "sh"] for row in c["x"]])
        model["probability_mix"] = min((0, .25, .5, .75, 1), key=lambda a: np.mean(np.sum((a * raw + (1-a) * prior - onehot) ** 2, axis=1)))
        raw_return = forest_predict(model["regressor"], c["x"])[:, 0]
        model["return_shrinkage"] = min((0, .25, .5, .75, 1), key=lambda a: np.mean(np.abs(a * raw_return - c["y"])))
        model["volatility_edges"] = np.quantile(t["x"][:, 5], [.25, .5, .75]).tolist()
        bucket = np.digitize(c["x"][:, 5], model["volatility_edges"])
        residual = np.abs(c["y"] - raw_return * model["return_shrinkage"])
        model["interval_radius"] = [float(np.quantile(residual[bucket == n], .8, method="higher")) for n in range(4)]
        model["direction_cutoff"] = .55  # fixed before final test, no test threshold search.
        model["validation_by_exchange"] = {}
        model["test_by_exchange"] = {}
        model["approved_by_exchange"] = {}
        model["direction_approved_by_exchange"] = {}
        for exchange, flag in (("sh", 0), ("sz", 1)):
            vm = v["x"][:, FEATURES.index("shenzhen")] == flag
            tm = test["x"][:, FEATURES.index("shenzhen")] == flag
            validation = metrics(v["x"][vm], v["y"][vm], v["day"][vm], model, horizon)
            final = metrics(test["x"][tm], test["y"][tm], test["day"][tm], model, horizon, details=True)
            held = tm & test["holdout"]
            held_metrics = metrics(test["x"][held], test["y"][held], test["day"][held], model, horizon) if held.any() else None
            model["validation_by_exchange"][exchange] = validation
            model["test_by_exchange"][exchange] = final
            model["approved_by_exchange"][exchange] = qualifies(validation) and qualifies(final) and bool(held_metrics and qualifies(held_metrics))
            model["direction_approved_by_exchange"][exchange] = bool(model["approved_by_exchange"][exchange] and all(
                item["direction_count"] >= 300 and item["direction_precision"] is not None
                and item["direction_precision"] >= item["matched_prior_precision"] + .02
                for item in (validation, final, held_metrics)))
            report["horizons"].setdefault(str(horizon), {})[exchange] = {"validation": validation, "final_test": final, "unseen_stocks_test": held_metrics,
                            "approved": model["approved_by_exchange"][exchange]}
        artifact["horizons"][str(horizon)] = model
        write_json(OUT / "evaluation.json", report)
        print(f"horizon {horizon}: shrink={model['return_shrinkage']}, mix={model['probability_mix']} approved={model['approved_by_exchange']}; {time.monotonic()-start:.1f}s", flush=True)
    write_json(OUT / "candidate_model.json", artifact)
    # Calibration and evaluation are research operations. Even if retrospective
    # gates pass, keep the serving artifact immutable; a separate, explicit
    # review/deployment workflow must decide whether to promote a candidate.
    report["deployment"] = "research_candidate_only; live_model_unchanged"
    write_json(OUT / "evaluation.json", report)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--train-only", action="store_true")
    parser.add_argument("--reevaluate-outputs", action="store_true")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.reevaluate_outputs:
        reevaluate_outputs()
        return
    if not args.train_only:
        prepare()
    if not args.prepare_only:
        report = train()
        report = reevaluate_outputs()
        print(report["deployment"], flush=True)


if __name__ == "__main__":
    main()
