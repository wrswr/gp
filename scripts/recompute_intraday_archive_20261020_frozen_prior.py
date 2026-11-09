"""Recompute the 2026-10-20 archived 5-minute forecast against frozen priors.

This is a retrospective audit of forecasts issued before their target bars.
It does not train, tune, or replace the production model.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
TRADE_DATE = "2026-10-20"
MODEL_PATH = ROOT / "runtime/models/intraday/mainboard_v2.json"
DB_PATH = ROOT / "runtime/data/lumo_data.sqlite"
SUMMARY_PATH = ROOT / "runtime/research/intraday_archive_quickcheck_20261021/saved_forecast_20261020_5m_summary.json"
CORRECTION_PATH = SUMMARY_PATH.with_name("saved_forecast_20261020_5m_correction.json")
CLASSES = ("down", "neutral", "up")
SEED = 20261021
BOOTSTRAP_REPLICATES = 20_000
BLOCK_SIZE = 3


def brier(probabilities: np.ndarray, label: np.ndarray) -> float:
    return float(np.square(probabilities - label).sum())


def main() -> None:
    model = json.loads(MODEL_PATH.read_text(encoding="utf-8"))
    assert model["evaluation_through"] < TRADE_DATE, "Frozen prior must predate the forecast date."
    priors = model["horizons"]["5"]["prior_by_exchange"]

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        """SELECT code, anchor_bar_at, as_of, model_version, predictions_json, evaluation_json
           FROM intraday_forecast_snapshot
           WHERE trade_date = ?
           ORDER BY anchor_bar_at, code""",
        (TRADE_DATE,),
    ).fetchall()
    connection.close()

    model_losses: list[float] = []
    baseline_losses: list[float] = []
    labels_seen = {name: 0 for name in CLASSES}
    exchange_rows = {"sh": [], "sz": []}
    anchor_gains: dict[str, list[float]] = {}
    anchor_model_losses: dict[str, list[float]] = {}
    anchor_baseline_losses: dict[str, list[float]] = {}
    valid_rows = 0
    pretarget_rows = 0
    point_unavailable = 0
    uncertain_direction = 0
    codes_seen: set[str] = set()
    model_versions_seen: set[str] = set()

    for row in rows:
        predictions = json.loads(row["predictions_json"] or "{}")
        evaluation = json.loads(row["evaluation_json"] or "{}")
        forecast = predictions.get("5") or {}
        actual = evaluation.get("5") or {}
        if actual.get("status") != "scored" or actual.get("actual_change_pct") is None:
            continue
        probability = forecast.get("probability")
        if not probability:
            continue

        code = str(row["code"]).zfill(6)
        codes_seen.add(code)
        model_versions_seen.add(str(row["model_version"]))
        exchange = "sh" if code.startswith(("6", "9")) else "sz"
        change = float(actual["actual_change_pct"])
        band = float(forecast["neutral_band_pct"])
        realized_class = "up" if change > band else "down" if change < -band else "neutral"
        y = np.asarray([float(realized_class == name) for name in CLASSES])
        p = np.asarray([float(probability[name]) for name in CLASSES])
        frozen_prior = np.asarray(priors[exchange], dtype=float)
        model_loss = brier(p, y)
        baseline_loss = brier(frozen_prior, y)

        stored_loss = actual.get("brier")
        if stored_loss is not None and abs(float(stored_loss) - model_loss) > 1e-8:
            raise ValueError(f"Stored model Brier mismatch for {code} at {row['anchor_bar_at']}.")

        valid_rows += 1
        as_of = datetime.fromisoformat(str(row["as_of"]))
        target_at = datetime.fromisoformat(str(forecast["target_at"]))
        pretarget_rows += int(as_of < target_at)
        point_unavailable += int(not forecast.get("point_available", False))
        uncertain_direction += int(forecast.get("direction") == "uncertain")
        labels_seen[realized_class] += 1
        model_losses.append(model_loss)
        baseline_losses.append(baseline_loss)
        exchange_rows[exchange].append((model_loss, baseline_loss, realized_class))
        anchor = str(row["anchor_bar_at"])[:16]
        anchor_gains.setdefault(anchor, []).append(baseline_loss - model_loss)
        anchor_model_losses.setdefault(anchor, []).append(model_loss)
        anchor_baseline_losses.setdefault(anchor, []).append(baseline_loss)

    if (
        valid_rows != 260
        or len(anchor_gains) != 13
        or len(codes_seen) != 20
        or pretarget_rows != valid_rows
        or model_versions_seen != {model["artifact_id"]}
    ):
        raise ValueError(
            f"Unexpected archive scope: rows={valid_rows}, anchors={len(anchor_gains)}, "
            f"stocks={len(codes_seen)}, causal={pretarget_rows}, versions={model_versions_seen}."
        )

    model_mean = float(np.mean(model_losses))
    baseline_mean = float(np.mean(baseline_losses))
    paired_gain = baseline_mean - model_mean
    gains = np.asarray([np.mean(anchor_gains[key]) for key in sorted(anchor_gains)])
    rng = np.random.default_rng(SEED)
    bootstrap = np.empty(BOOTSTRAP_REPLICATES)
    for i in range(BOOTSTRAP_REPLICATES):
        selected: list[int] = []
        while len(selected) < len(gains):
            start = int(rng.integers(len(gains)))
            selected.extend((start + offset) % len(gains) for offset in range(BLOCK_SIZE))
        bootstrap[i] = float(gains[np.asarray(selected[: len(gains)])].mean())
    ci = np.quantile(bootstrap, [0.025, 0.975]).tolist()

    by_exchange = {}
    for exchange, values in exchange_rows.items():
        if not values:
            continue
        model_brier = float(np.mean([x[0] for x in values]))
        prior_brier = float(np.mean([x[1] for x in values]))
        by_exchange[exchange] = {
            "n": len(values),
            "model_brier": model_brier,
            "frozen_prior_brier_same_sample": prior_brier,
            "paired_gain": prior_brier - model_brier,
            "relative_improvement_pct": 100.0 * (1.0 - model_brier / prior_brier),
        }

    summary = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
    prior_correction = json.loads(CORRECTION_PATH.read_text(encoding="utf-8")) if CORRECTION_PATH.exists() else {}
    old = prior_correction.get("previous_claim") or {
        "historical_scalar_prior_brier": summary.get("prior_brier_mean_embedded"),
        "legacy_cross_period_relative_improvement_pct": summary.get("brier_relative_improvement_vs_embedded_prior_pct"),
        "legacy_fixed_scalar_bootstrap_ci": summary.get("anchor_brier_gain_moving_block_95pct_ci"),
    }
    summary.pop("brier_relative_improvement_vs_embedded_prior_pct", None)
    historical_prior = summary.pop("prior_brier_mean_embedded", None)
    if historical_prior is not None or "historical_eval_prior_brier_mean_embedded_not_same_sample" not in summary:
        summary["historical_eval_prior_brier_mean_embedded_not_same_sample"] = historical_prior
    summary["frozen_exchange_frequency_prior_source"] = "runtime/models/intraday/mainboard_v2.json horizons.5.prior_by_exchange"
    summary["frozen_prior_evaluation_cutoff"] = model["evaluation_through"]
    summary["frozen_exchange_frequency_prior_brier_same_sample"] = baseline_mean
    summary["brier_relative_improvement_vs_frozen_exchange_frequency_prior_pct"] = 100.0 * (1.0 - model_mean / baseline_mean)
    summary["paired_brier_gain_vs_frozen_exchange_frequency_prior"] = paired_gain
    summary["anchor_brier_gain_comparison_baseline"] = "same-sample frozen exchange class prior"
    summary["anchor_brier_gain_positive_count"] = int((gains > 0).sum())
    summary["anchor_brier_gain_mean"] = float(gains.mean())
    summary["anchor_brier_gain_moving_block_95pct_ci"] = ci
    for anchor_result in summary.get("anchors", []):
        anchor = str(anchor_result.get("anchor", ""))[:16]
        if anchor not in anchor_gains:
            continue
        anchor_result["brier"] = float(np.mean(anchor_model_losses[anchor]))
        anchor_result["prior_brier"] = float(np.mean(anchor_baseline_losses[anchor]))
        anchor_result["brier_gain"] = float(np.mean(anchor_gains[anchor]))
        anchor_result["brier_gain_baseline"] = "same-sample frozen exchange class prior"
    summary["anchor_bootstrap_method"] = {
        "unit": "13 chronological within-day forecast anchors",
        "method": "circular moving block bootstrap",
        "block_size_anchors": BLOCK_SIZE,
        "replicates": BOOTSTRAP_REPLICATES,
        "seed": SEED,
        "interpretation": "conditional descriptive interval for this single session; not cross-day uncertainty or significance",
    }
    summary["same_sample_frozen_prior_by_exchange"] = by_exchange
    summary["limitations"] = [
        "One trading day and 13 same-market time clusters; 260 stock-time rows are not 260 independent market observations.",
        "Single-date prospective archive from 20 Shanghai/Shenzhen stocks; does not establish stable out-of-sample behavior.",
        "The comparison baseline is the frozen per-exchange class-frequency prior from a model artifact whose evaluation cutoff predates 2026-10-20; both losses are recomputed on exactly the same 260 labels.",
        "The within-day moving-block interval is conditional on one session and is not evidence of across-day statistical significance.",
        "No transaction costs, execution, T+1, limit/halts or portfolio simulation.",
        "The existing archive has no approved point forecast: all scored 5-minute rows have point_available=false and uncertain direction.",
    ]
    SUMMARY_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    correction = {
        "trade_date": TRADE_DATE,
        "corrected_at": "2026-10-21",
        "scope": "audit wording and benchmark only; no production model or predictions changed",
        "previous_claim": old,
        "reason": "The old comparison subtracted a prior-period aggregate Brier scalar from the new-day model loss. It was not a per-row frozen baseline scored on the same labels, so the old relative improvement and paired bootstrap CI were not valid same-sample model-versus-baseline evidence.",
        "corrected_results": {
            "n": valid_rows,
            "anchors": len(gains),
            "stocks": len(codes_seen),
            "model_versions": sorted(model_versions_seen),
            "classes": labels_seen,
            "model_brier": model_mean,
            "same_sample_frozen_exchange_prior_brier": baseline_mean,
            "relative_improvement_pct": 100.0 * (1.0 - model_mean / baseline_mean),
            "paired_gain": paired_gain,
            "positive_anchor_count": int((gains > 0).sum()),
            "circular_moving_block_ci95": ci,
            "by_exchange": by_exchange,
            "forecast_precedes_target_count": pretarget_rows,
            "point_unavailable_count": point_unavailable,
            "uncertain_direction_count": uncertain_direction,
        },
        "bootstrap_interpretation": summary["anchor_bootstrap_method"]["interpretation"],
        "production_model_sha256_unchanged": "348ED327DB6315352A776772B8A6D8B6CD3B3AA8290F8DB99C37DC15DEF30856",
    }
    CORRECTION_PATH.write_text(json.dumps(correction, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(correction["corrected_results"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
