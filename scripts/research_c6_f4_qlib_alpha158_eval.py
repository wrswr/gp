import hashlib
import json
import os
import sys
from pathlib import Path

import numpy as np
import qlib
from qlib.contrib.data.handler import Alpha158
from qlib.contrib.model.gbdt import LGBModel
from qlib.data.dataset import DatasetH


def main():
    data_root = Path(os.environ.get("QLIB_DATA", "/data"))
    out_path = Path(os.environ.get("QLIB_OUT", "/out/qlib_alpha158_eval.json"))
    seed = 20261102
    # Threaded bounded workers avoid a persistent multiprocessing resource
    # tracker keeping the disposable container alive after the report is written.
    qlib.init(provider_uri=str(data_root), region="cn", redis_port=-1,
              kernels=2, joblib_backend="threading")

    # Strict chronological split; the Jan 2024 interval is never used for fitting.
    handler = Alpha158(
        instruments="csi300",
        start_time="2018-01-01",
        end_time="2024-01-31",
        fit_start_time="2018-01-01",
        fit_end_time="2023-12-29",
    )
    dataset = DatasetH(
        handler=handler,
        segments={
            "train": ("2018-01-01", "2023-06-30"),
            "valid": ("2023-07-01", "2023-12-29"),
            "test": ("2024-01-02", "2024-01-31"),
        },
    )
    model = LGBModel(
        loss="mse",
        num_boost_round=80,
        early_stopping_rounds=10,
        num_leaves=16,
        learning_rate=0.05,
        max_depth=-1,
        seed=seed,
        n_jobs=2,
        verbosity=-1,
    )
    model.fit(dataset)
    pred = model.predict(dataset, segment="test")
    test = dataset.prepare("test", col_set=["feature", "label"], data_key="learn")
    label_col = test["label"].columns[0]
    actual = test[("label", label_col)].rename("actual")
    aligned = actual.to_frame().join(pred.rename("prediction"), how="inner").dropna()

    # Select a reproducible 100 securities independently within each date.
    rows = []
    date_level = aligned.index.names.index("datetime")
    instrument_level = aligned.index.names.index("instrument")
    for date, daily in aligned.groupby(level="datetime", sort=True):
        ranked = sorted(
            daily.index,
            key=lambda idx: hashlib.sha256(
                f"{seed}|{idx[date_level]}|{idx[instrument_level]}".encode("utf-8")
            ).hexdigest(),
        )
        chosen = set(ranked[: min(100, len(ranked))])
        for idx, row in daily.iterrows():
            if idx in chosen:
                rows.append(
                    {
                        "date": str(idx[date_level])[:10],
                        "instrument": str(idx[instrument_level]),
                        "prediction": float(row["prediction"]),
                        "actual": float(row["actual"]),
                    }
                )
    if not rows:
        raise RuntimeError("empty aligned test sample")

    pred_v = np.asarray([r["prediction"] for r in rows], dtype=float)
    actual_v = np.asarray([r["actual"] for r in rows], dtype=float)
    errors = pred_v - actual_v
    dir_mask = (pred_v != 0) & (actual_v != 0)
    report = {
        "schema": "c6-f4-qlib-alpha158-retrospective-v1",
        "status": "exploratory_not_acceptance",
        "qlib_version": qlib.__version__,
        "model": "LightGBM Alpha158",
        "seed": seed,
        "train": ["2018-01-01", "2023-06-30"],
        "validation": ["2023-07-01", "2023-12-29"],
        "test": ["2024-01-02", "2024-01-31"],
        "label": handler.get_label_config()[0][0],
        "test_requested_rows": int(len(test)),
        "test_aligned_rows": int(len(aligned)),
        "daily_eligible_counts": {
            str(date.date()): int(len(daily))
            for date, daily in aligned.groupby(level="datetime", sort=True)
        },
        "daily_selected_counts": {
            date: sum(1 for row in rows if row["date"] == date)
            for date in sorted({row["date"] for row in rows})
        },
        "requested_sample_rows": int(len(rows)),
        "excluded_or_unaligned_rows": int(len(test) - len(aligned)),
        "not_selected_by_seed": int(len(aligned) - len(rows)),
        "mae": float(np.mean(np.abs(errors))),
        "rmse": float(np.sqrt(np.mean(errors**2))),
        "zero_return_mae": float(np.mean(np.abs(actual_v))),
        "zero_return_rmse": float(np.sqrt(np.mean(actual_v**2))),
        "directional_accuracy": float(np.mean(np.sign(pred_v[dir_mask]) == np.sign(actual_v[dir_mask]))),
        "directional_rows": int(dir_mask.sum()),
        "rows": rows,
        "caveats": [
            "Qlib public daily bars and current csi300 instrument intervals; source PIT availability and corporate-action lineage are not independently certified.",
            "One chronological month and a retrospective fitted model are exploratory only; not a contemporaneously archived forecast.",
            "Do not present as Lumo daily forecast accuracy or production acceptance.",
        ],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
    print(
        "F4_QLIB_EVAL_OK "
        + json.dumps(
            {k: report[k] for k in ("qlib_version", "test_requested_rows", "test_aligned_rows", "requested_sample_rows", "mae", "zero_return_mae", "directional_accuracy")},
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
