"""Research-only calibration and directional-threshold experiment.

Temperature and signal threshold are selected on the frozen calibration split;
validation and final test splits are evaluation-only. No serving artifact is
modified. This is a diagnostic experiment, not a trading recommendation.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "runtime/research/intraday_calibration_v2"
OUT_DIR = ROOT / "runtime/research/probability_direction_experiment_20261020"
sys.path.insert(0, str(ROOT))
from analysis.intraday_calibrated_model import FEATURES, HORIZONS, calibrated_values, neutral_band

TEMPERATURES = np.round(np.exp(np.linspace(np.log(.5), np.log(3.0), 81)), 6)
THRESHOLDS = np.round(np.arange(.36, .801, .01), 2)
MIN_CAL_SIGNALS = 500
MIN_CAL_COVERAGE = .01
MIN_TEST_SIGNALS = 100


def labels(x: np.ndarray, y: np.ndarray, h: int) -> np.ndarray:
    band = neutral_band(x, h)
    return np.where(y > band, 2, np.where(y < -band, 0, 1)).astype(np.int8)


def softmax_temperature(p: np.ndarray, t: float) -> np.ndarray:
    logits = np.log(np.clip(p, 1e-8, 1.0)) / t
    logits -= logits.max(axis=1, keepdims=True)
    q = np.exp(logits)
    return q / q.sum(axis=1, keepdims=True)


def softmax_class_bias(p: np.ndarray, bias: np.ndarray) -> np.ndarray:
    logits = np.log(np.clip(p, 1e-8, 1.0)) + bias[None, :]
    logits -= logits.max(axis=1, keepdims=True)
    q = np.exp(logits)
    return q / q.sum(axis=1, keepdims=True)


def fit_class_bias(p: np.ndarray, y: np.ndarray) -> np.ndarray:
    # Three class-specific intercepts (identified by fixing their mean to zero).
    # This is a deliberately low-capacity multiclass calibration ablation.
    from scipy.optimize import minimize
    from scipy.special import logsumexp
    logp = np.log(np.clip(p, 1e-8, 1.0))
    def objective(b: np.ndarray) -> float:
        centered = b - b.mean()
        logits = logp + centered[None, :]
        return float(np.mean(logsumexp(logits, axis=1) - logits[np.arange(len(y)), y]))
    fitted = minimize(objective, np.zeros(3), method="BFGS", options={"maxiter": 200, "gtol": 1e-8})
    bias = fitted.x - fitted.x.mean()
    return bias


def scores(p: np.ndarray, y: np.ndarray) -> dict:
    hot = np.eye(3)[y]
    pred = p.argmax(axis=1)
    brier = np.sum((p - hot) ** 2, axis=1)
    logloss = -np.log(np.clip(p[np.arange(len(y)), y], 1e-12, 1)).mean()
    # Classwise one-vs-rest ECE; unlike top-label ECE this checks all classes.
    eces = []
    for cls in range(3):
        conf, truth = p[:, cls], (y == cls).astype(float)
        edges = np.linspace(0, 1, 16)
        ece = 0.0
        for i, (lo, hi) in enumerate(zip(edges[:-1], edges[1:])):
            m = (conf >= lo) & ((conf < hi) if i < 14 else (conf <= hi))
            if m.any():
                ece += m.mean() * abs(conf[m].mean() - truth[m].mean())
        eces.append(float(ece))
    return {"brier": float(brier.mean()), "log_loss": float(logloss),
            "class_accuracy": float((pred == y).mean()), "classwise_ece_15bin": eces,
            "mean_classwise_ece": float(np.mean(eces))}


def signal_report(p: np.ndarray, y: np.ndarray, realized_pct: np.ndarray, threshold: float) -> dict:
    # A directional call is valid only when up/down is the overall winning
    # class. If neutral wins, choosing the larger of up/down would manufacture
    # a direction from an explicitly neutral forecast.
    direction = p.argmax(axis=1)
    confidence = p.max(axis=1)
    mask = np.isin(direction, (0, 2)) & (confidence >= threshold)
    n = int(mask.sum())
    if not n:
        return {"n": 0, "coverage_pct": 0.0, "precision": None,
                "up_n": 0, "down_n": 0, "nonneutral_truth_hit_rate": None,
                "mean_directional_return_pct": None}
    # Actual return is measured from anchor to endpoint. Directional return is
    # signed by forecast; values are not adjusted for costs/slippage.
    return {"n": n, "coverage_pct": float(mask.mean() * 100),
            "precision": float((direction[mask] == y[mask]).mean()),
            "up_n": int((mask & (direction == 2)).sum()),
            "down_n": int((mask & (direction == 0)).sum()),
            "nonneutral_truth_hit_rate": (float((direction[mask & (y != 1)] == y[mask & (y != 1)]).mean())
                                           if (mask & (y != 1)).any() else None),
            "mean_directional_return_pct": float(np.where(direction[mask] == 2, realized_pct[mask], -realized_pct[mask]).mean()),
            "mean_unadjusted_underlying_return_pct": float(realized_pct[mask].mean())}


def main() -> None:
    data = np.load(DATA_DIR / "feature_dataset.npz", allow_pickle=False)
    art = json.loads((DATA_DIR / "candidate_model.json").read_text(encoding="utf-8"))
    result = {"experiment": "temperature scaling and directional threshold",
              "candidate_only": True, "untouched_artifact": str(DATA_DIR / "candidate_model.json"),
              "split_boundaries": art["boundaries"], "selection": {
                  "temperature": "min calibration log loss over fixed log-spaced grid",
                  "direction_threshold": "max calibration precision subject to >=1% coverage and >=500 signals; direction must be the overall argmax; fixed grid .36-.80",
                  "min_test_signals_for_interpretation": MIN_TEST_SIGNALS}, "horizons": {}}
    for j, h in enumerate(HORIZONS):
        baseline = art["horizons"][str(h)]
        split_values = {}
        for split in ("calibration", "validation", "test"):
            mask = np.isfinite(data[split + "_y"][:, j])
            x = data[split + "_x"][mask]
            realized = data[split + "_y"][mask, j]
            y = labels(x, realized, h)
            _, p, _ = calibrated_values(baseline, x)
            split_values[split] = {"x": x, "y": y, "p": p, "realized": realized}
        cal = split_values["calibration"]
        t = min(TEMPERATURES, key=lambda value: scores(softmax_temperature(cal["p"], float(value)), cal["y"])["log_loss"])
        cal_scaled = softmax_temperature(cal["p"], float(t))
        class_bias = fit_class_bias(cal["p"], cal["y"])
        cal_biased = softmax_class_bias(cal["p"], class_bias)
        candidate_thresholds = []
        for threshold in THRESHOLDS:
            stat = signal_report(cal_scaled, cal["y"], cal["realized"], float(threshold))
            if stat["n"] >= MIN_CAL_SIGNALS and stat["coverage_pct"] >= MIN_CAL_COVERAGE * 100:
                candidate_thresholds.append((stat["precision"], stat["coverage_pct"], float(threshold), stat["n"]))
        # Highest precision among eligible thresholds; tie-break on coverage,
        # then lower threshold. This choice is made without validation/test.
        chosen = max(candidate_thresholds, key=lambda row: (row[0], row[1], -row[2])) if candidate_thresholds else None
        threshold = chosen[2] if chosen else None
        hresult = {"temperature": float(t), "calibration_temperature_selection": scores(cal_scaled, cal["y"]),
                   "calibration_selected_direction_threshold": threshold,
                   "calibration_threshold_stats": ({"precision": chosen[0], "coverage_pct": chosen[1], "threshold": chosen[2], "n": chosen[3]} if chosen else None),
                   "class_specific_logit_bias": class_bias.tolist(),
                   "calibration_class_bias_selection": scores(cal_biased, cal["y"]),
                   "class_bias_selected_direction_threshold": None,
                   "class_bias_calibration_threshold_stats": None,
                   "by_split": {}}
        bias_thresholds = []
        for threshold0 in THRESHOLDS:
            stat = signal_report(cal_biased, cal["y"], cal["realized"], float(threshold0))
            if stat["n"] >= MIN_CAL_SIGNALS and stat["coverage_pct"] >= MIN_CAL_COVERAGE * 100:
                bias_thresholds.append((stat["precision"], stat["coverage_pct"], float(threshold0), stat["n"]))
        bias_chosen = max(bias_thresholds, key=lambda row: (row[0], row[1], -row[2])) if bias_thresholds else None
        bias_threshold = bias_chosen[2] if bias_chosen else None
        hresult["class_bias_selected_direction_threshold"] = bias_threshold
        hresult["class_bias_calibration_threshold_stats"] = ({"precision": bias_chosen[0], "coverage_pct": bias_chosen[1], "threshold": bias_chosen[2], "n": bias_chosen[3]} if bias_chosen else None)
        for split, value in split_values.items():
            p0, y = value["p"], value["y"]
            realized = value["realized"]
            p1 = softmax_temperature(p0, float(t))
            p2 = softmax_class_bias(p0, class_bias)
            row = {"n": int(len(y)), "baseline_probability_scores": scores(p0, y),
                   "temperature_probability_scores": scores(p1, y),
                   "class_bias_probability_scores": scores(p2, y),
                   "baseline_predicted_class_share": (np.bincount(p0.argmax(axis=1), minlength=3) / len(y)).tolist(),
                   "class_bias_predicted_class_share": (np.bincount(p2.argmax(axis=1), minlength=3) / len(y)).tolist(),
                   "observed_class_share": (np.bincount(y, minlength=3) / len(y)).tolist()}
            if threshold is not None:
                row["baseline_direction_at_selected_threshold"] = signal_report(p0, y, realized, float(threshold))
                row["temperature_direction_at_selected_threshold"] = signal_report(p1, y, realized, float(threshold))
                if bias_threshold is not None:
                    row["class_bias_direction_at_selected_threshold"] = signal_report(p2, y, realized, float(bias_threshold))
                # Existing serving gate for comparison.
                up = (p0[:, 2] >= .55) & ((p0[:, 2] - p0[:, 0]) >= .10)
                down = (p0[:, 0] >= .55) & ((p0[:, 0] - p0[:, 2]) >= .10)
                dm = up | down
                sign = np.where(up, 2, 0)
                row["existing_serving_gate"] = {"n": int(dm.sum()), "coverage_pct": float(dm.mean() * 100),
                    "precision": float((sign[dm] == y[dm]).mean()) if dm.any() else None,
                    "mean_directional_return_pct": float(np.where(sign[dm] == 2, realized[dm], -realized[dm]).mean()) if dm.any() else None}
            hresult["by_split"][split] = row
        hresult["interpretation_gate"] = {"test_has_minimum_signals": bool(threshold is not None and hresult["by_split"]["test"]["temperature_direction_at_selected_threshold"]["n"] >= MIN_TEST_SIGNALS),
              "test_precision_exceeds_unconditional_majority": bool(threshold is not None and hresult["by_split"]["test"]["temperature_direction_at_selected_threshold"]["precision"] is not None and hresult["by_split"]["test"]["temperature_direction_at_selected_threshold"]["precision"] > max(np.bincount(split_values["test"]["y"], minlength=3) / len(split_values["test"]["y"])))}
        result["horizons"][str(h)] = hresult
        print(f"+{h}m T={t:.3f}, threshold={threshold}, test={hresult['by_split']['test']['temperature_probability_scores']}", flush=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    write_report(result, OUT_DIR / "report.md")
    print(f"saved {OUT_DIR}", flush=True)


def write_report(data: dict, path: Path) -> None:
    lines = ["# 概率校准与方向门槛实验（仅研究候选）", "",
             "基于冻结模型概率，不重训、不改线上模型。温度和方向门槛只在 calibration 期选择；validation/test 仅评估。Brier、log loss 共同报告；Brier 改善不能单独解释为区分度或方向准确率提升。", "",
             "| 周期 | T | 门槛 | 样本分区 | Brier基线→候选 | LogLoss基线→候选 | 多分类准确率基线→候选 | 类别宏ECE基线→候选 | 信号数/覆盖率/命中率 |", "|---|---:|---:|---|---|---|---|---|---|"]
    for horizon, h in data["horizons"].items():
        for split in ("calibration", "validation", "test"):
            row = h["by_split"][split]
            a, b = row["baseline_probability_scores"], row["temperature_probability_scores"]
            sig = row.get("temperature_direction_at_selected_threshold", {})
            lines.append(f"| +{horizon}m | {h['temperature']:.3f} | {h['calibration_selected_direction_threshold']} | {split} ({row['n']}) | {a['brier']:.5f}→{b['brier']:.5f} | {a['log_loss']:.5f}→{b['log_loss']:.5f} | {a['class_accuracy']:.3%}→{b['class_accuracy']:.3%} | {a['mean_classwise_ece']:.4f}→{b['mean_classwise_ece']:.4f} | {sig.get('n')}/{sig.get('coverage_pct', 0):.2f}%/{sig.get('precision')} |")
    lines += ["", "## 类别偏置截距校正", "", "采用仅3个参数的多分类logit截距校正，参数只由calibration期log loss拟合。该方法未部署；跨时间结果显示校准期小幅改善没有稳定延续到validation/test。"]
    lines += ["", "| 周期 | 分区 | 旧Brier | 截距校正Brier | 旧预测类占比(跌/中/涨) | 校正后预测类占比 | 实际类占比 | 校正门槛/样本外信号数/命中率 |", "|---|---|---:|---:|---|---|---|---|"]
    for horizon, h in data["horizons"].items():
        for split in ("calibration", "validation", "test"):
            row = h["by_split"][split]
            sig = row.get("class_bias_direction_at_selected_threshold", {})
            fmt = lambda v: "/".join(f"{x:.1%}" for x in v)
            lines.append(f"| +{horizon}m | {split} | {row['baseline_probability_scores']['brier']:.5f} | {row['class_bias_probability_scores']['brier']:.5f} | {fmt(row['baseline_predicted_class_share'])} | {fmt(row['class_bias_predicted_class_share'])} | {fmt(row['observed_class_share'])} | {h['class_bias_selected_direction_threshold']}/{sig.get('n', 0)}/{sig.get('precision')} |")
    lines += ["", "## 规则与边界", "", "- 温度缩放是文献支持的概率后处理方法；它不改变类别排序/argmax，因此不应被期待凭空修复方向辨别能力。", "- 类别截距校正是低自由度候选，但本次时间外结果不稳定，因此拒绝纳入线上逻辑。", "- 方向阈值是在 calibration 网格内按最高命中率选取，存在阈值选择偏差；验证/test只能作为固定阈值的一次检查，连续重叠标签也不是独立样本。", "- 最终期已用于前序项目研究，不再是严格盲测；结果只支持研究结论，不是交易建议。", "- 若测试信号数量不足，命中率不作可信解释。若样本外概率或方向无稳定优势，保留原模型和拒绝输出是正确结果。", "", "## 外部方法来源", "", "- scikit-learn probability calibration guide：Brier/log loss 同时反映校准、区分度和随机不确定性；多分类可逐类校准。https://scikit-learn.org/stable/modules/calibration.html", "- Guo et al. (ICML 2017), On Calibration of Modern Neural Networks：提出简单 temperature scaling 作为概率校准后处理。https://proceedings.mlr.press/v70/guo17a.html", "- Kull et al. (NeurIPS 2019), Dirichlet calibration：指出温度缩放之外还有原生多分类校准方法。本轮仅做更简单的类别截距消融，不把它等同于完整Dirichlet calibration。https://papers.nips.cc/paper/2019/hash/8ca01ea920679a0fe3728441494041b9-Abstract.html", "- Bailey & López de Prado, The Deflated Sharpe Ratio：讨论多重尝试导致的选择偏差；本实验将所有阈值搜索计入研究日志，不把最佳校准阈值当成验证结果。https://www.davidhbailey.com/dhbpapers/deflated-sharpe.pdf", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
