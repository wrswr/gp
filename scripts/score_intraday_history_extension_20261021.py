"""Score the preregistered historical extension without touching production."""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runtime/research/intraday_history_extension_20261021"
sys.path.insert(0, str(ROOT))
from scripts import run_intraday_regime_transfer_20261021 as runner  # noqa: E402
from analysis.intraday_calibrated_model import FEATURES, HORIZONS  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def aligned(model, x: np.ndarray) -> np.ndarray:
    raw = model.predict_proba(x)
    out = np.zeros((len(x), 3), dtype=np.float64)
    out[:, np.asarray(model.classes_, dtype=int)] = raw
    return out


def calibration_prior(x: np.ndarray, y: np.ndarray) -> dict[str, np.ndarray]:
    exchange_ix = FEATURES.index("shenzhen")
    priors = {}
    for exchange, flag in (("sh", 0), ("sz", 1)):
        mask = x[:, exchange_ix] == flag
        if not mask.any():
            raise RuntimeError(f"Missing calibration data for {exchange}")
        priors[exchange] = np.bincount(y[mask], minlength=3) / int(mask.sum())
    return priors


def row_prior(x: np.ndarray, priors: dict[str, np.ndarray]) -> np.ndarray:
    exchange_ix = FEATURES.index("shenzhen")
    return np.asarray([priors["sz" if row[exchange_ix] else "sh"] for row in x])


def score_secondary_models(arrays: dict[str, np.ndarray], registration: dict) -> dict:
    options = registration["secondary_model_families"]
    results = {item["name"]: {"registered_parameters": item["parameters"], "folds": {}}
               for item in options}
    daily_by_model = {item["name"]: [] for item in options}
    rng_alphas = tuple(registration["alpha_grid"])

    for fold in registration["folds"]:
        parts = {}
        for split in ("train", "calibration", "test"):
            key = f"{fold['name']}_{split}"
            parts[split] = {name: arrays.get(key + "_" + name) for name in ("x", "y", "day", "code")}
        train, cal, test = (parts[name] for name in ("train", "calibration", "test"))
        mt = np.isfinite(train["y"][:, 0]); mc = np.isfinite(cal["y"][:, 0]); me = np.isfinite(test["y"][:, 0])
        xt = train["x"][mt]; xc = cal["x"][mc]; xe = test["x"][me]
        yt = runner.preregistered_labels(xt, train["y"][mt, 0], 5)
        yc = runner.preregistered_labels(xc, cal["y"][mc, 0], 5)
        ye = runner.preregistered_labels(xe, test["y"][me, 0], 5)
        if not len(xt) or not len(xc) or not len(xe):
            for item in options:
                results[item["name"]]["folds"][fold["name"]] = {"status": "insufficient_rows"}
                daily_by_model[item["name"]].append([])
            continue
        priors = calibration_prior(xc, yc)
        prior_cal = row_prior(xc, priors)
        prior_test = row_prior(xe, priors)
        onehot_cal = np.eye(3, dtype=np.float64)[yc]
        onehot_test = np.eye(3, dtype=np.float64)[ye]
        day = test["day"][me]

        for item in options:
            name = item["name"]
            p = item["parameters"]
            if name == "HistGradientBoosting":
                model = HistGradientBoostingClassifier(
                    max_iter=p["max_iter"], learning_rate=p["learning_rate"], max_leaf_nodes=p["max_leaf_nodes"],
                    min_samples_leaf=p["min_samples_leaf"], l2_regularization=p["l2_regularization"],
                    early_stopping=p["early_stopping"], random_state=p["random_state"],
                )
            elif name == "ScaledMultinomialLogisticRegression":
                model = make_pipeline(StandardScaler(), LogisticRegression(
                    solver=p["solver"], C=p["C"], max_iter=p["max_iter"], class_weight=p["class_weight"],
                    random_state=p["random_state"],
                ))
            else:
                raise RuntimeError(f"Unregistered secondary model name: {name}")

            started = time.monotonic()
            model.fit(xt, yt)
            raw_cal, raw_test = aligned(model, xc), aligned(model, xe)
            alpha = min(rng_alphas, key=lambda a: float(np.square(a * raw_cal + (1 - a) * prior_cal - onehot_cal).sum(axis=1).mean()))
            candidate = alpha * raw_test + (1 - alpha) * prior_test
            gain = np.square(prior_test - onehot_test).sum(axis=1) - np.square(candidate - onehot_test).sum(axis=1)
            import pandas as pd
            day_rows = pd.DataFrame({"day": day, "gain": gain}).groupby("day", sort=True).agg(gain=("gain", "mean"), n=("gain", "size"))
            daily_by_model[name].append([{"day": str(date), "gain": float(row.gain), "n": int(row.n)} for date, row in day_rows.iterrows()])
            cand_metric = runner.metric(candidate, ye)
            base_metric = runner.metric(prior_test, ye)
            results[name]["folds"][fold["name"]] = {
                "status": "scored", "alpha": alpha, "n_train": int(len(xt)), "n_calibration": int(len(xc)),
                "n_test": int(len(xe)), "test_sessions": int(len(np.unique(day))),
                "test_stocks": int(len(np.unique(test["code"][me]))),
                "candidate": cand_metric, "exchange_frequency_prior": base_metric,
                "brier_improvement_relative_pct": float(100 * (1 - cand_metric["brier"] / base_metric["brier"])),
                "fit_runtime_seconds": round(time.monotonic() - started, 2),
            }
            print(f"SECONDARY {name} {fold['name']}: Brier {cand_metric['brier']:.5f} vs {base_metric['brier']:.5f}; alpha={alpha:.2f}", flush=True)

    for item in options:
        name = item["name"]
        rows = [v for v in results[name]["folds"].values() if v.get("status") == "scored"]
        total = sum(row["n_test"] for row in rows)
        results[name]["pooled_brier"] = sum(row["candidate"]["brier"] * row["n_test"] for row in rows) / total if total else None
        results[name]["pooled_prior_brier"] = sum(row["exchange_frequency_prior"]["brier"] * row["n_test"] for row in rows) / total if total else None
        results[name]["pooled_relative_brier_improvement_pct"] = (
            100 * (1 - results[name]["pooled_brier"] / results[name]["pooled_prior_brier"])
            if total and results[name]["pooled_prior_brier"] else None)
        results[name]["paired_daily_block_bootstrap"] = runner.paired_daily_block_ci(
            daily_by_model[name], registration["bootstrap"])
        results[name]["selection_and_use"] = "Exploratory only; no winner-selection or production update from these same test windows."
    return results


