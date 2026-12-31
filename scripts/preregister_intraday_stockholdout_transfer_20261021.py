"""Freeze the cached-stock transfer sample before scoring any labels."""
import hashlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runtime/research/intraday_stockholdout_transfer_20261021"
FULL = ROOT / "runtime/research/mainboard_5m_20251020_20261019/download_manifest.json"
POOL = ROOT / "runtime/research/intraday_calibration_v2/dataset_manifest.json"
MODEL = ROOT / "runtime/models/intraday/mainboard_v2.json"

def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest().upper()

full, pool, model = (json.loads(p.read_text(encoding="utf-8")) for p in (FULL, POOL, MODEL))
trained = {str(x["code"])[-6:] for x in pool["stocks"]}
eligible = []
for code, item in full["results"].items():
    bare = str(code)[-6:]
    if item.get("status") == "ok" and bare not in trained:
        path = Path(item["file"])
        if not path.is_absolute():
            path = ROOT / path
        eligible.append({"code": bare, "exchange_code": code, "file": str(path),
                         "rows": item.get("rows"), "sha256": sha(path)})
eligible.sort(key=lambda x: x["exchange_code"])
assert len(eligible) == 903, f"Universe changed: expected 903, got {len(eligible)}"
assert all(x["code"].startswith(("600", "601", "603", "605")) for x in eligible), "Unexpected non-SH sample"
assert len({x["code"] for x in eligible}) == len(eligible)
model_sha = sha(MODEL)
registered = _cn_now().astimezone().isoformat(timespec="seconds")
inputs = {"created_at": registered, "sample_rule": "all status=ok BaoStock 2025-10-20..2026-10-19 stocks outside the frozen 360-stock model dataset",
          "count": len(eligible), "all_shanghai": True, "codes": eligible}
inputs_path = OUT / "input_manifest.json"
OUT.mkdir(parents=True, exist_ok=True)
inputs_path.write_text(json.dumps(inputs, ensure_ascii=False, indent=2), encoding="utf-8")
prereg = {
  "study_id": "intraday_stockholdout_transfer_20261021", "registered_at": registered,
  "status": "preregistered_before_scoring", "scored": False,
  "question": "Does the frozen 5-minute probability model improve same-row multiclass Brier score over its frozen Shanghai class-frequency prior on previously unseen Shanghai tickers?",
  "candidate": {"artifact_id": model["artifact_id"], "sha256": model_sha, "feature_version": model["feature_version"], "evaluation_through": model["evaluation_through"], "horizon_minutes": 5},
  "sample": {"count": len(eligible), "rule": inputs["sample_rule"], "exchange": "Shanghai main board only; download-completion complement, not a representative market sample", "code_list_sha256": hashlib.sha256("\n".join(x["exchange_code"] for x in eligible).encode()).hexdigest().upper(), "input_manifest_sha256": sha(inputs_path)},
  "data": {"source": full["source"], "date_range": ["2026-09-01", "2026-10-19"], "feature_history_from": "2025-10-20", "no_new_requests": True},
  "frozen_logic": {"feature_builder": "analysis.intraday_calibrated_model.feature_frame", "label": "next scheduled 5-minute slot close return classified by frozen neutral_band(x,5)", "probabilities": "production artifact's frozen calibrated_values for horizon 5", "baseline": "frozen artifact prior_by_exchange['sh']", "eligibility": "usable feature row; target slot exists in same stock; no more than two features outside frozen model domain; candidate and baseline scored on identical rows", "class_order": ["down", "neutral", "up"]},
  "primary_metric": "mean multiclass Brier score; paired gain = baseline Brier - candidate Brier; positive favors candidate",
  "uncertainty": {"method": "circular moving-block bootstrap over daily paired mean gains", "block_days": 3, "replicates": 20000, "seed": 20261021},
  "minimum_adequacy": {"distinct_stocks": 100, "distinct_sessions": 25, "paired_rows": 50000},
  "decision_rule": "exploratory transfer signal only if adequacy passes, paired gain > 0 and the 95% block-bootstrap interval lower bound > 0; otherwise no improvement is established. This cannot approve production release.",
  "limitations": ["All eligible securities are Shanghai-only because the previous download completed unevenly.", "The same dates were used in earlier rule research and in the frozen artifact's temporal test; this is ticker-transfer evidence, not blind date holdout or prospective validation.", "The files are current-survivor universe data; delisted and historical membership reconstruction is absent.", "No threshold, feature, model, or production artifact may be changed based on this result."],
  "production_change_authorized": False
}
(OUT / "preregistration.json").write_text(json.dumps(prereg, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"study_id": prereg["study_id"], "status": prereg["status"], "scored": False,
                  "sample_count": len(eligible), "all_shanghai": True, "model_sha256": model_sha,
                  "input_manifest_sha256": prereg["sample"]["input_manifest_sha256"], "output": str(OUT)}, ensure_ascii=False, indent=2))
