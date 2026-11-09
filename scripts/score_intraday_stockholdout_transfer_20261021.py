"""Score the preregistered frozen-model ticker-transfer study (no fitting)."""
import datetime as dt
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analysis.intraday_calibrated_model import FEATURES, SLOT_MINUTES, calibrated_values, feature_frame, neutral_band, target_at

OUT = ROOT / "runtime/research/intraday_stockholdout_transfer_20261021"
PREREG = json.loads((OUT / "preregistration.json").read_text(encoding="utf-8"))
INPUTS = json.loads((OUT / "input_manifest.json").read_text(encoding="utf-8"))
MODEL_PATH = ROOT / "runtime/models/intraday/mainboard_v2.json"

def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest().upper()

assert PREREG["status"] == "preregistered_before_scoring" and PREREG["scored"] is False
assert sha(MODEL_PATH) == PREREG["candidate"]["sha256"], "Frozen model changed after preregistration"
assert len(INPUTS["codes"]) == PREREG["sample"]["count"] == 903
domain_lo = np.asarray(json.loads(MODEL_PATH.read_text(encoding="utf-8"))["domain"]["lower"], dtype=np.float32)
artifact = json.loads(MODEL_PATH.read_text(encoding="utf-8"))
hmodel = artifact["horizons"]["5"]
assert hmodel["approved_by_exchange"].get("sh") and hmodel["probability_approved_by_exchange"].get("sh")
domain_hi = np.asarray(artifact["domain"]["upper"], dtype=np.float32)
baseline = np.asarray(hmodel["prior_by_exchange"]["sh"], dtype=float)
start, end = pd.Timestamp("2026-09-01"), pd.Timestamp("2026-10-19 23:59:59")
class_order = ["down", "neutral", "up"]
day_sums, day_counts, stock_rows = {}, {}, []
counts = {"input_stocks": len(INPUTS["codes"]), "processed_stocks": 0, "test_feature_rows": 0,
          "usable_with_target": 0, "rejected_domain": 0, "paired_rows": 0,
          "labels": {k: 0 for k in class_order}}
started = time.time()

