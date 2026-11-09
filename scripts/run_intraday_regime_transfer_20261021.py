"""Run the preregistered, historical-only 5m regime-transfer study.

Consumes only the isolated bars directory created by
fetch_intraday_regime_transfer_20261021.py. Never writes a serving artifact.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier, ExtraTreesRegressor

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runtime/research/intraday_regime_transfer_20261021"
sys.path.insert(0, str(ROOT))
from analysis.intraday_calibrated_model import FEATURES, HORIZONS, VERSION, feature_frame, neutral_band

SEED = 20261021
ALPHAS = (0.0, 0.25, 0.5, 0.75, 1.0)
CAPS = {"train": 1200, "calibration": 250, "test": 450}
RAW_BAR_FIELDS = ("date", "time", "code", "open", "high", "low", "close", "volume", "amount")
PRODUCTION = ROOT / "runtime/models/intraday/mainboard_v2.json"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def preregistered_labels(x: np.ndarray, y: np.ndarray, horizon: int) -> np.ndarray:
    band = neutral_band(x, horizon)
    return np.where(y > band, 2, np.where(y < -band, 0, 1)).astype(np.int8)


def target_label_status(anchor_slot: np.ndarray, target_slot: np.ndarray, target_volume: np.ndarray, steps: int,
                        anchor_close: np.ndarray | None = None, target_close: np.ndarray | None = None) -> np.ndarray:
    """Return 0=valid, 1=no same-day target, 2=noncontiguous slot, 3=zero volume, 4=invalid price."""
    anchor = np.asarray(anchor_slot, dtype=float)
    target = np.asarray(target_slot, dtype=float)
    volume = np.asarray(target_volume, dtype=float)
    status = np.zeros(anchor.shape, dtype=np.uint8)
    available = np.isfinite(target)
    status[~available] = 1
    delta = target - anchor
    noncontiguous = available & (delta != steps)
    status[noncontiguous] = 2
    zero_volume = available & (delta == steps) & (~np.isfinite(volume) | (volume <= 0))
    status[zero_volume] = 3
    if anchor_close is not None and target_close is not None:
        anchor_price = np.asarray(anchor_close, dtype=float)
        target_price = np.asarray(target_close, dtype=float)
        invalid_price = (available & (delta == steps) & np.isfinite(volume) & (volume > 0)
                         & (~np.isfinite(anchor_price) | (anchor_price <= 0)
                            | ~np.isfinite(target_price) | (target_price <= 0)))
        status[invalid_price] = 4
    return status


def prepare_dataset(registration: dict, download: dict, stocks: list[dict]) -> dict:
    rng_codes = sorted(row["code"] for row in stocks)
    chunks: dict[tuple[str, str], list[tuple]] = {}
    for fold in registration["folds"]:
        for split in ("train", "calibration", "test"):
            chunks[(fold["name"], split)] = []

    hash_by_code = {}
    raw_integrity = {}
    label_audit = {f"{fold['name']}.{split}": {str(h): {"sampled_anchors": 0, "valid_labels": 0,
        "no_same_day_target": 0, "noncontiguous_target_slot": 0, "zero_volume_target": 0, "invalid_price": 0}
        for h in HORIZONS} for fold in registration["folds"] for split in ("train", "calibration", "test")}
    started = time.monotonic()
    for index, code in enumerate(rng_codes, 1):
        lookup = code.replace(".", "_")
        row = download["results"].get(code)
        if not row or row.get("status") != "ok":
            continue
        path = OUT / "bars" / f"{lookup}.csv.gz"
        raw = pd.read_csv(path, dtype={"time": str, "date": str})
        actual_first = str(raw.iloc[0]["date"]) + " " + str(raw.iloc[0]["time"])
        actual_last = str(raw.iloc[-1]["date"]) + " " + str(raw.iloc[-1]["time"])
        if len(raw) != int(row.get("rows") or 0) or actual_first != row.get("first") or actual_last != row.get("last"):
            raise RuntimeError(f"Downloaded-bar manifest mismatch for {code}: rows={len(raw)}, first={actual_first}, last={actual_last}")
        if tuple(raw.columns) != RAW_BAR_FIELDS:
            raise RuntimeError(f"Unexpected raw fields for {code}: {list(raw.columns)}")
        per_day_time_counts = raw.groupby("date")["time"].nunique()
        non_48_bar_days = {str(day): int(count) for day, count in per_day_time_counts.items() if int(count) != 48}
        raw_integrity[code] = {
            "rows": int(len(raw)), "first": actual_first, "last": actual_last,
            "observed_trading_dates": int(len(per_day_time_counts)),
            "days_with_48_distinct_timestamps": int((per_day_time_counts == 48).sum()),
            "days_with_non48_timestamps": len(non_48_bar_days),
            "non48_day_timestamp_counts": non_48_bar_days,
            "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        digits = raw["time"].astype(str).str.zfill(17)
        raw["date"] = raw["date"].astype(str).str[:10] + " " + digits.str[8:10] + ":" + digits.str[10:12] + ":00"
        frame = feature_frame(raw, code)
        if frame.empty:
            continue
        digest = int(hashlib.sha256(code[-6:].encode()).hexdigest()[:8], 16)
        heldout = digest % 5 == 0
        hash_by_code[code] = heldout
        grouped = frame.groupby("day", sort=False)
        ys, cross_lunch_targets, label_statuses = [], [], []
        for horizon in HORIZONS:
            steps = horizon // 5
            target = grouped["close"].shift(-steps)
            target_slot = grouped["slot"].shift(-steps)
            target_volume = grouped["volume"].shift(-steps)
            target_close = target
            value = (target / frame["close"] - 1) * 100
            statuses = target_label_status(frame["slot"].to_numpy(), target_slot.to_numpy(), target_volume.to_numpy(), steps,
                                           frame["close"].to_numpy(), target_close.to_numpy())
            ys.append(value.where(statuses == 0).to_numpy(dtype=np.float32))
            label_statuses.append(statuses)
            cross_lunch_targets.append(((frame["slot"].to_numpy() < 24)
                & (target_slot.to_numpy() >= 24)
                & ((target_slot.to_numpy() - frame["slot"].to_numpy()) == steps)))
        x = frame[list(FEATURES)].to_numpy(dtype=np.float32)
        y = np.column_stack(ys).astype(np.float32)
        cross_lunch = np.column_stack(cross_lunch_targets).astype(bool)
        label_status = np.column_stack(label_statuses).astype(np.uint8)
        days = frame["day"].to_numpy(dtype="U10")
        eligible = frame["usable"].to_numpy(dtype=bool)
        for fold_index, fold in enumerate(registration["folds"], 1):
            windows = {
                "train": (registration["analysis_start"], fold["train_end"]),
                "calibration": (fold["cal_start"], fold["cal_end"]),
                "test": (fold["test_start"], fold["test_end"]),
            }
            for split, (start, end) in windows.items():
                if heldout and split != "test":
                    continue
                mask = eligible & (days >= start) & (days <= end)
                rows = np.flatnonzero(mask)
                cap = CAPS[split]
                if len(rows) > cap:
                    # Independent deterministic sampling per stock/fold/split.
                    rng = np.random.default_rng(SEED + fold_index * 1_000_000 + int(code[-6:]) * 10 + (0 if split == "train" else 1 if split == "calibration" else 2))
                    rows = np.sort(rng.choice(rows, cap, replace=False))
                if len(rows):
                    audit_key = f"{fold['name']}.{split}"
                    for j, horizon in enumerate(HORIZONS):
                        statuses = label_status[rows, j]
                        audit = label_audit[audit_key][str(horizon)]
                        audit["sampled_anchors"] += int(len(rows))
                        audit["valid_labels"] += int((statuses == 0).sum())
                        audit["no_same_day_target"] += int((statuses == 1).sum())
                        audit["noncontiguous_target_slot"] += int((statuses == 2).sum())
                        audit["zero_volume_target"] += int((statuses == 3).sum())
                        audit["invalid_price"] += int((statuses == 4).sum())
                    chunks[(fold["name"], split)].append((x[rows], y[rows], days[rows], np.full(len(rows), code, dtype="U9"), np.full(len(rows), heldout, dtype=bool), cross_lunch[rows]))
        if index % 40 == 0:
            print(f"features {index}/{len(rng_codes)} stocks", flush=True)

    arrays: dict[str, np.ndarray] = {}
    counts = {}
    valid_label_counts = {}
    for (fold_name, split), parts in chunks.items():
        if not parts:
            counts[f"{fold_name}.{split}"] = 0
            continue
        merged = [np.concatenate([part[col] for part in parts]) for col in range(6)]
        for name, value in zip(("x", "y", "day", "code", "holdout", "cross_lunch"), merged):
            arrays[f"{fold_name}_{split}_{name}"] = value
        counts[f"{fold_name}.{split}"] = int(len(merged[0]))
        valid_label_counts[f"{fold_name}.{split}"] = {str(h): int(np.isfinite(merged[1][:, j]).sum()) for j, h in enumerate(HORIZONS)}
        print(f"{fold_name}.{split}: {len(merged[0]):,} sampled rows", flush=True)

    # The audit categories must reconcile exactly to the label mask consumed by
    # the scorer; otherwise the report would describe a different sample.
    for fold in registration["folds"]:
        for split in ("train", "calibration", "test"):
            key = f"{fold['name']}.{split}"
            for horizon in HORIZONS:
                audit = label_audit[key][str(horizon)]
                expected_valid = valid_label_counts.get(key, {}).get(str(horizon), 0)
                if audit["valid_labels"] != expected_valid:
                    raise RuntimeError(
                        f"Label audit mismatch for {key} +{horizon}m: "
                        f"audit={audit['valid_labels']}, scorer={expected_valid}"
                    )

    dataset_path = OUT / "feature_dataset.npz"
    np.savez_compressed(dataset_path, **arrays)
    dataset_hash = hashlib.sha256(dataset_path.read_bytes()).hexdigest()
    (OUT / "feature_manifest.json").write_text(json.dumps({
        "feature_version": registration["feature_version"],
        "feature_names": list(FEATURES),
        "folds": registration["folds"],
        "counts": counts,
        "valid_label_counts": valid_label_counts,
        "label_audit_by_fold_split_horizon": label_audit,
        "stocks_with_features": len(hash_by_code),
        "heldout_stocks": sum(hash_by_code.values()),
        "fit_stocks": len(hash_by_code) - sum(hash_by_code.values()),
        "raw_bar_fields": list(RAW_BAR_FIELDS),
        "order_book_fields_present": False,
        "trade_side_fields_present": False,
        "feature_stock_codes": sorted(hash_by_code),
        "raw_integrity_by_stock": raw_integrity,
        "sampling_caps": CAPS,
        "seed": SEED,
        "dataset_sha256": dataset_hash,
        "raw_bar_manifest_sha256": hashlib.sha256((OUT / "download_manifest.json").read_bytes()).hexdigest(),
        "production_model_sha256_before": hashlib.sha256(PRODUCTION.read_bytes()).hexdigest(),
        "preparation_runtime_seconds": round(time.monotonic() - started, 2),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "data_integrity.json").write_text(json.dumps({
        "download_manifest_sha256": hashlib.sha256((OUT / "download_manifest.json").read_bytes()).hexdigest(),
        "raw_fields": list(RAW_BAR_FIELDS),
        "order_book_fields_present": False,
        "trade_side_fields_present": False,
        "stocks_verified": len(raw_integrity),
        "stocks": raw_integrity,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return arrays


def aligned_probabilities(model: ExtraTreesClassifier, x: np.ndarray) -> np.ndarray:
    raw = model.predict_proba(x)
    out = np.zeros((len(x), 3), dtype=np.float64)
    out[:, model.classes_.astype(int)] = raw
    return out


def metric(p: np.ndarray, truth: np.ndarray) -> dict:
    onehot = np.eye(3, dtype=np.float64)[truth]
    predicted = p.argmax(axis=1)
    n = len(truth)
    conf = np.bincount(truth * 3 + predicted, minlength=9).reshape(3, 3)
    names = ("down", "neutral", "up")
    recalls = {name: float(conf[i, i] / conf[i].sum()) if conf[i].sum() else None for i, name in enumerate(names)}
    present = [v for v in recalls.values() if v is not None]
    edges = np.linspace(0, 1, 6)
    class_ece, class_bins = {}, {}
    for i, name in enumerate(names):
        actual = (truth == i).astype(float)
        error = 0.0
        bins = []
        for j, (left, right) in enumerate(zip(edges[:-1], edges[1:])):
            m = (p[:, i] >= left) & ((p[:, i] < right) if j < len(edges) - 2 else (p[:, i] <= right))
            if m.any():
                mean_probability = float(p[m, i].mean())
                observed_frequency = float(actual[m].mean())
                error += float(m.mean() * abs(mean_probability - observed_frequency))
            else:
                mean_probability = observed_frequency = None
            bins.append({"left": float(left), "right": float(right), "n": int(m.sum()),
                         "mean_probability": mean_probability, "observed_frequency": observed_frequency})
        class_ece[name] = error
        class_bins[name] = bins
    confidence = p.max(axis=1)
    top_correct = (predicted == truth).astype(float)
    top_bins = []
    top_ece = 0.0
    for j, (left, right) in enumerate(zip(edges[:-1], edges[1:])):
        m = (confidence >= left) & ((confidence < right) if j < len(edges) - 2 else (confidence <= right))
        top_bins.append({"left": float(left), "right": float(right), "n": int(m.sum()),
                         "mean_confidence": float(confidence[m].mean()) if m.any() else None,
                         "observed_accuracy": float(top_correct[m].mean()) if m.any() else None})
        if m.any():
            top_ece += float(m.mean() * abs(confidence[m].mean() - top_correct[m].mean()))
    directional = predicted != 1
    actual_directional = truth != 1
    correct_directional = directional & actual_directional & (predicted == truth)
    return {
        "n": int(n),
        "brier": float(np.square(p - onehot).sum(axis=1).mean()),
        "log_loss": float(-np.log(np.clip(p[np.arange(n), truth], 1e-12, 1)).mean()),
        "accuracy": float((predicted == truth).mean()),
        "balanced_accuracy": float(np.mean(present)) if present else None,
        "recall_down_neutral_up": recalls,
        "class_counts_down_neutral_up": np.bincount(truth, minlength=3).astype(int).tolist(),
        "actual_class_share_down_neutral_up": (np.bincount(truth, minlength=3) / n).tolist() if n else [0, 0, 0],
        "predicted_class_share_down_neutral_up": (np.bincount(predicted, minlength=3) / n).tolist() if n else [0, 0, 0],
        "classwise_probability_ece": class_ece,
        "classwise_reliability_bins": class_bins,
        "top_class_reliability_bins": top_bins,
        "top_class_ece": top_ece,
        "direction_coverage": float(directional.mean()),
        "target_non_neutral_share": float(actual_directional.mean()),
        "direction_precision_neutral_counts_as_miss": float((predicted[directional] == truth[directional]).mean()) if directional.any() else None,
        "direction_recall_on_non_neutral_targets": float(correct_directional.sum() / actual_directional.sum()) if actual_directional.any() else None,
        "directional_accuracy_given_signal_and_non_neutral_target": float(correct_directional.sum() / (directional & actual_directional).sum()) if (directional & actual_directional).any() else None,
        "non_neutral_target_hit_rate_conditional": float((predicted[directional & actual_directional] == truth[directional & actual_directional]).mean()) if (directional & actual_directional).any() else None,
        "confusion_actual_rows_predicted_columns": conf.tolist(),
    }


def paired_daily_block_ci(fold_rows: list[dict], bootstrap_cfg: dict, gain_label: str = "brier") -> dict:
    rng = np.random.default_rng(int(bootstrap_cfg["seed"]))
    replicates = int(bootstrap_cfg["replicates"])
    block = int(bootstrap_cfg["block_days"])
    fold_daily = [row for row in fold_rows if row]
    values = np.empty(replicates, dtype=float)
    for rep in range(replicates):
        weighted_gain = 0.0
        total_n = 0
        for days in fold_daily:
            count = len(days)
            blocks = int(np.ceil(count / block))
            starts = rng.integers(0, count, size=blocks)
            ix = ((starts[:, None] + np.arange(block)[None, :]) % count).reshape(-1)[:count]
            sample = [days[i] for i in ix]
            weighted_gain += sum(item["gain"] * item["n"] for item in sample)
            total_n += sum(item["n"] for item in sample)
        values[rep] = weighted_gain / total_n if total_n else np.nan
    lo, hi = np.nanquantile(values, [0.025, 0.975])
    total_weighted_gain = sum(item["gain"] * item["n"] for fold in fold_daily for item in fold)
    total_rows = sum(item["n"] for fold in fold_daily for item in fold)
    return {"block_days": block, "replicates": replicates,
        f"mean_row_weighted_{gain_label}_gain": float(total_weighted_gain / total_rows) if total_rows else None,
        "ci95": [float(lo), float(hi)], "unit": "trading day blocks within fold"}


def score(arrays: dict[str, np.ndarray], registration: dict) -> dict:
    result = {"experiment": "preregistered chronological historical regime-transfer study", "live_data_used": False,
              "preregistration": "../../docs/research/preregistration_intraday_regime_transfer_20261021.md",
              "frozen_production_artifact_scored": False,
              "bootstrap_block_length_note": {
                  "trading_days": 3,
                  "basis": "fixed simplifying assumption recorded in the study configuration; not estimated from or validated against this study's daily gain series",
                  "interval_interpretation": "conditional on the fixed 3-trading-day block length; not evidence that the selected length is empirically optimal",
                  "fold_intervals_are_descriptive_only": True,
                  "changes_primary_gate": False,
              },
              "candidate_evaluation_scope": "separate fixed-configuration study estimators refit in each chronological fold; production artifact is only hash-checked for non-modification",
              "protocol_amendment_status": "according to the retained registration/amendment timeline, the direction-probability main protocol predates download and auxiliary price/coverage/lunch/time-of-day/integrity notes were recorded during collection before scoring; the initial immutable snapshot/SHA is missing, so the original content and event timing cannot be independently verified and this is not a blind trial",
              "protocol_amendments": [
                  {"registered_at": "2026-10-21T01:21:10+08:00", "change": "secondary point-price MAE/RMSE diagnostic", "test_labels_or_metrics_viewed_before_change": False},
                  {"registered_at": "2026-10-21T01:28:00+08:00", "change": "minimum sample-adequacy gates", "test_labels_or_metrics_viewed_before_change": False},
                  {"registered_at": "2026-10-21T01:32:09+08:00", "change": "lunch-boundary subgroup diagnostic", "test_labels_or_metrics_viewed_before_change": False},
                  {"registered_at": "2026-10-21T01:37:51+08:00", "change": "fixed four-bucket time-of-day frequency baseline", "test_labels_or_metrics_viewed_before_change": False},
                  {"registered_at": "2026-10-21T01:56:37+08:00", "change": "data-integrity-only label coverage reconciliation and universe/manifest/disk inventory audit; no new performance metric, baseline, subgroup, label rule, or pass criterion", "test_labels_or_metrics_viewed_before_change": False},
                  {"registered_at": "2026-10-21T01:59:17+08:00", "change": "clarify that frozen 360-code source list has no names or point-in-time ST status; keep the exact frozen codes and do not re-screen; no metric or pass-rule change", "test_labels_or_metrics_viewed_before_change": False},
                  {"registered_at": "2026-10-21T02:03:27+08:00", "change": "read-only upstream name cross-check: 360/360 frozen codes matched and zero upstream sample-formation names carried an ST marker; historical daily ST status remains unknown; no code, label, metric, or pass-rule change", "test_labels_or_metrics_viewed_before_change": False},
                  {"registered_at": "2026-10-21T02:04:34+08:00", "change": "clarify each fold refits a study estimator and production hash only proves no file write; distinguish prior already-viewed replay; no score change", "test_labels_or_metrics_viewed_before_change": False},
                  {"registered_at": "2026-10-21T02:14:04+08:00", "change": "after downloader interruption, fully validate and reconcile seven atomically published files missing from the last manifest checkpoint before resuming the frozen universe; integrity accounting only", "test_labels_or_metrics_viewed_before_change": False},
              ],
              "protocol_deviation": None, "production_model_changed": False,
              "production_model_sha256_before": hashlib.sha256(PRODUCTION.read_bytes()).hexdigest(),
              "folds": {}, "primary_horizon_minutes": 5, "primary_horizon_definition": "next +5-minute trading-bar close, not wall-clock +5 minutes; includes the same-day 11:30-to-13:05 lunch-boundary target", "cross_lunch_rows_in_primary_metrics": True, "horizon_summaries": {}}
    daily_for_ci = {h: [] for h in HORIZONS}
    daily_time_for_ci = {h: [] for h in HORIZONS}
    daily_price_for_ci = {h: [] for h in HORIZONS}
    total_started = time.monotonic()

    for fold_index, fold in enumerate(registration["folds"], 1):
        fresult = {**fold, "horizons": {}}
        fit_masks = {}
        parts = {}
        for split in ("train", "calibration", "test"):
            key = f"{fold['name']}_{split}"
            x = arrays.get(key + "_x", np.empty((0, len(FEATURES)), dtype=np.float32))
            y = arrays.get(key + "_y", np.empty((0, len(HORIZONS)), dtype=np.float32))
            parts[split] = {name: arrays.get(key + "_" + name) for name in ("x", "y", "day", "code", "holdout", "cross_lunch")}
            fresult.setdefault("split_rows", {})[split] = int(len(x))
            fresult.setdefault("split_sessions", {})[split] = int(len(np.unique(parts[split]["day"]))) if len(x) else 0
            fresult.setdefault("split_stocks", {})[split] = int(len(np.unique(parts[split]["code"]))) if len(x) else 0

        for j, horizon in enumerate(HORIZONS):
            tr, ca, te = (parts[name] for name in ("train", "calibration", "test"))
            mt = np.isfinite(tr["y"][:, j])
            mc = np.isfinite(ca["y"][:, j])
            me = np.isfinite(te["y"][:, j])
            xt, yt = tr["x"][mt], preregistered_labels(tr["x"][mt], tr["y"][mt, j], horizon)
            xc, yc = ca["x"][mc], preregistered_labels(ca["x"][mc], ca["y"][mc, j], horizon)
            xe, ye = te["x"][me], preregistered_labels(te["x"][me], te["y"][me, j], horizon)
            y_train_return = tr["y"][mt, j]
            y_cal_return = ca["y"][mc, j]
            y_test_return = te["y"][me, j]
            cross_lunch = te["cross_lunch"][me, j]
            de, ce, he = te["day"][me], te["code"][me], te["holdout"][me]
            if min(len(xt), len(xc), len(xe)) == 0:
                fresult["horizons"][str(horizon)] = {"status": "insufficient_rows", "n_train": len(xt), "n_calibration": len(xc), "n_test": len(xe)}
                continue

            exchange_col = FEATURES.index("shenzhen")
            calibration_exchanges = {int(value) for value in np.unique(xc[:, exchange_col])}
            test_exchanges = {int(value) for value in np.unique(xe[:, exchange_col])}
            if not test_exchanges.issubset(calibration_exchanges):
                fresult["horizons"][str(horizon)] = {
                    "status": "missing_exchange_calibration",
                    "missing_test_exchanges": sorted(test_exchanges - calibration_exchanges),
                    "n_train": int(len(xt)), "n_calibration": int(len(xc)), "n_test": int(len(xe)),
                }
                continue
            priors = {}
            for name, flag in (("sh", 0), ("sz", 1)):
                m = xc[:, exchange_col] == flag
                if not m.any():
                    # A partial single-exchange diagnostic can still score the
                    # exchange actually represented. Keep the absent exchange
                    # explicit; if it appears in test, the guard above marks
                    # the fold unscorable instead of inventing a prior.
                    priors[name] = None
                    continue
                priors[name] = (np.bincount(yc[m], minlength=3) / m.sum()).tolist()
            slot_feature = FEATURES.index("slot_fraction")
            cal_slot = np.clip(np.rint(xc[:, slot_feature] * 47).astype(int), 0, 47)
            cal_bucket = cal_slot // 12
            tod_priors, tod_bucket_counts, tod_fallbacks = {}, {}, {}
            for name, flag in (("sh", 0), ("sz", 1)):
                exchange_mask = xc[:, exchange_col] == flag
                if not exchange_mask.any():
                    tod_priors[name], tod_bucket_counts[name], tod_fallbacks[name] = None, [0] * 4, [True] * 4
                    continue
                tod_priors[name], tod_bucket_counts[name], tod_fallbacks[name] = [], [], []
                for bucket in range(4):
                    mask = exchange_mask & (cal_bucket == bucket)
                    count = int(mask.sum())
                    fallback = count < 1000
                    tod_bucket_counts[name].append(count)
                    tod_fallbacks[name].append(fallback)
                    tod_priors[name].append((np.bincount(yc[mask], minlength=3) / count).tolist()
                        if not fallback else priors[name])
            options = registration["classifier"]
            model = ExtraTreesClassifier(n_estimators=options["n_estimators"], max_depth=options["max_depth"],
                min_samples_leaf=options["min_samples_leaf"], max_features=options["max_features"],
                n_jobs=options["n_jobs"], random_state=SEED + 101 * fold_index + horizon).fit(xt, yt)
            raw_c = aligned_probabilities(model, xc)
            prior_c = np.asarray([priors["sz" if row[exchange_col] else "sh"] for row in xc])
            onehot_c = np.eye(3)[yc]
            alpha = min(ALPHAS, key=lambda a: float(np.square(a * raw_c + (1 - a) * prior_c - onehot_c).sum(axis=1).mean()))
            raw_e = aligned_probabilities(model, xe)
            prior_e = np.asarray([priors["sz" if row[exchange_col] else "sh"] for row in xe])
            test_slot = np.clip(np.rint(xe[:, slot_feature] * 47).astype(int), 0, 47)
            test_bucket = test_slot // 12
            time_prior_e = np.asarray([tod_priors["sz" if row[exchange_col] else "sh"][bucket]
                for row, bucket in zip(xe, test_bucket)])
            candidate = alpha * raw_e + (1 - alpha) * prior_e
            actual_returns = te["y"][me, j]
            band = neutral_band(xe, horizon)
            momentum = np.where(xe[:, FEATURES.index("return_1")] > band, 2,
                np.where(xe[:, FEATURES.index("return_1")] < -band, 0, 1)).astype(np.int8)
            cand_metric, base_metric = metric(candidate, ye), metric(prior_e, ye)
            time_prior_metric = metric(time_prior_e, ye)
            momentum_metric = metric(np.eye(3)[momentum], ye)

            price_spec = registration["amendment_before_scoring"]["price_head"]
            regressor = ExtraTreesRegressor(n_estimators=options["n_estimators"], max_depth=options["max_depth"],
                min_samples_leaf=options["min_samples_leaf"], max_features=options["max_features"],
                n_jobs=options["n_jobs"], random_state=SEED + 101 * fold_index + horizon).fit(xt, np.clip(y_train_return, *price_spec["target_clip_return_percentage_points"]))
            raw_cal_return = regressor.predict(xc)
            shrinkage = min(price_spec["shrinkage_grid"], key=lambda value: float(np.abs(value * raw_cal_return - y_cal_return).mean()))
            predicted_return = shrinkage * regressor.predict(xe)
            price_mae = np.abs(predicted_return - y_test_return)
            zero_mae = np.abs(y_test_return)
            price_rmse = np.sqrt((predicted_return - y_test_return) ** 2)
            zero_rmse = np.sqrt(y_test_return ** 2)
            price_gain = zero_mae - price_mae
            price_daily = pd.DataFrame({"day": de, "gain": price_gain}).groupby("day", sort=True).agg(gain=("gain", "mean"), n=("gain", "size"))
            daily_price_for_ci[horizon].append([{"day": str(day), "gain": float(row.gain), "n": int(row.n)} for day, row in price_daily.iterrows()])
            price_head = {"shrinkage": float(shrinkage), "n_test": int(len(y_test_return)),
                "candidate_mae_pp": float(price_mae.mean()), "zero_return_mae_pp": float(zero_mae.mean()),
                "mae_improvement_relative_pct": float(100 * (1 - price_mae.mean() / zero_mae.mean())) if zero_mae.mean() else 0.0,
                "candidate_rmse_pp": float(np.sqrt(np.mean((predicted_return - y_test_return) ** 2))),
                "zero_return_rmse_pp": float(np.sqrt(np.mean(y_test_return ** 2))),
                "mean_predicted_return_pp": float(predicted_return.mean()), "mean_actual_return_pp": float(y_test_return.mean()),
                "paired_daily_mae_gain_pp": {"mean": float(price_daily["gain"].mean()),
                    "positive_day_pct": float((price_daily["gain"] > 0).mean()),
                    "daily_rows": [{"day": str(day), "zero_minus_candidate_mae_pp": float(row.gain), "n": int(row.n)} for day, row in price_daily.iterrows()]}}
            groups = {"all": np.ones(len(ye), dtype=bool), "fit_stocks": ~he, "stock_holdout": he,
                "sh": xe[:, exchange_col] == 0, "sz": xe[:, exchange_col] == 1,
                "cross_lunch_label": cross_lunch, "within_session_label": ~cross_lunch}
            subgroup = {}
            for name, mask in groups.items():
                subgroup[name] = {"n": int(mask.sum()), "candidate": metric(candidate[mask], ye[mask]) if mask.any() else None,
                    "frequency_prior": metric(prior_e[mask], ye[mask]) if mask.any() else None,
                    "time_of_day_prior": metric(time_prior_e[mask], ye[mask]) if mask.any() else None,
                    "recent_momentum": metric(np.eye(3)[momentum[mask]], ye[mask]) if mask.any() else None,
                    "stocks": int(len(np.unique(ce[mask]))) if mask.any() else 0}
            brier_gain = np.square(prior_e - np.eye(3)[ye]).sum(axis=1) - np.square(candidate - np.eye(3)[ye]).sum(axis=1)
            day_frame = pd.DataFrame({"day": de, "gain": brier_gain}).groupby("day", sort=True).agg(gain=("gain", "mean"), n=("gain", "size"))
            daily_for_ci[horizon].append([{"day": str(day), "gain": float(row.gain), "n": int(row.n)} for day, row in day_frame.iterrows()])
            time_brier_gain = np.square(time_prior_e - np.eye(3)[ye]).sum(axis=1) - np.square(candidate - np.eye(3)[ye]).sum(axis=1)
            time_day_frame = pd.DataFrame({"day": de, "gain": time_brier_gain}).groupby("day", sort=True).agg(gain=("gain", "mean"), n=("gain", "size"))
            daily_time_for_ci[horizon].append([{"day": str(day), "gain": float(row.gain), "n": int(row.n)} for day, row in time_day_frame.iterrows()])
            hresult = {"status": "scored", "alpha": alpha, "n_train": int(len(xt)), "n_calibration": int(len(xc)),
                "n_test": int(len(xe)), "n_test_anchor_sampled": int(len(te["x"])),
                "n_test_missing_label": int(len(te["x"]) - len(xe)),
                "test_label_coverage": float(len(xe) / len(te["x"])) if len(te["x"]) else 0.0,
                "test_sessions": int(len(np.unique(de))), "test_stocks": int(len(np.unique(ce))),
                "test_stock_holdout_count": int(len(np.unique(ce[he]))),
                "test_stock_fit_count": int(len(np.unique(ce[~he]))),
                "test_exchange_counts": {"sh": int((xe[:, exchange_col] == 0).sum()), "sz": int((xe[:, exchange_col] == 1).sum())},
                "test_exchange_stock_counts": {"sh": int(len(np.unique(ce[xe[:, exchange_col] == 0]))), "sz": int(len(np.unique(ce[xe[:, exchange_col] == 1])))},
                "class_prior_by_exchange": priors,
                "class_prior_by_exchange_and_time_bucket": tod_priors,
                "time_bucket_calibration_counts_by_exchange": tod_bucket_counts,
                "time_bucket_fallback_by_exchange": tod_fallbacks, "groups": subgroup,
                "candidate": cand_metric, "frequency_prior": base_metric,
                "time_of_day_prior": time_prior_metric, "recent_momentum": momentum_metric,
                "price_head": price_head,
                "brier_improvement_relative_pct": float(100 * (1 - cand_metric["brier"] / base_metric["brier"])),
                "paired_daily_brier_gain": {"mean": float(day_frame["gain"].mean()), "positive_day_pct": float((day_frame["gain"] > 0).mean()),
                    "daily_rows": [{"day": str(day), "mean_prior_minus_candidate_brier": float(row.gain), "n": int(row.n)} for day, row in day_frame.iterrows()]},
                "paired_daily_brier_gain_vs_time_of_day_prior": {"mean": float(time_day_frame["gain"].mean()), "positive_day_pct": float((time_day_frame["gain"] > 0).mean()),
                    "daily_rows": [{"day": str(day), "mean_time_prior_minus_candidate_brier": float(row.gain), "n": int(row.n)} for day, row in time_day_frame.iterrows()]}}
            fresult["horizons"][str(horizon)] = hresult
            print(f"{fold['name']} +{horizon}m alpha={alpha:.2f} n={len(xe):,}; "
                  f"Brier candidate={cand_metric['brier']:.5f}, prior={base_metric['brier']:.5f}, timeprior={time_prior_metric['brier']:.5f}, "
                  f"accuracy={cand_metric['accuracy']:.3%}, momentum={momentum_metric['accuracy']:.3%}", flush=True)
        result["folds"][fold["name"]] = fresult

    for horizon in HORIZONS:
        rows = [fold["horizons"][str(horizon)] for fold in result["folds"].values() if fold["horizons"].get(str(horizon), {}).get("status") == "scored"]
        if not rows:
            continue
        total = sum(row["n_test"] for row in rows)
        def wavg(key: str) -> float:
            return sum(row[key]["brier"] * row["n_test"] for row in rows) / total
        daily_ci = paired_daily_block_ci(daily_for_ci[horizon], registration["bootstrap"])
        daily_time_ci = paired_daily_block_ci(daily_time_for_ci[horizon], registration["bootstrap"])
        price_ci = paired_daily_block_ci(daily_price_for_ci[horizon], registration["bootstrap"], "mae_pp")
        scored_fold_names = [name for name, fold in result["folds"].items()
            if fold["horizons"].get(str(horizon), {}).get("status") == "scored"]
        fold_daily_ci = {}
        for fold_name, daily_rows in zip(scored_fold_names, daily_for_ci[horizon]):
            fold_daily_ci[fold_name] = {
                "test_sessions": len(daily_rows),
                **paired_daily_block_ci([daily_rows], registration["bootstrap"]),
            }
        fold_improvements = [row["brier_improvement_relative_pct"] for row in rows]
        result["horizon_summaries"][str(horizon)] = {
            "test_sessions": sum(row["test_sessions"] for row in rows), "n_test": total,
            "n_test_anchor_sampled": sum(row["n_test_anchor_sampled"] for row in rows),
            "n_test_missing_label": sum(row["n_test_missing_label"] for row in rows),
            "test_label_coverage": total / sum(row["n_test_anchor_sampled"] for row in rows) if sum(row["n_test_anchor_sampled"] for row in rows) else 0.0,
            "candidate_brier": wavg("candidate"), "frequency_prior_brier": wavg("frequency_prior"),
            "time_of_day_prior_brier": sum(row["time_of_day_prior"]["brier"] * row["n_test"] for row in rows) / total,
            "candidate_brier_improvement_vs_time_of_day_prior_pct": 100 * (1 - wavg("candidate")
                / (sum(row["time_of_day_prior"]["brier"] * row["n_test"] for row in rows) / total)),
            "paired_daily_block_bootstrap_vs_time_of_day_prior": daily_time_ci,
            "fold_paired_daily_block_bootstrap_descriptive": fold_daily_ci,
            "candidate_accuracy": sum(row["candidate"]["accuracy"] * row["n_test"] for row in rows) / total,
            "frequency_prior_accuracy": sum(row["frequency_prior"]["accuracy"] * row["n_test"] for row in rows) / total,
            "recent_momentum_accuracy": sum(row["recent_momentum"]["accuracy"] * row["n_test"] for row in rows) / total,
            "candidate_balanced_accuracy": sum(row["candidate"]["balanced_accuracy"] * row["n_test"] for row in rows) / total,
            "frequency_prior_balanced_accuracy": sum(row["frequency_prior"]["balanced_accuracy"] * row["n_test"] for row in rows) / total,
            "candidate_direction_coverage": sum(row["candidate"]["direction_coverage"] * row["n_test"] for row in rows) / total,
            "candidate_target_non_neutral_share": sum(row["candidate"]["target_non_neutral_share"] * row["n_test"] for row in rows) / total,
            "candidate_direction_precision": sum((row["candidate"]["direction_precision_neutral_counts_as_miss"] or 0) * row["n_test"] for row in rows) / total,
            "brier_improvement_relative_pct": 100 * (1 - wavg("candidate") / wavg("frequency_prior")),
            "paired_daily_block_bootstrap": daily_ci,
            "price_head": {
                "candidate_mae_pp": sum(row["price_head"]["candidate_mae_pp"] * row["n_test"] for row in rows) / total,
                "zero_return_mae_pp": sum(row["price_head"]["zero_return_mae_pp"] * row["n_test"] for row in rows) / total,
                "mae_improvement_relative_pct": 100 * (1 - sum(row["price_head"]["candidate_mae_pp"] * row["n_test"] for row in rows) / total
                    / (sum(row["price_head"]["zero_return_mae_pp"] * row["n_test"] for row in rows) / total)),
                "candidate_rmse_pp": float(np.sqrt(sum(row["price_head"]["candidate_rmse_pp"] ** 2 * row["n_test"] for row in rows) / total)),
                "zero_return_rmse_pp": float(np.sqrt(sum(row["price_head"]["zero_return_rmse_pp"] ** 2 * row["n_test"] for row in rows) / total)),
                "paired_daily_mae_block_bootstrap": price_ci,
                "fold_shrinkage": [row["price_head"]["shrinkage"] for row in rows],
                "fold_mae_improvement_relative_pct": [row["price_head"]["mae_improvement_relative_pct"] for row in rows],
            },
            "fold_brier_improvement_relative_pct": fold_improvements,
            "folds_beat_frequency_prior": int(sum(value > 0 for value in fold_improvements)),
            "any_fold_worse_than_2pct": any(value < -2 for value in fold_improvements),
            "candidate_macro_classwise_ece_by_fold": {fold_name: fold["horizons"][str(horizon)]["candidate"]["classwise_probability_ece"]
                for fold_name, fold in result["folds"].items() if fold["horizons"].get(str(horizon), {}).get("status") == "scored"},
        }
    p = result["horizon_summaries"].get("5")
    adequacy = {}
    for fold_name, fold in result["folds"].items():
        row = fold["horizons"].get("5", {})
        if row.get("status") != "scored":
            adequacy[fold_name] = {"pass": False, "reason": "primary horizon missing or unscored"}
            continue
        checks = {
            "at_least_5000_test_rows": row["n_test"] >= 5000,
            "at_least_25_test_sessions": row["test_sessions"] >= 25,
            "at_least_100_test_stocks": row["test_stocks"] >= 100,
            "at_least_15_stock_holdouts": row["test_stock_holdout_count"] >= 15,
            "at_least_1000_test_rows_per_exchange": min(row["test_exchange_counts"].values()) >= 1000,
            "at_least_30_stocks_per_exchange": min(row["test_exchange_stock_counts"].values()) >= 30,
        }
        adequacy[fold_name] = {"pass": all(checks.values()), "checks": checks,
                               "test_rows": row["n_test"], "test_sessions": row["test_sessions"],
                               "test_stocks": row["test_stocks"], "stock_holdouts": row["test_stock_holdout_count"],
                               "exchange_rows": row["test_exchange_counts"], "exchange_stocks": row["test_exchange_stock_counts"]}
    brier_fold_pass = bool(p and p["brier_improvement_relative_pct"] > 0
        and p["paired_daily_block_bootstrap"]["ci95"][0] > 0
        and p["folds_beat_frequency_prior"] >= 2
        and not p["any_fold_worse_than_2pct"])
    sample_adequacy_pass = bool(adequacy and all(row.get("pass") for row in adequacy.values()))
    amended_rule_pass = bool(brier_fold_pass and sample_adequacy_pass)
    result["primary_decision"] = {
        "pass": amended_rule_pass,
        "decision_label": "combined decision under the recorded revised rule; sample-adequacy gate added 2026-10-21 01:28",
        "brier_fold_conditions_pass": brier_fold_pass,
        "sample_adequacy_amendment_registered_at": registration["sample_adequacy"]["registered_before_scoring"],
        "sample_adequacy_amendment_pass": sample_adequacy_pass,
        "combined_under_amended_rule_pass": amended_rule_pass,
        "sample_adequacy_by_fold": adequacy,
        "sample_adequacy_pass": sample_adequacy_pass,
        "combined_rule_text_after_sample_adequacy_amendment": registration["pass_rule"],
        "interpretation": "historical probability-score transfer only; not evidence of profitable stock selection or a trading edge",
    }
    result["runtime_seconds"] = round(time.monotonic() - total_started, 2)
    result["production_model_sha256_after"] = hashlib.sha256(PRODUCTION.read_bytes()).hexdigest()
    result["production_model_changed"] = result["production_model_sha256_after"] != result["production_model_sha256_before"]
    return result


def write_report(result: dict) -> None:
    def pct(value: float | None) -> str:
        return "—" if value is None else f"{value:.2%}"

    lines = ["# 沪深主板 5 分钟模型历史阶段迁移检验", "",
        "**仅历史数据；研究候选；不改服务模型。** 按保留记录，方向概率主协议的初版在下载前登记；但缺少同期不可变副本和启动 SHA，无法独立验证当时原文，故不称完全盲测。下载开始后又登记了覆盖门槛、午休/时段诊断、价格误差和完整性审计；记录称这些补充在查看本研究标签或评分指标前完成，这一顺序依据留存时间线表述。", "",
        f"- 预注册方案：`docs/research/preregistration_intraday_regime_transfer_20261021.md`。下载/特征清单提供数据覆盖与 SHA-256。",
        f"- 生产模型文件未改变：`{not result['production_model_changed']}`；本轮每折单独拟合研究候选，**没有逐条回放冻结的生产模型**。历史实时行情接口未调用：`{not result['live_data_used']}`。",
        f"- 历史采集：{result.get('download_started_at')} 至 {result.get('download_finished_at')}；启动时预注册哈希是否持久化：`{result['initial_preregistration_hash_persisted_at_download_start']}`；恢复时方案 SHA-256：`{result.get('preregistration_sha256_at_resume')}`。启动哈希未持久化时，不将恢复哈希冒充为启动哈希。",
        f"- 文件清单审计：预期 {result['collection_inventory_audit']['expected_universe']:,} 只；清单登记 {result['collection_inventory_audit']['manifest_codes']:,}（成功 {result['collection_inventory_audit']['manifest_success']:,}、失败 {result['collection_inventory_audit']['manifest_failed']:,}、缺少清单代码 {len(result['collection_inventory_audit']['missing_from_manifest']):,}、清单外代码 {len(result['collection_inventory_audit']['extra_manifest_codes']):,}）；磁盘文件 {result['collection_inventory_audit']['disk_files']:,}（缺失 {result['collection_inventory_audit']['missing_files']:,}、股票池外孤儿 {result['collection_inventory_audit']['orphan_files']:,}、尚未提交的中间文件 {result['collection_inventory_audit']['uncommitted_files']:,}）；字段/行数/首末时间核验通过 {result['collection_inventory_audit']['fully_validated_files']:,}。",
        f"- 个股实际覆盖：查询请求区间 {result['collection_inventory_audit']['per_stock_date_coverage']['requested_start']} 至 {result['collection_inventory_audit']['per_stock_date_coverage']['requested_end']}；清单中 {result['collection_inventory_audit']['per_stock_date_coverage']['stocks_starting_after_requested_date']} 只的首条数据晚于请求起点，{result['collection_inventory_audit']['per_stock_date_coverage']['stocks_ending_before_requested_date']} 只的末条数据早于请求终点。各股行数及实际首末时间见 `download_manifest.json`；不可据请求参数声称每只股票覆盖整个区间，差异可能来自上市时间、停牌或供应商可用范围。",
        f"- 日内 K 线完整性：核验 {result['collection_inventory_audit']['bar_slot_coverage']['observed_stock_day_pairs']:,} 个股票-交易日组合，其中 {result['collection_inventory_audit']['bar_slot_coverage']['stock_day_pairs_with_48_timestamps']:,} 个有48个不同时间戳、{result['collection_inventory_audit']['bar_slot_coverage']['stock_day_pairs_with_non48_timestamps']:,} 个不是48根；逐股逐日明细见 `feature_manifest.json`。这只说明实际返回日期的分钟槽覆盖，不代表每只股票覆盖整个请求区间。",
        f"- 样本范围：冻结沪深主板 360 只代码；上游名称交叉核验 {result['collection_inventory_audit']['source_name_crosscheck']['matched_codes']}/360，样本形成日 ST 标记 {result['collection_inventory_audit']['source_name_crosscheck']['st_marked_names']} 只；2024–2025 每日 ST 状态未按点时还原。",
        "- 核心比较：校准窗沪/深类别频率先验 vs 固定 ExtraTrees 概率；辅助比较：最近 5 分钟动量分类。概率排序指标不代表盈利。", "",
        "### 时间戳与信息可得性假设", "",
        "BaoStock Python API 将分钟线 `time` 描述为‘交易所行情时间’，格式为 `YYYYMMDDHHMMSSsss`，但没有在该字段说明中明确该时间是 K 线开始还是结束。与该 API 对照的 baostock.NET 分钟线文档把同格式 `Time` 明确解释为 bar 结束时间，并给出 `20240102093500000` 样例（[Python API 字段说明](https://github.com/zxygithub/baostock/blob/master/docs/pythonAPI.md)，[baostock.NET 分钟线文档](https://github.com/simplerjiang/baostock.NET/blob/main/docs/api/history-k-data.md)）。因此本检验按‘时间戳对应已结束的 K 线’对齐当前 K 线特征和随后交易槽位标签；因结束时刻定义来自兼容客户端文档而非 BaoStock 对该字段的明确承诺，‘未使用未来特征’结论以此口径成立为条件。该回测也不证明历史行情在 bar 结束时已零延迟可得；未来前瞻验证须实测数据更新时间/到达延迟并核对上游时间语义。", "",
        "### 预注册边界与盲测性", "",
        f"按保留的预注册记录，方向概率主协议（标签、固定模型、按时间划分和主 Brier 验收门槛）在下载开始前登记，且本轮未因测试结果修改；不过下载启动时没有保存预注册文件的 SHA-256 或不可变副本，故无法独立验证当时原文内容，不称完全盲测。下载清单记录启动时间为 `{result.get('download_started_at')}`。价格回归头 MAE/RMSE 是次要诊断，于 2026-10-21 01:21:10（下载开始后、查看本轮标签或测试指标之前）追加登记；它不参与方向概率主验收、不改变冻结股票池、主标签、模型或通过门槛，也不改生产输出。覆盖门槛、午休/时段对照和完整性核对同属下载中、评分前记录的补充诊断/审计。", "",
        "## +5 分钟主检验结果（Brier 条件与后加样本门槛分列）", "", "| 测试窗口 | 测试交易日 | 有效标签/抽样锚点（覆盖） | 测试股票 | 留出股票 | alpha | 模型 Brier | 频率基准 Brier | 相对变化 | 模型准确率 | 频率准确率 | 动量准确率 | 股票留出 Brier 模型/基准 | 拟合股票 Brier 模型/基准 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    correction = result.get("result_correction_audit")
    if correction:
        lines += [f"**统计呈现更正（{correction['corrected_at']}）**：发现 bootstrap 汇总中的行加权平均增益曾被多除一次总样本数；已只用已保存的逐日 `gain`/`n` 离线重算点估计。没有重拟合或重选模型；预测值、标签、Brier/折间门槛、bootstrap 区间和通过结论均保持原值。原始评分结果及报告哈希保存在 `{correction['backup_results_file']}` 与 `{correction['backup_report_file']}`，审计详情见 `analysis_correction_audit.json`。", ""]
    for name, fold in result["folds"].items():
        h = fold["horizons"].get("5", {})
        if h.get("status") != "scored":
            continue
        allm, base, mom = h["candidate"], h["frequency_prior"], h["recent_momentum"]
        fit, hold = h["groups"]["fit_stocks"], h["groups"]["stock_holdout"]
        lines.append(f"| {name} | {h['test_sessions']} | {h['n_test']:,}/{h['n_test_anchor_sampled']:,} ({h['test_label_coverage']:.1%}) | {h['test_stocks']} | {h['test_stock_holdout_count']} | {h['alpha']:.2f} | {allm['brier']:.5f} | {base['brier']:.5f} | {h['brier_improvement_relative_pct']:+.2f}% | {allm['accuracy']:.2%} | {base['accuracy']:.2%} | {mom['accuracy']:.2%} | {hold['candidate']['brier']:.5f}/{hold['frequency_prior']['brier']:.5f} | {fit['candidate']['brier']:.5f}/{fit['frequency_prior']['brier']:.5f} |")
    p = result.get("horizon_summaries", {}).get("5")
    if p:
        ci = p["paired_daily_block_bootstrap"]["ci95"]
        block_counts = []
        for fold_name, fold in result["folds"].items():
            fold_horizon = fold["horizons"].get("5", {})
            if fold_horizon.get("status") == "scored":
                sessions = int(fold_horizon["test_sessions"])
                block_counts.append((fold_name, sessions, (sessions + 2) // 3))
        block_text = "；".join(f"{name}：{sessions} 个交易日、每次重采样约 {blocks} 个 3 日块" for name, sessions, blocks in block_counts)
        smallest = min(block_counts, key=lambda item: item[1]) if block_counts else None
        interval_caveat = (f"测试日最少的折为 {smallest[0]}（{smallest[1]} 日，约 {smallest[2]} 个块）。" if smallest else "")
        lines += ["", f"Pooled +5 分钟 Brier 相对改善 **{p['brier_improvement_relative_pct']:+.2f}%**；按交易日 3 日块 bootstrap 95% 区间 **[{ci[0]:+.6f}, {ci[1]:+.6f}]**（先聚合同日配对误差，按折内日期重采样）。原 Brier/折间条件：**{'满足' if result['primary_decision']['brier_fold_conditions_pass'] else '未满足'}**；01:28 下载后登记的样本充分性修订门槛：**{'满足' if result['primary_decision']['sample_adequacy_amendment_pass'] else '未满足'}**；合并判定（修订版规则）：**{'通过（仅概率误差迁移）' if result['primary_decision']['combined_under_amended_rule_pass'] else '未通过'}**。", f"各折每次重采样的块数按 ceil(该折测试交易日数/3) 计算：{block_text}。{interval_caveat}10,000 次重采样只能降低数值抽样噪声，不能增加独立交易日或市场阶段；该区间仅描述当前测试折内、按日块重采样的配对损失差，不是跨行情稳定性的保证，也未计模型选择偏差。", ""]
        lines += ["### 各折日级 Brier 配对增益区间（描述性，不参与通过判定）", "", "正增益表示候选模型 Brier 低于频率基线。每折区间使用该折实际有效评分交易日，并沿用固定 3 日块与 10,000 次重采样；它们是分折描述，不是新增通过门槛。", "", "| 测试折 | 实际有效评分交易日 | 每次约抽取 3 日块 | 平均日级 Brier 增益（基线−模型） | 95% 区间（条件于 3 日块） |", "|---|---:|---:|---:|---:|"]
        for fold_name, check in p.get("fold_paired_daily_block_bootstrap_descriptive", {}).items():
            fci = check["ci95"]
            blocks = (int(check["test_sessions"]) + 2) // 3
            lines.append(f"| {fold_name} | {check['test_sessions']} | {blocks} | {check['mean_row_weighted_brier_gain']:+.6f} | [{fci[0]:+.6f}, {fci[1]:+.6f}] |")
        lines += ["", "3 日区块长度是配置中固定的简化假设，本轮没有先以独立 pilot 估计日级配对 Brier 增益的相关尺度，也没有使用当前测试增益反向选择块长。因此所有区间均为**条件于固定 3 日块长**的区间；这不表示该块长已由本轮数据验证或达到最优，也不能单凭块长假设断言区间必然偏窄或偏宽。未来如需估计块长，应另立预注册，在未用于最终测试的独立 pilot 上按 Politis–White 方法并采用 Patton–Politis–White 更正后估计，冻结块长，再评估全新日期。", ""]
        tci = p["paired_daily_block_bootstrap_vs_time_of_day_prior"]["ci95"]
        lines += ["### 更细分的时段频率基线对照（次要诊断，不改变通过条件）", "", "| 测试折 | 候选 Brier | 交易所频率先验 | 交易所×时段先验 | 候选相对时段先验改善 |", "|---|---:|---:|---:|---:|"]
        for fold_name, fold in result["folds"].items():
            h = fold["horizons"].get("5", {})
            if h.get("status") == "scored":
                relative = 100 * (1 - h["candidate"]["brier"] / h["time_of_day_prior"]["brier"])
                lines.append(f"| {fold_name} | {h['candidate']['brier']:.5f} | {h['frequency_prior']['brier']:.5f} | {h['time_of_day_prior']['brier']:.5f} | {relative:+.2f}% |")
        time_incremental = ("本次次要时段对照支持相对该细分基线的概率评分增量，但不改变主门槛，也不证明收益。" if p["candidate_brier_improvement_vs_time_of_day_prior_pct"] > 0 and tci[0] > 0 else "本次未证明候选超越该细分时段频率基线；即使主门槛通过，也不能声称模型已证明超越日内时段规律带来的增量预测力。")
        lines.append(f"\nPooled 候选相对时段频率基线 Brier 改善 **{p['candidate_brier_improvement_vs_time_of_day_prior_pct']:+.2f}%**；按交易日 3 日块 bootstrap 的 95% 区间 **[{tci[0]:+.6f}, {tci[1]:+.6f}]**。此比较为次要诊断，不参与主要通过判定；细分基线不预设优于交易所整体基线，是否更好由测试集 Brier 决定。{time_incremental}")
        lines += ["### 下载开始后、评分前登记的样本充分性修订门槛（01:28）", "", "此门槛在数据下载开始后、查看本研究标签/测试指标前按留存记录加入；它会影响最终合并通过判定，故与原 Brier/折间条件分开列示。门槛按每个测试折汇总的行数、日期和股票数计算，不要求每只股票单独满足；各股实际首末日期见 `download_manifest.json`。由于下载启动时缺少不可变方案副本/SHA，不能独立证明当时原方案全文，也不将合并结果称为最初冻结规则。", "", "| 测试折 | 是否达标 | 有效标签 | 交易日 | 股票 | 留出股票 | 沪/深有效行 | 沪/深股票 |", "|---|---|---:|---:|---:|---:|---:|---:|"]
        for fold_name, check in result["primary_decision"]["sample_adequacy_by_fold"].items():
            if "checks" not in check:
                lines.append(f"| {fold_name} | 否：{check['reason']} | — | — | — | — | — | — |")
            else:
                lines.append(f"| {fold_name} | {'是' if check['pass'] else '否'} | {check['test_rows']:,} | {check['test_sessions']} | {check['test_stocks']} | {check['stock_holdouts']} | {check['exchange_rows']['sh']:,}/{check['exchange_rows']['sz']:,} | {check['exchange_stocks']['sh']}/{check['exchange_stocks']['sz']} |")
        audit = result.get("label_audit_by_fold_split_horizon", {})
        lines += ["", "### 标签覆盖审计（测试折）", "", "覆盖率分母不是全市场所有理论交易槽：先按特征构造器的 `usable` 标记筛出特征可用锚点，再按预先登记的每股/每折上限确定性抽样。有效标签必须存在同日目标槽位、与锚点连续、成交量大于 0 且价格有效。覆盖率和排除原因是描述性审计，不是本轮主门槛；结果只适用于上述条件化子样本，不能直接外推到全部交易时槽或停牌/缺 K 状态。以下原因互斥并应与评分器有效样本数相加一致。", "", "| 折 | 期限 | 抽样锚点 | 有效标签 | 当日无目标（临近收盘） | 槽位不连续/缺 K | 目标成交量为 0/缺失 | 价格无效 | 覆盖率 |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for fold_name in result["folds"]:
            for horizon in HORIZONS:
                row = audit.get(f"{fold_name}.test", {}).get(str(horizon))
                if not row:
                    continue
                coverage = row["valid_labels"] / row["sampled_anchors"] if row["sampled_anchors"] else 0.0
                lines.append(f"| {fold_name} | +{horizon}m | {row['sampled_anchors']:,} | {row['valid_labels']:,} | {row['no_same_day_target']:,} | {row['noncontiguous_target_slot']:,} | {row['zero_volume_target']:,} | {row['invalid_price']:,} | {coverage:.1%} |")
        lines += ["", "### 午休边界与同一时段标签", "", "目标按既有交易槽位定义。+5 交易分钟的午休边界行是 11:30→13:05，下一根有效 5 分钟 K 线；墙钟相差 95 分钟，标签包含午休后首根 K 的价格变化。该组另作分层描述；当前实现的主 Brier、每日配对增益和主门槛仍纳入所有有效标签，因此这些 11:30→13:05 行也在主结果内。午休小组结果自身不能作为独立救援门槛。若业务定义要求严格墙钟 +5 分钟，本轮并未检验该目标，应另行预注册，不能事后从本轮主样本删除这些行。14:55→15:00 的目标 K 线包含交易所 14:57—15:00 收盘集合竞价时段。", "", "| 折 | 午休边界样本 | 边界 Brier 模型/交易所先验/时段先验 | 同一时段样本 | 同一时段 Brier 模型/交易所先验/时段先验 |", "|---|---:|---:|---:|---:|"]
        def fmt(value):
            return "—" if value is None else f"{value:.5f}"
        for fold_name, fold in result["folds"].items():
            h = fold["horizons"].get("5", {})
            if h.get("status") != "scored":
                continue
            cross, same = h["groups"]["cross_lunch_label"], h["groups"]["within_session_label"]
            cb = cross["candidate"]["brier"] if cross["candidate"] else None
            cp = cross["frequency_prior"]["brier"] if cross["frequency_prior"] else None
            ct = cross["time_of_day_prior"]["brier"] if cross["time_of_day_prior"] else None
            sb = same["candidate"]["brier"] if same["candidate"] else None
            sp = same["frequency_prior"]["brier"] if same["frequency_prior"] else None
            st = same["time_of_day_prior"]["brier"] if same["time_of_day_prior"] else None
            lines.append(f"| {fold_name} | {cross['n']} | {fmt(cb)}/{fmt(cp)}/{fmt(ct)} | {same['n']:,} | {fmt(sb)}/{fmt(sp)}/{fmt(st)} |")
        lines += ["", "### 类别分布、方向覆盖与混淆矩阵", "", "真实/预测类别计数顺序均为下跌、中性、上涨。混淆矩阵行是真实类别，列是预测类别；概率分箱完整记录在 `results.json`，供逐类复核。", "", "| 折 | 真实类别计数 | 预测类别计数 | 平衡准确率 | 方向信号覆盖 | 真实非中性占比 | 方向信号准确率（中性算错） | 混淆矩阵 |", "|---|---|---|---:|---:|---:|---:|---|"]
        for fold_name, fold in result["folds"].items():
            h = fold["horizons"].get("5", {})
            if h.get("status") != "scored":
                continue
            m = h["candidate"]
            lines.append(f"| {fold_name} | {m['class_counts_down_neutral_up']} | {np.rint(np.asarray(m['predicted_class_share_down_neutral_up']) * m['n']).astype(int).tolist()} | {pct(m['balanced_accuracy'])} | {pct(m['direction_coverage'])} | {pct(m['target_non_neutral_share'])} | {pct(m['direction_precision_neutral_counts_as_miss'])} | `{m['confusion_actual_rows_predicted_columns']}` |")
    lines += ["", "## 所有期限（不以次要期限挑模型）", "", "| 期限 | 有效标签/抽样锚点（覆盖） | 测试日 | Brier 改善（交易所先验） | Brier 改善（时段先验） | 候选准确率 | 类别频率准确率 | 最近动量准确率 | 折中获胜数/总折数 |", "|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for h, row in result["horizon_summaries"].items():
        lines.append(f"| +{h}交易分钟 | {row['n_test']:,}/{row['n_test_anchor_sampled']:,} ({row['test_label_coverage']:.1%}) | {row['test_sessions']} | {row['brier_improvement_relative_pct']:+.2f}% | {row['candidate_brier_improvement_vs_time_of_day_prior_pct']:+.2f}% | {row['candidate_accuracy']:.2%} | {row['frequency_prior_accuracy']:.2%} | {row['recent_momentum_accuracy']:.2%} | {row['folds_beat_frequency_prior']}/{len(row['fold_brier_improvement_relative_pct'])} |")
    lines += ["", "## 次要价格头：与零变化基线对照", "", "| 期限 | 测试样本 | 候选 MAE (pp) | 零变化 MAE (pp) | MAE 改善 | 候选 RMSE (pp) | 零变化 RMSE (pp) | 每折校准收缩系数 |", "|---:|---:|---:|---:|---:|---:|---:|---|"]
    for h, row in result["horizon_summaries"].items():
        price = row["price_head"]
        lines.append(f"| +{h}m | {row['n_test']:,} | {price['candidate_mae_pp']:.5f} | {price['zero_return_mae_pp']:.5f} | {price['mae_improvement_relative_pct']:+.2f}% | {price['candidate_rmse_pp']:.5f} | {price['zero_return_rmse_pp']:.5f} | {', '.join(f'{value:.1f}' for value in price['fold_shrinkage'])} |")
    price5 = result.get("horizon_summaries", {}).get("5", {}).get("price_head")
    if price5:
        pci = price5["paired_daily_mae_block_bootstrap"]["ci95"]
        lines.append(f"\n+5 分钟价格头按交易日 3 日块重抽样的零变化 MAE 减模型 MAE 95%区间为 [{pci[0]:+.6f}, {pci[1]:+.6f}] 个百分点。它是次要价格误差诊断，不影响主概率门槛，也不是未来路径、买卖点或可执行交易策略。")
    sessions = result["collection_inventory_audit"].get("collection_sessions", {})
    if sessions.get("resume_events"):
        resume = sessions["resume_events"][-1]
        lines += ["", "## 下载中断与恢复审计", "", f"下载于 `{sessions.get('initial_download_started_at')}` 启动。恢复时间 `{resume['resumed_at']}`，恢复前清单有 {resume['manifest_results_before_resume']} 条记录、磁盘有 {resume['disk_files_before_resume']} 个文件；{len(resume['reconciled_files'])} 个文件已验证后重建清单项，{len(resume['invalid_uncommitted_files'])} 个无效。启动时预注册 SHA 未持久化，不能事后恢复或声称校验其原始字节；恢复时哈希已在清单单独记录。", "", "| 恢复纳入的股票 | 行数 | 首条 | 末条 | 文件 SHA-256 |", "|---|---:|---|---|---|"]
        for item in resume["reconciled_files"]:
            lines.append(f"| {item['code']} | {item['rows']:,} | {item['first']} | {item['last']} | `{item['sha256']}` |")
    prereg_review_path = OUT / "preregistration_integrity_review.json"
    if prereg_review_path.exists():
        review = json.loads(prereg_review_path.read_text(encoding="utf-8"))
        resume_hash_text = "; ".join("`" + item["at"] + "` SHA `" + item["sha256"] + "`" for item in review["resume_time_hashes"])
        lines += ["", "## 预注册时间与哈希审计更正", "", f"方案文档自述初版于 00:00 登记，但目前没有同期不可变副本或启动时 SHA 可独立验证该内容；可见文件系统创建时间为 Markdown `{review['available_file_metadata']['markdown_created_at']}`、JSON `{review['available_file_metadata']['json_created_at']}`，下载清单记录启动时间 `{review['available_file_metadata']['download_started_at']}`。这只是当前文件系统元数据，不能证明 00:00 时的文件内容。下载启动时 SHA 字段为 null；{resume_hash_text} 是恢复时哈希，只证明各恢复时刻的方案字节，不是启动 SHA。原预注册文件保留原样；本研究应解释为标签和测试指标解封前完成版本记录的历史迁移诊断，而非完全盲测。", ""]
    provider_review_path = OUT / "provider_access_review.json"
    if provider_review_path.exists():
        review = json.loads(provider_review_path.read_text(encoding="utf-8"))
        snapshot = review["current_run_snapshot"]
        lines += ["", "## 数据供应商访问规则审计", "", f"BaoStock 官方[访问规则页]({review['official_source']})说明每日 API 请求上限为 {review['official_rules']['daily_api_request_limit']:,} 次，并禁止并发连接；黑名单错误码为 `{review['official_rules']['blacklist_error_code']}`。本轮采集器实际配置 `workers={snapshot['configured_workers']}`，两个独立 worker 登录会产生并发连接，因此与官方公开规则冲突。发现后依用户要求停止双连接采集，并在单连接续采前核验旧进程已退出。", "", f"停机快照 `{snapshot['as_of']}`：清单 {snapshot['manifest_success']}/{snapshot['expected_securities']} 成功、{snapshot['manifest_failed']} 失败；磁盘 {snapshot['disk_files']} 个文件，其中 {snapshot['uncommitted_disk_files_at_stop']} 个尚未提交到清单，随后逐个验证并恢复。清单无 `{review['official_rules']['blacklist_error_code']}` 记录，可见控制台输出未观察到该错误码；但没有完整持久化瞬时错误日志或供应商每日请求计数，不能保证全程未限流或请求总量低于每日上限。并发规则冲突不等同于文件损坏，数据仍须通过本报告的数据完整性验收。后续续采使用单连接串行方式，除非先获得供应商明确许可。", ""]
    progress_events = review.get("serial_progress_events", []) if provider_review_path.exists() else []
    if progress_events:
        latest = progress_events[-1]
        lines += [f"单连接串行续采最近记录 `{latest['at']}`：清单 {latest['manifest_success']}/{latest['expected_securities']} 成功、{latest['manifest_failed']} 失败（workers=1）；该记录只用于访问审计，不参与预测结果。", ""]
    lines += ["", "## 信息可用时点与前视检查", "", "本次静态代码审阅中，`feature_frame` 的收益/波动、同一时段量能基线和近期量能使用当前或此前已完成 K 线的 shift/rolling；未来 `shift(-steps)` 仅用于生成目标标签。每个时间折的训练与校准窗口早于测试窗口，哈希留出股票不进入训练/校准。未发现明显的直接前视路径；这是代码路径审阅结论，不等于形式化证明，也不能排除供应商历史修订、存续偏差或研究者选择偏差。", ""]
    lines += ["", "## 不确定性、概率校准与限制", "",
        "Brier 越低表示三类概率分布误差越小；准确率、方向精度和平衡准确率回答不同问题。结果 JSON 记录每折逐类概率可靠性分箱（每箱样本数、平均概率、真实发生率）和最大类别置信度分箱，可检查是否过度自信。报告中的方向信号覆盖是模型判为上涨/下跌的比例；真实非中性占比作为参照，方向准确率把实际中性也计为方向预测失败。ECE 是分箱诊断，不是严格置信区间。每日相邻 5 分钟目标高度重叠，bootstrap 按交易日聚合以避免把同日数千行误当独立样本；块区间不包含模型选择偏差。",
        "",
        "本实验不检验净值/收益、费用滑点、买卖点、停牌/涨跌停执行、T+1、行业/指数基准或资本容量。未使用按发布时间还原的资讯、政策、财务或资金流；70/20/10 综合研判逻辑不在本实验范围。当前股票名单不是点时历史成分股，含存续偏差；供应商历史修订版本未知。生产文件 SHA 前后相同只证明没有写生产模型；本轮候选是在每个时间折重新拟合的研究估计器，并非冻结生产 artifact 的逐笔回放。即使本轮主要门槛通过，也需要另一个此前未查看的时间段或冻结后前瞻记录复验，不能据此上线或声称可盈利。", "",
        "## 与既有历史回放的区别", "",
        "项目已有 [扩展窗口历史回放报告](../intraday_walkforward_20261021/report.md)（[机器可读结果](../intraday_walkforward_20261021/results.json)：2025-10-20 至 2026-10-19 的既有特征样本，292 只非股票留出证券，4 个扩展窗口；该研究 +5 分钟 pooled Brier 为 0.61296，对比交易所频率基准 0.66074，相对下降 7.23%，但方向信号覆盖 87.01%、含中性结果方向精度 45.04%，没有净收益验收。当前研究是更早的 2024-01-02 至 2025-09-30、冻结 360 只沪深主板证券，并另按哈希留出约五分之一股票。两份结果不合并；均属于已查看的历史研究，不是冻结生产模型的逐条回放或全新盲测。", "",
        "## 数据字段边界与文献", "",
        "本轮 BaoStock 文件逐一校验行数、首末时间、列名和 SHA-256。实测字段为 `date/time/code/open/high/low/close/volume/amount`；没有盘口档位、买卖方向成交量或逐笔成交。因此这次只能验证 OHLCV 模型，不能验证文献中的订单失衡/OFI 逻辑；成交量放大也不等于主动买入。没有用资讯、政策、基本面或资金流数据。",
        "",
        "中国市场已有研究在 1/5/60/90 分钟尺度检验订单失衡，并处理订单失衡的持续性、内生性和股票间相关性；其输入是订单失衡数据，本项目本轮 OHLCV 特征没有买卖盘方向，不能把成交量直接当作订单失衡。另一项中国市场研究报告首半小时信息和日内动量/反转，但其预测定义、频率和样本与本轮不同，只能提供可证伪假设。针对 2015 危机前后的研究也指出日内/跨日关系会随阶段而异，支持分窗口验收；不证明这套模型有效。", "",
        "沪市 5 分钟研究报告过日内波动的时段结构；另一项波动率研究显式建模午休收益。这些证据支持控制时段与单列午休边界，不代表它们能预测涨跌方向。四桶时段频率先验是本轮冻结的简易诊断，不是学术论文验证的模型。", "",
        "概率结果使用 Brier 等 proper score 评价完整的概率分布；proper-score 理论说明此类分数评价概率预测，而不是直接评价可交易收益。比较候选与基准应比较同一测试观测上的配对损失差；本报告采用预注册的按交易日 3 日块 bootstrap 区间，不是 Diebold–Mariano 检验。参见 Gneiting & Raftery, [Strictly Proper Scoring Rules, Prediction, and Estimation](https://doi.org/10.1198/016214506000001437)；Diebold & Mariano, [Comparing Predictive Accuracy](https://doi.org/10.1080/07350015.1995.10524599)。这些方法论文支撑评价方式，不构成本模型有效或盈利的证据。", "",
        "参考：Narayan et al., [Do order imbalances predict Chinese stock returns?](https://doi.org/10.1016/j.pacfin.2015.07.003)；Chu et al., [Intraday momentum and reversal in Chinese stock market](https://doi.org/10.1016/j.frl.2019.04.002)；Zhang et al., [Intraday and interday features in China’s stock market](https://doi.org/10.1016/j.eswa.2022.118321)；Tian and Guo, [Interday and intraday volatility at the Shanghai Stock Exchange](https://doi.org/10.1007/s11156-006-0011-x)；Wang et al., [Volatility forecasting and lunch-break returns](https://doi.org/10.1016/j.ijforecast.2015.01.001)。这些论文均不是当前规则的验收证据。时间序列窗口遵循 [scikit-learn TimeSeriesSplit](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html) 的先前数据训练、后续数据测试原则；回测选择偏差背景见 Bailey et al., [The Probability of Backtest Overfitting](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2326253)。", "",
        "本轮固定块长不做事后敏感性挑选。可供未来独立 pilot 设计参考的文献：Politis & White, [Automatic Block-Length Selection for the Dependent Bootstrap](https://doi.org/10.1081/ETC-120028836)；Patton, Politis & White, [Correction to Automatic Block-Length Selection](https://doi.org/10.1080/07474930802459016)。它们提供块长选择方法背景，不为当前 3 日设定背书，也不证明当前区间的覆盖率。",
        "",
        "## 复现文件", "",
        "- 下载脚本：`scripts/fetch_intraday_regime_transfer_20261021.py`。",
        "- 单连接串行恢复脚本：`scripts/fetch_intraday_regime_transfer_20261021_serial.py`。",
        "- 通用 BaoStock 采集器单连接保护：`scripts/backtest_intraday_universe_year.py`（`workers != 1` 会在 I/O 前失败）。",
        "- 单连接保护测试：`tests/test_baostock_collector_single_connection.py`。",
        "- 评分/复现脚本：`scripts/run_intraday_regime_transfer_20261021.py`。",
        "- 逐折结果：`runtime/research/intraday_regime_transfer_20261021/results.json`。",
        "- 数据清单、文件哈希：`runtime/research/intraday_regime_transfer_20261021/download_manifest.json`。",
        "- 下载中断恢复事件和逐文件校验记录：`runtime/research/intraday_regime_transfer_20261021/download_session_audit.json`。",
        "- BaoStock 官方访问约束及本轮实际配置审计：`runtime/research/intraday_regime_transfer_20261021/provider_access_review.json`。",
        "- 预注册初版时间/启动哈希的独立性审计：`runtime/research/intraday_regime_transfer_20261021/preregistration_integrity_review.json`。",
        "- 股票池、下载清单与磁盘文件逐项对照：`runtime/research/intraday_regime_transfer_20261021/collection_inventory_audit.json`。",
        "- 原始数据逐股哈希与字段核验：`runtime/research/intraday_regime_transfer_20261021/data_integrity.json`。",
        "- 原年度 1,109 个输入文件的隔离基线及复核：`runtime/research/intraday_regime_transfer_20261021/original_annual_guard.json`。",
        "- 预注册、脚本、模型与原年度输入的执行前完整性清单：`runtime/research/intraday_regime_transfer_20261021/protocol_integrity.json`。",
        "- 特征数据和哈希：`runtime/research/intraday_regime_transfer_20261021/feature_manifest.json`。", ""]
    (OUT / "report.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    registration = load_json(OUT / "preregistration.json")
    download = load_json(OUT / "download_manifest.json")
    stocks = load_json(OUT / "universe.json")
    if download.get("live_data_used") is not False:
        raise RuntimeError("Historical-only guard failed: manifest does not assert live_data_used=false")
    expected_codes = {row["code"] for row in stocks}
    actual_codes = set(download.get("results", {}))
    manifest_success_codes = {code for code, row in download.get("results", {}).items() if row.get("status") == "ok"}
    manifest_failed_codes = sorted(actual_codes - manifest_success_codes)
    expected_files = {f"{code.replace('.', '_')}.csv.gz" for code in expected_codes}
    actual_files = {path.name for path in (OUT / "bars").glob("*.csv.gz")}
    disk_codes = {name[:-7].replace("_", ".") for name in actual_files if name.endswith(".csv.gz")}
    missing_manifest = sorted(expected_codes - actual_codes)
    extra_manifest = sorted(actual_codes - expected_codes)
    missing_files = sorted(expected_files - actual_files)
    orphan_files = sorted(actual_files - expected_files)
    uncommitted_files = sorted(disk_codes & expected_codes - actual_codes)
    inventory_audit = {
        "checked_at": dt.datetime.now().astimezone().isoformat(),
        "expected_universe": len(expected_codes), "manifest_codes": len(actual_codes),
        "manifest_success": len(manifest_success_codes), "manifest_failed": len(manifest_failed_codes),
        "missing_from_manifest": missing_manifest, "extra_manifest_codes": extra_manifest,
        "missing_files": len(missing_files), "missing_file_names": missing_files,
        "orphan_files": len(orphan_files), "orphan_file_names": orphan_files,
        "uncommitted_files": len(uncommitted_files), "uncommitted_codes": uncommitted_files,
        "disk_files": len(actual_files), "fully_validated_files": 0,
        "live_data_used": False,
    }
    successful_rows = {code: row for code, row in download.get("results", {}).items() if row.get("status") == "ok"}
    requested_start = str(download.get("start_date") or registration["raw_start"])
    requested_end = str(download.get("end_date") or registration["raw_end"])
    actual_first_dates = {code: str(row.get("first", ""))[:10] for code, row in successful_rows.items()}
    actual_last_dates = {code: str(row.get("last", ""))[:10] for code, row in successful_rows.items()}
    inventory_audit["per_stock_date_coverage"] = {
        "requested_start": requested_start, "requested_end": requested_end,
        "actual_stock_count": len(successful_rows),
        "stocks_starting_on_requested_date": sum(value == requested_start for value in actual_first_dates.values()),
        "stocks_starting_after_requested_date": sum(value > requested_start for value in actual_first_dates.values()),
        "stocks_ending_on_requested_date": sum(value == requested_end for value in actual_last_dates.values()),
        "stocks_ending_before_requested_date": sum(value < requested_end for value in actual_last_dates.values()),
        "earliest_actual_first_date": min(actual_first_dates.values()) if actual_first_dates else None,
        "latest_actual_first_date": max(actual_first_dates.values()) if actual_first_dates else None,
        "earliest_actual_last_date": min(actual_last_dates.values()) if actual_last_dates else None,
        "latest_actual_last_date": max(actual_last_dates.values()) if actual_last_dates else None,
        "detail_source": "download_manifest.json per-stock first/last/rows fields",
        "interpretation": "requested query interval is not a claim that every stock has a bar at both endpoints; listing history, suspension, or provider coverage can shorten individual histories",
    }
    session_audit_path = OUT / "download_session_audit.json"
    session_audit = load_json(session_audit_path) if session_audit_path.exists() else {}
    inventory_audit["collection_sessions"] = session_audit
    inventory_audit["initial_preregistration_sha256_persisted"] = bool(
        session_audit.get("initial_preregistration_sha256")
    )
    inventory_audit["preregistration_sha256_at_resume"] = download.get("preregistration_sha256_at_resume")
    resume_universe_hash = None
    if session_audit.get("resume_events"):
        resume_universe_hash = session_audit["resume_events"][-1].get("frozen_universe_sha256_at_resume")
    final_universe_hash = hashlib.sha256((OUT / "universe.json").read_bytes()).hexdigest()
    inventory_audit["frozen_universe_sha256_at_resume"] = resume_universe_hash
    inventory_audit["frozen_universe_sha256_at_scoring"] = final_universe_hash
    if resume_universe_hash and final_universe_hash != resume_universe_hash:
        raise RuntimeError("Frozen universe file changed after resumption; refusing to score")
    source_manifest = load_json(ROOT / registration["universe_manifest"])
    sh_manifest = load_json(ROOT / "runtime/research/mainboard_5m_20251020_20261019/download_manifest.json")
    sz_manifest = load_json(ROOT / "runtime/research/intraday_calibration_v2/shenzhen_download_manifest.json")
    sh_names = {str(code)[-6:]: row.get("name", "") for code, row in sh_manifest["results"].items()
                if str(code).startswith("sh.")}
    sz_names = {str(row["code"])[-6:]: row.get("name", "") for row in sz_manifest["sample"]
                if str(row["code"]).startswith("sz.")}
    source_codes = {str(row["code"]).zfill(6) for row in source_manifest["stocks"]}
    expected_code_digits = {code[-6:] for code in expected_codes}
    code_names = {code: (sh_names.get(code) if code.startswith(("600", "601", "603", "605")) else sz_names.get(code))
                  for code in source_codes}
    matched_names = {code: name for code, name in code_names.items() if name is not None}
    st_marked_names = sorted(code for code, name in matched_names.items() if "ST" in str(name).upper())
    inventory_audit["source_name_crosscheck"] = {
        "source_code_count": len(source_codes), "frozen_code_set_matches": source_codes == expected_code_digits,
        "matched_codes": len(matched_names), "unmatched_codes": sorted(source_codes - set(matched_names)),
        "st_marked_names": len(st_marked_names), "st_marked_codes": st_marked_names,
        "sh_universe_started_at": sh_manifest.get("started_at"),
        "sz_sample_seed": sz_manifest.get("seed"),
        "historical_daily_st_status_reconstructed": False,
    }
    inventory_path = OUT / "collection_inventory_audit.json"
    inventory_path.write_text(json.dumps(inventory_audit, ensure_ascii=False, indent=2), encoding="utf-8")
    missing_codes, extra_codes = sorted(expected_codes - actual_codes), sorted(actual_codes - expected_codes)
    if download.get("universe_size") != len(stocks) or len(expected_codes) != len(stocks) or missing_codes or extra_codes:
        raise RuntimeError(f"Universe mismatch: expected={len(expected_codes)}, manifest={download.get('universe_size')}, missing={missing_codes[:10]}, extra={extra_codes[:10]}")
    failed = [code for code, row in download.get("results", {}).items() if row.get("status") != "ok"]
    if failed or len(download.get("results", {})) != len(stocks):
        raise RuntimeError(f"Historical download incomplete: {len(failed)} failures; {len(download.get('results', {}))}/{len(stocks)} results")
    if expected_files != actual_files:
        raise RuntimeError(f"Bar-file inventory mismatch: missing={sorted(expected_files - actual_files)[:10]}, unexpected={sorted(actual_files - expected_files)[:10]}")
    annual_guard_path = OUT / "original_annual_guard.json"
    annual_guard = load_json(annual_guard_path)
    annual_dir = Path(annual_guard["directory"])
    annual_file_map = {path.name: path for path in annual_dir.glob("*.csv.gz")}
    if set(annual_file_map) != set(annual_guard["files"]):
        raise RuntimeError("Original annual input inventory changed since isolation baseline was captured")
    changed_annual_files = []
    for name, path in annual_file_map.items():
        expected = annual_guard["files"][name]
        stat = path.stat()
        actual_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        if stat.st_size != expected["bytes"] or stat.st_mtime_ns != expected["mtime_ns"] or actual_sha256 != expected["sha256"]:
            changed_annual_files.append(name)
    if changed_annual_files:
        raise RuntimeError(f"Original annual inputs changed after guard snapshot: {changed_annual_files[:10]}")
    annual_manifest = load_json(ROOT / "runtime/research/mainboard_5m_20251020_20261019/download_manifest.json")
    recovered_codes = ("sz.000002", "sz.000027", "sz.000055", "sz.000099")
    recovered_hash_matches = {}
    for code in recovered_codes:
        row = annual_manifest["results"][code]
        recovered_hash_matches[code] = hashlib.sha256(Path(row["file"]).read_bytes()).hexdigest() == row.get("sha256_after_recovery")
    if not all(recovered_hash_matches.values()):
        raise RuntimeError(f"Recovered annual source hashes no longer match their recovery manifest: {recovered_hash_matches}")
    manifest_hash = hashlib.sha256((OUT / "download_manifest.json").read_bytes()).hexdigest()
    print(f"DOWNLOAD_MANIFEST_SHA256={manifest_hash}", flush=True)
    try:
        arrays = prepare_dataset(registration, download, stocks)
    except Exception as exc:
        inventory_audit["file_validation_error"] = str(exc)
        inventory_path.write_text(json.dumps(inventory_audit, ensure_ascii=False, indent=2), encoding="utf-8")
        raise
    feature_manifest = load_json(OUT / "feature_manifest.json")
    inventory_audit["fully_validated_files"] = len(feature_manifest["raw_integrity_by_stock"])
    inventory_audit["fully_validated_codes"] = sorted(feature_manifest["raw_integrity_by_stock"])
    raw_integrity_rows = list(feature_manifest["raw_integrity_by_stock"].values())
    inventory_audit["bar_slot_coverage"] = {
        "expected_bars_per_observed_full_trading_day": 48,
        "observed_stock_day_pairs": sum(row["observed_trading_dates"] for row in raw_integrity_rows),
        "stock_day_pairs_with_48_timestamps": sum(row["days_with_48_distinct_timestamps"] for row in raw_integrity_rows),
        "stock_day_pairs_with_non48_timestamps": sum(row["days_with_non48_timestamps"] for row in raw_integrity_rows),
        "codes_with_any_non48_day": sorted(code for code, row in feature_manifest["raw_integrity_by_stock"].items() if row["days_with_non48_timestamps"]),
    }
    inventory_audit["file_validation_error"] = None
    inventory_path.write_text(json.dumps(inventory_audit, ensure_ascii=False, indent=2), encoding="utf-8")
    integrity = {
        "verified_at": dt.datetime.now().astimezone().isoformat(),
        "live_data_used": False,
        "preregistration_sha256_at_scoring": hashlib.sha256((OUT / "preregistration.json").read_bytes()).hexdigest(),
        "preregistration_sha256_captured_at_download_start": download.get("preregistration_sha256"),
        "preregistration_sha256_at_resume": download.get("preregistration_sha256_at_resume"),
        "initial_preregistration_hash_persisted_at_download_start": bool(session_audit.get("initial_preregistration_sha256")),
        "download_started_at": download.get("started_at"),
        "download_finished_at": download.get("finished_at"),
        "download_session_audit_sha256": hashlib.sha256(session_audit_path.read_bytes()).hexdigest() if session_audit_path.exists() else None,
        "download_manifest_sha256": manifest_hash,
        "expected_universe_count": len(expected_codes),
        "success_count": len(download["results"]),
        "start_date": download.get("start_date"), "end_date": download.get("end_date"),
        "scorer_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "feature_builder_sha256": hashlib.sha256((ROOT / "analysis/intraday_calibrated_model.py").read_bytes()).hexdigest(),
        "production_model_sha256_before": hashlib.sha256(PRODUCTION.read_bytes()).hexdigest(),
        "original_annual_guard_sha256": hashlib.sha256(annual_guard_path.read_bytes()).hexdigest(),
        "original_annual_files_checked_unchanged": len(annual_file_map),
        "recovered_annual_file_hashes_match_manifest": recovered_hash_matches,
        "original_annual_directory_write_check": "separate isolated path; downloader output is under runtime/research/intraday_regime_transfer_20261021/bars",
    }
    (OUT / "protocol_integrity.json").write_text(json.dumps(integrity, ensure_ascii=False, indent=2), encoding="utf-8")
    result = score(arrays, registration)
    result["production_model_sha256_matches_feature_preparation"] = (
        feature_manifest["production_model_sha256_before"] == result["production_model_sha256_before"]
    )
    if not result["production_model_sha256_matches_feature_preparation"]:
        raise RuntimeError("Production model SHA changed between feature preparation and scoring")
    integrity["production_model_sha256_matches_feature_preparation"] = result["production_model_sha256_matches_feature_preparation"]
    (OUT / "protocol_integrity.json").write_text(json.dumps(integrity, ensure_ascii=False, indent=2), encoding="utf-8")
    result["label_audit_by_fold_split_horizon"] = feature_manifest["label_audit_by_fold_split_horizon"]
    result["collection_inventory_audit"] = inventory_audit
    result["download_started_at"] = download.get("started_at")
    result["download_finished_at"] = download.get("finished_at")
    result["preregistration_sha256_at_resume"] = download.get("preregistration_sha256_at_resume")
    result["initial_preregistration_hash_persisted_at_download_start"] = bool(session_audit.get("initial_preregistration_sha256"))
    (OUT / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    write_report(result)
    print("PRIMARY_DECISION", result["primary_decision"], flush=True)
    print("PRODUCTION_MODEL_UNCHANGED", not result["production_model_changed"], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
