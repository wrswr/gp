"""Evaluate Qlib Alpha158/LightGBM on a frozen extended F4 PIT denominator.

Inputs are local hash-pinned Qlib data, a pre-metric denominator freeze, and
P3 retrospective replay scores. This never reads live/provider APIs or writes
to the Qlib dataset. Predictions are retrospective research outputs only.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class OneLabelDataset:
    def __init__(self, dataset: DatasetH, label_name: str):
        self.dataset, self.label_name = dataset, label_name
        # Qlib's LGBModel.fit reads `segments` before calling prepare().
        self.segments = dataset.segments

    def prepare(self, segment: str, col_set: Any = None, data_key: Any = None):
        frame = self.dataset.prepare(segment, col_set=col_set, data_key=data_key)
        if isinstance(col_set, list) and col_set == ["feature", "label"]:
            if not isinstance(frame.columns, pd.MultiIndex):
                raise ValueError("Qlib feature/label groups lost MultiIndex")
            group = frame.columns.get_level_values(0)
            name = frame.columns.get_level_values(1)
            mask_feature = group == "feature"
            mask_label = (group == "label") & (name == self.label_name)
            if not mask_feature.any() or not mask_label.any():
                raise ValueError(f"missing label {self.label_name}")
            return pd.concat([frame.loc[:, mask_feature], frame.loc[:, mask_label]], axis=1)
        return frame


def score(pred: pd.Series, actual: pd.Series) -> dict[str, Any]:
    joined = pd.concat([pred.rename("p"), actual.rename("y")], axis=1).dropna()
    p, y = joined.p.to_numpy(dtype=np.float64), joined.y.to_numpy(dtype=np.float64)
    err = p - y
    direction = (p != 0) & (y != 0)
    daily = []
    for _, day in joined.groupby(level="datetime", sort=True):
        if len(day) >= 10 and day.p.std() > 0 and day.y.std() > 0:
            daily.append(float(day.p.corr(day.y, method="spearman")))
    return {"n": len(joined), "mae": float(np.mean(np.abs(err))) if len(err) else None,
            "rmse": float(np.sqrt(np.mean(err ** 2))) if len(err) else None,
            "directional_accuracy": float(np.mean(np.sign(p[direction]) == np.sign(y[direction]))) if direction.any() else None,
            "directional_n": int(direction.sum()),
            "mean_daily_spearman_rank_ic": float(np.mean(daily)) if daily else None,
            "rank_ic_sessions": len(daily)}


def rank_score(pred: pd.Series, actual: pd.Series) -> dict[str, Any]:
    """Scale-free comparison for P3's cross-sectional z-score signal."""
    joined = pd.concat([pred.rename("p"), actual.rename("y")], axis=1).dropna()
    daily = []
    for _, day in joined.groupby(level="datetime", sort=True):
        if len(day) >= 10 and day.p.nunique() > 1 and day.y.nunique() > 1:
            daily.append(float(day.p.corr(day.y, method="spearman")))
    return {"n": len(joined),
            "mean_daily_spearman_rank_ic": float(np.mean(daily)) if daily else None,
            "rank_ic_sessions": len(daily),
            "comparison_scale": "cross_sectional_rank_only"}


def date_cluster_bootstrap(pred: pd.Series, actual: pd.Series, *, seed: int,
                           replicates: int = 10_000) -> dict[str, Any]:
    """Deterministic percentile CI by resampling whole forecast-origin dates."""
    joined = pd.concat([pred.rename("p"), actual.rename("y")], axis=1).dropna()
    daily_improvement: list[float] = []
    daily_ic: list[float] = []
    for _, day in joined.groupby(level="datetime", sort=True):
        if day.empty:
            continue
        daily_improvement.append(float(np.mean(np.abs(day.y) - np.abs(day.p - day.y))))
        if len(day) >= 10 and day.p.std() > 0 and day.y.std() > 0:
            daily_ic.append(float(day.p.corr(day.y, method="spearman")))

    def interval(values: list[float]) -> dict[str, Any]:
        if not values:
            return {"sessions": 0, "mean": None, "ci95": None}
        array = np.asarray(values, dtype=np.float64)
        rng = np.random.default_rng(seed)
        sampled = rng.integers(0, len(array), size=(replicates, len(array)))
        means = array[sampled].mean(axis=1)
        return {"sessions": len(values), "mean": float(array.mean()),
                "ci95": [float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))],
                "replicates": replicates, "cluster": "forecast_origin_date", "seed": seed}

    return {"mae_improvement_vs_zero": interval(daily_improvement),
            "daily_spearman_rank_ic": interval(daily_ic)}


