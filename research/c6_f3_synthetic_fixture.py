"""Deterministic synthetic-only fixture generator for the C6 Qlib smoke path."""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any


SCHEMA = "lumo-c6-f3-synthetic-qlib-v1"
SEED = 20261031
FEATURES = ["trend", "cycle", "noise_proxy"]
SYMBOLS = [f"SYN{i:03d}" for i in range(1, 6)]


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _session(base: date, offset: int) -> str:
    # Synthetic ordinal days intentionally avoid claiming exchange-calendar data.
    return (base + timedelta(days=offset)).isoformat()


def make_fixture() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    for split, start, count in (("train", 0, 20), ("validation", 20, 5), ("forecast", 25, 5)):
        for day_idx in range(start, start + count):
            for symbol_idx, code in enumerate(SYMBOLS):
                trend = (day_idx - 10) / 10.0 + symbol_idx * 0.07
                cycle = ((day_idx % 4) - 1.5) / 2.0
                noise_proxy = ((day_idx * 7 + symbol_idx * 3 + SEED) % 11) / 10.0
                label = round(0.012 * trend - 0.003 * cycle + 0.001 * noise_proxy, 8) if split != "forecast" else None
                rows.append({
                    "code": code,
                    "session": _session(date(2020, 1, 1), day_idx),
                    "split": split,
                    "features": {"trend": trend, "cycle": cycle, "noise_proxy": noise_proxy},
                    "label": label,
                })
    rows_payload = canonical_json(rows) + b"\n"
    counts = {split: sum(row["split"] == split for row in rows)
              for split in ("train", "validation", "forecast")}
    manifest = {
        "schema_version": SCHEMA,
        "dataset_kind": "synthetic",
        "market_data": False,
        "fixture_generator": "c6-f3-synthetic-fixture.v1",
        "seed": SEED,
        "feature_ids": FEATURES,
        "split_semantics": "generated toy rows; forecast rows contain no target labels",
        "expected_denominator": counts,
        "rows_sha256": hashlib.sha256(rows_payload).hexdigest(),
        "model_config": {"num_boost_round": 12, "num_leaves": 4, "seed": SEED},
        "fixture_id": "synthetic-qlib-fixture-v1",
    }
    return manifest, rows


def write_fixture(root: Path) -> tuple[Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    manifest_path, rows_path = root / "manifest.json", root / "rows.json"
    if manifest_path.exists() or rows_path.exists():
        raise FileExistsError("refusing to overwrite existing synthetic fixture")
    manifest, rows = make_fixture()
    rows_bytes = canonical_json(rows) + b"\n"
    manifest_bytes = canonical_json(manifest) + b"\n"
    for path, payload in ((rows_path, rows_bytes), (manifest_path, manifest_bytes)):
        with path.open("xb") as stream:
            stream.write(payload)
            stream.flush()
    return manifest_path, rows_path


if __name__ == "__main__":
    workspace = Path(__file__).resolve().parents[1]
    target = workspace / "lab_tmp" / "portfolio_c6_20261031" / "f3_docker_work" / "fixtures"
    paths = write_fixture(target)
    print("\n".join(f"{path} sha256={hashlib.sha256(path.read_bytes()).hexdigest()}" for path in paths))
