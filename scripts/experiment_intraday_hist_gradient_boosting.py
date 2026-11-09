"""Research-only tree-family comparison on frozen intraday splits.

Fits one fixed HistGradientBoosting multiclass model per horizon, selects only
one scalar temperature on calibration log loss, then evaluates validation and
the existing final time/stock holdout. Never writes the serving artifact.
"""
from __future__ import annotations
import json
import sys
from pathlib import Path
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analysis.intraday_calibrated_model import HORIZONS, calibrated_values, neutral_band

DATA_DIR = ROOT / "runtime/research/intraday_calibration_v2"
OUT_DIR = ROOT / "runtime/research/hist_gradient_boosting_20261020"
TEMPS = np.exp(np.linspace(np.log(.5), np.log(3), 81))

def yclass(x, y, h):
    band = neutral_band(x, h)
    return np.where(y > band, 2, np.where(y < -band, 0, 1)).astype(np.int8)

def temperature(p, t):
    z = np.log(np.clip(p, 1e-8, 1)) / t
    z -= z.max(axis=1, keepdims=True)
    q = np.exp(z)
    return q / q.sum(axis=1, keepdims=True)

def metrics(p, y):
    onehot = np.eye(3)[y]
    pred = p.argmax(1)
    return {"brier": float(np.square(p-onehot).sum(1).mean()),
            "log_loss": float(-np.log(np.clip(p[np.arange(len(y)),y],1e-12,1)).mean()),
            "accuracy": float((pred==y).mean()),
            "macro_recall": float(np.mean([((pred==k)&(y==k)).sum()/max(1,(y==k).sum()) for k in range(3)])),
            "macro_ovr_auc": float(np.mean([roc_auc_score(y==k,p[:,k]) for k in range(3)])),
            "predicted_class_share": (np.bincount(pred,minlength=3)/len(y)).tolist(),
            "observed_class_share": (np.bincount(y,minlength=3)/len(y)).tolist()}

def main():
    d=np.load(DATA_DIR/"feature_dataset.npz",allow_pickle=False)
    art=json.loads((DATA_DIR/"candidate_model.json").read_text(encoding="utf-8"))
    out={"experiment":"fixed HistGradientBoosting family comparison","candidate_only":True,
         "selection":"one frozen configuration; temperature selected by calibration log-loss only",
         "boundaries":art["boundaries"],"config":{"max_iter":120,"learning_rate":0.08,"max_leaf_nodes":15,"min_samples_leaf":150,"l2_regularization":1,"early_stopping":False},"horizons":{}}
    for j,h in enumerate(HORIZONS):
        m=np.isfinite(d["train_y"][:,j]); tx=d["train_x"][m]; ty=yclass(tx,d["train_y"][m,j],h)
        model=HistGradientBoostingClassifier(max_iter=120,learning_rate=.08,max_leaf_nodes=15,min_samples_leaf=150,l2_regularization=1,early_stopping=False,random_state=20261020+h).fit(tx,ty)
        parts={}
        for split in ("calibration","validation","test"):
            m=np.isfinite(d[split+"_y"][:,j]); x=d[split+"_x"][m]; yy=yclass(x,d[split+"_y"][m,j],h)
            raw=model.predict_proba(x)
            p=np.zeros((len(yy),3)); p[:,model.classes_.astype(int)]=raw
            parts[split]=(x,yy,p,d[split+"_holdout"][m])
        cal=parts["calibration"][1:3]
        t=min(TEMPS,key=lambda v:metrics(temperature(cal[1],float(v)),cal[0])["log_loss"])
        hresult={"temperature":float(t),"by_split":{}}
        for split,(x,yy,p,held) in parts.items():
            calibrated=temperature(p,float(t))
            row={"n":len(yy),"hist_gradient_boosting":metrics(calibrated,yy)}
            old=art["horizons"][str(h)]
            _,oldp,_=calibrated_values(old,x)
            row["frozen_extratrees_baseline"]=metrics(oldp,yy)
            if split=="test":
                for name,mask in (("unseen_stocks",held),("seen_stocks",~held)):
                    row[name]={"candidate":metrics(calibrated[mask],yy[mask]),"baseline":metrics(oldp[mask],yy[mask])}
            hresult["by_split"][split]=row
        out["horizons"][str(h)]=hresult
        print(f"+{h}m T={t:.3f} validation={hresult['by_split']['validation']['hist_gradient_boosting']} test={hresult['by_split']['test']['hist_gradient_boosting']}",flush=True)
    OUT_DIR.mkdir(parents=True,exist_ok=True)
    (OUT_DIR/"results.json").write_text(json.dumps(out,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")
    lines=["# HistGradientBoosting 模型家族对照（研究候选）","","同一冻结数据切分，仅训练期拟合；温度只用校准期 log loss 选择。没有写入/更新服务模型。最终测试期已在其他实验中查看，不是全新盲测。","","| 周期 | 分区 | HGB Brier | ExtraTrees Brier | HGB logloss | ET logloss | HGB准确率 | ET准确率 | HGB宏AUC | ET宏AUC |","|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for h,hr in out["horizons"].items():
        for split in ("validation","test"):
            r=hr["by_split"][split]; a=r["hist_gradient_boosting"]; b=r["frozen_extratrees_baseline"]
            lines.append(f"| +{h}m | {split} | {a['brier']:.5f} | {b['brier']:.5f} | {a['log_loss']:.5f} | {b['log_loss']:.5f} | {a['accuracy']:.3%} | {b['accuracy']:.3%} | {a['macro_ovr_auc']:.4f} | {b['macro_ovr_auc']:.4f} |")
    lines += ["", "## 未见股票留出", "", "| 周期 | HGB Brier | ExtraTrees Brier | HGB宏AUC | ExtraTrees宏AUC | HGB准确率 | ExtraTrees准确率 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for h,hr in out["horizons"].items():
        r=hr["by_split"]["test"]["unseen_stocks"]; a=r["candidate"]; b=r["baseline"]
        lines.append(f"| +{h}m | {a['brier']:.5f} | {b['brier']:.5f} | {a['macro_ovr_auc']:.4f} | {b['macro_ovr_auc']:.4f} | {a['accuracy']:.3%} | {b['accuracy']:.3%} |")
    lines += ["","## 边界","","单一固定配置，无按最终期挑模型或调参。它属于模型家族筛选；报告验证指标和股票留出指标，单个AUC/准确率改善不够部署，需后续独立市场阶段复验。没有交易成本与可执行交易回放。","","## 外部方法来源","","- scikit-learn HistGradientBoostingClassifier 官方文档：https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.HistGradientBoostingClassifier.html","- scikit-learn calibration guide：https://scikit-learn.org/stable/modules/calibration.html","- Guo et al., ICML 2017 温度校准：https://proceedings.mlr.press/v70/guo17a.html",""]
    (OUT_DIR/"report.md").write_text("\n".join(lines),encoding="utf-8")
    print(f"saved {OUT_DIR}",flush=True)

if __name__=="__main__": main()