for pos, item in enumerate(INPUTS["codes"], 1):
    path = Path(item["file"])
    if sha(path) != item["sha256"]:
        raise RuntimeError(f"Input changed after preregistration: {item['exchange_code']}")
    raw = pd.read_csv(path, compression="gzip", usecols=["time", "open", "high", "low", "close", "volume"],
                      dtype={"time": "string"})
    stamp_text = raw["time"].str.slice(0, 14)
    raw["date"] = pd.to_datetime(stamp_text, format="%Y%m%d%H%M%S", errors="coerce").dt.strftime("%Y-%m-%d %H:%M:%S")
    raw = raw.dropna(subset=["date"])
    frame = feature_frame(raw[["date", "open", "high", "low", "close", "volume"]], item["code"])
    if frame.empty:
        counts["processed_stocks"] += 1
        continue
    close_at = dict(zip(frame["stamp"].astype(str), frame["close"].astype(float)))
    chosen = frame[(frame["stamp"] >= start) & (frame["stamp"] <= end)].copy()
    counts["test_feature_rows"] += len(chosen)
    if chosen.empty:
        counts["processed_stocks"] += 1
        continue
    x_all = chosen[list(FEATURES)].to_numpy(dtype=np.float32)
    outside = ((x_all < domain_lo) | (x_all > domain_hi)).sum(axis=1)
    candidates = []
    for idx, stamp in enumerate(chosen["stamp"]):
        target = target_at(stamp.to_pydatetime(), 5)
        candidates.append(None if target is None else target.strftime("%Y-%m-%d %H:%M:%S"))
    chosen["target_at"] = candidates
    chosen["target_close"] = chosen["target_at"].map(close_at)
    valid_target = chosen["target_close"].notna().to_numpy()
    usable = chosen["usable"].to_numpy(dtype=bool)
    eligible = usable & valid_target
    counts["usable_with_target"] += int(eligible.sum())
    allowed = eligible & (outside <= 2)
    counts["rejected_domain"] += int((eligible & (outside > 2)).sum())
    if not allowed.any():
        counts["processed_stocks"] += 1
        continue
    selected = chosen.loc[allowed]
    x = x_all[allowed]
    close = selected["close"].to_numpy(dtype=float)
    future = selected["target_close"].to_numpy(dtype=float)
    observed_return = (future / close - 1.0) * 100.0
    bands = neutral_band(x, 5)
    y = np.where(observed_return <= -bands, 0, np.where(observed_return >= bands, 2, 1))
    predicted, probs, _ = calibrated_values(hmodel, x)
    probs = np.asarray(probs, dtype=float)
    if not np.isfinite(probs).all() or not np.allclose(probs.sum(axis=1), 1, atol=1e-5):
        raise RuntimeError(f"Invalid probabilities for {item['exchange_code']}")
    onehot = np.eye(3)[y]
    brier = np.square(probs - onehot).sum(axis=1)
    prior_brier = np.square(baseline[None, :] - onehot).sum(axis=1)
    gains = prior_brier - brier
    days = selected["day"].astype(str).to_numpy()
    for day in np.unique(days):
        mask = days == day
        day_sums[day] = day_sums.get(day, 0.0) + float(gains[mask].sum())
        day_counts[day] = day_counts.get(day, 0) + int(mask.sum())
    counts["paired_rows"] += len(y)
    for label, n in zip(class_order, np.bincount(y, minlength=3)):
        counts["labels"][label] += int(n)
    stock_rows.append({"code": item["code"], "exchange_code": item["exchange_code"], "rows": int(len(y)),
                       "brier": float(brier.mean()), "prior_brier": float(prior_brier.mean()),
                       "gain": float(gains.mean()), "argmax_accuracy": float((probs.argmax(1) == y).mean())})
    counts["processed_stocks"] += 1
    if pos % 50 == 0 or pos == len(INPUTS["codes"]):
        print(f"processed {pos}/{len(INPUTS['codes'])}; paired_rows={counts['paired_rows']}; elapsed={time.time()-started:.1f}s", flush=True)

daily = [{"day": day, "n": day_counts[day], "mean_gain": day_sums[day] / day_counts[day]}
         for day in sorted(day_counts)]
daily_gain = np.asarray([x["mean_gain"] for x in daily], dtype=float)
rng = np.random.default_rng(20261021)
reps, block, nday = 20000, 3, len(daily_gain)
if nday:
    block_count = (nday + block - 1) // block
    starts = rng.integers(0, nday, size=(reps, block_count))
    indices = (starts[:, :, None] + np.arange(block)[None, None, :]) % nday
    samples = daily_gain[indices].reshape(reps, -1)
    boot = samples.mean(axis=1)
    ci = np.quantile(boot, [0.025, 0.975]).tolist()
else:
    ci = [None, None]
