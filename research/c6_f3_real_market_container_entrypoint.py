"""Offline Qlib plumbing smoke over an exploratory market-data sample only.

No market-effect metric is produced. Forecast rows are label-free and output
contains predictions only. The host launcher supplies read-only, hash-bound
inputs and a one-use signed approval.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any


MANIFEST_SCHEMA = "c6-f3-real-market-qlib-input-v1"
RECEIPT_SCHEMA = "c6-f3-real-market-qlib-run-receipt-v1"
MAX_MANIFEST_BYTES = 64 * 1024
MAX_ROWS_BYTES = 8 * 1024 * 1024
MAX_LINE_BYTES = 16 * 1024
PROHIBITED = {"order", "side", "action", "fill", "weight", "portfolio", "pnl", "turnover"}
CODE_RE = re.compile(r"^CN:(?:SSE|SZSE):[0-9]{6}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
EXPECTED_DB_SHA256 = "95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778"
EXPECTED_SAMPLE_SHA256 = "88ea26a7a5ec6b7765d2733c5b06ee4d7f1bbad417d65918f940cfd1cb4ba905"
EXPECTED_REQUEST_SHA256 = "53bb2ab0cd57b6746433300020af8c32a529c1203ebd0cfa6667d0539cbc578f"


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


def _load(manifest_path: Path, rows_path: Path, expected_manifest_sha: str,
          expected_rows_sha: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    manifest_bytes = _read_bounded(manifest_path, MAX_MANIFEST_BYTES)
    rows_bytes = _read_bounded(rows_path, MAX_ROWS_BYTES)
    if _sha(manifest_bytes) != expected_manifest_sha or _sha(rows_bytes) != expected_rows_sha:
        raise ValueError("APPROVED_INPUT_HASH_MISMATCH")
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema_version") != MANIFEST_SCHEMA:
        raise ValueError("MANIFEST_SCHEMA_MISMATCH")
    if any(str(key).lower() in PROHIBITED for key in manifest):
        raise ValueError("PROHIBITED_MANIFEST_SCOPE_KEY")
    if (manifest.get("dataset_kind") != "exploratory_public_market"
            or manifest.get("forecast_only") is not True
            or manifest.get("trading_artifacts_allowed") is not False
            or manifest.get("source_license_status") != "not_confirmed"
            or manifest.get("pit_eligibility") != "not_proven"
            or manifest.get("acceptance_status") != "not_accepted"
            or manifest.get("effect_status") != "not_confirmed"):
        raise ValueError("MANIFEST_SCOPE_OR_EVIDENCE_STATUS_INVALID")
    if (manifest.get("source_database_sha256") != EXPECTED_DB_SHA256
            or manifest.get("source_sample_sha256") != EXPECTED_SAMPLE_SHA256
            or manifest.get("source_request_sha256") != EXPECTED_REQUEST_SHA256
            or manifest.get("source_release") != "noblechang/a-share-data@FREE_DATA_v0"
            or not isinstance(manifest.get("transform_script_sha256"), str)
            or not SHA_RE.fullmatch(manifest["transform_script_sha256"])):
        raise ValueError("DATA_LINEAGE_OR_TRANSFORM_HASH_MISMATCH")
    if manifest.get("rows_sha256") != _sha(rows_bytes):
        raise ValueError("ROWS_HASH_MISMATCH")
    features = manifest.get("feature_ids")
    denominator = manifest.get("expected_denominator")
    if (not isinstance(features, list) or len(features) != 4 or len(set(features)) != 4
            or denominator != {"train": 1089, "validation": 198, "forecast": 396}
            or manifest.get("expected_total_rows") != 1683
            or manifest.get("active_security_count") != 99
            or manifest.get("target_contract") != "next-observed-session-close-return-v1"
            or manifest.get("target_horizon_sessions") != 1):
        raise ValueError("FROZEN_DATASET_CONTRACT_MISMATCH")
    rows: list[dict[str, Any]] = []
    counts = {"train": 0, "validation": 0, "forecast": 0}
    seen: set[tuple[str, str]] = set()
    dates: dict[str, set[str]] = {key: set() for key in counts}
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
        code, session, split, values = row["code"], row["session"], row["split"], row["features"]
        if (not isinstance(code, str) or not CODE_RE.fullmatch(code)
                or not isinstance(session, str) or split not in counts
                or not isinstance(values, dict) or set(values) != set(features)):
            raise ValueError("ROW_ID_OR_FEATURE_SCHEMA_INVALID")
        if any(key.lower() in PROHIBITED for key in row):
            raise ValueError("PROHIBITED_OUTPUT_SCOPE_KEY")
        key = (code, session)
        if key in seen:
            raise ValueError("DUPLICATE_SECURITY_SESSION")
        seen.add(key)
        for value in values.values():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise ValueError("NONFINITE_FEATURE")
        label = row["label"]
        if split == "forecast":
            if label is not None:
                raise ValueError("FORECAST_LABEL_PRESENT")
        elif isinstance(label, bool) or not isinstance(label, (int, float)) or not math.isfinite(float(label)):
            raise ValueError("FIT_LABEL_INVALID")
        counts[split] += 1
        dates[split].add(session)
        rows.append(row)
    if counts != denominator:
        raise ValueError("OBSERVED_SPLIT_DENOMINATOR_MISMATCH")
    if not (max(dates["train"]) < min(dates["validation"])
            and max(dates["validation"]) < min(dates["forecast"])):
        raise ValueError("CHRONOLOGICAL_SPLIT_ORDER_INVALID")
    return manifest, rows


class _MarketDataset:
    def __init__(self, rows: list[dict[str, Any]], feature_ids: list[str]):
        import pandas as pd
        self.pd = pd
        self.rows = rows
        self.feature_ids = feature_ids
        # Qlib's LGBModel._prepare_data inspects dataset.segments before it
        # calls prepare("train"/"valid"). The forecast segment is only used
        # by predict(); it never exposes a label frame to model.fit().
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
        expected_manifest_sha: str, expected_rows_sha: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{7,63}", run_id):
        raise ValueError("RUN_ID_INVALID")
    manifest_bytes = _read_bounded(manifest_path, MAX_MANIFEST_BYTES)
    rows_bytes = _read_bounded(rows_path, MAX_ROWS_BYTES)
    manifest, rows = _load(manifest_path, rows_path, expected_manifest_sha, expected_rows_sha)
    import qlib
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data.dataset.handler import DataHandlerLP
    from qlib.workflow import R
    version = getattr(qlib, "__version__", None)
    if not version:
        raise RuntimeError("QLIB_VERSION_UNVERIFIED")
    os.environ.update({"OMP_NUM_THREADS": "2", "TZ": "UTC", "HOME": "/tmp/c6-home"})
    Path(os.environ["HOME"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    qlib.init(provider_uri="/tmp/c6-qlib-provider", region="cn",
              exp_manager={"class": "MLflowExpManager", "module_path": "qlib.workflow.expm",
                           "kwargs": {"uri": "file:/tmp/c6-mlruns",
                                      "default_exp_name": f"c6-exploratory-{run_id}"}})
    dataset = _MarketDataset(rows, manifest["feature_ids"])
    model = LGBModel(loss="mse", num_boost_round=16, early_stopping_rounds=5,
                     num_leaves=8, seed=41, deterministic=True,
                     force_col_wise=True, num_threads=2, verbosity=-1)
    with R.start(experiment_name=f"c6-exploratory-{run_id}"):
        model.fit(dataset, verbose_eval=False)
        predictions = model.predict(dataset, segment="test")
    expected = manifest["expected_denominator"]["forecast"]
    if len(predictions) != expected:
        raise RuntimeError("FORECAST_PREDICTION_DENOMINATOR_MISMATCH")
    prediction_rows = []
    for (session, code), value in predictions.items():
        number = float(value)
        if not math.isfinite(number):
            raise RuntimeError("NONFINITE_FORECAST_OUTPUT")
        prediction_rows.append({"code": str(code), "session": str(session), "prediction": number})
    prediction_rows.sort(key=lambda row: (row["session"], row["code"]))
    result = {
        "schema": RECEIPT_SCHEMA, "run_id": run_id, "dataset_kind": "exploratory_public_market",
        "input_manifest_sha256": _sha(manifest_bytes), "input_rows_sha256": _sha(rows_bytes),
        "qlib_executed": True, "qlib_version": version,
        "forecast_count": len(prediction_rows), "predictions": prediction_rows,
        "license_status": "not_confirmed", "pit_eligibility": "not_proven",
        "effect_status": "not_confirmed", "acceptance_status": "not_accepted",
        "trading_artifacts_allowed": False,
    }
    return result


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 5:
        print("usage: c6_f3_real_market_container_entrypoint.py MANIFEST ROWS RUN_ID MANIFEST_SHA256 ROWS_SHA256",
              file=sys.stderr)
        return 64
    try:
        result = run(Path(args[0]), Path(args[1]), args[2], args[3], args[4])
    except Exception as exc:
        print(json.dumps({"status": "failed", "reason": type(exc).__name__ + ":" + str(exc)},
                         sort_keys=True), file=sys.stderr)
        return 1
    print("C6_F3_REAL_MARKET_RESULT=" + _canonical(result).decode("utf-8"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
