"""Single, explicitly exploratory C1 comparison. Reads production artifacts only.

This script writes only below the configured research root. The dated test
split was already examined by prior experiments; results must never be
described as blind, confirmation, or deployment evidence.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ.get("LUMO_RESEARCH_ROOT", PROJECT_ROOT))
PROD = PROJECT_ROOT
OUT = LAB / "lab_tmp" / "results" / "intraday_c1_exploration_20261022"
DATA = PROD / "runtime/research/intraday_calibration_v2/feature_dataset.npz"
BASELINE_MODEL = LAB / "lab_tmp/models/frozen_mainboard_v2.json"
BASELINE_DATA = PROD / "runtime/research/intraday_calibration_v2/candidate_model.json"
MANIFEST = PROD / "runtime/research/intraday_calibration_v2/dataset_manifest.json"
sys.dont_write_bytecode = True
sys.path.insert(0, str(LAB))
from analysis.intraday_calibrated_model import FEATURES, calibrated_values, neutral_band  # noqa: E402

SEED = 20261022
HORIZON_COL = 0
HORIZON = 5


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def labels(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    band = neutral_band(x, HORIZON)
    return np.where(y > band, 2, np.where(y < -band, 0, 1)).astype(np.int8)


def load_amount_12_map(manifest: dict) -> tuple[dict[tuple[str, int, int], float], dict]:
    """Build latest-12-completed-bar median amount keyed by day,slot,code."""
    from analysis.intraday_calibrated_model import SLOT_MINUTES

    code_info = manifest["stocks"]
    values: dict[tuple[str, int, int], float] = {}
    errors: list[str] = []
    for info in code_info:
        code = str(info["code"])
        numeric = int(code.split(".")[-1])
        path = Path(info["file"])
        if not path.exists():
            errors.append(f"missing:{code}")
            continue
        try:
            frame = pd.read_csv(path, dtype={"date": str, "time": str, "amount": str})
            digits = frame["time"].astype(str).str.zfill(17)
            minute = digits.str[8:10].astype(int) * 60 + digits.str[10:12].astype(int)
            slot_map = {minute_value: i for i, minute_value in enumerate(SLOT_MINUTES)}
            frame["slot"] = minute.map(slot_map)
            frame = frame.dropna(subset=["slot"]).copy()
            frame["slot"] = frame["slot"].astype(int)
            frame["amount_num"] = pd.to_numeric(frame["amount"], errors="coerce")
            frame["amount_12"] = frame.groupby("date", sort=False)["amount_num"].transform(
                lambda s: s.rolling(12, min_periods=6).median()
            )
            for day, slot, amount in zip(frame["date"], frame["slot"], frame["amount_12"]):
                values[(str(day), int(slot), numeric)] = float(amount) if pd.notna(amount) and amount > 0 else float("nan")
        except Exception as exc:  # preserve row provenance and stop if nontrivial
            errors.append(f"read_error:{code}:{type(exc).__name__}:{exc}")
    return values, {"selected_stock_files": len(code_info), "amount_rows": len(values), "errors": errors}


def context_features(x: np.ndarray, day: np.ndarray, code: np.ndarray,
                     amount_map: dict[tuple[str, int, int], float]) -> tuple[np.ndarray, dict]:
    """Market context plus four fixed, causal interactions for one split."""
    slot = np.rint(x[:, FEATURES.index("slot_fraction")] * 47).astype(np.int16)
    ret3 = x[:, FEATURES.index("return_3")].astype(np.float64)
    vol12 = x[:, FEATURES.index("volatility_12")].astype(np.float64)
    close_position = x[:, FEATURES.index("close_position")].astype(np.float64)
    amount12 = np.asarray([
        amount_map.get((str(d), int(s), int(c)), np.nan)
        for d, s, c in zip(day, slot, code)
    ], dtype=np.float64)
    frame = pd.DataFrame({"day": day.astype(str), "slot": slot, "ret3": ret3,
                          "vol12": vol12, "amount12": amount12})
    grp = frame.groupby(["day", "slot"], sort=False)
    ctx = grp.agg(
        breadth=("ret3", lambda s: float((s > 0).mean())),
        median_return_3=("ret3", "median"),
        dispersion_return_3=("ret3", "std"),
        market_n=("ret3", "size"),
    )
    ctx["dispersion_return_3"] = ctx["dispersion_return_3"].fillna(0.0)
    centered_breadth = (ctx["breadth"] - 0.5).to_numpy()
    thin = ctx["market_n"] < 10
    if thin.any():
        ctx.loc[thin, ["breadth", "median_return_3", "dispersion_return_3"]] = 0.0
    frame["liq_rank"] = frame.groupby(["day", "slot"], sort=False)["amount12"].rank(method="average", pct=True)
    frame["vol_rank"] = frame.groupby(["day", "slot"], sort=False)["vol12"].rank(method="average", pct=True)
    frame["thin"] = frame.groupby(["day", "slot"], sort=False)["ret3"].transform("size") < 10
    frame.loc[frame["thin"], ["liq_rank", "vol_rank"]] = 0.5
    index = pd.MultiIndex.from_arrays([day.astype(str), slot])
    fields = ctx.reindex(index)
    breadth = fields["breadth"].to_numpy(dtype=np.float64)
    median = fields["median_return_3"].to_numpy(dtype=np.float64)
    dispersion = fields["dispersion_return_3"].to_numpy(dtype=np.float64)
    liq_rank = frame["liq_rank"].fillna(0.5).to_numpy(dtype=np.float64)
    vol_rank = frame["vol_rank"].fillna(0.5).to_numpy(dtype=np.float64)
    centered = breadth - 0.5
    extra = np.column_stack((
        breadth,
        median,
        dispersion,
        centered * liq_rank,
        centered * vol_rank,
        median * ret3,
        centered * close_position,
    )).astype(np.float32)
    diagnostics = {
        "rows": int(len(x)),
        "sampled_day_slots": int(len(ctx)),
        "fraction_slots_with_10plus_names": float((~thin).mean()) if len(thin) else 0.0,
        "median_sample_names_per_day_slot": float(frame.groupby(["day", "slot"]).size().median()) if len(frame) else 0.0,
        "missing_amount12_rows": int((~np.isfinite(amount12)).sum()),
        "feature_names": ["breadth_positive_return_3", "median_return_3", "dispersion_return_3",
                          "breadth_centered_x_amount12_percentile", "breadth_centered_x_volatility12_percentile",
                          "median_return3_x_stock_return3", "breadth_centered_x_close_position"],
    }
    return np.column_stack((x, extra)).astype(np.float32), diagnostics


def prior_fit(y: np.ndarray, x: np.ndarray, day: np.ndarray) -> tuple[np.ndarray, dict, dict]:
    """Fit Laplace-smoothed B-MAJ and B1 on training rows only."""
    lab = labels(x, y)
    counts = np.bincount(lab, minlength=3)
    bmaj = (counts + 1.0) / (len(lab) + 3.0)
    slot = np.rint(x[:, FEATURES.index("slot_fraction")] * 47).astype(np.int16)
    ex = x[:, FEATURES.index("shenzhen")].astype(int)
    table: dict[tuple[int, int], np.ndarray] = {}
    detail = {}
    for exchange in (0, 1):
        exmask = ex == exchange
        ex_counts = np.bincount(lab[exmask], minlength=3)
        ex_prob = (ex_counts + 1.0) / (int(exmask.sum()) + 3.0) if exmask.any() else bmaj
        for sl in range(48):
            m = exmask & (slot == sl)
            n_days = len(np.unique(day[m]))
            c = np.bincount(lab[m], minlength=3)
            if int(m.sum()) >= 2000 and n_days >= 20:
                probs = (c + 1.0) / (int(m.sum()) + 3.0)
                source = "exchange_slot"
            else:
                probs = ex_prob
                source = "exchange"
            table[(exchange, sl)] = probs
            detail[f"{exchange}:{sl}"] = {"n": int(m.sum()), "days": n_days, "source": source}
    return bmaj, table, {"counts": counts.tolist(), "bmaj": bmaj.tolist(), "b1": detail}


def b1_predict(x: np.ndarray, table: dict) -> np.ndarray:
    slot = np.rint(x[:, FEATURES.index("slot_fraction")] * 47).astype(np.int16)
    ex = x[:, FEATURES.index("shenzhen")].astype(int)
    return np.asarray([table[(int(e), int(s))] for e, s in zip(ex, slot)], dtype=np.float64)


def multiclass_brier(p: np.ndarray, y: np.ndarray) -> np.ndarray:
    return ((p - np.eye(3, dtype=np.float64)[y]) ** 2).sum(axis=1)


def multiclass_logloss(p: np.ndarray, y: np.ndarray) -> np.ndarray:
    return -np.log(np.clip(p[np.arange(len(y)), y], 1e-15, 1.0))


def block_ci(daily: pd.Series, *, seed: int) -> list[float]:
    values = daily.sort_index().to_numpy(dtype=np.float64)
    if len(values) < 10:
        return [float("nan"), float("nan")]
    rng = np.random.default_rng(seed)
    block, nboot = 5, 10000
    blocks = int(np.ceil(len(values) / block))
    starts = rng.integers(0, len(values), size=(nboot, blocks))
    ix = ((starts[:, :, None] + np.arange(block)[None, None, :]) % len(values)).reshape(nboot, -1)[:, :len(values)]
    return [float(v) for v in np.quantile(values[ix].mean(axis=1), [0.025, 0.975])]


def summarize(name: str, p: np.ndarray, y: np.ndarray, day: np.ndarray) -> dict:
    brier = multiclass_brier(p, y)
    loss = multiclass_logloss(p, y)
    pred = p.argmax(axis=1)
    daily = pd.DataFrame({"day": day.astype(str), "brier": brier, "logloss": loss,
                          "accuracy": (pred == y).astype(float)}).groupby("day").mean()
    return {"name": name, "n": int(len(y)), "days": int(len(daily)),
            "brier": float(brier.mean()), "logloss": float(loss.mean()),
            "accuracy": float((pred == y).mean()),
            "balanced_accuracy": float(np.mean([((pred == k) & (y == k)).sum() / max(1, (y == k).sum()) for k in (0, 1, 2)])),
            "class_counts_true_DNU": np.bincount(y, minlength=3).tolist(),
            "class_counts_pred_DNU": np.bincount(pred, minlength=3).tolist(),
            "daily_accuracy_mean": float(daily.accuracy.mean()),
            "brier_daily_sd": float(daily.brier.std(ddof=1)),
            "daily": daily.round(8).reset_index().to_dict("records")}


def paired_gain(candidate_p: np.ndarray, base_p: np.ndarray, y: np.ndarray, day: np.ndarray, tag: str) -> dict:
    gain = multiclass_brier(base_p, y) - multiclass_brier(candidate_p, y)
    daily = pd.DataFrame({"day": day.astype(str), "gain": gain}).groupby("day").gain.mean()
    return {"comparison": tag, "mean_brier_gain_base_minus_candidate": float(gain.mean()),
            "relative_brier_gain_pct": float(100.0 * gain.mean() / multiclass_brier(base_p, y).mean()),
            "five_session_circular_block_bootstrap_95_ci": block_ci(daily, seed=SEED + len(tag)),
            "positive_days_pct": float((daily > 0).mean() * 100),
            "days": int(len(daily))}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    amount_map, amount_diag = load_amount_12_map(manifest)
    artifact = json.loads(BASELINE_MODEL.read_text(encoding="utf-8"))
    baseline_record = json.loads(BASELINE_DATA.read_text(encoding="utf-8"))
    data = np.load(DATA, allow_pickle=False)
    results = {
        "status": "exploratory_only_prior_test_period_seen",
        "never_confirmation_or_deployment_evidence": True,
        "seed": SEED,
        "target": "legacy frozen next scheduled 5-minute slot close return; excludes slot 23 (11:30 -> 13:05 lunch-crossing) from every split; exact wall-clock target otherwise",
        "label": "frozen neutral_band(x,5); order DOWN/NEUTRAL/UP",
        "candidate": "StandardScaler(train only)+LogisticRegression(L2,C=1.0,lbfgs; no calibration/search) on 21 frozen OHLCV/time features + 3 market context features + 4 predeclared interactions",
        "data_sources": {"feature_dataset": str(DATA), "frozen_model": str(BASELINE_MODEL), "candidate_model_description": str(BASELINE_DATA),
                         "sha256_feature_dataset": sha256(DATA), "sha256_frozen_model": sha256(BASELINE_MODEL),
                         "sha256_candidate_model_description": sha256(BASELINE_DATA)},
        "source_data": "BaoStock historical 5m bars; personal local exploratory evaluation only; provider terms not resolved; no distribution",
        "amount_data": amount_diag,
        "splits": {},
    }

    def split_arrays(split: str):
        x = data[f"{split}_x"]
        y = data[f"{split}_y"][:, HORIZON_COL]
        day = data[f"{split}_day"].astype(str)
        code = data[f"{split}_code"].astype(np.int64)
        # Same next slot is exactly +5 wall-clock except 11:30 -> 13:05.
        slot = np.rint(x[:, FEATURES.index("slot_fraction")] * 47).astype(np.int16)
        # Construct same-time cross-section before target-availability filtering,
        # so missing future labels cannot change the current feature snapshot.
        aug, diag = context_features(x, day, code, amount_map)
        valid = np.isfinite(y) & (slot != 23)
        return x[valid], y[valid], day[valid], code[valid], slot[valid], aug[valid], diag

    train_x, train_y, train_day, train_code, train_slot, train_aug, train_diag = split_arrays("train")
    train_labels = labels(train_x, train_y)
    # Causal, training-only standardization and fixed L2 logistic candidate.
    med = np.nanmedian(train_aug, axis=0)
    med = np.where(np.isfinite(med), med, 0.0)
    train_aug = np.where(np.isfinite(train_aug), train_aug, med).astype(np.float64)
    scaler = StandardScaler().fit(train_aug)
    train_scaled = scaler.transform(train_aug)
    clf = LogisticRegression(C=1.0, penalty="l2", solver="lbfgs", max_iter=1200,
                             random_state=SEED)
    clf.fit(train_scaled, train_labels)
    bmaj, b1_table, prior_diag = prior_fit(train_y, train_x, train_day)
    results["training"] = {"n": int(len(train_y)), "days": int(len(np.unique(train_day))),
                           "stocks": int(len(np.unique(train_code))), "context": train_diag,
                           "class_counts_DNU": np.bincount(train_labels, minlength=3).tolist(),
                           "B_MAJ": bmaj.tolist(), "prior_fit": prior_diag,
                           "logistic_classes": clf.classes_.tolist(), "logistic_iterations": clf.n_iter_.tolist(),
                           "scaler_mean_sha256": hashlib.sha256(scaler.mean_.tobytes()).hexdigest()}

    for split in ("validation", "test"):
        x, y, day, code, slots, aug, diag = split_arrays(split)
        truth = labels(x, y)
        aug = np.where(np.isfinite(aug), aug, med).astype(np.float64)
        candidate = clf.predict_proba(scaler.transform(aug))
        # align candidate columns to fixed DOWN/NEUTRAL/UP order
        candidate = candidate[:, np.argsort(clf.classes_)]
        frozen = calibrated_values(artifact["horizons"]["5"], x)[1]
        bm = np.repeat(bmaj[None, :], len(x), axis=0)
        b1 = b1_predict(x, b1_table)
        # Exact same scored rows for every model, excluding cross-lunch 11:30 labels.
        raw_split_x = data[f"{split}_x"]
        raw_split_y = data[f"{split}_y"][:, HORIZON_COL]
        raw_split_slot = np.rint(raw_split_x[:, FEATURES.index("slot_fraction")] * 47).astype(np.int16)
        excluded_lunch_rows = int(np.sum(np.isfinite(raw_split_y) & (raw_split_slot == 23)))
        m = {"n": int(len(y)), "days": int(len(np.unique(day))), "stocks": int(len(np.unique(code))),
             "exchange_stocks": {
                 "sh": int(len(np.unique(code[x[:, FEATURES.index("shenzhen")] == 0]))),
                 "sz": int(len(np.unique(code[x[:, FEATURES.index("shenzhen")] == 1])))},
             "target_slot_coverage": {"11:30_cross_lunch_rows_removed": excluded_lunch_rows,
                                      "all_same_sample_models": True},
             "context": diag,
             "models": [summarize("C1_logistic", candidate, truth, day),
                        summarize("B0_frozen_forest", frozen, truth, day),
                        summarize("B_MAJ_train_prior", bm, truth, day),
                        summarize("B1_exchange_slot_train_prior", b1, truth, day)],
             "paired_brier_gain": [paired_gain(candidate, frozen, truth, day, "C1_vs_B0"),
                                   paired_gain(candidate, bm, truth, day, "C1_vs_B_MAJ"),
                                   paired_gain(candidate, b1, truth, day, "C1_vs_B1")],
             "C1_class_accuracy_vs_baselines_pp": {"B0": float(100*(summarize("C1", candidate, truth, day)["accuracy"] - summarize("B0", frozen, truth, day)["accuracy"])),
                                                    "B_MAJ": float(100*(summarize("C1", candidate, truth, day)["accuracy"] - summarize("B_MAJ", bm, truth, day)["accuracy"])),
                                                    "B1": float(100*(summarize("C1", candidate, truth, day)["accuracy"] - summarize("B1", b1, truth, day)["accuracy"]))}}
        results["splits"][split] = m

    results["limitations"] = [
        "All train/calibration/validation/test periods in this annual dataset were inspected by previous model research; all numbers are exploratory and cannot establish independent OOS performance.",
        "The source universe is a 360-stock research sample (200 SH,160 SZ), not the full point-in-time A-share main-board universe; market breadth and amount ranks are computed only across rows available in that sample.",
        "The prebuilt dataset uses next scheduled slot labels. The 11:30 cross-lunch row is excluded here, but historical production B0 training itself included this row; label completeness, PIT universe and provider rights remain unverified.",
        "No transaction-cost or trading-return test is performed. A five-minute classification score is not investment profitability.",
        "The existing C1 spec's amount percentile is approximated by the median notional amount over the latest 12 completed 5m bars and ranked among the 360 sampled names at the same endpoint."
    ]
    (OUT / "exploration_metrics.json").write_text(json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"output": str(OUT / "exploration_metrics.json"), "train_n": results["training"]["n"],
                      "validation": results["splits"]["validation"]["models"],
                      "test": results["splits"]["test"]["models"],
                      "paired": results["splits"]["test"]["paired_brier_gain"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
