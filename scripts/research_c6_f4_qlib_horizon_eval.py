"""Frozen, retrospective Qlib candidate experiment for F4 horizons 1/2/3.

Uses a hash-pinned local Qlib CN data package and the exact 2,200 same-row
dates/instruments used by the earlier P3 replay. The outputs are exploratory
research only; they are not archived contemporaneous forecasts or trading
signals.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import qlib
from qlib.contrib.data.handler import Alpha158
from qlib.contrib.model.gbdt import LGBModel
from qlib.data.dataset import DatasetH
from qlib.data.dataset.handler import DataHandlerLP
from qlib.workflow import R


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


class _OneLabelDataset:
    """DatasetH view that selects exactly one precomputed horizon label."""

    def __init__(self, dataset: DatasetH, label_name: str):
        self._dataset = dataset
        self._label_name = label_name
        self.segments = dataset.segments

    def prepare(self, segment: str, col_set: Any = None, data_key: Any = None):
        frame = self._dataset.prepare(segment, col_set=col_set, data_key=data_key)
        if isinstance(col_set, list) and col_set == ["feature", "label"]:
            if not isinstance(frame.columns, pd.MultiIndex) or frame.columns.nlevels < 2:
                raise ValueError("Qlib feature/label frame lost MultiIndex groups")
            group = frame.columns.get_level_values(0)
            names = frame.columns.get_level_values(1)
            feature_mask = group == "feature"
            label_mask = (group == "label") & (names == self._label_name)
            if not feature_mask.any() or not label_mask.any():
                raise ValueError(f"missing horizon label: {self._label_name}")
            features = frame.loc[:, feature_mask]
            label = frame.loc[:, label_mask]
            return pd.concat([features, label], axis=1)
        return frame


def _score(pred: pd.Series, actual: pd.Series) -> dict[str, Any]:
    joined = pd.concat([pred.rename("prediction"), actual.rename("actual")], axis=1).dropna()
    p = joined["prediction"].to_numpy(dtype=np.float64)
    y = joined["actual"].to_numpy(dtype=np.float64)
    err = p - y
    mask = (p != 0) & (y != 0)
    daily_ic = []
    for _, day in joined.groupby(level="datetime", sort=True):
        if len(day) >= 10 and day["prediction"].std() > 0 and day["actual"].std() > 0:
            daily_ic.append(float(day["prediction"].corr(day["actual"], method="spearman")))
    return {
        "n": int(len(joined)),
        "mae_z": float(np.mean(np.abs(err))) if len(err) else None,
        "rmse_z": float(np.sqrt(np.mean(err**2))) if len(err) else None,
        "zero_score_mae_z": float(np.mean(np.abs(y))) if len(y) else None,
        "directional_accuracy": float(np.mean(np.sign(p[mask]) == np.sign(y[mask]))) if mask.any() else None,
        "directional_rows": int(mask.sum()),
        "mean_daily_spearman_ic": float(np.mean(daily_ic)) if daily_ic else None,
        "daily_ic_sessions": int(len(daily_ic)),
    }


def main() -> None:
    data_root = Path(os.environ.get("QLIB_DATA", "/data")).resolve(strict=True)
    data_manifest_path = Path(os.environ["C6_DATA_MANIFEST"]).resolve(strict=True)
    frozen_path = Path(os.environ["C6_FORECASTS"]).resolve(strict=True)
    out_path = Path(os.environ["C6_OUT"])
    if out_path.exists():
        raise FileExistsError(f"refusing to overwrite evidence: {out_path}")
    if frozen_path.is_symlink():
        raise ValueError("forecast input symlink rejected")

    frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
    rows = frozen.get("rows")
    if frozen.get("requested_rows") != 2200 or not isinstance(rows, list) or len(rows) != 2200:
        raise ValueError("frozen same-row denominator must be exactly 2,200")
    sample_keys: set[tuple[str, str]] = set()
    for row in rows:
        key = (str(row["date"]), str(row["instrument"]))
        if key in sample_keys:
            raise ValueError(f"duplicate forecast row: {key}")
        sample_keys.add(key)
        for field in ("lumo_b1_prediction_z",):
            if not np.isfinite(float(row[field])):
                raise ValueError(f"non-finite score field {field}")
    sample_dates = sorted({d for d, _ in sample_keys})
    if len(sample_dates) != 22 or any(sum(d == day for d, _ in sample_keys) != 100 for day in sample_dates):
        raise ValueError("frozen same-row sample must be 22 dates x 100 unique instruments")
    sample_index = pd.MultiIndex.from_tuples(
        [(pd.Timestamp(day), instrument) for day, instrument in sorted(sample_keys)],
        names=["datetime", "instrument"],
    )
    p3_score = pd.Series(
        { (pd.Timestamp(r["date"]), str(r["instrument"])): float(r["lumo_b1_prediction_z"]) for r in rows },
        name="lumo_p3_retro_score",
    )
    p3_score.index = pd.MultiIndex.from_tuples(p3_score.index, names=["datetime", "instrument"])

    calendar_path = data_root / "calendars" / "day.txt"
    qlib_calendar = pd.to_datetime(calendar_path.read_text(encoding="utf-8").splitlines(), errors="coerce")
    qlib_dates = sorted(pd.Series(qlib_calendar).dropna().dt.strftime("%Y-%m-%d").unique())
    date_index = {day: i for i, day in enumerate(qlib_dates)}
    test_start, test_end = sample_dates[0], sample_dates[-1]
    if test_start not in date_index or test_end not in date_index:
        raise ValueError("frozen test dates absent from Qlib calendar")
    max_h = 3
    first_test_i, last_test_i = date_index[test_start], date_index[test_end]
    if first_test_i < 10 or last_test_i + max_h >= len(qlib_dates):
        raise ValueError("Qlib calendar cannot mature all frozen test labels")
    validation_anchor = "2023-07-01"
    if validation_anchor not in date_index:
        next_candidates = [d for d in qlib_dates if d >= validation_anchor]
        if not next_candidates:
            raise ValueError("no Qlib validation start")
        validation_anchor = next_candidates[0]
    validation_start_i = date_index[validation_anchor]
    train_end = qlib_dates[validation_start_i - max_h - 1]
    validation_end = qlib_dates[first_test_i - max_h - 1]
    test_mature_end = qlib_dates[last_test_i + max_h]
    if not (train_end < validation_anchor <= validation_end < test_start):
        raise ValueError("chronological purged segments are not strictly ordered")

    os.environ["OMP_NUM_THREADS"] = "2"
    os.environ["TZ"] = "UTC"
    os.environ["HOME"] = "/tmp/c6-f4-home"
    os.environ["MPLCONFIGDIR"] = "/tmp/c6-f4-mpl"
    Path(os.environ["HOME"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    Path(os.environ["MPLCONFIGDIR"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    qlib.init(
        provider_uri=str(data_root), region="cn", redis_port=-1,
        kernels=2, joblib_backend="threading",
    )

    horizons = (1, 2, 3)
    label_names = [f"LABEL_H{h}" for h in horizons]
    formulas = [f"Ref($close, -{h})/$close - 1" for h in horizons]
    label_config = (formulas, label_names)
    handler = Alpha158(
        instruments="csi300",
        start_time="2018-01-01",
        end_time=test_mature_end,
        fit_start_time="2018-01-01",
        fit_end_time=train_end,
        label=label_config,
    )
    dataset = DatasetH(
        handler=handler,
        segments={
            "train": ("2018-01-01", train_end),
            "valid": (validation_anchor, validation_end),
            "test": (test_start, test_end),
        },
    )

    report_horizons: dict[str, Any] = {}
    result_rows: list[dict[str, Any]] = []
    with R.start(experiment_name="c6-f4-retro-aligned-horizon-20261102"):
        for h, label_name, formula in zip(horizons, label_names, formulas):
            view = _OneLabelDataset(dataset, label_name)
            model = LGBModel(
                loss="mse", num_boost_round=80, early_stopping_rounds=10,
                num_leaves=16, learning_rate=0.05, max_depth=-1,
                seed=20261102 + h, n_jobs=2, verbosity=-1,
            )
            model.fit(view, verbose_eval=False)
            predictions = model.predict(view, segment="test").rename("qlib_prediction")
            test_frame = dataset.prepare("test", col_set=["feature", "label"], data_key=DataHandlerLP.DK_L)
            actual_full = test_frame["label"][label_name].rename("actual_z")
            common = predictions.to_frame().join(actual_full, how="inner")
            scored = common.reindex(sample_index).dropna()
            if len(scored) != 2200:
                raise RuntimeError(f"h={h} aligned sample {len(scored)}/2200")
            lumo_aligned = p3_score.reindex(scored.index)
            if lumo_aligned.isna().any():
                raise RuntimeError(f"h={h} frozen P3 score missing on aligned rows")
            report_horizons[str(h)] = {
                "label_formula": formula,
                "label_name": label_name,
                "requested_rows": 2200,
                "mature_and_scored_rows": int(len(scored)),
                "missing_or_immature_rows": 2200 - int(len(scored)),
                "qlib_alpha158_lightgbm": _score(scored["qlib_prediction"], scored["actual_z"]),
                "p3_retrospective_replay_same_rows": _score(lumo_aligned, scored["actual_z"]),
                "zero_score_baseline": _score(pd.Series(0.0, index=scored.index), scored["actual_z"]),
                "best_iteration": int(model.model.best_iteration or model.model.current_iteration()),
            }
            for index, row in scored.iterrows():
                result_rows.append({
                    "horizon_sessions": h,
                    "date": index[0].strftime("%Y-%m-%d"),
                    "instrument": str(index[1]),
                    "qlib_prediction_z": float(row["qlib_prediction"]),
                    "p3_retrospective_score_z": float(lumo_aligned.loc[index]),
                    "actual_cross_sectional_label_z": float(row["actual_z"]),
                })
            print(
                "F4_HORIZON_DONE " + json.dumps({"horizon": h, "metrics": report_horizons[str(h)]}, sort_keys=True),
                flush=True,
            )

    report = {
        "schema": "c6-f4-qlib-target-aligned-horizons-v1",
        "status": "exploratory_retrospective_not_formal_acceptance",
        "scope": "Qlib candidate and P3 retrospective same-row score comparison; no trading or portfolio actions",
        "qlib_version": qlib.__version__,
        "qlib_provider": {
            "dataset": "joshuaxql/qlib_data",
            "source_archive_sha256": "50d6fbb35634eb858f0e665e4811cbcbdcaccfba1d1e0084e8b7227deae17757",
            "dataset_manifest_sha256": _sha256(data_manifest_path),
            "calendar_sha256": _sha256(calendar_path),
            "provider_description": "public Qlib CN normalized daily features, mounted read-only",
        },
        "frozen_score_input": {
            "sha256": _sha256(frozen_path),
            "requested_rows": len(rows),
            "sessions": len(sample_dates),
            "rows_per_session": 100,
        },
        "model": {
            "feature_handler": "Alpha158",
            "candidate": "LightGBM",
            "common_features_one_load": True,
            "seed_base": 20261102,
            "num_boost_round": 80,
            "early_stopping_rounds": 10,
            "num_leaves": 16,
            "n_jobs": 2,
        },
        "segments": {
            "train_origin": ["2018-01-01", train_end],
            "validation_origin": [validation_anchor, validation_end],
            "confirmation_origin": [test_start, test_end],
            "max_horizon_sessions_purged_between_segments": max_h,
            "confirmation_labels_mature_through": test_mature_end,
            "label_fit_cutoff": train_end,
        },
        "target_contract": "C[t+h]/C[t]-1 at h=1/2/3 Qlib sessions, cross-sectionally z-normalized by the handler for ranking metrics",
        "horizons": report_horizons,
        "rows": result_rows,
        "limits": [
            "This is a retrospective replay, not a prediction artifact archived at the historical forecast origin.",
            "The P3 scores are a retrospective same-row replay, not contemporaneous Lumo daily forecasts.",
            "The 22-session confirmation interval is too short for a broad performance claim; no confidence interval or significance test is included.",
            "Public Qlib provider history and CSI300 constituents/adjustment lineage are not independently certified as authoritative market data.",
            "Metrics are cross-sectional ranking/relative-direction diagnostics, not calibrated raw-return error or absolute market direction.",
            "The GitHub CSI300 archive has no declared license; do not redistribute or productize without rights review.",
        ],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
    print("F4_QLIB_HORIZON_EVAL_OK " + json.dumps({"rows": len(result_rows), "horizons": report_horizons}, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
