"""Date-cluster bootstrap for a frozen C6 F4 Qlib horizon result.

This postprocessor performs no model fitting and reads only the result JSON.
Intervals are descriptive percentile intervals over dates, not p-values or a
replacement for a longer untouched confirmation period.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def interval(values: np.ndarray) -> dict[str, float]:
    return {
        "mean": float(np.mean(values)),
        "ci95_low": float(np.quantile(values, 0.025)),
        "ci95_high": float(np.quantile(values, 0.975)),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--draws", type=int, default=10_000)
    args = parser.parse_args()
    source = args.input.resolve(strict=True)
    target = args.output.resolve()
    if target.exists() or args.draws < 1_000:
        raise SystemExit("output must be fresh and draws must be >= 1000")

    report = json.loads(source.read_text(encoding="utf-8"))
    rows = report.get("rows")
    if report.get("status") != "exploratory_retrospective_not_formal_acceptance":
        raise SystemExit("unexpected source status")
    if not isinstance(rows, list) or len(rows) != 6_600:
        raise SystemExit("expected exact 6,600-row frozen source")

    by_horizon_date: dict[int, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        by_horizon_date[int(row["horizon_sessions"])][str(row["date"])].append(row)

    output: dict[str, object] = {
        "schema": "c6-f4-date-cluster-bootstrap-v1",
        "status": "exploratory_uncertainty_not_formal_acceptance",
        "input_sha256": sha256(source),
        "method": "paired percentile bootstrap resampling whole confirmation dates; 100 rows/date; no p-values",
        "draws": args.draws,
        "seed_base": 20261103,
        "horizons": {},
    }
    horizon_results: dict[str, object] = {}

    for horizon in (1, 2, 3):
        day_map = by_horizon_date[horizon]
        dates = sorted(day_map)
        if len(dates) != 22 or any(len(day_map[day]) != 100 for day in dates):
            raise SystemExit(f"h={horizon}: expected 22 dates x 100 rows")
        metric_names = ("qlib", "p3", "zero")
        daily: dict[str, dict[str, list[float]]] = {
            name: {metric: [] for metric in ("mae", "mse", "direction", "rank_ic")}
            for name in metric_names
        }
        for day in dates:
            frame = pd.DataFrame(day_map[day])
            actual = frame["actual_cross_sectional_label_z"].to_numpy(dtype=float)
            predictions = {
                "qlib": frame["qlib_prediction_z"].to_numpy(dtype=float),
                "p3": frame["p3_retrospective_score_z"].to_numpy(dtype=float),
                "zero": np.zeros_like(actual),
            }
            if not np.isfinite(actual).all() or any(not np.isfinite(p).all() for p in predictions.values()):
                raise SystemExit(f"h={horizon} {day}: non-finite values")
            for name, pred in predictions.items():
                error = pred - actual
                daily[name]["mae"].append(float(np.mean(np.abs(error))))
                daily[name]["mse"].append(float(np.mean(error**2)))
                if name != "zero":
                    valid = (pred != 0) & (actual != 0)
                    if not valid.any():
                        raise SystemExit(f"h={horizon} {day}: no directional rows for {name}")
                    daily[name]["direction"].append(
                        float(np.mean(np.sign(pred[valid]) == np.sign(actual[valid])))
                    )
                daily[name]["rank_ic"].append(
                    float(pd.Series(pred).corr(pd.Series(actual), method="spearman"))
                    if name != "zero" else float("nan")
                )

        rng = np.random.default_rng(20261103 + horizon)
        sampled_days = rng.integers(0, len(dates), size=(args.draws, len(dates)))
        samples: dict[str, dict[str, np.ndarray]] = {}
        for name in metric_names:
            samples[name] = {}
            for metric in ("mae", "mse", "direction", "rank_ic"):
                if name == "zero" and metric in ("direction", "rank_ic"):
                    continue
                values = np.asarray(daily[name][metric], dtype=float)
                if not np.isfinite(values).all():
                    raise SystemExit(f"h={horizon} {name} {metric}: non-finite daily statistic")
                samples[name][metric] = values[sampled_days].mean(axis=1)
            samples[name]["rmse"] = np.sqrt(samples[name]["mse"])

        metrics: dict[str, object] = {}
        for name in metric_names:
            metrics[name] = {
                metric: interval(draws)
                for metric, draws in samples[name].items()
                if metric != "mse"
            }
        paired = {
            "qlib_minus_zero_mae": interval(samples["qlib"]["mae"] - samples["zero"]["mae"]),
            "qlib_minus_zero_rmse": interval(samples["qlib"]["rmse"] - samples["zero"]["rmse"]),
            "p3_minus_zero_mae": interval(samples["p3"]["mae"] - samples["zero"]["mae"]),
            "p3_minus_qlib_direction": interval(samples["p3"]["direction"] - samples["qlib"]["direction"]),
            "p3_minus_qlib_rank_ic": interval(samples["p3"]["rank_ic"] - samples["qlib"]["rank_ic"]),
        }
        horizon_results[str(horizon)] = {
            "rows": len(dates) * 100,
            "date_clusters": len(dates),
            "metrics": metrics,
            "paired_differences": paired,
        }

    output["horizons"] = horizon_results
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(output, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")
    print(json.dumps({"status": output["status"], "input_sha256": output["input_sha256"], "draws": args.draws, "horizons": horizon_results}, sort_keys=True))


if __name__ == "__main__":
    main()
