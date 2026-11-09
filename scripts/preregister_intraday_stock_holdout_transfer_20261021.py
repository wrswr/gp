"""Freeze the sample and protocol for a historical cross-stock transfer diagnostic.

This script reads code manifests and hashes already downloaded bars only. It
does not load price columns, calculate labels, or score the frozen model.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "runtime/research/intraday_stockholdout_transfer_20261021"
SOURCE_MANIFEST = ROOT / "runtime/research/mainboard_5m_20251020_20261019/download_manifest.json"
MODEL_MANIFEST = ROOT / "runtime/research/intraday_calibration_v2/dataset_manifest.json"
MODEL_ARTIFACT = ROOT / "runtime/models/intraday/mainboard_v2.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def main() -> None:
    full = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
    trained = json.loads(MODEL_MANIFEST.read_text(encoding="utf-8"))
    model = json.loads(MODEL_ARTIFACT.read_text(encoding="utf-8"))

    model_codes = {str(row["code"]).split(".")[-1].zfill(6) for row in trained["stocks"]}
    eligible = {
        str(code).split(".")[-1].zfill(6): record
        for code, record in full["results"].items()
        if record.get("status") == "ok"
    }
    selected_codes = sorted(set(eligible) - model_codes)
    if len(selected_codes) != 903:
        raise ValueError(f"Expected frozen 903-code complement, got {len(selected_codes)}.")
    if any(not code.startswith("6") for code in selected_codes):
        raise ValueError("The current download complement changed; re-review before scoring.")

    input_files = []
    for code in selected_codes:
        record = eligible[code]
        path = Path(record["file"])
        if not path.is_absolute():
            path = ROOT / path
        if not path.is_file():
            raise FileNotFoundError(path)
        input_files.append({
            "code": code,
            "exchange": "sh",
            "path": path.relative_to(ROOT).as_posix(),
            "rows_in_source_manifest": int(record["rows"]),
            "first": record["first"],
            "last": record["last"],
            "size_bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        })

    codes_sha = sha256_bytes(("\n".join(selected_codes) + "\n").encode("ascii"))
    input_hash = sha256_bytes(json.dumps(input_files, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    protocol = {
        "study_id": "intraday_stockholdout_transfer_20261021",
        "registered_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "study_type": "exploratory_cross_stock_transfer_diagnostic",
        "purpose": "Evaluate the frozen 5-minute probability model on locally available Shanghai main-board stock histories outside its 360-code model universe, paired against the frozen exchange-frequency prior.",
        "live_market_quotes_used": False,
        "production_model_may_be_modified": False,
        "candidate": {
            "artifact": MODEL_ARTIFACT.relative_to(ROOT).as_posix(),
            "artifact_id": model["artifact_id"],
            "artifact_sha256": sha256_file(MODEL_ARTIFACT),
            "feature_version": model["feature_version"],
            "evaluation_through": model["evaluation_through"],
            "retraining_or_tuning": False,
        },
        "baseline": {
            "kind": "frozen_exchange_class_frequency_prior",
            "source": "candidate.horizons.5.prior_by_exchange",
            "class_order": ["down", "neutral", "up"],
            "same_labels_and_scoring_rule": True,
        },
        "source_data": {
            "provider": "BaoStock",
            "frequency": "5-minute",
            "adjustment": "unadjusted (adjustflag=3)",
            "source_manifest": SOURCE_MANIFEST.relative_to(ROOT).as_posix(),
            "source_manifest_sha256": sha256_file(SOURCE_MANIFEST),
            "data_window": [full["start_date"], full["end_date"]],
            "data_calls": 0,
            "processing_order": "serial, one stock file at a time",
        },
        "sample": {
            "rule": "all status=ok codes in the frozen 2025-10-20..2026-10-19 BaoStock manifest minus every code in the frozen 360-code intraday_calibration_v2 dataset manifest",
            "selection_uses_prices_or_returns": False,
            "count": len(selected_codes),
            "exchange_counts": {"sh": len(selected_codes), "sz": 0},
            "code_list_sha256": codes_sha,
            "input_file_manifest": "input_manifest.json",
            "input_file_manifest_sha256": input_hash,
            "candidate_training_universe_manifest": MODEL_MANIFEST.relative_to(ROOT).as_posix(),
            "candidate_training_universe_sha256": sha256_file(MODEL_MANIFEST),
            "old_rule_outcomes_previously_reviewed": True,
        },
        "test": {
            "primary_horizon": "+5 minutes as the next scheduled valid 5-minute slot using the frozen production target_at definition",
            "date_start": "2026-09-01",
            "date_end": "2026-10-19",
            "feature_lookback_start": "2026-08-20",
            "causal_features": "analysis.intraday_calibrated_model.feature_frame; score only anchors within the frozen test dates",
            "eligible_anchor_rules": [
                "feature row marked usable by the frozen causal feature builder",
                "target bar exists at the frozen next-slot target_at timestamp",
                "model 5-minute probability head approved for Shanghai",
                "no more than two features outside the frozen artifact domain, matching serving suppression",
            ],
            "label": "same frozen neutral_band(x, 5); down if return < -band, neutral if abs(return) <= band, up if return > band",
            "primary_metric": "paired multiclass Brier improvement = baseline loss minus candidate loss; positive favors candidate",
            "secondary_metrics": ["eligible prediction coverage", "Brier by trading day", "Brier by stock", "argmax accuracy (descriptive)", "classwise calibration (descriptive)"],
            "uncertainty": {
                "unit": "trading day",
                "bootstrap": "circular moving-block bootstrap",
                "block_days": 3,
                "replicates": 20000,
                "seed": 20261021,
                "interpretation": "within-window conditional interval; not fully blind or independent-date confirmation",
            },
            "minimum_adequacy": {
                "test_sessions": 25,
                "eligible_stock_codes": 100,
                "paired_rows": 50000,
                "failure_interpretation": "inconclusive; do not relax filters or change sample after scoring",
            },
            "diagnostic_signal_rule": "Only call cross-stock probability transfer supported if all adequacy minimums pass, pooled paired Brier gain is positive, and the 3-day block 95% interval lower bound is above zero. This does not authorize release or a production change.",
        },
        "limitations": [
            "The 903-code complement contains Shanghai stocks only because the mainboard download stopped before the Shenzhen portion; no Shenzhen transfer conclusion is allowed.",
            "Universe is completion- and survivor-biased, not point-in-time constituents.",
            "The same dates and outcomes were previously used in older rule replay; this is a current-model cross-stock holdout diagnostic, not an untouched blind experiment.",
            "The model architecture and artifact were developed after these historical dates; the result cannot establish contemporaneous predictability, profitability, buy/sell accuracy, or production readiness.",
            "No tuning, threshold change, model promotion, or production artifact change is allowed based on this diagnostic.",
        ],
        "forbidden_after_scoring": [
            "Do not change the candidate, neutral band, feature eligibility, sample, labels, bootstrap, or adequacy gate after looking at scores.",
            "Do not interpret a positive transfer diagnostic as blind or forward validation.",
            "Do not make a production change from this run.",
        ],
        "status": "registered_before_scoring",
    }

    RUN.mkdir(parents=True, exist_ok=True)
    (RUN / "input_manifest.json").write_text(json.dumps(input_files, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (RUN / "preregistration.json").write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "study_id": protocol["study_id"],
        "registered_at": protocol["registered_at"],
        "sample_codes": len(selected_codes),
        "exchange_counts": protocol["sample"]["exchange_counts"],
        "code_list_sha256": codes_sha,
        "input_file_manifest_sha256": input_hash,
        "candidate_sha256": protocol["candidate"]["artifact_sha256"],
        "scored": False,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