total_n = counts["paired_rows"]
model_brier = (sum(r["brier"] * r["rows"] for r in stock_rows) / total_n) if total_n else None
prior_brier = (sum(r["prior_brier"] * r["rows"] for r in stock_rows) / total_n) if total_n else None
gain = prior_brier - model_brier if total_n else None
adequate = (len(stock_rows) >= 100 and nday >= 25 and total_n >= 50000)
signal = bool(adequate and gain > 0 and ci[0] > 0)
result = {
  "study_id": PREREG["study_id"], "scored_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
  "preregistration_sha256": sha(OUT / "preregistration.json"), "candidate_model_sha256": sha(MODEL_PATH),
  "sample_manifest_sha256": sha(OUT / "input_manifest.json"), "counts": counts,
  "eligible_stocks": len(stock_rows), "sessions": nday, "brier_definition": "mean sum((p-onehot)^2), 3 classes",
  "model_brier": model_brier, "same_rows_frozen_sh_prior_brier": prior_brier,
  "paired_gain_prior_minus_model": gain, "relative_improvement_pct": (100 * gain / prior_brier if prior_brier else None),
  "daily_block_bootstrap_95pct_ci_gain": ci, "daily_mean_gain": daily_gain.mean().item() if nday else None,
  "adequacy_passed": adequate, "exploratory_transfer_signal_per_preregistered_rule": signal,
  "class_shares": {k: counts["labels"][k] / total_n for k in class_order} if total_n else {},
  "stocks": stock_rows, "daily": daily,
  "disclaimer": "This is ticker-transfer evidence on previously reviewed dates, not blind temporal or prospective validation. No tuning, production update, or release approval."
}
(OUT / "score.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
prereg = dict(PREREG)
prereg["scored"] = True
prereg["scored_at"] = result["scored_at"]
(OUT / "preregistration.json").write_text(json.dumps(prereg, ensure_ascii=False, indent=2), encoding="utf-8")
def pct(v): return "n/a" if v is None else f"{v:.2%}"
md = ["# 冻结模型未见股票迁移快检", "", f"- 预注册：{PREREG['registered_at']}", f"- 评分完成：{result['scored_at']}",
      f"- 模型：`{artifact['artifact_id']}`；SHA-256 `{result['candidate_model_sha256']}`", "- 测试期：2026-09-01 至 2026-10-19；5分钟目标；沪市主板。",
      f"- 数据量：处理 {counts['processed_stocks']}/{counts['input_stocks']} 只；可配对 {total_n:,} 条；{nday} 个交易日；{len(stock_rows)} 只进入评分。",
      f"- 可用特征且有目标：{counts['usable_with_target']:,}；超模型域拒绝：{counts['rejected_domain']:,}。",
      "", "## 主要结果", "", "| 指标 | 结果 |", "|---|---:|",
      f"| 冻结模型 Brier | {model_brier:.6f} |" if model_brier is not None else "| 冻结模型 Brier | n/a |",
      f"| 同行同标签沪市先验 Brier | {prior_brier:.6f} |" if prior_brier is not None else "| 同行同标签沪市先验 Brier | n/a |",
      f"| 配对增益（先验−模型） | {gain:+.6f} |" if gain is not None else "| 配对增益 | n/a |",
      f"| 相对改善 | {pct(result['relative_improvement_pct']/100 if result['relative_improvement_pct'] is not None else None)} |",
      f"| 3日移动区块 bootstrap 95% CI | [{ci[0]:+.6f}, {ci[1]:+.6f}] |" if ci[0] is not None else "| Bootstrap CI | n/a |",
      f"| 类别占比（跌/中/涨） | {counts['labels']['down']/total_n:.1%} / {counts['labels']['neutral']/total_n:.1%} / {counts['labels']['up']/total_n:.1%} |" if total_n else "| 类别占比 | n/a |",
      "", f"预注册门槛：adequacy={adequate}；探索性迁移信号={signal}。该信号**不构成发布/交易通过**。", "",
      "## 解释边界", "", "- 903只输入来自完整下载股票减去模型360只证券；实际全部是沪市，源于原始下载不完整，不能外推到深市或全市场。",
      "- 日期已被旧规则研究及模型时间测试使用；这是模型未见证券的横截面迁移检查，不是新日期盲测。样本也没有退市证券和历史成分回溯。",
      "- Brier 是概率误差，不等于涨跌方向准确率、收益或买卖点有效。标签重叠，区块区间只作探索性不确定度摘要。",
      "- 本次没有训练或调参；生产模型保持原 SHA-256。", ""]
(OUT / "summary.md").write_text("\n".join(md), encoding="utf-8")
print(json.dumps({"paired_rows": total_n, "stocks": len(stock_rows), "sessions": nday,
                  "model_brier": model_brier, "prior_brier": prior_brier, "gain": gain,
                  "ci95": ci, "adequacy_passed": adequate, "exploratory_transfer_signal": signal,
                  "elapsed_seconds": round(time.time()-started, 1), "output": str(OUT)}, ensure_ascii=False, indent=2))
