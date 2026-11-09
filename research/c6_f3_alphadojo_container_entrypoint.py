"""Offline Qlib plumbing entrypoint for the frozen AlphaDojo exploratory bundle.

No effect metric is computed. Data rights and PIT/action completeness remain
unconfirmed, and forecast rows must contain no labels.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any


MANIFEST_SCHEMA = "c6-f3-alphadojo-qlib-input-v1"
RECEIPT_SCHEMA = "c6-f3-alphadojo-qlib-run-receipt-v1"
SOURCE_RELEASE = "AlphaDojo/dojo_stock_kline@137241d60b0f55c133a3fbafe51f3af4875fc0b5"
SOURCE_SHA256 = "56c22f4aeb67147b3a8208b63d48c41cf757da411da413b3ddbdd9645bf20c7e"
SOURCE_BYTES = 333_092_018
SOURCE_ROWS = 9_412_442
TRANSFORM_SHA256 = "56515a5055515dec1842a25ac752d58930b8d78139d1e05762b7c7b5e8c8e4f0"
EXPECTED_DENOMINATOR = {"train": 7673, "validation": 2722, "forecast": 2839}
EXPECTED_SYMBOL_COUNT = 32
EXPECTED_FEATURES = ["close_return_1d", "intraday_range_pct", "overnight_gap_pct", "log1p_volume"]
PROHIBITED = {"weight", "order", "side", "action", "fill", "turnover", "pnl", "portfolio"}
CODE_RE = re.compile(r"^CN:(?:SSE|SZSE):[0-9]{6}$")
MAX_MANIFEST_BYTES = 64 * 1024
MAX_ROWS_BYTES = 8 * 1024 * 1024
MAX_LINE_BYTES = 16 * 1024


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _read_bounded(path: Path, maximum: int) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("INPUT_FILE_TYPE_OR_SIZE_INVALID")
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("INPUT_SIZE_LIMIT_EXCEEDED")
    return data


def _load(manifest_path: Path, rows_path: Path, expected_manifest_sha256: str,
          expected_rows_sha256: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    manifest_bytes = _read_bounded(manifest_path, MAX_MANIFEST_BYTES)
    rows_bytes = _read_bounded(rows_path, MAX_ROWS_BYTES)
    if _sha(manifest_bytes) != expected_manifest_sha256 or _sha(rows_bytes) != expected_rows_sha256:
        raise ValueError("APPROVED_INPUT_HASH_MISMATCH")
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    expected_fields = {
        "acceptance_status", "action_coverage", "dataset_kind", "effect_status",
        "expected_denominator", "expected_total_rows", "feature_ids", "first_session",
        "forecast_first_session", "forecast_only", "last_session", "market_data",
        "pit_eligibility", "price_basis", "rows_sha256", "schema_version",
        "selected_symbol_count", "selection_sha256", "source_bytes", "source_license_status",
        "source_release", "source_row_denominator", "source_scan_counts", "source_sha256",
        "target_contract", "target_horizon_sessions", "trading_artifacts_allowed",
        "train_last_session", "transform_script_sha256", "validation_first_session",
        "validation_last_session",
    }
    if not isinstance(manifest, dict) or set(manifest) != expected_fields:
        raise ValueError("MANIFEST_FIELDS_MISMATCH")
    if (manifest.get("schema_version") != MANIFEST_SCHEMA
            or manifest.get("dataset_kind") != "exploratory_public_market"
            or manifest.get("forecast_only") is not True
            or manifest.get("market_data") is not True
            or manifest.get("trading_artifacts_allowed") is not False
            or manifest.get("source_release") != SOURCE_RELEASE
            or manifest.get("source_sha256") != SOURCE_SHA256
            or manifest.get("source_bytes") != SOURCE_BYTES
            or manifest.get("source_row_denominator") != SOURCE_ROWS
            or manifest.get("source_license_status") != "not_confirmed"
            or manifest.get("pit_eligibility") != "not_proven"
            or manifest.get("action_coverage") != "not_proven"
            or manifest.get("acceptance_status") != "not_accepted"
            or manifest.get("effect_status") != "not_confirmed"
            or manifest.get("price_basis") != "raw_unadjusted_close"
            or manifest.get("target_contract") != "next-observed-global-session-close-return-v1"
            or manifest.get("target_horizon_sessions") != 1
            or manifest.get("transform_script_sha256") != TRANSFORM_SHA256
            or manifest.get("expected_denominator") != EXPECTED_DENOMINATOR
            or manifest.get("expected_total_rows") != sum(EXPECTED_DENOMINATOR.values())
            or manifest.get("selected_symbol_count") != EXPECTED_SYMBOL_COUNT
            or manifest.get("feature_ids") != EXPECTED_FEATURES):
        raise ValueError("FROZEN_SOURCE_OR_SCOPE_CONTRACT_MISMATCH")
    if manifest.get("rows_sha256") != _sha(rows_bytes):
        raise ValueError("ROWS_HASH_MISMATCH")
    counts = manifest.get("source_scan_counts")
    if (not isinstance(counts, dict) or counts.get("rows_emitted") != manifest["expected_total_rows"]
            or counts.get("selected_duplicate_symbol_day_rows") != 0
            or counts.get("selected_invalid_ohlc_or_volume_rows") != 0
            or counts.get("selected_non_daily_rows") != 0):
        raise ValueError("SOURCE_SCAN_COUNTS_INVALID")

    rows: list[dict[str, Any]] = []
    observed = {name: 0 for name in EXPECTED_DENOMINATOR}
    dates = {name: set() for name in EXPECTED_DENOMINATOR}
    codes: set[str] = set()
    seen: set[tuple[str, str]] = set()
    from io import BytesIO
    stream = BytesIO(rows_bytes)
    while True:
        line = stream.readline(MAX_LINE_BYTES + 1)
        if not line:
            break
        if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
            raise ValueError("JSONL_LINE_INVALID_OR_TOO_LARGE")
        row = json.loads(line.decode("utf-8"))
        if not isinstance(row, dict) or set(row) != {"code", "session", "split", "features", "label"}:
            raise ValueError("ROW_FIELDS_MISMATCH")
        code, session, split, features = row["code"], row["session"], row["split"], row["features"]
        if (not isinstance(code, str) or not CODE_RE.fullmatch(code)
                or not isinstance(session, str) or split not in observed
                or not isinstance(features, dict) or set(features) != set(EXPECTED_FEATURES)):
            raise ValueError("ROW_ID_OR_FEATURE_SCHEMA_INVALID")
        try:
            if date.fromisoformat(session).isoformat() != session:
                raise ValueError
        except ValueError as exc:
            raise ValueError("ROW_SESSION_INVALID") from exc
        key = (code, session)
        if key in seen:
            raise ValueError("DUPLICATE_SECURITY_SESSION")
        seen.add(key)
        codes.add(code)
        if any(str(name).lower() in PROHIBITED for name in row):
            raise ValueError("PROHIBITED_ROW_SCOPE_KEY")
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(float(value)) for value in features.values()):
            raise ValueError("FEATURE_VALUE_INVALID")
        label = row["label"]
        if split == "forecast":
            if label is not None:
                raise ValueError("FORECAST_LABEL_PRESENT")
        elif isinstance(label, bool) or not isinstance(label, (int, float)) or not math.isfinite(float(label)):
            raise ValueError("FIT_LABEL_INVALID")
        observed[split] += 1
        dates[split].add(session)
        rows.append(row)
    if (observed != EXPECTED_DENOMINATOR or len(rows) != sum(EXPECTED_DENOMINATOR.values())
            or len(codes) != EXPECTED_SYMBOL_COUNT):
        raise ValueError("OBSERVED_DENOMINATOR_MISMATCH")
    if (manifest.get("first_session") != min(set.union(*dates.values()))
            or manifest.get("last_session") != max(set.union(*dates.values()))
            or manifest.get("train_last_session") != max(dates["train"])
            or manifest.get("validation_first_session") != min(dates["validation"])
            or manifest.get("validation_last_session") != max(dates["validation"])
            or manifest.get("forecast_first_session") != min(dates["forecast"])
            or not (max(dates["train"]) < min(dates["validation"])
                    and max(dates["validation"]) < min(dates["forecast"]))):
        raise ValueError("CHRONOLOGICAL_SPLIT_BOUNDARIES_INVALID")
    return manifest, rows


class _MarketDataset:
    def __init__(self, rows: list[dict[str, Any]], feature_ids: list[str]):
        import pandas as pd
        self.pd = pd
        self.rows = rows
        self.feature_ids = feature_ids
        self.segments = ["train", "valid", "test"]

    def prepare(self, segment: str, col_set: Any = None, data_key: Any = None):
        pd = self.pd
        source_split = {"train": "train", "valid": "validation", "test": "forecast"}.get(segment)
        if source_split is None:
            raise ValueError("DATASET_SEGMENT_REJECTED")
        selected = [row for row in self.rows if row["split"] == source_split]
        index = pd.MultiIndex.from_tuples([(row["session"], row["code"]) for row in selected],
                                          names=["datetime", "instrument"])
        features = pd.DataFrame([row["features"] for row in selected], index=index,
                                columns=self.feature_ids, dtype="float64")
        features.columns = pd.MultiIndex.from_product([["feature"], self.feature_ids])
        if col_set == "feature":
            return features
        if col_set == ["feature", "label"]:
            labels = pd.DataFrame({("label", "target"): [row["label"] for row in selected]}, index=index)
            labels.columns = pd.MultiIndex.from_tuples([("label", "target")])
            return pd.concat([features, labels], axis=1)
        raise ValueError("DATASET_COLUMN_REQUEST_REJECTED")


def run(manifest_path: Path, rows_path: Path, run_id: str,
        expected_manifest_sha256: str, expected_rows_sha256: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{7,63}", run_id):
        raise ValueError("RUN_ID_INVALID")
    manifest_bytes = _read_bounded(manifest_path, MAX_MANIFEST_BYTES)
    rows_bytes = _read_bounded(rows_path, MAX_ROWS_BYTES)
    manifest, rows = _load(manifest_path, rows_path, expected_manifest_sha256, expected_rows_sha256)
    import qlib
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.workflow import R
    version = getattr(qlib, "__version__", None)
    if version != "0.9.7":
        raise RuntimeError("QLIB_VERSION_UNVERIFIED")
    os.environ.update({"OMP_NUM_THREADS": "2", "TZ": "UTC", "HOME": "/tmp/c6-home"})
    Path(os.environ["HOME"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    provider_scratch = Path("/tmp/c6-qlib-provider")
    provider_scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    qlib.init(provider_uri=str(provider_scratch), region="cn",
              exp_manager={"class": "MLflowExpManager", "module_path": "qlib.workflow.expm",
                           "kwargs": {"uri": "file:/tmp/c6-mlruns",
                                      "default_exp_name": f"c6-alphadojo-exploratory-{run_id}"}})
    model = LGBModel(loss="mse", num_boost_round=16, early_stopping_rounds=5,
                     num_leaves=8, seed=41, deterministic=True,
                     force_col_wise=True, num_threads=2, verbosity=-1)
    dataset = _MarketDataset(rows, manifest["feature_ids"])
    with R.start(experiment_name=f"c6-alphadojo-exploratory-{run_id}"):
        model.fit(dataset, verbose_eval=False)
        predictions = model.predict(dataset, segment="test")
    if len(predictions) != EXPECTED_DENOMINATOR["forecast"]:
        raise RuntimeError("FORECAST_PREDICTION_DENOMINATOR_MISMATCH")
    expected_keys = {(row["code"], row["session"]) for row in rows if row["split"] == "forecast"}
    prediction_rows = []
    seen = set()
    for (session, code), value in predictions.items():
        row = {"code": str(code), "session": str(session), "prediction": float(value)}
        if (row["code"], row["session"]) in seen or (row["code"], row["session"]) not in expected_keys:
            raise RuntimeError("FORECAST_OUTPUT_KEY_DENOMINATOR_MISMATCH")
        if not math.isfinite(row["prediction"]):
            raise RuntimeError("FORECAST_OUTPUT_NONFINITE")
        seen.add((row["code"], row["session"]))
        prediction_rows.append(row)
    if seen != expected_keys:
        raise RuntimeError("FORECAST_OUTPUT_KEY_DENOMINATOR_MISMATCH")
    prediction_rows.sort(key=lambda row: (row["session"], row["code"]))
    return {
        "schema": RECEIPT_SCHEMA,
        "run_id": run_id,
        "dataset_kind": "exploratory_public_market",
        "input_manifest_sha256": _sha(manifest_bytes),
        "input_rows_sha256": _sha(rows_bytes),
        "qlib_executed": True,
        "qlib_version": version,
        "forecast_count": len(prediction_rows),
        "predictions": prediction_rows,
        "license_status": "not_confirmed",
        "pit_eligibility": "not_proven",
        "effect_status": "not_confirmed",
        "acceptance_status": "not_accepted",
        "qlib_integration_scope": "lgbmodel_dataset_api_smoke_without_native_provider",
        "native_provider_data_used": False,
        "trading_artifacts_allowed": False,
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 5:
        print("usage: c6_f3_alphadojo_container_entrypoint.py MANIFEST ROWS RUN_ID MANIFEST_SHA256 ROWS_SHA256",
              file=sys.stderr)
        return 64
    try:
        result = run(Path(args[0]), Path(args[1]), args[2], args[3], args[4])
    except Exception as exc:
        print(json.dumps({"status": "failed", "reason": type(exc).__name__ + ":" + str(exc)},
                         sort_keys=True), file=sys.stderr)
        return 1
    print("C6_ALPHADOJO_QLIB_RESULT=" + _canonical(result).decode("utf-8"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
