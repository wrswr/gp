"""Exploratory F4 evaluation of frozen retrospective scores on public CSI300 bars.

This joins a frozen 2,200-row retrospective score artifact to point-in-time
membership-period prices and cumulative 1/2/3-session returns. It is not a
contemporaneous Lumo forecast, trading evaluation, or product-quality claim.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path

import numpy as np
import pandas as pd


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def main() -> None:
    root = Path(os.environ["C6_PRICE_ROOT"]).resolve(strict=True)
    forecast_path = Path(os.environ["C6_FORECASTS"]).resolve(strict=True)
    out_path = Path(os.environ["C6_OUT"])
    if out_path.exists():
        raise FileExistsError(f"refusing to overwrite evidence: {out_path}")
    if root.is_symlink() or forecast_path.is_symlink():
        raise ValueError("symlink input rejected")

    csv_root = root / "all_csi300_prices_csv"
    csv_manifest_path = csv_root / "full_csi300_csv_manifest.json"
    expected_csv_manifest_sha = "2f9434c263e14a522c83dee094ba8d4708052fb528502efc5bca6ec4b75dfd0f"
    if sha256(csv_manifest_path) != expected_csv_manifest_sha:
        raise ValueError("CSV manifest SHA-256 mismatch")
    csv_manifest = json.loads(csv_manifest_path.read_text(encoding="utf-8"))
    manifest_rows = csv_manifest.get("files", [])
    if len(manifest_rows) != 667 or csv_manifest.get("selected_file_count") != 667:
        raise ValueError("unexpected CSV manifest denominator")
    csv_files = sorted((csv_root / "data" / "csi300" / "constituents").glob("*/prices_daily.csv"))
    if len(csv_files) != 667:
        raise ValueError(f"unexpected constituent file count: {len(csv_files)}")
    manifest_by_path = {item["path"]: item for item in manifest_rows}
    if len(manifest_by_path) != 667:
        raise ValueError("duplicate CSV manifest paths")
    for path in csv_files:
        rel = "data/" + path.relative_to(csv_root / "data").as_posix()
        item = manifest_by_path.get(rel)
        if item is None or path.stat().st_size != item["bytes"] or sha256(path) != item["sha256"]:
            raise ValueError(f"CSV file integrity mismatch: {rel}")
    if {"data/" + p.relative_to(csv_root / "data").as_posix() for p in csv_files} != set(manifest_by_path):
        raise ValueError("CSV file set differs from frozen manifest")

    calendar_path = root / "data" / "csi300" / "index_prices_daily.csv"
    calendar = sorted(
        pd.to_datetime(pd.read_csv(calendar_path)["date"], errors="coerce")
        .dropna().dt.strftime("%Y-%m-%d").unique()
    )
    cal_index = {d: i for i, d in enumerate(calendar)}

    # Preserve only verified, membership-period source observations.
    bars: dict[tuple[str, str], float] = {}
    prices_by_day: dict[str, dict[str, float]] = {}
    source_rows = 0
    for path in csv_files:
        frame = pd.read_csv(
            path,
            usecols=["date", "symbol", "normalized_adj_close", "has_ohlcv", "quality_flag"],
        )
        frame = frame[
            frame["has_ohlcv"].fillna(False).astype(bool)
            & frame["quality_flag"].isna()
        ]
        source_rows += len(frame)
        for row in frame.itertuples(index=False):
            symbol, day, close = str(row.symbol), str(row.date), float(row.normalized_adj_close)
            if not math.isfinite(close) or close <= 0:
                continue
            key = (symbol, day)
            if key in bars:
                raise ValueError(f"duplicate source security/date key: {key}")
            bars[key] = close
            prices_by_day.setdefault(day, {})[symbol] = close

    frozen = json.loads(forecast_path.read_text(encoding="utf-8"))
    if frozen.get("requested_rows") != 2200 or len(frozen.get("rows", [])) != 2200:
        raise ValueError("frozen forecast denominator must be exactly 2,200")
    rows = frozen["rows"]
    seen: set[tuple[str, str]] = set()
    for row in rows:
        key = (str(row["date"]), str(row["instrument"]))
        if key in seen:
            raise ValueError(f"duplicate forecast key: {key}")
        seen.add(key)
        if not math.isfinite(float(row["lumo_b1_prediction_z"])):
            raise ValueError("non-finite forecast score")

    scores_by_h: dict[int, dict[str, list[tuple[float, float]]]] = {h: {} for h in (1, 2, 3)}
    daily_counts: dict[str, dict[str, int]] = {}
    requested_by_h = {str(h): len(rows) for h in (1, 2, 3)}
    mature_by_h = {str(h): 0 for h in (1, 2, 3)}
    missing_asof = 0
    missing_mature = {str(h): 0 for h in (1, 2, 3)}

    # Build full point-in-time cross-sectional labels, then score the exact
    # frozen forecast rows. Label is cumulative adjusted return C[t+h]/C[t]-1.
    for day in sorted({str(r["date"]) for r in rows}):
        if day not in cal_index:
            raise ValueError(f"forecast day absent from source index calendar: {day}")
        i = cal_index[day]
        per_h: dict[int, dict[str, float]] = {}
        pit_universe: dict[int, dict[str, int]] = {}
        asof_symbols = prices_by_day.get(day, {})
        for h in (1, 2, 3):
            if i + h >= len(calendar):
                per_h[h] = {}
                continue
            future_day = calendar[i + h]
            returns: dict[str, float] = {}
            for symbol, close in asof_symbols.items():
                future_close = bars.get((symbol, future_day))
                if future_close is not None:
                    returns[symbol] = future_close / close - 1.0
            pit_universe[h] = {
                "asof_members_with_source_price": len(asof_symbols),
                "members_with_mature_future_price": len(returns),
                "members_missing_future_price": len(asof_symbols) - len(returns),
            }
            vals = np.asarray(list(returns.values()), dtype=np.float64)
            if len(vals) < 2:
                per_h[h] = {}
            else:
                mean, std = float(vals.mean()), float(vals.std(ddof=0))
                per_h[h] = {
                    symbol: ((value - mean) / std if std > 0 else 0.0)
                    for symbol, value in returns.items()
                }

        day_counts = {}
        for h in (1, 2, 3):
            day_counts[str(h)] = {
                "requested": 0, "mature": 0, "scored": 0,
                "pit_universe": pit_universe.get(h, {
                    "asof_members_with_source_price": len(asof_symbols),
                    "members_with_mature_future_price": 0,
                    "members_missing_future_price": len(asof_symbols),
                }),
            }
        for row in (r for r in rows if str(r["date"]) == day):
            ticker, exchange = str(row["instrument"]).split(".")
            symbol = exchange + ticker
            if (symbol, day) not in bars:
                missing_asof += 1
            for h in (1, 2, 3):
                key = str(h)
                day_counts[key]["requested"] += 1
                label_z = per_h[h].get(symbol)
                if label_z is None:
                    missing_mature[key] += 1
                    continue
                mature_by_h[key] += 1
                day_counts[key]["mature"] += 1
                pred = float(row["lumo_b1_prediction_z"])
                scores_by_h[h].setdefault(day, []).append((pred, label_z))
                day_counts[key]["scored"] += 1
        daily_counts[day] = day_counts

    metrics: dict[str, dict[str, object]] = {}
    for h in (1, 2, 3):
        pairs = [pair for date in sorted(scores_by_h[h]) for pair in scores_by_h[h][date]]
        if len(pairs) != mature_by_h[str(h)]:
            raise AssertionError("score denominator does not equal mature-label denominator")
        pred = np.asarray([p for p, _ in pairs], dtype=np.float64)
        actual = np.asarray([y for _, y in pairs], dtype=np.float64)
        err = pred - actual
        per_day_ic = []
        for day in sorted(scores_by_h[h]):
            p = np.asarray([x for x, _ in scores_by_h[h][day]], dtype=np.float64)
            y = np.asarray([z for _, z in scores_by_h[h][day]], dtype=np.float64)
            if len(p) >= 10 and np.std(p) > 0 and np.std(y) > 0:
                per_day_ic.append(float(pd.Series(p).corr(pd.Series(y), method="spearman")))
        dir_mask = (pred != 0) & (actual != 0)
        metrics[str(h)] = {
            "requested_rows": requested_by_h[str(h)],
            "mature_and_scored_rows": int(len(pairs)),
            "missing_or_immature_rows": missing_mature[str(h)],
            "cross_sectional_label": "population z-score of normalized_adj_close[t+h]/normalized_adj_close[t]-1 over all source PIT rows with both endpoints",
            "mae_z": float(np.mean(np.abs(err))) if len(err) else None,
            "rmse_z": float(np.sqrt(np.mean(err**2))) if len(err) else None,
            "zero_score_mae_z": float(np.mean(np.abs(actual))) if len(actual) else None,
            "directional_accuracy_vs_cross_sectional_mean": float(np.mean(np.sign(pred[dir_mask]) == np.sign(actual[dir_mask]))) if dir_mask.any() else None,
            "directional_rows": int(dir_mask.sum()),
            "mean_daily_spearman_ic": float(np.mean(per_day_ic)) if per_day_ic else None,
            "daily_ic_sessions": len(per_day_ic),
        }

    report = {
        "schema": "c6-f4-public-csi300-same-rows-horizons-v1",
        "status": "exploratory_retrospective_not_formal_acceptance",
        "scope": "score-only historical research; no trading or portfolio actions",
        "source": {
            "repository": "https://github.com/AndyLongest/HistoricalIndexPrices",
            "commit": "bdb5c01084b314a94edfad155547d9373d0d8191",
            "csv_manifest_sha256": "2f9434c263e14a522c83dee094ba8d4708052fb528502efc5bca6ec4b75dfd0f",
            "constituent_files": len(csv_files),
            "constituent_file_hashes_verified": len(csv_files),
            "quality_filtered_source_rows": source_rows,
            "calendar_sessions": len(calendar),
            "calendar_start": calendar[0],
            "calendar_end": calendar[-1],
            "close_field": "normalized_adj_close",
        },
        "forecast_input": {
            "path_basename": forecast_path.name,
            "sha256": sha256(forecast_path),
            "schema": frozen.get("schema"),
            "requested_rows": len(rows),
            "sessions": len(daily_counts),
            "sample_rows_per_session": {day: sum(1 for r in rows if r["date"] == day) for day in sorted(daily_counts)},
            "point_in_time_asof_missing": missing_asof,
        },
        "horizons": metrics,
        "daily_denominators": daily_counts,
        "limits": [
            "Forecasts are retrospective P3 replays, not contemporaneously archived predictions.",
            "Sample is the previously frozen deterministic 2,200-row cohort, not a fresh random 100-security sample.",
            "Source README says prices/membership were reconstructed from Qlib-normalized data; independent official PIT and corporate-action lineage review remains open.",
            "Cross-sectional z metrics measure relative ranking against this source universe, not calibrated raw-return predictions or absolute market direction.",
            "One historical month only; no statistical significance or product-accuracy claim.",
            "Repository has no declared license; internal test use only pending rights review; do not productize or redistribute.",
        ],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
    print("F4_PUBLIC_PRICES_EVAL_OK " + json.dumps({"rows": len(rows), "sessions": len(daily_counts), "horizons": metrics}, sort_keys=True))


if __name__ == "__main__":
    main()
