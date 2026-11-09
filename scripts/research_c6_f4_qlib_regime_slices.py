"""Descriptive time-period and point-in-time CSI300 regime slices for C6 F4.

Reads a frozen horizon-evaluation JSON and local Qlib CN data only. No fitting,
network, or product/runtime writes. The equal-weight constituent return is a
research regime proxy, not an official CSI300 index return.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import qlib
from qlib.data import D


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def score(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"rows": 0, "dates": 0, "status": "no_observations"}
    p = np.asarray([r["qlib_prediction_z"] for r in rows], dtype=float)
    p3 = np.asarray([r["p3_retrospective_score_z"] for r in rows], dtype=float)
    y = np.asarray([r["actual_cross_sectional_label_z"] for r in rows], dtype=float)
    result: dict[str, Any] = {"rows": len(rows)}
    for name, pred in (("qlib", p), ("p3_retro", p3), ("zero", np.zeros_like(y))):
        e = pred - y
        valid = (pred != 0) & (y != 0)
        result[name] = {
            "mae_z": float(np.mean(np.abs(e))),
            "rmse_z": float(np.sqrt(np.mean(e**2))),
            "directional_accuracy": float(np.mean(np.sign(pred[valid]) == np.sign(y[valid]))) if valid.any() else None,
        }
    dates = sorted({r["date"] for r in rows})
    daily_ics = []
    for day in dates:
        day_rows = [r for r in rows if r["date"] == day]
        if len(day_rows) >= 10:
            daily_ics.append(float(pd.Series([r["qlib_prediction_z"] for r in day_rows]).corr(
                pd.Series([r["actual_cross_sectional_label_z"] for r in day_rows]), method="spearman"
            )))
    result["dates"] = len(dates)
    result["qlib_mean_daily_rank_ic"] = float(np.mean(daily_ics)) if daily_ics else None
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--qlib-data", type=Path, required=True)
    parser.add_argument("--qlib-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source = args.input.resolve(strict=True)
    data_root = args.qlib_data.resolve(strict=True)
    manifest_path = args.qlib_manifest.resolve(strict=True)
    out = args.output.resolve()
    if out.exists():
        raise SystemExit("refusing to overwrite existing output")
    eval_data = json.loads(source.read_text(encoding="utf-8"))
    rows = eval_data.get("rows")
    if eval_data.get("status") != "exploratory_retrospective_not_formal_acceptance" or len(rows or []) != 6600:
        raise SystemExit("unexpected frozen evaluation artifact")
    sample_dates = sorted({r["date"] for r in rows})
    if len(sample_dates) != 22:
        raise SystemExit("expected exact 22-date confirmation sample")
    first_half, second_half = set(sample_dates[:11]), set(sample_dates[11:])

    inst_path = data_root / "instruments" / "csi300.txt"
    membership: list[tuple[str, str, str]] = []
    for line in inst_path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) < 3:
            raise SystemExit("unexpected CSI300 instrument interval row")
        membership.append((parts[0], parts[1], parts[2]))
    relevant = sorted({symbol for symbol, start, end in membership
                       if any(start <= day <= end for day in sample_dates)})
    if len(relevant) < 300:
        raise SystemExit(f"unexpected PIT membership universe size: {len(relevant)}")

    qlib.init(provider_uri=str(data_root), region="cn", redis_port=-1, kernels=2, joblib_backend="threading")
    calendar_path = data_root / "calendars" / "day.txt"
    calendar = pd.to_datetime(calendar_path.read_text(encoding="utf-8").splitlines(), errors="coerce")
    calendar_dates = sorted(pd.Series(calendar).dropna().dt.strftime("%Y-%m-%d").unique())
    calendar_pos = {day: i for i, day in enumerate(calendar_dates)}
    first_i = calendar_pos[sample_dates[0]]
    if first_i < 20:
        raise SystemExit("not enough prior calendar history for regime lookback")
    feature_start = calendar_dates[first_i - 20]
    formulas = [f"Ref($close, -{h})/$close - 1" for h in (1, 2, 3)] + ["$close/Ref($close, 1) - 1"]
    raw = D.features(
        relevant, formulas,
        start_time=feature_start, end_time="2024-02-05", freq="day",
    )
    if not isinstance(raw.index, pd.MultiIndex) or raw.index.nlevels < 2:
        raise SystemExit("Qlib price output missing datetime/instrument index")
    if "datetime" not in raw.index.names or "instrument" not in raw.index.names:
        raise SystemExit(f"Qlib index names are ambiguous: {raw.index.names}")
    raw.index = pd.MultiIndex.from_arrays([
        pd.to_datetime(raw.index.get_level_values("datetime")).strftime("%Y-%m-%d"),
        raw.index.get_level_values("instrument").astype(str),
    ], names=["date", "instrument"])

    regime_by_date: dict[str, dict[str, Any]] = {}
    for day in sample_dates:
        members = {sym for sym, start, end in membership if start <= day <= end}
        if not members:
            raise SystemExit(f"no point-in-time CSI300 members for {day}")
        day_frame = raw.loc[raw.index.get_level_values("date") == day]
        day_frame = day_frame.loc[day_frame.index.get_level_values("instrument").isin(members)]
        for h, col in zip((1, 2, 3), raw.columns[:3]):
            vals = pd.to_numeric(day_frame[col], errors="coerce").dropna()
            if len(vals) != len(members):
                raise SystemExit(f"{day} h={h}: source return coverage {len(vals)}/{len(members)}")
        trailing = pd.to_numeric(day_frame[raw.columns[3]], errors="coerce").dropna()
        if len(trailing) != len(members):
            raise SystemExit(f"{day}: prior-session regime coverage {len(trailing)}/{len(members)}")
        trailing_mean = float(trailing.mean())
        regime_by_date[day] = {
            "pit_members": len(members),
            "priced_members": int(len(trailing)),
            "prior_session_equal_weight_mean_return": trailing_mean,
            "regime": "up" if trailing_mean > 0 else "down_or_flat",
        }

    result: dict[str, Any] = {
        "schema": "c6-f4-descriptive-regime-slices-v1",
        "status": "exploratory_descriptive_slices_not_formal_acceptance",
        "evaluation_input_sha256": file_hash(source),
        "qlib_manifest_sha256": file_hash(manifest_path),
        "csi300_instrument_intervals_sha256": file_hash(inst_path),
        "sample_dates": sample_dates,
        "time_periods": {
            "first_11_sessions": sample_dates[:11],
            "last_11_sessions": sample_dates[11:],
            "period_split_rule": "first/last 11 sessions of the frozen 22-session confirmation interval",
        },
        "regime_definition": "sign of prior-session equal-weight mean close return across Qlib csi300.txt members active on the forecast date; computed only from data available at that date, proxy not official index",
        "point_in_time_regime_by_date": regime_by_date,
        "horizons": {},
        "limits": [
            "Both time-period and regime slices are descriptive; no separate untouched interval or uncertainty interval is claimed for these small slices.",
            "Qlib labels are cross-sectionally normalized; results are normalized-label diagnostics, not raw-return error or absolute index-direction accuracy.",
            "The 22-day P3 values are retrospective score replays, not contemporaneously archived Lumo forecasts.",
            "The equal-weight CSI300 constituent-return sign is a market-regime proxy, not an official CSI300 index series.",
        ],
    }
    for h in (1, 2, 3):
        horizon_rows = [r for r in rows if r["horizon_sessions"] == h]
        slices = {"first_11_sessions": [], "last_11_sessions": [], "up": [], "down_or_flat": []}
        for row in horizon_rows:
            day = row["date"]
            slices["first_11_sessions" if day in first_half else "last_11_sessions"].append(row)
            regime = regime_by_date[day]["regime"]
            slices[regime].append(row)
        result["horizons"][str(h)] = {name: score(part) for name, part in slices.items()}

    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")
    print(json.dumps({"status": result["status"], "sample_dates": sample_dates, "regime_counts": {
        str(h): {regime: sum(v["regime"] == regime for v in regime_by_date.values())
                 for regime in ("up", "down_or_flat")} for h in (1, 2, 3)
    }, "horizons": result["horizons"]}, sort_keys=True))


if __name__ == "__main__":
    main()