def main() -> int:
    registration_path = OUT / "preregistration.json"
    registration = json.loads(registration_path.read_text(encoding="utf-8"))
    registration_hash = sha256(registration_path)
    manifest_path = OUT / "download_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    audit = json.loads((OUT / "download_session_audit.json").read_text(encoding="utf-8"))
    bar_integrity = json.loads((OUT / "bar_integrity.json").read_text(encoding="utf-8"))
    universe = json.loads((OUT / "universe.json").read_text(encoding="utf-8"))
    if audit.get("initial_preregistration_sha256") != registration_hash:
        raise RuntimeError("Preregistration hash changed after the historical download started")
    if manifest.get("preregistration_sha256_at_start") != registration_hash:
        raise RuntimeError("Download manifest does not bind to the frozen preregistration")
    if manifest.get("live_market_quotes_used") is not False or manifest.get("workers") != 1:
        raise RuntimeError("Expected historical-only single-session data collection")
    if len(universe) != 120 or len(bar_integrity.get("per_code", {})) != 120 or bar_integrity.get("failed_codes"):
        raise RuntimeError("Historical bar inventory is incomplete or not the registered 120-code sample")
    if manifest.get("error_count") or manifest.get("completed_count") != 120:
        raise RuntimeError("BaoStock manifest has missing or failed stock files")

    runner.OUT = OUT
    runner.SEED = int(registration["sampling_seed"])
    runner.CAPS = registration["sampling_caps_per_stock_per_split"]
    stocks = universe
    arrays = runner.prepare_dataset(registration, manifest, stocks)
    feature_manifest = json.loads((OUT / "feature_manifest.json").read_text(encoding="utf-8"))
    base = runner.score(arrays, registration)
    adequacy_cfg = registration["sample_adequacy"]["per_fold_minimums"]
    adequacy = {}
    for fold_name, fold_row in base["folds"].items():
        row = fold_row.get("horizons", {}).get("5", {})
        if row.get("status") != "scored":
            adequacy[fold_name] = {"pass": False, "reason": "primary horizon missing or unscored"}
            continue
        checks = {
            "test_rows": row["n_test"] >= adequacy_cfg["test_rows"],
            "test_sessions": row["test_sessions"] >= adequacy_cfg["test_sessions"],
            "test_stocks": row["test_stocks"] >= adequacy_cfg["test_stocks"],
            "stock_holdout_stocks": row["test_stock_holdout_count"] >= adequacy_cfg["stock_holdout_stocks"],
            "test_rows_per_exchange": min(row["test_exchange_counts"].values()) >= adequacy_cfg["test_rows_per_exchange"],
            "stocks_per_exchange": min(row["test_exchange_stock_counts"].values()) >= adequacy_cfg["stocks_per_exchange"],
        }
        adequacy[fold_name] = {"pass": all(checks.values()), "checks": checks,
                               "test_rows": row["n_test"], "test_sessions": row["test_sessions"],
                               "test_stocks": row["test_stocks"], "stock_holdout_stocks": row["test_stock_holdout_count"],
                               "exchange_rows": row["test_exchange_counts"], "exchange_stocks": row["test_exchange_stock_counts"]}
    summary = base["horizon_summaries"].get("5", {})
    fold_changes = summary.get("fold_brier_improvement_relative_pct", [])
    ci = summary.get("paired_daily_block_bootstrap", {}).get("ci95", [None, None])
    brier_pass = bool(summary and summary.get("brier_improvement_relative_pct", 0) > 0
                      and ci[0] is not None and ci[0] > 0
                      and sum(value > 0 for value in fold_changes) >= 3
                      and not any(value < -2 for value in fold_changes))
    adequacy_pass = len(adequacy) == 4 and all(item.get("pass") for item in adequacy.values())
    base["primary_decision"] = {
        "pass": bool(brier_pass and adequacy_pass),
        "decision_label": "preregistered primary ExtraTrees probability-score transfer gate",
        "brier_fold_conditions_pass": brier_pass, "sample_adequacy_pass": adequacy_pass,
        "sample_adequacy_by_fold": adequacy, "pooled_brier_ci95": ci,
        "fold_improvement_relative_pct": fold_changes,
        "pass_rule": registration["pass_rule"],
        "interpretation": "Historical 5-minute probability-score evidence only; not an accuracy guarantee, profitable selection, or trading edge.",
    }
    base["registration_sha256_at_scoring"] = registration_hash
    base["bar_download_manifest_sha256"] = sha256(manifest_path)
    base["bar_integrity_sha256"] = sha256(OUT / "bar_integrity.json")
    base["feature_manifest_sha256"] = sha256(OUT / "feature_manifest.json")
    base["frozen_sample_count"] = len(universe)
    base["secondary_model_families"] = score_secondary_models(arrays, registration)
    base["production_model_sha256_matches_feature_preparation"] = (
        feature_manifest["production_model_sha256_before"] == base["production_model_sha256_before"]
    )
    if not base["production_model_sha256_matches_feature_preparation"] or base["production_model_changed"]:
        raise RuntimeError("Production model changed during the research-only run")
    (OUT / "results.json").write_text(json.dumps(base, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    write_report(base, registration)
    print("PRIMARY_DECISION", base["primary_decision"], flush=True)
    print("PRODUCTION_MODEL_UNCHANGED", True, flush=True)
    return 0


def write_report(result: dict, registration: dict) -> None:
    summary = result.get("horizon_summaries", {}).get("5", {})
    decision = result["primary_decision"]
    ci = decision["pooled_brier_ci95"]
    lines = [
        "# 沪深主板 5 分钟历史验证：更早市场阶段",
        "",
        f"**研究结论：{'通过主概率误差门槛' if decision['pass'] else '未通过或样本不足'}。** 只代表本次固定 120 只股票与预注册区间的概率评分，不代表预测准确率保証、收益或可交易优势。", "",
        "## 方案与边界", "",
        f"- 数据：BaoStock 历史 5 分钟 OHLCV，{registration['raw_start']} 至 {registration['raw_end']}；未读取实时行情。",
        "- 样本：360 只冻结沪深主板代码中，按 IPO 日期不晚于 2018-01-02 筛出，再在沪/深各按 SHA-256(code) 固定抽取 60 只。样本选择不使用价格、涨跌、状态、ST、流动性或回测表现；仍有现存股票幸存者偏差。",
        "- 主模型：冻结 ExtraTrees 结构；每折仅用训练期拟合、校准期确定先验混合系数、后续半年测试。主指标为 +5 分钟下一根可交易 5 分钟 K 线三分类 Brier 分数。",
        "- 结构对照：固定 HistGradientBoosting 与标准化多项 LogisticRegression 只作探索诊断；不根据本测试挑选新冠军，不替换生产模型。",
        "- 此逻辑及特征是在历史区间之后设计的；虽原始 2018–2023 数据此前未在本地研究缓存中，本测试不称完全盲测。数据来自当前冻结股票池，不含退市股点时成分。", "",
        "## 主模型 +5 分钟结果", "",
        "| 测试折 | 有效测试样本 | 测试日 | 股票 | 相对频率基准 Brier 改善 | 候选准确率 | 频率基准准确率 | 样本门槛 |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for name, fold in result["folds"].items():
        row = fold["horizons"].get("5", {})
        if row.get("status") != "scored":
            lines.append(f"| {name} | — | — | — | — | — | — | 未评分 |")
            continue
        gate = decision["sample_adequacy_by_fold"][name]
        lines.append(f"| {name} | {row['n_test']:,} | {row['test_sessions']} | {row['test_stocks']} | {row['brier_improvement_relative_pct']:+.2f}% | {row['candidate']['accuracy']:.2%} | {row['frequency_prior']['accuracy']:.2%} | {'通过' if gate['pass'] else '未通过'} |")
    if summary:
        lines += ["", f"合并 Brier 相对改善 **{summary['brier_improvement_relative_pct']:+.2f}%**；按注册的 3 交易日块 bootstrap 95% 区间 **[{ci[0]:+.6f}, {ci[1]:+.6f}]**。改善折数 {sum(x > 0 for x in decision['fold_improvement_relative_pct'])}/4。主 Brier 门槛：{'通过' if decision['brier_fold_conditions_pass'] else '未通过'}；样本充分性：{'通过' if decision['sample_adequacy_pass'] else '未通过'}。"]
    lines += ["", "## 模型结构对照（探索性）", "", "| 模型 | 合并 Brier | 频率基准 Brier | 相对改善 | 95% 块区间 | 各折相对改善 |", "|---|---:|---:|---:|---:|---|"]
    for name, row in result["secondary_model_families"].items():
        interval = row["paired_daily_block_bootstrap"]["ci95"]
        folds = ", ".join(f"{key} {value['brier_improvement_relative_pct']:+.2f}%" for key, value in row["folds"].items() if value.get("status") == "scored")
        lines.append(f"| {name} | {row['pooled_brier']:.5f} | {row['pooled_prior_brier']:.5f} | {row['pooled_relative_brier_improvement_pct']:+.2f}% | [{interval[0]:+.6f}, {interval[1]:+.6f}] | {folds} |")
    lines += ["", "## 如何解释", "", "- 如果 ExtraTrees 未通过，而两种结构差异较大的候选也未持续超过基准：这更像是当前输入信息对下一根 K 线贡献有限，或基准/标签定义需要复核；不能靠调同一组参数追到通过。下一步应切换预测目标（例如 15–30 分钟净变化/波动与方向分开）或补充可当时观察的盘口/成交方向数据，并重新预注册新时期。",
              "- 如果某个辅助模型更好，也只说明同一历史区间内值得立新方案；因多模型比较且这段测试被查看，不能直接替换生产。须在未查看的新日期做确认。",
              "- 不衡量交易成本、滑点、限价/停牌执行、T+1 盈亏或 70/20/10 选股表现。", "",
              f"- 预注册 SHA-256：`{result['registration_sha256_at_scoring']}`；下载清单 SHA-256：`{result['bar_download_manifest_sha256']}`。",
              "- 生产模型 SHA 在准备和评分后保持一致；本报告属于研究产物。", ""]
    (OUT / "report.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