def date_cluster_rank_bootstrap(pred: pd.Series, actual: pd.Series, *, seed: int,
                                replicates: int = 10_000) -> dict[str, Any]:
    """Bootstrap only scale-free rank IC for cross-sectional score signals."""
    joined = pd.concat([pred.rename("p"), actual.rename("y")], axis=1).dropna()
    daily_ic: list[float] = []
    for _, day in joined.groupby(level="datetime", sort=True):
        if len(day) >= 10 and day.p.nunique() > 1 and day.y.nunique() > 1:
            daily_ic.append(float(day.p.corr(day.y, method="spearman")))
    if not daily_ic:
        return {"sessions": 0, "mean": None, "ci95": None,
                "replicates": replicates, "cluster": "forecast_origin_date", "seed": seed}
    values = np.asarray(daily_ic, dtype=np.float64)
    rng = np.random.default_rng(seed)
    sampled = rng.integers(0, len(values), size=(replicates, len(values)))
    means = values[sampled].mean(axis=1)
    return {"sessions": len(daily_ic), "mean": float(values.mean()),
            "ci95": [float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))],
            "replicates": replicates, "cluster": "forecast_origin_date", "seed": seed}


def main() -> None:
    # Keep pure metric/helper imports usable in environments that do not host
    # Qlib. The pinned Qlib runtime is required only for the model-run path.
    import qlib
    from qlib.contrib.data.handler import Alpha158
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data.dataset import DatasetH
    from qlib.data.dataset.handler import DataHandlerLP
    from qlib.workflow import R

    root = Path(os.environ.get("QLIB_DATA", "/data")).resolve(strict=True)
    freeze_path = Path(os.environ["C6_FREEZE"]).resolve(strict=True)
    p3_path = Path(os.environ["C6_P3_REPLAY"]).resolve(strict=True)
    out_path = Path(os.environ["C6_OUT"])
    rows_path = Path(os.environ["C6_ROWS_OUT"])
    if out_path.exists() or rows_path.exists():
        raise FileExistsError("refusing to overwrite F4 evidence")
    freeze = json.loads(freeze_path.read_text(encoding="utf-8"))
    if freeze.get("schema") != "c6-f4-extended-retrospective-freeze-v1" or freeze.get("status") != "frozen_before_extended_metrics":
        raise ValueError("unfrozen or unexpected denominator")
    expected_n = int(freeze["requested_rows"])
    pit = freeze["pit_instruments_by_date"]
    dates = sorted(pit)
    expected_keys = {(pd.Timestamp(day), str(code)) for day in dates for code in pit[day]}
    if len(expected_keys) != expected_n:
        raise ValueError("PIT key count differs from frozen denominator")
    p3_scores: dict[tuple[pd.Timestamp, str], float] = {}
    p3_status: dict[tuple[pd.Timestamp, str], str] = {}
    with p3_path.open(encoding="utf-8") as f:
        header = json.loads(next(f))
        if header.get("schema") != "c6-f4-extended-p3-retrospective-replay-v1":
            raise ValueError("unexpected P3 replay artifact")
        if header.get("freeze_sha256") != sha256(freeze_path):
            raise ValueError("P3 replay is not bound to current frozen denominator")
        for line in f:
            row = json.loads(line)
            key = (pd.Timestamp(row["date"]), str(row["instrument"]))
            if key not in expected_keys or key in p3_status:
                raise ValueError(f"unexpected/duplicate P3 key: {key}")
            p3_status[key] = row["status"]
            if row["status"] == "available":
                value = float(row["p3_cross_sectional_score_z"])
                if not np.isfinite(value):
                    raise ValueError("non-finite available P3 score")
                p3_scores[key] = value
    if set(p3_status) != expected_keys:
        raise ValueError(f"P3 denominator coverage {len(p3_status)}/{expected_n}")

    calendar_path = root / "calendars" / "day.txt"
    calendar = pd.to_datetime(calendar_path.read_text(encoding="ascii").splitlines(), errors="coerce")
    qdates = sorted(pd.Series(calendar).dropna().dt.strftime("%Y-%m-%d").unique())
    qindex = {d: i for i, d in enumerate(qdates)}
    test_start, test_end = dates[0], dates[-1]
    max_h = 3
    if test_start not in qindex or test_end not in qindex:
        raise ValueError("frozen dates absent from provider calendar")
    label_mature_end_i = qindex[test_end] + max_h
    if label_mature_end_i >= len(qdates):
        raise ValueError("provider calendar cannot mature full horizon")
    mature_end = qdates[label_mature_end_i]
    train_start, train_end = "2018-01-01", "2023-06-27"
    valid_start, valid_end = "2023-07-03", "2023-12-26"
    if not (train_end < valid_start <= valid_end < test_start):
        raise ValueError("train/validation/confirmation boundaries overlap")

    os.environ.update({"OMP_NUM_THREADS": "2", "TZ": "UTC", "HOME": "/tmp/c6f4-home",
                       "MPLCONFIGDIR": "/tmp/c6f4-mpl"})
    Path(os.environ["HOME"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    Path(os.environ["MPLCONFIGDIR"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    qlib.init(provider_uri=str(root), region="cn", redis_port=-1, kernels=2,
              joblib_backend="threading",
              exp_manager={"class": "MLflowExpManager", "module_path": "qlib.workflow.expm",
                           "kwargs": {"uri": "file:///out/mlruns",
                                      "default_exp_name": "Experiment"}})
    horizons = (1, 2, 3)
    names = [f"LABEL_H{h}" for h in horizons]
    formulas = [f"Ref($close, -{h})/$close - 1" for h in horizons]
    handler = Alpha158(instruments="csi300", start_time=train_start, end_time=mature_end,
                       fit_start_time=train_start, fit_end_time=train_end,
                       label=(formulas, names))
    dataset = DatasetH(handler=handler, segments={"train": (train_start, train_end),
                            "valid": (valid_start, valid_end), "test": (test_start, test_end)})

    horizon_reports: dict[str, Any] = {}
    row_count_by_h = {str(h): 0 for h in horizons}
    rows_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(filename=str(rows_path), mode="xb", mtime=0) as raw_gz:
        import io
        text = io.TextIOWrapper(raw_gz, encoding="utf-8", newline="\n")
        text.write(json.dumps({"schema": "c6-f4-extended-qlib-row-evidence-v1",
                               "freeze_sha256": sha256(freeze_path),
                               "p3_replay_sha256": sha256(p3_path)}, sort_keys=True) + "\n")
        with R.start(experiment_name="c6-f4-extended-qlib-20261102"):
            for h, label_name, formula in zip(horizons, names, formulas):
                model = LGBModel(loss="mse", num_boost_round=80, early_stopping_rounds=10,
                                 num_leaves=16, learning_rate=0.05, max_depth=-1,
                                 seed=20261102 + h, n_jobs=2, verbosity=-1)
                model.fit(OneLabelDataset(dataset, label_name), verbose_eval=False)
                predictions = model.predict(dataset, segment="test")
                frame = dataset.prepare("test", col_set=["feature", "label"], data_key=DataHandlerLP.DK_L)
                actual = frame["label"][label_name]
                if not isinstance(predictions.index, pd.MultiIndex):
                    raise ValueError("Qlib predictions lost PIT index")
                if predictions.index.names != ["datetime", "instrument"]:
                    predictions.index = predictions.index.set_names(["datetime", "instrument"])
                if actual.index.names != ["datetime", "instrument"]:
                    actual.index = actual.index.set_names(["datetime", "instrument"])
                qlib_join = pd.concat([predictions.rename("qlib"), actual.rename("actual")], axis=1).dropna()
                qlib_index = set(qlib_join.index.tolist())
                paired_keys = expected_keys & qlib_index & set(p3_scores)
                if not paired_keys:
                    raise RuntimeError(f"no aligned rows for horizon {h}")
                ordered = sorted(paired_keys)
                q_pred = pd.Series({key: float(qlib_join.loc[key, "qlib"]) for key in ordered})
                y_actual = pd.Series({key: float(qlib_join.loc[key, "actual"]) for key in ordered})
                p3_pred = pd.Series({key: p3_scores[key] for key in ordered})
                for series in (q_pred, y_actual, p3_pred):
                    series.index = pd.MultiIndex.from_tuples(
                        list(series.index), names=["datetime", "instrument"])
                baseline = pd.Series(0.0, index=q_pred.index)
                midpoint = len(dates) // 2
                period_slices: dict[str, Any] = {}
                for period_name, period_dates in (
                    ("first_half", set(pd.Timestamp(d) for d in dates[:midpoint])),
                    ("second_half", set(pd.Timestamp(d) for d in dates[midpoint:])),
                ):
                    mask = [key[0] in period_dates for key in q_pred.index]
                    q_slice, y_slice = q_pred.iloc[np.flatnonzero(mask)], y_actual.iloc[np.flatnonzero(mask)]
                    p_slice = p3_pred.iloc[np.flatnonzero(mask)]
                    period_slices[period_name] = {
                        "sessions": len(period_dates),
                        "qlib": score(q_slice, y_slice),
                        "p3_retrospective_replay": rank_score(p_slice, y_slice),
                        "zero_score_baseline": score(pd.Series(0.0, index=q_slice.index), y_slice),
                    }
                horizon_reports[str(h)] = {
                    "label_formula": formula,
                    "requested_rows_frozen": expected_n,
                    "p3_available_rows": len(p3_scores),
                    "qlib_prediction_and_mature_label_rows_in_frozen_denominator": len(expected_keys & qlib_index),
                    "same_row_comparison_rows": len(paired_keys),
                    "missing_or_immature_or_unscorable_rows": expected_n - len(paired_keys),
                    "qlib_alpha158_lightgbm_same_rows": score(q_pred, y_actual),
                    "p3_retrospective_replay_same_rows": rank_score(p3_pred, y_actual),
                    "zero_score_baseline_same_rows": score(baseline, y_actual),
                    "qlib_date_cluster_bootstrap": date_cluster_bootstrap(q_pred, y_actual, seed=20261102 + h),
                    "p3_date_cluster_rank_bootstrap": date_cluster_rank_bootstrap(
                        p3_pred, y_actual, seed=20261202 + h),
                    "time_period_slices": period_slices,
                    "best_iteration": int(model.model.best_iteration or model.model.current_iteration()),
                }
                for key in sorted(expected_keys):
                    if key in qlib_index:
                        qlib_value = float(qlib_join.loc[key, "qlib"])
                        actual_value = float(qlib_join.loc[key, "actual"])
                    else:
                        qlib_value = None
                        actual_value = None
                    p3_value = p3_scores.get(key)
                    if key in paired_keys:
                        row_status = "scored"
                    else:
                        reasons = []
                        if key not in qlib_index:
                            reasons.append("qlib_prediction_or_mature_label_missing")
                        if key not in p3_scores:
                            reasons.append("p3_replay_score_missing")
                        row_status = ";".join(reasons) if reasons else "unscorable_nonfinite"
                    text.write(json.dumps({"horizon_sessions": h, "date": key[0].strftime("%Y-%m-%d"),
                        "instrument": str(key[1]), "qlib_prediction": qlib_value,
                        "p3_retrospective_score_z": p3_value,
                        "actual_forward_return": actual_value,
                        "status": row_status}, sort_keys=True) + "\n")
                row_count_by_h[str(h)] = len(paired_keys)
                print("F4_EXTENDED_HORIZON_DONE " + json.dumps({"horizon": h,
                      "comparison_rows": len(paired_keys), "metrics": horizon_reports[str(h)]}, sort_keys=True), flush=True)
        text.flush()

    if any(row_count_by_h[str(h)] > expected_n for h in horizons):
        raise RuntimeError("scored denominator exceeds frozen request")
    report = {
        "schema": "c6-f4-extended-qlib-horizons-v1",
        "status": "exploratory_retrospective_not_formal_acceptance",
        "scope": "full frozen point-in-time CSI300 Qlib denominator; no live data, trading, portfolio, or product path",
        "qlib_version": qlib.__version__,
        "freeze_sha256": sha256(freeze_path),
        "p3_replay_sha256": sha256(p3_path),
        "calendar_sha256": sha256(calendar_path),
        "confirmation_sessions": len(dates),
        "confirmation_origin_window": [test_start, test_end],
        "requested_rows": expected_n,
        "provider_normalized_price_adjustment_lineage_certified": False,
        "comparison_scale_note": "P3 is a cross-sectional z-score signal; P3 is compared by rank IC only, not raw-return MAE/RMSE or sign versus zero.",
        "training_origin_window": [train_start, train_end],
        "validation_origin_window": [valid_start, valid_end],
        "labels_mature_through": mature_end,
        "max_horizon_sessions_purged": max_h,
        "model": {"handler": "Alpha158", "candidate": "LightGBM", "seed_base": 20261102,
                  "num_boost_round": 80, "early_stopping_rounds": 10, "num_leaves": 16,
                  "learning_rate": 0.05, "n_jobs": 2},
        "horizons": horizon_reports,
        "row_evidence": {"path": str(rows_path), "sha256": sha256(rows_path),
                         "requested_rows_per_horizon": expected_n,
                         "full_denominator_rows": expected_n * len(horizons),
                         "scored_rows_per_horizon": row_count_by_h},
        "limits": ["Retrospective Lumo P3 replay is not a contemporaneously archived forecast.",
                   "P3 is a cross-sectional z-score; regression-error metrics are not comparable to raw forward returns.",
                   "Qlib PIT membership and provider-normalized price/corporate-action lineage are not independently authoritative.",
                   "Results establish code/runtime behavior and benchmark behavior only for this local dataset/window; not production accuracy."],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
    print("F4_EXTENDED_COMPLETE " + json.dumps({"status": report["status"],
        "requested_rows": expected_n, "horizons": row_count_by_h,
        "report_sha256": sha256(out_path), "row_evidence_sha256": sha256(rows_path),
        "out": str(out_path)}, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
